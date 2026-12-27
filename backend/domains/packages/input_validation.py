"""Manifest-declared input/output validation for package runs.

One implementation, called from the two external entry paths that start a run —
the user/admin HTTP routes (`start_own_package_run` / `start_code_package_run`) and the
package MCP `tools/call` dispatch (`_dispatch_tool_call`) — so MCP and HTTP reject the
same payload for the same reason. Internal callers (operator flows that derive inputs
from an owned episode ledger, background workers, tests) call `start_run` directly and
must set `enforce_input_contract=True` to opt in; they are trusted Python code, not an
input boundary.

Rules:
- Only declared manifest `inputs` are inspected. Undeclared keys keep their existing
  behaviour per path (MCP still rejects them as `INVALID_REQUEST`; HTTP still ignores them).
- Declared type mapping follows the manifest widget types:
  text/textarea/select/string -> string, number -> number, integer -> integer,
  boolean -> boolean, json -> object or array, object -> object, array -> array,
  image_list/audio_list/video_list -> array of non-empty strings.
- Bounds: `minimum`/`maximum` for numbers, `maxLength`/`minLength` for strings
  (`maximum` doubles as max length for text/textarea/string, matching the MCP schema),
  `minItems`/`maxItems` for arrays (`maximum` doubles as max items for media lists),
  `options` for select enums. Nested `object`/`array` declarations validate their
  `properties`/`items`/`required` recursively.
- Narrow legacy conversions (documented, tested, and deliberately NOT a general
  loosening):
  1. A numeric string ("4", "0.5") for a declared `number`/`integer` input is accepted
     and normalised to a number. Repo samples do this for `drama_studio.target_seconds`
     (scripts/test_backend_scene_packages.py) and the scene packages themselves coerce
     with `Number(...)`, so rejecting it would break existing legal calls. No other
     implicit conversion is allowed: "4s", "", " " stay invalid, and numbers are not
     coerced to strings (e.g. `mp: 1` for a select stays invalid).
  2. A JSON-encoding string for a declared `json` input is parsed for validation only
     and left as the original string, because the packages parse those strings at
     runtime (assemble.mjs `parseJsonArrayInput`, produce.mjs `isExplicitEmptyDialogueInput`).
- Results: the worker payload must be a JSON-serialisable object; when the manifest
  declares `outputs`, declared outputs must exist and match their declared type. A
  legacy payload without `result` stays accepted when no outputs are declared, so the
  existing success shape is unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Mapping, Sequence

from backend.core.errors import ApiError

PACKAGE_INPUT_INVALID = "PACKAGE_INPUT_INVALID"
PACKAGE_OUTPUT_INVALID = "PACKAGE_OUTPUT_INVALID"

_STRING_TYPES = frozenset({"text", "textarea", "select", "string"})
_MEDIA_LIST_TYPES = frozenset({"image_list", "audio_list", "video_list"})
_NUMERIC_TEXT_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$")
_INTEGER_TEXT_RE = re.compile(r"^[+-]?\d+$")


@dataclass(frozen=True, slots=True)
class InputIssue:
    fieldPath: str
    expected: str
    actualType: str
    code: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {
            "fieldPath": self.fieldPath,
            "expected": self.expected,
            "actualType": self.actualType,
            "code": self.code,
            "message": self.message,
        }


def _actual_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _field_kind(field: Mapping[str, Any]) -> str:
    raw = str(field.get("type") or "text")
    if raw in _STRING_TYPES:
        return "string"
    if raw in _MEDIA_LIST_TYPES:
        return "media_list"
    if raw in ("number", "integer", "boolean", "object", "array", "json"):
        return raw
    return "string"


def _describe(field: Mapping[str, Any], kind: str) -> str:
    if kind == "string":
        options = field.get("options")
        if str(field.get("type") or "") == "select" and isinstance(options, list):
            strings = [opt for opt in options if isinstance(opt, str)]
            if strings:
                return f"one of {strings!r}"
        return "string"
    if kind == "json":
        return "object or array"
    if kind == "media_list":
        return "array"
    return kind


def _bound(field: Mapping[str, Any], *keys: str) -> float | int | None:
    for key in keys:
        value = field.get(key)
        if _is_number(value):
            return value
    return None


def _issue(path: str, expected: str, actual: str, code: str) -> InputIssue:
    return InputIssue(
        fieldPath=path,
        expected=expected,
        actualType=actual,
        code=code,
        message=f"参数 {path} 不符合声明：期望 {expected}，实际 {actual}",
    )


def _check_string(path: str, field: Mapping[str, Any], kind: str, value: Any, issues: list[InputIssue]) -> None:
    if not isinstance(value, str):
        issues.append(_issue(path, _describe(field, kind), _actual_type(value), "type"))
        return
    if str(field.get("type") or "") == "select":
        options = field.get("options")
        if isinstance(options, list):
            strings = [opt for opt in options if isinstance(opt, str)]
            if strings and value not in strings:
                issues.append(_issue(path, _describe(field, kind), "string", "enum"))
                return
    min_len = _bound(field, "minLength")
    max_len = _bound(field, "maxLength", "maximum")
    if min_len is not None and len(value) < min_len:
        issues.append(_issue(path, f"minimum {min_len:g} characters".replace(".0 ", " "), _actual_type(value), "minLength"))
    elif max_len is not None and len(value) > max_len:
        issues.append(_issue(path, f"maximum {max_len:g} characters".replace(".0 ", " "), _actual_type(value), "maxLength"))


def _coerce_number(field_kind: str, value: Any) -> tuple[Any, bool]:
    """Return (value, converted). Only the documented numeric-string form converts."""
    if not isinstance(value, str):
        return value, False
    text = value.strip()
    if field_kind == "integer":
        if _INTEGER_TEXT_RE.fullmatch(text):
            return int(text), True
        return value, False
    if _NUMERIC_TEXT_RE.fullmatch(text):
        return (int(text) if _INTEGER_TEXT_RE.fullmatch(text) else float(text)), True
    return value, False


def _check_number(
    path: str, field: Mapping[str, Any], kind: str, value: Any, issues: list[InputIssue]
) -> Any:
    if isinstance(value, str):
        coerced, ok = _coerce_number(kind, value)
        if ok:
            value = coerced
    if kind == "integer":
        is_integral = isinstance(value, int) or (
            isinstance(value, float) and not isinstance(value, bool) and value.is_integer()
        )
        if isinstance(value, bool) or not is_integral:
            issues.append(_issue(path, "integer", _actual_type(value), "type"))
            return value
    elif not _is_number(value):
        issues.append(_issue(path, "number", _actual_type(value), "type"))
        return value
    minimum = _bound(field, "minimum")
    maximum = _bound(field, "maximum")
    if minimum is not None and value < minimum:
        issues.append(_issue(path, f"minimum {minimum:g}", _actual_type(value), "minimum"))
    elif maximum is not None and value > maximum:
        issues.append(_issue(path, f"maximum {maximum:g}", _actual_type(value), "maximum"))
    return value


def _check_array(
    path: str, field: Mapping[str, Any], kind: str, value: Any, issues: list[InputIssue]
) -> Any:
    if not isinstance(value, list):
        issues.append(_issue(path, "array", _actual_type(value), "type"))
        return value
    min_items = _bound(field, "minItems")
    if min_items is None and kind == "array":
        min_items = _bound(field, "minimum")
    max_items = _bound(field, "maxItems")
    if max_items is None and kind in ("array", "media_list"):
        max_items = _bound(field, "maximum")
    if min_items is not None and len(value) < min_items:
        issues.append(_issue(path, f"minimum {min_items:g} items".replace(".0 ", " "), "array", "minItems"))
    elif max_items is not None and len(value) > max_items:
        issues.append(_issue(path, f"maximum {max_items:g} items".replace(".0 ", " "), "array", "maxItems"))
    items_spec = field.get("items") if isinstance(field.get("items"), dict) else None
    if kind == "media_list" and items_spec is None:
        items_spec = {"type": "string", "minLength": 1}
    if items_spec is not None:
        for index, item in enumerate(value):
            _check_value(f"{path}[{index}]", items_spec, item, issues)
    return value


def _check_object(
    path: str, field: Mapping[str, Any], value: Any, issues: list[InputIssue]
) -> None:
    if not isinstance(value, dict):
        issues.append(_issue(path, "object", _actual_type(value), "type"))
        return
    properties = field.get("properties") if isinstance(field.get("properties"), dict) else {}
    required = field.get("required") if isinstance(field.get("required"), list) else []
    for key in required:
        if not isinstance(key, str):
            continue
        if key not in value or _is_missing(value[key]):
            spec = properties.get(key)
            expected = _describe(spec, _field_kind(spec)) if isinstance(spec, dict) else "any"
            issues.append(_issue(f"{path}.{key}", expected, "missing", "required"))
    for key, spec in properties.items():
        if not isinstance(key, str) or not isinstance(spec, dict):
            continue
        if key in value and not _is_missing(value[key]):
            _check_value(f"{path}.{key}", spec, value[key], issues)


def _check_value(path: str, field: Mapping[str, Any], value: Any, issues: list[InputIssue]) -> Any:
    kind = _field_kind(field)
    if kind == "string":
        _check_string(path, field, kind, value, issues)
        return value
    if kind in ("number", "integer"):
        return _check_number(path, field, kind, value, issues)
    if kind == "boolean":
        if not isinstance(value, bool):
            issues.append(_issue(path, "boolean", _actual_type(value), "type"))
        return value
    if kind in ("array", "media_list"):
        return _check_array(path, field, kind, value, issues)
    if kind == "object":
        _check_object(path, field, value, issues)
        return value
    if kind == "json":
        parsed = value
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except (TypeError, ValueError):
                issues.append(_issue(path, "object or array", "string", "type"))
                return value
        if isinstance(parsed, dict) and isinstance(field.get("properties"), dict):
            _check_object(path, field, parsed, issues)
        elif isinstance(parsed, list) and isinstance(field.get("items"), dict):
            _check_array(path, field, "array", parsed, issues)
        elif not isinstance(parsed, (dict, list)):
            issues.append(_issue(path, "object or array", _actual_type(value), "type"))
        # Declared-but-kept: the original string stays in the payload; packages parse it.
        return value
    return value


def _raise_issues(code: str, issues: list[InputIssue], *, prefix: str) -> None:
    first = issues[0]
    details: dict[str, Any] = {
        "fieldPath": first.fieldPath,
        "expected": first.expected,
        "actualType": first.actualType,
        "issueCode": first.code,
        "issues": [item.as_dict() for item in issues],
    }
    raise ApiError(
        400,
        code,
        f"{prefix}: {first.message}",
        details=details,
        outcome="not_executed",
        recovery="fix_arguments",
    )


def resolve_action_required_keys(package: Any, action: str | None) -> tuple[str, ...]:
    """Return the keys this action actually requires, mirroring the MCP action projection.

    Manifest `required` flags are form-level: for packages that declare an action catalog
    (`mcp.actions`, then `presentation.workspace.multiTurn.stageActions`, then a `select`
    action field), only the fields the requested action accepts can be required. Without a
    catalog the single action owns every declared field, so manifest-wide required applies.
    An action outside a declared catalog is not scoped here — the package validates it.

    scripts/test_backend_package_input_validation.py pins this against
    `_project_package_actions` for every real package action, so the two cannot drift.
    """
    declared: list[dict[str, Any]] = [f for f in (getattr(package, "inputs", None) or []) if isinstance(f, dict)]
    fields_by_key = {
        str(f["key"]): f for f in declared if isinstance(f.get("key"), str) and f["key"].strip()
    }
    if not fields_by_key:
        return ()
    all_required = tuple(k for k, f in fields_by_key.items() if f.get("required") is True)
    mcp = package.mcp if isinstance(getattr(package, "mcp", None), dict) else {}
    entries = mcp.get("actions")
    if isinstance(entries, list) and entries:
        match = None
        for entry in entries:
            if isinstance(entry, dict) and str(entry.get("action") or "").strip() == action:
                match = entry
                break
        if match is None:
            return ()
        raw_fields = match.get("inputFields")
        field_keys = (
            [str(k) for k in raw_fields if isinstance(k, str) and k in fields_by_key]
            if isinstance(raw_fields, list)
            else [k for k in fields_by_key if k != "action"]
        )
        raw_req = match.get("requiredFields")
        if isinstance(raw_req, list):
            return tuple(k for k in raw_req if isinstance(k, str) and k in field_keys)
        return tuple(k for k in field_keys if fields_by_key[k].get("required") is True)

    presentation = package.presentation if isinstance(getattr(package, "presentation", None), dict) else {}
    workspace = presentation.get("workspace") if isinstance(presentation.get("workspace"), dict) else {}
    multi_turn = workspace.get("multiTurn") if isinstance(workspace.get("multiTurn"), dict) else {}
    stages = multi_turn.get("stageActions")
    if isinstance(stages, list) and stages:
        identity = [str(k) for k in (multi_turn.get("identityFields") or []) if isinstance(k, str) and k in fields_by_key]
        for stage in stages:
            if not isinstance(stage, dict) or str(stage.get("action") or "").strip() != action:
                continue
            raw_fields = stage.get("inputFields")
            stage_fields = (
                [str(k) for k in raw_fields if isinstance(k, str) and k in fields_by_key]
                if isinstance(raw_fields, list)
                else []
            )
            merged = list(dict.fromkeys([*identity, *stage_fields])) or [k for k in fields_by_key if k != "action"]
            return tuple(k for k in merged if fields_by_key[k].get("required") is True)
        return ()

    action_field = fields_by_key.get("action")
    if action_field is not None and action_field.get("type") == "select" and isinstance(action_field.get("options"), list):
        options = [opt for opt in action_field["options"] if isinstance(opt, str)]
        if options:
            return all_required if action in options else ()
    return all_required


def validate_package_inputs(
    package_id: str,
    declared: Sequence[Mapping[str, Any]],
    values: Mapping[str, Any],
    *,
    required_keys: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Validate declared inputs and return the payload with documented narrow conversions applied.

    `required_keys` is the action-scoped required set (see `resolve_action_required_keys`);
    when omitted every field flagged `required` in the manifest is required.
    """
    issues: list[InputIssue] = []
    normalised = dict(values)
    for field in declared:
        if not isinstance(field, Mapping):
            continue
        key = field.get("key")
        if not isinstance(key, str) or not key.strip():
            continue
        path = f"inputs.{key}"
        required = (key in required_keys) if required_keys is not None else (field.get("required") is True)
        present = key in values
        if not present or _is_missing(values[key]):
            if required:
                kind = _field_kind(field)
                actual = "missing" if not present or values[key] is None else _actual_type(values[key])
                issues.append(_issue(path, _describe(field, kind), actual, "required"))
            continue
        kind = _field_kind(field)
        checked = _check_value(path, field, values[key], issues)
        if kind in ("number", "integer") and checked is not values[key]:
            normalised[key] = checked
    if issues:
        _raise_issues(PACKAGE_INPUT_INVALID, issues, prefix=f"场景包 {package_id} 输入参数校验失败")
    return normalised


