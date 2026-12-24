"""Admission state-machine and real service entry regressions with a serialized DB fixture."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx

from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.credits.repo import MemoryCreditRepo
from backend.domains.packages.models import RunTaskHookRequest, StartPackageRunRequest
from backend.domains.packages.repo import MemoryPackageRepo, PostgresPackageRepo
from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import CodePackageService
from backend.domains.settings.repo import PostgresSettingsRepo
from backend.domains.runs.models import ExecuteRerunRequest
from backend.domains.runs.service import RunService
from backend.engine.dispatcher import RunDispatcher
from backend.engine.queue import PostgresRunStore
from backend.hotupdate.admission import AdmissionGate, WriterProofRejected
from backend.hotupdate.control import create_control_app
from backend.hotupdate.host import RuntimeHost
from backend.js_worker.client import BunJsWorkerClient
from scripts.test_package_stability import _FakeWorker, _make_package_dir


_SOURCE_SHA = "a" * 40

class _TxnFixture:
    """Models exclusive ordering, not PostgreSQL lock modes or durability."""
    def __init__(self) -> None:
        self.row = ("open", 0, None)
        self.db_busy = (False, False, False)
        self.drain_counts = (0, 0, 0, 0)
        self.parents = {}
        self.actions = []
        self.lock = asyncio.Lock()
        self.read_broken = False
        self.ack_lost = False
        self.before_tx_exit = None
        self.claim_projection = None
        self.runs = {}
        self.parent_snapshots = {}
        self.admission_table = True
        self.foundation_table = True
        self.run_ack_lost = False
        self.revoke_before_claim = None
        self.hook_receipts = set()
        self.hook_ack_lost = False

    @asynccontextmanager
    async def write_tx(self):
        async with self.lock:
            cur = _Cursor(self)
            yield cur
            if cur.pending is not None:
                self.row = cur.pending
                if self.ack_lost:
                    self.ack_lost = False
                    raise OSError("fixture commit acknowledgement unavailable")
            if self.before_tx_exit is not None:
                self.before_tx_exit()
            self.runs.update(cur.run_changes)
            self.hook_receipts |= cur.hook_inserts
            self.hook_receipts -= cur.hook_deletes
            if cur.hook_inserts and self.hook_ack_lost:
                self.hook_ack_lost = False
                raise OSError("simulated durable hook commit acknowledgement loss")
            if cur.inserted and self.run_ack_lost:
                self.run_ack_lost = False
                raise OSError("fixture lost commit ACK after persisting child run")

    @asynccontextmanager
    async def read_only_tx(self):
        async with self.write_tx() as cur:
            yield cur


class _Cursor:
    def __init__(self, db) -> None:
        self.db = db
        self.result = None
        self.pending = None
        self.run_changes = {}
        self.inserted = False
        self.hook_inserts = set()
        self.hook_deletes = set()

    async def execute(self, query, params=None):
        statement = " ".join(query.split())
        self.db.actions.append((statement, params))
        if "SELECT phase, epoch, operation_id" in statement:
            if self.db.read_broken:
                raise OSError("fixture database unavailable")
            if not self.db.admission_table:
                raise OSError("fixture's 0001 database has no 0005 admission table")
            self.result = self.db.row
        elif statement.startswith("UPDATE release_work_admission"):
            self.pending = tuple(params)
            self.result = (params[1],)
        elif statement.startswith("SELECT 1 FROM code_package_runs"):
            self.result = (1,) if self.db.parents.get(params[0]) == ("running", params[1]) else None
        elif statement.startswith("SELECT (SELECT count(*) FROM runs"):
            self.result = (*self.db.drain_counts, len(self.db.hook_receipts))
        elif statement.startswith("SELECT EXISTS"):
            self.result = (*self.db.db_busy, bool(self.db.hook_receipts))
        elif statement.startswith("INSERT INTO system_settings"):
            self.hook_inserts.add(params[0])
            self.result = None
        elif statement.startswith("DELETE FROM system_settings"):
            self.hook_deletes.add(params[0])
            self.result = (params[0],) if params[0] in self.db.hook_receipts else None
        elif statement.startswith("SELECT setting_key, revision, value_jsonb, updated_at FROM system_settings"):
            self.result = [(key, 1, {}, None) for key in self.db.hook_receipts
                           if not ("NOT starts_with(setting_key, %s)" in statement and key.startswith(params[1]))]
        elif statement.startswith("SELECT 1 FROM runs WHERE claim_token"):
            self.result = None
        elif statement.startswith("SELECT 1 FROM runs WHERE run_id"):
            self.result = (1,) if params[0] in self.db.runs else None
        elif statement.startswith("SELECT COUNT(*)::bigint FROM runs"):
            self.result = (0,)
        elif statement.startswith("INSERT INTO runs"):
            a, b, c, version, owner, parent, resumed, rerun, steps, reserve, submission, snapshot = params
            self.result = [a, b, c, version, owner, parent, resumed, rerun, "queued", None, None, None,
                           steps, 0, reserve, 0, 1, json.loads(submission), json.loads(snapshot),
                           "2026-12-23T00:00:00Z", "2026-12-23T00:00:00Z"]
            self.run_changes[a] = self.result
            self.inserted = True
        elif statement.startswith("SELECT run_id, project_key, scene_id"):
            self.result = self.db.runs.get(params[0])
        elif statement.startswith("SELECT COALESCE(MAX(sequence), -1)"):
            self.result = (0,)
        elif statement.startswith(("INSERT INTO run_events", "INSERT INTO run_transition_journal",
                                   "SELECT subscription_id, statuses_jsonb")):
            self.result = []
        elif statement.startswith("SELECT r.run_id, r.package_run_id"):
            if not self.db.foundation_table:
                raise OSError("fixture cannot read the 0001 package run table")
            self.result = self.db.claim_projection or self._claim_projected(statement, params)
            if self.db.revoke_before_claim is not None:
                self.db.revoke_before_claim()
        elif statement.startswith("SELECT run_id FROM runs"):
            # The original ungated SQL deliberately models the bug in RED.
            self.result = next(((r[0],) for r in self.db.runs.values()
                                if r[1] == params[0] and r[8] == "queued"), None)
        elif statement.startswith("UPDATE runs SET status = 'running'"):
            row = self.db.runs.get(str(params[2]))
            self.result = None
            if row is not None and row[8] == "queued":
                self.result = list(row)
                self.result[8:11] = ["running", params[0], "2026-12-23T00:00:30Z"]
                self.result[16] += 1
                self.run_changes[row[0]] = self.result
        else:
            raise AssertionError(f"unexpected write or query: {statement}")


    def _claim_projected(self, statement, params):
        project, live = params
        for row in self.db.runs.values():
            if row[1] != project or row[8] != "queued":
                continue
            parent = row[5]
            parent_snapshot = self.db.parent_snapshots.get(parent, {})
            marked_parent = "releaseAdmissionGuard" in parent_snapshot or "admissionHold" in parent_snapshot
            is_child = "releaseChildAdmission" in row[18]
            lineage_only = row[7] is not None and "rerun_from_run_id IS NULL" in statement
            protected = is_child or (marked_parent and not lineage_only)
            if protected and not (
                parent in live and self.db.parents.get(parent) == ("running", row[4])
                and parent_snapshot.get("releaseAdmissionGuard") is True and "admissionHold" not in parent_snapshot
                and (not is_child or row[18].get("releaseChildAdmission") == parent)
            ):
                continue
            return row[0], parent, protected
        return None

    async def fetchall(self):
        return self.result or []

    async def fetchone(self):
        return self.result


class AdmissionGateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = _TxnFixture()
        self.gate = AdmissionGate(self.db)
        self.op = uuid4()

    async def test_first_started_transaction_precedes_close_but_later_transaction_is_rejected(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def first():
            async with self.db.write_tx() as cur:
                await self.gate.require_submission(cur)
                entered.set()
                await release.wait()

        task = asyncio.create_task(first())
        await asyncio.wait_for(entered.wait(), 1)
        close = asyncio.create_task(self.gate.begin(self.op, 0))
        await asyncio.sleep(0)
        self.assertFalse(close.done())
        release.set()
        await asyncio.wait_for(task, 1)
        self.assertEqual((await asyncio.wait_for(close, 1))["phase"], "draining")
        self.assertTrue(any(" FOR SHARE" in sql for sql, _ in self.db.actions))
        async with self.db.write_tx() as cur:
            with self.assertRaises(ApiError) as exc:
                await self.gate.require_submission(cur)
        self.assertEqual(exc.exception.code, "ADMISSION_DRAINING")

    async def test_old_parent_child_is_allowed_but_alien_or_fabricated_permit_is_not(self):
        self.db.parents["one"] = ("running", "owner")
        permit = self.gate.register_parent("one", "owner")
        await self.gate.begin(self.op, 0)
        async with self.db.write_tx() as cur:
            await self.gate.require_submission(cur, parent=permit, package_run_id="one", owner_id="owner")
        for token, run_id, owner in ((object(), "one", "owner"), (permit, "other", "owner"), (permit, "one", "another")):
            async with self.db.write_tx() as cur:
                with self.assertRaises(ApiError) as exc:
                    await self.gate.require_submission(cur, parent=token, package_run_id=run_id, owner_id=owner)
                self.assertEqual(exc.exception.code, "ADMISSION_PARENT_REQUIRED")
        self.db.parents["one"] = ("completed", "owner")
        async with self.db.write_tx() as cur:
            with self.assertRaises(ApiError):
                await self.gate.require_submission(cur, parent=permit, package_run_id="one", owner_id="owner")
        self.gate.release_parent(permit)
        self.assertEqual((await self.gate.seal(self.op, 1, workers=lambda: 0))["phase"], "sealed")

    async def test_historical_rerun_package_id_is_not_a_child_permit_and_no_reserve_is_attempted(self):
        self.db.parents["historical"] = ("running", "owner")
        self.gate.register_parent("historical", "owner")
        await self.gate.begin(self.op, 0)
        store = PostgresRunStore(self.db, admission_gate=self.gate)
        with self.assertRaises(ApiError) as exc:
            await store.submit_run(
                run_id=uuid4(), project_key="default", scene_id="fixture", scene_version=None,
                owner_user_id="owner", package_run_id="historical", resumed_from_run_id=None,
                rerun_from_run_id=uuid4(), step_count=1, max_reserved_credits=100,
                submission={}, snapshot={},
            )
        self.assertEqual(exc.exception.code, "ADMISSION_DRAINING")
        with self.assertRaises(ApiError) as exc:
            await PostgresPackageRepo(self.db, admission_gate=self.gate).create_package_run(
                package_run_id="new-parent", package_id="fixture", owner_user_id="owner",
                billable=True, max_reserved_credits=100, snapshot={},
            )
        self.assertEqual(exc.exception.code, "ADMISSION_DRAINING")
        service = RunService(store, admission_gate=self.gate)
        with self.assertRaises(ApiError):
            await service.execute_rerun(str(uuid4()), ExecuteRerunRequest(), owner_user_id="owner")
        self.assertFalse(any("credit" in sql or sql.startswith("INSERT") for sql, _ in self.db.actions))

    async def test_seal_waits_for_parent_finalize_claim_handoff_preparation_and_persistent_work(self):
        permit = self.gate.register_parent("last-child-done", "owner")
        await self.gate.begin(self.op, 0)

        async def assert_busy(workers=lambda: 0):
            with self.assertRaises(ApiError) as exc:
                await self.gate.seal(self.op, 1, workers=workers)
            self.assertEqual(exc.exception.code, "ADMISSION_NOT_DRAINED")
            self.assertEqual(self.db.row[0], "draining")

        await assert_busy()  # package callback still owns work, despite no durable unfinished rows
        self.gate.release_parent(permit)
        with self.gate.claiming() as allowed:
            self.assertTrue(allowed)
            await assert_busy()
        await assert_busy(workers=lambda: 1)
        for pending in ((True, False, False), (False, True, False), (False, False, True)):
            self.db.db_busy = pending  # waiting workflow, persisted package, external outcome
            await assert_busy()
        self.db.db_busy = (False, False, False)
        self.assertEqual((await self.gate.seal(self.op, 1, workers=lambda: 0))["phase"], "sealed")
        async with self.db.write_tx() as cur:
            self.assertFalse(await self.gate.allow_claim(cur))
        self.assertEqual((await self.gate.reopen(self.op, 2))["phase"], "open")
        async with self.gate.preparation():
            self.assertEqual((await self.gate.status())["inProcess"]["preparations"], 1)

    async def test_running_hook_protects_unpersisted_work_and_new_hook_is_refused(self):
        service = CodePackageService(MemoryPackageRepo(), admission_gate=self.gate)
        entered, release = asyncio.Event(), asyncio.Event()

        async def running(*_):
            entered.set()
            await release.wait()
            return "returned"

        with patch.object(service, "_run_task_hook", AsyncMock(side_effect=running)):
            request = RunTaskHookRequest(runId="fixture")
            task = asyncio.create_task(service.run_task_hook("fixture", "tick", request))
            await asyncio.wait_for(entered.wait(), 1)
            await self.gate.begin(self.op, 0)
            with self.assertRaises(ApiError) as exc:
                await self.gate.seal(self.op, 1, workers=lambda: 0)
            self.assertEqual(exc.exception.code, "ADMISSION_NOT_DRAINED")
            with self.assertRaises(ApiError) as exc:
                await service.run_task_hook("fixture", "tick", request)
            self.assertEqual(exc.exception.code, "ADMISSION_DRAINING")
            release.set()
            self.assertEqual(await asyncio.wait_for(task, 1), "returned")
        self.assertEqual((await self.gate.seal(self.op, 1, workers=lambda: 0))["phase"], "sealed")

    async def test_async_parent_remains_registered_through_its_receipt_settlement(self):
        finalizing, release = asyncio.Event(), asyncio.Event()

        class _SettlingRepo(MemoryPackageRepo):
            async def finalize_package_run(self, *args, **kwargs):
                finalizing.set()
                await release.wait()
                return await super().finalize_package_run(*args, **kwargs)

        with TemporaryDirectory() as tmp:
            worker = _FakeWorker(delay_seconds=0)
            worker.release.set()
            service = CodePackageService(
                _SettlingRepo(), packages_root=_make_package_dir(Path(tmp)),
                js_worker=worker, admission_gate=self.gate,
            )
            submitted = await service.start_run(
                "demo_pkg", StartPackageRunRequest(packageRunId="receipt-test", asyncMode=True),
                principal=None, enforce_package_acl=False,
            )
            self.assertEqual(submitted.status, "running")
            task = service._active_tasks["receipt-test"]
            try:
                await asyncio.wait_for(finalizing.wait(), 1)
                self.assertEqual(worker.completed_calls, 1)
                await self.gate.begin(self.op, 0)
                self.assertEqual((await self.gate.status())["inProcess"]["parents"], 1)
                with self.assertRaises(ApiError) as exc:
                    await self.gate.seal(self.op, 1, workers=lambda: 0)
                self.assertEqual(exc.exception.code, "ADMISSION_NOT_DRAINED")
            finally:
                release.set()
                result = await asyncio.wait_for(task, 2)
            self.assertEqual(result.status, "completed")
            self.assertEqual((await self.gate.seal(self.op, 1, workers=lambda: 0))["phase"], "sealed")

    async def test_dispatcher_registers_claim_before_database_return(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def claim(*_):
            entered.set()
            await release.wait()
            return None

        store = SimpleNamespace(claim_next=claim, recover_expired=AsyncMock(return_value=0))
        dispatcher = RunDispatcher(store, lambda: self.fail("nothing claimed"), admission_gate=self.gate)
        await dispatcher.start()
        try:
            await asyncio.wait_for(entered.wait(), 1)
            await self.gate.begin(self.op, 0)
            self.assertEqual(dispatcher.in_flight, 0)
            self.assertEqual((await self.gate.status())["inProcess"]["claims"], 1)
            with self.assertRaises(ApiError) as exc:
                await self.gate.seal(self.op, 1, workers=lambda: dispatcher.in_flight)
            self.assertEqual(exc.exception.code, "ADMISSION_NOT_DRAINED")
        finally:
            release.set()
            await dispatcher.stop()  # test teardown only

    async def test_ambiguous_commit_and_failed_read_do_not_clear_fence(self):
        self.db.parents["previous"] = ("running", "owner")
        old_permit = self.gate.register_parent("previous", "owner")
        self.db.ack_lost = True
        with self.assertRaises(ApiError) as exc:
            await self.gate.begin(self.op, 0)
        self.assertEqual(exc.exception.code, "ADMISSION_STATE_UNAVAILABLE")
        self.assertTrue((await self.gate.status())["unconfirmed"])
        with self.gate.claiming() as allowed:
            self.assertFalse(allowed)
        async with self.db.write_tx() as cur:
            with self.assertRaises(ApiError):
                await self.gate.require_submission(cur)
            with self.assertRaises(ApiError) as child:
                await self.gate.require_submission(cur, parent=old_permit, package_run_id="previous", owner_id="owner")
            self.assertEqual(child.exception.code, "ADMISSION_STATE_UNAVAILABLE")
        with self.assertRaises(ApiError):
            await self.gate.reopen(self.op, 1)  # cannot be used as an unknown-state shortcut
        with self.assertRaises(ApiError):
            await self.gate.confirm_observed(
                epoch=1, phase="draining", operation=uuid4(), expected_source_sha=_SOURCE_SHA,
                current_source_sha=lambda: _SOURCE_SHA,
            )
        self.assertTrue((await self.gate.status())["unconfirmed"])
        known = await self.gate.confirm_observed(
            epoch=1, phase="draining", operation=self.op, expected_source_sha=_SOURCE_SHA,
            current_source_sha=lambda: _SOURCE_SHA,
        )
        self.assertEqual((known["phase"], known["epoch"], known["unconfirmed"]), ("draining", 1, False))
        state = await self.gate.reopen(self.op, 1)
        self.assertEqual((state["phase"], state["epoch"], state["unconfirmed"]), ("open", 2, False))

    async def test_open_recovery_does_not_erase_newer_uncertainty_during_commit(self):
        self.db.read_broken = True
        with self.assertRaises(ApiError):
            await self.gate.status()
        self.db.read_broken = False
        self.db.before_tx_exit = self.gate._mark_uncertain
        with self.assertRaises(ApiError) as exc:
            await self.gate.confirm_observed(
                epoch=0, phase="open", operation=None, expected_source_sha=_SOURCE_SHA,
                current_source_sha=lambda: _SOURCE_SHA,
            )
        self.assertEqual(exc.exception.code, "ADMISSION_STATE_UNAVAILABLE")
        self.assertTrue(self.gate.uncertain)
        self.assertEqual(self.db.row, ("open", 0, None))
        self.db.before_tx_exit = None

    async def test_queued_guarded_child_requires_original_parent_at_claim_handoff(self):
        store = PostgresRunStore(self.db, admission_gate=self.gate)
        parent = self.gate.register_parent("guarded", "owner")
        child = uuid4()
        self.db.claim_projection = (child, "guarded", True)
        # The row was chosen with the parent's ID, but the original worker left
        # before the local handoff. Not even the first UPDATE may start it.
        self.db.revoke_before_claim = lambda: self.gate.release_parent(parent)
        await store.claim_next("default", uuid4(), 30)
        choice = next((sql, args) for sql, args in self.db.actions if sql.startswith("SELECT r.run_id, r.package_run_id"))
        self.assertIn("AND NOT (p.snapshot_jsonb ? 'admissionHold')", choice[0])
        self.assertIn("IS NOT DISTINCT FROM r.owner_user_id", choice[0])
        self.assertEqual(choice[1], ("default", ["guarded"]))
        self.assertFalse(any(sql.startswith("UPDATE runs") for sql, _ in self.db.actions))
        parent = self.gate.register_parent("guarded", "owner")
        self.db.revoke_before_claim = None
        await store.claim_next("default", uuid4(), 30)
        self.assertTrue(any(sql.startswith("UPDATE runs") for sql, _ in self.db.actions))
        self.gate.release_parent(parent)


    async def _submit_claim_fixture(self, store, *, parent=None, permit=None):
        return await store.submit_run(
            run_id=uuid4(), project_key="default", scene_id="fixture", scene_version=None,
            owner_user_id="owner", package_run_id=parent, resumed_from_run_id=None,
            rerun_from_run_id=None, step_count=1, max_reserved_credits=0, submission={},
            snapshot={"workflow": {"steps": [{"id": "probe"}]}, "stepStates": {}},
            **({"release_parent_permit": permit} if permit is not None else {}),
        )

    async def test_restart_gate_off_does_not_claim_original_child_on_foundation_schema(self):
        original = PostgresRunStore(self.db, admission_gate=self.gate)
        self.db.parents["guarded"] = ("running", "owner")
        self.db.parent_snapshots["guarded"] = {"releaseAdmissionGuard": True}
        permit = self.gate.register_parent("guarded", "owner")
        child = await self._submit_claim_fixture(original, parent="guarded", permit=permit)
        ordinary = await self._submit_claim_fixture(original)
        self.gate.release_parent(permit)
        self.db.admission_table = False  # default branch may run with only migration 0001
        restarted = PostgresRunStore(self.db)
        claimed = await restarted.claim_next("default", uuid4(), 30)
        self.assertEqual(claimed.run_id, ordinary.run_id)
        self.assertIsNone(await restarted.claim_next("default", uuid4(), 30))
        self.assertEqual((await restarted.get_run(child.run_id)).status, "queued")
        self.assertEqual(child.snapshot.get("releaseChildAdmission"), "guarded")
        # If the parent lookup itself is unavailable, never run a SELECT without it.
        self.db.foundation_table = False
        with self.assertRaisesRegex(OSError, "0001 package run table"):
            await restarted.claim_next("default", uuid4(), 30)
        self.assertEqual(self.db.runs[str(child.run_id)][8], "queued")

    async def test_terminal_guarded_parent_admin_rerun_is_top_level_and_claimable(self):
        original = PostgresRunStore(self.db, admission_gate=self.gate)
        self.db.parents["guarded"] = ("running", "owner")
        self.db.parent_snapshots["guarded"] = {"releaseAdmissionGuard": True}
        permit = self.gate.register_parent("guarded", "owner")
        source = await self._submit_claim_fixture(original, parent="guarded", permit=permit)
        self.db.runs[str(source.run_id)][8] = "completed"
        self.gate.release_parent(permit)
        self.db.parents["guarded"] = ("completed", "owner")
        api = RunService(original, admission_gate=self.gate)
        result = await api.execute_rerun(str(source.run_id), ExecuteRerunRequest(), owner_user_id="owner",
                                        principal=SimpleNamespace(role="admin"))
        row = await original.get_run(UUID(result.runId))
        self.assertEqual(row.package_run_id, "guarded")
        self.assertEqual(row.rerun_from_run_id, source.run_id)
        self.assertNotIn("releaseChildAdmission", row.snapshot)
        claimed = await original.claim_next("default", uuid4(), 30)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.run_id, row.run_id)

    def test_opt_in_has_no_production_or_unfenced_store_mode(self):
        store = PostgresRunStore(self.db, admission_gate=self.gate)
        for settings, candidate, require_main in (
            (SimpleNamespace(is_production=True), store, False),
            (SimpleNamespace(is_production=False), PostgresRunStore(self.db), False),
            (SimpleNamespace(is_production=False), store, True),
        ):
            with self.subTest(production=settings.is_production, same_store=candidate is store, require_main=require_main):
                with self.assertRaisesRegex(ValueError, "isolated host"):
                    RuntimeHost(
                        settings=settings, db=self.db, run_store=candidate, scheduler=None, cancel_registry=None,
                        require_main_provenance=require_main, admission_gate=self.gate,
                    )

    async def test_control_requires_existing_token_and_is_absent_by_default(self):
        plain = create_control_app(SimpleNamespace(admission_gate=None), token="fixture-only")
        enabled = create_control_app(
            SimpleNamespace(admission_gate=self.gate, admission_worker_count=lambda: 0,
                            admission_source_sha=lambda: _SOURCE_SHA), token="fixture-only"
        )
        for app, expected in ((plain, 404), (enabled, 200)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as c:
                self.assertEqual((await c.get("/admission/status")).status_code, 401)
                auth = {"Authorization": "Bearer fixture-only"}
                self.assertEqual((await c.get("/admission/status", headers=auth)).status_code, expected)
                self.assertEqual((await c.post("/admission/confirm-observed")).status_code, 401)
                if expected == 404:
                    self.assertEqual((await c.post("/admission/confirm-observed", headers=auth, json={})).status_code, 404)
                if expected == 200:
                    body = {"operationId": str(self.op), "expectedEpoch": 0}
                    self.assertEqual((await c.post("/admission/drain", headers=auth, json=body)).json()["phase"], "draining")
                    refused = await c.post("/admission/reopen", headers=auth, json=body)
                    self.assertEqual(refused.status_code, 409)
                    body["expectedEpoch"] = 1
                    self.assertEqual((await c.post("/admission/reopen", headers=auth, json=body)).json()["phase"], "open")

    async def test_open_read_failure_recovers_only_same_observed_epoch_phase_and_version(self):
        app = create_control_app(SimpleNamespace(admission_gate=self.gate, admission_worker_count=lambda: 0,
                                                admission_source_sha=lambda: _SOURCE_SHA), token="fixture-only")
        auth = {"Authorization": "Bearer fixture-only"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
            self.db.read_broken = True
            response = await client.get("/admission/status", headers=auth)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["detail"]["recovery"]["action"], "/admission/confirm-observed")
            self.db.read_broken = False
            known = (await client.get("/admission/status", headers=auth)).json()
            self.assertEqual((known["phase"], known["epoch"], known["sourceSha"]), ("open", 0, _SOURCE_SHA))
            self.assertTrue(known["unconfirmed"])
            body = {"expectedEpoch": 0, "expectedPhase": "open", "operationId": None, "expectedSourceSha": _SOURCE_SHA}
            for bad in ({"expectedEpoch": 1}, {"expectedPhase": "draining"}, {"operationId": str(self.op)},
                        {"expectedSourceSha": "b" * 40}):
                response = await client.post("/admission/confirm-observed", headers=auth, json={**body, **bad})
                self.assertEqual(response.status_code, 409)
                self.assertTrue(self.gate.uncertain)
            response = await client.post("/admission/confirm-observed", headers=auth, json=body)
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["unconfirmed"])
            self.assertEqual(self.db.row, ("open", 0, None))
            self.assertFalse(any(sql.startswith("UPDATE") for sql, _ in self.db.actions))


class PackageAdmissionRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def fixture(self, mode, *, max_gate_wait=0.8, broken_hold=False, real_bun=False):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        db = _TxnFixture()
        waiting = asyncio.Event()

        class ObservedGate(AdmissionGate):
            async def wait_for_parent(self, permit, **kwargs):
                waiting.set()
                return await super().wait_for_parent(permit, **kwargs)

        gate = ObservedGate(db, max_gate_wait=max_gate_wait)
        credit = MemoryCreditRepo()
        owner = Principal(user_id="u1", username="fixture", role="user", enabled=True, package_ids=("demo_pkg",))
        await credit.apply_delta(user_id="u1", delta_units=10000, kind="grant", ref_type="test", ref_id="init",
                                 idempotency_key="init:u1", actor_user_id="u1", note="fixture")

        class Repo(MemoryPackageRepo):
            async def create_package_run(self, **kwargs):
                row = await super().create_package_run(**kwargs)
                db.parents[row.package_run_id] = (row.status, row.owner_user_id)
                db.parent_snapshots[row.package_run_id] = row.snapshot
                return row

            async def hold_package_run(self, run_id, evidence):
                if broken_hold:
                    raise OSError("fixture cannot persist detailed hold")
                return await super().hold_package_run(run_id, evidence)

        repo = Repo(credit_repo=credit)

        async def lose_observation():
            db.read_broken = True
            with self.assertRaises(ApiError):
                await gate.status()

        async def submit(request, *, owner_user_id, package_run_id, release_parent_permit, **kwargs):
            attempts.append(request.runId)
            parent = await repo.get_package_run(package_run_id)
            db.parents[package_run_id] = (parent.status, parent.owner_user_id)
            if mode == "prewrite" and len(attempts) == 1:
                db.read_broken = True
            async with db.write_tx() as cursor:
                await gate.require_submission(cursor, parent=release_parent_permit,
                                              package_run_id=package_run_id, owner_id=owner_user_id)
            if mode == "ordinary":
                # Merely reusing the string does not prove our pre-write rejection.
                raise ApiError(503, "ADMISSION_STATE_UNAVAILABLE", "fixture: unrelated failure")
            writes.append(request.runId)
            if mode == "queued":
                await lose_observation()
                return detail(request.runId, "queued")
            if mode == "running":
                return detail(request.runId, "running")
            return detail(request.runId, "completed")

        def detail(run_id, status):
            return SimpleNamespace(runId=run_id, sceneId="fixture", status=status, error=None)

        attempts, writes = [], []
        runs = SimpleNamespace(
            submit_run=submit, cancel_run=AsyncMock(),
            get_run=AsyncMock(side_effect=lambda run_id, **kw: detail(run_id, "completed")),
        )
        materialized = root / "resolved-input.test"
        if mode == "commit-ack":
            materialized.write_text("fixture input", encoding="utf-8")
            self.enterContext(patch("backend.domains.runs.service.contains_asset_references", return_value=True))
            self.enterContext(patch("backend.domains.runs.service.materialize_asset_references", new=AsyncMock(
                return_value=SimpleNamespace(input_values={}, created_paths=(materialized,), created_dirs=()),
            )))
            db.run_ack_lost = True
            runs = RunService(PostgresRunStore(db, admission_gate=gate), admission_gate=gate,
                              data_dir=root, asset_service=object())
            runs.cancel_run = AsyncMock()

        runtime = PackageRuntime(None, runs, None, repo, data_dir=root, admission_gate=gate)
        runtime._workflow = AsyncMock(return_value=(1, "version-1", {"steps": [{"id": "f"}]}))
        runtime._outputs = lambda run: []

        class Worker:
            async def invoke(self, method, payload, *, timeout_seconds, callbacks):
                result = await callbacks.scene_run({"scene": "main", "inputValues": {}})
                return {"result": result}

        packages_root = _make_package_dir(root)
        if real_bun:
            (packages_root / "demo_pkg" / "index.mjs").write_text(
                'export default ({ scenes }) => ({ async run() {'
                ' const child = await scenes.run({ scene: "main", inputValues: {} });'
                ' return { outputs: { runId: child.runId } }; } });\n',
                encoding="utf-8",
            )
        service = CodePackageService(repo, packages_root=packages_root,
                                     js_worker=BunJsWorkerClient() if real_bun else Worker(),
                                     scene_runner=runtime.run_scene, admission_gate=gate)
        service._manifests["demo_pkg"] = replace(service._manifests["demo_pkg"],
            executors=[{"key": "main", "sceneId": "fixture", "versionId": "version-1"}])
        await service.start_run("demo_pkg", StartPackageRunRequest(packageRunId="parent", asyncMode=True),
                                principal=owner, enforce_package_acl=True)
        task = service._active_tasks["parent"]
        return SimpleNamespace(db=db, gate=gate, owner=owner, credit=credit, repo=repo, svc=service,
                               runs=runs, attempts=attempts, writes=writes, waiting=waiting, task=task,
                               materialized=materialized)

    async def recover(self, env):
        env.db.read_broken = False
        await env.gate.confirm_observed(epoch=0, phase="open", operation=None, expected_source_sha=_SOURCE_SHA,
                                        current_source_sha=lambda: _SOURCE_SHA)

    async def test_prewrite_refusal_waits_for_confirmation_and_rechecks_same_operation(self):
        env = await self.fixture("prewrite")
        await asyncio.wait_for(env.waiting.wait(), 1)
        self.assertEqual(len(env.attempts), 1)
        self.assertEqual(env.writes, [])
        self.assertEqual((await env.repo.get_package_run("parent")).status, "running")
        self.assertLess((await env.credit.get_balance_summary("u1"))[0], 10000)
        await self.recover(env)
        self.assertEqual((await asyncio.wait_for(env.task, 1)).status, "completed")
        self.assertEqual(env.attempts, [env.attempts[0]] * 2)
        self.assertEqual(env.writes, env.attempts[:1])
        env.runs.cancel_run.assert_not_awaited()

    async def test_pause_does_not_use_scene_deadline_or_repeat_queued_child(self):
        with patch("backend.domains.packages.runtime._SCENE_TIMEOUT_SECONDS", 0.02):
            env = await self.fixture("queued")
            await asyncio.wait_for(env.waiting.wait(), 1)
            with self.assertRaises(TimeoutError):  # the normal scene deadline has passed
                await asyncio.wait_for(asyncio.shield(env.task), 0.08)
            self.assertEqual(len(env.writes), 1)
            self.assertEqual(env.gate.claimable_parents(), [])
            env.runs.cancel_run.assert_not_awaited()
            await self.recover(env)
            self.assertEqual((await asyncio.wait_for(env.task, 1)).status, "completed")
        env.runs.get_run.assert_awaited_once_with(env.writes[0], owner_scope="u1")
        self.assertEqual(env.writes, env.attempts)

    async def test_real_bun_callback_does_not_receive_gate_hold_as_a_business_error(self):
        env = await self.fixture("queued", max_gate_wait=0.045, real_bun=True)
        await asyncio.wait_for(env.waiting.wait(), 3)
        result = await asyncio.wait_for(env.task, 5)
        self.assertEqual(result.status, "running")
        self.assertEqual(result.snapshot["admissionHold"]["childRunId"], env.writes[0])
        self.assertEqual(env.writes, env.attempts)
        env.runs.cancel_run.assert_not_awaited()


    async def test_expired_wait_keeps_reservation_and_one_child_through_restart(self):
        for broken_hold in (False, True):
            with self.subTest(hold_note_unavailable=broken_hold):
                env = await self.fixture("queued", max_gate_wait=0.025, broken_hold=broken_hold)
                await asyncio.wait_for(env.waiting.wait(), 1)
                reserved = (await env.credit.get_balance_summary("u1"))[0]
                self.assertLess(reserved, 10000)
                result = await asyncio.wait_for(env.task, 1)
                self.assertEqual(result.status, "running")
                self.assertTrue(result.snapshot["releaseAdmissionGuard"])
                if not broken_hold:
                    self.assertEqual(result.snapshot["admissionHold"]["childRunId"], env.writes[0])
                self.assertEqual(result.settledCreditsUnits, 0)
                self.assertEqual(len(env.writes), 1)
                env.runs.cancel_run.assert_not_awaited()
                restarted = CodePackageService(env.repo)
                self.assertEqual(await restarted.recover_orphaned_runs(), 0)
                self.assertEqual((await env.credit.get_balance_summary("u1"))[0], reserved)
                with self.assertRaises(ApiError) as exc:
                    await restarted.cancel_run("demo_pkg", "parent", principal=None, owner_scope=None)
                self.assertEqual(exc.exception.code, "PACKAGE_ADMISSION_RECONCILIATION_REQUIRED")
                await self.recover(env)
                self.assertFalse(env.gate.can_claim("parent"))

    async def test_explicit_live_cancel_still_cancels_original_child_only(self):
        env = await self.fixture("queued")
        await asyncio.wait_for(env.waiting.wait(), 1)
        result = await env.svc.cancel_run("demo_pkg", "parent", principal=env.owner, owner_scope="u1")
        self.assertEqual(result.snapshot["error"]["code"], "PACKAGE_RUN_CANCELLED")
        self.assertEqual(env.runs.cancel_run.await_args.args[0], env.writes[0])
        env.runs.cancel_run.assert_awaited_once()
        self.assertEqual(len(env.writes), 1)
        self.assertEqual((await env.credit.get_balance_summary("u1"))[0], 10000)

    async def test_unacknowledged_explicit_child_cancel_does_not_refund_or_retry(self):
        env = await self.fixture("queued")
        await asyncio.wait_for(env.waiting.wait(), 1)
        reserved = (await env.credit.get_balance_summary("u1"))[0]
        env.runs.cancel_run.side_effect = OSError("fixture lost cancel acknowledgement")
        result = await env.svc.cancel_run("demo_pkg", "parent", principal=env.owner, owner_scope="u1")
        self.assertEqual(result.status, "running")
        self.assertEqual(result.snapshot["admissionHold"]["childRunId"], env.writes[0])
        self.assertEqual(env.writes, env.attempts)
        self.assertEqual((await env.credit.get_balance_summary("u1"))[0], reserved)
        env.runs.cancel_run.assert_awaited_once()

    async def test_normal_timeout_and_ordinary_error_are_not_held(self):
        with patch("backend.domains.packages.runtime._SCENE_TIMEOUT_SECONDS", 0.025):
            env = await self.fixture("running")
            result = await asyncio.wait_for(env.task, 1)
            self.assertEqual(result.snapshot["error"]["code"], "PACKAGE_SCENE_TIMEOUT")
            env.runs.cancel_run.assert_awaited_once()
        env = await self.fixture("ordinary")
        result = await asyncio.wait_for(env.task, 1)
        self.assertEqual(result.snapshot["error"]["code"], "ADMISSION_STATE_UNAVAILABLE")
        self.assertEqual(result.status, "failed")
        self.assertEqual(len(env.attempts), 1)
        self.assertEqual(env.writes, [])

    async def test_child_insert_survives_lost_commit_ack_with_original_id_and_parent_reserve(self):
        env = await self.fixture("commit-ack")
        result = await asyncio.wait_for(env.task, 2)
        submissions = [(sql, args) for sql, args in env.db.actions if sql.startswith("INSERT INTO runs")]
        self.assertEqual(len(submissions), 1)
        original_id = submissions[0][1][0]
        self.assertIn(original_id, env.db.runs)
        self.assertEqual(result.status, "running")
        hold = result.snapshot["admissionHold"]
        self.assertEqual(hold["childRunId"], original_id)
        self.assertEqual(hold["reason"], "child_submission_unconfirmed")
        self.assertEqual(result.settledCreditsUnits, 0)
        self.assertLess((await env.credit.get_balance_summary("u1"))[0], 10000)
        self.assertTrue(env.materialized.exists())
        env.runs.cancel_run.assert_not_awaited()
        restarted = PostgresRunStore(env.db)
        self.assertIsNone(await restarted.claim_next("default", uuid4(), 30))
        self.assertEqual((await restarted.get_run(UUID(original_id))).status, "queued")


class ManagedPauseControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_production_enrollment_and_reopen_are_source_bound(self):
        db = _TxnFixture()
        writer = SimpleNamespace(db=db, prove=AsyncMock(), lock_foundation=AsyncMock())
        gate = AdmissionGate(db, production_writer=writer)
        self.assertTrue(gate.uncertain)
        await gate.enroll_production()
        observed = await gate.status()
        self.assertEqual((observed["phase"], observed["epoch"]), ("draining", 1))
        self.assertTrue(observed["unconfirmed"])
        async with db.write_tx() as cur:
            with self.assertRaisesRegex(RuntimeError, "enrolled"):
                await gate.check_production_boot(cur, enabled=False)

        counts = {"activeRequests": 0, "activeWorkers": 0, "dispatcherTasks": 0}
        host = SimpleNamespace(admission_gate=gate, admission_worker_count=lambda: counts["dispatcherTasks"],
                               admission_source_sha=lambda: _SOURCE_SHA, admission_activity=counts.copy)
        app = create_control_app(host, token="fixture-only")
        auth = {"Authorization": "Bearer fixture-only"}
        body = {"operationId": observed["operationId"], "expectedEpoch": 1, "expectedSourceSha": _SOURCE_SHA}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
            self.assertEqual((await client.get("/admission/status")).status_code, 401)
            self.assertEqual((await client.post("/admission/reopen", headers=auth, json=body)).status_code, 503)
            confirm = await client.post("/admission/confirm-observed", headers=auth,
                                        json={**body, "expectedPhase": "draining"})
            self.assertEqual(confirm.status_code, 200)
            wrong = await client.post("/admission/reopen", headers=auth,
                                      json={**body, "expectedSourceSha": "b" * 40})
            self.assertEqual(wrong.status_code, 409)

            counts["activeRequests"] = 1
            db.drain_counts = (1, 1, 0, 0)
            status = (await client.get("/admission/status", headers=auth)).json()
            self.assertEqual(status["work"]["waitingRuns"], 1)
            self.assertEqual(status["traffic"]["activeRequests"], 1)
            self.assertFalse(status["releaseSwitchSupported"])
            self.assertEqual((await client.post("/admission/seal", headers=auth, json=body)).status_code, 409)
            counts["activeRequests"] = 0
            db.db_busy = (True, False, False)
            self.assertEqual((await client.post("/admission/seal", headers=auth, json=body)).status_code, 409)
            db.db_busy = (False, False, False)
            db.drain_counts = (0, 0, 0, 0)
            self.assertEqual((await client.post("/admission/seal", headers=auth, json=body)).json()["phase"], "sealed")
            response = await client.post("/admission/reopen", headers=auth, json={**body, "expectedEpoch": 2})
            self.assertEqual((response.json()["phase"], response.json()["epoch"]), ("open", 3))

    async def test_lost_production_writer_blocks_claims_and_new_work_until_recorded_proof(self):
        db = _TxnFixture()
        writer = SimpleNamespace(db=db, prove=AsyncMock(), lock_foundation=AsyncMock())
        gate = AdmissionGate(db, production_writer=writer)
        await gate.enroll_production()
        op = UUID((await gate.status())["operationId"])
        await gate.confirm_observed(epoch=1, phase="draining", operation=op, expected_source_sha=_SOURCE_SHA,
                                    current_source_sha=lambda: _SOURCE_SHA)
        await gate.reopen(op, 1)
        writer.prove.side_effect = RuntimeError("lost")
        async with db.write_tx() as cur:
            with self.assertRaises(ApiError) as exc:
                await gate.require_submission(cur)
            self.assertEqual(exc.exception.code, "ADMISSION_STATE_UNAVAILABLE")
        with gate.claiming() as allowed:
            self.assertFalse(allowed)
        with self.assertRaises(ApiError):
            await gate.confirm_observed(epoch=2, phase="open", operation=None, expected_source_sha=_SOURCE_SHA,
                                        current_source_sha=lambda: _SOURCE_SHA)
        self.assertEqual(db.row, ("open", 2, None))

    async def test_ownership_only_mode_checks_every_write_and_exposes_no_pause_routes(self):
        db = _TxnFixture()
        writer = SimpleNamespace(db=db, prove_unenrolled=AsyncMock())
        gate = AdmissionGate(db, production_writer=writer, pause_enabled=False)
        host = SimpleNamespace(admission_gate=gate)
        app = create_control_app(host, token="fixture-only")
        auth = {"Authorization": "Bearer fixture-only"}
        self.assertFalse(gate.uncertain)
        async with gate.preparation():
            async with db.write_tx() as cur:
                await gate.require_submission(cur)
                self.assertTrue(await gate.allow_claim(cur))
        writer.prove_unenrolled.assert_awaited_with(cur, read_only=False)
        await gate.require_release_writer()
        self.assertTrue(writer.prove_unenrolled.await_args.kwargs["read_only"])
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
            self.assertEqual((await client.get("/admission/status", headers=auth)).status_code, 404)
        writer.prove_unenrolled.side_effect = WriterProofRejected("fixture lost exact writer")
        with self.assertRaises(ApiError) as denied:
            async with db.write_tx() as cur:
                await gate.require_submission(cur)
        self.assertEqual(denied.exception.code, "ADMISSION_STATE_UNAVAILABLE")
        with self.assertRaises(ApiError):
            await gate.require_release_writer()
        with self.assertRaises(ApiError):
            async with gate.preparation():
                self.fail("a hook must not start after the writer was lost")
        with gate.claiming() as allowed:
            self.assertFalse(allowed)
        self.assertTrue(gate.uncertain)


    async def test_active_hook_survives_writer_handoff_and_blocks_successor_seal(self):
        db = _TxnFixture()
        old_writer = SimpleNamespace(db=db, prove_unenrolled=AsyncMock())
        new_writer = SimpleNamespace(db=db, prove=AsyncMock(), lock_foundation=AsyncMock())
        old_gate = AdmissionGate(db, production_writer=old_writer, pause_enabled=False)
        next_gate = AdmissionGate(db, production_writer=new_writer)
        activity = lambda: {"activeRequests": 0, "activeWorkers": 0, "dispatcherTasks": 0}
        async with old_gate.durable_hook():
            active_receipt, = db.hook_receipts
            old_writer.prove_unenrolled.side_effect = OSError("lost writer")
            await next_gate.enroll_production()
            observed = await next_gate.status(activity=activity)
            self.assertEqual(observed["work"]["packageHooks"], 1)
            op = UUID(observed["operationId"])
            await next_gate.confirm_observed(epoch=1, phase="draining", operation=op, expected_source_sha=_SOURCE_SHA,
                                             current_source_sha=lambda: _SOURCE_SHA)
            with self.assertRaises(ApiError) as not_idle:
                await next_gate.seal(op, 1, workers=lambda: 0, activity=activity)
            self.assertEqual(not_idle.exception.code, "ADMISSION_NOT_DRAINED")
            # The public settings repository has no route to expose or erase this key.
            ordinary = PostgresSettingsRepo(db)
            self.assertIsNone(await ordinary.get(active_receipt))
            with self.assertRaises(ApiError):
                await ordinary.put_checked(active_receipt, 0, {})
            with self.assertRaises(ApiError):
                await ordinary.delete_checked(active_receipt, 1)
            self.assertEqual(await ordinary.list_prefix(""), [])
        self.assertEqual((await next_gate.status(activity=activity))["work"]["packageHooks"], 0)
        self.assertEqual((await next_gate.seal(op, 1, workers=lambda: 0, activity=activity))["phase"], "sealed")

    async def test_unknown_hook_keeps_its_receipt_when_another_hook_finishes(self):
        db = _TxnFixture()
        writer = SimpleNamespace(db=db, prove_unenrolled=AsyncMock())
        gate = AdmissionGate(db, production_writer=writer, pause_enabled=False)
        with self.assertRaises(OSError):
            async with gate.durable_hook():
                raise OSError("fixture unconfirmed worker response")
        lost_receipt, = db.hook_receipts
        async with gate.durable_hook():
            self.assertEqual(len(db.hook_receipts), 2)
        self.assertEqual(db.hook_receipts, {lost_receipt})


    async def test_transient_default_read_rechecks_same_writer_and_resumes_waiting_parent(self):
        db = _TxnFixture()
        writer = SimpleNamespace(db=db, prove_unenrolled=AsyncMock())
        gate = AdmissionGate(db, production_writer=writer, pause_enabled=False)
        db.parents["original"] = ("running", "original-owner")
        parent = gate.register_parent("original", "original-owner")
        writer.prove_unenrolled.side_effect = TimeoutError("temporary fixture read")
        with self.assertRaises(ApiError):
            await gate.status()
        waiting = asyncio.create_task(gate.wait_for_parent(
            parent, package_run_id="original", owner_id="original-owner", child_run_id="original-child",
        ))
        await asyncio.sleep(0)
        self.assertFalse(waiting.done())
        with gate.claiming() as allowed:
            self.assertFalse(allowed)
        gate._owner_probe_after = 0
        await gate.recheck_ownership()
        self.assertTrue(gate.uncertain)
        self.assertFalse(waiting.done())

        writer.prove_unenrolled.side_effect = None
        gate._owner_probe_after = 0
        await gate.recheck_ownership()
        writer.prove_unenrolled.assert_awaited_with(unittest.mock.ANY, read_only=True)
        await asyncio.wait_for(waiting, 1)
        self.assertFalse(gate.uncertain)
        self.assertEqual(db.parents["original"], ("running", "original-owner"))
        async with db.write_tx() as cur:
            await gate.require_submission(cur, parent=parent, package_run_id="original", owner_id="original-owner")
            self.assertTrue(await gate.allow_claim(cur))

    async def test_mismatched_original_writer_never_recovers_automatically(self):
        db = _TxnFixture()
        writer = SimpleNamespace(db=db, prove_unenrolled=AsyncMock(side_effect=OSError("temporary fixture read")))
        gate = AdmissionGate(db, production_writer=writer, pause_enabled=False)
        with self.assertRaises(ApiError):
            await gate.status()
        writer.prove_unenrolled.side_effect = WriterProofRejected("a different database backend holds the lock")
        gate._owner_probe_after = 0
        await gate.recheck_ownership()
        previous = writer.prove_unenrolled.await_count
        writer.prove_unenrolled.side_effect = None
        gate._owner_probe_after = 0
        await gate.recheck_ownership()
        self.assertTrue(gate.uncertain)
        self.assertEqual(writer.prove_unenrolled.await_count, previous)

    async def test_unknown_hook_commit_is_not_a_transient_owner_read_failure(self):
        db = _TxnFixture()
        writer = SimpleNamespace(db=db, prove_unenrolled=AsyncMock())
        gate = AdmissionGate(db, production_writer=writer, pause_enabled=False)
        db.hook_ack_lost = True
        with self.assertRaises(ApiError):
            async with gate.durable_hook():
                self.fail("a hook with an unconfirmed INSERT must never start")
        self.assertEqual(len(db.hook_receipts), 1)
        previous = writer.prove_unenrolled.await_count
        gate._owner_probe_after = 0
        await gate.recheck_ownership()
        self.assertTrue(gate.uncertain)
        self.assertEqual(writer.prove_unenrolled.await_count, previous)


if __name__ == "__main__":
    unittest.main()