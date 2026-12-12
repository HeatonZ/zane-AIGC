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

    The registry only retains events for runs that are executing right now:
    ``signal`` never creates an entry, and ``clear`` drops the entry when the
    executor finishes. A cancel that arrives before registration is still
    honored through the durable ``cancelling``/``cancelled`` run status that
    the executor checks, and an executing waiter keeps its own strong
    reference to the event, so removing the registry entry is safe.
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
        key = _cancel_key(run_id)
        with self._lock:
            event = self._events.get(key)
            if event is not None:
                event.set()

    def clear(self, run_id: UUID | str) -> None:
        key = _cancel_key(run_id)
        with self._lock:
            event = self._events.pop(key, None)
            if event is not None:
                event.set()
