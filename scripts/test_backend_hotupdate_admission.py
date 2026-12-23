"""Admission state-machine and real service entry regressions with a serialized DB fixture."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from backend.core.errors import ApiError
from backend.domains.packages.models import RunTaskHookRequest, StartPackageRunRequest
from backend.domains.packages.repo import MemoryPackageRepo, PostgresPackageRepo
from backend.domains.packages.service import CodePackageService
from backend.domains.runs.models import ExecuteRerunRequest
from backend.domains.runs.service import RunService
from backend.engine.dispatcher import RunDispatcher
from backend.engine.queue import PostgresRunStore
from backend.hotupdate.admission import AdmissionGate
from backend.hotupdate.control import create_control_app
from backend.hotupdate.host import RuntimeHost
from scripts.test_package_stability import _FakeWorker, _make_package_dir


class _TxnFixture:
    """Models exclusive ordering, not PostgreSQL lock modes or durability."""
    def __init__(self) -> None:
        self.row = ("open", 0, None)
        self.db_busy = (False, False, False)
        self.parents = {}
        self.actions = []
        self.lock = asyncio.Lock()
        self.read_broken = False
        self.ack_lost = False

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

    @asynccontextmanager
    async def read_only_tx(self):
        async with self.write_tx() as cur:
            yield cur


class _Cursor:
    def __init__(self, db) -> None:
        self.db = db
        self.result = None
        self.pending = None

    async def execute(self, query, params=None):
        statement = " ".join(query.split())
        self.db.actions.append((statement, params))
        if "SELECT phase, epoch, operation_id" in statement:
            if self.db.read_broken:
                raise OSError("fixture database unavailable")
            self.result = self.db.row
        elif statement.startswith("UPDATE release_work_admission"):
            self.pending = tuple(params)
            self.result = (params[1],)
        elif statement.startswith("SELECT 1 FROM code_package_runs"):
            self.result = (1,) if self.db.parents.get(params[0]) == ("running", params[1]) else None
        elif statement.startswith("SELECT EXISTS"):
            self.result = self.db.db_busy
        else:
            raise AssertionError(f"unexpected write or query: {statement}")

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
        self.db.read_broken = True
        with self.assertRaises(ApiError):
            await self.gate.reopen(self.op, 1)
        self.db.read_broken = False
        with self.assertRaises(ApiError):
            await self.gate.reopen(uuid4(), 1)
        self.assertTrue((await self.gate.status())["unconfirmed"])
        state = await self.gate.reopen(self.op, 1)
        self.assertEqual(state["phase"], "open")
        self.assertFalse(state["unconfirmed"])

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
            SimpleNamespace(admission_gate=self.gate, admission_worker_count=lambda: 0), token="fixture-only"
        )
        for app, expected in ((plain, 404), (enabled, 200)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as c:
                self.assertEqual((await c.get("/admission/status")).status_code, 401)
                auth = {"Authorization": "Bearer fixture-only"}
                self.assertEqual((await c.get("/admission/status", headers=auth)).status_code, expected)
                if expected == 200:
                    body = {"operationId": str(self.op), "expectedEpoch": 0}
                    self.assertEqual((await c.post("/admission/drain", headers=auth, json=body)).json()["phase"], "draining")
                    refused = await c.post("/admission/reopen", headers=auth, json=body)
                    self.assertEqual(refused.status_code, 409)
                    body["expectedEpoch"] = 1
                    self.assertEqual((await c.post("/admission/reopen", headers=auth, json=body)).json()["phase"], "open")


if __name__ == "__main__":
    unittest.main()
