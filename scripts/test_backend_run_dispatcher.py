"""Step-level concurrency runtime: parallel run dispatch + cancel-aware step waits.

Regression for the Python backend executing only one claimed run at a time
(single sequential worker loop), which meant the GPU/general step pools never
applied across runs, and for cancellation being unable to interrupt a step-pool wait.
"""
from __future__ import annotations

import asyncio
import time
import unittest
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from backend.domains.runs.models import CancelRunRequest, SubmitRunRequest
from backend.domains.runs.service import RunService
from backend.engine.contracts import (
    ExternalReceiptState,
    ProviderContext,
    ProviderOutcome,
    ProviderRegistry,
)
from backend.engine.dispatcher import RunDispatcher, RunTarget
from backend.engine.executor import WorkflowExecutor
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler
from backend.hotupdate.cancel import CancelRegistry


class _FakeRunStore:
    def __init__(self, runs: list[Any] | None = None) -> None:
        self.runs = list(runs or [])
        self.claims = 0

    async def claim_next(self, project_key: str, claim_token: Any, lease_seconds: int) -> Any | None:
        self.claims += 1
        if not self.runs:
            return None
        return self.runs.pop(0)

    async def recover_expired(self, project_key: str, *, limit: int = 32) -> int:
        return 0


async def _wait_until(predicate: Any, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached before timeout")


class DispatcherParallelismTests(unittest.IsolatedAsyncioTestCase):
    async def test_dispatcher_runs_claimed_runs_concurrently(self) -> None:
        store = _FakeRunStore([SimpleNamespace(run_id="1"), SimpleNamespace(run_id="2")])
        started: list[str] = []
        finished: list[str] = []
        gates = {"1": asyncio.Event(), "2": asyncio.Event()}

        class _Executor:
            async def execute_claimed(self, claimed: Any) -> None:
                started.append(claimed.run_id)
                await gates[claimed.run_id].wait()
                finished.append(claimed.run_id)

        dispatcher = RunDispatcher(store, lambda: RunTarget(executor=_Executor()), poll_interval=0.01)
        await dispatcher.start()
        try:
            await _wait_until(lambda: len(started) == 2)
            self.assertEqual(dispatcher.in_flight, 2)
            self.assertEqual(finished, [], "second run must start before the first one finishes")
            gates["1"].set()
            await _wait_until(lambda: finished == ["1"])
            self.assertEqual(dispatcher.in_flight, 1)
            gates["2"].set()
            await _wait_until(lambda: finished == ["1", "2"])
            await _wait_until(lambda: dispatcher.in_flight == 0)
        finally:
            await dispatcher.stop()

    async def test_failing_run_does_not_stop_other_runs(self) -> None:
        store = _FakeRunStore([SimpleNamespace(run_id="bad")])
        done = asyncio.Event()

        class _Executor:
            async def execute_claimed(self, claimed: Any) -> None:
                if claimed.run_id == "bad":
                    raise RuntimeError("boom")
                done.set()

        dispatcher = RunDispatcher(store, lambda: RunTarget(executor=_Executor()), poll_interval=0.01)
        await dispatcher.start()
        try:
            await _wait_until(lambda: store.claims >= 2)
            store.runs.append(SimpleNamespace(run_id="good"))
            await asyncio.wait_for(done.wait(), 1)
            await _wait_until(lambda: dispatcher.in_flight == 0)
        finally:
            await dispatcher.stop()

    async def test_target_callbacks_track_active_runs(self) -> None:
        store = _FakeRunStore([SimpleNamespace(run_id="1")])
        gate = asyncio.Event()
        active = {"now": 0, "peak": 0}

        class _Executor:
            async def execute_claimed(self, claimed: Any) -> None:
                await gate.wait()

        def _start() -> None:
            active["now"] += 1
            active["peak"] = max(active["peak"], active["now"])

        def _finish() -> None:
            active["now"] -= 1

        dispatcher = RunDispatcher(
            store,
            lambda: RunTarget(executor=_Executor(), on_start=_start, on_finish=_finish),
            poll_interval=0.01,
        )
        await dispatcher.start()
        try:
            await _wait_until(lambda: active["now"] == 1)
            gate.set()
            await _wait_until(lambda: active["now"] == 0 and dispatcher.in_flight == 0)
            self.assertEqual(active["peak"], 1)
        finally:
            await dispatcher.stop()

    async def test_stop_cancels_in_flight_runs(self) -> None:
        store = _FakeRunStore([SimpleNamespace(run_id="1")])
        started = asyncio.Event()
        cancelled = asyncio.Event()

        class _Executor:
            async def execute_claimed(self, claimed: Any) -> None:
                started.set()
                try:
                    await asyncio.sleep(3600)
                except asyncio.CancelledError:
                    cancelled.set()
                    raise

        dispatcher = RunDispatcher(store, lambda: RunTarget(executor=_Executor()), poll_interval=0.01)
        await dispatcher.start()
        await asyncio.wait_for(started.wait(), 1)
        await dispatcher.stop()
        self.assertTrue(cancelled.is_set())
        self.assertEqual(dispatcher.in_flight, 0)


def _capability_step(step_id: str, capability_id: str, case: str) -> dict[str, Any]:
    return {
        "id": step_id,
        "kind": "capability",
        "capabilityId": capability_id,
        "capabilityConfig": {"case": case},
        "inputs": [],
        "outputs": [{"key": "text", "type": "string"}],
    }


def _workflow(*steps: dict[str, Any]) -> dict[str, Any]:
    return {"steps": list(steps)}


class _SwitchableProvider:
    """Fake capability provider whose behaviour is selected by step config ``case``."""

    external_receipt_required = False

    def __init__(
        self,
        capability_id: str,
        gpu_mode: str,
        events: dict[str, dict[str, asyncio.Event]],
        started: dict[str, float],
    ) -> None:
        self.capability_id = capability_id
        self.gpu_mode = gpu_mode
        self._events = events
        self._started = started
        self.validated: list[str] = []

    async def validate_config(self, config: dict[str, Any]) -> None:
        self.validated.append(str(config.get("case")))
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        case = str(ctx.config.get("case"))
        self._started[case] = time.monotonic()
        ev = self._events[case]
        ev["entered"].set()
        await ev["release"].wait()
        return ProviderOutcome(
            status="completed",
            outputs={"text": case},
            receipt_state=ExternalReceiptState.COMPLETED,
        )


class StepLevelRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def _submit(self, service: RunService, steps: tuple[dict[str, Any], ...]) -> str:
        submitted = await service.submit_run(
            SubmitRunRequest(
                projectKey="dispatch-test",
                sceneId="test-scene",
                workflow=_workflow(*steps),
                inputValues={},
            ),
            owner_user_id=None,
            enforce_user_cap=False,
        )
        return str(submitted.runId)

    async def test_general_steps_of_second_run_proceed_while_gpu_permit_held(self) -> None:
        store = MemoryRunStore()
        registry = ProviderRegistry()
        events = {
            name: {"entered": asyncio.Event(), "release": asyncio.Event()}
            for name in ("a-gpu", "b-general", "b-gpu")
        }
        started: dict[str, float] = {}
        registry.register(_SwitchableProvider("core.comfyui", "shared", events, started))
        registry.register(_SwitchableProvider("core.llm", "none", events, started))
        scheduler = ResourceScheduler(gpu_limit=1, general_limit=4)
        executor = WorkflowExecutor(store, registry, scheduler)
        service = RunService(store, executor=executor)

        a_id = await self._submit(service, (_capability_step("a-gpu", "core.comfyui", "a-gpu"),))
        dispatcher = RunDispatcher(
            store, lambda: RunTarget(executor=executor), project_key="dispatch-test", poll_interval=0.01
        )
        await dispatcher.start()
        try:
            await asyncio.wait_for(events["a-gpu"]["entered"].wait(), 2)
            # Submit B only after A holds the GPU permit: claim order must not
            # depend on identical created_at timestamps in the memory store.
            b_id = await self._submit(
                service,
                (
                    _capability_step("b-general", "core.llm", "b-general"),
                    _capability_step("b-gpu", "core.comfyui", "b-gpu"),
                ),
            )
            # Run B's general step enters the general pool while run A holds the only GPU permit.
            await asyncio.wait_for(events["b-general"]["entered"].wait(), 2)
            events["b-general"]["release"].set()
            await _wait_until_async(lambda: self._step_status(store, b_id, "b-general"), "completed")
            await _wait_until(lambda: scheduler.metrics()["gpuQueuedSteps"] == 1)
            self.assertNotIn("b-gpu", started, "run B's GPU step must wait for run A's GPU permit")
            self.assertEqual(scheduler.metrics()["gpuActiveSteps"], 1)
            queued_state = (await store.get_run(UUID(b_id))).snapshot["stepStates"].get("b-gpu") or {}
            self.assertNotIn("startedAt", queued_state, "queued GPU step must not record startedAt")

            released_at = time.monotonic()
            events["a-gpu"]["release"].set()
            await asyncio.wait_for(events["b-gpu"]["entered"].wait(), 2)
            self.assertGreaterEqual(started["b-gpu"], released_at)
            running_state = (await store.get_run(UUID(b_id))).snapshot["stepStates"].get("b-gpu") or {}
            self.assertTrue(running_state.get("startedAt"))
            events["b-gpu"]["release"].set()
            await _wait_until_async(lambda: self._run_status(store, b_id), "completed")
            await _wait_until_async(lambda: self._run_status(store, a_id), "completed")
            self.assertEqual(scheduler.metrics()["gpuActiveSteps"], 0)
        finally:
            await dispatcher.stop()

    async def test_cancel_interrupts_run_waiting_for_gpu_permit(self) -> None:
        store = MemoryRunStore()
        registry = ProviderRegistry()
        events = {
            name: {"entered": asyncio.Event(), "release": asyncio.Event()}
            for name in ("a-gpu", "b-gpu")
        }
        started: dict[str, float] = {}
        registry.register(_SwitchableProvider("core.comfyui", "shared", events, started))
        cancel_registry = CancelRegistry()
        scheduler = ResourceScheduler(gpu_limit=1, general_limit=4)
        executor = WorkflowExecutor(store, registry, scheduler, cancel_registry=cancel_registry)
        service = RunService(store, executor=executor, cancel_registry=cancel_registry)

        a_id = await self._submit(service, (_capability_step("a-gpu", "core.comfyui", "a-gpu"),))
        dispatcher = RunDispatcher(
            store, lambda: RunTarget(executor=executor), project_key="dispatch-test", poll_interval=0.01
        )
        await dispatcher.start()
        try:
            await asyncio.wait_for(events["a-gpu"]["entered"].wait(), 2)
            b_id = await self._submit(service, (_capability_step("b-gpu", "core.comfyui", "b-gpu"),))
            await _wait_until(lambda: scheduler.metrics()["gpuQueuedSteps"] == 1)
            self.assertNotIn("b-gpu", started)

            await service.cancel_run(b_id, CancelRunRequest(reason="cancel while waiting"))
            await _wait_until_async(lambda: self._run_status(store, b_id), "cancelled")
            self.assertNotIn("b-gpu", started, "cancelled run must never enter the GPU pool")
            self.assertEqual(scheduler.metrics()["gpuQueuedSteps"], 0)
            self.assertEqual(scheduler.metrics()["gpuActiveSteps"], 1)

            events["a-gpu"]["release"].set()
            await _wait_until_async(lambda: self._run_status(store, a_id), "completed")
            self.assertEqual(scheduler.metrics()["gpuActiveSteps"], 0)

            # The cancelled wait must not leak the permit: a new run can take it.
            c_id = await self._submit(service, (_capability_step("c-gpu", "core.comfyui", "c-gpu"),))
            events["c-gpu"] = {"entered": asyncio.Event(), "release": asyncio.Event()}
            await asyncio.wait_for(events["c-gpu"]["entered"].wait(), 2)
            events["c-gpu"]["release"].set()
            await _wait_until_async(lambda: self._run_status(store, c_id), "completed")
        finally:
            await dispatcher.stop()

    async def test_cancel_while_waiting_does_not_run_capability_fallback(self) -> None:
        store = MemoryRunStore()
        registry = ProviderRegistry()
        events = {
            name: {"entered": asyncio.Event(), "release": asyncio.Event()}
            for name in ("a-gpu", "b-primary", "fb-llm")
        }
        started: dict[str, float] = {}
        registry.register(_SwitchableProvider("core.comfyui", "shared", events, started))
        fallback_provider = _SwitchableProvider("core.llm", "none", events, started)
        registry.register(fallback_provider)
        cancel_registry = CancelRegistry()
        scheduler = ResourceScheduler(gpu_limit=1, general_limit=4)
        executor = WorkflowExecutor(store, registry, scheduler, cancel_registry=cancel_registry)
        service = RunService(store, executor=executor, cancel_registry=cancel_registry)

        a_id = await self._submit(service, (_capability_step("a-gpu", "core.comfyui", "a-gpu"),))
        b_step = _capability_step("b-primary", "core.comfyui", "b-primary")
        b_step["fallback"] = {"capability": "core.llm", "config": {"case": "fb-llm"}}
        dispatcher = RunDispatcher(
            store, lambda: RunTarget(executor=executor), project_key="dispatch-test", poll_interval=0.01
        )
        await dispatcher.start()
        try:
            await asyncio.wait_for(events["a-gpu"]["entered"].wait(), 2)
            b_id = await self._submit(service, (b_step,))
            await _wait_until(lambda: scheduler.metrics()["gpuQueuedSteps"] == 1)
            await service.cancel_run(b_id, CancelRunRequest(reason="cancel before fallback"))
            await _wait_until_async(lambda: self._run_status(store, b_id), "cancelled")
            self.assertNotIn("fb-llm", started, "cancelled run must not invoke capability fallback")
            self.assertNotIn(
                "fb-llm", fallback_provider.validated,
                "cancelled run must not even validate a capability fallback",
            )
            events["a-gpu"]["release"].set()
            await _wait_until_async(lambda: self._run_status(store, a_id), "completed")
        finally:
            await dispatcher.stop()

    async def test_cancelled_for_each_item_is_recorded_as_cancelled(self) -> None:
        store = MemoryRunStore()
        registry = ProviderRegistry()
        events = {
            name: {"entered": asyncio.Event(), "release": asyncio.Event()}
            for name in ("a-gpu", "b-item")
        }
        started: dict[str, float] = {}
        registry.register(_SwitchableProvider("core.comfyui", "shared", events, started))
        cancel_registry = CancelRegistry()
        scheduler = ResourceScheduler(gpu_limit=1, general_limit=4)
        executor = WorkflowExecutor(store, registry, scheduler, cancel_registry=cancel_registry)
        service = RunService(store, executor=executor, cancel_registry=cancel_registry)

        a_id = await self._submit(service, (_capability_step("a-gpu", "core.comfyui", "a-gpu"),))
        item_step = _capability_step("b-items", "core.comfyui", "b-item")
        item_step["execution"] = {"mode": "for_each", "sourceRef": "input.items"}
        dispatcher = RunDispatcher(
            store, lambda: RunTarget(executor=executor), project_key="dispatch-test", poll_interval=0.01
        )
        await dispatcher.start()
        try:
            await asyncio.wait_for(events["a-gpu"]["entered"].wait(), 2)
            submitted = await service.submit_run(
                SubmitRunRequest(
                    projectKey="dispatch-test",
                    sceneId="test-scene",
                    workflow=_workflow(item_step),
                    inputValues={"items": [1]},
                ),
                owner_user_id=None,
                enforce_user_cap=False,
            )
            b_id = str(submitted.runId)
            await _wait_until(lambda: scheduler.metrics()["gpuQueuedSteps"] == 1)
            await service.cancel_run(b_id, CancelRunRequest(reason="cancel for_each wait"))
            await _wait_until_async(lambda: self._run_status(store, b_id), "cancelled")
            self.assertEqual(await self._step_status(store, b_id, "b-items"), "cancelled")
            state = (await store.get_run(UUID(b_id))).snapshot["stepStates"]["b-items"]
            self.assertEqual((state.get("items") or [{}])[0].get("status"), "cancelled")
            events["a-gpu"]["release"].set()
            await _wait_until_async(lambda: self._run_status(store, a_id), "completed")
        finally:
            await dispatcher.stop()

    @staticmethod
    async def _step_status(store: MemoryRunStore, run_id: str, step_id: str) -> str:
        run = await store.get_run(UUID(run_id))
        assert run is not None
        return str(((run.snapshot.get("stepStates") or {}).get(step_id) or {}).get("status") or "")

    @staticmethod
    async def _run_status(store: MemoryRunStore, run_id: str) -> str:
        run = await store.get_run(UUID(run_id))
        assert run is not None
        return str(run.status)


async def _wait_until_async(read: Any, expected: Any, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await read() == expected:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"condition not reached before timeout: {expected!r}")


if __name__ == "__main__":
    unittest.main()
