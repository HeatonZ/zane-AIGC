"""TDD tests for shared cross-generation run cancellation."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import unittest
from typing import Any
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.domains.runs.models import CancelRunRequest
from backend.engine.contracts import ProviderContext, ProviderOutcome, ProviderRegistry
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler


class _AsyncCancelProvider:
    """Provider that blocks on the shared cancel event and never completes on its own."""

    capability_id = "core.llm"
    gpu_mode = "none"
    external_receipt_required = False

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancel_seen = False

    async def validate_config(self, config: dict) -> None:
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        self.started.set()
        await ctx.cancel_event.wait()
        self.cancel_seen = True
        return ProviderOutcome(status="failed", error_code="CANCELLED", error_message="cancelled")


def _make_run(
    store: MemoryRunStore,
    run_id,
    *,
    capability: str = "core.llm",
    charged_units: Any | None = None,
):
    snapshot = {
        "workflow": {"steps": [{"id": "s1", "capability": capability}]},
        "stepStates": {},
    }
    if charged_units is not None:
        snapshot["chargedUnits"] = charged_units
    return store.submit_run(
        run_id=run_id,
        project_key="p1",
        scene_id="s1",
        scene_version=1,
        owner_user_id="u1",
        package_run_id=None,
        resumed_from_run_id=None,
        rerun_from_run_id=None,
        step_count=1,
        max_reserved_credits=0,
        submission={"inputValues": {}},
        snapshot=snapshot,
    )


class TestBackendHotupdateCancel(unittest.TestCase):
    def test_invalid_charged_units_does_not_leak_cancel_registration(self) -> None:
        from backend.engine.executor import WorkflowExecutor
        from backend.hotupdate.cancel import CancelRegistry

        async def run() -> None:
            store = MemoryRunStore()
            registry = CancelRegistry()
            executor = WorkflowExecutor(store, ProviderRegistry(), ResourceScheduler(), cancel_registry=registry)
            run_id = uuid4()
            await _make_run(store, run_id, charged_units="not-an-int")
            claimed = await store.claim_next("p1", uuid4(), 30)
            assert claimed is not None

            with self.assertRaises(ValueError):
                await executor.execute_claimed(claimed)

            self.assertEqual(registry._events, {})
            self.assertEqual(executor._active_cancels, {})

        asyncio.run(run())

    def test_cancel_registry_creates_and_reuses_event(self) -> None:
        from backend.hotupdate.cancel import CancelRegistry

        registry = CancelRegistry()
        run_id = uuid4()
        event = registry.event(run_id)
        self.assertIsInstance(event, asyncio.Event)
        self.assertIs(registry.event(run_id), event)

        # UUID and str-normalized keys refer to the same event; signal is idempotent.
        registry.signal(str(run_id))
        self.assertTrue(event.is_set())
        registry.signal(run_id)
        self.assertTrue(event.is_set())

        # Clear is safe when set or unset, and drops the registry entry for a new run cycle.
        registry.clear(run_id)
        self.assertTrue(event.is_set())
        registry.clear(run_id)
        self.assertEqual(registry._events, {})
        fresh = registry.event(str(run_id))
        self.assertIsNot(fresh, event)
        self.assertFalse(fresh.is_set())

    def test_signal_before_registration_does_not_create_entries(self) -> None:
        from backend.hotupdate.cancel import CancelRegistry

        registry = CancelRegistry()
        run_id = uuid4()

        # A cancel that arrives before the executor claims the run must not
        # create a retained slot; the durable run status carries it instead.
        registry.signal(run_id)
        self.assertEqual(registry._events, {})
        self.assertEqual(len(registry._events), 0)

        event = registry.event(run_id)
        self.assertFalse(event.is_set())
        registry.signal(run_id)
        self.assertTrue(event.is_set())

    def test_new_generation_cancel_reaches_old_executor(self) -> None:
        from backend.domains.runs.service import RunService
        from backend.engine.executor import WorkflowExecutor
        from backend.hotupdate.cancel import CancelRegistry

        async def run() -> None:
            store = MemoryRunStore()
            provider = _AsyncCancelProvider()
            registry = CancelRegistry()
            providers = ProviderRegistry()
            providers.register(provider)
            old_executor = WorkflowExecutor(store, providers, ResourceScheduler(), cancel_registry=registry)
            run_id = uuid4()
            await _make_run(store, run_id)
            claimed = await store.claim_next("p1", uuid4(), 30)
            assert claimed is not None

            task = asyncio.create_task(old_executor.execute_claimed(claimed))
            await asyncio.wait_for(provider.started.wait(), timeout=2)
            event = registry.event(run_id)
            self.assertFalse(event.is_set())

            # A new generation's RunService shares the host-owned registry.
            new_service = RunService(store, executor=object(), cancel_registry=registry)
            await new_service.cancel_run(str(run_id), CancelRunRequest(reason="stop"))
            self.assertTrue(event.is_set())

            result = await asyncio.wait_for(task, timeout=2)
            self.assertEqual(result.status, "cancelled")
            self.assertTrue(provider.cancel_seen)

        asyncio.run(run())

    def test_executor_releases_registry_entry_after_run(self) -> None:
        from backend.engine.executor import WorkflowExecutor
        from backend.hotupdate.cancel import CancelRegistry

        async def run() -> None:
            store = MemoryRunStore()
            provider = _AsyncCancelProvider()
            providers = ProviderRegistry()
            providers.register(provider)
            registry = CancelRegistry()
            executor = WorkflowExecutor(store, providers, ResourceScheduler(), cancel_registry=registry)
            run_id = uuid4()
            await _make_run(store, run_id)
            claimed = await store.claim_next("p1", uuid4(), 30)
            assert claimed is not None

            event = registry.event(run_id)
            task = asyncio.create_task(executor.execute_claimed(claimed))
            await asyncio.wait_for(provider.started.wait(), timeout=2)
            registry.signal(run_id)
            result = await asyncio.wait_for(task, timeout=2)
            self.assertEqual(result.status, "cancelled")

            # The executor's finally marks the held event terminal and drops the
            # registry slot so completed runs cannot accumulate in memory.
            self.assertTrue(event.is_set())
            self.assertEqual(registry._events, {})
            self.assertIsNot(registry.event(run_id), event)

        asyncio.run(run())

    def test_run_service_cancel_uses_shared_registry(self) -> None:
        from backend.domains.runs.service import RunService
        from backend.hotupdate.cancel import CancelRegistry

        async def run() -> None:
            store = MemoryRunStore()
            registry = CancelRegistry()
            run_id = uuid4()
            await _make_run(store, run_id)
            event = registry.event(run_id)

            # No executor in non-host mode: the shared registry still reaches step boundaries.
            service = RunService(store, cancel_registry=registry)
            await service.cancel_run(str(run_id), CancelRunRequest(reason="stop"))
            self.assertTrue(event.is_set())

            # The PG-backed state remains authoritative even with a shared registry.
            row = await store.get_run(run_id)
            assert row is not None
            self.assertEqual(row.status, "cancelled")

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
