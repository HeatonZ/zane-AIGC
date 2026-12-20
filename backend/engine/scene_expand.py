"""Compile-time / submit-time expansion of nested scene steps (`kind: "scene"` and legacy `core.scene`).

Replaces each nested scene step in a workflow with the target child scene's concrete steps,
rewrites all internal and downstream references, and removes the wrapper step so that
execution and Run Detail display only the expanded steps directly.
"""
from __future__ import annotations

from copy import deepcopy
import json
import re
from typing import Any

from backend.core.errors import ApiError

MAX_NESTED_SCENE_DEPTH = 5

_TEMPLATE_REF_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
_STEP_REF_RE = re.compile(r"^step\.([^.\[]+)\.outputs\.([^.\[]+)(.*)$")
_INPUT_REF_RE = re.compile(r"^input\.([^.\[]+)(.*)$")


def is_scene_step(step: Any) -> bool:
    """Return True if step is a `kind: "scene"` step or legacy `core.scene` capability step."""
    if not isinstance(step, dict):
        return False
    if step.get("kind") == "scene":
        return True
    return step.get("kind") == "capability" and step.get("capabilityId") == "core.scene"


def _scene_step_config(step: dict[str, Any]) -> dict[str, Any]:
    if step.get("kind") == "scene":
        cfg = step.get("scene")
        return cfg if isinstance(cfg, dict) else {}
    cfg = step.get("capabilityConfig")
    return cfg if isinstance(cfg, dict) else {}


def _parse_version(raw: Any) -> int | None:
    if raw is None or raw == "" or raw == "latest":
        return None
    if isinstance(raw, str):
        text = raw.strip()
        if not text or text.lower() == "latest":
            return None
        if text.isdigit():
            parsed = int(text)
            if parsed >= 1:
                return parsed
        raise ApiError(400, "INVALID_SCENE_STEP_CONFIG", "嵌套场景的 version 必须留空、为 latest 或正整数")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ApiError(400, "INVALID_SCENE_STEP_CONFIG", "嵌套场景的 version 必须留空、为 latest 或正整数")
    return raw


