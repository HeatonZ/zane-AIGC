"""Single-process resource scheduler managing GPU shared/exclusive RW lock, per-baseUrl limits, and general pool."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from .contracts import GpuMode


class ResourceScheduler:
    """Unified single-process scheduler replacing 4-layer Node in-memory queues."""

    def __init__(
        self,
        *,
        general_limit: int = 8,
        comfy_per_base_url_limit: int = 2,
        on_before_exclusive: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._general_limit = max(1, int(general_limit))
        self._comfy_limit = max(1, int(comfy_per_base_url_limit))
        self._on_before_exclusive = on_before_exclusive

        self._general_active = 0
        self._general_cond = asyncio.Condition()

        self._gpu_cond = asyncio.Condition()
        self._shared_readers = 0
        self._exclusive_active = False
        self._waiting_writers = 0

        self._base_url_active: dict[str, int] = {}
        self._base_url_limits: dict[str, int] = {}

    def configure(
        self,
        *,
        general_limit: int | None = None,
        comfy_per_base_url_limit: int | None = None,
        per_base_url_limits: dict[str, int] | None = None,
    ) -> None:
        """Hot-update concurrency caps safely without replacing asyncio primitives."""
        if general_limit is not None:
            self._general_limit = max(1, int(general_limit))
        if comfy_per_base_url_limit is not None:
            self._comfy_limit = max(1, int(comfy_per_base_url_limit))
        if per_base_url_limits is not None:
            self._base_url_limits = {k: max(1, int(v)) for k, v in per_base_url_limits.items()}

    @asynccontextmanager
    async def acquire_general(self) -> AsyncIterator[None]:
        async with self._general_cond:
            await self._general_cond.wait_for(lambda: self._general_active < self._general_limit)
            self._general_active += 1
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
    async def acquire_gpu(self, mode: GpuMode, *, base_url: str | None = None) -> AsyncIterator[None]:
        """Acquire GPU access in shared (ComfyUI) or writer-priority exclusive (Tela/Qwen3-TTS) mode."""
        if mode == "none":
            yield
            return

        if mode == "shared":
            key = base_url or "__default__"
            async with self._gpu_cond:
                await self._gpu_cond.wait_for(
                    lambda: (
                        not self._exclusive_active
                        and self._waiting_writers == 0
                        and self._base_url_active.get(key, 0) < self._limit_for_url(base_url)
                    )
                )
                self._shared_readers += 1
                self._base_url_active[key] = self._base_url_active.get(key, 0) + 1
            try:
                yield
            finally:
                async with self._gpu_cond:
                    self._shared_readers -= 1
                    rem = self._base_url_active.get(key, 1) - 1
                    if rem <= 0:
                        self._base_url_active.pop(key, None)
                    else:
                        self._base_url_active[key] = rem
                    self._gpu_cond.notify_all()
            return

        # Writer-priority exclusive GPU access (drains active shared readers and invokes VRAM release hook)
        async with self._gpu_cond:
            self._waiting_writers += 1
            try:
                await self._gpu_cond.wait_for(lambda: not self._exclusive_active and self._shared_readers == 0)
                self._exclusive_active = True
            finally:
                self._waiting_writers -= 1
                if not self._exclusive_active:
                    self._gpu_cond.notify_all()
        try:
            if self._on_before_exclusive is not None:
                await self._on_before_exclusive()
            yield
        finally:
            async with self._gpu_cond:
                self._exclusive_active = False
                self._gpu_cond.notify_all()
