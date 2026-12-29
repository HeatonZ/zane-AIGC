"""Shared data models, protocols, and in-process waiters for the run queue."""
from __future__ import annotations

from copy import deepcopy

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from typing import Any, Literal, Protocol
from uuid import UUID

from backend.core.errors import ApiError
from backend.core.security import EpisodeChildAdmission

from .contracts import ExternalReceiptRecord, ExternalReceiptState

RunStatus = Literal["queued", "running", "cancelling", "waiting", "completed", "failed", "cancelled", "stale"]
ACTIVE_RUN_STATUSES = frozenset({"queued", "running", "cancelling", "waiting"})

class RunSubmissionUnconfirmed(ApiError):
    """An admitted child's SQL completed, but transaction exit did not confirm its receipt."""

    def __init__(self, run_id: UUID) -> None:
        super().__init__(503, "RUN_SUBMISSION_UNCONFIRMED", "无法确认原子任务是否已入队；只核对原记录，不要重提",
                         details={"runId": str(run_id)}, outcome="unknown", recovery="reconcile_original_run")
        self.run_id = run_id


def _iso(val: Any) -> str:
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(val)


def _uuid_or_none(val: Any) -> UUID | None:
    if val is None:
        return None
    return val if isinstance(val, UUID) else UUID(str(val))


def _loads_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    return deepcopy(raw) if isinstance(raw, dict) else {}


def _loads_list(raw: Any) -> list[Any]:
    if isinstance(raw, str):
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    return deepcopy(raw) if isinstance(raw, list) else []


@dataclass(frozen=True, slots=True)
class StoredRun:
    run_id: UUID
    project_key: str
    scene_id: str
    scene_version: int | None
    owner_user_id: str | None
    package_run_id: str | None
    resumed_from_run_id: UUID | None
    rerun_from_run_id: UUID | None
    status: RunStatus
    claim_token: UUID | None
    lease_until: str | None
    review_id: str | None
    step_count: int
    output_count: int
    max_reserved_credits: int
    settled_credits: int
    revision: int
    submission: dict[str, Any]
    snapshot: dict[str, Any]
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class StoredRunEvent:
    run_id: UUID
    sequence: int
    event_type: str
    payload: dict[str, Any]
    created_at: str


@dataclass(frozen=True, slots=True)
class StoredSubscription:
    subscription_id: str
    owner_user_id: str
    project_key: str
    run_kind: str
    run_id: str
    statuses: list[str]
    context: dict[str, Any]
    revision: int
    status: Literal["active", "delivered", "cancelled"]
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class StoredWakeOutbox:
    outbox_id: str
    subscription_id: str
    transition_identity: str
    event_status: str
    status: Literal["pending", "delivering", "delivered", "dead", "cancelled"]
    attempts: int
    next_at: str
    claim_token: UUID | None
    lease_expires_at: str | None
    created_at: str