def _result_issue(path: str, expected: str, actual: str, code: str) -> ApiError:
    issue = _issue(path, expected, actual, code)
    return ApiError(
        500,
        PACKAGE_OUTPUT_INVALID,
        f"场景包结果不符合声明: {issue.message}",
        details={
            "fieldPath": issue.fieldPath,
            "expected": issue.expected,
            "actualType": issue.actualType,
            "issueCode": issue.code,
            "issues": [issue.as_dict()],
        },
        outcome="failed",
        recovery="check_package_executor",
    )


def validate_package_result(result: Any, declared_outputs: Sequence[Mapping[str, Any]] | None) -> Any:
    """Validate the result envelope (object, JSON-serialisable) and declared outputs."""
    if not isinstance(result, dict):
        raise _result_issue("result", "object", _actual_type(result), "type")
    try:
        json.dumps(result, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise _result_issue("result", "JSON-serializable object", _actual_type(result), "not_serializable")
    outputs = result.get("outputs") if isinstance(result.get("outputs"), dict) else result
    issues: list[InputIssue] = []
    for spec in declared_outputs or ():
        if not isinstance(spec, Mapping):
            continue
        key = spec.get("key")
        if not isinstance(key, str) or not key.strip():
            continue
        path = f"outputs.{key}"
        required = spec.get("required", True) is not False
        if key not in outputs or _is_missing(outputs[key]):
            if required:
                issues.append(_issue(path, _describe(spec, _field_kind(spec)), "missing", "required"))
            continue
        _check_value(path, spec, outputs[key], issues)
    if issues:
        first = issues[0]
        raise ApiError(
            500,
            PACKAGE_OUTPUT_INVALID,
            f"场景包结果不符合声明: {first.message}",
            details={
                "fieldPath": first.fieldPath,
                "expected": first.expected,
                "actualType": first.actualType,
                "issueCode": first.code,
                "issues": [item.as_dict() for item in issues],
            },
            outcome="failed",
            recovery="check_package_executor",
        )
    return result


def validate_package_worker_output(output: Any, declared_outputs: Sequence[Mapping[str, Any]] | None) -> Any:
    """Validate the worker's `{result: ...}` payload without changing legacy success shapes."""
    if not isinstance(output, dict):
        raise _result_issue("result", "object", _actual_type(output), "type")
    result = output.get("result")
    if result is None:
        if declared_outputs:
            raise _result_issue("outputs", "object", "missing", "required")
        return output
    validate_package_result(result, declared_outputs)
    return output
