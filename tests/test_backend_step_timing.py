"""Regression tests: step/item timing is persisted while running and frozen on exit."""
from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from backend.domains.runs.service import _to_run_response, _to_wire_shape
from backend.engine.contracts import ExternalReceiptState, ProviderContext, ProviderOutcome, ProviderRegistry
from backend.engine.executor import WorkflowExecutor
from backend.engine.queue import MemoryRunStore, StoredRun
from backend.engine.scheduler import ResourceScheduler


def _old_iso() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat().replace("+00:00", "Z")


def _step(step_id: str = "generate", *, execution: dict[str, Any] | None = None, condition: bool = True) -> dict[str, Any]:
    step: dict[str, Any] = {
        "id": step_id,
        "kind": "capability",
        "capabilityId": "core.code",
        "capabilityConfig": {},
        "inputs": [],
        "outputs": [{"key": "text", "type": "string"}],
    }
    if execution is not None:
        step["execution"] = execution
    if not condition:
        step["startCondition"] = {
            "match": "all",
            "rules": [{"id": "never", "leftRef": "input.missing", "operator": "eq", "rightValue": True}],
        }
    return step


class _TimedProvider:
    capability_id = "core.code"
    gpu_mode = "none"
    external_receipt_required = False

    def __init__(self, *, fail: bool = False, gate: asyncio.Event | None = None, release: asyncio.Event | None = None) -> None:
        self.fail = fail
        self.gate = gate
        self.release = release
        self.starts: list[str] = []
        self.cancel_seen: list[bool] = []

    async def validate_config(self, config: dict[str, Any]) -> None:
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        self.starts.append(ctx.item_key)
        self.cancel_seen.append(ctx.cancel_event.is_set())
        if self.gate is not None:
            self.gate.set()
        if self.release is not None:
            await self.release.wait()
        if self.fail:
            return ProviderOutcome(status="failed", error_code="STEP_FAILED", error_message="boom")
        return ProviderOutcome(status="completed", outputs={"text": "ok"}, receipt_state=ExternalReceiptState.COMPLETED)


