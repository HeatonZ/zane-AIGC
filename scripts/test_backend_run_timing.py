"""Regression tests: completed/failed runs must persist startedAt, finishedAt, durationMs."""
from __future__ import annotations

import unittest
from typing import Any
from uuid import uuid4

from backend.domains.runs.models import SubmitRunRequest
from backend.domains.runs.service import RunService
from backend.engine.contracts import ExternalReceiptState, ProviderContext, ProviderOutcome, ProviderRegistry
from backend.engine.executor import WorkflowExecutor
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler


class _OkProvider:
    capability_id = "core.code"
    gpu_mode = "none"
    external_receipt_required = False

    async def validate_config(self, config: dict[str, Any]) -> None:
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        return ProviderOutcome(status="completed", outputs={"text": "ok"}, receipt_state=ExternalReceiptState.COMPLETED)


class _FailProvider:
    capability_id = "core.code"
    gpu_mode = "none"
    external_receipt_required = False

    async def validate_config(self, config: dict[str, Any]) -> None:
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        return ProviderOutcome(status="failed", error_code="STEP_FAILED", error_message="boom")


def _run(provider: Any) -> Any:
    store = MemoryRunStore()
    registry = ProviderRegistry()
    registry.register(provider)
    executor = WorkflowExecutor(store, registry, ResourceScheduler())
    run_service = RunService(store, executor=executor)
    import asyncio

    async def go():
        submitted = await run_service.submit_run(
            SubmitRunRequest(
                projectKey="timing-test",
                sceneId="image_generation",
                workflow={"steps": [{
                    "id": "generate",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "capabilityConfig": {},
                    "inputs": [],
                    "outputs": [{"key": "text", "type": "string"}],
                }]},
                inputValues={},
            ),
            owner_user_id=None,
            enforce_user_cap=False,
        )
        claimed = await store.claim_next("timing-test", uuid4(), 30)
        assert claimed is not None
        finished = await executor.execute_claimed(claimed)
        return await run_service.get_run(str(submitted.runId))

    return asyncio.run(go())


class RunTimingTests(unittest.TestCase):
    def test_completed_run_has_timing(self) -> None:
        view = _run(_OkProvider())
        self.assertEqual(view.status, "completed")
        self.assertTrue(view.startedAt, "startedAt must be set")
        self.assertTrue(view.finishedAt, "finishedAt must be set")
        self.assertIsNotNone(view.durationMs, "durationMs must be set")
        self.assertGreaterEqual(view.durationMs, 0)

    def test_failed_run_has_timing(self) -> None:
        view = _run(_FailProvider())
        self.assertEqual(view.status, "failed")
        self.assertTrue(view.startedAt)
        self.assertTrue(view.finishedAt)
        self.assertIsNotNone(view.durationMs)


if __name__ == "__main__":
    unittest.main()
