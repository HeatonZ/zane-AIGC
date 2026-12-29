"""Run orchestration service wrapping PG lease queue, rerun planner, SSE delta wire, and wake subscriptions."""
from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

from backend.contracts.registry import OperationResult
from backend.core.errors import ApiError
from backend.core.logging import bind_context, log
from backend.core.pagination import decode_cursor, encode_cursor
from backend.core.security import EpisodeChildAdmission, Principal
from backend.engine.cancel import CancelRegistry
from backend.engine.executor import WorkflowExecutor
from backend.engine.queue import ACTIVE_RUN_STATUSES, RunStore, RunSubmissionUnconfirmed, StoredRun, StoredSubscription
from backend.engine.rerun import plan_rerun
from backend.engine.scene_expand import expand_workflow_scenes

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
from .service_helpers import (
    _apply_input_defaults,
    _extract_run_steps,
    _iter_snapshot_output_entries,
    _parse_run_uuid,
    _run_error_message,
    _to_run_response,
    _to_sub_response,
    _to_wire_shape,
    _validate_workflow_capabilities,
    _workflow_min_reserve_units,
)
from .service_stream_media import _RunStreamMediaMixin


class RunService(_RunStreamMediaMixin):
    """High-level run API facade with ownership, reservation accounting, rerun planning, and SSE streaming."""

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
                            "run_reader": lambda src_run_id, filename, expected_kind="image": self._read_cross_run_media_bytes(
                                src_run_id, filename, owner_scope=read_owner_scope, expected_kind=expected_kind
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
                            "run_reader": lambda src_run_id, filename, expected_kind="image": self._read_cross_run_media_bytes(
                                src_run_id, filename, owner_scope=rerun_read_scope, expected_kind=expected_kind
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
