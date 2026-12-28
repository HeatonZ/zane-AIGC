"""Step-level concurrency: fleet-wide GPU cap, general cap, env + saved config.

Regression for the bug where the scheduler constructor defaults (general=8,
per-base-url GPU=2) and only PATCH-time configure meant step limits never matched
the configured GPU=1 / general=4, and GPU=1 was per-upstream instead of global.
"""
from __future__ import annotations

import asyncio
import os
import unittest
from unittest.mock import patch

from backend.domains.settings.repo import MemorySettingsRepo
from backend.domains.settings.system_service import (
    SystemSettingsService,
    TaskConcurrencyUpdateRequest,
)
from backend.engine.scheduler import ResourceScheduler, StepWaitCancelled, resolve_step_limits


def _fresh_scheduler(**kwargs: object) -> ResourceScheduler:
    env = {
        "ZANE_MAX_ACTIVE_GPU_STEPS", "ZANE_MAX_ACTIVE_GENERAL_STEPS",
        "ZANE_MAX_ACTIVE_RUNS", "ZANE_MAX_ACTIVE_GENERAL_RUNS",
    }
    saved = {k: os.environ.pop(k) for k in env if k in os.environ}
    try:
        return ResourceScheduler(**kwargs)  # type: ignore[arg-type]
    finally:
        os.environ.update(saved)


