"""Manifest contracts at external HTTP/MCP admission and worker completion.

Only declared inputs are inspected. Required fields follow the effective action;
unknown catalog actions fail before any write. Optional means absent, not an
explicit null or wrong type. Undeclared types stay unconstrained except for their
explicit enum/bounds/properties/items. All recursion and outputs are strict.

Legacy input conversions are opt-in extension declarations, not widget policy:
a package's input compatibility policy may map its default action and aliases,
and allow top-level numeric text, JSON text (validated but preserved), or
unique exact ratio tokens for named fields. Empty policy means no conversions.
The drama_studio policy additionally preserves the JS-compatible optional
auto_j_cut_sec forms and the null/empty Concat default for export_backend.
Internal ledger callers retain their existing admission contract scope.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import re
from typing import Any, Mapping, Sequence

from backend.core.errors import ApiError

from .extensions.contract import InputCompatibilityPolicy

PACKAGE_INPUT_INVALID = "PACKAGE_INPUT_INVALID"
PACKAGE_OUTPUT_INVALID = "PACKAGE_OUTPUT_INVALID"
_STRING_TYPES = frozenset({"text", "textarea", "select", "string"})
_MEDIA_LIST_TYPES = frozenset({"image_list", "audio_list", "video_list"})
_NUMERIC_TEXT_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$")
_JS_NUMERIC_TEXT_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$", re.ASCII)
_JS_RADIX_TEXT_RE = re.compile(r"^0(?:[xX][0-9a-fA-F]+|[bB][01]+|[oO][0-7]+)$")
_INTEGER_TEXT_RE = re.compile(r"^[+-]?\d+$")
_RATIO_TOKEN_RE = re.compile(r"^\d+:\d+$")


@dataclass(frozen=True, slots=True)
class InputIssue:
    fieldPath: str
    expected: str
    actualType: str
    code: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"fieldPath": self.fieldPath, "expected": self.expected,
                "actualType": self.actualType, "code": self.code, "message": self.message}


def _actual_type(value: Any) -> str:
    if value is None:
        return "null"
    for cls, name in ((bool, "boolean"), (int, "integer"), (float, "number"),
                      (str, "string"), (list, "array"), (dict, "object")):
        if isinstance(value, cls):
            return name
    return "non_json"


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _field_kind(field: Mapping[str, Any]) -> str:
    raw = field.get("type")
    if isinstance(raw, str) and raw in _STRING_TYPES:
        return "string"
    if isinstance(raw, str) and raw in _MEDIA_LIST_TYPES:
        return "media_list"
    return raw if raw in ("number", "integer", "boolean", "object", "array", "json", "null") else "any"


def _describe(field: Mapping[str, Any], kind: str) -> str:
    if kind == "string" and field.get("type") == "select":
        options = field.get("options")
        if isinstance(options, list) and options:
            return f"one of {options!r}"
    return {"json": "object or array", "media_list": "array"}.get(kind, kind)


def _bound(field: Mapping[str, Any], *keys: str) -> float | int | None:
    for key in keys:
        value = field.get(key)
        if _is_number(value) and (not isinstance(value, float) or math.isfinite(value)):
            return value
    return None


def _issue(path: str, expected: str, actual: str, code: str) -> InputIssue:
    return InputIssue(path, expected, actual, code, f"参数 {path} 不符合声明：期望 {expected}，实际 {actual}")


def _issues_details(issues: list[InputIssue]) -> dict[str, Any]:
    first = issues[0]
    return {"fieldPath": first.fieldPath, "expected": first.expected, "actualType": first.actualType,
            "issueCode": first.code, "issues": [issue.as_dict() for issue in issues]}


def safe_package_error_details(code: str, details: Any) -> dict[str, Any] | None:
    """Only schema diagnostics for these two codes may cross a public MCP boundary.

    Drop arbitrary fields and rebuild issue messages rather than copying them.
    Paths must be schema coordinates, never filesystem paths; no submitted values.
    """
    if code not in (PACKAGE_INPUT_INVALID, PACKAGE_OUTPUT_INVALID) or not isinstance(details, dict):
        return None

    def fields(raw: dict[str, Any], *, issue: bool = False) -> dict[str, str]:
        clean: dict[str, str] = {}
        path = raw.get("fieldPath")
        if isinstance(path, str) and len(path) <= 256 and re.fullmatch(r"(?:inputs|outputs|result)(?:\.[\w-]+|\[\d+\])*", path):
            clean["fieldPath"] = path
        expected = raw.get("expected")
        if isinstance(expected, str):
            if expected in ("any", "string", "number", "integer", "boolean", "object", "array", "null",
                            "object or array", "declared action", "finite number", "JSON-serializable value"):
                clean["expected"] = expected
            elif re.fullmatch(r"(?:minimum|maximum) [\d.e+-]+(?: characters| items)?", expected):
                clean["expected"] = expected
            elif expected.startswith("one of "):
                # Enum values are manifest data, but a forged ApiError could put
                # arbitrary values here. Public diagnostics keep the schema category only.
                clean["expected"] = "one of declared options"
        actual = raw.get("actualType")
        if actual in ("missing", "null", "boolean", "integer", "number", "string", "array", "object", "non_json"):
            clean["actualType"] = actual
        key = "code" if issue else "issueCode"
        if raw.get(key) in ("type", "required", "enum", "minimum", "maximum", "minLength", "maxLength",
                            "minItems", "maxItems", "not_serializable", "action"):
            clean[key] = raw[key]
        if issue and all(k in clean for k in ("fieldPath", "expected", "actualType", "code")):
            clean["message"] = _issue(clean["fieldPath"], clean["expected"], clean["actualType"], clean["code"]).message
        return clean

    clean: dict[str, Any] = fields(details)
    if isinstance(details.get("issues"), list):
        clean["issues"] = [fields(item, issue=True) for item in details["issues"][:100] if isinstance(item, dict)]
    return clean or None


def _raise_issues(code: str, issues: list[InputIssue], *, prefix: str) -> None:
    output = code == PACKAGE_OUTPUT_INVALID
    raise ApiError(500 if output else 400, code, f"{prefix}: {issues[0].message}",
                   details=_issues_details(issues), outcome="failed" if output else "not_executed",
                   recovery="check_package_executor" if output else "fix_arguments")


def _json_equal(left: Any, right: Any) -> bool:
    # JSON numbers compare numerically, booleans do not compare as 0/1.
    if _is_number(left) and _is_number(right):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_json_equal(left[k], right[k]) for k in left)
    return left == right


def _check_object(path: str, field: Mapping[str, Any], value: dict[str, Any], issues: list[InputIssue]) -> None:
    properties = field.get("properties") if isinstance(field.get("properties"), dict) else {}
    required = field.get("required") if isinstance(field.get("required"), list) else []
    for key in required:
        if isinstance(key, str) and key not in value:
            spec = properties.get(key)
            expected = _describe(spec, _field_kind(spec)) if isinstance(spec, dict) else "any"
            issues.append(_issue(f"{path}.{key}", expected, "missing", "required"))
    for key, spec in properties.items():
        if isinstance(key, str) and isinstance(spec, dict) and key in value:
            _check_value(f"{path}.{key}", spec, value[key], issues)


def _check_value(path: str, field: Mapping[str, Any], value: Any, issues: list[InputIssue]) -> None:
    kind = _field_kind(field)
    actual = _actual_type(value)
    matches = {
        "any": True, "string": isinstance(value, str), "number": _is_number(value),
        "integer": _is_number(value) and (isinstance(value, int) or (math.isfinite(value) and value.is_integer())),
        "boolean": isinstance(value, bool), "object": isinstance(value, dict),
        "array": isinstance(value, list), "media_list": isinstance(value, list),
        "json": isinstance(value, (dict, list)), "null": value is None,
    }
    if not matches[kind]:
        issues.append(_issue(path, _describe(field, kind), actual, "type"))
        return
    if isinstance(value, float) and not math.isfinite(value):
        issues.append(_issue(path, "finite number", actual, "type"))
        return
    options = field.get("enum")
    if options is None and field.get("type") == "select":
        options = field.get("options")
    if isinstance(options, list) and not any(_json_equal(value, opt) for opt in options):
        issues.append(_issue(path, f"one of {options!r}", actual, "enum"))
        return
    if _is_number(value):
        for keys, comparison, code in ((('minimum', 'min'), lambda a, b: a < b, 'minimum'),
                                       (('maximum', 'max'), lambda a, b: a > b, 'maximum')):
            bound = _bound(field, *keys)
            if bound is not None and comparison(value, bound):
                issues.append(_issue(path, f"{code} {bound:g}", actual, code))
    if isinstance(value, str):
        minimum = _bound(field, "minLength")
        maximum = _bound(field, "maxLength", "maximum")
        if minimum is not None and len(value) < minimum:
            issues.append(_issue(path, f"minimum {minimum:g} characters", actual, "minLength"))
        elif maximum is not None and len(value) > maximum:
            issues.append(_issue(path, f"maximum {maximum:g} characters", actual, "maxLength"))
    if isinstance(value, list):
        minimum = _bound(field, "minItems", "minimum")
        maximum = _bound(field, "maxItems", "maximum")
        if minimum is not None and len(value) < minimum:
            issues.append(_issue(path, f"minimum {minimum:g} items", actual, "minItems"))
        elif maximum is not None and len(value) > maximum:
            issues.append(_issue(path, f"maximum {maximum:g} items", actual, "maxItems"))
        spec = field.get("items")
        if kind == "media_list" and not isinstance(spec, dict):
            spec = {"type": "string", "minLength": 1}
        if isinstance(spec, dict):
            for index, item in enumerate(value):
                _check_value(f"{path}[{index}]", spec, item, issues)
    if isinstance(value, dict):
        _check_object(path, field, value, issues)


def _auto_j_cut_number(value: str | None) -> float:
    if value is None:
        return 0.0
    raw = value.strip().strip("\ufeff").strip()
    if not raw:
        return 0.0
    try:
        if _JS_RADIX_TEXT_RE.fullmatch(raw):
            number = float(int(raw, 0))
        elif _JS_NUMERIC_TEXT_RE.fullmatch(raw):
            number = float(raw)
        else:
            return 0.0
    except (ValueError, OverflowError):
        return 0.0
    return max(0.0, min(2.0, number)) if math.isfinite(number) else 0.0


def _coerce_input(
    key: str, field: Mapping[str, Any], value: Any, policy: InputCompatibilityPolicy, *, required: bool = False,
) -> tuple[Any, Any]:
    """Return (payload value, validation value); invoked only for top-level inputs."""
    kind = _field_kind(field)
    if not required and key in policy.auto_j_cut_fields and kind == "number" and (value is None or isinstance(value, str)):
        return value, _auto_j_cut_number(value)
    if not required and key in policy.empty_select_defaults and field.get("type") == "select" and (value is None or value == ""):
        return value, policy.empty_select_defaults[key]
    if not isinstance(value, str):
        return value, value
    if key in policy.numeric_text_fields and kind in ("number", "integer"):
        pattern = _INTEGER_TEXT_RE if kind == "integer" else _NUMERIC_TEXT_RE
        if pattern.fullmatch(value):
            try:
                converted = int(value) if _INTEGER_TEXT_RE.fullmatch(value) else float(value)
            except ValueError:
                return value, value
            return converted, converted
    if key in policy.json_text_fields and kind == "json":
        try:
            return value, json.loads(value)
        except (ValueError, TypeError):
            return value, value
    if key in policy.ratio_fields and field.get("type") == "select" and _RATIO_TOKEN_RE.fullmatch(value):
        options = field.get("options")
        if isinstance(options, list) and value not in options:
            matches = [opt for opt in options if isinstance(opt, str) and opt.split(" ", 1)[0] == value]
            if len(matches) == 1:
                return matches[0], matches[0]
    return value, value


def resolve_action_required_keys(
    package: Any, action: str | None, *, policy: InputCompatibilityPolicy | None = None
) -> tuple[str, ...]:
    """Resolve catalog scope including declared defaults/aliases, or reject."""
    declared = [f for f in (getattr(package, "inputs", None) or []) if isinstance(f, dict)]
    by_key = {f["key"]: f for f in declared if isinstance(f.get("key"), str) and f["key"].strip()}
    all_required = tuple(k for k, f in by_key.items() if f.get("required") is True)
    package_id = getattr(package, "packageId", None) or getattr(package, "package_id", "")
    if policy is None:
        policy = InputCompatibilityPolicy()
    if action is None:
        action = policy.default_action
    elif not isinstance(action, str):
        _raise_issues(PACKAGE_INPUT_INVALID, [_issue("inputs.action", "declared action", _actual_type(action), "action")], prefix=f"场景包 {package_id} 输入参数校验失败")
    mcp = getattr(package, "mcp", None)
    entries = mcp.get("actions") if isinstance(mcp, dict) else None
    presentation = getattr(package, "presentation", None)
    workspace = presentation.get("workspace") if isinstance(presentation, dict) else None
    multi_turn = workspace.get("multiTurn") if isinstance(workspace, dict) else None
    stages = multi_turn.get("stageActions") if isinstance(multi_turn, dict) else None
    aliases = policy.action_aliases
    candidates = [action, aliases.get(action) if isinstance(action, str) else None]
    catalog: list[tuple[dict[str, Any], bool]] = []
    seen_actions: set[str] = set()
    for collection, from_stage in ((entries, False), (stages, True)):
        if not isinstance(collection, list):
            continue
        for entry in collection:
            name = entry.get("action") if isinstance(entry, dict) else None
            if isinstance(name, str) and name not in seen_actions:
                seen_actions.add(name)
                catalog.append((entry, from_stage))
    if catalog:
        for entry, from_stage in catalog:
            if entry.get("action") not in candidates:
                continue
            raw_fields = entry.get("inputFields")
            keys = [k for k in raw_fields if isinstance(k, str) and k in by_key] if isinstance(raw_fields, list) else []
            if from_stage:
                identities = multi_turn.get("identityFields") if isinstance(multi_turn, dict) else None
                keys = list(dict.fromkeys([k for k in (identities or []) if isinstance(k, str) and k in by_key] + keys)) or [k for k in by_key if k != "action"]
            elif not keys and not isinstance(raw_fields, list):
                keys = [k for k in by_key if k != "action"]
            raw_req = entry.get("requiredFields")
            return (tuple(k for k in raw_req if isinstance(k, str) and k in keys)
                    if isinstance(raw_req, list) else tuple(k for k in keys if by_key[k].get("required") is True))
    else:
        action_field = by_key.get("action", {})
        options = action_field.get("options") if action_field.get("type") == "select" else None
        if isinstance(options, list) and options:
            if action in options:
                return all_required
        else:
            return all_required
    _raise_issues(PACKAGE_INPUT_INVALID, [_issue("inputs.action", "declared action", _actual_type(action), "action")], prefix=f"场景包 {package_id} 输入参数校验失败")
    return ()  # unreachable


def _check_json(path: str, value: Any, issues: list[InputIssue]) -> None:
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError):
        issues.append(_issue(path, "JSON-serializable value", _actual_type(value), "not_serializable"))


def validate_package_inputs(
    package_id: str,
    declared: Sequence[Mapping[str, Any]],
    values: Mapping[str, Any],
    *,
    required_keys: Sequence[str] | None = None,
    policy: InputCompatibilityPolicy | None = None,
) -> dict[str, Any]:
    issues: list[InputIssue] = []
    normalised = dict(values)
    if policy is None:
        policy = InputCompatibilityPolicy()
    for field in declared:
        if not isinstance(field, Mapping):
            continue
        key = field.get("key")
        if not isinstance(key, str) or not key.strip():
            continue
        path = f"inputs.{key}"
        required = key in required_keys if required_keys is not None else field.get("required") is True
        present = key in values
        if not present or (required and _is_missing(values[key])):
            if required:
                actual = "missing" if not present else _actual_type(values[key])
                issues.append(_issue(path, _describe(field, _field_kind(field)), actual, "required"))
            continue
        payload, checked = _coerce_input(key, field, values[key], policy, required=required)
        _check_value(path, field, checked, issues)
        _check_json(path, checked, issues)
        normalised[key] = payload
    if issues:
        _raise_issues(PACKAGE_INPUT_INVALID, issues, prefix=f"场景包 {package_id} 输入参数校验失败")
    return normalised


def validate_package_result(result: Any, declared_outputs: Sequence[Mapping[str, Any]] | Mapping[str, Any] | None) -> Any:
    issues: list[InputIssue] = []
    if not isinstance(result, dict):
        issues.append(_issue("result", "object", _actual_type(result), "type"))
    else:
        _check_json("result", result, issues)
        outputs = result.get("outputs", result)
        if isinstance(declared_outputs, Mapping):
            _check_value("outputs", {"type": "object", **declared_outputs}, outputs, issues)
        elif declared_outputs:
            if not isinstance(outputs, dict):
                issues.append(_issue("outputs", "object", _actual_type(outputs), "type"))
            else:
                for spec in declared_outputs:
                    if not isinstance(spec, Mapping) or not isinstance(spec.get("key"), str):
                        continue
                    key = spec["key"]
                    path = f"outputs.{key}"
                    if key not in outputs:
                        if spec.get("required", True) is not False:
                            issues.append(_issue(path, _describe(spec, _field_kind(spec)), "missing", "required"))
                    else:
                        _check_value(path, spec, outputs[key], issues)
    if issues:
        _raise_issues(PACKAGE_OUTPUT_INVALID, issues, prefix="场景包结果不符合声明")
    return result


def validate_package_worker_output(output: Any, declared_outputs: Sequence[Mapping[str, Any]] | Mapping[str, Any] | None) -> Any:
    issues: list[InputIssue] = []
    if not isinstance(output, dict):
        issues.append(_issue("result", "object", _actual_type(output), "type"))
    else:
        _check_json("result", output, issues)
        if "result" not in output:
            issues.append(_issue("result", "object", "missing", "required"))
    if issues:
        _raise_issues(PACKAGE_OUTPUT_INVALID, issues, prefix="场景包结果不符合声明")
    validate_package_result(output["result"], declared_outputs)
    return output
