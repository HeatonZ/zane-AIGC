"""Host-owned cancellation events shared by every hot-update generation."""
from __future__ import annotations

import asyncio
from threading import RLock
from uuid import UUID


def _cancel_key(run_id: UUID | str) -> str:
    """Normalize UUID or string form so every caller addresses the same slot."""
    return str(UUID(str(run_id)))


class CancelRegistry:
    """Process-local registry of per-run cancellation events.

    Shared by the runtime host across generation loaders. Deliberately free of
    engine imports so old and new generations can communicate through it
    without creating layering cycles.
    """

    def __init__(self) -> None:
        self._events: dict[str, asyncio.Event] = {}
        self._lock = RLock()

    def event(self, run_id: UUID | str) -> asyncio.Event:
        key = _cancel_key(run_id)
        with self._lock:
            event = self._events.get(key)
            if event is None:
                event = asyncio.Event()
                self._events[key] = event
            return event

    def signal(self, run_id: UUID | str) -> None:
        self.event(run_id).set()

    def clear(self, run_id: UUID | str) -> None:
        with self._lock:
            event = self._events.get(_cancel_key(run_id))
        if event is not None:
            event.clear()