class EnvDefaultsTest(unittest.TestCase):
    def test_defaults_are_one_gpu_four_general(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(resolve_step_limits(), (1, 4))
            s = ResourceScheduler()
            self.assertEqual(s._gpu_limit, 1)
            self.assertEqual(s._general_limit, 4)
            self.assertEqual(s.metrics(), {
                "gpuActiveSteps": 0, "gpuQueuedSteps": 0,
                "generalActiveSteps": 0, "generalQueuedSteps": 0,
            })

    def test_canonical_env_names_win_over_legacy(self) -> None:
        env = {
            "ZANE_MAX_ACTIVE_GPU_STEPS": "3", "ZANE_MAX_ACTIVE_RUNS": "9",
            "ZANE_MAX_ACTIVE_GENERAL_STEPS": "6", "ZANE_MAX_ACTIVE_GENERAL_RUNS": "12",
        }
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(resolve_step_limits(), (3, 6))

    def test_legacy_names_are_fallback(self) -> None:
        env = {"ZANE_MAX_ACTIVE_RUNS": "2", "ZANE_MAX_ACTIVE_GENERAL_RUNS": "7"}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(resolve_step_limits(), (2, 7))

    def test_malformed_and_out_of_range_are_ignored(self) -> None:
        env = {
            "ZANE_MAX_ACTIVE_GPU_STEPS": "oops", "ZANE_MAX_ACTIVE_RUNS": "99",
            "ZANE_MAX_ACTIVE_GENERAL_STEPS": "0", "ZANE_MAX_ACTIVE_GENERAL_RUNS": "-3",
        }
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(resolve_step_limits(), (1, 4))


class GlobalGpuCapTest(unittest.IsolatedAsyncioTestCase):
    async def test_gpu_one_is_global_across_base_urls(self) -> None:
        """With gpu_limit=1, two shared steps on different upstreams never overlap."""
        with patch.dict(os.environ, {}, clear=True):
            scheduler = ResourceScheduler(gpu_limit=1)
        entered_a, entered_b = asyncio.Event(), asyncio.Event()
        release_a, release_b = asyncio.Event(), asyncio.Event()
        overlap: list[str] = []

        async def step(name: str, url: str, entered: asyncio.Event, release: asyncio.Event) -> None:
            async with scheduler.acquire_gpu("shared", base_url=url):
                overlap.append(name)
                entered.set()
                await release.wait()

        ta = asyncio.create_task(step("a", "http://upstream-a:8188", entered_a, release_a))
        await asyncio.wait_for(entered_a.wait(), 1)
        tb = asyncio.create_task(step("b", "http://upstream-b:8188", entered_b, release_b))
        await asyncio.sleep(0.05)
        self.assertFalse(entered_b.is_set(), "second GPU step must queue on the global cap")
        self.assertEqual(scheduler.metrics()["gpuActiveSteps"], 1)
        self.assertEqual(scheduler.metrics()["gpuQueuedSteps"], 1)
        release_a.set()
        await asyncio.wait_for(entered_b.wait(), 1)
        release_b.set()
        await asyncio.gather(ta, tb)
        self.assertEqual(overlap, ["a", "b"])

    async def test_gpu_two_allows_two_distinct_upstreams(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            scheduler = ResourceScheduler(gpu_limit=2, comfy_per_base_url_limit=2)
        entered = [asyncio.Event(), asyncio.Event()]
        release = asyncio.Event()

        async def step(url: str, flag: asyncio.Event) -> None:
            async with scheduler.acquire_gpu("shared", base_url=url):
                flag.set()
                await release.wait()

        tasks = [
            asyncio.create_task(step(f"http://u{i}:8188", entered[i])) for i in range(2)
        ]
        await asyncio.wait_for(asyncio.gather(*[e.wait() for e in entered]), 1)
        self.assertEqual(scheduler.metrics()["gpuActiveSteps"], 2)
        release.set()
        await asyncio.gather(*tasks)

    async def test_exclusive_drains_shared_and_is_writer_priority(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            scheduler = ResourceScheduler(gpu_limit=2)
        shared_in, shared_release = asyncio.Event(), asyncio.Event()
        exclusive_in, exclusive_release = asyncio.Event(), asyncio.Event()
        order: list[str] = []

        async def shared() -> None:
            async with scheduler.acquire_gpu("shared", base_url="http://u:8188"):
                order.append("shared")
                shared_in.set()
                await shared_release.wait()

        async def exclusive() -> None:
            async with scheduler.acquire_gpu("exclusive"):
                order.append("exclusive")
                exclusive_in.set()
                await exclusive_release.wait()

        ts = asyncio.create_task(shared())
        await asyncio.wait_for(shared_in.wait(), 1)
        te = asyncio.create_task(exclusive())
        await asyncio.sleep(0.05)
        self.assertFalse(exclusive_in.is_set(), "exclusive must wait for shared to drain")
        # A new shared step must not jump ahead of a waiting writer.
        tlate = asyncio.create_task(shared())
        await asyncio.sleep(0.05)
        self.assertEqual(order, ["shared"])
        shared_release.set()
        await asyncio.wait_for(exclusive_in.wait(), 1)
        exclusive_release.set()
        await asyncio.gather(ts, te, tlate)
        self.assertEqual(order[0], "shared")
        self.assertEqual(order[1], "exclusive")


class GeneralCapTest(unittest.IsolatedAsyncioTestCase):
    async def test_general_four_bounded(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            scheduler = ResourceScheduler(general_limit=4)
        peak = 0
        entered = [asyncio.Event() for _ in range(4)]
        release = asyncio.Event()

        async def step(i: int) -> None:
            nonlocal peak
            async with scheduler.acquire_general():
                peak = max(peak, scheduler.metrics()["generalActiveSteps"])
                entered[i].set()
                await release.wait()

        tasks = [asyncio.create_task(step(i)) for i in range(4)]
        await asyncio.wait_for(asyncio.gather(*[e.wait() for e in entered]), 1)
        self.assertEqual(peak, 4)
        extra_entered = asyncio.Event()

        async def extra() -> None:
            async with scheduler.acquire_general():
                extra_entered.set()

        tex = asyncio.create_task(extra())
        await asyncio.sleep(0.05)
        self.assertFalse(extra_entered.is_set())
        self.assertEqual(scheduler.metrics()["generalQueuedSteps"], 1)
        release.set()
        await asyncio.gather(*tasks, tex)
        self.assertEqual(scheduler.metrics()["generalActiveSteps"], 0)


class CancelWhileWaitingTest(unittest.IsolatedAsyncioTestCase):
    """Cancelling a run must interrupt its step-pool wait and leak no permits."""

    async def test_cancel_interrupts_general_wait_without_leaking_permit(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            scheduler = ResourceScheduler(general_limit=1)
        entered, release = asyncio.Event(), asyncio.Event()

        async def holder() -> None:
            async with scheduler.acquire_general():
                entered.set()
                await release.wait()

        hold = asyncio.create_task(holder())
        await asyncio.wait_for(entered.wait(), 1)
        cancel = asyncio.Event()

        async def waiter() -> None:
            async with scheduler.acquire_general(cancel_event=cancel):
                self.fail("cancelled waiter must never enter the pool")

        waiting = asyncio.create_task(waiter())
        await asyncio.sleep(0.05)
        self.assertEqual(scheduler.metrics()["generalQueuedSteps"], 1)
        cancel.set()
        with self.assertRaises(StepWaitCancelled):
            await asyncio.wait_for(waiting, 1)
        self.assertEqual(scheduler.metrics()["generalActiveSteps"], 1)
        self.assertEqual(scheduler.metrics()["generalQueuedSteps"], 0)
        release.set()
        await hold
        self.assertEqual(scheduler.metrics()["generalActiveSteps"], 0)
        async with scheduler.acquire_general():
            pass

    async def test_cancel_interrupts_shared_gpu_wait(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            scheduler = ResourceScheduler(gpu_limit=1)
        entered, release = asyncio.Event(), asyncio.Event()

        async def holder() -> None:
            async with scheduler.acquire_gpu("exclusive"):
                entered.set()
                await release.wait()

        hold = asyncio.create_task(holder())
        await asyncio.wait_for(entered.wait(), 1)
        cancel = asyncio.Event()

        async def waiter() -> None:
            async with scheduler.acquire_gpu("shared", base_url="http://u:8188", cancel_event=cancel):
                self.fail("cancelled waiter must never enter the GPU pool")

        waiting = asyncio.create_task(waiter())
        await asyncio.sleep(0.05)
        self.assertEqual(scheduler.metrics()["gpuQueuedSteps"], 1)
        cancel.set()
        with self.assertRaises(StepWaitCancelled):
            await asyncio.wait_for(waiting, 1)
        self.assertEqual(scheduler.metrics()["gpuActiveSteps"], 1)
        self.assertEqual(scheduler.metrics()["gpuQueuedSteps"], 0)
        release.set()
        await hold
        self.assertEqual(scheduler.metrics()["gpuActiveSteps"], 0)

    async def test_cancel_wins_when_release_happens_in_same_poll_window(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            scheduler = ResourceScheduler(gpu_limit=1)
        entered, release = asyncio.Event(), asyncio.Event()

        async def holder() -> None:
            async with scheduler.acquire_gpu("exclusive"):
                entered.set()
                await release.wait()

        hold = asyncio.create_task(holder())
        await asyncio.wait_for(entered.wait(), 1)
        cancel = asyncio.Event()

        async def waiter() -> None:
            async with scheduler.acquire_gpu("shared", base_url="http://u:8188", cancel_event=cancel):
                self.fail("cancelled waiter must not consume the released permit")

        waiting = asyncio.create_task(waiter())
        await asyncio.sleep(0.05)
        self.assertEqual(scheduler.metrics()["gpuQueuedSteps"], 1)
        # Cancel and release in the same tick: the notify must not beat the cancel.
        cancel.set()
        release.set()
        with self.assertRaises(StepWaitCancelled):
            await asyncio.wait_for(waiting, 1)
        await hold
        self.assertEqual(scheduler.metrics()["gpuActiveSteps"], 0)
        self.assertEqual(scheduler.metrics()["gpuQueuedSteps"], 0)
        async with scheduler.acquire_gpu("shared", base_url="http://u:8188"):
            pass

    async def test_cancel_interrupts_exclusive_wait_and_releases_writer_gate(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            scheduler = ResourceScheduler(gpu_limit=2)
        shared_in, shared_release = asyncio.Event(), asyncio.Event()

        async def shared_holder() -> None:
            async with scheduler.acquire_gpu("shared", base_url="http://u:8188"):
                shared_in.set()
                await shared_release.wait()

        hold = asyncio.create_task(shared_holder())
        await asyncio.wait_for(shared_in.wait(), 1)
        cancel = asyncio.Event()

        async def writer() -> None:
            async with scheduler.acquire_gpu("exclusive", cancel_event=cancel):
                self.fail("cancelled writer must never enter the GPU pool")

        waiting = asyncio.create_task(writer())
        await asyncio.sleep(0.05)
        self.assertEqual(scheduler.metrics()["gpuQueuedSteps"], 1)
        late_in = asyncio.Event()

        async def late_shared() -> None:
            async with scheduler.acquire_gpu("shared", base_url="http://u2:8188"):
                late_in.set()

        late = asyncio.create_task(late_shared())
        await asyncio.sleep(0.05)
        self.assertFalse(late_in.is_set(), "writer priority must hold a new shared step while a writer waits")
        cancel.set()
        with self.assertRaises(StepWaitCancelled):
            await asyncio.wait_for(waiting, 1)
        # The cancelled writer must release the writer gate so shared waiters proceed.
        await asyncio.wait_for(late_in.wait(), 1)
        await late
        shared_release.set()
        await hold
        self.assertEqual(scheduler.metrics(), {
            "gpuActiveSteps": 0, "gpuQueuedSteps": 0,
            "generalActiveSteps": 0, "generalQueuedSteps": 0,
        })


class SettingsWiringTest(unittest.IsolatedAsyncioTestCase):
    def _service(self, scheduler: ResourceScheduler) -> SystemSettingsService:
        return SystemSettingsService(MemorySettingsRepo(), scheduler=scheduler)

    async def test_bootstrap_applies_saved_caps(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            scheduler = ResourceScheduler()
            svc = self._service(scheduler)
        await svc._repo.put_checked("task-concurrency", 0, {
            "maxActiveGpuSteps": 1, "maxActiveGeneralSteps": 4,
        })
        # Simulate a fresh process: scheduler still on constructor defaults.
        scheduler.configure(gpu_limit=8, general_limit=16)
        await svc.bootstrap_concurrency()
        self.assertEqual(scheduler._gpu_limit, 1)
        self.assertEqual(scheduler._general_limit, 4)

    async def test_bootstrap_uses_env_defaults_when_unsaved(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            scheduler = ResourceScheduler()
            svc = self._service(scheduler)
        scheduler.configure(gpu_limit=8, general_limit=16)
        await svc.bootstrap_concurrency()
        self.assertEqual(scheduler._gpu_limit, 1)
        self.assertEqual(scheduler._general_limit, 4)

    async def test_patch_wires_gpu_limit_not_per_base_url(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            scheduler = ResourceScheduler()
            svc = self._service(scheduler)
        await svc.update_task_concurrency(TaskConcurrencyUpdateRequest(
            revision=0, maxActiveGpuSteps=1, maxActiveGeneralSteps=4,
        ))
        self.assertEqual(scheduler._gpu_limit, 1)
        self.assertEqual(scheduler._general_limit, 4)

    async def test_projection_exposes_defaults_and_live_metrics(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            scheduler = ResourceScheduler()
            svc = self._service(scheduler)
        projected = await svc.get_task_concurrency()
        self.assertEqual(projected["defaultMaxActiveGpuSteps"], 1)
        self.assertEqual(projected["defaultMaxActiveGeneralSteps"], 4)
        self.assertEqual(projected["worker"]["gpuActiveSteps"], 0)
        self.assertEqual(projected["source"], "environment")


if __name__ == "__main__":
    unittest.main()
