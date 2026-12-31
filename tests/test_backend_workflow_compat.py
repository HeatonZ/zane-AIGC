"""Regression tests for scene workflow compatibility and long-run lease renewal."""
from __future__ import annotations

import asyncio
from typing import Any
import unittest

from backend.core.errors import ApiError
from backend.domains.runs.models import SubmitRunRequest
from backend.domains.runs.service import RunService, _validate_workflow_capabilities
from backend.engine.contracts import (
    ExternalReceiptState,
    ProviderContext,
    ProviderOutcome,
    ProviderRegistry,
    step_capability_id,
)
from backend.engine import executor as executor_module
from backend.engine.executor import WorkflowExecutor, _evaluate_condition
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler


class _EchoProvider:
    capability_id = "core.code"
    gpu_mode = "none"
    external_receipt_required = False

    def __init__(self, delay: float = 0.0, gate: asyncio.Event | None = None) -> None:
        self.delay = delay
        self.gate = gate
        self.calls = 0

    async def validate_config(self, config: dict[str, Any]) -> None:
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        self.calls += 1
        if self.gate is not None:
            # Lets the test decide when the provider may finish instead of racing a wall-clock sleep.
            await self.gate.wait()
        if self.delay:
            await asyncio.sleep(self.delay)
        return ProviderOutcome(
            status="completed",
            outputs={"text": "ok"},
            receipt_state=ExternalReceiptState.COMPLETED,
        )


class TestSceneCapabilityCompatibility(unittest.TestCase):
    def test_scene_step_resolves_capability_id_and_shape_marker(self) -> None:
        step = {
            "id": "generate",
            "kind": "capability",
            "capabilityId": "core.mcp_tool",
            "capabilityConfig": {},
        }
        self.assertEqual(step_capability_id(step), "core.mcp_tool")
        self.assertIsNone(step_capability_id({"id": "review", "kind": "review"}))
        self.assertIsNone(step_capability_id({"id": "shape", "kind": "capability"}))

    def test_current_capability_takes_precedence(self) -> None:
        step = {
            "id": "generate",
            "capability": "core.code",
            "capabilityId": "core.mcp_tool",
            "kind": "capability",
        }
        self.assertEqual(step_capability_id(step), "core.code")

    def test_service_validates_scene_steps_without_capability_field(self) -> None:
        steps = _validate_workflow_capabilities(
            {
                "steps": [
                    {"id": "size", "kind": "capability", "capabilityId": "core.code"},
                    {"id": "review", "kind": "review"},
                ]
            }
        )
        self.assertEqual(len(steps), 2)
        with self.assertRaises(ApiError) as ctx:
            _validate_workflow_capabilities(
                {"steps": [{"id": "bad", "kind": "capability", "capabilityId": "core.unknown"}]}
            )
        self.assertEqual(ctx.exception.code, "UNSUPPORTED_CAPABILITY")


class TestSceneConditionDsl(unittest.TestCase):
    def test_scene_operators_and_match_any(self) -> None:
        cond = {
            "match": "any",
            "rules": [
                {"leftRef": "input.provider", "operator": "equals", "rightValue": "local"},
                {"leftRef": "input.images", "operator": "is_not_empty"},
            ],
        }
        self.assertTrue(_evaluate_condition(cond, {"provider": "gpt", "images": ["a"]}, {}, None, None))
        self.assertFalse(_evaluate_condition(cond, {"provider": "gpt", "images": []}, {}, None, None))

    def test_numeric_and_empty_operators(self) -> None:
        self.assertTrue(
            _evaluate_condition(
                {"rules": [{"leftRef": "input.mp", "operator": "greater_than", "rightValue": "1"}]},
                {"mp": "2"},
                {},
                None,
                None,
            )
        )
        self.assertTrue(
            _evaluate_condition(
                {"rules": [{"leftRef": "input.mp", "operator": "less_or_equal", "rightValue": 1}]},
                {"mp": "1"},
                {},
                None,
                None,
            )
        )
        self.assertTrue(
            _evaluate_condition(
                {"rules": [{"leftRef": "input.images", "operator": "is_empty"}]},
                {"images": {}},
                {},
                None,
                None,
            )
        )

    def test_omitted_right_value_defaults_to_empty_string(self) -> None:
        cond = {"rules": [{"leftRef": "input.mp", "operator": "equals"}]}
        self.assertTrue(_evaluate_condition(cond, {"mp": ""}, {}, None, None))
        self.assertFalse(_evaluate_condition(cond, {"mp": "gpt"}, {}, None, None))

    def test_canonical_operators_keep_previous_semantics(self) -> None:
        cond = {
            "mode": "all",
            "rules": [
                {"leftRef": "input.provider", "operator": "eq", "rightValue": "gpt"},
                {"leftRef": "input.images", "operator": "not_empty"},
            ],
        }
        self.assertTrue(_evaluate_condition(cond, {"provider": "gpt", "images": ["a"]}, {}, None, None))
        self.assertFalse(_evaluate_condition(cond, {"provider": "gpt", "images": []}, {}, None, None))


