"""PostgreSQL lease-based run queue, atomic reserve/settle, external receipts, and wake outbox."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from backend.core.db import Database
from backend.core.errors import ApiError
from backend.core.security import EpisodeChildAdmission
from backend.domains.auth.service import card_code_id_from_owner
from backend.domains.credits.units import from_units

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


class MemoryRunStore:
    """In-memory transactional run queue + credit balance + wake outbox for isolated testing."""

    def __init__(self, *, credit_repo: Any | None = None, clock: Callable[[], datetime] | None = None) -> None:
        self._credit_repo = credit_repo
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = asyncio.Lock()
        self._notifier = _RunNotifier()
        self._runs: dict[UUID, StoredRun] = {}
        self._run_lease_dt: dict[UUID, datetime | None] = {}
        self._claim_tokens: set[UUID] = set()
        self._events: dict[UUID, list[StoredRunEvent]] = {}
        self._receipts: dict[tuple[UUID, str, str], ExternalReceiptRecord] = {}
        self._journal: set[tuple[str, str, str, int, str]] = set()
        self._subs: dict[str, StoredSubscription] = {}
        self._outbox: dict[str, StoredWakeOutbox] = {}
        self._outbox_unique: set[tuple[str, str]] = set()

    def subscribe_run(self, run_id: UUID) -> AbstractAsyncContextManager[asyncio.Event]:
        return self._notifier.subscribe_run(run_id)

    def subscribe_queued(self) -> AbstractAsyncContextManager[asyncio.Event]:
        return self._notifier.subscribe_queued()
    def _now_dt(self) -> datetime:
        return self._clock().astimezone(timezone.utc)

    def _now(self) -> str:
        return _iso(self._now_dt())

    def _append_event(self, run_id: UUID, event_type: str, payload: dict[str, Any]) -> None:
        evts = self._events.setdefault(run_id, [])
        seq = len(evts)
        evts.append(StoredRunEvent(run_id, seq, event_type, deepcopy(payload), self._now()))

    def _emit_transition_and_outbox(self, run: StoredRun) -> None:
        j_key = (run.project_key, "run", str(run.run_id), run.revision, run.status)
        if j_key in self._journal:
            return
        self._journal.add(j_key)
        t_id = f"run:{run.run_id}:rev:{run.revision}:status:{run.status}"
        for sub in self._subs.values():
            if (
                sub.status == "active"
                and sub.project_key == run.project_key
                and sub.run_id == str(run.run_id)
                and run.status in sub.statuses
            ):
                u_key = (sub.subscription_id, t_id)
                if u_key in self._outbox_unique:
                    continue
                self._outbox_unique.add(u_key)
                oid = f"obx-{uuid4().hex[:12]}"
                self._outbox[oid] = StoredWakeOutbox(
                    outbox_id=oid,
                    subscription_id=sub.subscription_id,
                    transition_identity=t_id,
                    event_status=run.status,
                    status="pending",
                    attempts=0,
                    next_at=self._now(),
                    claim_token=None,
                    lease_expires_at=None,
                    created_at=self._now(),
                )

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
    ) -> StoredRun:
        async with self._lock:
            if run_id in self._runs:
                raise ApiError(409, "RUN_ALREADY_EXISTS", "运行 ID 已存在，请查询该 ID 而非重新提交")
            if episode_admission is not None:
                await episode_admission.verify(owner_user_id, package_run_id)
                code_id = card_code_id_from_owner(episode_admission.owner_id)
                if code_id is not None and (self._credit_repo is None or
                    await self._credit_repo.active_package_for_code_id(code_id, self._now()) != episode_admission.package_id):
                    raise ApiError(403, "EPISODE_OWNER_AUTH_CHANGED", "分集归属者的授权已失效")
            if max_active_runs_per_user is not None and owner_user_id is not None:
                active = sum(
                    1
                    for r in self._runs.values()
                    if r.owner_user_id == owner_user_id and r.status in ACTIVE_RUN_STATUSES
                )
                if active >= max_active_runs_per_user:
                    raise ApiError(429, "USER_RUN_LIMIT_REACHED", "并发运行数量已达账号上限")
            if max_reserved_credits > 0 and owner_user_id is not None and self._credit_repo is not None:
                cur_bal, _, _ = await self._credit_repo.get_balance_summary(owner_user_id)
                if cur_bal < max_reserved_credits:
                    raise ApiError(
                        402,
                        "CREDIT_INSUFFICIENT",
                        "积分余额不足，无法提交运行",
                        details={"shortfall": from_units(max_reserved_credits - cur_bal)},
                    )
                ok, _, _ = await self._credit_repo.apply_delta(
                    user_id=owner_user_id,
                    delta_units=-max_reserved_credits,
                    kind="reserve",
                    ref_type="run",
                    ref_id=str(run_id),
                    idempotency_key=f"run_reserve:{run_id}",
                    actor_user_id=owner_user_id,
                    note=f"预扣运行 {run_id}",
                )
                if not ok:
                    raise ApiError(402, "CREDIT_INSUFFICIENT", "积分余额不足，无法提交运行")

            now_s = self._now()
            row = StoredRun(
                run_id=run_id,
                project_key=project_key,
                scene_id=scene_id,
                scene_version=scene_version,
                owner_user_id=owner_user_id,
                package_run_id=package_run_id,
                resumed_from_run_id=resumed_from_run_id,
                rerun_from_run_id=rerun_from_run_id,
                status="queued",
                claim_token=None,
                lease_until=None,
                review_id=None,
                step_count=step_count,
                output_count=0,
                max_reserved_credits=max_reserved_credits,
                settled_credits=0,
                revision=1,
                submission=deepcopy(submission),
                snapshot=deepcopy(snapshot),
                created_at=now_s,
                updated_at=now_s,
            )
            self._runs[run_id] = row
            self._run_lease_dt[run_id] = None
            self._append_event(run_id, "run.queued", {"status": "queued", "sceneId": scene_id})
            self._emit_transition_and_outbox(row)
            result = deepcopy(row)
        self._notifier.notify_run(run_id)
        self._notifier.notify_queued()
        return result

    async def get_run(self, run_id: UUID) -> StoredRun | None:
        row = self._runs.get(run_id)
        return deepcopy(row) if row else None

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
    ) -> list[StoredRun]:
        rows = list(self._runs.values())
        if project_key is not None:
            rows = [r for r in rows if r.project_key == project_key]
        if owner_user_id is not None:
            rows = [r for r in rows if r.owner_user_id == owner_user_id]
        if status is not None:
            rows = [r for r in rows if r.status == status]
        if scene_id is not None and scene_id.strip():
            sid = scene_id.strip()
            rows = [r for r in rows if r.scene_id == sid]
        if package_run_id is not None and package_run_id.strip():
            prid = package_run_id.strip()
            rows = [r for r in rows if r.package_run_id == prid]
        if query is not None and query.strip():
            q_low = query.strip().lower()
            rows = [
                r
                for r in rows
                if q_low in str(r.run_id).lower()
                or q_low in r.scene_id.lower()
                or q_low in str(r.snapshot.get("runTitle") or r.submission.get("runTitle") or "").lower()
                or q_low in str(r.snapshot.get("workflowName") or "").lower()
            ]
        rows.sort(key=lambda r: (r.created_at, str(r.run_id)), reverse=True)
        if after_created_at is not None and after_run_id is not None:
            rows = [r for r in rows if (r.created_at, str(r.run_id)) < (after_created_at, str(after_run_id))]
        return [deepcopy(r) for r in rows[: limit + 1]]

    async def claim_next(self, project_key: str, claim_token: UUID, lease_seconds: int) -> StoredRun | None:
        if lease_seconds < 1 or lease_seconds > 300:
            raise ValueError("lease_seconds must be between 1 and 300")
        async with self._lock:
            if claim_token in self._claim_tokens:
                raise ApiError(409, "CLAIM_TOKEN_CONFLICT", "claim_token 已被使用，请改用该令牌只读查证")
            queued = sorted(
                (r for r in self._runs.values() if r.project_key == project_key and r.status == "queued"),
                key=lambda r: (r.created_at, str(r.run_id)),
            )
            if not queued:
                return None
            cur = queued[0]
            lease_dt = self._now_dt() + timedelta(seconds=lease_seconds)
            self._claim_tokens.add(claim_token)
            nxt = replace(
                cur,
                status="running",
                claim_token=claim_token,
                lease_until=_iso(lease_dt),
                revision=cur.revision + 1,
                updated_at=self._now(),
            )
            self._runs[cur.run_id] = nxt
            self._run_lease_dt[cur.run_id] = lease_dt
            self._append_event(cur.run_id, "run.started", {"status": "running", "claimToken": str(claim_token)})
            self._emit_transition_and_outbox(nxt)
            result = deepcopy(nxt)
        self._notifier.notify_run(result.run_id)
        return result

    async def renew_lease(self, run_id: UUID, claim_token: UUID, lease_seconds: int) -> StoredRun:
        async with self._lock:
            cur = self._runs.get(run_id)
            lease_dt = self._run_lease_dt.get(run_id)
            if cur is None or cur.status != "running" or cur.claim_token != claim_token or lease_dt is None or lease_dt <= self._now_dt():
                raise ApiError(409, "RUN_LEASE_LOST", "运行租约已失效或被接管")
            new_dt = self._now_dt() + timedelta(seconds=lease_seconds)
            nxt = replace(cur, lease_until=_iso(new_dt), updated_at=self._now())
            self._runs[run_id] = nxt
            self._run_lease_dt[run_id] = new_dt
            return deepcopy(nxt)

    async def recover_expired(self, project_key: str, *, limit: int = 32) -> int:
        async with self._lock:
            now_dt = self._now_dt()
            expired = [
                r
                for r in self._runs.values()
                if r.project_key == project_key
                and r.status == "running"
                and self._run_lease_dt.get(r.run_id) is not None
                and self._run_lease_dt[r.run_id] <= now_dt  # type: ignore[operator]
            ][:limit]
            recovered_ids: list[UUID] = []
            for cur in expired:
                nxt = replace(
                    cur,
                    status="stale",
                    claim_token=None,
                    lease_until=None,
                    revision=cur.revision + 1,
                    updated_at=self._now(),
                )
                self._runs[cur.run_id] = nxt
                self._run_lease_dt[cur.run_id] = None
                self._append_event(cur.run_id, "run.stale", {"status": "stale", "reason": "lease_expired"})
                self._emit_transition_and_outbox(nxt)
                recovered_ids.append(cur.run_id)
        for rid in recovered_ids:
            self._notifier.notify_run(rid)
        return len(recovered_ids)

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
    ) -> StoredRun:
        async with self._lock:
            cur = self._runs.get(run_id)
            lease_dt = self._run_lease_dt.get(run_id)
            if cur is None:
                raise ApiError(404, "RUN_NOT_FOUND", "运行不存在")
            owner_ok = (
                (cur.status == "running" and cur.claim_token == claim_token and lease_dt is not None and lease_dt > self._now_dt())
                or (cur.status == "cancelling" and cur.snapshot.get("activeClaimToken") == str(claim_token))
            )
            if not owner_ok:
                raise ApiError(409, "RUN_LEASE_LOST", "运行租约已失效或非运行中")
            merged_snap = deepcopy(run_snapshot)
            if "activeClaimToken" in cur.snapshot:
                merged_snap["activeClaimToken"] = cur.snapshot["activeClaimToken"]
            nxt = replace(cur, revision=cur.revision + 1, snapshot=merged_snap, updated_at=self._now())
            self._runs[run_id] = nxt
            self._append_event(run_id, event_type, event_payload)
            result = deepcopy(nxt)
        self._notifier.notify_run(run_id)
        return result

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
    ) -> StoredRun:
        async with self._lock:
            cur = self._runs.get(run_id)
            if cur is None or cur.status != "running" or cur.claim_token != claim_token:
                raise ApiError(409, "RUN_LEASE_LOST", "运行租约已失效")
            nxt = replace(
                cur,
                status="waiting",
                claim_token=None,
                lease_until=None,
                review_id=review_id,
                revision=cur.revision + 1,
                snapshot=deepcopy(run_snapshot),
                updated_at=self._now(),
            )
            self._runs[run_id] = nxt
            self._run_lease_dt[run_id] = None
            self._append_event(run_id, "run.waiting", {"status": "waiting", "reviewId": review_id, "stepId": step_id})
            self._emit_transition_and_outbox(nxt)
            result = deepcopy(nxt)
        self._notifier.notify_run(run_id)
        return result

    async def resolve_review(
        self,
        run_id: UUID,
        *,
        review_id: str,
        decision: Literal["approve", "reject"],
        actor_user_id: str | None,
        note: str,
        overrides: dict[str, Any] | None = None,
    ) -> StoredRun:
        async with self._lock:
            cur = self._runs.get(run_id)
            if cur is None:
                raise ApiError(404, "RUN_NOT_FOUND", "运行不存在")
            if cur.status != "waiting" or cur.review_id != review_id:
                raise ApiError(409, "RUN_REVIEW_CONFLICT", "运行当前不处于该人工审核挂起状态")
            next_snap = deepcopy(cur.snapshot)
            reviews = dict(next_snap.get("resolvedReviews") or {})
            reviews[review_id] = {
                "decision": decision,
                "actorUserId": actor_user_id,
                "note": note,
                "overrides": deepcopy(overrides or {}),
                "resolvedAt": self._now(),
            }
            next_snap["resolvedReviews"] = reviews
            if decision == "approve":
                nxt = replace(
                    cur,
                    status="queued",
                    review_id=None,
                    revision=cur.revision + 1,
                    snapshot=next_snap,
                    updated_at=self._now(),
                )
                self._runs[run_id] = nxt
                self._append_event(run_id, "run.review_approved", {"reviewId": review_id, "status": "queued"})
                self._emit_transition_and_outbox(nxt)
                result = deepcopy(nxt)
            else:
                # Reject -> cancel & refund full reserved credits
                charged = int(cur.settled_credits)
                if cur.max_reserved_credits > 0 and cur.owner_user_id is not None and self._credit_repo is not None:
                    refund = max(0, cur.max_reserved_credits - charged)
                    await self._credit_repo.apply_delta(
                        user_id=cur.owner_user_id,
                        delta_units=refund,
                        kind="settle",
                        ref_type="run",
                        ref_id=str(run_id),
                        idempotency_key=f"run_settle:{run_id}",
                        actor_user_id=actor_user_id,
                        note=f"审核驳回退款 {run_id}",
                    )
                nxt = replace(
                    cur,
                    status="cancelled",
                    review_id=None,
                    settled_credits=charged,
                    revision=cur.revision + 1,
                    snapshot=next_snap,
                    updated_at=self._now(),
                )
                self._runs[run_id] = nxt
                self._append_event(run_id, "run.cancelled", {"reviewId": review_id, "status": "cancelled", "reason": "review_rejected"})
                self._emit_transition_and_outbox(nxt)
                result = deepcopy(nxt)
        self._notifier.notify_run(run_id)
        if result.status == "queued":
            self._notifier.notify_queued()
        return result

    async def request_cancel(self, run_id: UUID, *, reason: str = "cancelled_by_user") -> StoredRun:
        async with self._lock:
            cur = self._runs.get(run_id)
            if cur is None:
                raise ApiError(404, "RUN_NOT_FOUND", "运行不存在")
            if cur.status in ("completed", "failed", "cancelled", "stale"):
                return deepcopy(cur)
            if cur.status == "cancelling":
                return deepcopy(cur)
            if cur.status == "running":
                next_snap = {**deepcopy(cur.snapshot), "activeClaimToken": str(cur.claim_token), "cancelReason": reason}
                nxt = replace(
                    cur,
                    status="cancelling",
                    claim_token=None,
                    lease_until=None,
                    revision=cur.revision + 1,
                    snapshot=next_snap,
                    updated_at=self._now(),
                )
                self._runs[run_id] = nxt
                self._run_lease_dt[run_id] = None
                self._append_event(run_id, "run.cancelling", {"status": "cancelling", "reason": reason})
                self._emit_transition_and_outbox(nxt)
                result = deepcopy(nxt)
            else:
                # queued or waiting -> immediate cancelled + single-tx refund settlement
                if cur.max_reserved_credits > 0 and cur.owner_user_id is not None and self._credit_repo is not None:
                    await self._credit_repo.apply_delta(
                        user_id=cur.owner_user_id,
                        delta_units=cur.max_reserved_credits,
                        kind="settle",
                        ref_type="run",
                        ref_id=str(run_id),
                        idempotency_key=f"run_settle:{run_id}",
                        actor_user_id=cur.owner_user_id,
                        note=f"取消退款 {run_id}",
                    )
                nxt = replace(
                    cur,
                    status="cancelled",
                    review_id=None,
                    settled_credits=0,
                    revision=cur.revision + 1,
                    updated_at=self._now(),
                )
                self._runs[run_id] = nxt
                self._append_event(run_id, "run.cancelled", {"status": "cancelled", "reason": reason})
                self._emit_transition_and_outbox(nxt)
                result = deepcopy(nxt)
        self._notifier.notify_run(run_id)
        return result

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
    ) -> StoredRun:
        async with self._lock:
            cur = self._runs.get(run_id)
            lease_dt = self._run_lease_dt.get(run_id)
            if cur is None:
                raise ApiError(404, "RUN_NOT_FOUND", "运行不存在")
            owns_running = (
                cur.status == "running"
                and cur.claim_token == claim_token
                and lease_dt is not None
                and lease_dt > self._now_dt()
            )
            owns_cancelling = (
                cur.status == "cancelling"
                and cur.snapshot.get("activeClaimToken") == str(claim_token)
            )
            if not (owns_running or owns_cancelling):
                raise ApiError(409, "RUN_LEASE_LOST", "运行租约已丢失或已转入其他状态")

            final_status: Literal["completed", "failed", "cancelled"] = "cancelled" if cur.status == "cancelling" else status
            charged = min(max(0, actual_charged_credits), cur.max_reserved_credits) if cur.max_reserved_credits > 0 else 0
            if cur.max_reserved_credits > 0 and cur.owner_user_id is not None and self._credit_repo is not None:
                refund = cur.max_reserved_credits - charged
                await self._credit_repo.apply_delta(
                    user_id=cur.owner_user_id,
                    delta_units=refund,
                    kind="settle",
                    ref_type="run",
                    ref_id=str(run_id),
                    idempotency_key=f"run_settle:{run_id}",
                    actor_user_id=cur.owner_user_id,
                    note=f"结算运行 {run_id}",
                )
            clean_snap = deepcopy(run_snapshot)
            clean_snap.pop("activeClaimToken", None)
            if error_payload is not None:
                clean_snap["error"] = deepcopy(error_payload)
            nxt = replace(
                cur,
                status=final_status,
                claim_token=None,
                lease_until=None,
                output_count=max(0, output_count),
                settled_credits=charged,
                revision=cur.revision + 1,
                snapshot=clean_snap,
                updated_at=self._now(),
            )
            self._runs[run_id] = nxt
            self._run_lease_dt[run_id] = None
            evt_payload: dict[str, Any] = {"status": final_status, "settledCredits": charged}
            if error_payload is not None:
                evt_payload["error"] = deepcopy(error_payload)
            self._append_event(run_id, f"run.{final_status}", evt_payload)
            self._emit_transition_and_outbox(nxt)
            result = deepcopy(nxt)
        self._notifier.notify_run(run_id)
        return result

    async def list_events(self, run_id: UUID, *, after_sequence: int = -1, limit: int = 200) -> list[StoredRunEvent]:
        evts = [e for e in self._events.get(run_id, []) if e.sequence > after_sequence]
        return [deepcopy(e) for e in evts[:limit]]

    async def begin_external_submit(
        self, run_id: UUID, step_id: str, item_key: str, *, provider: str, payload: dict[str, Any] | None = None
    ) -> tuple[bool, ExternalReceiptRecord]:
        async with self._lock:
            key = (run_id, step_id, item_key)
            existing = self._receipts.get(key)
            if existing is not None:
                return False, deepcopy(existing)
            rec = ExternalReceiptRecord(
                run_id=run_id,
                step_id=step_id,
                item_key=item_key,
                provider=provider,
                external_id=None,
                state=ExternalReceiptState.SUBMITTING,
                payload=deepcopy(payload or {}),
                updated_at=self._now(),
            )
            self._receipts[key] = rec
            return True, deepcopy(rec)

    async def update_external_receipt(
        self,
        run_id: UUID,
        step_id: str,
        item_key: str,
        *,
        state: ExternalReceiptState,
        external_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> ExternalReceiptRecord:
        async with self._lock:
            key = (run_id, step_id, item_key)
            cur = self._receipts.get(key)
            if cur is None:
                raise ApiError(404, "RECEIPT_NOT_FOUND", "外部任务回执不存在")
            rec = ExternalReceiptRecord(
                run_id=cur.run_id,
                step_id=cur.step_id,
                item_key=cur.item_key,
                provider=cur.provider,
                external_id=external_id if external_id is not None else cur.external_id,
                state=state,
                payload=deepcopy(payload) if payload is not None else deepcopy(cur.payload),
                updated_at=self._now(),
            )
            self._receipts[key] = rec
            return deepcopy(rec)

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
    ) -> tuple[bool, StoredSubscription]:
        async with self._lock:
            existing = self._subs.get(subscription_id)
            if existing is not None:
                if existing.owner_user_id != owner_user_id:
                    raise ApiError(404, "OBJECT_NOT_FOUND", "订阅不存在")
                return False, deepcopy(existing)
            now_s = self._now()
            sub = StoredSubscription(
                subscription_id=subscription_id,
                owner_user_id=owner_user_id,
                project_key=project_key,
                run_kind=run_kind,
                run_id=run_id,
                statuses=list(statuses),
                context=deepcopy(context),
                revision=1,
                status="active",
                created_at=now_s,
                updated_at=now_s,
            )
            self._subs[subscription_id] = sub
            # Backfill wake outbox if the target run has already reached a subscribed status.
            parsed_run_id = _uuid_or_none(run_id)
            run_row = self._runs.get(parsed_run_id) if parsed_run_id is not None else None
            if run_row is not None and run_row.project_key == project_key and run_row.status in statuses:
                self._emit_transition_and_outbox(run_row)
            return True, deepcopy(sub)

    async def get_subscription(self, subscription_id: str) -> StoredSubscription | None:
        sub = self._subs.get(subscription_id)
        return deepcopy(sub) if sub else None

    async def list_subscriptions(self, owner_user_id: str, *, limit: int = 20) -> list[StoredSubscription]:
        items = [s for s in self._subs.values() if s.owner_user_id == owner_user_id]
        items.sort(key=lambda s: (s.created_at, s.subscription_id), reverse=True)
        return [deepcopy(s) for s in items[:limit]]

    async def cancel_subscription(self, subscription_id: str, *, owner_user_id: str, expected_revision: int) -> StoredSubscription:
        async with self._lock:
            cur = self._subs.get(subscription_id)
            if cur is None or cur.owner_user_id != owner_user_id:
                raise ApiError(404, "OBJECT_NOT_FOUND", "订阅不存在")
            if cur.revision != expected_revision:
                raise ApiError(409, "SUBSCRIPTION_REVISION_CONFLICT", "订阅版本冲突", details={"currentRevision": cur.revision})
            nxt = replace(cur, status="cancelled", revision=cur.revision + 1, updated_at=self._now())
            self._subs[subscription_id] = nxt
            for oid, obx in list(self._outbox.items()):
                if obx.subscription_id == subscription_id and obx.status == "pending":
                    self._outbox[oid] = replace(obx, status="cancelled")
            return deepcopy(nxt)

    async def claim_outbox(self, *, limit: int = 10, lease_seconds: int = 60) -> list[StoredWakeOutbox]:
        async with self._lock:
            now_s = self._now()
            lease_s = _iso(self._now_dt() + timedelta(seconds=lease_seconds))
            pending = sorted(
                (o for o in self._outbox.values() if o.status == "pending" and o.next_at <= now_s),
                key=lambda o: (o.next_at, o.created_at),
            )[:limit]
            claimed: list[StoredWakeOutbox] = []
            for item in pending:
                tok = uuid4()
                upd = replace(item, status="delivering", claim_token=tok, lease_expires_at=lease_s)
                self._outbox[item.outbox_id] = upd
                claimed.append(deepcopy(upd))
            return claimed

    async def record_outbox_attempt(
        self,
        outbox_id: str,
        claim_token: UUID,
        *,
        outcome: Literal["delivered", "retry", "dead"],
        next_at: datetime | None = None,
    ) -> StoredWakeOutbox:
        async with self._lock:
            cur = self._outbox.get(outbox_id)
            if cur is None or cur.status != "delivering" or cur.claim_token != claim_token:
                raise ApiError(409, "OUTBOX_LEASE_LOST", "Outbox 租约已失效或不存在")
            next_status: Literal["pending", "delivered", "dead"] = (
                "delivered" if outcome == "delivered" else ("dead" if outcome == "dead" else "pending")
            )
            upd = replace(
                cur,
                status=next_status,
                attempts=cur.attempts + 1,
                next_at=_iso(next_at) if next_at is not None else cur.next_at,
                claim_token=None,
                lease_expires_at=None,
            )
            self._outbox[outbox_id] = upd
            return deepcopy(upd)

    async def list_outbox_for_subscription(self, subscription_id: str) -> list[StoredWakeOutbox]:
        items = [o for o in self._outbox.values() if o.subscription_id == subscription_id]
        items.sort(key=lambda o: o.created_at)
        return [deepcopy(o) for o in items]


class PostgresRunStore:
    """PostgreSQL 19 transactional queue, atomic credit reserve/settle, receipts, and wake outbox."""

    def __init__(self, db: Database, *, admission_gate: Any | None = None) -> None:
        self._db = db
        self.admission_gate = admission_gate
        self._notifier = _RunNotifier()

    def subscribe_run(self, run_id: UUID) -> AbstractAsyncContextManager[asyncio.Event]:
        return self._notifier.subscribe_run(run_id)

    def subscribe_queued(self) -> AbstractAsyncContextManager[asyncio.Event]:
        return self._notifier.subscribe_queued()

    @staticmethod
    def _run(r: tuple[Any, ...]) -> StoredRun:
        return StoredRun(
            run_id=_uuid_or_none(r[0]),  # type: ignore[arg-type]
            project_key=r[1],
            scene_id=r[2],
            scene_version=int(r[3]) if r[3] is not None else None,
            owner_user_id=r[4],
            package_run_id=r[5],
            resumed_from_run_id=_uuid_or_none(r[6]),
            rerun_from_run_id=_uuid_or_none(r[7]),
            status=r[8],
            claim_token=_uuid_or_none(r[9]),
            lease_until=_iso(r[10]) if r[10] is not None else None,
            review_id=r[11],
            step_count=int(r[12]),
            output_count=int(r[13]),
            max_reserved_credits=int(r[14]),
            settled_credits=int(r[15]),
            revision=int(r[16]),
            submission=_loads_obj(r[17]),
            snapshot=_loads_obj(r[18]),
            created_at=_iso(r[19]),
            updated_at=_iso(r[20]),
        )

    _RUN_COLS = (
        "run_id, project_key, scene_id, scene_version, owner_user_id, package_run_id, "
        "resumed_from_run_id, rerun_from_run_id, status, claim_token, lease_until, review_id, "
        "step_count, output_count, max_reserved_credits, settled_credits, revision, "
        "submission_jsonb, snapshot_jsonb, created_at, updated_at"
    )

    @staticmethod
    def _sub(r: tuple[Any, ...]) -> StoredSubscription:
        return StoredSubscription(
            r[0], r[1], r[2], r[3], r[4], [str(x) for x in _loads_list(r[5])], _loads_obj(r[6]), int(r[7]), r[8], _iso(r[9]), _iso(r[10])
        )

    @staticmethod
    def _outbox(r: tuple[Any, ...]) -> StoredWakeOutbox:
        return StoredWakeOutbox(
            r[0], r[1], r[2], r[3], r[4], int(r[5]), _iso(r[6]), _uuid_or_none(r[7]), _iso(r[8]) if r[8] is not None else None, _iso(r[9])
        )

    @staticmethod
    async def _append_event_tx(cur: Any, run_id: UUID, event_type: str, payload: dict[str, Any]) -> None:
        await cur.execute("SELECT COALESCE(MAX(sequence), -1) + 1 FROM run_events WHERE run_id = %s", (str(run_id),))
        seq = int((await cur.fetchone())[0])
        await cur.execute(
            "INSERT INTO run_events (run_id, sequence, event_type, payload_jsonb) VALUES (%s, %s, %s, %s::jsonb)",
            (str(run_id), seq, event_type, json.dumps(payload, ensure_ascii=False)),
        )

    @staticmethod
    async def _emit_transition_and_outbox_tx(cur: Any, run: StoredRun) -> None:
        await cur.execute(
            """
            INSERT INTO run_transition_journal (project_key, source_kind, source_id, source_revision, status)
            VALUES (%s, 'run', %s, %s, %s)
            ON CONFLICT (project_key, source_kind, source_id, source_revision, status) DO NOTHING
            """,
            (run.project_key, str(run.run_id), run.revision, run.status),
        )
        t_id = f"run:{run.run_id}:rev:{run.revision}:status:{run.status}"
        await cur.execute(
            """
            SELECT subscription_id, statuses_jsonb
            FROM run_subscriptions
            WHERE project_key = %s AND run_id = %s AND status = 'active'
            """,
            (run.project_key, str(run.run_id)),
        )
        for sub_id, raw_statuses in await cur.fetchall():
            if run.status in [str(x) for x in _loads_list(raw_statuses)]:
                await cur.execute(
                    """
                    INSERT INTO run_wake_outbox (outbox_id, subscription_id, transition_identity, event_status, status)
                    VALUES (%s, %s, %s, %s, 'pending')
                    ON CONFLICT (subscription_id, transition_identity) DO NOTHING
                    """,
                    (f"obx-{uuid4().hex[:12]}", sub_id, t_id, run.status),
                )

    @asynccontextmanager
    async def _protected_submission_tx(self, run_id: UUID) -> AsyncIterator[Any]:
        completed_transaction_body = False
        try:
            async with self._db.write_tx() as cur:
                yield cur
                completed_transaction_body = True
        except (Exception, asyncio.CancelledError) as exc:
            if completed_transaction_body:
                # All SQL was accepted; a failing commit/connection exit does
                # not prove rollback. Never repeat this child or clear its inputs.
                raise RunSubmissionUnconfirmed(run_id) from exc
            raise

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
        release_parent_permit: object | None = None,
    ) -> StoredRun:
        gate = self.admission_gate
        protected = release_parent_permit is not None
        if protected and (gate is None or package_run_id is None or rerun_from_run_id is not None):
            raise ApiError(403, "ADMISSION_PARENT_REQUIRED", "不可用历史重做或缺少接单闸的运行冒充包内子任务")
        submission_tx = self._protected_submission_tx(run_id) if protected else self._db.write_tx()
        async with submission_tx as cur:
            if gate is not None:
                await gate.require_submission(
                    cur, parent=release_parent_permit, package_run_id=package_run_id, owner_id=owner_user_id,
                )
            if protected:
                snapshot = {**snapshot, "releaseChildAdmission": package_run_id}
            elif "releaseChildAdmission" in snapshot:
                snapshot = {k: v for k, v in snapshot.items() if k != "releaseChildAdmission"}
            await cur.execute("SELECT 1 FROM runs WHERE run_id = %s", (str(run_id),))
            if await cur.fetchone() is not None:
                raise ApiError(409, "RUN_ALREADY_EXISTS", "运行 ID 已存在，请查询该 ID 而非重新提交")

            if episode_admission is not None:
                # Never acquire a second pool connection while this transaction is holding one.
                episode_admission.check_target(owner_user_id, package_run_id)
                code_id = card_code_id_from_owner(episode_admission.owner_id)
                if code_id is None:
                    # This deployment's persistent ordinary identities are card-based; names alone
                    # have no authoritative row that could be locked with the queue transaction.
                    raise ApiError(403, "EPISODE_OWNER_AUTH_CHANGED", "当前部署无法在入队事务中核实该用户")
                await cur.execute("""
                    SELECT 1 FROM redeem_codes c JOIN redeem_batches b ON b.batch_id = c.batch_id
                    WHERE c.code_id = %s AND c.status <> 'voided' AND b.package_id = %s
                    AND (b.expires_at IS NULL OR b.expires_at > clock_timestamp()) FOR SHARE OF c,b
                """, (code_id, episode_admission.package_id))
                if not await cur.fetchone():
                    raise ApiError(403, "EPISODE_OWNER_AUTH_CHANGED", "分集归属者的授权已失效")
                # The persisted parent must match this exact owner, episode and actor in the same
                # transaction that inserts the child and reserves its credits.
                await cur.execute("""
                    SELECT 1 FROM code_package_runs
                    WHERE package_run_id = %s AND package_id = %s AND status = 'running'
                    AND owner_user_id = %s AND snapshot_jsonb->'operatorAction'->>'targetOwnerId' = %s
                    AND snapshot_jsonb->'operatorAction'->>'episodeRef' = %s
                    AND snapshot_jsonb->'operatorAction'->>'actorUserId' = %s FOR SHARE
                """, (package_run_id, episode_admission.package_id, owner_user_id, owner_user_id, episode_admission.episode_ref, episode_admission.actor_id))
                if not await cur.fetchone():
                    raise ApiError(403, "EPISODE_SCOPE_REQUIRED", "授权父任务已关闭或目标不符")

            if max_active_runs_per_user is not None and owner_user_id is not None:
                await cur.execute(
                    """
                    SELECT COUNT(*)::bigint FROM runs
                    WHERE owner_user_id = %s AND status IN ('queued', 'running', 'cancelling', 'waiting')
                    """,
                    (owner_user_id,),
                )
                if int((await cur.fetchone())[0]) >= max_active_runs_per_user:
                    raise ApiError(429, "USER_RUN_LIMIT_REACHED", "并发运行数量已达账号上限")

            if max_reserved_credits > 0 and owner_user_id is not None:
                await cur.execute("SELECT balance, revision FROM credit_accounts WHERE user_id = %s FOR UPDATE", (owner_user_id,))
                acc = await cur.fetchone()
                cur_bal = int(acc[0]) if acc is not None else 0
                cur_rev = int(acc[1]) if acc is not None else 0
                if cur_bal < max_reserved_credits:
                    raise ApiError(
                        402,
                        "CREDIT_INSUFFICIENT",
                        "积分余额不足，无法提交运行",
                        details={"shortfall": from_units(max_reserved_credits - cur_bal)},
                    )
                next_bal = cur_bal - max_reserved_credits
                assert acc is not None
                await cur.execute(
                    "UPDATE credit_accounts SET balance = %s, revision = %s, updated_at = clock_timestamp() WHERE user_id = %s AND revision = %s",
                    (next_bal, cur_rev + 1, owner_user_id, cur_rev),
                )
                await cur.execute(
                    """
                    INSERT INTO credit_entries (entry_id, user_id, delta, balance_after, kind, ref_type, ref_id, idempotency_key, actor_user_id, note)
                    VALUES (%s, %s, %s, %s, 'reserve', 'run', %s, %s, %s, %s)
                    """,
                    (str(uuid4()), owner_user_id, -max_reserved_credits, next_bal, str(run_id), f"run_reserve:{run_id}", owner_user_id, f"预扣运行 {run_id}"),
                )

            await cur.execute(
                f"""
                INSERT INTO runs (
                    run_id, project_key, scene_id, scene_version, owner_user_id, package_run_id,
                    resumed_from_run_id, rerun_from_run_id, status, step_count, output_count,
                    max_reserved_credits, settled_credits, revision, submission_jsonb, snapshot_jsonb
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'queued', %s, 0, %s, 0, 1, %s::jsonb, %s::jsonb)
                ON CONFLICT (run_id) DO NOTHING
                RETURNING {self._RUN_COLS}
                """,
                (
                    str(run_id),
                    project_key,
                    scene_id,
                    scene_version,
                    owner_user_id,
                    package_run_id,
                    str(resumed_from_run_id) if resumed_from_run_id else None,
                    str(rerun_from_run_id) if rerun_from_run_id else None,
                    step_count,
                    max_reserved_credits,
                    json.dumps(submission, ensure_ascii=False),
                    json.dumps(snapshot, ensure_ascii=False),
                ),
            )
            inserted = await cur.fetchone()
            if inserted is None:
                raise ApiError(409, "RUN_ALREADY_EXISTS", "运行 ID 已存在，请查询该 ID 而非重新提交")
            row = self._run(inserted)
            await self._append_event_tx(cur, run_id, "run.queued", {"status": "queued", "sceneId": scene_id})
            await self._emit_transition_and_outbox_tx(cur, row)
        self._notifier.notify_run(row.run_id)
        self._notifier.notify_queued()
        return row

    async def get_run(self, run_id: UUID) -> StoredRun | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(f"SELECT {self._RUN_COLS} FROM runs WHERE run_id = %s", (str(run_id),))
            r = await cur.fetchone()
            return self._run(r) if r else None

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
    ) -> list[StoredRun]:
        clauses: list[str] = []
        params: list[Any] = []
        if project_key is not None:
            clauses.append("project_key = %s")
            params.append(project_key)
        if owner_user_id is not None:
            clauses.append("owner_user_id = %s")
            params.append(owner_user_id)
        if status is not None:
            clauses.append("status = %s")
            params.append(status)
        if scene_id is not None and scene_id.strip():
            clauses.append("scene_id = %s")
            params.append(scene_id.strip())
        if package_run_id is not None and package_run_id.strip():
            clauses.append("package_run_id = %s")
            params.append(package_run_id.strip())
        if query is not None and query.strip():
            like = f"%{query.strip()}%"
            clauses.append(
                "(run_id::text ILIKE %s OR scene_id ILIKE %s OR COALESCE(snapshot_jsonb->>'runTitle', submission_jsonb->>'runTitle', '') ILIKE %s OR COALESCE(snapshot_jsonb->>'workflowName', '') ILIKE %s)"
            )
            params.extend([like, like, like, like])
        if after_created_at is not None and after_run_id is not None:
            clauses.append("(created_at, run_id) < (%s::timestamptz, %s::uuid)")
            params.extend([after_created_at, str(after_run_id)])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit + 1)
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                f"SELECT {self._RUN_COLS} FROM runs {where} ORDER BY created_at DESC, run_id DESC LIMIT %s",
                tuple(params),
            )
            return [self._run(r) for r in await cur.fetchall()]

    async def claim_next(self, project_key: str, claim_token: UUID, lease_seconds: int) -> StoredRun | None:
        if lease_seconds < 1 or lease_seconds > 300:
            raise ValueError("lease_seconds must be between 1 and 300")
        async with self._db.write_tx() as cur:
            gate = self.admission_gate
            if gate is not None and not await gate.allow_claim(cur):
                return None
            await cur.execute("SELECT 1 FROM runs WHERE claim_token = %s", (str(claim_token),))
            if await cur.fetchone() is not None:
                raise ApiError(409, "CLAIM_TOKEN_CONFLICT", "claim_token 已被使用")
            # Both tables are required by migration 0001. Even with the optional
            # 0005 controller absent, durable guards cannot fall back to an
            # unfenced query. A historical rerun is a distinct top-level run.
            await cur.execute(
                """
                SELECT r.run_id, r.package_run_id, g.requires_parent
                FROM runs r LEFT JOIN code_package_runs p ON p.package_run_id = r.package_run_id
                CROSS JOIN LATERAL (
                    SELECT r.snapshot_jsonb ? 'releaseChildAdmission' OR (
                        r.rerun_from_run_id IS NULL
                        AND COALESCE(p.snapshot_jsonb ?| ARRAY['releaseAdmissionGuard', 'admissionHold'], FALSE)
                    ) AS requires_parent
                ) g
                WHERE r.project_key = %s AND r.status = 'queued' AND (
                    NOT g.requires_parent OR (
                        r.rerun_from_run_id IS NULL AND p.status = 'running'
                        AND p.owner_user_id IS NOT DISTINCT FROM r.owner_user_id
                        AND p.snapshot_jsonb->'releaseAdmissionGuard' = 'true'::jsonb
                        AND NOT (p.snapshot_jsonb ? 'admissionHold')
                        AND p.package_run_id = ANY(%s::text[])
                        AND (NOT (r.snapshot_jsonb ? 'releaseChildAdmission')
                             OR r.snapshot_jsonb->'releaseChildAdmission' = to_jsonb(p.package_run_id))
                    )
                )
                ORDER BY r.created_at ASC, r.run_id ASC
                LIMIT 1 FOR UPDATE OF r SKIP LOCKED
                """,
                (project_key, gate.claimable_parents() if gate is not None else []),
            )
            chosen = await cur.fetchone()
            if chosen is None:
                return None
            _, parent_id, protected = chosen
            if type(protected) is not bool or (protected and (gate is None or parent_id is None)):
                return None
            if gate is not None and not gate.can_claim(parent_id if protected else None):
                return None
            await cur.execute(
                f"""
                UPDATE runs
                SET status = 'running', claim_token = %s,
                    lease_until = clock_timestamp() + (%s * interval '1 second'),
                    revision = revision + 1, updated_at = clock_timestamp()
                WHERE run_id = %s AND status = 'queued'
                RETURNING {self._RUN_COLS}
                """,
                (str(claim_token), lease_seconds, chosen[0]),
            )
            r = await cur.fetchone()
            if r is None:
                return None
            row = self._run(r)
            await self._append_event_tx(cur, row.run_id, "run.started", {"status": "running", "claimToken": str(claim_token)})
            await self._emit_transition_and_outbox_tx(cur, row)
        self._notifier.notify_run(row.run_id)
        return row

    async def renew_lease(self, run_id: UUID, claim_token: UUID, lease_seconds: int) -> StoredRun:
        async with self._db.write_tx() as cur:
            await cur.execute("SELECT 1 FROM runs WHERE run_id = %s FOR UPDATE", (str(run_id),))
            await cur.execute(
                f"""
                UPDATE runs
                SET lease_until = clock_timestamp() + (%s * interval '1 second'), updated_at = clock_timestamp()
                WHERE run_id = %s AND status = 'running' AND claim_token = %s AND lease_until > clock_timestamp()
                RETURNING {self._RUN_COLS}
                """,
                (lease_seconds, str(run_id), str(claim_token)),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(409, "RUN_LEASE_LOST", "运行租约已失效或被接管")
            return self._run(r)

    async def recover_expired(self, project_key: str, *, limit: int = 32) -> int:
        returning_cols = ", ".join(f"r.{col.strip()}" for col in self._RUN_COLS.split(","))
        async with self._db.write_tx() as cur:
            if self.admission_gate is not None and not await self.admission_gate.allow_claim(cur):
                return 0
            await cur.execute(
                f"""
                WITH old AS (
                    SELECT run_id FROM runs
                    WHERE project_key = %s AND status = 'running' AND lease_until <= clock_timestamp()
                    ORDER BY lease_until ASC, run_id ASC
                    LIMIT %s FOR UPDATE SKIP LOCKED
                )
                UPDATE runs r
                SET status = 'stale', claim_token = NULL, lease_until = NULL,
                    revision = r.revision + 1, updated_at = clock_timestamp()
                FROM old
                WHERE r.run_id = old.run_id AND r.status = 'running' AND r.lease_until <= clock_timestamp()
                RETURNING {returning_cols}
                """,
                (project_key, limit),
            )
            recovered = [self._run(r) for r in await cur.fetchall()]
            for row in recovered:
                await self._append_event_tx(cur, row.run_id, "run.stale", {"status": "stale", "reason": "lease_expired"})
                await self._emit_transition_and_outbox_tx(cur, row)
        for row in recovered:
            self._notifier.notify_run(row.run_id)
        return len(recovered)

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
    ) -> StoredRun:
        async with self._db.write_tx() as cur:
            await cur.execute(f"SELECT {self._RUN_COLS} FROM runs WHERE run_id = %s FOR UPDATE", (str(run_id),))
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "RUN_NOT_FOUND", "运行不存在")
            cur_row = self._run(r)
            await cur.execute(
                """
                SELECT 1 FROM runs WHERE run_id = %s
                  AND ((status = 'running' AND claim_token = %s AND lease_until > clock_timestamp())
                    OR (status = 'cancelling' AND snapshot_jsonb->>'activeClaimToken' = %s))
                """,
                (str(run_id), str(claim_token), str(claim_token)),
            )
            if await cur.fetchone() is None:
                raise ApiError(409, "RUN_LEASE_LOST", "运行租约已失效或非运行中")
            merged_snap = deepcopy(run_snapshot)
            if "activeClaimToken" in cur_row.snapshot:
                merged_snap["activeClaimToken"] = cur_row.snapshot["activeClaimToken"]
            await cur.execute(
                f"""
                UPDATE runs
                SET revision = revision + 1, snapshot_jsonb = %s::jsonb, updated_at = clock_timestamp()
                WHERE run_id = %s
                RETURNING {self._RUN_COLS}
                """,
                (json.dumps(merged_snap, ensure_ascii=False), str(run_id)),
            )
            out = await cur.fetchone()
            assert out is not None
            await cur.execute(
                """
                INSERT INTO run_steps (run_id, step_id, step_index, status, snapshot_jsonb)
                VALUES (%s, %s, %s, %s, %s::jsonb)
                ON CONFLICT (run_id, step_id) DO UPDATE
                SET step_index = EXCLUDED.step_index, status = EXCLUDED.status,
                    snapshot_jsonb = EXCLUDED.snapshot_jsonb, updated_at = clock_timestamp()
                """,
                (str(run_id), step_id, step_index, step_status, json.dumps(step_snapshot, ensure_ascii=False)),
            )
            await self._append_event_tx(cur, run_id, event_type, event_payload)
            row = self._run(out)
        self._notifier.notify_run(row.run_id)
        return row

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
    ) -> StoredRun:
        async with self._db.write_tx() as cur:
            await cur.execute("SELECT 1 FROM runs WHERE run_id = %s FOR UPDATE", (str(run_id),))
            await cur.execute(
                f"""
                UPDATE runs
                SET status = 'waiting', claim_token = NULL, lease_until = NULL, review_id = %s,
                    revision = revision + 1, snapshot_jsonb = %s::jsonb, updated_at = clock_timestamp()
                WHERE run_id = %s AND status = 'running' AND claim_token = %s AND lease_until > clock_timestamp()
                RETURNING {self._RUN_COLS}
                """,
                (review_id, json.dumps(run_snapshot, ensure_ascii=False), str(run_id), str(claim_token)),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(409, "RUN_LEASE_LOST", "运行租约已失效")
            row = self._run(r)
            await cur.execute(
                """
                INSERT INTO run_steps (run_id, step_id, step_index, status, snapshot_jsonb)
                VALUES (%s, %s, %s, 'waiting', %s::jsonb)
                ON CONFLICT (run_id, step_id) DO UPDATE
                SET step_index = EXCLUDED.step_index, status = 'waiting',
                    snapshot_jsonb = EXCLUDED.snapshot_jsonb, updated_at = clock_timestamp()
                """,
                (str(run_id), step_id, step_index, json.dumps(step_snapshot, ensure_ascii=False)),
            )
            await self._append_event_tx(cur, run_id, "run.waiting", {"status": "waiting", "reviewId": review_id, "stepId": step_id})
            await self._emit_transition_and_outbox_tx(cur, row)
        self._notifier.notify_run(row.run_id)
        return row

    async def resolve_review(
        self,
        run_id: UUID,
        *,
        review_id: str,
        decision: Literal["approve", "reject"],
        actor_user_id: str | None,
        note: str,
        overrides: dict[str, Any] | None = None,
    ) -> StoredRun:
        async with self._db.write_tx() as cur:
            await cur.execute(f"SELECT {self._RUN_COLS} FROM runs WHERE run_id = %s FOR UPDATE", (str(run_id),))
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "RUN_NOT_FOUND", "运行不存在")
            cur_row = self._run(r)
            if cur_row.status != "waiting" or cur_row.review_id != review_id:
                raise ApiError(409, "RUN_REVIEW_CONFLICT", "运行当前不处于该人工审核挂起状态")
            next_snap = deepcopy(cur_row.snapshot)
            reviews = dict(next_snap.get("resolvedReviews") or {})
            reviews[review_id] = {"decision": decision, "actorUserId": actor_user_id, "note": note, "overrides": overrides or {}}
            next_snap["resolvedReviews"] = reviews
            if decision == "approve":
                await cur.execute(
                    f"""
                    UPDATE runs
                    SET status = 'queued', review_id = NULL, revision = revision + 1,
                        snapshot_jsonb = %s::jsonb, updated_at = clock_timestamp()
                    WHERE run_id = %s
                    RETURNING {self._RUN_COLS}
                    """,
                    (json.dumps(next_snap, ensure_ascii=False), str(run_id)),
                )
                out = await cur.fetchone()
                assert out is not None
                row = self._run(out)
                await self._append_event_tx(cur, run_id, "run.review_approved", {"reviewId": review_id, "status": "queued"})
                await self._emit_transition_and_outbox_tx(cur, row)
            else:
                if cur_row.max_reserved_credits > 0 and cur_row.owner_user_id is not None:
                    await self._settle_credits_tx(
                        cur, cur_row.owner_user_id, run_id, cur_row.max_reserved_credits, cur_row.settled_credits, actor_user_id, f"审核驳回退款 {run_id}"
                    )
                await cur.execute(
                    f"""
                    UPDATE runs
                    SET status = 'cancelled', review_id = NULL, revision = revision + 1,
                        snapshot_jsonb = %s::jsonb, updated_at = clock_timestamp()
                    WHERE run_id = %s
                    RETURNING {self._RUN_COLS}
                    """,
                    (json.dumps(next_snap, ensure_ascii=False), str(run_id)),
                )
                out = await cur.fetchone()
                assert out is not None
                row = self._run(out)
                await self._append_event_tx(cur, run_id, "run.cancelled", {"reviewId": review_id, "status": "cancelled", "reason": "review_rejected"})
                await self._emit_transition_and_outbox_tx(cur, row)
        self._notifier.notify_run(row.run_id)
        if row.status == "queued":
            self._notifier.notify_queued()
        return row

    async def _settle_credits_tx(
        self,
        cur: Any,
        owner_user_id: str,
        run_id: UUID,
        max_reserved: int,
        charged: int,
        actor_user_id: str | None,
        note: str,
    ) -> None:
        idemp = f"run_settle:{run_id}"
        await cur.execute("SELECT 1 FROM credit_entries WHERE idempotency_key = %s", (idemp,))
        if await cur.fetchone() is not None:
            return
        refund = max(0, max_reserved - charged)
        await cur.execute("SELECT balance, revision FROM credit_accounts WHERE user_id = %s FOR UPDATE", (owner_user_id,))
        acc = await cur.fetchone()
        cur_bal = int(acc[0]) if acc is not None else 0
        cur_rev = int(acc[1]) if acc is not None else 0
        next_bal = cur_bal + refund
        if acc is not None:
            await cur.execute(
                "UPDATE credit_accounts SET balance = %s, revision = %s, updated_at = clock_timestamp() WHERE user_id = %s AND revision = %s",
                (next_bal, cur_rev + 1, owner_user_id, cur_rev),
            )
        else:
            await cur.execute(
                "INSERT INTO credit_accounts (user_id, balance, revision) VALUES (%s, %s, 1) ON CONFLICT (user_id) DO NOTHING",
                (owner_user_id, next_bal),
            )
        await cur.execute(
            """
            INSERT INTO credit_entries (entry_id, user_id, delta, balance_after, kind, ref_type, ref_id, idempotency_key, actor_user_id, note)
            VALUES (%s, %s, %s, %s, 'settle', 'run', %s, %s, %s, %s)
            ON CONFLICT (idempotency_key) DO NOTHING
            """,
            (str(uuid4()), owner_user_id, refund, next_bal, str(run_id), idemp, actor_user_id, note),
        )

    async def request_cancel(self, run_id: UUID, *, reason: str = "cancelled_by_user") -> StoredRun:
        async with self._db.write_tx() as cur:
            await cur.execute(f"SELECT {self._RUN_COLS} FROM runs WHERE run_id = %s FOR UPDATE", (str(run_id),))
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "RUN_NOT_FOUND", "运行不存在")
            cur_row = self._run(r)
            if cur_row.status in ("completed", "failed", "cancelled", "stale", "cancelling"):
                return cur_row
            if cur_row.status == "running":
                next_snap = {**deepcopy(cur_row.snapshot), "activeClaimToken": str(cur_row.claim_token), "cancelReason": reason}
                await cur.execute(
                    f"""
                    UPDATE runs
                    SET status = 'cancelling', claim_token = NULL, lease_until = NULL,
                        revision = revision + 1, snapshot_jsonb = %s::jsonb, updated_at = clock_timestamp()
                    WHERE run_id = %s
                    RETURNING {self._RUN_COLS}
                    """,
                    (json.dumps(next_snap, ensure_ascii=False), str(run_id)),
                )
                out = await cur.fetchone()
                assert out is not None
                row = self._run(out)
                await self._append_event_tx(cur, run_id, "run.cancelling", {"status": "cancelling", "reason": reason})
                await self._emit_transition_and_outbox_tx(cur, row)
            else:
                if cur_row.max_reserved_credits > 0 and cur_row.owner_user_id is not None:
                    await self._settle_credits_tx(
                        cur, cur_row.owner_user_id, run_id, cur_row.max_reserved_credits, 0, cur_row.owner_user_id, f"取消退款 {run_id}"
                    )
                await cur.execute(
                    f"""
                    UPDATE runs
                    SET status = 'cancelled', review_id = NULL, settled_credits = 0,
                        revision = revision + 1, updated_at = clock_timestamp()
                    WHERE run_id = %s
                    RETURNING {self._RUN_COLS}
                    """,
                    (str(run_id),),
                )
                out = await cur.fetchone()
                assert out is not None
                row = self._run(out)
                await self._append_event_tx(cur, run_id, "run.cancelled", {"status": "cancelled", "reason": reason})
                await self._emit_transition_and_outbox_tx(cur, row)
        self._notifier.notify_run(row.run_id)
        return row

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
    ) -> StoredRun:
        async with self._db.write_tx() as cur:
            await cur.execute(f"SELECT {self._RUN_COLS} FROM runs WHERE run_id = %s FOR UPDATE", (str(run_id),))
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "RUN_NOT_FOUND", "运行不存在")
            cur_row = self._run(r)
            await cur.execute(
                """
                SELECT 1 FROM runs WHERE run_id = %s
                  AND ((status = 'running' AND claim_token = %s AND lease_until > clock_timestamp())
                    OR (status = 'cancelling' AND snapshot_jsonb->>'activeClaimToken' = %s))
                """,
                (str(run_id), str(claim_token), str(claim_token)),
            )
            if await cur.fetchone() is None:
                raise ApiError(409, "RUN_LEASE_LOST", "运行租约已丢失或已转入其他状态")

            final_status: Literal["completed", "failed", "cancelled"] = "cancelled" if cur_row.status == "cancelling" else status
            charged = min(max(0, actual_charged_credits), cur_row.max_reserved_credits) if cur_row.max_reserved_credits > 0 else 0
            if cur_row.max_reserved_credits > 0 and cur_row.owner_user_id is not None:
                await self._settle_credits_tx(
                    cur, cur_row.owner_user_id, run_id, cur_row.max_reserved_credits, charged, cur_row.owner_user_id, f"结算运行 {run_id}"
                )
            clean_snap = deepcopy(run_snapshot)
            clean_snap.pop("activeClaimToken", None)
            if error_payload is not None:
                clean_snap["error"] = deepcopy(error_payload)
            await cur.execute(
                f"""
                UPDATE runs
                SET status = %s, claim_token = NULL, lease_until = NULL, output_count = %s,
                    settled_credits = %s, revision = revision + 1, snapshot_jsonb = %s::jsonb, updated_at = clock_timestamp()
                WHERE run_id = %s
                RETURNING {self._RUN_COLS}
                """,
                (final_status, max(0, output_count), charged, json.dumps(clean_snap, ensure_ascii=False), str(run_id)),
            )
            out = await cur.fetchone()
            assert out is not None
            row = self._run(out)
            evt_payload: dict[str, Any] = {"status": final_status, "settledCredits": charged}
            if error_payload is not None:
                evt_payload["error"] = deepcopy(error_payload)
            await self._append_event_tx(cur, run_id, f"run.{final_status}", evt_payload)
            await self._emit_transition_and_outbox_tx(cur, row)
        self._notifier.notify_run(row.run_id)
        return row

    async def list_events(self, run_id: UUID, *, after_sequence: int = -1, limit: int = 200) -> list[StoredRunEvent]:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """
                SELECT run_id, sequence, event_type, payload_jsonb, created_at
                FROM run_events
                WHERE run_id = %s AND sequence > %s
                ORDER BY sequence ASC LIMIT %s
                """,
                (str(run_id), after_sequence, limit),
            )
            return [StoredRunEvent(_uuid_or_none(r[0]), int(r[1]), r[2], _loads_obj(r[3]), _iso(r[4])) for r in await cur.fetchall()]  # type: ignore[arg-type]

    async def begin_external_submit(
        self, run_id: UUID, step_id: str, item_key: str, *, provider: str, payload: dict[str, Any] | None = None
    ) -> tuple[bool, ExternalReceiptRecord]:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                INSERT INTO external_task_receipts (run_id, step_id, item_key, provider, external_id, state, payload_jsonb)
                VALUES (%s, %s, %s, %s, NULL, 'submitting', %s::jsonb)
                ON CONFLICT (run_id, step_id, item_key) DO NOTHING
                RETURNING run_id, step_id, item_key, provider, external_id, state, payload_jsonb, updated_at
                """,
                (str(run_id), step_id, item_key, provider, json.dumps(payload or {}, ensure_ascii=False)),
            )
            r = await cur.fetchone()
            if r is not None:
                return True, ExternalReceiptRecord(_uuid_or_none(r[0]), r[1], r[2], r[3], r[4], ExternalReceiptState(r[5]), _loads_obj(r[6]), _iso(r[7]))  # type: ignore[arg-type]
            await cur.execute(
                """
                SELECT run_id, step_id, item_key, provider, external_id, state, payload_jsonb, updated_at
                FROM external_task_receipts WHERE run_id = %s AND step_id = %s AND item_key = %s
                """,
                (str(run_id), step_id, item_key),
            )
            ex = await cur.fetchone()
            assert ex is not None
            return False, ExternalReceiptRecord(_uuid_or_none(ex[0]), ex[1], ex[2], ex[3], ex[4], ExternalReceiptState(ex[5]), _loads_obj(ex[6]), _iso(ex[7]))  # type: ignore[arg-type]

    async def update_external_receipt(
        self,
        run_id: UUID,
        step_id: str,
        item_key: str,
        *,
        state: ExternalReceiptState,
        external_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> ExternalReceiptRecord:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                UPDATE external_task_receipts
                SET state = %s,
                    external_id = COALESCE(%s, external_id),
                    payload_jsonb = COALESCE(%s::jsonb, payload_jsonb),
                    updated_at = clock_timestamp()
                WHERE run_id = %s AND step_id = %s AND item_key = %s
                RETURNING run_id, step_id, item_key, provider, external_id, state, payload_jsonb, updated_at
                """,
                (
                    state.value,
                    external_id,
                    json.dumps(payload, ensure_ascii=False) if payload is not None else None,
                    str(run_id),
                    step_id,
                    item_key,
                ),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "RECEIPT_NOT_FOUND", "外部任务回执不存在")
            return ExternalReceiptRecord(_uuid_or_none(r[0]), r[1], r[2], r[3], r[4], ExternalReceiptState(r[5]), _loads_obj(r[6]), _iso(r[7]))  # type: ignore[arg-type]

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
    ) -> tuple[bool, StoredSubscription]:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                INSERT INTO run_subscriptions (subscription_id, owner_user_id, project_key, run_kind, run_id, statuses_jsonb, context_jsonb, revision, status)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, 1, 'active')
                ON CONFLICT (subscription_id) DO NOTHING
                RETURNING subscription_id, owner_user_id, project_key, run_kind, run_id, statuses_jsonb, context_jsonb, revision, status, created_at, updated_at
                """,
                (subscription_id, owner_user_id, project_key, run_kind, run_id, json.dumps(statuses), json.dumps(context, ensure_ascii=False)),
            )
            ins = await cur.fetchone()
            if ins is None:
                await cur.execute(
                    """
                    SELECT subscription_id, owner_user_id, project_key, run_kind, run_id, statuses_jsonb, context_jsonb, revision, status, created_at, updated_at
                    FROM run_subscriptions WHERE subscription_id = %s
                    """,
                    (subscription_id,),
                )
                ex = await cur.fetchone()
                assert ex is not None
                sub = self._sub(ex)
                if sub.owner_user_id != owner_user_id:
                    raise ApiError(404, "OBJECT_NOT_FOUND", "订阅不存在")
                return False, sub
            sub = self._sub(ins)
            # Same-tx backfill check if the target run already reached a subscribed status
            try:
                UUID(run_id)
                await cur.execute(f"SELECT {self._RUN_COLS} FROM runs WHERE run_id = %s AND project_key = %s", (run_id, project_key))
                rr = await cur.fetchone()
                if rr is not None:
                    run_row = self._run(rr)
                    if run_row.status in statuses:
                        await self._emit_transition_and_outbox_tx(cur, run_row)
            except ValueError:
                pass
            return True, sub

    async def get_subscription(self, subscription_id: str) -> StoredSubscription | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """
                SELECT subscription_id, owner_user_id, project_key, run_kind, run_id, statuses_jsonb, context_jsonb, revision, status, created_at, updated_at
                FROM run_subscriptions WHERE subscription_id = %s
                """,
                (subscription_id,),
            )
            r = await cur.fetchone()
            return self._sub(r) if r else None

    async def list_subscriptions(self, owner_user_id: str, *, limit: int = 20) -> list[StoredSubscription]:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """
                SELECT subscription_id, owner_user_id, project_key, run_kind, run_id, statuses_jsonb, context_jsonb, revision, status, created_at, updated_at
                FROM run_subscriptions WHERE owner_user_id = %s ORDER BY created_at DESC LIMIT %s
                """,
                (owner_user_id, limit),
            )
            return [self._sub(r) for r in await cur.fetchall()]

    async def cancel_subscription(self, subscription_id: str, *, owner_user_id: str, expected_revision: int) -> StoredSubscription:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                SELECT subscription_id, owner_user_id, project_key, run_kind, run_id, statuses_jsonb, context_jsonb, revision, status, created_at, updated_at
                FROM run_subscriptions WHERE subscription_id = %s FOR UPDATE
                """,
                (subscription_id,),
            )
            r = await cur.fetchone()
            if r is None or r[1] != owner_user_id:
                raise ApiError(404, "OBJECT_NOT_FOUND", "订阅不存在")
            cur_sub = self._sub(r)
            if cur_sub.revision != expected_revision:
                raise ApiError(409, "SUBSCRIPTION_REVISION_CONFLICT", "订阅版本冲突", details={"currentRevision": cur_sub.revision})
            await cur.execute(
                """
                UPDATE run_subscriptions SET status = 'cancelled', revision = revision + 1, updated_at = clock_timestamp()
                WHERE subscription_id = %s
                RETURNING subscription_id, owner_user_id, project_key, run_kind, run_id, statuses_jsonb, context_jsonb, revision, status, created_at, updated_at
                """,
                (subscription_id,),
            )
            out = await cur.fetchone()
            assert out is not None
            await cur.execute("UPDATE run_wake_outbox SET status = 'cancelled' WHERE subscription_id = %s AND status = 'pending'", (subscription_id,))
            return self._sub(out)

    async def claim_outbox(self, *, limit: int = 10, lease_seconds: int = 60) -> list[StoredWakeOutbox]:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                SELECT outbox_id FROM run_wake_outbox
                WHERE status = 'pending' AND next_at <= clock_timestamp()
                ORDER BY next_at ASC, created_at ASC
                LIMIT %s FOR UPDATE SKIP LOCKED
                """,
                (limit,),
            )
            ids = [r[0] for r in await cur.fetchall()]
            out: list[StoredWakeOutbox] = []
            for oid in ids:
                tok = uuid4()
                await cur.execute(
                    """
                    UPDATE run_wake_outbox
                    SET status = 'delivering', claim_token = %s, lease_expires_at = clock_timestamp() + (%s * interval '1 second')
                    WHERE outbox_id = %s AND status = 'pending'
                    RETURNING outbox_id, subscription_id, transition_identity, event_status, status, attempts, next_at, claim_token, lease_expires_at, created_at
                    """,
                    (str(tok), lease_seconds, oid),
                )
                row = await cur.fetchone()
                if row is not None:
                    out.append(self._outbox(row))
            return out

    async def record_outbox_attempt(
        self,
        outbox_id: str,
        claim_token: UUID,
        *,
        outcome: Literal["delivered", "retry", "dead"],
        next_at: datetime | None = None,
    ) -> StoredWakeOutbox:
        next_status = "delivered" if outcome == "delivered" else ("dead" if outcome == "dead" else "pending")
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                UPDATE run_wake_outbox
                SET status = %s, attempts = attempts + 1,
                    next_at = COALESCE(%s::timestamptz, next_at),
                    claim_token = NULL, lease_expires_at = NULL
                WHERE outbox_id = %s AND status = 'delivering' AND claim_token = %s
                RETURNING outbox_id, subscription_id, transition_identity, event_status, status, attempts, next_at, claim_token, lease_expires_at, created_at
                """,
                (next_status, _iso(next_at) if next_at else None, outbox_id, str(claim_token)),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(409, "OUTBOX_LEASE_LOST", "Outbox 租约已失效或不存在")
            return self._outbox(r)

    async def list_outbox_for_subscription(self, subscription_id: str) -> list[StoredWakeOutbox]:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """
                SELECT outbox_id, subscription_id, transition_identity, event_status, status, attempts, next_at, claim_token, lease_expires_at, created_at
                FROM run_wake_outbox WHERE subscription_id = %s ORDER BY created_at ASC
                """,
                (subscription_id,),
            )
            return [self._outbox(r) for r in await cur.fetchall()]
