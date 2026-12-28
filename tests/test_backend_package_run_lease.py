"""Unit tests for P0-1 scene package run DB leases, heartbeats, and lease-expiry orphan sweep."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from backend.domains.credits.repo import MemoryCreditRepo
from backend.domains.packages.repo import MemoryPackageRepo, PostgresPackageRepo
from backend.domains.packages.service import (
    _LEASE_HEARTBEAT_SECONDS,
    _LEASE_TTL_SECONDS,
    _ORPHAN_SWEEP_INTERVAL_SECONDS,
    CodePackageService,
)


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class MemoryPackageLeaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_stores_lease_fields_with_ttl(self) -> None:
        clock = _Clock()
        repo = MemoryPackageRepo(clock=clock)
        row = await repo.create_package_run(
            package_run_id="r1",
            package_id="pkg",
            owner_user_id="u1",
            billable=False,
            max_reserved_credits=0,
            snapshot={},
            lease_owner="inst-a",
            lease_ttl_seconds=60,
        )
        self.assertEqual(row.lease_owner, "inst-a")
        self.assertIsNotNone(row.lease_expires_at)
        self.assertIsNotNone(row.heartbeat_at)
        assert row.lease_expires_at is not None and row.heartbeat_at is not None
        expected_expiry = clock.now + timedelta(seconds=60)
        self.assertAlmostEqual(( _parse_iso(row.lease_expires_at) - expected_expiry).total_seconds(), 0, delta=1)
        self.assertAlmostEqual((_parse_iso(row.heartbeat_at) - clock.now).total_seconds(), 0, delta=1)

    async def test_renew_only_extends_own_running_leases(self) -> None:
        clock = _Clock()
        repo = MemoryPackageRepo(clock=clock)
        for rid, owner in (("r-own", "inst-a"), ("r-other", "inst-b"), ("r-fin", "inst-a")):
            await repo.create_package_run(
                package_run_id=rid, package_id="pkg", owner_user_id="u1",
                billable=False, max_reserved_credits=0, snapshot={},
                lease_owner=owner, lease_ttl_seconds=60,
            )
        await repo.finalize_package_run(
            "r-fin", status="completed", billable=False, actual_charged_credits=0, snapshot={}
        )
        before_own = await repo.get_package_run("r-own")
        before_other = await repo.get_package_run("r-other")
        clock.advance(20)

        # Another instance's owner cannot renew rows owned by inst-a or inst-b mix.
        cross = await repo.renew_package_run_leases(
            lease_owner="inst-a", package_run_ids=["r-other"], lease_ttl_seconds=60
        )
        self.assertEqual(cross, 0)

        renewed = await repo.renew_package_run_leases(
            lease_owner="inst-a",
            package_run_ids=["r-own", "r-other", "r-fin", "missing"],
            lease_ttl_seconds=60,
        )
        self.assertEqual(renewed, 1)
        after_own = await repo.get_package_run("r-own")
        after_other = await repo.get_package_run("r-other")
        assert before_own is not None and after_own is not None
        assert before_other is not None and after_other is not None
        assert before_own.heartbeat_at is not None and after_own.heartbeat_at is not None
        assert before_own.lease_expires_at is not None and after_own.lease_expires_at is not None
        self.assertGreater(_parse_iso(after_own.heartbeat_at), _parse_iso(before_own.heartbeat_at))
        self.assertGreater(_parse_iso(after_own.lease_expires_at), _parse_iso(before_own.lease_expires_at))
        self.assertEqual(after_other.lease_expires_at, before_other.lease_expires_at)

    async def test_finalize_clears_lease_owner_and_expiry_keeps_heartbeat(self) -> None:
        clock = _Clock()
        repo = MemoryPackageRepo(clock=clock)
        created = await repo.create_package_run(
            package_run_id="r-fin", package_id="pkg", owner_user_id="u1",
            billable=False, max_reserved_credits=0, snapshot={},
            lease_owner="inst-a", lease_ttl_seconds=60,
        )
        fin = await repo.finalize_package_run(
            "r-fin", status="completed", billable=False, actual_charged_credits=0, snapshot={}
        )
        self.assertIsNone(fin.lease_owner)
        self.assertIsNone(fin.lease_expires_at)
        self.assertEqual(fin.heartbeat_at, created.heartbeat_at)

    async def test_list_expired_returns_expired_and_null_lease_only(self) -> None:
        clock = _Clock()
        repo = MemoryPackageRepo(clock=clock)
        # Unexpired lease
        await repo.create_package_run(
            package_run_id="r-live", package_id="pkg", owner_user_id=None,
            billable=False, max_reserved_credits=0, snapshot={},
            lease_owner="inst-a", lease_ttl_seconds=60,
        )
        # Short lease that will expire
        await repo.create_package_run(
            package_run_id="r-exp", package_id="pkg", owner_user_id=None,
            billable=False, max_reserved_credits=0, snapshot={},
            lease_owner="inst-b", lease_ttl_seconds=10,
        )
        clock.advance(5)
        # Legacy row without lease_owner -> lease_expires_at IS NULL
        await repo.create_package_run(
            package_run_id="r-null", package_id="pkg", owner_user_id=None,
            billable=False, max_reserved_credits=0, snapshot={},
        )
        # Finalized expired run must not be listed (status filter)
        await repo.create_package_run(
            package_run_id="r-done-exp", package_id="pkg", owner_user_id=None,
            billable=False, max_reserved_credits=0, snapshot={},
            lease_owner="inst-b", lease_ttl_seconds=10,
        )
        await repo.finalize_package_run(
            "r-done-exp", status="failed", billable=False, actual_charged_credits=0, snapshot={}
        )
        clock.advance(10)  # t = +15s: r-exp expired, r-live still valid

        rows = await repo.list_expired_package_runs(limit=100)
        self.assertEqual([r.package_run_id for r in rows], ["r-exp", "r-null"])
        limited = await repo.list_expired_package_runs(limit=1)
        self.assertEqual(len(limited), 1)


class ServiceOrphanLeaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_orphan_recovery_reclaims_expired_and_null_leases_but_keeps_live_peer(self) -> None:
        clock = _Clock()
        credit_repo = MemoryCreditRepo()
        await credit_repo.apply_delta(
            user_id="u1", delta_units=10000, kind="grant", ref_type="test",
            ref_id="init", idempotency_key="init:u1", actor_user_id="u1", note="init",
        )
        repo = MemoryPackageRepo(credit_repo=credit_repo, clock=clock)
        svc_a = CodePackageService(repo)
        svc_a._clock = clock

        # Live lease owned by another instance (must survive).
        await repo.create_package_run(
            package_run_id="peer-live", package_id="pkg", owner_user_id="u1",
            billable=True, max_reserved_credits=1000, snapshot={},
            lease_owner="inst-peer", lease_ttl_seconds=60,
        )
        # Expired lease owned by dead instance (must be reclaimed).
        await repo.create_package_run(
            package_run_id="dead-exp", package_id="pkg", owner_user_id="u1",
            billable=True, max_reserved_credits=1000, snapshot={},
            lease_owner="inst-dead", lease_ttl_seconds=10,
        )
        # Legacy NULL lease row (must be reclaimed).
        await repo.create_package_run(
            package_run_id="legacy-null", package_id="pkg", owner_user_id=None,
            billable=False, max_reserved_credits=0, snapshot={},
        )
        clock.advance(30)  # dead-exp expired at +10s; peer-live still valid until +60s

        with patch("backend.domains.packages.service.log") as mock_log:
            recovered = await svc_a.recover_orphaned_runs()

        self.assertEqual(recovered, 2)
        peer = await repo.get_package_run("peer-live")
        dead = await repo.get_package_run("dead-exp")
        legacy = await repo.get_package_run("legacy-null")
        assert peer is not None and dead is not None and legacy is not None
        self.assertEqual(peer.status, "running")
        self.assertEqual(dead.status, "failed")
        self.assertEqual(dead.snapshot["error"]["code"], "PACKAGE_INTERRUPTED_ON_RESTART")
        self.assertEqual(legacy.status, "failed")
        self.assertEqual(legacy.snapshot["error"]["code"], "PACKAGE_INTERRUPTED_ON_RESTART")
        # dead-exp refund returned its 1000 of the 2000 reserved -> balance 9000, peer keeps 1000 reserved.
        bal, _, _ = await credit_repo.get_balance_summary("u1")
        self.assertEqual(bal, 9000)
        events = [c.args[1] for c in mock_log.call_args_list if len(c.args) >= 2]
        self.assertIn("package.run.orphan_recovered", events)

    async def test_orphan_recovery_skips_active_tasks_and_release_guard(self) -> None:
        clock = _Clock()
        repo = MemoryPackageRepo(clock=clock)
        svc = CodePackageService(repo)
        for rid, snap in (
            ("active-exp", {}),
            ("guard-exp", {"releaseAdmissionGuard": True}),
            ("plain-exp", {}),
        ):
            await repo.create_package_run(
                package_run_id=rid, package_id="pkg", owner_user_id=None,
                billable=False, max_reserved_credits=0, snapshot=snap,
                lease_owner="dead", lease_ttl_seconds=10,
            )
        clock.advance(20)

        async def _hang() -> None:
            await asyncio.sleep(60)

        task = asyncio.create_task(_hang())
        svc._active_tasks["active-exp"] = task
        try:
            recovered = await svc.recover_orphaned_runs()
            self.assertEqual(recovered, 1)
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def test_ensure_orphans_recovered_throttles_by_monotonic_clock(self) -> None:
        repo = MemoryPackageRepo()
        svc = CodePackageService(repo)
        with patch.object(svc, "recover_orphaned_runs", new=AsyncMock(return_value=0)) as mock_rec:
            with patch("backend.domains.packages.service.time.monotonic", return_value=1000.0):
                await svc._ensure_orphans_recovered()
                await svc._ensure_orphans_recovered()
                self.assertEqual(mock_rec.await_count, 1)
            with patch("backend.domains.packages.service.time.monotonic", return_value=1000.0 + _ORPHAN_SWEEP_INTERVAL_SECONDS + 1):
                await svc._ensure_orphans_recovered()
                self.assertEqual(mock_rec.await_count, 2)


class HeartbeatTests(unittest.IsolatedAsyncioTestCase):
    async def test_heartbeat_once_renews_only_unfinished_active_tasks(self) -> None:
        repo = MemoryPackageRepo()
        svc = CodePackageService(repo)
        renew_mock = AsyncMock(return_value=1)
        repo.renew_package_run_leases = renew_mock  # type: ignore[method-assign]

        async def _hang() -> None:
            await asyncio.sleep(60)

        t1 = asyncio.create_task(_hang())
        t2 = asyncio.create_task(_hang())
        t_done = asyncio.create_task(asyncio.sleep(0))
        await t_done
        svc._active_tasks.update({"run-1": t1, "run-2": t2, "done": t_done})
        try:
            await svc._heartbeat_once()
            self.assertEqual(renew_mock.await_count, 1)
            kwargs = renew_mock.await_args.kwargs
            self.assertEqual(kwargs["lease_owner"], svc._lease_owner)
            self.assertEqual(sorted(kwargs["package_run_ids"]), ["run-1", "run-2"])
            self.assertEqual(kwargs["lease_ttl_seconds"], _LEASE_TTL_SECONDS)

            # Empty active set must not call repo at all.
            t1.cancel()
            t2.cancel()
            for t in (t1, t2):
                try:
                    await t
                except asyncio.CancelledError:
                    pass
            svc._active_tasks.clear()
            renew_mock.reset_mock()
            self.assertEqual(await svc._heartbeat_once(), 0)
            renew_mock.assert_not_awaited()
        finally:
            for t in (t1, t2):
                if not t.done():
                    t.cancel()

    async def test_heartbeat_loop_survives_renew_failure_and_logs_warn(self) -> None:
        repo = MemoryPackageRepo()
        svc = CodePackageService(repo)
        calls = 0

        async def _flaky_once() -> int:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("db temporarily unavailable")
            return 1

        sleeps = 0

        async def _fake_sleep(_seconds: float) -> None:
            nonlocal sleeps
            sleeps += 1
            if sleeps >= 3:
                raise asyncio.CancelledError()

        with patch.object(svc, "_heartbeat_once", side_effect=_flaky_once), \
             patch("backend.domains.packages.service.asyncio.sleep", side_effect=_fake_sleep), \
             patch("backend.domains.packages.service.log") as mock_log:
            svc._ensure_heartbeat_task()
            task = svc._heartbeat_task
            self.assertIsNotNone(task)
            assert task is not None
            self.assertEqual(task.get_name(), "pkg-lease-heartbeat")
            try:
                await task
            except asyncio.CancelledError:
                pass

        self.assertGreaterEqual(calls, 2, "heartbeat loop must continue after a renew failure")
        warn_events = [
            c.args[1] for c in mock_log.call_args_list
            if c.args and c.args[0] == "warn" and len(c.args) >= 2
        ]
        self.assertIn("package.lease.renew_failed", warn_events)
        self.assertEqual(_LEASE_HEARTBEAT_SECONDS, 10)
        self.assertEqual(_LEASE_TTL_SECONDS, 60)
        self.assertEqual(_ORPHAN_SWEEP_INTERVAL_SECONDS, 60)

    async def test_shutdown_stops_heartbeat_and_is_idempotent(self) -> None:
        repo = MemoryPackageRepo()
        svc = CodePackageService(repo)
        svc._ensure_heartbeat_task()
        task = svc._heartbeat_task
        self.assertIsNotNone(task)
        assert task is not None
        self.assertFalse(task.done())

        await svc.shutdown()
        self.assertIsNone(svc._heartbeat_task)
        self.assertTrue(task.done())

        # Second call must be a no-op instead of raising on a missing task.
        await svc.shutdown()
        self.assertIsNone(svc._heartbeat_task)

        # Never-started service: shutdown is still safe.
        fresh = CodePackageService(MemoryPackageRepo())
        await fresh.shutdown()


class _FakeCursor:
    def __init__(self, rows: list[tuple]) -> None:
        self.rows = list(rows)
        self.calls: list[tuple[str, tuple | None]] = []
        self.rowcount = 3

    async def execute(self, sql: str, params: tuple | None = None) -> None:
        self.calls.append((sql, params))

    async def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    async def fetchall(self):
        out, self.rows = self.rows, []
        return out


class _FakeDb:
    def __init__(self, cur: _FakeCursor) -> None:
        self._cur = cur

    @asynccontextmanager
    async def write_tx(self):
        yield self._cur

    @asynccontextmanager
    async def read_only_tx(self):
        yield self._cur


def _row_tuple(status: str = "running") -> tuple:
    now = datetime(2026, 12, 26, tzinfo=timezone.utc)
    owner = "inst-a" if status == "running" else None
    expiry = now if status == "running" else None
    return (
        "pr-1", "pkg", "u1", status, 0, 0, 1, {}, now, now,
        owner, expiry, now, None, None, None,
    )


class PostgresPackageLeaseSqlTests(unittest.IsolatedAsyncioTestCase):
    async def test_insert_and_select_and_returning_include_lease_columns(self) -> None:
        cur = _FakeCursor([_row_tuple()])
        repo = PostgresPackageRepo(_FakeDb(cur))  # type: ignore[arg-type]
        row = await repo.create_package_run(
            package_run_id="pr-1", package_id="pkg", owner_user_id="u1",
            billable=False, max_reserved_credits=0, snapshot={},
            lease_owner="inst-a", lease_ttl_seconds=60,
        )
        self.assertEqual(row.lease_owner, "inst-a")
        self.assertIsNotNone(row.lease_expires_at)
        self.assertIsNotNone(row.heartbeat_at)
        insert_sql = cur.calls[0][0]
        for col in ("lease_owner", "lease_expires_at", "heartbeat_at"):
            self.assertIn(col, insert_sql.split("VALUES")[0])
            self.assertIn(col, insert_sql.split("RETURNING")[1])

        # get / list / hold / finalize / create_private_ledger SQL lists must stay 16-wide for _run.
        cur2 = _FakeCursor([_row_tuple(), _row_tuple(), _row_tuple()])
        repo2 = PostgresPackageRepo(_FakeDb(cur2))  # type: ignore[arg-type]
        await repo2.get_package_run("pr-1")
        self.assertEqual(len(cur2.calls[0][0].split("FROM")[0].split(",")), 16)

        cur3 = _FakeCursor([_row_tuple(), _row_tuple("completed")])
        repo3 = PostgresPackageRepo(_FakeDb(cur3))  # type: ignore[arg-type]
        fin = await repo3.finalize_package_run(
            "pr-1", status="completed", billable=False, actual_charged_credits=0, snapshot={}
        )
        self.assertIsNone(fin.lease_owner)
        update_sqls = [s for s, _ in cur3.calls if "UPDATE code_package_runs" in s]
        self.assertEqual(len(update_sqls), 1)
        self.assertIn("lease_owner = NULL", update_sqls[0])
        self.assertIn("lease_expires_at = NULL", update_sqls[0])
        self.assertNotIn("lease_owner = %s", update_sqls[0])

    async def test_renew_sql_scopes_by_lease_owner_and_running_and_returns_rowcount(self) -> None:
        cur = _FakeCursor([])
        repo = PostgresPackageRepo(_FakeDb(cur))  # type: ignore[arg-type]
        count = await repo.renew_package_run_leases(
            lease_owner="inst-a", package_run_ids=["pr-1", "pr-2"], lease_ttl_seconds=60
        )
        self.assertEqual(count, 3)
        sql, params = cur.calls[0]
        self.assertIn("lease_owner = %s", sql)
        self.assertIn("package_run_id = ANY(%s)", sql)
        self.assertIn("status = 'running'", sql)
        self.assertIn("heartbeat_at = clock_timestamp()", sql)
        self.assertIn("lease_expires_at = clock_timestamp() + (%s * interval '1 second')", sql)
        self.assertEqual(params, (60, "inst-a", ["pr-1", "pr-2"]))

    async def test_list_expired_sql_filters_running_and_expired_or_null(self) -> None:
        cur = _FakeCursor([_row_tuple()])
        repo = PostgresPackageRepo(_FakeDb(cur))  # type: ignore[arg-type]
        rows = await repo.list_expired_package_runs(limit=100)
        self.assertEqual(len(rows), 1)
        sql, params = cur.calls[0]
        self.assertIn("status = 'running'", sql)
        self.assertIn("lease_expires_at IS NULL OR lease_expires_at < clock_timestamp()", sql)
        self.assertIn("ORDER BY created_at ASC, package_run_id ASC LIMIT %s", sql)
        self.assertEqual(params, (100,))

    async def test_orphan_skips_when_all_100_expired_rows_are_guarded(self) -> None:
        repo = MemoryPackageRepo()
        svc = CodePackageService(repo)
        for i in range(205):
            await repo.create_package_run(
                package_run_id=f"guard-{i:03d}", package_id="pkg", owner_user_id=None,
                billable=False, max_reserved_credits=0,
                snapshot={"releaseAdmissionGuard": True},
                lease_owner=None, lease_ttl_seconds=60,
            )
        await repo.create_package_run(
            package_run_id="reclaim-me", package_id="pkg", owner_user_id=None,
            billable=False, max_reserved_credits=0, snapshot={},
        )
        recovered = await asyncio.wait_for(svc.recover_orphaned_runs(), timeout=5)
        self.assertEqual(recovered, 1)


class _RecordingPackageRepo(MemoryPackageRepo):
    """Memory repo that records the lease kwargs the service actually sends."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.create_kwargs: list[dict[str, object]] = []

    async def create_package_run(self, **kwargs: object):  # type: ignore[override]
        self.create_kwargs.append(dict(kwargs))
        return await super().create_package_run(**kwargs)  # type: ignore[arg-type]