class StepTimingTests(unittest.IsolatedAsyncioTestCase):
    async def _claim(
        self,
        *,
        workflow: dict[str, Any],
        provider: _TimedProvider,
        step_states: dict[str, Any] | None = None,
        input_values: dict[str, Any] | None = None,
        reserved_credits: int = 0,
    ) -> tuple[MemoryRunStore, StoredRun]:
        store = MemoryRunStore()
        registry = ProviderRegistry()
        registry.register(provider)
        executor = WorkflowExecutor(store, registry, ResourceScheduler())
        snapshot: dict[str, Any] = {"workflow": workflow, "stepStates": step_states or {}}
        submitted = await store.submit_run(
            run_id=uuid4(),
            project_key="step-timing",
            scene_id="image_generation",
            scene_version=None,
            owner_user_id=None,
            package_run_id=None,
            resumed_from_run_id=None,
            rerun_from_run_id=None,
            step_count=len(workflow["steps"]),
            max_reserved_credits=reserved_credits,
            submission={"inputValues": input_values or {}},
            snapshot=snapshot,
        )
        claimed = await store.claim_next("step-timing", uuid4(), 30)
        assert claimed is not None
        self.executor = executor
        return store, claimed

    def _state(self, run: StoredRun, step_id: str = "generate") -> dict[str, Any]:
        states = run.snapshot.get("stepStates") or {}
        state = states.get(step_id) or {}
        self.assertIsInstance(state, dict)
        return state

    async def test_running_step_is_persisted_then_frozen(self) -> None:
        gate, release = asyncio.Event(), asyncio.Event()
        provider = _TimedProvider(gate=gate, release=release)
        store, claimed = await self._claim(workflow={"steps": [_step()]}, provider=provider)
        task = asyncio.create_task(self.executor.execute_claimed(claimed))
        await asyncio.wait_for(gate.wait(), 2)
        running = self._state(await store.get_run(claimed.run_id))
        self.assertEqual(running["status"], "running")
        self.assertTrue(running.get("startedAt"))
        self.assertNotIn("finishedAt", running)
        self.assertNotIn("durationMs", running)
        running_row = await store.get_run(claimed.run_id)
        self.assertEqual(_to_run_response(running_row).steps[0]["startedAt"], running["startedAt"])
        self.assertEqual(_to_wire_shape(running_row)["steps"][0]["startedAt"], running["startedAt"])
        release.set()
        final = await asyncio.wait_for(task, 2)
        state = self._state(final)
        self.assertEqual(state["status"], "completed")
        self.assertTrue(state["startedAt"])
        self.assertTrue(state["finishedAt"])
        self.assertIsInstance(state["durationMs"], int)
        self.assertGreaterEqual(state["durationMs"], 0)
        self.assertEqual(_to_run_response(final).steps[0]["durationMs"], state["durationMs"])
        self.assertEqual(_to_wire_shape(final)["steps"][0]["durationMs"], state["durationMs"])

    async def test_failed_step_freezes_duration(self) -> None:
        provider = _TimedProvider(fail=True)
        _, claimed = await self._claim(workflow={"steps": [_step()]}, provider=provider)
        final = await self.executor.execute_claimed(claimed)
        state = self._state(final)
        self.assertEqual(final.status, "failed")
        self.assertEqual(state["status"], "failed")
        self.assertTrue(state.get("startedAt"))
        self.assertTrue(state.get("finishedAt"))
        self.assertIsInstance(state.get("durationMs"), int)

    async def test_skipped_and_empty_steps_have_no_timing(self) -> None:
        provider = _TimedProvider()
        workflow = {"steps": [_step("skip", condition=False), _step("empty", execution={"mode": "for_each", "sourceRef": "input.items"})]}
        _, claimed = await self._claim(workflow=workflow, provider=provider, input_values={"items": []})
        final = await self.executor.execute_claimed(claimed)
        for sid in ("skip", "empty"):
            state = self._state(final, sid)
            self.assertNotIn("startedAt", state)
            self.assertNotIn("finishedAt", state)
            self.assertNotIn("durationMs", state)

    async def test_sequential_items_persist_running_and_completed(self) -> None:
        gate, release = asyncio.Event(), asyncio.Event()
        provider = _TimedProvider(gate=gate, release=release)
        store, claimed = await self._claim(
            workflow={"steps": [_step(execution={"mode": "for_each", "sourceRef": "input.items"})]},
            provider=provider,
            input_values={"items": [1, 2]},
        )
        task = asyncio.create_task(self.executor.execute_claimed(claimed))
        await asyncio.wait_for(gate.wait(), 2)
        running = self._state(await store.get_run(claimed.run_id))
        items = running.get("items") or []
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["index"], 0)
        self.assertEqual(items[0]["status"], "running")
        self.assertTrue(items[0].get("startedAt"))
        self.assertNotIn("durationMs", items[0])
        release.set()
        final = await asyncio.wait_for(task, 2)
        items = self._state(final).get("items") or []
        self.assertEqual([item["index"] for item in items], [0, 1])
        for item in items:
            self.assertEqual(item["status"], "completed")
            self.assertTrue(item.get("startedAt"))
            self.assertTrue(item.get("finishedAt"))
            self.assertIsInstance(item.get("durationMs"), int)
        state = self._state(final)
        self.assertTrue(state.get("startedAt"))
        self.assertTrue(state.get("finishedAt"))

    async def test_completed_item_and_credits_are_persisted_together(self) -> None:
        second_started = asyncio.Event()
        release = asyncio.Event()

        class SecondItemGate(_TimedProvider):
            async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
                if ctx.item_key == "item:1":
                    second_started.set()
                    await release.wait()
                return await super().execute(ctx)

        step = _step(execution={"mode": "for_each", "sourceRef": "input.items"})
        step["unitCredits"] = 3
        store, claimed = await self._claim(
            workflow={"steps": [step]}, provider=SecondItemGate(),
            input_values={"items": [1, 2]}, reserved_credits=6,
        )
        task = asyncio.create_task(self.executor.execute_claimed(claimed))
        try:
            await asyncio.wait_for(second_started.wait(), 2)
            pending = await store.get_run(claimed.run_id)
            self.assertEqual(self._state(pending)["items"][0]["status"], "completed")
            self.assertEqual(pending.snapshot["chargedUnits"], 3)
        finally:
            release.set()
            final = await asyncio.wait_for(task, 2)
        self.assertEqual(final.settled_credits, 6)

    async def test_concurrent_items_and_reused_item_keep_timing(self) -> None:
        gate, release = asyncio.Event(), asyncio.Event()
        provider = _TimedProvider(gate=gate, release=release)
        old_start, old_duration = _old_iso(), 123
        prior_item = {
            "index": 0, "status": "completed", "outputs": {"text": "old"},
            "startedAt": old_start, "finishedAt": old_start, "durationMs": old_duration,
        }
        store, claimed = await self._claim(
            workflow={"steps": [_step(execution={"mode": "for_each", "sourceRef": "input.items", "itemConcurrency": 2})]},
            provider=provider,
            step_states={"generate": {"stepId": "generate", "status": "running", "items": [prior_item]}},
            input_values={"items": [1, 2, 3]},
        )
        task = asyncio.create_task(self.executor.execute_claimed(claimed))
        await asyncio.wait_for(gate.wait(), 2)
        await asyncio.sleep(0.02)
        running_items = self._state(await store.get_run(claimed.run_id)).get("items") or []
        running_indices = {item["index"]: item for item in running_items}
        self.assertIn(1, running_indices)
        self.assertIn(2, running_indices)
        self.assertTrue(running_indices[1].get("startedAt"))
        self.assertTrue(running_indices[2].get("startedAt"))
        release.set()
        final = await asyncio.wait_for(task, 2)
        items = {item["index"]: item for item in self._state(final).get("items") or []}
        self.assertEqual(items[0]["startedAt"], old_start)
        self.assertEqual(items[0]["durationMs"], old_duration)
        for index in (1, 2):
            self.assertTrue(items[index].get("finishedAt"))
            self.assertIsInstance(items[index].get("durationMs"), int)
        for event in await store.list_events(claimed.run_id):
            if event.event_type == "step.item.completed":
                self.assertIn(event.payload["itemIndex"], (0, 1, 2))

    async def test_recovery_uses_fresh_start(self) -> None:
        stale = _old_iso()
        provider = _TimedProvider()
        _, claimed = await self._claim(
            workflow={"steps": [_step()]},
            provider=provider,
            step_states={"generate": {"stepId": "generate", "status": "running", "startedAt": stale}},
        )
        final = await self.executor.execute_claimed(claimed)
        state = self._state(final)
        self.assertNotEqual(state.get("startedAt"), stale)
        self.assertTrue(state.get("finishedAt"))
        self.assertIsInstance(state.get("durationMs"), int)

    async def test_cancel_freezes_active_timing(self) -> None:
        gate, release = asyncio.Event(), asyncio.Event()
        provider = _TimedProvider(gate=gate, release=release)
        store, claimed = await self._claim(workflow={"steps": [_step()]}, provider=provider)
        task = asyncio.create_task(self.executor.execute_claimed(claimed))
        await asyncio.wait_for(gate.wait(), 2)
        await store.request_cancel(claimed.run_id)
        release.set()
        final = await asyncio.wait_for(task, 2)
        state = self._state(final)
        self.assertEqual(final.status, "cancelled")
        self.assertTrue(state.get("startedAt"))
        self.assertTrue(state.get("finishedAt"))
        self.assertIsInstance(state.get("durationMs"), int)


if __name__ == "__main__":
    unittest.main()