class RunStore(Protocol):
    async def submit_run(
        self,
        *,
        run_id: UUID,
        project_key: str,
        scene_id: str,
        scene_version: int | None,
        owner_user_id: str | None,
        package_run_id: str | None,
        resumed_from_run_id: UUID | None,
        rerun_from_run_id: UUID | None,
        step_count: int,
        max_reserved_credits: int,
        submission: dict[str, Any],
        snapshot: dict[str, Any],
        max_active_runs_per_user: int | None = None,
        episode_admission: EpisodeChildAdmission | None = None,
    ) -> StoredRun: ...

    async def get_run(self, run_id: UUID) -> StoredRun | None: ...

    async def list_runs(
        self,
        *,
        project_key: str | None,
        owner_user_id: str | None,
        status: str | None,
        scene_id: str | None = None,
        package_run_id: str | None = None,
        query: str | None = None,
        limit: int,
        after_created_at: str | None,
        after_run_id: UUID | None,
    ) -> list[StoredRun]: ...

    async def claim_next(self, project_key: str, claim_token: UUID, lease_seconds: int) -> StoredRun | None: ...
    async def renew_lease(self, run_id: UUID, claim_token: UUID, lease_seconds: int) -> StoredRun: ...
    async def recover_expired(self, project_key: str, *, limit: int = 32) -> int: ...

    async def save_progress(
        self,
        run_id: UUID,
        claim_token: UUID,
        *,
        step_id: str,
        step_index: int,
        step_status: str,
        step_snapshot: dict[str, Any],
        run_snapshot: dict[str, Any],
        event_type: str,
        event_payload: dict[str, Any],
    ) -> StoredRun: ...

    async def enter_waiting(
        self,
        run_id: UUID,
        claim_token: UUID,
        *,
        review_id: str,
        step_id: str,
        step_index: int,
        step_snapshot: dict[str, Any],
        run_snapshot: dict[str, Any],
    ) -> StoredRun: ...

    async def resolve_review(
        self,
        run_id: UUID,
        *,
        review_id: str,
        decision: Literal["approve", "reject"],
        actor_user_id: str | None,
        note: str,
        overrides: dict[str, Any] | None = None,
    ) -> StoredRun: ...

    async def request_cancel(self, run_id: UUID, *, reason: str = "cancelled_by_user") -> StoredRun: ...

    async def finalize_run(
        self,
        run_id: UUID,
        claim_token: UUID,
        *,
        status: Literal["completed", "failed", "cancelled"],
        actual_charged_credits: int,
        output_count: int,
        run_snapshot: dict[str, Any],
        error_payload: dict[str, Any] | None = None,
    ) -> StoredRun: ...

    async def list_events(self, run_id: UUID, *, after_sequence: int = -1, limit: int = 200) -> list[StoredRunEvent]: ...

    async def begin_external_submit(
        self, run_id: UUID, step_id: str, item_key: str, *, provider: str, payload: dict[str, Any] | None = None
    ) -> tuple[bool, ExternalReceiptRecord]: ...

    async def update_external_receipt(
        self,
        run_id: UUID,
        step_id: str,
        item_key: str,
        *,
        state: ExternalReceiptState,
        external_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> ExternalReceiptRecord: ...

    async def create_subscription(
        self,
        *,
        subscription_id: str,
        owner_user_id: str,
        project_key: str,
        run_kind: str,
        run_id: str,
        statuses: list[str],
        context: dict[str, Any],
    ) -> tuple[bool, StoredSubscription]: ...

    async def get_subscription(self, subscription_id: str) -> StoredSubscription | None: ...
    async def list_subscriptions(self, owner_user_id: str, *, limit: int = 20) -> list[StoredSubscription]: ...
    async def cancel_subscription(self, subscription_id: str, *, owner_user_id: str, expected_revision: int) -> StoredSubscription: ...

    async def claim_outbox(self, *, limit: int = 10, lease_seconds: int = 60) -> list[StoredWakeOutbox]: ...
    async def record_outbox_attempt(
        self,
        outbox_id: str,
        claim_token: UUID,
        *,
        outcome: Literal["delivered", "retry", "dead"],
        next_at: datetime | None = None,
    ) -> StoredWakeOutbox: ...
    async def list_outbox_for_subscription(self, subscription_id: str) -> list[StoredWakeOutbox]: ...


class _RunNotifier:
    """In-process post-commit wakeups for run status observers and the dispatcher."""

    def __init__(self) -> None:
        self._run_waiters: dict[UUID, set[asyncio.Event]] = {}
        self._queued_waiters: set[asyncio.Event] = set()

    @asynccontextmanager
    async def subscribe_run(self, run_id: UUID) -> AsyncIterator[asyncio.Event]:
        event = asyncio.Event()
        waiters = self._run_waiters.setdefault(run_id, set())
        waiters.add(event)
        try:
            yield event
        finally:
            waiters.discard(event)
            if not waiters:
                self._run_waiters.pop(run_id, None)

    @asynccontextmanager
    async def subscribe_queued(self) -> AsyncIterator[asyncio.Event]:
        event = asyncio.Event()
        self._queued_waiters.add(event)
        try:
            yield event
        finally:
            self._queued_waiters.discard(event)

    def notify_run(self, run_id: UUID) -> None:
        waiters = self._run_waiters.get(run_id)
        if waiters:
            for event in tuple(waiters):
                event.set()

    def notify_queued(self) -> None:
        for event in tuple(self._queued_waiters):
            event.set()


