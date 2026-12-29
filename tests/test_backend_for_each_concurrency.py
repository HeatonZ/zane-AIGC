"""Unit tests for for_each concurrency resolution (maxConcurrency, maxConcurrencyRef, itemConcurrency) and nested scene parallelism."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
import unittest
from uuid import uuid4

from backend.core.errors import ApiError
from backend.engine.contracts import (
    ExternalReceiptState,
    ProviderContext,
    ProviderOutcome,
    ProviderRegistry,
)
from backend.engine.executor import WorkflowExecutor
from backend.engine.executor_eval import _resolve_for_each_concurrency
from backend.engine.providers.core import SceneProvider
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler


class _BarrierCodeProvider:
    capability_id = "core.code"
    gpu_mode = "none"
    external_receipt_required = False

    def __init__(self, expected_concurrent: int = 2) -> None:
        self.expected_concurrent = expected_concurrent
        self.active = 0
        self.peak = 0
        self._reached = asyncio.Event()
        self._lock = asyncio.Lock()

    async def validate_config(self, config: dict[str, Any]) -> None:
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        async with self._lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            if self.active >= self.expected_concurrent:
                self._reached.set()
        try:
            await asyncio.wait_for(self._reached.wait(), timeout=2.0)
            await asyncio.sleep(0.01)
            return ProviderOutcome(
                status="completed",
                outputs={"text": f"ok:{ctx.inputs.get('item')}"},
                receipt_state=ExternalReceiptState.COMPLETED,
            )
        finally:
            async with self._lock:
                self.active -= 1


class _FakeSceneService:
    def __init__(self, scene_id: str, workflow: dict[str, Any]) -> None:
        self._scene_id = scene_id
        self._workflow = workflow

    async def get_scene(self, scene_id: str) -> Any:
        if scene_id != self._scene_id:
            raise ApiError(404, "SCENE_NOT_FOUND", scene_id)
        return SimpleNamespace(sceneId=scene_id, name=scene_id, publishedVersion=1)

    async def get_version(self, scene_id: str, version: int) -> Any:
        if scene_id != self._scene_id or version != 1:
            raise ApiError(404, "SCENE_VERSION_NOT_FOUND", f"{scene_id}@{version}")
        return SimpleNamespace(sceneId=scene_id, version=1, snapshot={"workflow": self._workflow})


class ForEachConcurrencyTest(unittest.IsolatedAsyncioTestCase):
    def test_resolve_for_each_concurrency_precedence_and_validation(self) -> None:
        self.assertEqual(
            _resolve_for_each_concurrency({"maxConcurrency": 3}, {}, {}, item_count=5, has_carry=False),
            3,
        )
        self.assertEqual(
            _resolve_for_each_concurrency({"maxConcurrency": 10}, {}, {}, item_count=3, has_carry=False),
            3,
        )
        self.assertEqual(
            _resolve_for_each_concurrency({"maxConcurrency": 4}, {}, {}, item_count=5, has_carry=True),
            1,
        )
        self.assertEqual(
            _resolve_for_each_concurrency({"itemConcurrency": 2}, {}, {}, item_count=4, has_carry=False),
            2,
        )
        self.assertEqual(
            _resolve_for_each_concurrency(
                {"maxConcurrencyRef": "input.c"}, {"c": 3}, {}, item_count=5, has_carry=False
            ),
            3,
        )
        self.assertEqual(
            _resolve_for_each_concurrency(
                {"maxConcurrencyRef": "input.c"}, {"c": ""}, {}, item_count=5, has_carry=False
            ),
            5,
        )
        self.assertEqual(
            _resolve_for_each_concurrency(
                {"maxConcurrencyRef": "input.c"}, {}, {}, item_count=40, has_carry=False
            ),
            32,
        )
        for bad in (0, -1, 1.5, 33, "abc", True):
            with self.assertRaises(ApiError) as ctx:
                _resolve_for_each_concurrency(
                    {"maxConcurrencyRef": "input.c"}, {"c": bad}, {}, item_count=5, has_carry=False
                )
            self.assertEqual(ctx.exception.code, "INVALID_ITERATION_CONCURRENCY")

    async def test_top_level_for_each_honors_max_concurrency(self) -> None:
        store = MemoryRunStore()
        provider = _BarrierCodeProvider(expected_concurrent=2)
        registry = ProviderRegistry()
        registry.register(provider)
        executor = WorkflowExecutor(store, registry, ResourceScheduler(general_limit=4, gpu_limit=1))
        workflow = {
            "steps": [
                {
                    "id": "batch",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "execution": {"mode": "for_each", "sourceRef": "input.items", "maxConcurrency": 2},
                    "inputs": [{"key": "item", "sourceRef": "iteration.item"}],
                    "outputs": [{"key": "text", "type": "text"}],
                }
            ]
        }
        run_id = uuid4()
        await store.submit_run(
            run_id=run_id,
            project_key="default",
            scene_id="test",
            scene_version=1,
            owner_user_id=None,
            package_run_id=None,
            resumed_from_run_id=None,
            rerun_from_run_id=None,
            step_count=1,
            max_reserved_credits=0,
            submission={"inputValues": {"items": ["a", "b", "c"]}},
            snapshot={"workflow": workflow},
        )
        claimed = await store.claim_next("default", uuid4(), 30)
        assert claimed is not None
        final = await executor.execute_claimed(claimed)
        self.assertEqual(final.status, "completed")
        self.assertGreaterEqual(provider.peak, 2)
        items = final.snapshot["stepStates"]["batch"]["items"]
        self.assertEqual([it["outputs"]["text"] for it in items], ["ok:a", "ok:b", "ok:c"])

    async def test_top_level_for_each_honors_max_concurrency_ref(self) -> None:
        store = MemoryRunStore()
        provider = _BarrierCodeProvider(expected_concurrent=2)
        registry = ProviderRegistry()
        registry.register(provider)
        executor = WorkflowExecutor(store, registry, ResourceScheduler(general_limit=4, gpu_limit=1))
        workflow = {
            "steps": [
                {
                    "id": "batch",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "execution": {"mode": "for_each", "sourceRef": "input.items", "maxConcurrencyRef": "input.conc"},
                    "inputs": [{"key": "item", "sourceRef": "iteration.item"}],
                    "outputs": [{"key": "text", "type": "text"}],
                }
            ]
        }
        await store.submit_run(
            run_id=uuid4(),
            project_key="default",
            scene_id="test",
            scene_version=1,
            owner_user_id=None,
            package_run_id=None,
            resumed_from_run_id=None,
            rerun_from_run_id=None,
            step_count=1,
            max_reserved_credits=0,
            submission={"inputValues": {"items": ["x", "y"], "conc": 2}},
            snapshot={"workflow": workflow},
        )
        claimed = await store.claim_next("default", uuid4(), 30)
        assert claimed is not None
        final = await executor.execute_claimed(claimed)
        self.assertEqual(final.status, "completed")
        self.assertEqual(provider.peak, 2)

    async def test_nested_scene_for_each_honors_max_concurrency(self) -> None:
        child_workflow = {
            "inputs": [{"key": "items", "type": "json", "required": True}],
            "steps": [
                {
                    "id": "inner_batch",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "execution": {"mode": "for_each", "sourceRef": "input.items", "maxConcurrency": 2},
                    "inputs": [{"key": "item", "sourceRef": "iteration.item"}],
                    "outputs": [{"key": "text", "type": "text"}],
                }
            ],
            "outputs": [{"key": "texts", "type": "json", "sourceRef": "step.inner_batch.outputs.text"}],
        }
        store = MemoryRunStore()
        provider = _BarrierCodeProvider(expected_concurrent=2)
        scene_provider = SceneProvider(scene_service=_FakeSceneService("child_scene", child_workflow))
        registry = ProviderRegistry()
        registry.register(provider)
        registry.register(scene_provider)
        executor = WorkflowExecutor(store, registry, ResourceScheduler(general_limit=4, gpu_limit=1))
        parent_workflow = {
            "steps": [
                {
                    "id": "call_child",
                    "kind": "capability",
                    "capabilityId": "core.scene",
                    "capabilityConfig": {"sceneId": "child_scene", "version": 1},
                    "inputs": [{"key": "items", "sourceRef": "input.items"}],
                    "outputs": [{"key": "texts", "type": "json"}],
                }
            ]
        }
        await store.submit_run(
            run_id=uuid4(),
            project_key="default",
            scene_id="parent_scene",
            scene_version=1,
            owner_user_id=None,
            package_run_id=None,
            resumed_from_run_id=None,
            rerun_from_run_id=None,
            step_count=1,
            max_reserved_credits=0,
            submission={"inputValues": {"items": ["p", "q"]}},
            snapshot={"workflow": parent_workflow},
        )
        claimed = await store.claim_next("default", uuid4(), 30)
        assert claimed is not None
        final = await executor.execute_claimed(claimed)
        self.assertEqual(final.status, "completed")
        self.assertEqual(provider.peak, 2)
        self.assertEqual(
            final.snapshot["stepStates"]["call_child"]["outputs"]["texts"],
            ["ok:p", "ok:q"],
        )


if __name__ == "__main__":
    unittest.main()
