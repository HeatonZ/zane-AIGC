"""Single-process resource scheduler: process-wide GPU/general step pools, per-baseUrl
ComfyUI budgets, and writer-priority GPU exclusion for local models."""
from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from .contracts import GpuMode

DEFAULT_MAX_ACTIVE_GPU_STEPS = 1
DEFAULT_MAX_ACTIVE_GENERAL_STEPS = 4
DEFAULT_COMFY_PER_BASE_URL = 2
MAX_STEP_LIMIT = 32
# How often a waiting step re-checks its cancel event while queued for a permit.
CANCEL_POLL_SECONDS = 0.2


class StepWaitCancelled(Exception):
    """A run was cancelled while its step was waiting for a pool permit."""


async def _wait_for_slot(
    cond: asyncio.Condition,
    predicate: Callable[[], bool],
    cancel_event: asyncio.Event | None,
) -> None:
    """Wait for ``predicate`` while the caller holds ``cond``'s lock.

    Without a cancel event this is the original pure condition wait. With one,
    the wait is bounded by short timeouts so a cancel can interrupt a queued
    step without waiting for another holder to release and notify. Raises
    ``StepWaitCancelled`` without consuming a permit when cancelled.
    """
    if cancel_event is None:
        await cond.wait_for(predicate)
        return
    while True:
        if cancel_event.is_set():
            raise StepWaitCancelled("run cancelled while waiting for step permit")
        try:
            await asyncio.wait_for(cond.wait_for(predicate), timeout=CANCEL_POLL_SECONDS)
        except asyncio.TimeoutError:
            continue
        # A holder can release and notify in the same poll window as the cancel.
        # Re-check after waking so a cancelled run never consumes a permit.
        if cancel_event.is_set():
            raise StepWaitCancelled("run cancelled while waiting for step permit")
        return


def _env_limit(*names: str, default: int) -> int:
    """First well-formed 1..32 environment value wins; new names before legacy ones."""
    for name in names:
        raw = os.environ.get(name)
        if raw is None or not str(raw).strip():
            continue
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError):
            continue
        if 1 <= value <= MAX_STEP_LIMIT:
            return value
    return default


def resolve_step_limits() -> tuple[int, int]:
    """Return (gpu, general) step caps from env, falling back to 1 / 4.

    Canonical names win over legacy aliases; a malformed or out-of-range value is
    ignored rather than silently clamped, so an operator typo never narrows or
    widens the pool unexpectedly.
    """
    gpu = _env_limit(
        "ZANE_MAX_ACTIVE_GPU_STEPS", "ZANE_MAX_ACTIVE_RUNS",
        default=DEFAULT_MAX_ACTIVE_GPU_STEPS,
    )
    general = _env_limit(
        "ZANE_MAX_ACTIVE_GENERAL_STEPS", "ZANE_MAX_ACTIVE_GENERAL_RUNS",
        default=DEFAULT_MAX_ACTIVE_GENERAL_STEPS,
    )
    return gpu, general