def _stringify_literal(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def _rewrite_ref_str(
    ref: str,
    *,
    prefix: str,
    input_bindings: dict[str, dict[str, Any]],
) -> tuple[str | None, dict[str, Any] | None]:
    """Rewrite a single reference string inside a child scene.

    Returns (rewritten_ref, literal_binding_if_static).
    If the ref resolves to a static literal binding (no trailing path), returns (None, binding).
    If the ref resolves to an unbound optional input, returns ("", None).
    """
    text = ref.strip()
    if not text:
        return "", None
    m_step = _STEP_REF_RE.match(text)
    if m_step:
        child_sid, out_key, tail = m_step.groups()
        return f"step.{prefix}{child_sid}.outputs.{out_key}{tail}", None
    m_in = _INPUT_REF_RE.match(text)
    if m_in:
        key, tail = m_in.groups()
        binding = input_bindings.get(key)
        if not binding or binding["kind"] == "empty":
            return "", None
        if binding["kind"] == "ref":
            return f"{binding['sourceRef']}{tail}", None
        if binding["kind"] == "literal":
            if not tail:
                return None, binding
            # Literal with sub-path (rare): keep raw literal string fallback
            return None, binding
    return text, None


def _rewrite_template(
    template: str,
    *,
    prefix: str,
    input_bindings: dict[str, dict[str, Any]],
    declared_input_keys: set[str] | None = None,
) -> str:
    if not template or "{{" not in template:
        return template

    def repl(match: re.Match[str]) -> str:
        expr = match.group(1).strip()
        if declared_input_keys:
            base = expr[6:] if expr.startswith("input.") else expr
            top_key = base.split(".", 1)[0]
            if top_key in declared_input_keys:
                return "{{" + expr + "}}"
        new_ref, lit = _rewrite_ref_str(expr, prefix=prefix, input_bindings=input_bindings)
        if lit is not None:
            return _stringify_literal(lit["value"])
        if new_ref is None:
            return ""
        if new_ref == "":
            return ""
        return "{{" + new_ref + "}}"

    return _TEMPLATE_REF_RE.sub(repl, template)

def _rewrite_condition(
    cond: dict[str, Any] | None,
    *,
    prefix: str,
    input_bindings: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    if not isinstance(cond, dict):
        return None
    out = deepcopy(cond)
    if isinstance(out.get("allOf"), list):
        out["allOf"] = [
            _rewrite_condition(sub, prefix=prefix, input_bindings=input_bindings)
            for sub in out["allOf"]
            if isinstance(sub, dict)
        ]
    rules = out.get("rules")
    if isinstance(rules, list):
        new_rules: list[dict[str, Any]] = []
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            r = deepcopy(rule)
            if r.get("leftValueSource") != "literal" and isinstance(r.get("leftRef"), str):
                new_ref, lit = _rewrite_ref_str(r["leftRef"], prefix=prefix, input_bindings=input_bindings)
                if lit is not None:
                    r["leftValueSource"] = "literal"
                    r["leftValue"] = lit["value"]
                    r.pop("leftRef", None)
                else:
                    r["leftRef"] = new_ref or ""
            if r.get("valueSource") == "reference" and isinstance(r.get("rightRef"), str):
                new_ref, lit = _rewrite_ref_str(r["rightRef"], prefix=prefix, input_bindings=input_bindings)
                if lit is not None:
                    r["valueSource"] = "literal"
                    r["rightValue"] = _stringify_literal(lit["value"])
                    r.pop("rightRef", None)
                else:
                    r["rightRef"] = new_ref or ""
            new_rules.append(r)
        out["rules"] = new_rules
    return out


def _combine_start_conditions(
    parent_cond: dict[str, Any] | None,
    child_cond: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(parent_cond, dict):
        return child_cond
    if not isinstance(child_cond, dict):
        return deepcopy(parent_cond)
    return {"allOf": [deepcopy(parent_cond), child_cond]}


def _rewrite_downstream_ref(ref: str, *, replaced_sid: str, output_map: dict[str, str]) -> str:
    text = ref.strip()
    m = _STEP_REF_RE.match(text)
    if not m:
        return ref
    sid, out_key, tail = m.groups()
    if sid != replaced_sid:
        return ref
    target = output_map.get(out_key)
    if not target:
        return ref
    return f"{target}{tail}"


def _rewrite_downstream_in_condition(cond: Any, *, replaced_sid: str, output_map: dict[str, str]) -> Any:
    if not isinstance(cond, dict):
        return cond
    out = deepcopy(cond)
    if isinstance(out.get("allOf"), list):
        out["allOf"] = [
            _rewrite_downstream_in_condition(sub, replaced_sid=replaced_sid, output_map=output_map)
            for sub in out["allOf"]
        ]
    if isinstance(out.get("rules"), list):
        for rule in out["rules"]:
            if not isinstance(rule, dict):
                continue
            if isinstance(rule.get("leftRef"), str):
                rule["leftRef"] = _rewrite_downstream_ref(
                    rule["leftRef"], replaced_sid=replaced_sid, output_map=output_map
                )
            if rule.get("valueSource") == "reference" and isinstance(rule.get("rightRef"), str):
                rule["rightRef"] = _rewrite_downstream_ref(
                    rule["rightRef"], replaced_sid=replaced_sid, output_map=output_map
                )
    return out


def _rewrite_downstream_step(step: dict[str, Any], *, replaced_sid: str, output_map: dict[str, str]) -> dict[str, Any]:
    s = deepcopy(step)
    for inp in s.get("inputs") or []:
        if isinstance(inp, dict) and inp.get("valueSource") != "literal" and isinstance(inp.get("sourceRef"), str):
            inp["sourceRef"] = _rewrite_downstream_ref(
                inp["sourceRef"], replaced_sid=replaced_sid, output_map=output_map
            )
    if isinstance(s.get("execution"), dict):
        ex = s["execution"]
        if isinstance(ex.get("sourceRef"), str):
            ex["sourceRef"] = _rewrite_downstream_ref(
                ex["sourceRef"], replaced_sid=replaced_sid, output_map=output_map
            )
        if isinstance(ex.get("carry"), dict) and isinstance(ex["carry"].get("initialSourceRef"), str):
            ex["carry"]["initialSourceRef"] = _rewrite_downstream_ref(
                ex["carry"]["initialSourceRef"], replaced_sid=replaced_sid, output_map=output_map
            )
    if isinstance(s.get("startCondition"), dict):
        s["startCondition"] = _rewrite_downstream_in_condition(
            s["startCondition"], replaced_sid=replaced_sid, output_map=output_map
        )
    if isinstance(s.get("control"), dict):
        s["control"] = _rewrite_downstream_in_condition(
            s["control"], replaced_sid=replaced_sid, output_map=output_map
        )
    if isinstance(s.get("fallback"), dict) and isinstance(s["fallback"].get("condition"), dict):
        s["fallback"]["condition"] = _rewrite_downstream_in_condition(
            s["fallback"]["condition"], replaced_sid=replaced_sid, output_map=output_map
        )
    if isinstance(s.get("promptTemplate"), str) and "{{" in s["promptTemplate"]:
        s["promptTemplate"] = _TEMPLATE_REF_RE.sub(
            lambda m: "{{" + _rewrite_downstream_ref(m.group(1).strip(), replaced_sid=replaced_sid, output_map=output_map) + "}}",
            s["promptTemplate"],
        )
    cfg = s.get("capabilityConfig")
    if isinstance(cfg, dict) and isinstance(cfg.get("skillRef"), str) and cfg["skillRef"].strip():
        parts = [p.strip() for p in re.split(r"[\n,]+", cfg["skillRef"]) if p.strip()]
        cfg["skillRef"] = "\n".join(
            _rewrite_downstream_ref(p, replaced_sid=replaced_sid, output_map=output_map) for p in parts
        )
    comfy = s.get("comfyui")
    if isinstance(comfy, dict):
        for b in comfy.get("bindings") or []:
            if isinstance(b, dict) and b.get("valueSource") != "literal" and isinstance(b.get("sourceRef"), str):
                b["sourceRef"] = _rewrite_downstream_ref(
                    b["sourceRef"], replaced_sid=replaced_sid, output_map=output_map
                )
        h3 = comfy.get("h3LongVideo")
        if isinstance(h3, dict):
            for k in ("planRef", "promptRowsRef", "referenceImagesRef", "materialNoteRef"):
                if isinstance(h3.get(k), str):
                    h3[k] = _rewrite_downstream_ref(h3[k], replaced_sid=replaced_sid, output_map=output_map)
    return s


async def _load_child_workflow(
    scene_service: Any,
    *,
    target_scene_id: str,
    pinned_version: int | None,
) -> tuple[dict[str, Any], int]:
    if scene_service is None:
        raise ApiError(503, "NESTED_SCENE_UNAVAILABLE", "嵌套场景服务未配置，无法展开子场景")
    if pinned_version is not None:
        try:
            version_detail = await scene_service.get_version(target_scene_id, pinned_version)
        except ApiError as err:
            if err.status_code == 404:
                raise ApiError(
                    400,
                    "NESTED_SCENE_VERSION_NOT_FOUND",
                    f"目标场景 {target_scene_id} 的发布版本 v{pinned_version} 不存在",
                ) from err
            raise
    else:
        try:
            scene_detail = await scene_service.get_scene(target_scene_id)
        except ApiError as err:
            if err.status_code == 404:
                raise ApiError(400, "NESTED_SCENE_NOT_FOUND", f"目标场景不存在：{target_scene_id}") from err
            raise
        if scene_detail.publishedVersion is None:
            raise ApiError(
                400,
                "NESTED_SCENE_NOT_PUBLISHED",
                f"目标场景「{getattr(scene_detail, 'name', target_scene_id)}」尚未发布，不能被嵌套调用",
            )
        version_detail = await scene_service.get_version(target_scene_id, scene_detail.publishedVersion)
    snapshot = version_detail.snapshot if isinstance(version_detail.snapshot, dict) else {}
    workflow = snapshot.get("workflow") if isinstance(snapshot.get("workflow"), dict) else None
    if not workflow or not isinstance(workflow.get("steps"), list) or not workflow["steps"]:
        raise ApiError(
            400,
            "INVALID_NESTED_SCENE_SNAPSHOT",
            f"目标场景 {target_scene_id} v{version_detail.version} 缺少可执行工作流",
        )
    return deepcopy(workflow), int(version_detail.version)


def _build_input_bindings(
    parent_step: dict[str, Any],
    child_workflow: dict[str, Any],
    target_scene_id: str,
) -> dict[str, dict[str, Any]]:
    parent_inputs = {
        str(inp["key"]): inp
        for inp in (parent_step.get("inputs") or [])
        if isinstance(inp, dict) and inp.get("key")
    }
    bindings: dict[str, dict[str, Any]] = {}
    declared_inputs = [f for f in (child_workflow.get("inputs") or []) if isinstance(f, dict) and f.get("key")]
    for field in declared_inputs:
        key = str(field["key"])
        pinp = parent_inputs.get(key)
        if pinp is not None:
            src = str(pinp.get("sourceRef") or "").strip()
            if pinp.get("valueSource") == "literal" or (not src and pinp.get("literalValue") is not None):
                bindings[key] = {
                    "kind": "literal",
                    "value": pinp.get("literalValue", ""),
                    "literalType": pinp.get("literalType"),
                }
            elif src:
                bindings[key] = {
                    "kind": "ref",
                    "sourceRef": src,
                    "selection": pinp.get("selection"),
                    "referenceType": pinp.get("referenceType"),
                }
            elif "defaultValue" in field and field["defaultValue"] is not None:
                bindings[key] = {"kind": "literal", "value": field["defaultValue"]}
            elif field.get("required"):
                raise ApiError(400, "NESTED_SCENE_MISSING_INPUT", f"嵌套场景 {target_scene_id} 缺少必填输入：{key}")
            else:
                bindings[key] = {"kind": "empty"}
        elif "defaultValue" in field and field["defaultValue"] is not None:
            bindings[key] = {"kind": "literal", "value": field["defaultValue"]}
        elif field.get("required"):
            raise ApiError(400, "NESTED_SCENE_MISSING_INPUT", f"嵌套场景 {target_scene_id} 缺少必填输入：{key}")
        else:
            bindings[key] = {"kind": "empty"}
    # Include any extra keys mapped on parent step not in declared_inputs
    for key, pinp in parent_inputs.items():
        if key in bindings:
            continue
        src = str(pinp.get("sourceRef") or "").strip()
        if pinp.get("valueSource") == "literal" or (not src and pinp.get("literalValue") is not None):
            bindings[key] = {"kind": "literal", "value": pinp.get("literalValue", "")}
        elif src:
            bindings[key] = {"kind": "ref", "sourceRef": src, "selection": pinp.get("selection")}
    return bindings


def _rewrite_child_step(
    child_step: dict[str, Any],
    *,
    parent_sid: str,
    parent_name: str,
    parent_start_cond: dict[str, Any] | None,
    parent_exec: dict[str, Any] | None,
    input_bindings: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    prefix = f"{parent_sid}__"
    s = deepcopy(child_step)
    orig_id = str(s.get("id") or "")
    s["id"] = f"{prefix}{orig_id}"
    orig_name = str(s.get("name") or orig_id)
    if parent_name:
        s["name"] = f"{parent_name} · {orig_name}"

    # Rewrite step inputs
    new_inputs: list[dict[str, Any]] = []
    for inp in s.get("inputs") or []:
        if not isinstance(inp, dict):
            continue
        item = deepcopy(inp)
        if item.get("valueSource") != "literal" and isinstance(item.get("sourceRef"), str):
            new_ref, lit = _rewrite_ref_str(item["sourceRef"], prefix=prefix, input_bindings=input_bindings)
            if lit is not None:
                item["valueSource"] = "literal"
                item["literalValue"] = _stringify_literal(lit["value"])
                item.pop("sourceRef", None)
            else:
                item["sourceRef"] = new_ref or ""
        new_inputs.append(item)
    s["inputs"] = new_inputs

    # Rewrite promptTemplate (preserve {{input.<key>}} when <key> is bound in s["inputs"])
    declared_input_keys = {
        str(inp.get("key") or "").strip()
        for inp in new_inputs
        if isinstance(inp, dict) and str(inp.get("key") or "").strip()
    }
    if isinstance(s.get("promptTemplate"), str) and s["promptTemplate"]:
        s["promptTemplate"] = _rewrite_template(
            s["promptTemplate"],
            prefix=prefix,
            input_bindings=input_bindings,
            declared_input_keys=declared_input_keys,
        )

    # Rewrite capabilityConfig.skillRef
    cfg = s.get("capabilityConfig")
    if isinstance(cfg, dict) and isinstance(cfg.get("skillRef"), str) and cfg["skillRef"].strip():
        parts = [p.strip() for p in re.split(r"[\n,]+", cfg["skillRef"]) if p.strip()]
        rewritten_parts: list[str] = []
        for p in parts:
            new_ref, lit = _rewrite_ref_str(p, prefix=prefix, input_bindings=input_bindings)
            if lit is not None:
                rewritten_parts.append(_stringify_literal(lit["value"]))
            elif new_ref:
                rewritten_parts.append(new_ref)
        cfg["skillRef"] = "\n".join(rewritten_parts)

    # Rewrite startCondition and merge parent startCondition
    rewritten_cond = _rewrite_condition(s.get("startCondition"), prefix=prefix, input_bindings=input_bindings)
    combined_cond = _combine_start_conditions(parent_start_cond, rewritten_cond)
    if combined_cond is not None:
        s["startCondition"] = combined_cond
    else:
        s.pop("startCondition", None)

    # Rewrite fallback
    fb = s.get("fallback")
    if isinstance(fb, dict):
        if isinstance(fb.get("stepId"), str) and fb["stepId"].strip():
            fb["stepId"] = f"{prefix}{fb['stepId'].strip()}"
        if isinstance(fb.get("condition"), dict):
            fb["condition"] = _rewrite_condition(fb["condition"], prefix=prefix, input_bindings=input_bindings)

    # Rewrite control / runCondition
    if isinstance(s.get("control"), dict):
        s["control"] = _rewrite_condition(s["control"], prefix=prefix, input_bindings=input_bindings)
    if isinstance(s.get("runCondition"), dict) and isinstance(s["runCondition"].get("conditionStepId"), str):
        s["runCondition"]["conditionStepId"] = f"{prefix}{s['runCondition']['conditionStepId']}"

    # Rewrite comfyui bindings & h3LongVideo
    comfy = s.get("comfyui")
    if isinstance(comfy, dict):
        for b in comfy.get("bindings") or []:
            if isinstance(b, dict) and b.get("valueSource") != "literal" and isinstance(b.get("sourceRef"), str):
                new_ref, lit = _rewrite_ref_str(b["sourceRef"], prefix=prefix, input_bindings=input_bindings)
                if lit is not None:
                    b["valueSource"] = "literal"
                    b["literalValue"] = _stringify_literal(lit["value"])
                    b.pop("sourceRef", None)
                else:
                    b["sourceRef"] = new_ref or ""
        h3 = comfy.get("h3LongVideo")
        if isinstance(h3, dict):
            for k in ("planRef", "promptRowsRef", "referenceImagesRef", "materialNoteRef"):
                if isinstance(h3.get(k), str):
                    new_ref, _ = _rewrite_ref_str(h3[k], prefix=prefix, input_bindings=input_bindings)
                    if new_ref is not None:
                        h3[k] = new_ref

    # Propagate parent for_each execution
    if isinstance(parent_exec, dict) and parent_exec.get("mode") == "for_each":
        child_exec = s.get("execution")
        if isinstance(child_exec, dict) and child_exec.get("mode") == "for_each":
            raise ApiError(
                400,
                "NESTED_SCENE_FOR_EACH_CONFLICT",
                f"逐项执行的嵌套场景中暂不支持子步骤「{orig_name}」再嵌套逐项执行",
            )
        merged_exec = deepcopy(parent_exec)
        merged_exec["itemScope"] = parent_sid
        s["execution"] = merged_exec
    elif isinstance(s.get("execution"), dict):
        ex = s["execution"]
        if isinstance(ex.get("sourceRef"), str):
            new_ref, _ = _rewrite_ref_str(ex["sourceRef"], prefix=prefix, input_bindings=input_bindings)
            if new_ref is not None:
                ex["sourceRef"] = new_ref
        if isinstance(ex.get("carry"), dict) and isinstance(ex["carry"].get("initialSourceRef"), str):
            new_ref, _ = _rewrite_ref_str(
                ex["carry"]["initialSourceRef"], prefix=prefix, input_bindings=input_bindings
            )
            if new_ref is not None:
                ex["carry"]["initialSourceRef"] = new_ref

    return s


async def expand_workflow_scenes(
    workflow: dict[str, Any],
    *,
    scene_service: Any,
    parent_scene_id: str | None = None,
    call_stack: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Expand all nested scene steps in `workflow` into concrete child steps.

    Returns a new workflow dict with no `kind: "scene"` / `core.scene` steps remaining.
    """
    if not isinstance(workflow, dict):
        return workflow
    raw_steps = workflow.get("steps")
    if not isinstance(raw_steps, list) or not any(is_scene_step(s) for s in raw_steps):
        return workflow

    stack = call_stack if call_stack else ((parent_scene_id,) if parent_scene_id else ())
    wf = deepcopy(workflow)
    steps: list[dict[str, Any]] = list(wf.get("steps") or [])
    outputs: list[dict[str, Any]] = list(wf.get("outputs") or [])

    i = 0
    while i < len(steps):
        step = steps[i]
        if not is_scene_step(step):
            i += 1
            continue

        cfg = _scene_step_config(step)
        target_scene_id = str(cfg.get("sceneId") or "").strip()
        if not target_scene_id:
            raise ApiError(400, "INVALID_SCENE_STEP_CONFIG", f"嵌套场景步骤「{step.get('name') or step.get('id')}」缺少目标 sceneId")
        pinned_version = _parse_version(cfg.get("version"))

        if target_scene_id in stack:
            chain = " -> ".join((*stack, target_scene_id))
            raise ApiError(400, "NESTED_SCENE_CYCLE", f"检测到循环嵌套场景：{chain}")
        if len(stack) >= MAX_NESTED_SCENE_DEPTH:
            raise ApiError(
                400,
                "NESTED_SCENE_DEPTH_EXCEEDED",
                f"场景嵌套层数超过上限（最多 {MAX_NESTED_SCENE_DEPTH} 层）",
            )

        child_wf, _ver = await _load_child_workflow(
            scene_service,
            target_scene_id=target_scene_id,
            pinned_version=pinned_version,
        )
        # Recursively expand any nested scenes inside child_wf first
        child_wf = await expand_workflow_scenes(
            child_wf,
            scene_service=scene_service,
            parent_scene_id=target_scene_id,
            call_stack=(*stack, target_scene_id),
        )

        parent_sid = str(step.get("id") or f"scene_{i}")
        parent_name = str(step.get("name") or "").strip()
        input_bindings = _build_input_bindings(step, child_wf, target_scene_id)
        parent_start_cond = step.get("startCondition") if isinstance(step.get("startCondition"), dict) else None
        parent_exec = step.get("execution") if isinstance(step.get("execution"), dict) else None

        expanded_steps = [
            _rewrite_child_step(
                child_step,
                parent_sid=parent_sid,
                parent_name=parent_name,
                parent_start_cond=parent_start_cond,
                parent_exec=parent_exec,
                input_bindings=input_bindings,
            )
            for child_step in (child_wf.get("steps") or [])
            if isinstance(child_step, dict)
        ]

        # Build child output map: out_key -> rewritten sourceRef
        prefix = f"{parent_sid}__"
        output_map: dict[str, str] = {}
        for out_field in child_wf.get("outputs") or []:
            if not isinstance(out_field, dict) or not out_field.get("key"):
                continue
            out_key = str(out_field["key"])
            src = str(out_field.get("sourceRef") or "").strip()
            if src:
                new_ref, _ = _rewrite_ref_str(src, prefix=prefix, input_bindings=input_bindings)
                if new_ref:
                    output_map[out_key] = new_ref

        # Splice expanded steps in place of the nested scene step
        before = steps[:i]
        after = [
            _rewrite_downstream_step(s, replaced_sid=parent_sid, output_map=output_map)
            for s in steps[i + 1 :]
        ]
        steps = before + expanded_steps + after

        # Rewrite workflow.outputs
        for wf_out in outputs:
            if isinstance(wf_out, dict) and isinstance(wf_out.get("sourceRef"), str):
                wf_out["sourceRef"] = _rewrite_downstream_ref(
                    wf_out["sourceRef"], replaced_sid=parent_sid, output_map=output_map
                )

        i += len(expanded_steps)

    wf["steps"] = steps
    wf["outputs"] = outputs
    return wf