def _write_demo_package(root: Path) -> Path:
    pkg_dir = root / "demo_pkg"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "index.mjs").write_text("export default function() { return {}; }\n", encoding="utf-8")
    (pkg_dir / "package.json").write_text(
        json.dumps(
            {
                "name": "demo_pkg",
                "zaneScenePackage": {
                    "id": "demo_pkg",
                    "title": "Demo Package",
                    "version": "1.0.0",
                    "entry": "index.mjs",
                    "pricing": {"base": 0},
                    "inputs": [{"key": "prompt", "type": "text"}],
                },
            }
        ),
        encoding="utf-8",
    )
    return pkg_dir


class _InstantWorker:
    async def invoke(self, method, payload, *, timeout_seconds, callbacks):  # noqa: ANN001
        await asyncio.sleep(0)
        return {"result": {"outputs": {"ok": True}}}


class StartRunLeaseWiringTests(unittest.IsolatedAsyncioTestCase):
    """Locks the seam: _start_run must hand its own lease id to the repo and start the heartbeat."""

    async def test_start_run_passes_lease_owner_and_starts_heartbeat(self) -> None:
        from backend.core.security import Principal
        from backend.domains.packages.models import StartPackageRunRequest

        with tempfile.TemporaryDirectory() as tmp:
            _write_demo_package(Path(tmp))
            repo = _RecordingPackageRepo()
            svc = CodePackageService(repo, packages_root=Path(tmp), js_worker=_InstantWorker())  # type: ignore[arg-type]
            principal = Principal(
                user_id="u1", username="alice", role="user", enabled=True, package_ids=("demo_pkg",)
            )
            try:
                started = await svc.start_run(
                    "demo_pkg",
                    StartPackageRunRequest(packageRunId="lease-seam-1", inputs={"prompt": "hi"}, asyncMode=True),
                    principal=principal,
                    enforce_package_acl=True,
                )
                self.assertEqual(started.status, "running")

                self.assertEqual(len(repo.create_kwargs), 1)
                sent = repo.create_kwargs[0]
                self.assertEqual(sent["lease_owner"], svc._lease_owner)
                self.assertEqual(sent["lease_ttl_seconds"], _LEASE_TTL_SECONDS)
                self.assertIsNotNone(svc._heartbeat_task, "start_run must lazily start the lease heartbeat")

                row = await repo.get_package_run("lease-seam-1")
                self.assertIsNotNone(row)
                assert row is not None
                self.assertEqual(row.lease_owner, svc._lease_owner)
            finally:
                await svc.shutdown()


if __name__ == "__main__":
    unittest.main()