class TestWorkflowExecutionCompatibility(unittest.IsolatedAsyncioTestCase):
    async def test_scene_style_step_executes_and_heartbeat_stops(self) -> None:
        store = MemoryRunStore()
        provider = _EchoProvider(delay=0.08)
        registry = ProviderRegistry()
        registry.register(provider)
        executor = WorkflowExecutor(store, registry, ResourceScheduler())
        run_service = RunService(store, executor=executor)

        workflow = {
            "steps": [
                {
                    "id": "generate",
                    "kind": "capability",
                    "capabilityId": "core.code",
                    "capabilityConfig": {},
                    "inputs": [{"key": "prompt", "sourceRef": "input.prompt"}],
                    "outputs": [{"key": "text", "type": "string"}],
                }
            ]
        }
        submitted = await run_service.submit_run(
            SubmitRunRequest(
                projectKey="compat-test",
                sceneId="image_generation",
                workflow=workflow,
                inputValues={"prompt": "test"},
            ),
            owner_user_id=None,
            enforce_user_cap=False,
        )
        original_renew = store.renew_lease
        renew_calls: list[tuple[Any, Any, int]] = []

        async def counting_renew(run_id: Any, claim_token: Any, lease_seconds: int) -> Any:
            renew_calls.append((run_id, claim_token, lease_seconds))
            return await original_renew(run_id, claim_token, lease_seconds)

        store.renew_lease = counting_renew  # type: ignore[method-assign]
        old_interval = executor_module.LEASE_RENEW_INTERVAL_SECONDS
        executor_module.LEASE_RENEW_INTERVAL_SECONDS = 0.01
        try:
            claimed = await store.claim_next("compat-test", submit_run_token(), 30)
            self.assertIsNotNone(claimed)
            assert claimed is not None
            finished = await executor.execute_claimed(claimed)
            self.assertEqual(finished.status, "completed")
            self.assertEqual(provider.calls, 1)
            self.assertGreater(len(renew_calls), 1)
            count_at_finish = len(renew_calls)
            await asyncio.sleep(0.05)
            self.assertEqual(len(renew_calls), count_at_finish)
            self.assertEqual(str(submitted.runId), str(finished.run_id))
        finally:
            executor_module.LEASE_RENEW_INTERVAL_SECONDS = old_interval

    async def test_heartbeat_retries_transient_renewal_failure(self) -> None:
        store = MemoryRunStore()
        # The provider is gated on the heartbeat: it only finishes once the lease has been
        # renewed three times. Completion no longer depends on wall-clock time vs provider
        # delay, so a slow machine cannot cut the heartbeat short; a heartbeat that stops
        # retrying after the first failure leaves the run blocked and the watchdog fails it.
        renewals_observed = asyncio.Event()
        provider = _EchoProvider(gate=renewals_observed)
        registry = ProviderRegistry()
        registry.register(provider)
        executor = WorkflowExecutor(store, registry, ResourceScheduler())
        run_service = RunService(store, executor=executor)
        submitted = await run_service.submit_run(
            SubmitRunRequest(
                projectKey="compat-test",
                sceneId="image_generation",
                workflow={
                    "steps": [
                        {
                            "id": "generate",
                            "kind": "capability",
                            "capabilityId": "core.code",
                            "capabilityConfig": {},
                            "inputs": [],
                            "outputs": [],
                        }
                    ]
                },
                inputValues={},
            ),
            owner_user_id=None,
            enforce_user_cap=False,
        )
        original_renew = store.renew_lease
        attempts = 0

        async def flaky_renew(run_id: Any, claim_token: Any, lease_seconds: int) -> Any:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("transient renew failure")
            renewed = await original_renew(run_id, claim_token, lease_seconds)
            if attempts >= 3:
                renewals_observed.set()
            return renewed

        store.renew_lease = flaky_renew  # type: ignore[method-assign]
        old_interval = executor_module.LEASE_RENEW_INTERVAL_SECONDS
        executor_module.LEASE_RENEW_INTERVAL_SECONDS = 0.01
        try:
            claimed = await store.claim_next("compat-test", submit_run_token(), 30)
            self.assertIsNotNone(claimed)
            assert claimed is not None
            finished = await asyncio.wait_for(executor.execute_claimed(claimed), timeout=10)
            self.assertEqual(finished.status, "completed")
            self.assertEqual(provider.calls, 1)
            self.assertGreaterEqual(attempts, 3)
            self.assertEqual(str(submitted.runId), str(finished.run_id))
        finally:
            executor_module.LEASE_RENEW_INTERVAL_SECONDS = old_interval


def submit_run_token() -> Any:
    from uuid import uuid4

    return uuid4()


if __name__ == "__main__":
    unittest.main()
