"""In-memory transactional run queue, credit balance, and wake outbox for isolated testing."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import UUID, uuid4

from backend.core.errors import ApiError
from backend.domains.credits.units import from_units
from backend.core.security import EpisodeChildAdmission
from backend.domains.auth.service import card_code_id_from_owner

from .contracts import ExternalReceiptRecord, ExternalReceiptState
from .queue_models import ACTIVE_RUN_STATUSES, RunStatus, RunSubmissionUnconfirmed, StoredRun, StoredRunEvent, StoredSubscription, StoredWakeOutbox, _RunNotifier, _iso, _uuid_or_none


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