class ResourceScheduler:
    """Process-wide step permits with a global GPU cap and a separate general cap.

    The GPU cap counts *every* GPU step (ComfyUI shared calls and Tela/audio.cpp TTS/
    video-postprocess exclusive calls alike), so `gpu_limit=1` means at most one
    GPU step fleet-wide. Exclusive steps additionally drain shared readers and are
    writer-priority, preserving the local-model mutual-exclusion barrier. ComfyUI
    shared steps keep a secondary per-baseUrl budget to protect a single upstream.
    """

    def __init__(
        self,
        *,
        general_limit: int | None = None,
        gpu_limit: int | None = None,
        comfy_per_base_url_limit: int = DEFAULT_COMFY_PER_BASE_URL,
        on_before_exclusive: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        env_gpu, env_general = resolve_step_limits()
        self._general_limit = max(1, int(general_limit if general_limit is not None else env_general))
        self._gpu_limit = max(1, int(gpu_limit if gpu_limit is not None else env_gpu))
        self._comfy_limit = max(1, int(comfy_per_base_url_limit))
        self._on_before_exclusive = on_before_exclusive

        self._general_active = 0
        self._general_waiting = 0
        self._general_cond = asyncio.Condition()

        self._gpu_cond = asyncio.Condition()
        self._gpu_active = 0
        self._gpu_waiting_shared = 0
        self._gpu_waiting_exclusive = 0
        self._shared_readers = 0
        self._exclusive_active = False
        self._waiting_writers = 0

        self._base_url_active: dict[str, int] = {}
        self._base_url_limits: dict[str, int] = {}

    def configure(
        self,
        *,
        general_limit: int | None = None,
        gpu_limit: int | None = None,
        comfy_per_base_url_limit: int | None = None,
        per_base_url_limits: dict[str, int] | None = None,
    ) -> None:
        """Hot-update concurrency caps in place without replacing asyncio primitives."""
        if general_limit is not None:
            self._general_limit = max(1, min(MAX_STEP_LIMIT, int(general_limit)))
        if gpu_limit is not None:
            self._gpu_limit = max(1, min(MAX_STEP_LIMIT, int(gpu_limit)))
        if comfy_per_base_url_limit is not None:
            self._comfy_limit = max(1, min(MAX_STEP_LIMIT, int(comfy_per_base_url_limit)))
        if per_base_url_limits is not None:
            self._base_url_limits = {k: max(1, min(MAX_STEP_LIMIT, int(v))) for k, v in per_base_url_limits.items()}
        # A raised cap can admit waiters immediately; configured values are applied
        # on the next acquire/wake cycle, never by interrupting active holders.
        for cond in (self._general_cond, self._gpu_cond):
            async def _notify(c: asyncio.Condition = cond) -> None:
                async with c:
                    c.notify_all()
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                break
            loop.create_task(_notify())

    @asynccontextmanager
    async def acquire_general(self, *, cancel_event: asyncio.Event | None = None) -> AsyncIterator[None]:
        async with self._general_cond:
            self._general_waiting += 1
            try:
                await _wait_for_slot(
                    self._general_cond,
                    lambda: self._general_active < self._general_limit,
                    cancel_event,
                )
                self._general_active += 1
            finally:
                self._general_waiting -= 1
        try:
            yield
        finally:
            async with self._general_cond:
                self._general_active -= 1
                self._general_cond.notify_all()

    def _limit_for_url(self, base_url: str | None) -> int:
        if not base_url:
            return self._comfy_limit
        return self._base_url_limits.get(base_url, self._comfy_limit)

    @asynccontextmanager
    async def acquire_gpu(
        self,
        mode: GpuMode,
        *,
        base_url: str | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[None]:
        """Acquire one fleet-wide GPU step permit, then the mode-specific barrier."""
        if mode == "none":
            yield
            return

        if mode == "shared":
            key = base_url or "__default__"
            async with self._gpu_cond:
                self._gpu_waiting_shared += 1
                try:
                    await _wait_for_slot(
                        self._gpu_cond,
                        lambda: (
                            not self._exclusive_active
                            and self._waiting_writers == 0
                            and self._gpu_active < self._gpu_limit
                            and self._base_url_active.get(key, 0) < self._limit_for_url(base_url)
                        ),
                        cancel_event,
                    )
                    self._gpu_active += 1
                    self._shared_readers += 1
                    self._base_url_active[key] = self._base_url_active.get(key, 0) + 1
                finally:
                    self._gpu_waiting_shared -= 1
            try:
                yield
            finally:
                async with self._gpu_cond:
                    self._gpu_active -= 1
                    self._shared_readers -= 1
                    rem = self._base_url_active.get(key, 1) - 1
                    if rem <= 0:
                        self._base_url_active.pop(key, None)
                    else:
                        self._base_url_active[key] = rem
                    self._gpu_cond.notify_all()
            return

        # Writer-priority exclusive GPU access: drains shared readers and invokes
        # the VRAM-release hook before the step runs. Still competes for the same
        # fleet-wide GPU permit as shared steps.
        async with self._gpu_cond:
            self._waiting_writers += 1
            self._gpu_waiting_exclusive += 1
            try:
                await _wait_for_slot(
                    self._gpu_cond,
                    lambda: (
                        not self._exclusive_active
                        and self._shared_readers == 0
                        and self._gpu_active < self._gpu_limit
                    ),
                    cancel_event,
                )
                self._gpu_active += 1
                self._exclusive_active = True
            finally:
                self._waiting_writers -= 1
                self._gpu_waiting_exclusive -= 1
                if not self._exclusive_active:
                    self._gpu_cond.notify_all()
        try:
            if self._on_before_exclusive is not None:
                await self._on_before_exclusive()
            yield
        finally:
            async with self._gpu_cond:
                self._gpu_active -= 1
                self._exclusive_active = False
                self._gpu_cond.notify_all()

    def metrics(self) -> dict[str, int]:
        """Snapshot of live permit usage for the settings projection (no awaiting)."""
        return {
            "gpuActiveSteps": self._gpu_active,
            "gpuQueuedSteps": self._gpu_waiting_shared + self._gpu_waiting_exclusive,
            "generalActiveSteps": self._general_active,
            "generalQueuedSteps": self._general_waiting,
        }
