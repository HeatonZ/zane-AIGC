"""Pure run parsing, input default, wire projection, and reserve helpers for RunService."""
from __future__ import annotations

from copy import deepcopy
from typing import Any
from uuid import UUID

from backend.core.error_text import sanitize_package_error_text
from backend.core.errors import ApiError
from backend.engine.contracts import step_capability_id
from backend.engine.executor import _resolve_ref
from backend.engine.queue import StoredRun, StoredSubscription

from .models import (
    RunDetailResponse,
    RunSubscriptionResponse,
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
