"""Pure deterministic rerun dependency planner (reused steps/items are marked billable=False)."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from backend.core.errors import ApiError

_TEMPLATE_REF_RE = re.compile(r"\{\{([^{}]+)\}\}")
_ACTIVE_STATUSES = frozenset({"queued", "running", "cancelling", "waiting"})


@dataclass(frozen=True, slots=True)
class PlannedStepDecision:
    stepId: str
    action: str  # "reuse" | "run" | "replace"
    reason: str
    billable: bool


@dataclass(frozen=True, slots=True)
class RerunPlan:
    sourceRunId: str
    decisions: list[PlannedStepDecision]
    reusedStepIds: list[str]
    rerunStepIds: list[str]
    estimatedBillableStepCount: int


def _extract_step_dependencies(step: dict[str, Any]) -> set[str]:
    deps: set[str] = set()

    def _add_ref(val: Any) -> None:
        if not isinstance(val, str):
            return
        text = val.strip()
        if text.startswith("step."):
            parts = text.split(".")
            if len(parts) >= 2 and parts[1]:
                deps.add(parts[1])

    for inp in step.get("inputs") if isinstance(step.get("inputs"), list) else []:
        if isinstance(inp, dict) and inp.get("valueSource") != "literal":
            _add_ref(inp.get("sourceRef"))

    comfy = step.get("comfyui") if isinstance(step.get("comfyui"), dict) else {}
    for binding in comfy.get("bindings") if isinstance(comfy.get("bindings"), list) else []:
        if isinstance(binding, dict) and binding.get("direction") == "input" and binding.get("valueSource") != "literal":
            _add_ref(binding.get("sourceRef"))

    exec_cfg = step.get("execution") if isinstance(step.get("execution"), dict) else {}
    _add_ref(exec_cfg.get("sourceRef"))
    carry_cfg = exec_cfg.get("carry") if isinstance(exec_cfg.get("carry"), dict) else {}
    _add_ref(carry_cfg.get("initialSourceRef"))

    for key in ("control", "startCondition"):
        blk = step.get(key) if isinstance(step.get(key), dict) else {}
        for rule in blk.get("rules") if isinstance(blk.get("rules"), list) else []:
            if isinstance(rule, dict):
                _add_ref(rule.get("leftRef"))
                if rule.get("valueSource") == "reference":
                    _add_ref(rule.get("rightRef"))

    fb = step.get("fallback") if isinstance(step.get("fallback"), dict) else {}
    fb_cond = fb.get("condition") if isinstance(fb.get("condition"), dict) else {}
    for rule in fb_cond.get("rules") if isinstance(fb_cond.get("rules"), list) else []:
        if isinstance(rule, dict):
            _add_ref(rule.get("leftRef"))
            if rule.get("valueSource") == "reference":
                _add_ref(rule.get("rightRef"))

    run_cond = step.get("runCondition") if isinstance(step.get("runCondition"), dict) else {}
    if isinstance(run_cond.get("conditionStepId"), str) and run_cond["conditionStepId"]:
        deps.add(run_cond["conditionStepId"])

    prompt = step.get("promptTemplate")
    if isinstance(prompt, str):
        for match in _TEMPLATE_REF_RE.finditer(prompt):
            _add_ref(match.group(1))

    return deps


def _extract_input_dependencies(step: dict[str, Any]) -> set[str]:
    keys: set[str] = set()

    def _add_ref(val: Any) -> None:
        if not isinstance(val, str):
            return
        text = val.strip()
        if text.startswith("input."):
            parts = text.split(".")
            if len(parts) >= 2 and parts[1]:
                keys.add(parts[1])

    for inp in step.get("inputs") if isinstance(step.get("inputs"), list) else []:
        if isinstance(inp, dict) and inp.get("valueSource") != "literal":
            _add_ref(inp.get("sourceRef"))
    exec_cfg = step.get("execution") if isinstance(step.get("execution"), dict) else {}
    _add_ref(exec_cfg.get("sourceRef"))
    prompt = step.get("promptTemplate")
    if isinstance(prompt, str):
        for match in _TEMPLATE_REF_RE.finditer(prompt):
            _add_ref(match.group(1))
    return keys


def plan_rerun(
    source_run_id: str,
    source_status: str,
    workflow: dict[str, Any],
    source_step_states: dict[str, dict[str, Any]],
    *,
    target_step_ids: list[str] | None = None,
    replaced_outputs: dict[str, dict[str, Any]] | None = None,
    changed_input_keys: set[str] | None = None,
) -> RerunPlan:
    """Compute a pure partial-rerun plan tracing dependencies; never touches DB or providers."""
    if source_status in _ACTIVE_STATUSES:
        raise ApiError(409, "INVALID_RERUN_STATE", f"运行处于 {source_status} 状态，必须先完成或取消/审核后再局部重跑")

    steps = workflow.get("steps") if isinstance(workflow.get("steps"), list) else []
    target_set = set(target_step_ids or [])
    replace_map = replaced_outputs or {}
    dirty_inputs = set(changed_input_keys or set())

    known_ids = {str(s.get("id")) for s in steps if isinstance(s, dict) and s.get("id")}
    for tid in target_set | set(replace_map.keys()):
        if tid not in known_ids:
            raise ApiError(400, "INVALID_RERUN", f"目标步骤不存在于源工作流中: {tid}")

    dirty_steps: dict[str, str] = {}
    decisions: list[PlannedStepDecision] = []

    for step in steps:
        if not isinstance(step, dict) or not step.get("id"):
            continue
        sid = str(step["id"])
        src_state = source_step_states.get(sid) or {}
        src_status = src_state.get("status")

        if sid in replace_map:
            dirty_steps[sid] = "replaced_output"
            decisions.append(PlannedStepDecision(stepId=sid, action="replace", reason="replaced_output", billable=False))
            continue

        if sid in target_set:
            dirty_steps[sid] = "requested"
            decisions.append(PlannedStepDecision(stepId=sid, action="run", reason="requested", billable=True))
            continue

        if _extract_input_dependencies(step) & dirty_inputs:
            dirty_steps[sid] = "input_changed"
            decisions.append(PlannedStepDecision(stepId=sid, action="run", reason="input_changed", billable=True))
            continue

        upstream_dirty = [dep for dep in sorted(_extract_step_dependencies(step)) if dep in dirty_steps]
        if upstream_dirty:
            reason = f"upstream_changed:{upstream_dirty[0]}"
            dirty_steps[sid] = reason
            decisions.append(PlannedStepDecision(stepId=sid, action="run", reason=reason, billable=True))
            continue

        if src_status == "completed":
            decisions.append(PlannedStepDecision(stepId=sid, action="reuse", reason="completed_clean", billable=False))
        else:
            dirty_steps[sid] = "prior_incomplete"
            decisions.append(PlannedStepDecision(stepId=sid, action="run", reason="prior_incomplete", billable=True))

    reused = [d.stepId for d in decisions if d.action == "reuse"]
    to_run = [d.stepId for d in decisions if d.action == "run"]
    return RerunPlan(
        sourceRunId=source_run_id,
        decisions=decisions,
        reusedStepIds=reused,
        rerunStepIds=to_run,
        estimatedBillableStepCount=len(to_run),
    )
