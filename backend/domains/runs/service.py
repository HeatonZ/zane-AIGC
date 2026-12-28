"""Run orchestration service wrapping PG lease queue, rerun planner, SSE delta wire, and wake subscriptions."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

from backend.contracts.registry import OperationResult
from backend.core.error_text import sanitize_package_error_text
from backend.core.errors import ApiError
from backend.core.logging import bind_context, log
from backend.core.media import serve_media_file
from backend.core.mime import detect_media_mime_type
from backend.core.pagination import decode_cursor, encode_cursor
from backend.core.security import EpisodeChildAdmission, Principal, resolve_contained_path
from backend.engine.contracts import step_capability_id
from backend.engine.executor import WorkflowExecutor, _resolve_ref, diff_run_wire
from backend.engine.queue import ACTIVE_RUN_STATUSES, RunStore, RunSubmissionUnconfirmed, StoredRun, StoredSubscription
from backend.engine.rerun import plan_rerun
from backend.engine.scene_expand import expand_workflow_scenes
from backend.hotupdate.cancel import CancelRegistry

from .asset_media import (
    AssetMediaReader,
    MAX_CROSS_RUN_IMAGE_BYTES,
    contains_asset_references,
    contains_inline_or_cross_run_media,
    materialize_asset_references,
)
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


def _iter_snapshot_output_entries(snap: dict[str, Any]) -> list[tuple[str, Any]]:
    raw = snap.get("outputs")
    if isinstance(raw, list):
        return [
            (str(entry.get("key")), entry.get("value"))
            for entry in raw
            if isinstance(entry, dict) and entry.get("key") is not None
        ]
    if isinstance(raw, dict):
        return [(str(key), value) for key, value in raw.items()]
    return []


def _extract_run_steps(snap: dict[str, Any]) -> list[dict[str, Any]]:
    raw_steps = snap.get("steps")
    if isinstance(raw_steps, list):
        return deepcopy(raw_steps)
    step_states = snap.get("stepStates") if isinstance(snap.get("stepStates"), dict) else {}
    workflow = snap.get("workflow") if isinstance(snap.get("workflow"), dict) else {}
    wf_steps = workflow.get("steps") if isinstance(workflow.get("steps"), list) else []
    synthesized: list[dict[str, Any]] = []
    for st in wf_steps:
        if not isinstance(st, dict) or not st.get("id"):
            continue
        sid = str(st["id"])
        st_state = step_states.get(sid) if isinstance(step_states.get(sid), dict) else {}
        synthesized.append(
            {
                "stepId": sid,
                "name": str(st.get("name") or sid),
                "status": str(st_state.get("status") or "pending"),
                **{key: st_state[key] for key in ("startedAt", "finishedAt", "durationMs") if key in st_state},
                **({} if "outputs" not in st_state else {"outputs": deepcopy(st_state["outputs"])}),
                **({} if not isinstance(st_state.get("items"), list) else {"items": deepcopy(st_state["items"])}),
            }
        )
    return synthesized


def _run_error_message(value: Any) -> str | None:
    message = value.get("message") if isinstance(value, dict) else value
    if not isinstance(message, str):
        return None
    cleaned, _ = sanitize_package_error_text(message)
    return cleaned


def _apply_input_defaults(workflow: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """Freeze declared defaults at submission without replacing explicit values.

    Also canonicalizes unique prefix shorthands for select fields (e.g. "9:16" ->
    "9:16 (Portrait Widescreen)") so callers do not have to pass verbose labels.
    """
    inputs = deepcopy(values)
    fields = workflow.get("inputs")
    if not isinstance(fields, list):
        return inputs
    for field in fields:
        if not isinstance(field, dict):
            continue
        key = field.get("key")
        if not (isinstance(key, str) and key.strip()):
            continue
        if key not in inputs and "defaultValue" in field:
            inputs[key] = deepcopy(field["defaultValue"])
        elif key in inputs and field.get("type") == "select" and isinstance(inputs[key], str):
            raw_val = inputs[key].strip()
            options = field.get("options")
            if isinstance(options, list) and raw_val and raw_val not in options:
                matches = [
                    opt for opt in options
                    if isinstance(opt, str) and (opt.startswith(raw_val + " ") or opt.startswith(raw_val + "("))
                ]
                if len(matches) == 1:
                    inputs[key] = matches[0]
    return inputs


def _to_run_response(r: StoredRun) -> RunDetailResponse:
    snap = r.snapshot if isinstance(r.snapshot, dict) else {}
    sub = r.submission if isinstance(r.submission, dict) else {}
    wf = snap.get("workflow") if isinstance(snap.get("workflow"), dict) else None
    wf_name = str(
        snap.get("workflowName")
        or (wf.get("name") if isinstance(wf, dict) else None)
        or r.scene_id
    )
    run_title = snap.get("runTitle") if isinstance(snap.get("runTitle"), str) else sub.get("runTitle")
    artifacts = (
        deepcopy(snap["artifacts"])
        if isinstance(snap.get("artifacts"), dict)
        else (
            deepcopy(sub["artifacts"])
            if isinstance(sub.get("artifacts"), dict)
            else {"directory": "", "inputs": "", "workflow": "", "runtime": "", "output": ""}
        )
    )
    inputs = (
        deepcopy(snap["inputValues"])
        if isinstance(snap.get("inputValues"), dict)
        else (deepcopy(sub["inputValues"]) if isinstance(sub.get("inputValues"), dict) else {})
    )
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
        submission=deepcopy(sub),
        snapshot=deepcopy(snap),
        createdAt=r.created_at,
        updatedAt=r.updated_at,
        workflowName=wf_name,
        runTitle=run_title if isinstance(run_title, str) else None,
        startedAt=str(snap.get("startedAt") or r.created_at),
        finishedAt=str(snap["finishedAt"]) if isinstance(snap.get("finishedAt"), str) else None,
        durationMs=int(snap["durationMs"]) if isinstance(snap.get("durationMs"), (int, float)) else None,
        error=_run_error_message(snap.get("error")),
        steps=_extract_run_steps(snap),
        outputs=[
            {"key": key, "value": deepcopy(value)}
            for key, value in _iter_snapshot_output_entries(snap)
        ],
        inputValues=inputs,
        workflow=deepcopy(wf),
        artifacts=artifacts,
        submitter=deepcopy(snap["submitter"]) if isinstance(snap.get("submitter"), dict) else None,
        pendingReview=deepcopy(snap["pendingReview"]) if isinstance(snap.get("pendingReview"), dict) else None,
        reviewHistory=deepcopy(snap["reviewHistory"]) if isinstance(snap.get("reviewHistory"), list) else [],
        feedbackHistory=deepcopy(snap["feedbackHistory"]) if isinstance(snap.get("feedbackHistory"), list) else [],
        items=deepcopy(snap["items"]) if isinstance(snap.get("items"), list) else None,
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
            **{key: st_state[key] for key in ("startedAt", "finishedAt", "durationMs") if key in st_state},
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
        # Resolver validates the capability ID; None marks a non-provider step.
        step_capability_id(st)
    return steps


def _workflow_min_reserve_units(workflow: dict[str, Any], inputs: dict[str, Any], requested: int) -> int:
    """Server-side minimum credit reserve derived from step unitCredits.

    A client cannot make a priced run free by sending maxReservedCreditsUnits=0
    while embedding positive unitCredits in the workflow document. ``for_each``
    steps charge per completed item, so their count is resolved with the exact
    same ``_resolve_ref`` semantics the executor uses (flat input keys, trimmed
    ref); priced for_each steps whose count cannot be known at submission time
    (``step.*`` references) are rejected fail-closed rather than under-reserved.
    """
    requested_units = max(0, int(requested or 0))
    steps = workflow.get("steps") if isinstance(workflow, dict) else None
    if not isinstance(steps, list):
        return requested_units
    required = 0
    for step in steps:
        if not isinstance(step, dict):
            continue
        raw = step.get("unitCredits")
        if isinstance(raw, bool):
            continue
        try:
            units = int(raw or 0)
        except (TypeError, ValueError):
            continue
        if units <= 0:
            continue
        execution = step.get("execution") if isinstance(step.get("execution"), dict) else {}
        if execution.get("mode") == "for_each":
            source = execution.get("sourceRef")
            if isinstance(source, str) and source.strip().startswith("step."):
                raise ApiError(
                    400,
                    "INVALID_WORKFLOW",
                    "计费 for_each 步骤必须引用输入列表，无法在提交时确定预扣项目数",
                )
            raw_items = _resolve_ref(source, inputs, {}, None, None)
            item_count = len(raw_items) if isinstance(raw_items, list) else 0
            required += units * item_count
        else:
            required += units
    return max(requested_units, required)


class RunService:
    """High-level run submission, lifecycle control, rerun planning, SSE delta stream, and subscriptions."""

    def __init__(
        self,
        store: RunStore,
        *,
        executor: WorkflowExecutor | None = None,
        max_active_runs_per_user: int | None = 5,
        settings_repo: Any | None = None,
        cancel_registry: CancelRegistry | None = None,
        data_dir: Path | None = None,
        asset_service: AssetMediaReader | None = None,
        scene_service: Any | None = None,
        admission_gate: Any | None = None,
    ) -> None:
        self._store = store
        self._executor = executor
        self._max_active_per_user = max_active_runs_per_user
        self._settings = settings_repo
        self._cancel_registry = cancel_registry
        self._data_dir = data_dir
        self._asset_service = asset_service
        self._scene_service = scene_service
        self._admission_gate = admission_gate

    async def _configured_project_directory(self) -> str:
        if self._settings is None:
            return ""
        saved = await self._settings.get("connections")
        if saved is not None and isinstance(saved.value, dict):
            return str(saved.value.get("projectDirectory") or "")
        return ""

    @staticmethod
    def _parse_limit(limit: int, *, max_val: int = 100) -> int:
        if limit < 1 or limit > max_val:
            raise ApiError(400, "INVALID_REQUEST", f"limit 必须位于 1 到 {max_val} 之间")
        return limit

    async def submit_run(
        self, req: SubmitRunRequest, *, owner_user_id: str | None, enforce_user_cap: bool,
        principal: Principal | None = None,
        package_run_id: str | None = None,
        episode_admission: EpisodeChildAdmission | None = None,
        release_parent_permit: object | None = None,
    ) -> RunDetailResponse:
        if release_parent_permit is not None and self._admission_gate is None:
            raise ApiError(503, "ADMISSION_STATE_UNAVAILABLE", "缺少子任务的准入配置")
        preparation = (
            self._admission_gate.preparation(
                parent=release_parent_permit, run_id=package_run_id, owner_id=owner_user_id,
            ) if self._admission_gate is not None else nullcontext()
        )
        async with preparation:
            return await self._submit_run(
                req, owner_user_id=owner_user_id, enforce_user_cap=enforce_user_cap, principal=principal,
                package_run_id=package_run_id, episode_admission=episode_admission,
                release_parent_permit=release_parent_permit,
            )

    async def _submit_run(
        self, req: SubmitRunRequest, *, owner_user_id: str | None, enforce_user_cap: bool,
        principal: Principal | None,
        package_run_id: str | None,
        episode_admission: EpisodeChildAdmission | None,
        release_parent_permit: object | None,
    ) -> RunDetailResponse:
        run_uuid = _parse_run_uuid(req.runId) if req.runId.strip() else uuid4()
        resumed_uuid = _parse_run_uuid(req.resumeFromRunId) if req.resumeFromRunId else None
        scene_id = req.sceneId.strip() or str(req.workflow.get("sceneId") or "default").strip() or "default"
        raw_workflow_doc = req.workflow if isinstance(req.workflow, dict) else {}
        has_kind_scene = any(
            isinstance(s, dict) and s.get("kind") == "scene"
            for s in (raw_workflow_doc.get("steps") or [])
        )
        if self._scene_service is not None or has_kind_scene:
            workflow_doc = await expand_workflow_scenes(
                raw_workflow_doc,
                scene_service=self._scene_service,
                parent_scene_id=scene_id,
            )
        else:
            workflow_doc = raw_workflow_doc
        steps = _validate_workflow_capabilities(workflow_doc)
        submission_values = _apply_input_defaults(workflow_doc, req.inputValues)
        reserve_units = _workflow_min_reserve_units(workflow_doc, submission_values, req.maxReservedCreditsUnits)
        if getattr(principal, "role", None) == "admin":
            reserve_units = 0
        materialized_paths: tuple[Path, ...] = ()
        materialized_paths: tuple[Path, ...] = ()
        materialized_dirs: tuple[Path, ...] = ()
        has_asset_refs = contains_asset_references(submission_values, workflow_doc)
        has_inline_or_cross_run = contains_inline_or_cross_run_media(
            submission_values, workflow_doc, current_run_id=run_uuid
        )
        if has_asset_refs or has_inline_or_cross_run:
            existing = await self._store.get_run(run_uuid) if req.runId.strip() else None
            if existing is None:
                if has_asset_refs:
                    if self._asset_service is None:
                        raise ApiError(503, "ASSET_SERVICE_UNAVAILABLE", "素材服务未配置，无法解析参考图")
                    if principal is None:
                        raise ApiError(403, "ASSET_ACCESS_DENIED", "缺少提交用户身份，无法读取素材")
                if self._data_dir is None:
                    raise ApiError(503, "ARTIFACTS_UNAVAILABLE", "运行归档目录未配置")
                read_owner_scope = (
                    None
                    if getattr(principal, "role", None) == "admin"
                    else owner_user_id
                )
                materialized = await materialize_asset_references(
                    submission_values,
                    workflow=workflow_doc,
                    reader=self._asset_service,
                    principal=principal,
                    run_id=run_uuid,
                    data_dir=self._data_dir,
                    **(
                        {
                            "run_reader": lambda src_run_id, filename: self._read_cross_run_image_bytes(
                                src_run_id, filename, owner_scope=read_owner_scope
                            )
                        }
                        if has_inline_or_cross_run
                        else {}
                    ),
                )
                submission_values = materialized.input_values
                materialized_paths = materialized.created_paths
                materialized_dirs = materialized.created_dirs
        submission: dict[str, Any] = {"inputValues": submission_values}
        if req.runTitle:
            submission["runTitle"] = req.runTitle
        snapshot: dict[str, Any] = {"workflow": deepcopy(workflow_doc), "stepStates": {}}
        if req.runTitle:
            snapshot["runTitle"] = req.runTitle
        try:
            if episode_admission is not None:
                await episode_admission.verify(owner_user_id, package_run_id)
            row = await self._store.submit_run(
                run_id=run_uuid,
                project_key=req.projectKey.strip(),
                scene_id=scene_id,
                scene_version=req.sceneVersion,
                owner_user_id=owner_user_id,
                package_run_id=package_run_id,
                resumed_from_run_id=resumed_uuid,
                rerun_from_run_id=None,
                step_count=len(steps),
                max_reserved_credits=reserve_units,
                submission=submission,
                snapshot=snapshot,
                max_active_runs_per_user=self._max_active_per_user if enforce_user_cap else None,
                **({"episode_admission": episode_admission} if episode_admission is not None else {}),
                **({"release_parent_permit": release_parent_permit} if release_parent_permit is not None else {}),
            )
        except RunSubmissionUnconfirmed:
            # The committed run may already reference these exact materialized files.
            raise
        except Exception:
            for path in materialized_paths:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            for directory in reversed(materialized_dirs):
                try:
                    directory.rmdir()
                except OSError:
                    pass
            raise
        log(
            "info",
            "run.submitted",
            runId=str(row.run_id),
            sceneId=row.scene_id,
            stepCount=row.step_count,
            resumedFromRunId=str(resumed_uuid) if resumed_uuid else None,
            maxReservedCredits=row.max_reserved_credits,
        )
        return _to_run_response(row)

    async def list_runs(
        self,
        *,
        project_key: str | None = None,
        owner_scope: str | None = None,
        status: str | None = None,
        scene_id: str | None = None,
        package_run_id: str | None = None,
        query: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> RunListResponse:
        lim = self._parse_limit(limit)
        fhash = f"runs:{project_key or ''}:{owner_scope or ''}:{status or ''}:{scene_id or ''}:{package_run_id or ''}:{query or ''}"
        after_at: str | None = None
        after_id: UUID | None = None
        if cursor is not None:
            cur = decode_cursor(cursor, expected_filter_hash=fhash)
            after_at, after_id = str(cur["at"]), _parse_run_uuid(str(cur["id"]))
        rows = await self._store.list_runs(
            project_key=project_key,
            owner_user_id=owner_scope,
            status=status,
            scene_id=scene_id,
            package_run_id=package_run_id,
            query=query,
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
        proj_dir = await self._configured_project_directory()
        if not proj_dir and page and page[0].project_key != "default":
            proj_dir = page[0].project_key
        rendered = [_to_run_response(r) for r in page]
        return RunListResponse(
            items=rendered,
            runs=rendered,
            projectDirectory=proj_dir,
            nextCursor=next_cur,
            hasMore=has_more,
        )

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
        log(
            "warn",
            "run.cancel_requested",
            runId=str(existing.run_id),
            status=str(updated.status),
            reasonPresent=bool(req.reason.strip()),
        )
        if self._cancel_registry is not None:
            self._cancel_registry.signal(existing.run_id)
        elif self._executor is not None:
            # Non-host mode fallback: local executor owns its own cancel events.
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
        log(
            "info",
            "run.review_resolved",
            runId=str(existing.run_id),
            reviewId=req.reviewId.strip(),
            decision=decision,
            status=str(updated.status),
            actorId=actor_id,
        )
        return _to_run_response(updated)

    @staticmethod
    def _apply_step_overrides(req: RerunPlanRequest, wf: dict[str, Any]) -> None:
        allowed = {"promptTemplate", "capabilityConfig", "inputs", "comfyui"}
        if not isinstance(req.changes, dict):
            return
        for raw in req.changes.get("stepOverrides") or []:
            if not isinstance(raw, dict) or not raw.get("stepId"):
                continue
            sid = str(raw["stepId"])
            for step in wf.get("steps") or []:
                if isinstance(step, dict) and str(step.get("id")) == sid:
                    for key in allowed:
                        if key in raw:
                            step[key] = deepcopy(raw[key])
                    break

    @staticmethod
    def _unpack_rerun_request(req: RerunPlanRequest, src_inputs: dict[str, Any]) -> tuple[list[str], dict[str, dict[str, Any]], set[str]]:
        target_ids = list(req.targetStepIds)
        replaced = deepcopy(req.replacedOutputs)
        changed = set(req.changedInputKeys)
        if isinstance(req.changes, dict):
            ch = req.changes
            for rs in ch.get("rerunSteps") or []:
                if isinstance(rs, dict) and rs.get("stepId"):
                    sid = str(rs["stepId"])
                    if sid not in target_ids:
                        target_ids.append(sid)
            for so in ch.get("stepOverrides") or []:
                if isinstance(so, dict) and so.get("stepId"):
                    sid = str(so["stepId"])
                    if sid not in target_ids:
                        target_ids.append(sid)
            for oe in ch.get("outputOverrides") or []:
                if isinstance(oe, dict) and oe.get("stepId") and isinstance(oe.get("outputs"), dict):
                    replaced[str(oe["stepId"])] = deepcopy(oe["outputs"])
            in_ov = ch.get("inputOverrides")
            if isinstance(in_ov, dict):
                for k, v in in_ov.items():
                    if src_inputs.get(k) != v:
                        changed.add(str(k))
        return target_ids, replaced, changed

    async def preview_rerun(self, run_id_raw: str, req: RerunPlanRequest, *, owner_scope: str | None = None) -> RerunPlanResponse:
        src = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)
        wf = src.snapshot.get("workflow") if isinstance(src.snapshot.get("workflow"), dict) else {}
        step_states = src.snapshot.get("stepStates") if isinstance(src.snapshot.get("stepStates"), dict) else {}
        src_inputs = deepcopy(src.submission.get("inputValues") or {})
        target_ids, replaced, changed_inputs = self._unpack_rerun_request(req, src_inputs)
        self._apply_step_overrides(req, wf)
        plan = plan_rerun(
            str(src.run_id),
            src.status,
            wf,
            step_states,
            target_step_ids=target_ids,
            replaced_outputs=replaced,
            changed_input_keys=changed_inputs,
        )
        wf_steps = {
            str(st["id"]): str(st.get("name") or st["id"])
            for st in (wf.get("steps") or [])
            if isinstance(st, dict) and st.get("id")
        }
        return RerunPlanResponse(
            sourceRunId=plan.sourceRunId,
            decisions=[
                RerunDecisionItem(stepId=d.stepId, action=d.action, reason=d.reason, billable=d.billable)
                for d in plan.decisions
            ],
            reusedStepIds=plan.reusedStepIds,
            rerunStepIds=plan.rerunStepIds,
            estimatedBillableStepCount=plan.estimatedBillableStepCount,
            steps=[
                {
                    "stepId": d.stepId,
                    "name": wf_steps.get(d.stepId, d.stepId),
                    "action": d.action,
                    "reason": d.reason,
                }
                for d in plan.decisions
            ],
            changedInputKeys=sorted(changed_inputs),
        )

    async def execute_rerun(
        self,
        run_id_raw: str,
        req: ExecuteRerunRequest,
        *,
        owner_user_id: str | None,
        owner_scope: str | None = None,
        principal: Principal | None = None,
    ) -> RunDetailResponse:
        # A rerun may carry the old package_run_id for lineage. It is still a new top-level admission.
        preparation = self._admission_gate.preparation() if self._admission_gate is not None else nullcontext()
        async with preparation:
            return await self._execute_rerun(
                run_id_raw, req, owner_user_id=owner_user_id, owner_scope=owner_scope, principal=principal,
            )

    async def _execute_rerun(
        self, run_id_raw: str, req: ExecuteRerunRequest, *,
        owner_user_id: str | None, owner_scope: str | None, principal: Principal | None,
    ) -> RunDetailResponse:
        src = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)
        new_uuid = _parse_run_uuid(req.runId) if req.runId.strip() else uuid4()
        wf = src.snapshot.get("workflow") if isinstance(src.snapshot.get("workflow"), dict) else {}
        src_steps = src.snapshot.get("stepStates") if isinstance(src.snapshot.get("stepStates"), dict) else {}
        src_inputs = deepcopy(src.submission.get("inputValues") or {})
        target_ids, replaced, req_changed = self._unpack_rerun_request(req, src_inputs)
        self._apply_step_overrides(req, wf)
        next_inputs = deepcopy(req.inputValues) if req.inputValues is not None else deepcopy(src_inputs)
        if isinstance(req.changes, dict) and isinstance(req.changes.get("inputOverrides"), dict):
            next_inputs.update(deepcopy(req.changes["inputOverrides"]))
        changed_inputs = req_changed | {
            k for k in (set(src_inputs.keys()) | set(next_inputs.keys())) if src_inputs.get(k) != next_inputs.get(k)
        }

        plan = plan_rerun(
            str(src.run_id),
            src.status,
            wf,
            src_steps,
            target_step_ids=target_ids,
            replaced_outputs=replaced,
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
                    "outputs": deepcopy(replaced.get(d.stepId, {})),
                    "replaced": True,
                }
        rerun_materialized_paths: tuple[Path, ...] = ()
        rerun_materialized_dirs: tuple[Path, ...] = ()
        has_rerun_asset_refs = contains_asset_references(next_inputs, wf)
        has_rerun_inline_or_cross_run = contains_inline_or_cross_run_media(
            next_inputs, wf, current_run_id=new_uuid
        )
        if has_rerun_asset_refs or has_rerun_inline_or_cross_run:
            existing_rerun = await self._store.get_run(new_uuid) if req.runId.strip() else None
            if existing_rerun is None:
                if has_rerun_asset_refs:
                    if self._asset_service is None:
                        raise ApiError(503, "ASSET_SERVICE_UNAVAILABLE", "素材服务未配置，无法解析参考图")
                    if principal is None:
                        raise ApiError(403, "ASSET_ACCESS_DENIED", "缺少提交用户身份，无法读取素材")
                if self._data_dir is None:
                    raise ApiError(503, "ARTIFACTS_UNAVAILABLE", "运行归档目录未配置")
                rerun_read_scope = (
                    None
                    if getattr(principal, "role", None) == "admin"
                    else owner_scope
                )
                rerun_materialized = await materialize_asset_references(
                    next_inputs,
                    workflow=wf,
                    reader=self._asset_service,
                    principal=principal,
                    run_id=new_uuid,
                    data_dir=self._data_dir,
                    **(
                        {
                            "run_reader": lambda src_run_id, filename: self._read_cross_run_image_bytes(
                                src_run_id, filename, owner_scope=rerun_read_scope
                            )
                        }
                        if has_rerun_inline_or_cross_run
                        else {}
                    ),
                )
                next_inputs = rerun_materialized.input_values
                rerun_materialized_paths = rerun_materialized.created_paths
                rerun_materialized_dirs = rerun_materialized.created_dirs
        steps = wf.get("steps") if isinstance(wf.get("steps"), list) else []
        sub_doc: dict[str, Any] = {"inputValues": next_inputs}
        snap_doc: dict[str, Any] = {
            "workflow": deepcopy(wf),
            "stepStates": new_step_states,
            "reusedStepIds": list(plan.reusedStepIds),
        }
        if req.runTitle:
            sub_doc["runTitle"] = req.runTitle
            snap_doc["runTitle"] = req.runTitle
        rerun_reserve_units = _workflow_min_reserve_units(wf, next_inputs, req.maxReservedCreditsUnits)
        if getattr(principal, "role", None) == "admin":
            rerun_reserve_units = 0
        try:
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
                max_reserved_credits=rerun_reserve_units,
                submission=sub_doc,
                snapshot=snap_doc,
                max_active_runs_per_user=self._max_active_per_user if owner_scope is not None else None,
            )
        except RunSubmissionUnconfirmed:
            raise
        except Exception:
            for path in rerun_materialized_paths:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            for directory in reversed(rerun_materialized_dirs):
                try:
                    directory.rmdir()
                except OSError:
                    pass
            raise
            log(
                "info",
                "run.rerun_submitted",
                sourceRunId=str(src.run_id),
                reusedStepCount=len(plan.reusedStepIds),
                stepCount=len(steps),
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

    def subscribe_run(self, run_id: UUID | str) -> Any | None:
        subscribe = getattr(self._store, "subscribe_run", None)
        if not callable(subscribe):
            return None
        uid = run_id if isinstance(run_id, UUID) else UUID(str(run_id))
        return subscribe(uid)

    async def stream_run_sse(
        self,
        run_id_raw: str,
        *,
        owner_scope: str | None = None,
        poll_interval_seconds: float = 0.05,
        fallback_poll_seconds: float = 5.0,
    ) -> AsyncIterator[bytes]:
        initial = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)
        prev_wire = _to_wire_shape(initial)
        yield f"event: snapshot\ndata: {json.dumps(prev_wire, ensure_ascii=False)}\n\n".encode("utf-8")

        if initial.status not in ACTIVE_RUN_STATUSES or initial.status == "waiting":
            yield f"event: done\ndata: {json.dumps({'status': initial.status, 'revision': initial.revision})}\n\n".encode("utf-8")
            return

        last_rev = initial.revision
        sub = self.subscribe_run(initial.run_id)
        if sub is not None:
            async with sub as run_event:
                while True:
                    run_event.clear()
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
                    try:
                        await asyncio.wait_for(run_event.wait(), timeout=fallback_poll_seconds)
                    except asyncio.TimeoutError:
                        pass
            return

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

    async def stream_run_delta_v1_sse(
        self,
        run_id_raw: str,
        *,
        owner_scope: str | None = None,
        poll_interval_seconds: float = 0.25,
        fallback_poll_seconds: float = 5.0,
    ) -> AsyncIterator[bytes]:
        initial = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)

        def _frame(row: StoredRun) -> bytes:
            payload = {
                "format": "delta-v1",
                "event": {"runId": str(row.run_id), "type": "run.snapshot"},
                "run": _to_run_response(row).model_dump(mode="json"),
            }
            return f"id: {max(1, row.revision)}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")

        yield _frame(initial)
        if initial.status not in ACTIVE_RUN_STATUSES:
            return
        last_rev = initial.revision
        sub = self.subscribe_run(initial.run_id)
        if sub is not None:
            async with sub as run_event:
                while True:
                    run_event.clear()
                    cur = await self._store.get_run(initial.run_id)
                    if cur is None:
                        return
                    if cur.revision != last_rev:
                        last_rev = cur.revision
                        yield _frame(cur)
                    if cur.status not in ACTIVE_RUN_STATUSES:
                        return
                    try:
                        await asyncio.wait_for(run_event.wait(), timeout=fallback_poll_seconds)
                    except asyncio.TimeoutError:
                        pass
            return

        while True:
            await asyncio.sleep(poll_interval_seconds)
            cur = await self._store.get_run(initial.run_id)
            if cur is None:
                return
            if cur.revision != last_rev:
                last_rev = cur.revision
                yield _frame(cur)
            if cur.status not in ACTIVE_RUN_STATUSES:
                return

    async def _read_cross_run_image_bytes(
        self,
        src_run_id: str,
        filename: str,
        *,
        owner_scope: str | None,
    ) -> tuple[bytes, str]:
        row = await self._require_owned_run(src_run_id, owner_scope=owner_scope)
        clean_name = filename.strip()
        if not clean_name or "/" in clean_name or "\\" in clean_name or clean_name in (".", "..") or "\0" in clean_name:
            raise ApiError(400, "INVALID_MEDIA_REFERENCE", "跨运行媒体文件名无效")
        if not detect_media_mime_type(None, clean_name).startswith("image/"):
            raise ApiError(400, "INVALID_MEDIA_REFERENCE", f"跨运行媒体不是支持的图片类型：{clean_name}")
        roots: list[Path] = []
        art = row.snapshot.get("artifacts") if isinstance(row.snapshot.get("artifacts"), dict) else {}
        if not art and isinstance(row.submission.get("artifacts"), dict):
            art = row.submission["artifacts"]
        art_dir = str(art.get("directory") or "").strip() if isinstance(art, dict) else ""
        if art_dir:
            roots.append(Path(art_dir))
        if row.project_key and row.project_key != "default":
            roots.append(Path(row.project_key) / ".zane" / "runs" / str(row.run_id))
        conf_dir = await self._configured_project_directory()
        if conf_dir:
            roots.append(Path(conf_dir) / ".zane" / "runs" / str(row.run_id))
        if self._data_dir is not None:
            roots.append(self._data_dir / "runs" / str(row.run_id))

        target: Path | None = None
        for root in roots:
            if not root.exists():
                continue
            for rel in (f"outputs/media/{clean_name}", f"inputs/files/{clean_name}", f"media/{clean_name}", clean_name):
                try:
                    cand = resolve_contained_path(root, rel)
                except ApiError:
                    continue
                if cand.is_file():
                    target = cand
                    break
            if target is not None:
                break
        if target is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "跨运行参考图片文件不存在")
        try:
            size = target.stat().st_size
            if size > MAX_CROSS_RUN_IMAGE_BYTES:
                raise ApiError(413, "IMAGE_TOO_LARGE", "跨运行参考图片超过 50MB 上限")
            return target.read_bytes(), clean_name
        except ApiError:
            raise
        except OSError as exc:
            raise ApiError(502, "RUN_MEDIA_UNREADABLE", "跨运行参考图片不可读") from exc

    async def read_run_media(
        self,
        run_id_raw: str,
        filename: str,
        *,
        owner_scope: str | None = None,
        range_header: str | None = None,
        if_none_match: str | None = None,
        cache_control: str | None = None,
        method: str = "GET",
    ) -> OperationResult:
        row = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)
        clean_name = filename.strip()
        if not clean_name or "/" in clean_name or "\\" in clean_name or clean_name in (".", "..") or "\0" in clean_name:
            raise ApiError(400, "INVALID_ASSET_REQUEST", "文件名无效")
        roots: list[Path] = []
        art = row.snapshot.get("artifacts") if isinstance(row.snapshot.get("artifacts"), dict) else {}
        if not art and isinstance(row.submission.get("artifacts"), dict):
            art = row.submission["artifacts"]
        art_dir = str(art.get("directory") or "").strip() if isinstance(art, dict) else ""
        if art_dir:
            roots.append(Path(art_dir))
        if row.project_key and row.project_key != "default":
            roots.append(Path(row.project_key) / ".zane" / "runs" / str(row.run_id))
        conf_dir = await self._configured_project_directory()
        if conf_dir:
            roots.append(Path(conf_dir) / ".zane" / "runs" / str(row.run_id))
        if self._data_dir is not None:
            roots.append(self._data_dir / "runs" / str(row.run_id))

        target: Path | None = None
        for root in roots:
            if not root.exists():
                continue
            for rel in (f"outputs/media/{clean_name}", f"media/{clean_name}", clean_name):
                cand = resolve_contained_path(root, rel)
                if cand.is_file():
                    target = cand
                    break
            if target is not None:
                break
        if target is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "运行媒体文件不存在")
        return serve_media_file(
            target,
            filename_hints=(clean_name,),
            range_header=range_header,
            if_none_match=if_none_match,
            cache_control=cache_control,
            method=method,
        )

    @staticmethod
    def _collect_media_leaves(value: Any, out: list[str]) -> None:
        if isinstance(value, list):
            for item in value:
                RunService._collect_media_leaves(item, out)
        elif isinstance(value, dict):
            if value.get("__zaneRuntime") == "media" and isinstance(value.get("items"), list):
                RunService._collect_media_leaves(value["items"], out)
                return
            file_rel = value.get("file") or value.get("url") or value.get("path") or value.get("filename")
            if isinstance(file_rel, str) and file_rel.strip():
                out.append(file_rel.strip())
                return
            for sub in value.values():
                RunService._collect_media_leaves(sub, out)
        elif isinstance(value, str) and value.strip():
            out.append(value.strip())

    async def read_run_output_media(
        self,
        run_id_raw: str,
        *,
        output_key: str,
        media_index: int = 0,
        step_id: str | None = None,
        item_index: int | None = None,
        owner_scope: str | None = None,
        range_header: str | None = None,
        if_none_match: str | None = None,
        cache_control: str | None = None,
        method: str = "GET",
    ) -> OperationResult:
        row = await self._require_owned_run(run_id_raw, owner_scope=owner_scope)
        if media_index < 0:
            raise ApiError(400, "INVALID_REQUEST", "mediaIndex 不能为负数")
        target_val: Any = None
        snap = row.snapshot if isinstance(row.snapshot, dict) else {}
        if step_id:
            step_states = snap.get("stepStates") if isinstance(snap.get("stepStates"), dict) else {}
            step_state = step_states.get(step_id) if isinstance(step_states.get(step_id), dict) else None
            if step_state is not None:
                if item_index is not None:
                    items = step_state.get("items") if isinstance(step_state.get("items"), list) else []
                    item = items[item_index] if 0 <= item_index < len(items) and isinstance(items[item_index], dict) else None
                    if item is not None and isinstance(item.get("outputs"), dict):
                        target_val = item["outputs"].get(output_key)
                else:
                    outputs = step_state.get("outputs") if isinstance(step_state.get("outputs"), dict) else {}
                    target_val = outputs.get(output_key)
            for st in snap.get("steps") or []:
                if isinstance(st, dict) and st.get("stepId") == step_id:
                    if item_index is not None and isinstance(st.get("items"), list) and 0 <= item_index < len(st["items"]):
                        item = st["items"][item_index]
                        if isinstance(item, dict) and isinstance(item.get("outputs"), dict):
                            target_val = item["outputs"].get(output_key)
                    elif isinstance(st.get("outputs"), dict):
                        target_val = st["outputs"].get(output_key)
                    break
        if target_val is None:
            for key, value in _iter_snapshot_output_entries(snap):
                if key == step_id and isinstance(value, dict):
                    target_val = value.get(output_key)
                    if target_val is not None:
                        break
                elif key == output_key or key.endswith("/" + output_key):
                    target_val = value
                    break
        leaves: list[str] = []
        if target_val is not None:
            self._collect_media_leaves(target_val, leaves)
        if media_index >= len(leaves):
            raise ApiError(404, "OBJECT_NOT_FOUND", "输出媒体不存在")
        leaf = leaves[media_index].replace("\\", "/")
        fname = leaf.rsplit("/", 1)[-1].split("?", 1)[0]
        return await self.read_run_media(
            run_id_raw,
            fname,
            owner_scope=owner_scope,
            range_header=range_header,
            if_none_match=if_none_match,
            cache_control=cache_control,
            method=method,
        )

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
