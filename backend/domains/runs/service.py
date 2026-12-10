"""Run orchestration service wrapping PG lease queue, rerun planner, SSE delta wire, and wake subscriptions."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from copy import deepcopy
import json
from typing import Any
from uuid import UUID

from backend.core.errors import ApiError
from backend.core.pagination import decode_cursor, encode_cursor
from backend.core.security import Principal
from backend.engine.contracts import normalize_capability_id
from backend.engine.executor import WorkflowExecutor, diff_run_wire
from backend.engine.queue import ACTIVE_RUN_STATUSES, RunStore, StoredRun, StoredSubscription
from backend.engine.rerun import plan_rerun

from .models import (
    CancelRunRequest,
    CreateSubscriptionEnvelope,
    CreateSubscriptionRequest,
    ExecuteRerunRequest,
    RerunDecisionItem,
    RerunPlanRequest,
    RerunPlanResponse,
    ReviewDecisionRequest,
    RunDetailResponse,
    RunEventItem,
    RunEventListResponse,
    RunListResponse,
    RunSubscriptionResponse,
    SubmitRunRequest,
    SubscriptionListResponse,
)


def _parse_run_uuid(raw: str) -> UUID:
    try:
        val = UUID(raw)
    except ValueError as exc:
        raise ApiError(400, "INVALID_RUN_ID", "runId 必须为合法 UUID") from exc
    if str(val) != raw.lower():
        raise ApiError(400, "INVALID_RUN_ID", "runId 必须为标准小写连字符 UUID")
    return val


def _to_run_response(r: StoredRun) -> RunDetailResponse:
    return RunDetailResponse(
        runId=str(r.run_id),
        projectKey=r.project_key,
        sceneId=r.scene_id,
        sceneVersion=r.scene_version,
        ownerUserId=r.owner_user_id,
        packageRunId=r.package_run_id,
        resumedFromRunId=str(r.resumed_from_run_id) if r.resumed_from_run_id else None,
        rerunFromRunId=str(r.rerun_from_run_id) if r.rerun_from_run_id else None,
        status=r.status,
        reviewId=r.review_id,
        stepCount=r.step_count,
        outputCount=r.output_count,
        maxReservedCreditsUnits=r.max_reserved_credits,
        settledCreditsUnits=r.settled_credits,
        revision=r.revision,
        submission=deepcopy(r.submission),
        snapshot=deepcopy(r.snapshot),
        createdAt=r.created_at,
        updatedAt=r.updated_at,
    )


def _to_wire_shape(r: StoredRun) -> dict[str, Any]:
    step_states = r.snapshot.get("stepStates") if isinstance(r.snapshot.get("stepStates"), dict) else {}
    workflow = r.snapshot.get("workflow") if isinstance(r.snapshot.get("workflow"), dict) else {}
    wf_steps = workflow.get("steps") if isinstance(workflow.get("steps"), list) else []
    wire_steps: list[dict[str, Any]] = []
    for st in wf_steps:
        if not isinstance(st, dict) or not st.get("id"):
            continue
        sid = str(st["id"])
        st_state = step_states.get(sid) or {"stepId": sid, "status": "pending"}
        entry: dict[str, Any] = {
            "stepId": sid,
            "status": str(st_state.get("status") or "pending"),
        }
        if "outputs" in st_state:
            entry["outputs"] = deepcopy(st_state["outputs"])
        if "items" in st_state and isinstance(st_state["items"], list):
            entry["items"] = deepcopy(st_state["items"])
        wire_steps.append(entry)
    return {
        "runId": str(r.run_id),
        "status": r.status,
        "revision": r.revision,
        "outputCount": r.output_count,
        "settledCreditsUnits": r.settled_credits,
        "reviewId": r.review_id,
        "steps": wire_steps,
    }


def _to_sub_response(s: StoredSubscription) -> RunSubscriptionResponse:
    return RunSubscriptionResponse(
        subscriptionId=s.subscription_id,
        ownerUserId=s.owner_user_id,
        projectKey=s.project_key,
        runKind=s.run_kind,
        runId=s.run_id,
        statuses=list(s.statuses),
        context=deepcopy(s.context),
        revision=s.revision,
        status=s.status,
        createdAt=s.created_at,
        updatedAt=s.updated_at,
    )


def _validate_workflow_capabilities(workflow: dict[str, Any]) -> list[dict[str, Any]]:
    steps = workflow.get("steps")
    if steps is None:
        return []
    if not isinstance(steps, list):
        raise ApiError(400, "INVALID_WORKFLOW", "workflow.steps 必须为数组")
    for st in steps:
        if not isinstance(st, dict) or not st.get("id"):
            raise ApiError(400, "INVALID_WORKFLOW", "每个工作流步骤必须包含 id")
        raw_cap = st.get("capability") or st.get("kind")
        if isinstance(raw_cap, str) and raw_cap and raw_cap != "review":
            normalize_capability_id(raw_cap)
    return steps


class RunService:
    """High-level run submission, lifecycle control, rerun planning, SSE delta stream, and subscriptions."""

    def __init__(
        self,
        store: RunStore,
        *,
        executor: WorkflowExecutor | None = None,
        max_active_runs_per_user: int | None = 5,
    ) -> None:
        self._store = store
        self._executor = executor
        self._max_active_per_user = max_active_runs_per_user

    @staticmethod
    def _parse_limit(limit: int, *, max_val: int = 100) -> int:
        if limit < 1 or limit > max_val:
            raise ApiError(400, "INVALID_REQUEST", f"limit 必须位于 1 到 {max_val} 之间")
        return limit

    async def submit_run(
        self, req: SubmitRunRequest, *, owner_user_id: str | None, enforce_user_cap: bool
    ) -> RunDetailResponse:
        run_uuid = _parse_run_uuid(req.runId)
        steps = _validate_workflow_capabilities(req.workflow)
        row = await self._store.submit_run(
            run_id=run_uuid,
            project_key=req.projectKey.strip(),
            scene_id=req.sceneId.strip(),
            scene_version=req.sceneVersion,
            owner_user_id=owner_user_id,
            package_run_id=None,
            resumed_from_run_id=None,
            rerun_from_run_id=None,
            step_count=len(steps),
            max_reserved_credits=req.maxReservedCreditsUnits,
            submission={"inputValues": deepcopy(req.inputValues)},
            snapshot={"workflow": deepcopy(req.workflow), "stepStates": {}},
            max_active_runs_per_user=self._max_active_per_user if enforce_user_cap else None,
        )
        return _to_run_response(row)

    async def list_runs(
        self,
        *,
        project_key: str | None = None,
        owner_scope: str | None = None,
        status: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> RunListResponse:
        lim = self._parse_limit(limit)
        fhash = f"runs:{project_key or ''}:{owner_scope or ''}:{status or ''}"
        after_at: str | None = None
        after_id: UUID | None = None
        if cursor is not None:
            cur = decode_cursor(cursor, expected_filter_hash=fhash)
            after_at, after_id = str(cur["at"]), _parse_run_uuid(str(cur["id"]))
        rows = await self._store.list_runs(
            project_key=project_key,
            owner_user_id=owner_scope,
            status=status,
            limit=lim,
            after_created_at=after_at,
            after_run_id=after_id,
        )
        has_more = len(rows) > lim
        page = rows[:lim]
        next_cur = (
            encode_cursor({"at": page[-1].created_at, "id": str(page[-1].run_id)}, filter_hash=fhash)
            if has_more and page
            else None
        )
        return RunListResponse(items=[_to_run_response(r) for r in page], nextCursor=next_cur, hasMore=has_more)

    async def _require_owned_run(self, run_id_raw: str, *, owner_scope: str | None) -> StoredRun:
        run_uuid = _parse_run_uuid(run_id_raw)
        row = await self._store.get_run(run_uuid)
        if row is None or (owner_scope is not None and row.owner_user_id != owner_scope):
            raise ApiError(404, "OBJECT_NOT_FOUND", "运行不存在")
        return row

    async def get_run(self, run_id_raw: str, *, owner_scope: str | None = None) -> RunDetailResponse:
        return _to_run_response(await self._require_owned_run(run_id_raw, owner_scope=owner_scope))

    async def cancel_run(
        self, run_id_raw: str, req: CancelRunRequest, *, owner_scope: str | None = None
    ) -> RunDetailResponse:
        existing = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)
        updated = await self._store.request_cancel(existing.run_id, reason=req.reason.strip())
        if self._executor is not None:
            self._executor.signal_cancel(existing.run_id)
        return _to_run_response(updated)

    async def resolve_review(
        self,
        run_id_raw: str,
        req: ReviewDecisionRequest,
        *,
        actor_id: str | None,
        owner_scope: str | None = None,
    ) -> RunDetailResponse:
        decision: Literal["approve", "reject"]
        if req.decision is not None:
            decision = req.decision
        elif req.action == "approve":
            decision = "approve"
        elif req.action == "redo":
            decision = "reject"
        else:
            raise ApiError(400, "INVALID_REQUEST", "审核请求必须提供 decision 或 action")
        merged_overrides = deepcopy(req.overrides)
        if req.outputs is not None:
            merged_overrides["outputs"] = deepcopy(req.outputs)
        if req.stepChanges is not None:
            merged_overrides["stepChanges"] = deepcopy(req.stepChanges)
        existing = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)
        updated = await self._store.resolve_review(
            existing.run_id,
            review_id=req.reviewId.strip(),
            decision=decision,
            actor_user_id=actor_id,
            note=req.note,
            overrides=merged_overrides,
        )
        return _to_run_response(updated)

    async def preview_rerun(self, run_id_raw: str, req: RerunPlanRequest, *, owner_scope: str | None = None) -> RerunPlanResponse:
        src = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)
        wf = src.snapshot.get("workflow") if isinstance(src.snapshot.get("workflow"), dict) else {}
        step_states = src.snapshot.get("stepStates") if isinstance(src.snapshot.get("stepStates"), dict) else {}
        plan = plan_rerun(
            str(src.run_id),
            src.status,
            wf,
            step_states,
            target_step_ids=req.targetStepIds,
            replaced_outputs=req.replacedOutputs,
            changed_input_keys=set(req.changedInputKeys),
        )
        return RerunPlanResponse(
            sourceRunId=plan.sourceRunId,
            decisions=[
                RerunDecisionItem(stepId=d.stepId, action=d.action, reason=d.reason, billable=d.billable)
                for d in plan.decisions
            ],
            reusedStepIds=plan.reusedStepIds,
            rerunStepIds=plan.rerunStepIds,
            estimatedBillableStepCount=plan.estimatedBillableStepCount,
        )

    async def execute_rerun(
        self,
        run_id_raw: str,
        req: ExecuteRerunRequest,
        *,
        owner_user_id: str | None,
        owner_scope: str | None = None,
    ) -> RunDetailResponse:
        src = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)
        new_uuid = _parse_run_uuid(req.runId)
        wf = src.snapshot.get("workflow") if isinstance(src.snapshot.get("workflow"), dict) else {}
        src_steps = src.snapshot.get("stepStates") if isinstance(src.snapshot.get("stepStates"), dict) else {}
        src_inputs = deepcopy(src.submission.get("inputValues") or {})
        next_inputs = deepcopy(req.inputValues) if req.inputValues is not None else src_inputs
        changed_inputs = {k for k in (set(src_inputs.keys()) | set(next_inputs.keys())) if src_inputs.get(k) != next_inputs.get(k)}

        plan = plan_rerun(
            str(src.run_id),
            src.status,
            wf,
            src_steps,
            target_step_ids=req.targetStepIds,
            replaced_outputs=req.replacedOutputs,
            changed_input_keys=changed_inputs,
        )
        new_step_states: dict[str, Any] = {}
        for d in plan.decisions:
            if d.action == "reuse" and d.stepId in src_steps:
                new_step_states[d.stepId] = {**deepcopy(src_steps[d.stepId]), "reused": True}
            elif d.action == "replace":
                new_step_states[d.stepId] = {
                    "stepId": d.stepId,
                    "status": "completed",
                    "outputs": deepcopy(req.replacedOutputs[d.stepId]),
                    "replaced": True,
                }
        steps = wf.get("steps") if isinstance(wf.get("steps"), list) else []
        created = await self._store.submit_run(
            run_id=new_uuid,
            project_key=src.project_key,
            scene_id=src.scene_id,
            scene_version=src.scene_version,
            owner_user_id=owner_user_id or src.owner_user_id,
            package_run_id=src.package_run_id,
            resumed_from_run_id=None,
            rerun_from_run_id=src.run_id,
            step_count=len(steps),
            max_reserved_credits=req.maxReservedCreditsUnits,
            submission={"inputValues": next_inputs},
            snapshot={
                "workflow": deepcopy(wf),
                "stepStates": new_step_states,
                "reusedStepIds": list(plan.reusedStepIds),
            },
            max_active_runs_per_user=self._max_active_per_user if owner_scope is not None else None,
        )
        return _to_run_response(created)

    async def list_events(self, run_id_raw: str, *, owner_scope: str | None = None, after_sequence: int = -1, limit: int = 200) -> RunEventListResponse:
        existing = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)
        lim = self._parse_limit(limit, max_val=500)
        evts = await self._store.list_events(existing.run_id, after_sequence=after_sequence, limit=lim)
        return RunEventListResponse(
            runId=str(existing.run_id),
            events=[RunEventItem(sequence=e.sequence, eventType=e.event_type, payload=e.payload, createdAt=e.created_at) for e in evts],
        )

    async def stream_run_sse(
        self, run_id_raw: str, *, owner_scope: str | None = None, poll_interval_seconds: float = 0.05
    ) -> AsyncIterator[bytes]:
        initial = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)
        prev_wire = _to_wire_shape(initial)
        yield f"event: snapshot\ndata: {json.dumps(prev_wire, ensure_ascii=False)}\n\n".encode("utf-8")

        if initial.status not in ACTIVE_RUN_STATUSES or initial.status == "waiting":
            yield f"event: done\ndata: {json.dumps({'status': initial.status, 'revision': initial.revision})}\n\n".encode("utf-8")
            return

        last_rev = initial.revision
        while True:
            await asyncio.sleep(poll_interval_seconds)
            cur = await self._store.get_run(initial.run_id)
            if cur is None:
                yield f"event: done\ndata: {json.dumps({'status': 'missing'})}\n\n".encode("utf-8")
                return
            if cur.revision != last_rev:
                next_wire = _to_wire_shape(cur)
                ops = diff_run_wire(prev_wire, next_wire)
                if ops:
                    yield f"event: delta\ndata: {json.dumps({'revision': cur.revision, 'ops': ops}, ensure_ascii=False)}\n\n".encode("utf-8")
                prev_wire = next_wire
                last_rev = cur.revision
            if cur.status not in ACTIVE_RUN_STATUSES or cur.status == "waiting":
                yield f"event: done\ndata: {json.dumps({'status': cur.status, 'revision': cur.revision})}\n\n".encode("utf-8")
                return

    async def create_subscription(self, req: CreateSubscriptionRequest, *, principal: Principal) -> CreateSubscriptionEnvelope:
        created, sub = await self._store.create_subscription(
            subscription_id=req.subscriptionId.strip(),
            owner_user_id=principal.user_id,
            project_key=req.projectKey.strip(),
            run_kind=req.runKind.strip(),
            run_id=req.runId.strip(),
            statuses=list(req.statuses),
            context=req.context,
        )
        return CreateSubscriptionEnvelope(created=created, subscription=_to_sub_response(sub))

    async def list_subscriptions(self, *, owner_user_id: str, limit: int = 20) -> SubscriptionListResponse:
        lim = self._parse_limit(limit)
        subs = await self._store.list_subscriptions(owner_user_id, limit=lim)
        return SubscriptionListResponse(items=[_to_sub_response(s) for s in subs])

    async def cancel_subscription(self, subscription_id: str, *, owner_user_id: str, revision: int) -> RunSubscriptionResponse:
        if revision < 1:
            raise ApiError(400, "INVALID_REQUEST", "revision 必须为正整数")
        sub = await self._store.cancel_subscription(subscription_id, owner_user_id=owner_user_id, expected_revision=revision)
        return _to_sub_response(sub)
