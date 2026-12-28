"""Claim queued runs and execute each one in its own asyncio task.

Step-level concurrency relies on the shared ``ResourceScheduler`` for all
throttling: the dispatcher only decides which queued runs are admitted, never
how many steps run at once. Runs are bound to the execution target (in
hot-update mode: the current generation) at claim time, so a later generation
switch cannot move an in-flight run to another generation's executor.
"""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from collections.abc import Callable
from dataclasses import dataclass
import time
from typing import Any
from uuid import uuid4

from backend.core.logging import log


def _noop() -> None:
    return None


@dataclass(frozen=True, slots=True)
class RunTarget:
    """Execution target bound to one claimed run."""

    executor: Any
    on_start: Callable[[], None] = _noop
    on_finish: Callable[[], None] = _noop
    on_error: Callable[[Any, BaseException], None] | None = None


class RunDispatcher:
    """Single claim loop; one asyncio task per claimed run.

    The loop keeps claiming while runs are queued, so multiple runs advance
    concurrently and wait at the step pools instead of waiting for a worker.
    Each run keeps its own lease heartbeat inside ``execute_claimed``.
    """

    def __init__(
        self,
        run_store: Any,
        target_provider: Callable[[], RunTarget],
        *,
        project_key: str = "default",
        poll_interval: float = 0.05,
        idle_poll_interval: float = 2.0,
        recover_interval: float = 5.0,
        lease_seconds: int = 30,
        admission_gate: Any | None = None,
    ) -> None:
        self.run_store = run_store
        self._target_provider = target_provider
        self._project_key = project_key
        self._poll_interval = max(0.001, float(poll_interval))
        self._idle_poll_interval = max(0.01, float(idle_poll_interval))
        self._recover_interval = max(0.0, float(recover_interval))
        self._lease_seconds = int(lease_seconds)
        self._admission_gate = admission_gate
        self._loop_task: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._stopping = False

    @property
    def in_flight(self) -> int:
        return sum(1 for task in self._tasks if not task.done())

    @property
    def running(self) -> bool:
        return self._loop_task is not None and not self._loop_task.done() and not self._stopping


    async def start(self) -> None:
        if self._loop_task is not None:
            return
        self._stopping = False
        self._loop_task = asyncio.create_task(self._claim_loop(), name="run-dispatcher")

    async def stop(self) -> None:
        """Stop claiming, cancel in-flight runs, and wait for them to unwind.

        Same semantics as the old single worker task: a run cancelled here is
        finalized as cancelled by the executor; still-queued runs stay queued
        for the next process to claim.
        """
        self._stopping = True
        loop_task, self._loop_task = self._loop_task, None
        if loop_task is not None:
            loop_task.cancel()
            try:
                await loop_task
            except asyncio.CancelledError:
                pass
        tasks = [task for task in self._tasks if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    async def _claim_loop(self) -> None:
        backoff_seconds = 0.05
        last_recover = -float("inf")
        subscribe_queued = getattr(self.run_store, "subscribe_queued", None)
        if callable(subscribe_queued):
            async with subscribe_queued() as queued_event:
                await self._run_claim_loop(queued_event, backoff_seconds, last_recover)
        else:
            await self._run_claim_loop(None, backoff_seconds, last_recover)

    async def _run_claim_loop(
        self,
        queued_event: asyncio.Event | None,
        backoff_seconds: float,
        last_recover: float,
    ) -> None:
        while not self._stopping:
            try:
                if queued_event is not None:
                    queued_event.clear()
                if self._admission_gate is not None:
                    await self._admission_gate.recheck_ownership()
                scope = self._admission_gate.claiming() if self._admission_gate is not None else nullcontext(True)
                with scope as allowed:
                    if allowed:
                        claimed = await self.run_store.claim_next(
                            self._project_key, uuid4(), self._lease_seconds
                        )
                        if claimed is not None:
                            target = self._target_provider()
                            task = asyncio.create_task(self._execute(claimed, target))
                            self._tasks.add(task)
                            task.add_done_callback(self._tasks.discard)
                            backoff_seconds = 0.05
                            continue
                        now = time.monotonic()
                        if now - last_recover >= self._recover_interval:
                            await self.run_store.recover_expired(self._project_key, limit=32)
                            last_recover = now
                backoff_seconds = 0.05
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Never swallow the claim-loop failure silently: this is the loop
                # that admits runs, so a silent failure stops all work with no trace.
                log(
                    "error",
                    "worker.loop_failed",
                    errorType=type(exc).__name__,
                    code=getattr(exc, "code", None),
                    backoffMs=round(backoff_seconds * 1000, 1),
                )
                await asyncio.sleep(backoff_seconds)
                backoff_seconds = min(backoff_seconds * 2, 5.0)
                continue
            if queued_event is not None:
                try:
                    await asyncio.wait_for(queued_event.wait(), timeout=self._idle_poll_interval)
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(self._poll_interval)

    async def _execute(self, claimed: Any, target: RunTarget) -> None:
        target.on_start()
        try:
            await target.executor.execute_claimed(claimed)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if target.on_error is not None:
                target.on_error(claimed, exc)
            else:
                log(
                    "error",
                    "worker.run_failed",
                    runId=str(getattr(claimed, "run_id", "")),
                    errorType=type(exc).__name__,
                    code=getattr(exc, "code", None),
                )
        finally:
            target.on_finish()