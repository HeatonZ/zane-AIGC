"""Durable cancel behavior and generation wiring; shared repos and real owner tasks."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
from typing import Any
import unittest
from unittest.mock import AsyncMock, patch

from backend.core.config import BackendSettings
from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.credits.repo import MemoryCreditRepo
from backend.hotupdate.admission import AdmissionGate
from backend.domains.packages.models import StartPackageRunRequest
from backend.domains.packages.repo import MemoryPackageRepo, PostgresPackageRepo
from backend.domains.packages.service import CodePackageService
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler
from backend.runtime.build import GenerationBuildContext, build_services
from scripts.test_package_stability import _make_package_dir

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "backend" / "migrations" / "0007_package_run_cancel_generation.sql"


class RepositoryCancelTests(unittest.IsolatedAsyncioTestCase):
    async def create(self, repo, run_id="r", owner="a", **kwargs):
        return await repo.create_package_run(
            package_run_id=run_id, package_id="demo_pkg", owner_user_id="u1",
            billable=False, max_reserved_credits=0, snapshot={}, lease_owner=owner, **kwargs,
        )

    async def test_first_request_preserved_and_terminal_not_reopened(self):
        now = datetime(2026, 12, 26, tzinfo=timezone.utc)
        repo = MemoryPackageRepo(clock=lambda: now)
        await self.create(repo)
        first = await repo.request_package_run_cancel("r", "first")
        self.assertIsNotNone(first)
        self.assertEqual(first.cancel_requested_at, "2026-12-26T00:00:00Z")
        now += timedelta(seconds=10)
        second = await repo.request_package_run_cancel("r", "second")
        self.assertEqual((second.cancel_requested_at, second.cancel_reason),
                         (first.cancel_requested_at, "first"))
        completed = await repo.finalize_package_run("r", status="completed", billable=False,
                                                    actual_charged_credits=0, snapshot={})
        self.assertIsNone(await repo.request_package_run_cancel("r", "late"))
        self.assertEqual(await repo.get_package_run("r"), completed)
        self.assertIsNone(await repo.request_package_run_cancel("missing", "x"))

    async def test_request_query_filters_owner_active_ids_running_and_requested(self):
        repo = MemoryPackageRepo()
        for rid, owner in (("own", "a"), ("foreign", "b"), ("outside", "a"),
                           ("terminal", "a"), ("unrequested", "a")):
            await self.create(repo, rid, owner)
            if rid != "unrequested":
                await repo.request_package_run_cancel(rid, rid)
        await repo.finalize_package_run("terminal", status="failed", billable=False,
                                       actual_charged_credits=0, snapshot={})
        # Keep owner even on terminal to independently exercise status filtering.
        repo._runs["terminal"] = replace(repo._runs["terminal"], lease_owner="a")
        rows = await repo.list_cancel_requested_package_runs(
            lease_owner="a", package_run_ids=["own", "foreign", "terminal", "unrequested", "missing"])
        self.assertEqual([row.package_run_id for row in rows], ["own"])
        self.assertEqual(await repo.list_cancel_requested_package_runs(lease_owner="a", package_run_ids=[]), [])

    async def test_generation_and_legacy_nullable_row_mapping(self):
        repo = MemoryPackageRepo()
        row = await self.create(repo, generation_id="gen_5")
        self.assertEqual(row.generation_id, "gen_5")
        self.assertEqual((await repo.get_package_run("r")).generation_id, "gen_5")
        legacy = await self.create(repo, "old")
        self.assertEqual((legacy.cancel_requested_at, legacy.cancel_reason, legacy.generation_id), (None, None, None))
        base = ("r", "demo_pkg", "u1", "running", 0, 0, 1, {}, datetime.now(timezone.utc), datetime.now(timezone.utc))
        for size in (10, 13, 16):
            raw = (*base, None, None, None, None, None, None)[:size]
            parsed = PostgresPackageRepo._run(raw)
            self.assertEqual((parsed.cancel_requested_at, parsed.cancel_reason, parsed.generation_id), (None, None, None))
        parsed = PostgresPackageRepo._run((*base, "a", None, None, base[8], "reason", "gen_6"))
        self.assertEqual((parsed.cancel_reason, parsed.generation_id), ("reason", "gen_6"))
        self.assertIsNotNone(parsed.cancel_requested_at)


class BlockingWorker:
    def __init__(self, *, cleanup=False, suppress_cancel=False):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cleaning = asyncio.Event()
        self.cleaned = asyncio.Event()
        self.cleanup_release = asyncio.Event()
        self.cleanup = cleanup
        self.suppress_cancel = suppress_cancel
        self.cancel_count = 0

    async def invoke(self, *args, **kwargs):
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancel_count += 1
            self.cleaning.set()
            if self.cleanup:
                await self.cleanup_release.wait()
            self.cleaned.set()
            if not self.suppress_cancel:
                raise
        return {"result": {"ok": True}}


class ServiceCancelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = _make_package_dir(Path(tmp.name))
        self.credit = MemoryCreditRepo()
        await self.credit.apply_delta(user_id="u1", delta_units=10000, kind="grant", ref_type="test",
                                     ref_id="init", idempotency_key="init", actor_user_id="u1", note="fixture")
        self.repo = MemoryPackageRepo(credit_repo=self.credit)
        self.owner = Principal(user_id="u1", username="fixture", role="user", enabled=True,
                               package_ids=("demo_pkg",))
        self.services = []

    def service(self, worker=None, **kwargs):
        svc = CodePackageService(self.repo, packages_root=self.root, js_worker=worker or BlockingWorker(), **kwargs)
        self.services.append(svc)
        self.addAsyncCleanup(svc.shutdown)
        return svc

    async def start(self, svc, rid="r"):
        started = await svc.start_run("demo_pkg", StartPackageRunRequest(packageRunId=rid, asyncMode=True),
                                      principal=self.owner, enforce_package_acl=True)
        task = svc._active_tasks[rid]
        # Cleanup always releases the fake worker, even when an assertion fails.
        async def finish():
            svc._worker.release.set()
            svc._worker.cleanup_release.set()
            await asyncio.wait_for(asyncio.shield(task), 2)
        self.addAsyncCleanup(finish)
        await asyncio.wait_for(svc._worker.started.wait(), 2)
        return started, task

    async def cancel(self, svc, reason="first", **kwargs):
        return await svc.cancel_run("demo_pkg", "r", principal=self.owner, owner_scope="u1", reason=reason, **kwargs)

    async def test_two_services_foreign_request_then_owner_heartbeat_stops_and_refunds_once(self):
        worker = BlockingWorker()
        a, b = self.service(worker), self.service()
        _, task = await self.start(a)
        response = await self.cancel(b)
        self.assertEqual(response.status, "running")
        self.assertEqual(response.cancelReason, "first")
        self.assertIsNotNone(response.cancelRequestedAt)
        self.assertFalse(task.done())
        self.assertEqual(worker.cancel_count, 0)
        self.assertEqual((await self.credit.get_balance_summary("u1"))[0], 9000)
        again = await self.cancel(b, "second")
        self.assertEqual((again.cancelRequestedAt, again.cancelReason), (response.cancelRequestedAt, "first"))
        await a._heartbeat_once()
        final = await asyncio.wait_for(asyncio.shield(task), 2)
        self.assertEqual(final.snapshot["error"], {"code": "PACKAGE_RUN_CANCELLED", "message": "first"})
        self.assertTrue(worker.cleaned.is_set())
        self.assertEqual(worker.cancel_count, 1)
        self.assertEqual((await self.credit.get_balance_summary("u1"))[0], 10000)
        retry = await self.cancel(b, "late")
        self.assertEqual(retry.model_dump(), final.model_dump())
        entries = [e for e in self.credit._entries if e.kind == "settle"]
        self.assertEqual(len(entries), 1)

    async def test_request_write_failure_never_cancel_local_worker(self):
        svc = self.service()
        _, task = await self.start(svc)
        with patch.object(self.repo, "request_package_run_cancel", new=AsyncMock(side_effect=OSError("write failed"))):
            with self.assertRaisesRegex(OSError, "write failed"):
                await self.cancel(svc)
        self.assertFalse(task.done())
        self.assertEqual(svc._worker.cancel_count, 0)
        self.assertIsNone((await self.repo.get_package_run("r")).cancel_requested_at)

    async def test_local_http_cancel_timeout_returns_running_not_preemptive_finalize(self):
        worker = BlockingWorker(cleanup=True)
        svc = self.service(worker)
        _, task = await self.start(svc)
        import asyncio as _asyncio
        real_wait_for = _asyncio.wait_for

        async def short_timeout(awaitable, timeout=None):
            return await real_wait_for(awaitable, timeout=0.05 if timeout == 5.0 else timeout)

        with patch("backend.domains.packages.service.asyncio.wait_for", side_effect=short_timeout):
            pending = await self.cancel(svc)
        self.assertEqual(pending.status, "running")
        self.assertEqual(pending.cancelReason, "first")
        self.assertIsNotNone(pending.cancelRequestedAt)
        self.assertEqual((await self.repo.get_package_run("r")).status, "running")
        self.assertEqual((await self.credit.get_balance_summary("u1"))[0], 9000)
        worker.cleanup_release.set()
        final = await asyncio.wait_for(task, 2)
        self.assertEqual(final.status, "failed")
        self.assertEqual(final.snapshot["error"], {"code": "PACKAGE_RUN_CANCELLED", "message": "first"})

    async def test_heartbeat_cancel_query_failure_keeps_loop_alive(self):
        svc = self.service()
        with patch.object(self.repo, "list_cancel_requested_package_runs",
                          side_effect=RuntimeError("cancel query down")), \
             patch.object(self.repo, "renew_package_run_leases", new=AsyncMock(return_value=1)) as renew, \
             patch("backend.domains.packages.service.log") as mock_log:
            ids_task = asyncio.create_task(asyncio.sleep(30))
            svc._active_tasks["x"] = ids_task
            try:
                with self.assertRaisesRegex(RuntimeError, "cancel query down"):
                    await svc._heartbeat_once()
            finally:
                ids_task.cancel()
                await asyncio.gather(ids_task, return_exceptions=True)
            self.assertEqual(renew.await_count, 1)
        self.assertTrue(hasattr(svc, "_lease_heartbeat_loop"))

    async def test_repeated_heartbeat_and_http_cancel_do_not_interrupt_cleanup(self):
        worker = BlockingWorker(cleanup=True)
        a, b = self.service(worker), self.service()
        _, task = await self.start(a)
        await self.cancel(b)
        await a._heartbeat_once()
        await asyncio.wait_for(worker.cleaning.wait(), 1)
        await a._heartbeat_once()
        await a._heartbeat_once()
        # HTTP also must not issue a second task.cancel while resources are cleaning.
        caller = asyncio.create_task(self.cancel(a, "second"))
        await asyncio.sleep(0)
        worker.cleanup_release.set()
        result = await asyncio.wait_for(caller, 2)
        self.assertTrue(worker.cleaned.is_set())
        self.assertEqual(worker.cancel_count, 1)
        self.assertEqual(result.snapshot["error"]["message"], "first")
        self.assertEqual((await self.credit.get_balance_summary("u1"))[0], 10000)
        self.assertTrue(task.done())

    async def test_repeated_heartbeat_and_http_cancel_do_not_interrupt_slow_finalize(self):
        class SlowFinalizeRepo(MemoryPackageRepo):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.finalize_entered = asyncio.Event()
                self.finalize_release = asyncio.Event()
                self.finalize_calls = 0

            async def finalize_package_run(self, run_id, **kwargs):
                self.finalize_calls += 1
                if self.finalize_calls == 1 and kwargs.get("status") == "failed":
                    self.finalize_entered.set()
                    await self.finalize_release.wait()
                return await super().finalize_package_run(run_id, **kwargs)

        self.repo = SlowFinalizeRepo(credit_repo=self.credit)
        worker = BlockingWorker()
        a, b = self.service(worker), self.service()
        _, task = await self.start(a)
        await self.cancel(b)
        await a._heartbeat_once()
        await asyncio.wait_for(self.repo.finalize_entered.wait(), 2)

        # While the owner task is suspended inside finalize_package_run, both a second
        # heartbeat and concurrent HTTP cancels must not deliver another task.cancel().
        hb1 = asyncio.create_task(a._heartbeat_once())
        hb2 = asyncio.create_task(a._heartbeat_once())
        c1 = asyncio.create_task(self.cancel(a, "second-http"))
        c2 = asyncio.create_task(self.cancel(a, "third-http"))
        await asyncio.wait_for(asyncio.gather(hb1, hb2), 2)
        await asyncio.sleep(0.05)
        await asyncio.wait_for(a._heartbeat_once(), 2)
        self.repo.finalize_release.set()
        results = await asyncio.wait_for(asyncio.gather(c1, c2, asyncio.shield(task), return_exceptions=True), 3)
        self.assertFalse(task.cancelled(), f"task cancelled during finalize: {results!r}")
        final = results[-1]
        self.assertEqual(final.status, "failed")
        self.assertEqual(final.snapshot["error"]["code"], "PACKAGE_RUN_CANCELLED")
        self.assertEqual(final.snapshot["error"]["message"], "first")
        for res in results[:2]:
            self.assertEqual(res.status, "failed")
        self.assertEqual(worker.cancel_count, 1)
        self.assertEqual((await self.credit.get_balance_summary("u1"))[0], 10000)
        entries = [e for e in self.credit._entries if e.kind == "settle"]
        self.assertEqual(len(entries), 1)

    async def test_repeated_heartbeat_and_http_cancel_do_not_interrupt_slow_hold(self):
        gate = AdmissionGate(None, max_gate_wait=1.0)

        class SlowHoldRepo(MemoryPackageRepo):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.hold_entered = asyncio.Event()
                self.hold_release = asyncio.Event()
                self.hold_calls = 0

            async def hold_package_run(self, run_id, evidence):
                self.hold_calls += 1
                if self.hold_calls == 1:
                    self.hold_entered.set()
                    await self.hold_release.wait()
                return await super().hold_package_run(run_id, evidence)

        self.repo = SlowHoldRepo(credit_repo=self.credit)
        repo = self.repo
        worker = BlockingWorker()

        class HoldOnCancelWorker:
            def __init__(self):
                self.inner = worker
                self.started = worker.started
                self.release = worker.release
                self.cleanup_release = worker.cleanup_release
                self.cancel_count = 0

            async def invoke(self, method, payload, **kwargs):
                self.inner.started.set()
                try:
                    await self.inner.release.wait()
                except asyncio.CancelledError:
                    self.cancel_count += 1
                    permit = gate._parents[payload["packageRunId"]]
                    gate.hold_parent(permit, child_run_id="child-hold-1")
                return {"result": {"ok": True}}

        hw = HoldOnCancelWorker()
        svc = self.service(hw, admission_gate=gate)
        task = None
        with patch.object(gate, "status", new=AsyncMock(return_value={"unconfirmed": False, "phase": "open"})):
            with patch.object(gate, "recheck_ownership", new=AsyncMock(return_value=None)):
                await svc.start_run("demo_pkg", StartPackageRunRequest(packageRunId="r", asyncMode=True),
                                    principal=self.owner, enforce_package_acl=True)
        task = svc._active_tasks["r"]

        async def finish():
            repo.hold_release.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.addAsyncCleanup(finish)
        await asyncio.wait_for(hw.started.wait(), 2)
        await repo.request_package_run_cancel("r", "first")
        await svc._heartbeat_once()
        await asyncio.wait_for(repo.hold_entered.wait(), 2)

        await asyncio.wait_for(asyncio.gather(svc._heartbeat_once(), svc._heartbeat_once()), 2)
        c1 = asyncio.create_task(self.cancel(svc, "second-http"))
        c2 = asyncio.create_task(self.cancel(svc, "third-http"))
        await asyncio.sleep(0.05)
        repo.hold_release.set()
        results = await asyncio.wait_for(asyncio.gather(c1, c2, asyncio.shield(task), return_exceptions=True), 3)
        self.assertFalse(task.cancelled(), f"task cancelled during hold_package_run: {results!r}")
        for res in results[:2]:
            self.assertFalse(isinstance(res, BaseException), repr(res))
            self.assertEqual(res.status, "running")
        row = await repo.get_package_run("r")
        hold = row.snapshot.get("admissionHold")
        self.assertIsNotNone(hold, f"admissionHold was not persisted: {results!r}")
        self.assertEqual(hold["childRunId"], "child-hold-1")
        self.assertEqual(hw.cancel_count, 1)
        self.assertEqual((await self.credit.get_balance_summary("u1"))[0], 9000)

    async def test_heartbeat_does_not_cancel_foreign_owner_or_outside_active_ids(self):
        a, b = self.service(), self.service()
        _, task = await self.start(a)
        await self.repo.request_package_run_cancel("r", "first")
        # An alien task mistakenly registered in B's map must still not be cancelled.
        b._active_tasks["r"] = task
        await b._heartbeat_once()
        self.assertEqual(a._worker.cancel_count, 0)
        self.assertEqual(task.cancelling(), 0)
        b._active_tasks.clear()
        await a._heartbeat_once()
        await asyncio.wait_for(task, 2)

    async def test_owner_finishing_reads_durable_request_before_success(self):
        svc = self.service()
        _, task = await self.start(svc)
        await self.repo.request_package_run_cancel("r", "saved without notification")
        svc._worker.release.set()
        final = await asyncio.wait_for(task, 2)
        self.assertEqual(final.status, "failed")
        self.assertEqual(final.snapshot["error"]["code"], "PACKAGE_RUN_CANCELLED")
        self.assertEqual(final.snapshot["error"]["message"], "saved without notification")

    async def test_worker_suppressing_cancel_cannot_return_success(self):
        svc = self.service(BlockingWorker(suppress_cancel=True))
        await self.start(svc)
        result = await self.cancel(svc)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.snapshot["error"]["code"], "PACKAGE_RUN_CANCELLED")

    async def test_terminal_race_returns_actual_row_without_cancel_or_second_settle(self):
        svc = self.service()
        _, task = await self.start(svc)
        original = self.repo.request_package_run_cancel
        async def finish_first(run_id, reason):
            await self.repo.finalize_package_run(run_id, status="completed", billable=True,
                                                actual_charged_credits=1000, snapshot={"result": "winner"})
            return await original(run_id, reason)
        with patch.object(self.repo, "request_package_run_cancel", side_effect=finish_first):
            result = await self.cancel(svc)
        self.assertEqual(result.status, "completed")
        self.assertIsNone(result.cancelRequestedAt)
        self.assertEqual(task.cancelling(), 0)
        svc._worker.release.set()
        self.assertEqual((await task).snapshot, {"result": "winner"})
        self.assertEqual((await self.credit.get_balance_summary("u1"))[0], 9000)

    async def test_invalid_identity_cannot_write_request_or_recover_before_authorization(self):
        svc = self.service()
        await self.repo.create_package_run(package_run_id="r", package_id="demo_pkg", owner_user_id="u1",
                                           billable=True, max_reserved_credits=1000, snapshot={})
        with self.assertRaises(ApiError):
            await svc.cancel_run("demo_pkg", "r", principal=self.owner, owner_scope="alien")
        row = await self.repo.get_package_run("r")
        self.assertEqual(row.status, "running")
        self.assertIsNone(row.cancel_requested_at)
        self.assertEqual((await self.credit.get_balance_summary("u1"))[0], 9000)

    async def test_no_lease_request_returns_running_then_recovery_cancelled_once(self):
        svc = self.service()
        await self.repo.create_package_run(package_run_id="r", package_id="demo_pkg", owner_user_id="u1",
                                           billable=True, max_reserved_credits=1000, snapshot={})
        requested = await self.cancel(svc)
        self.assertEqual(requested.status, "running")
        self.assertEqual(requested.cancelReason, "first")
        self.assertEqual((await self.credit.get_balance_summary("u1"))[0], 9000)
        self.assertEqual(await svc.recover_orphaned_runs(), 1)
        self.assertEqual(await svc.recover_orphaned_runs(), 0)
        row = await self.repo.get_package_run("r")
        self.assertEqual(row.snapshot["error"], {"code": "PACKAGE_RUN_CANCELLED", "message": "first"})
        self.assertEqual((await self.credit.get_balance_summary("u1"))[0], 10000)

    async def test_active_guard_receives_request_but_unknown_or_dead_guard_is_protected(self):
        from scripts.test_backend_hotupdate_admission import _TxnFixture

        gate = AdmissionGate(_TxnFixture())
        a = self.service(admission_gate=gate)
        b = self.service(admission_gate=gate)
        started, task = await self.start(a)
        self.assertTrue(started.snapshot["releaseAdmissionGuard"])
        self.assertEqual((await self.cancel(b)).status, "running")
        await a._heartbeat_once()
        self.assertEqual((await asyncio.wait_for(task, 2)).status, "failed")
        # Lease already cleared on finalize; guard is not a running row anymore.
        # Now an expired-permit row with unexpired lease (hold note failed to persist) must refuse.
        await self.repo.create_package_run(package_run_id="stale-lease", package_id="demo_pkg", owner_user_id="u1",
                                           billable=True, max_reserved_credits=1000,
                                           snapshot={"releaseAdmissionGuard": True}, lease_owner="peer")
        with self.assertRaises(ApiError) as stale_error:
            await b.cancel_run("demo_pkg", "stale-lease", principal=self.owner, owner_scope="u1")
        self.assertEqual(stale_error.exception.code, "PACKAGE_ADMISSION_RECONCILIATION_REQUIRED")
        # Unknown child receipt without a local permit must refuse even before lease expiry.
        for rid, hold, lease_owner in (("hold", {"reason": "child_submission_unconfirmed"}, "peer"),
                                       ("dead", None, None)):
            snapshot = {"releaseAdmissionGuard": True}
            if hold:
                snapshot["admissionHold"] = hold
            await self.repo.create_package_run(package_run_id=rid, package_id="demo_pkg", owner_user_id="u1",
                                               billable=True, max_reserved_credits=1000,
                                               snapshot=snapshot, lease_owner=lease_owner)
            with self.assertRaises(ApiError) as error:
                await b.cancel_run("demo_pkg", rid, principal=self.owner, owner_scope="u1")
            self.assertEqual(error.exception.code, "PACKAGE_ADMISSION_RECONCILIATION_REQUIRED")
        self.assertEqual(await b.recover_orphaned_runs(), 0)
        # 1000 reserved for stale-lease, 1000 for hold, 1000 for dead.
        self.assertEqual((await self.credit.get_balance_summary("u1"))[0], 7000)


class PostgresTempTableCancelTests(unittest.TestCase):
    def test_migration_is_lf_and_gitattributes_pins_sql_lf(self):
        self.assertNotIn(b"\r", MIGRATION.read_bytes())
        attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
        self.assertIn("*.sql text eol=lf", attributes)

    def test_pg19_temp_table_real_sql_migration_request_filter_generation(self):
        dsn = (
            os.environ.get("ZANE_TEST_PG_DSN")
            or os.environ.get("ZANE_DATABASE_DSN")
            or "postgresql://zane_workbench@127.0.0.1:5432/zane_workbench"
        )
        try:
            asyncio.run(self._scenario(dsn), loop_factory=asyncio.SelectorEventLoop)
        except Exception as exc:
            if type(exc).__name__ == "OperationalError":
                self.skipTest(f"local PostgreSQL unavailable: {exc}")
            raise

    async def _scenario(self, dsn: str) -> None:
        import psycopg

        class SingleConnectionDb:
            def __init__(self, conn: Any) -> None:
                self.conn = conn

            @asynccontextmanager
            async def write_tx(self):
                async with self.conn.transaction():
                    async with self.conn.cursor() as cur:
                        yield cur

            read_only_tx = write_tx

        conn = await psycopg.AsyncConnection.connect(dsn, connect_timeout=5)
        try:
            async with conn.transaction():
                async with conn.cursor() as cur:
                    await cur.execute("""
                        CREATE TEMP TABLE code_package_runs (
                            package_run_id TEXT PRIMARY KEY,
                            package_id TEXT NOT NULL,
                            owner_user_id TEXT,
                            status TEXT NOT NULL,
                            max_reserved_credits BIGINT NOT NULL DEFAULT 0,
                            settled_credits BIGINT NOT NULL DEFAULT 0,
                            revision INTEGER NOT NULL DEFAULT 1,
                            snapshot_jsonb JSONB NOT NULL DEFAULT '{}'::jsonb,
                            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                            updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                            lease_owner TEXT,
                            lease_expires_at TIMESTAMPTZ,
                            heartbeat_at TIMESTAMPTZ
                        )
                    """)
            statements = [part.strip() for part in MIGRATION.read_text(encoding="utf-8").split(";") if part.strip()]
            for _ in range(2):
                async with conn.transaction():
                    async with conn.cursor() as cur:
                        for statement in statements:
                            await cur.execute(statement)
            async with conn.transaction():
                async with conn.cursor() as cur:
                    await cur.execute("""
                        SELECT attname, attnotnull FROM pg_attribute
                        WHERE attrelid = 'code_package_runs'::regclass AND attnum > 0 AND NOT attisdropped
                        ORDER BY attnum
                    """)
                    columns = await cur.fetchall()
            names = [name for name, _nullable in columns]
            new_columns = {"cancel_requested_at", "cancel_reason", "generation_id"}
            self.assertEqual(len(columns), 16)
            self.assertTrue(new_columns.issubset(names))
            self.assertTrue(all(not nullable for name, nullable in columns if name in new_columns))

            repo = PostgresPackageRepo(SingleConnectionDb(conn))
            for rid, lease in (("pr-a", "inst-a"), ("pr-b", "inst-b"), ("pr-c", "inst-a"), ("pr-d", "inst-a")):
                row = await repo.create_package_run(
                    package_run_id=rid, package_id="demo_pkg", owner_user_id="u1", billable=False,
                    max_reserved_credits=0, snapshot={"rid": rid}, lease_owner=lease,
                    lease_ttl_seconds=60, generation_id="gen_pg" if rid == "pr-a" else None,
                )
                self.assertEqual(row.generation_id, "gen_pg" if rid == "pr-a" else None)
                self.assertEqual((row.cancel_requested_at, row.cancel_reason), (None, None))
            got = await repo.get_package_run("pr-a")
            self.assertEqual(got.generation_id, "gen_pg")
            first = await repo.request_package_run_cancel("pr-a", "first")
            assert first is not None
            await repo.request_package_run_cancel("pr-b", "foreign")
            await repo.request_package_run_cancel("pr-d", "done")
            await repo.finalize_package_run("pr-d", status="completed", billable=False,
                                            actual_charged_credits=0, snapshot={"finished": True})
            later = await repo.request_package_run_cancel("pr-a", "second")
            self.assertEqual((later.cancel_requested_at, later.cancel_reason),
                             (first.cancel_requested_at, "first"))
            self.assertIsNone(await repo.request_package_run_cancel("pr-d", "late"))
            self.assertIsNone(await repo.request_package_run_cancel("missing", "x"))
            done = await repo.get_package_run("pr-d")
            self.assertEqual((done.status, done.cancel_reason, done.snapshot), ("completed", "done", {"finished": True}))
            owned = await repo.list_cancel_requested_package_runs(
                lease_owner="inst-a", package_run_ids=["pr-a", "pr-b", "pr-c", "pr-d", "missing"])
            self.assertEqual([row.package_run_id for row in owned], ["pr-a"])
            self.assertEqual((owned[0].cancel_reason, owned[0].generation_id), ("first", "gen_pg"))
            self.assertEqual(await repo.list_cancel_requested_package_runs(lease_owner="inst-a", package_run_ids=[]), [])
        finally:
            await conn.rollback()
            await conn.close()


class InstantWorker:
    async def invoke(self, method, payload, *, timeout_seconds, callbacks):
        await asyncio.sleep(0)
        return {"result": {"outputs": {"ok": True}}}


class GenerationSeamTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.packages = _make_package_dir(self.root / "packages")
        self.data = self.root / "data"
        self.data.mkdir()
        self.settings = BackendSettings(source_root=ROOT, data_dir=self.data, release_id="seam")
        self.run_store = MemoryRunStore()
        self.principal = Principal(user_id="u1", username="admin", role="admin", enabled=True)

    def context(self, generation_id: str | None = None) -> GenerationBuildContext:
        kwargs = {} if generation_id is None else {"generation_id": generation_id}
        return GenerationBuildContext(
            settings=self.settings, generation_settings=self.settings, db=None,
            run_store=self.run_store, scheduler=ResourceScheduler(), cancel_registry=None,
            data_dir=self.data, packages_root=self.packages, assets_root=None,
            bun_executable=None, static_proxy=None, frontend_ready=True,
            secure_cookies=False, trusted_origin=None, **kwargs,
        )

    async def run_started(self, context: GenerationBuildContext, generation_id: str | None,
                          run_id: str) -> None:
        services = build_services(context)
        svc = services["package_service"]
        svc._worker = InstantWorker()
        self.addAsyncCleanup(svc.shutdown)
        self.assertEqual(svc._generation_id, generation_id)
        started = await svc.start_run(
            "demo_pkg", StartPackageRunRequest(packageRunId=run_id, asyncMode=True),
            principal=self.principal, enforce_package_acl=False,
        )
        self.assertEqual(started.generationId, generation_id)
        task = svc._active_tasks[run_id]
        await asyncio.wait_for(asyncio.shield(task), 2)
        stored = await svc._repo.get_package_run(run_id)
        self.assertEqual(stored.generation_id, generation_id)
        final = await svc.get_run("demo_pkg", run_id, principal=self.principal, owner_scope=None)
        self.assertEqual(final.generationId, generation_id)
        self.assertEqual(final.status, "completed")
        self.assertIsNone(final.cancelRequestedAt)
        self.assertIsNone(final.cancelReason)

    async def test_host_build_bundle_threads_each_build_generation_id_to_service(self):
        import types

        from backend.hotupdate.host import RuntimeHost
        from backend.runtime.build import build_generation

        source = self.root / "src"
        source.mkdir()
        snap_dir = self.root / "snapshots" / "s1"
        (snap_dir / "backend" / "migrations").mkdir(parents=True)
        (snap_dir / "scene-packages").mkdir()
        import hashlib
        import json as _json
        (snap_dir / "package.json").write_text('{"name":"f","private":true,"version":"0.0.1"}', encoding="utf-8")
        (snap_dir / "backend" / "migrations" / "0001.sql").write_text("SELECT 1", encoding="utf-8")
        (snap_dir / "manifest.json").write_text(_json.dumps({
            "sourceSha": "sha-seam", "releaseId": "r1", "provenanceMode": "dev",
            "files": {p.relative_to(snap_dir).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in snap_dir.rglob("*") if p.is_file() and p.name != "manifest.json"},
        }), encoding="utf-8")
        seen_contexts = []

        def build_from_context(context):
            seen_contexts.append(context)
            services = build_services(context)
            return {
                "admin_app": object(), "public_app": object(),
                "executor": object(), "services": services,
                "close": lambda: None,
            }

        host = RuntimeHost(
            settings=self.settings, db=None, run_store=self.run_store,
            scheduler=ResourceScheduler(), cancel_registry=None,
            packages_root=self.packages,
        )
        from contextlib import ExitStack
        with ExitStack() as stack:
            stack.enter_context(patch("backend.hotupdate.host.load_manifest", return_value=types.SimpleNamespace(
                source_sha="sha-seam")))
            stack.enter_context(patch("backend.hotupdate.host.verify_snapshot"))
            stack.enter_context(patch.object(RuntimeHost, "_check_provenance", return_value=None))
            fake_loader = type("L", (), {
                "load_build_module": lambda self: types.SimpleNamespace(build_generation=build_from_context),
                "unload": lambda self: None,
            })()
            stack.enter_context(patch.object(RuntimeHost, "_loader", return_value=fake_loader))
            b1 = host._build_bundle(snap_dir, release_id="r1", expected_sha="sha-seam", generation_id="gen_h1")
            b2 = host._build_bundle(snap_dir, release_id="r2", expected_sha="sha-seam", generation_id="gen_h2")
        for b in (b1, b2):
            b.close_once()
        self.assertEqual([c.generation_id for c in seen_contexts], ["gen_h1", "gen_h2"])
        for ctx, gen_id in zip(seen_contexts, ("gen_h1", "gen_h2")):
            built = build_generation(ctx)
            self.assertEqual(built["services"]["package_service"]._generation_id, gen_id)
            await built["services"]["package_service"].shutdown()

    async def test_context_default_is_none_and_two_generations_persist_their_own_ids(self):
        default_context = self.context()
        self.assertIsNone(default_context.generation_id)
        await self.run_started(default_context, None, "run-default")
        await self.run_started(self.context("gen_alpha"), "gen_alpha", "run-alpha")
        await self.run_started(self.context("gen_beta"), "gen_beta", "run-beta")


class StructuredContractTests(unittest.TestCase):
    """AST structural checks: verify wiring and filters structurally, not whole-file substrings."""

    @staticmethod
    def _tree(path: str):
        import ast
        return ast.parse((ROOT / path).read_text(encoding="utf-8"))

    @staticmethod
    def _method(tree, cls_name, method_name):
        import ast
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == cls_name:
                for item in node.body:
                    if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef) and item.name == method_name:
                        return item
        raise AssertionError(f"missing {cls_name}.{method_name}")

    def test_repo_both_implementations_and_protocol_match_interfaces(self):
        import ast
        tree = self._tree("backend/domains/packages/repo.py")
        for cls_name in ("PackageRepository", "MemoryPackageRepo", "PostgresPackageRepo"):
            for method in ("create_package_run", "request_package_run_cancel", "list_cancel_requested_package_runs"):
                fn = self._method(tree, cls_name, method)
                names = [a.arg for a in fn.args.kwonlyargs]
                if method == "create_package_run":
                    self.assertIn("generation_id", names, cls_name)
                    self.assertIn("lease_owner", names, cls_name)
                elif method == "list_cancel_requested_package_runs":
                    self.assertIn("lease_owner", names, cls_name)
                    self.assertIn("package_run_ids", names, cls_name)
        run_cols = next(node.value for node in tree.body
                        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "_RUN_COLUMNS" for t in node.targets))
        joined_cols = "".join(c.value for c in ast.walk(run_cols) if isinstance(c, ast.Constant))
        self.assertEqual(len([c.strip() for c in joined_cols.split(",")]), 16)

    def test_service_cancel_persists_before_task_cancel_and_heartbeat_filters_owner(self):
        import ast
        svc_tree = self._tree("backend/domains/packages/service.py")
        cancel_fn = self._method(svc_tree, "CodePackageService", "cancel_run")
        calls = [(type(n).__name__, n) for n in ast.walk(cancel_fn) if isinstance(n, ast.Call)]
        req_call = next(n for _, n in calls if isinstance(n.func, ast.Attribute) and n.func.attr == "request_package_run_cancel")
        task_cancels = [n for _, n in calls if isinstance(n.func, ast.Attribute) and n.func.attr == "cancel"
                        and isinstance(n.func.value, ast.Name) and n.func.value.id == "task"]
        self.assertEqual(len(task_cancels), 1)
        # The request call is evaluated lexically before task.cancel() in the function body.
        self.assertLess(cancel_fn.body.index(next(s for s in cancel_fn.body if any(x is req_call for x in ast.walk(s)))),
                        cancel_fn.body.index(next(s for s in cancel_fn.body if any(x is task_cancels[0] for x in ast.walk(s)))))
        # cancel_run never calls finalize_package_run directly on a foreign run.
        self.assertFalse([n for n in ast.walk(cancel_fn) if isinstance(n, ast.Attribute) and n.attr == "finalize_package_run"])
        hb = self._method(svc_tree, "CodePackageService", "_heartbeat_once")
        owner_queries = [n for n in ast.walk(hb) if isinstance(n, ast.Attribute) and n.attr == "list_cancel_requested_package_runs"]
        self.assertEqual(len(owner_queries), 1)

    def test_host_forwards_build_call_generation_id_into_context(self):
        import ast
        host_tree = self._tree("backend/hotupdate/host.py")
        build_bundle = self._method(host_tree, "RuntimeHost", "_build_bundle")
        ctx_calls = [n for n in ast.walk(build_bundle)
                     if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "_build_context"]
        self.assertEqual(len(ctx_calls), 1)
        kw = {k.arg: k.value for k in ctx_calls[0].keywords if k.arg is not None}
        self.assertIn("generation_id", kw)
        self.assertIsInstance(kw["generation_id"], ast.Name)
        self.assertEqual(kw["generation_id"].id, "generation_id")


if __name__ == "__main__":
    unittest.main()
