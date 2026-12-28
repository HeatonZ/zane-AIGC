"""Regression tests for the stepId fallback contract (definite failure -> later step)."""
from __future__ import annotations

import unittest
from typing import Any
from uuid import uuid4

from backend.domains.runs.models import SubmitRunRequest
from backend.domains.runs.service import RunService
from backend.engine.contracts import ExternalReceiptState, ProviderContext, ProviderOutcome, ProviderRegistry
from backend.engine.executor import WorkflowExecutor, _match_step_fallback
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler


class _FailingProvider:
    capability_id = "core.http_request"
    gpu_mode = "none"
    external_receipt_required = False

    def __init__(self, code: str = "THIRD_PARTY_HTTP_ERROR", unknown: bool = False) -> None:
        self.code = code
        self.unknown = unknown
        self.calls = 0

    async def validate_config(self, config: dict[str, Any]) -> None:
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        self.calls += 1
        return ProviderOutcome(
            status="failed",
            error_code=self.code,
            error_message="upstream rejected",
            outcome_unknown=self.unknown,
        )


class _OkProvider:
    capability_id = "core.code"
    gpu_mode = "none"
    external_receipt_required = False

    def __init__(self) -> None:
        self.calls = 0

    async def validate_config(self, config: dict[str, Any]) -> None:
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        self.calls += 1
        return ProviderOutcome(status="completed", outputs={"text": "local-ok"}, receipt_state=ExternalReceiptState.COMPLETED)


def _workflow(*, error_codes=("THIRD_PARTY_HTTP_ERROR",), condition=None, fallback_step="local") -> dict[str, Any]:
    fallback: dict[str, Any] = {"stepId": fallback_step, "on": "definite_failure", "errorCodes": list(error_codes)}
    if condition is not None:
        fallback["condition"] = condition
    return {
        "steps": [
            {
                "id": "gpt",
                "kind": "capability",
                "capabilityId": "core.http_request",
                "capabilityConfig": {},
                "inputs": [],
                "outputs": [{"key": "text", "type": "string"}],
                "fallback": fallback,
            },
            {
                "id": "local",
                "kind": "capability",
                "capabilityId": "core.code",
                "capabilityConfig": {},
                "inputs": [],
                "outputs": [{"key": "text", "type": "string"}],
                # Normally skipped in auto mode; a fallback must promote it past startCondition.
                "startCondition": {
                    "match": "all",
                    "rules": [
                        {"id": "local", "leftRef": "input.provider", "operator": "equals",
                         "rightValue": "local", "valueSource": "literal"}
                    ],
                },
            },
        ]
    }


async def _run(workflow: dict[str, Any], input_values: dict[str, Any], fail: _FailingProvider, ok: _OkProvider):
    store = MemoryRunStore()
    registry = ProviderRegistry()
    registry.register(fail)
    registry.register(ok)
    executor = WorkflowExecutor(store, registry, ResourceScheduler())
    run_service = RunService(store, executor=executor)
    await run_service.submit_run(
        SubmitRunRequest(projectKey="fb-test", sceneId="image_generation", workflow=workflow, inputValues=input_values),
        owner_user_id=None,
        enforce_user_cap=False,
    )
    claimed = await store.claim_next("fb-test", uuid4(), 30)
    assert claimed is not None
    return await executor.execute_claimed(claimed)


class StepFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_matching_failure_promotes_later_step(self) -> None:
        fail, ok = _FailingProvider(), _OkProvider()
        finished = await _run(_workflow(), {"provider": "auto"}, fail, ok)
        self.assertEqual(finished.status, "completed")
        steps = {s["stepId"]: s for s in (finished.snapshot.get("stepStates") or {}).values()}
        self.assertEqual(steps["gpt"]["status"], "failed")
        self.assertEqual(steps["gpt"]["fallbackStepId"], "local")
        self.assertEqual(steps["local"]["status"], "completed")
        self.assertEqual(ok.calls, 1)
        final = {o["key"]: o["value"] for o in (finished.snapshot.get("outputs") or [])}
        self.assertEqual(final["local"]["text"], "local-ok")

    async def test_non_matching_error_code_does_not_fall_back(self) -> None:
        fail, ok = _FailingProvider(code="SOMETHING_ELSE"), _OkProvider()
        finished = await _run(_workflow(), {"provider": "auto"}, fail, ok)
        self.assertEqual(finished.status, "failed")
        self.assertEqual(ok.calls, 0)

    async def test_outcome_unknown_blocks_fallback(self) -> None:
        fail, ok = _FailingProvider(unknown=True), _OkProvider()
        finished = await _run(_workflow(), {"provider": "auto"}, fail, ok)
        self.assertEqual(finished.status, "failed")
        self.assertEqual(ok.calls, 0)

    async def test_fallback_condition_gate(self) -> None:
        condition = {"match": "all", "rules": [
            {"id": "auto", "leftRef": "input.provider", "operator": "equals",
             "rightValue": "auto", "valueSource": "literal"}
        ]}
        # provider != auto -> condition false -> no fallback
        fail, ok = _FailingProvider(), _OkProvider()
        finished = await _run(_workflow(condition=condition), {"provider": "gpt"}, fail, ok)
        self.assertEqual(finished.status, "failed")
        self.assertEqual(ok.calls, 0)

    async def test_fallback_target_must_be_later_step(self) -> None:
        fail, ok = _FailingProvider(), _OkProvider()
        finished = await _run(_workflow(fallback_step="missing"), {"provider": "auto"}, fail, ok)
        self.assertEqual(finished.status, "failed")
        self.assertEqual(ok.calls, 0)

    def test_matcher_ignores_capability_style_fallback(self) -> None:
        out = ProviderOutcome(status="failed", error_code="THIRD_PARTY_HTTP_ERROR")
        step = {"id": "x", "fallback": {"capability": "core.http_request", "errorCodes": ["THIRD_PARTY_HTTP_ERROR"]}}
        self.assertIsNone(_match_step_fallback(step, out, {}, {}))


if __name__ == "__main__":
    unittest.main()
