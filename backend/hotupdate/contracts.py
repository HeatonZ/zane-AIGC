"""Backward-compatible gates for admin/public API contracts across generations."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Literal
from urllib.parse import unquote

from backend.hotupdate.snapshot import HotUpdateError

_AUDIENCES = (("admin_app", "admin"), ("public_app", "user-only"))
_METHODS = frozenset(("get", "post", "put", "patch", "delete", "head", "options"))
_PATH_CONVERTER_RE = re.compile(r"\{([^{}:]+):[^{}]+\}")
_SCHEMA_REF_PREFIX = "#/components/schemas/"

_Direction = Literal["input", "output"]

_DOC_ONLY_OPERATION_KEYS = frozenset(
    ("summary", "description", "externalDocs", "examples", "example", "deprecated", "tags", "title")
)
_DOC_ONLY_METADATA_KEYS = frozenset(("summary", "description", "tags"))
_DOC_ONLY_SCHEMA_KEYS = frozenset(("title", "description", "examples", "example", "deprecated", "default"))
_DOC_ONLY_PARAM_KEYS = frozenset(("description", "deprecated", "examples", "example"))
_PARAM_BEHAVIOR_KEYS = ("style", "explode", "allowEmptyValue")

_HANDLED_SCHEMA_KEYS = frozenset(
    (
        "type",
        "format",
        "const",
        "enum",
        "anyOf",
        "oneOf",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "minItems",
        "maxItems",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "minProperties",
        "maxProperties",
    )
)
_LOWER_BOUND_KEYS = ("minimum", "minLength", "minItems", "minProperties")
_UPPER_BOUND_KEYS = ("maximum", "maxLength", "maxItems", "maxProperties")


def _normalize_openapi_path(path: str) -> str:
    return _PATH_CONVERTER_RE.sub(r"{\1}", path)


def _canonical(value: Any) -> str:
    from fastapi.encoders import jsonable_encoder

    return json.dumps(jsonable_encoder(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _strip_keys(mapping: dict[str, Any], ignored: frozenset[str]) -> dict[str, Any]:
    return {k: v for k, v in mapping.items() if k not in ignored}


def _export(bundle: Any, attribute: str, audience: str) -> dict[str, Any]:
    from backend.contracts.openapi import export_openapi

    app = getattr(bundle, attribute)
    return export_openapi(app, app.state.registry, audience=audience)  # type: ignore[arg-type]


def _operation_map(document: dict[str, Any]) -> dict[tuple[str, str, str], dict[str, Any]]:
    operations: dict[tuple[str, str, str], dict[str, Any]] = {}
    for path, path_item in document.get("paths", {}).items():
        if not isinstance(path_item, dict):
            continue
        for method, fragment in path_item.items():
            if method.lower() not in _METHODS:
                continue
            key = (method.upper(), path, str(fragment.get("operationId", "")))
            operations[key] = fragment
    return operations


def _metadata_map(document: dict[str, Any]) -> dict[tuple[str, str, str], dict[str, Any]]:
    metadata: dict[tuple[str, str, str], dict[str, Any]] = {}
    for entry in document.get("x-zane-operations", []):
        if not isinstance(entry, dict):
            continue
        key = (
            str(entry.get("method", "")).upper(),
            _normalize_openapi_path(str(entry.get("path", ""))),
            str(entry.get("opId", "")),
        )
        metadata[key] = entry
    return metadata


def _raise(message: str) -> None:
    raise HotUpdateError(
        code="HOT_UPDATE_CONTRACT_CHANGED",
        message=message,
        stage="contracts",
    )


def _resolve_ref(
    schema: Any,
    schemas: dict[str, Any],
    *,
    seen_local: set[str] | None = None,
) -> tuple[str | None, Any, bool]:
    """Resolve chained ``#/components/schemas/...`` references safely.

    Returns ``(terminal_ref_name, resolved_schema, ok)``.
    """
    current = schema
    last_ref: str | None = None
    visited = set() if seen_local is None else seen_local
    while isinstance(current, dict) and set(current.keys()) - _DOC_ONLY_SCHEMA_KEYS == {"$ref"}:
        ref = current.get("$ref")
        if not isinstance(ref, str) or not ref.startswith(_SCHEMA_REF_PREFIX):
            return None, None, False
        name = ref.removeprefix(_SCHEMA_REF_PREFIX)
        if name in visited:
            # Self-referential alias cycle without structure.
            return name, current, True
        visited.add(name)
        target = schemas.get(name)
        if target is None:
            return None, None, False
        last_ref = name
        current = target
    return last_ref, current, True


def _normalize_schema_for_compare(schema: dict[str, Any]) -> dict[str, Any]:
    return _strip_keys(schema, _DOC_ONLY_SCHEMA_KEYS)


def _is_bound_compatible(
    cur_val: Any,
    cand_val: Any,
    *,
    is_lower: bool,
    direction: _Direction,
) -> bool:
    if cur_val is None and cand_val is None:
        return True
    relax_allowed = direction == "input"
    if cur_val is None:
        # Candidate adds a new constraint.
        return not relax_allowed
    if cand_val is None:
        # Candidate removes an existing constraint.
        return relax_allowed
    if not (_is_number(cur_val) and _is_number(cand_val)):
        return cur_val == cand_val
    if is_lower:
        return cand_val <= cur_val if relax_allowed else cand_val >= cur_val
    return cand_val >= cur_val if relax_allowed else cand_val <= cur_val


def _additional_props_compatible(
    cur_ap: Any,
    cand_ap: Any,
    cur_schemas: dict[str, Any],
    cand_schemas: dict[str, Any],
    direction: _Direction,
    seen: frozenset[tuple[str | None, str | None, _Direction]],
) -> bool:
    # Default in JSON Schema when omitted is True (allow any additional property).
    eff_cur = True if cur_ap is None else cur_ap
    eff_cand = True if cand_ap is None else cand_ap
    if eff_cur == eff_cand:
        return True
    if direction == "input":
        if eff_cand is True:
            return True
        if eff_cand is False:
            return False
        if eff_cur is False:
            # Relaxing from closed object to typed additional properties.
            return True
        if eff_cur is True:
            # Tightening from arbitrary extras to a specific schema rejects valid input.
            return False
        return _is_schema_compatible(eff_cur, eff_cand, cur_schemas, cand_schemas, direction, seen)
    # Output direction: candidate may narrow allowed extras; cannot widen from False/typed to True.
    if eff_cur is True:
        return True
    if eff_cur is False:
        return eff_cand is False
    if eff_cand is False:
        return True
    if eff_cand is True:
        return False
    return _is_schema_compatible(eff_cur, eff_cand, cur_schemas, cand_schemas, direction, seen)


def _union_branches(schema: dict[str, Any]) -> tuple[str | None, list[Any] | None]:
    has_any = "anyOf" in schema
    has_one = "oneOf" in schema
    if has_any and has_one:
        return "mixed", None
    if has_any and isinstance(schema["anyOf"], list):
        return "anyOf", schema["anyOf"]
    if has_one and isinstance(schema["oneOf"], list):
        return "oneOf", schema["oneOf"]
    return None, None


def _is_schema_compatible(
    cur_schema: Any,
    cand_schema: Any,
    cur_schemas: dict[str, Any],
    cand_schemas: dict[str, Any],
    direction: _Direction,
    seen: frozenset[tuple[str | None, str | None, _Direction]] = frozenset(),
) -> bool:
    cur_ref, cur_res, cur_ok = _resolve_ref(cur_schema, cur_schemas)
    cand_ref, cand_res, cand_ok = _resolve_ref(cand_schema, cand_schemas)
    if not cur_ok or not cand_ok:
        return False

    if cur_ref is not None or cand_ref is not None:
        edge = (cur_ref, cand_ref, direction)
        if edge in seen:
            return True
        seen = seen | {edge}

    if isinstance(cur_res, bool) or isinstance(cand_res, bool):
        if cur_res == cand_res:
            return True
        if direction == "input":
            return cand_res is True or cur_res is False
        return cur_res is True or cand_res is False

    if not isinstance(cur_res, dict) or not isinstance(cand_res, dict):
        return _canonical(cur_res) == _canonical(cand_res)

    cur_clean = _normalize_schema_for_compare(cur_res)
    cand_clean = _normalize_schema_for_compare(cand_res)

    # Reject dangling/mixed $ref alongside sibling keywords unless identical.
    if "$ref" in cur_clean or "$ref" in cand_clean:
        if _canonical(cur_clean) == _canonical(cand_clean):
            return True
        return False

    # Fast path for identical schemas.
    if cur_ref is None and cand_ref is None and _canonical(cur_clean) == _canonical(cand_clean):
        return True

    # Union handling (anyOf / oneOf).
    cur_ukind, cur_branches = _union_branches(cur_clean)
    cand_ukind, cand_branches = _union_branches(cand_clean)
    if cur_ukind == "mixed" or cand_ukind == "mixed":
        return _canonical(cur_clean) == _canonical(cand_clean)
    if cur_branches is not None or cand_branches is not None:
        cur_extra = (
            {k: v for k, v in cur_clean.items() if k not in ("anyOf", "oneOf")}
            if cur_branches is not None else {}
        )
        cand_extra = (
            {k: v for k, v in cand_clean.items() if k not in ("anyOf", "oneOf")}
            if cand_branches is not None else {}
        )
        if _canonical(cur_extra) != _canonical(cand_extra):
            return False
        left = cur_branches if cur_branches is not None else [cur_clean]
        right = cand_branches if cand_branches is not None else [cand_clean]
        if not left or not right:
            return False
        if direction == "input":
            return all(
                any(_is_schema_compatible(cb, nb, cur_schemas, cand_schemas, direction, seen) for nb in right)
                for cb in left
            )
        return all(
            any(_is_schema_compatible(cb, nb, cur_schemas, cand_schemas, direction, seen) for cb in left)
            for nb in right
        )

    # Fail closed on unhandled JSON Schema combinators/constraints.
    cur_unknown = {k: v for k, v in cur_clean.items() if k not in _HANDLED_SCHEMA_KEYS}
    cand_unknown = {k: v for k, v in cand_clean.items() if k not in _HANDLED_SCHEMA_KEYS}
    if _canonical(cur_unknown) != _canonical(cand_unknown):
        return False

    # Exact checks for type, format, const.
    for exact_key in ("type", "format", "const"):
        cur_has = exact_key in cur_clean
        cand_has = exact_key in cand_clean
        if cur_has != cand_has:
            return False
        if cur_has and _canonical(cur_clean[exact_key]) != _canonical(cand_clean[exact_key]):
            return False

    # enum compatibility.
    cur_has_enum = "enum" in cur_clean
    cand_has_enum = "enum" in cand_clean
    if cur_has_enum or cand_has_enum:
        if not (cur_has_enum and cand_has_enum):
            # Removing enum relaxes input (allowed for input, forbidden for output);
            # adding enum tightens input (forbidden for input, allowed for output).
            if cur_has_enum and not cand_has_enum and direction != "input":
                return False
            if cand_has_enum and not cur_has_enum and direction != "output":
                return False
        else:
            cur_enum = cur_clean["enum"]
            cand_enum = cand_clean["enum"]
            if not isinstance(cur_enum, list) or not isinstance(cand_enum, list):
                return False
            cur_set = {_canonical(v) for v in cur_enum}
            cand_set = {_canonical(v) for v in cand_enum}
            if direction == "input" and not cur_set.issubset(cand_set):
                return False
            if direction == "output" and not cand_set.issubset(cur_set):
                return False

    # Bounds compatibility.
    for key in _LOWER_BOUND_KEYS:
        if not _is_bound_compatible(cur_clean.get(key), cand_clean.get(key), is_lower=True, direction=direction):
            return False
    for key in _UPPER_BOUND_KEYS:
        if not _is_bound_compatible(cur_clean.get(key), cand_clean.get(key), is_lower=False, direction=direction):
            return False

    # Array items compatibility.
    if "items" in cur_clean or "items" in cand_clean:
        if "items" in cur_clean and "items" not in cand_clean:
            if direction == "output":
                return False
        elif "items" not in cur_clean and "items" in cand_clean:
            if direction == "input":
                return False
        else:
            if not _is_schema_compatible(
                cur_clean["items"], cand_clean["items"], cur_schemas, cand_schemas, direction, seen
            ):
                return False

    # Object properties / required / additionalProperties compatibility.
    is_object_like = any(
        k in cur_clean or k in cand_clean for k in ("properties", "required", "additionalProperties")
    ) or cur_clean.get("type") == "object"
    if is_object_like:
        cur_props = cur_clean.get("properties") if isinstance(cur_clean.get("properties"), dict) else {}
        cand_props = cand_clean.get("properties") if isinstance(cand_clean.get("properties"), dict) else {}
        cur_req = set(cur_clean.get("required") or ()) if isinstance(cur_clean.get("required"), list) else set()
        cand_req = set(cand_clean.get("required") or ()) if isinstance(cand_clean.get("required"), list) else set()

        for prop_name, cur_prop_schema in cur_props.items():
            if prop_name not in cand_props:
                return False
            if not _is_schema_compatible(
                cur_prop_schema, cand_props[prop_name], cur_schemas, cand_schemas, direction, seen
            ):
                return False

        if direction == "input":
            # New required fields or making an optional field required breaks existing callers.
            if not cand_req.issubset(cur_req):
                return False
        else:
            # Making an existing required response field optional breaks existing callers.
            if not cur_req.issubset(cand_req):
                return False

        if not _additional_props_compatible(
            cur_clean.get("additionalProperties"),
            cand_clean.get("additionalProperties"),
            cur_schemas,
            cand_schemas,
            direction,
            seen,
        ):
            return False

    return True


def _validate_content_map(
    label: str,
    cur_content: dict[str, Any],
    cand_content: dict[str, Any],
    cur_schemas: dict[str, Any],
    cand_schemas: dict[str, Any],
    direction: _Direction,
) -> None:
    for media_type, cur_media in cur_content.items():
        if media_type not in cand_content:
            _raise(f"{label} media type removed: {media_type}")
        cand_media = cand_content[media_type]
        if not isinstance(cur_media, dict) or not isinstance(cand_media, dict):
            if _canonical(cur_media) != _canonical(cand_media):
                _raise(f"{label} media definition changed: {media_type}")
            continue
        cur_has = "schema" in cur_media
        cand_has = "schema" in cand_media
        if cur_has != cand_has:
            _raise(f"{label} schema presence changed: {media_type}")
        if cur_has and not _is_schema_compatible(
            cur_media["schema"], cand_media["schema"], cur_schemas, cand_schemas, direction
        ):
            _raise(f"{label} schema incompatible ({direction}): {media_type}")


def _validate_parameters(
    op_label: str,
    cur_params: list[Any],
    cand_params: list[Any],
    cur_schemas: dict[str, Any],
    cand_schemas: dict[str, Any],
) -> None:
    def _index(params: list[Any]) -> dict[tuple[str, str], dict[str, Any]]:
        indexed: dict[tuple[str, str], dict[str, Any]] = {}
        for item in params:
            if not isinstance(item, dict):
                continue
            key = (str(item.get("in", "")), str(item.get("name", "")))
            indexed[key] = item
        return indexed

    cur_map = _index(cur_params)
    cand_map = _index(cand_params)

    for key, cur_param in cur_map.items():
        if key not in cand_map:
            _raise(f"parameter removed: {op_label} {key[0]}:{key[1]}")
        cand_param = cand_map[key]
        cur_required = bool(cur_param.get("required", False))
        cand_required = bool(cand_param.get("required", False))
        if not cur_required and cand_required:
            _raise(f"parameter became required: {op_label} {key[0]}:{key[1]}")
        for bkey in _PARAM_BEHAVIOR_KEYS:
            if _canonical(cur_param.get(bkey)) != _canonical(cand_param.get(bkey)):
                _raise(f"parameter {bkey} changed: {op_label} {key[0]}:{key[1]}")
        cur_has_schema = "schema" in cur_param
        cand_has_schema = "schema" in cand_param
        if cur_has_schema != cand_has_schema:
            _raise(f"parameter schema presence changed: {op_label} {key[0]}:{key[1]}")
        if cur_has_schema and not _is_schema_compatible(
            cur_param["schema"], cand_param["schema"], cur_schemas, cand_schemas, "input"
        ):
            _raise(f"parameter schema incompatible: {op_label} {key[0]}:{key[1]}")
        cur_content = cur_param.get("content")
        cand_content = cand_param.get("content")
        if cur_content is not None or cand_content is not None:
            if not isinstance(cur_content, dict) or not isinstance(cand_content, dict):
                _raise(f"parameter content changed: {op_label} {key[0]}:{key[1]}")
            _validate_content_map(
                f"parameter {op_label} {key[0]}:{key[1]}",
                cur_content, cand_content, cur_schemas, cand_schemas, "input",
            )
        cur_extra = _strip_keys(
            cur_param, _DOC_ONLY_PARAM_KEYS | frozenset(("in", "name", "required", "schema", "content", *_PARAM_BEHAVIOR_KEYS))
        )
        cand_extra = _strip_keys(
            cand_param, _DOC_ONLY_PARAM_KEYS | frozenset(("in", "name", "required", "schema", "content", *_PARAM_BEHAVIOR_KEYS))
        )
        if _canonical(cur_extra) != _canonical(cand_extra):
            _raise(f"parameter contract changed: {op_label} {key[0]}:{key[1]}")

    for key, cand_param in cand_map.items():
        if key not in cur_map and bool(cand_param.get("required", False)):
            _raise(f"new required parameter added: {op_label} {key[0]}:{key[1]}")


def _validate_request_body(
    op_label: str,
    cur_body: Any,
    cand_body: Any,
    cur_schemas: dict[str, Any],
    cand_schemas: dict[str, Any],
) -> None:
    if cur_body is None and cand_body is None:
        return
    if cur_body is None and cand_body is not None:
        if isinstance(cand_body, dict) and bool(cand_body.get("required", False)):
            _raise(f"new required requestBody added: {op_label}")
        return
    if cur_body is not None and cand_body is None:
        _raise(f"requestBody removed: {op_label}")
    if not isinstance(cur_body, dict) or not isinstance(cand_body, dict):
        if _canonical(cur_body) != _canonical(cand_body):
            _raise(f"requestBody changed: {op_label}")
        return
    if not bool(cur_body.get("required", False)) and bool(cand_body.get("required", False)):
        _raise(f"requestBody became required: {op_label}")
    cur_content = cur_body.get("content") if isinstance(cur_body.get("content"), dict) else {}
    cand_content = cand_body.get("content") if isinstance(cand_body.get("content"), dict) else {}
    _validate_content_map(f"requestBody {op_label}", cur_content, cand_content, cur_schemas, cand_schemas, "input")


def _validate_responses(
    op_label: str,
    cur_responses: Any,
    cand_responses: Any,
    cur_schemas: dict[str, Any],
    cand_schemas: dict[str, Any],
) -> None:
    if not isinstance(cur_responses, dict) or not isinstance(cand_responses, dict):
        if _canonical(cur_responses) != _canonical(cand_responses):
            _raise(f"responses changed: {op_label}")
        return
    for status_code, cur_resp in cur_responses.items():
        if status_code not in cand_responses:
            _raise(f"response status removed: {op_label} {status_code}")
        cand_resp = cand_responses[status_code]
        if not isinstance(cur_resp, dict) or not isinstance(cand_resp, dict):
            if _canonical(cur_resp) != _canonical(cand_resp):
                _raise(f"response changed: {op_label} {status_code}")
            continue
        cur_content = cur_resp.get("content") if isinstance(cur_resp.get("content"), dict) else {}
        cand_content = cand_resp.get("content") if isinstance(cand_resp.get("content"), dict) else {}
        _validate_content_map(
            f"response {op_label} {status_code}", cur_content, cand_content, cur_schemas, cand_schemas, "output"
        )
        cur_extra = _strip_keys(cur_resp, frozenset(("description", "content")))
        cand_extra = _strip_keys(cand_resp, frozenset(("description", "content")))
        if _canonical(cur_extra) != _canonical(cand_extra):
            _raise(f"response contract changed: {op_label} {status_code}")


def _validate_metadata_entry(op_label: str, cur_entry: dict[str, Any], cand_entry: dict[str, Any]) -> None:
    for required_key in ("opId", "method", "access"):
        if cur_entry.get(required_key) != cand_entry.get(required_key):
            _raise(f"operation metadata {required_key} changed: {op_label}")
    if _normalize_openapi_path(str(cur_entry.get("path", ""))) != _normalize_openapi_path(str(cand_entry.get("path", ""))):
        _raise(f"operation metadata path changed: {op_label}")
    cur_mcp = cur_entry.get("mcpTool")
    cand_mcp = cand_entry.get("mcpTool")
    if cur_mcp and cur_mcp != cand_mcp:
        _raise(f"operation mcpTool changed or removed: {op_label}")
    ignored = _DOC_ONLY_METADATA_KEYS | frozenset(("opId", "method", "path", "access", "mcpTool"))
    if _canonical(_strip_keys(cur_entry, ignored)) != _canonical(_strip_keys(cand_entry, ignored)):
        _raise(f"operation metadata changed: {op_label}")


def _validate_public_surface(candidate: Any, document: dict[str, Any]) -> None:
    exposed = {(method, path) for method, path, _op_id in _operation_map(document)}
    registry = candidate.public_app.state.registry
    for operation in registry.operations:
        if operation.access == "admin" and (operation.method, _normalize_openapi_path(operation.path)) in exposed:
            _raise(f"public app exposes admin operation: {operation.op_id}")
    for key, entry in _metadata_map(document).items():
        if entry.get("access") == "admin":
            _raise(f"public app exposes admin operation: {key[2]}")


def _validate_existing_operations(
    current_document: dict[str, Any],
    candidate_document: dict[str, Any],
) -> None:
    current_operations = _operation_map(current_document)
    candidate_operations = _operation_map(candidate_document)
    current_metadata = _metadata_map(current_document)
    candidate_metadata = _metadata_map(candidate_document)
    current_schemas = current_document.get("components", {}).get("schemas", {})
    candidate_schemas = candidate_document.get("components", {}).get("schemas", {})

    handled_op_keys = _DOC_ONLY_OPERATION_KEYS | frozenset(("operationId", "parameters", "requestBody", "responses", "security"))

    for key, cur_fragment in current_operations.items():
        op_label = f"{key[1]} {key[0]} {key[2]}"
        if key not in candidate_operations:
            _raise(f"operation removed or renamed: {op_label}")
        cand_fragment = candidate_operations[key]

        if key not in current_metadata or key not in candidate_metadata:
            _raise(f"operation metadata missing: {op_label}")
        _validate_metadata_entry(op_label, current_metadata[key], candidate_metadata[key])

        if _canonical(cur_fragment.get("security")) != _canonical(cand_fragment.get("security")):
            _raise(f"operation security changed: {op_label}")

        cur_extra = _strip_keys(cur_fragment, handled_op_keys)
        cand_extra = _strip_keys(cand_fragment, handled_op_keys)
        if _canonical(cur_extra) != _canonical(cand_extra):
            _raise(f"operation OpenAPI changed: {op_label}")

        _validate_parameters(
            op_label,
            list(cur_fragment.get("parameters") or ()),
            list(cand_fragment.get("parameters") or ()),
            current_schemas,
            candidate_schemas,
        )
        _validate_request_body(
            op_label,
            cur_fragment.get("requestBody"),
            cand_fragment.get("requestBody"),
            current_schemas,
            candidate_schemas,
        )
        _validate_responses(
            op_label,
            cur_fragment.get("responses"),
            cand_fragment.get("responses"),
            current_schemas,
            candidate_schemas,
        )


_MCP_SCHEMA_DOC_KEYS = frozenset(("title", "description", "examples", "example", "deprecated", "$comment"))
_MCP_SCHEMA_NON_SCHEMA_KEYS = _MCP_SCHEMA_DOC_KEYS | frozenset(("default", "const", "enum"))
_MCP_SCHEMA_MAP_KEYS = frozenset(("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"))
_MCP_SUBSCHEMA_KEYS = frozenset(("items", "additionalProperties", "unevaluatedProperties", "unevaluatedItems",
                               "contains", "propertyNames", "not", "if", "then", "else", "additionalItems", "contentSchema"))
_MCP_SCHEMA_SETS = frozenset(("anyOf", "oneOf", "allOf"))
_MCP_SCHEMA_TYPES = frozenset(("null", "boolean", "object", "array", "number", "string", "integer"))
_MCP_COUNT_KEYS = frozenset(("minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties",
                            "minContains", "maxContains"))
_MCP_NUMBER_KEYS = frozenset(("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"))
_MCP_STRING_KEYS = frozenset(("pattern", "format", "contentEncoding", "contentMediaType", "$id", "$schema", "$anchor"))


def _json_key(value: Any) -> str:
    # Unlike jsonable_encoder, this must not turn malformed sets/classes into
    # apparently valid schemas. NaN/Infinity are not JSON and must fail closed.
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _detach_mcp_schema(schema: Any) -> Any:
    """Return a fresh JSON tree so distinct schema paths cannot alias one Python object."""
    return json.loads(_json_key(schema))


class _McpSchemaError(ValueError):
    """Controlled keyword/path diagnostics; never include schema literal values."""


def _same_json_value(left: Any, right: Any) -> bool:
    # JSON Schema enum equality equates 1 and 1.0, but not true and 1.
    if _is_number(left) and _is_number(right):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same_json_value(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json_value(a, b) for a, b in zip(left, right))
    return left == right


def _validate_mcp_schema(schema: Any) -> set[int]:
    """Validate supported declaration shapes, not instances or an entire dialect.

    Supports modern keywords and legacy tuple/dependencies shapes. Unknown
    extensions and annotation/literal values are not schemas. References are
    document-local JSON pointers only: no network, anchors or nested resources.
    Recursive local references terminate without expanding the comparison tree.
    References into annotation/literal subtrees (examples, default, const, enum,
    ...) are unsupported and fail closed; unreferenced annotations stay free.
    Return arrays addressed by pointer indices: their positions are semantic,
    even when the keyword would otherwise be normalized as a set.
    Regex/format semantics and cross-key satisfiability are outside this gate.
    """
    seen: set[int] = set()
    positional_arrays: set[int] = set()
    forbidden_prefixes: set[tuple[str, ...]] = set()
    collected: set[int] = set()

    def invalid(path: str, rule: str) -> None:
        raise _McpSchemaError(f"{path}: {rule}")

    def collect_non_schema(node: Any, tokens: tuple[str, ...]) -> None:
        # Record annotation/literal subtrees so a $ref into them fails closed
        # instead of being silently dropped from the normalized comparison.
        if isinstance(node, bool):
            return
        if not isinstance(node, dict) or any(not isinstance(key, str) for key in node):
            return
        if id(node) in collected:
            return
        collected.add(id(node))
        for key, value in node.items():
            child = tokens + (key,)
            if key in _MCP_SCHEMA_NON_SCHEMA_KEYS:
                forbidden_prefixes.add(child)
            elif key in _MCP_SCHEMA_MAP_KEYS:
                if isinstance(value, dict):
                    for name, child_schema in value.items():
                        collect_non_schema(child_schema, child + (name,))
            elif key == "dependencies":
                if isinstance(value, dict):
                    for name, child_schema in value.items():
                        if not isinstance(child_schema, list):
                            collect_non_schema(child_schema, child + (name,))
            elif key in _MCP_SCHEMA_SETS or key == "prefixItems" or key == "items" and isinstance(value, list):
                if isinstance(value, list):
                    for index, child_schema in enumerate(value):
                        collect_non_schema(child_schema, child + (str(index),))
            elif key in _MCP_SUBSCHEMA_KEYS:
                collect_non_schema(value, child)

    def strings(value: Any, path: str, *, nonempty: bool = False) -> None:
        if (not isinstance(value, list) or nonempty and not value
                or any(not isinstance(item, str) for item in value) or len(value) != len(set(value))):
            invalid(path, "must be a unique string list" + (" (nonempty)" if nonempty else ""))

    def reference_target(reference: Any, path: str) -> Any:
        if not isinstance(reference, str) or reference and not reference.startswith("#"):
            invalid(path, "only document-local JSON pointer references are supported")
        fragment = unquote(reference[1:]) if reference else ""
        if fragment and not fragment.startswith("/"):
            invalid(path, "only document-local JSON pointer references are supported")
        tokens: list[str] = []
        for token in fragment.split("/")[1:] if fragment else ():
            if re.search(r"~(?![01])", token):
                invalid(path, "invalid JSON pointer escape")
            tokens.append(token.replace("~1", "/").replace("~0", "~"))
        pointer = tuple(tokens)
        if any(pointer[:len(prefix)] == prefix for prefix in forbidden_prefixes):
            invalid(path, "references into annotation/literal values are unsupported")
        target: Any = schema
        for token in tokens:
            if isinstance(target, dict) and token in target:
                target = target[token]
            elif isinstance(target, list) and re.fullmatch(r"0|[1-9][0-9]*", token) and int(token) < len(target):
                positional_arrays.add(id(target))
                target = target[int(token)]
            else:
                invalid(path, "unresolvable local reference")
        if not isinstance(target, (dict, bool)):
            invalid(path, "reference target must be a schema object or boolean")
        return target

    def walk(node: Any, path: str) -> None:
        if isinstance(node, bool):
            return
        if not isinstance(node, dict) or any(not isinstance(key, str) for key in node):
            invalid(path, "must be a schema object or boolean")
        if id(node) in seen:
            return
        seen.add(id(node))
        if path != "inputSchema" and "$id" in node:
            invalid(f"{path}.$id", "nested resource identifiers are unsupported")
        for key, value in node.items():
            field = f"{path}.{key}"
            if key == "type":
                if isinstance(value, list):
                    strings(value, field, nonempty=True)
                    names = value
                elif isinstance(value, str):
                    names = [value]
                else:
                    invalid(field, "must be a JSON Schema type or unique nonempty type list")
                if any(name not in _MCP_SCHEMA_TYPES for name in names):
                    invalid(field, "must use JSON Schema type names")
            elif key in _MCP_SCHEMA_MAP_KEYS or key in ("dependentRequired", "dependencies"):
                if not isinstance(value, dict) or any(not isinstance(name, str) for name in value):
                    invalid(field, "must be a map with string keys")
                for name, child in value.items():
                    child_path = f"{field}.{name}"
                    if key == "dependentRequired" or key == "dependencies" and isinstance(child, list):
                        strings(child, child_path)
                    else:
                        walk(child, child_path)
            elif key in _MCP_SCHEMA_SETS or key == "prefixItems" or key == "items" and isinstance(value, list):
                if not isinstance(value, list) or not value:
                    invalid(field, "must be a nonempty schema list")
                for index, child in enumerate(value):
                    walk(child, f"{field}[{index}]")
            elif key in _MCP_SUBSCHEMA_KEYS:
                walk(value, field)
            elif key == "required":
                strings(value, field)
            elif key == "enum":
                if (not isinstance(value, list) or not value
                        or any(_same_json_value(item, prior) for index, item in enumerate(value) for prior in value[:index])):
                    invalid(field, "must be a nonempty list of unique JSON values")
            elif key in _MCP_COUNT_KEYS:
                # JSON Schema integers include integral JSON numbers such as 0.0.
                if not _is_number(value) or value < 0 or isinstance(value, float) and not value.is_integer():
                    invalid(field, "must be a nonnegative integer")
            elif key in _MCP_NUMBER_KEYS:
                if not _is_number(value) or key == "multipleOf" and value <= 0:
                    invalid(field, "must be a number" + (" greater than zero" if key == "multipleOf" else ""))
            elif key == "uniqueItems":
                if not isinstance(value, bool):
                    invalid(field, "must be a boolean")
            elif key in _MCP_STRING_KEYS:
                if not isinstance(value, str):
                    invalid(field, "must be a string")
            elif key == "$ref":
                walk(reference_target(value, field), field)
            elif key in ("$dynamicRef", "$recursiveRef"):
                invalid(field, "dynamic and recursive reference keywords are unsupported; use local $ref")

    collect_non_schema(schema, ())
    walk(schema, "inputSchema")
    return positional_arrays


def _normalize_mcp_schema(schema: Any, *, positional_arrays: set[int] | None = None) -> Any:
    """Normalize schema maps and semantic sets; literal/positional arrays stay ordered.

    Traversal is schema-aware: a property named 'description' or 'required' is
    not documentation/a set, and enum/const/default objects are data, not schemas.
    Defaults are pinned here, unlike the backward-compatible OpenAPI gate.
    """
    if positional_arrays is None:
        schema = _detach_mcp_schema(schema)
        positional_arrays = _validate_mcp_schema(schema)
    if isinstance(schema, bool):
        return schema
    if not isinstance(schema, dict) or any(not isinstance(key, str) for key in schema):
        raise ValueError("schema must be an object or boolean")
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _MCP_SCHEMA_DOC_KEYS:
            continue
        if key in _MCP_SCHEMA_MAP_KEYS:
            if not isinstance(value, dict):
                raise ValueError(f"{key} must be a schema map")
            value = {name: _normalize_mcp_schema(child, positional_arrays=positional_arrays)
                     for name, child in value.items()}
        elif key in _MCP_SCHEMA_SETS:
            if not isinstance(value, list) or not value:
                raise ValueError(f"{key} must be a nonempty schema list")
            # Do not deduplicate oneOf or reorder pointer-addressed positions.
            positional = id(value) in positional_arrays
            value = [_normalize_mcp_schema(child, positional_arrays=positional_arrays) for child in value]
            if not positional:
                value.sort(key=_json_key)
        elif key == "prefixItems" or (key == "items" and isinstance(value, list)):
            if not isinstance(value, list):
                raise ValueError(f"{key} must be a schema list")
            value = [_normalize_mcp_schema(child, positional_arrays=positional_arrays) for child in value]
        elif key in _MCP_SUBSCHEMA_KEYS:
            value = _normalize_mcp_schema(value, positional_arrays=positional_arrays)
        elif key == "type" and not isinstance(value, (str, list)):
            raise ValueError("type must be a string or list")
        elif key in ("required", "enum") or (key == "type" and isinstance(value, list)):
            if not isinstance(value, list):
                raise ValueError(f"{key} must be a list")
            if key != "enum" and any(not isinstance(item, str) for item in value):
                raise ValueError(f"{key} entries must be strings")
            value = sorted(value, key=_json_key)
        elif key == "dependentRequired":
            if not isinstance(value, dict) or any(
                not isinstance(items, list) or any(not isinstance(item, str) for item in items)
                for items in value.values()
            ):
                raise ValueError("dependentRequired must map to string lists")
            value = {name: sorted(items) for name, items in value.items()}
        elif key == "dependencies":
            if not isinstance(value, dict):
                raise ValueError("dependencies must be a schema/string-list map")
            value = {name: sorted(child) if isinstance(child, list) else _normalize_mcp_schema(
                child, positional_arrays=positional_arrays) for name, child in value.items()}
        out[key] = value
    # Round-trip to detach data and produce deterministic key order at every depth.
    return json.loads(_json_key(out))


def _is_mcp_route(route: Any) -> bool:
    endpoint = getattr(route, "endpoint", None)
    path = getattr(route, "path", "")
    # Metadata survives custom endpoints, included-router prefixes and renames.
    # Prefix discovery also pins uninstrumented transports and old deletions.
    return (hasattr(endpoint, "__mcp_contract__") or getattr(endpoint, "__mcp_route__", False)
            or isinstance(path, str) and (path == "/mcp" or path.startswith("/mcp/")))


def _route_map(app: Any) -> dict[tuple[str, str, str], Any]:
    import fastapi.routing

    routes: dict[tuple[str, str, str], Any] = {}
    # Recent FastAPI retains included routers lazily; older versions flatten on
    # include_router. Use the public context iterator to see effective prefixes.
    iterator = getattr(fastapi.routing, "iter_route_contexts", None)
    actual_routes = iterator(app.routes) if iterator is not None else app.routes
    for route in actual_routes:
        if not _is_mcp_route(route):
            continue
        if (not isinstance(route.path, str) or not isinstance(route.name, str)
                or not getattr(route, "methods", None) or any(not isinstance(method, str) for method in route.methods)):
            raise ValueError("MCP route path/name/methods are not observable")
        for method in route.methods:
            key = (method.upper(), route.path, route.name)
            if key in routes:
                raise ValueError(f"duplicate HTTP route: {key}")
            routes[key] = route
    return routes


def _validate_routes(current_routes: dict, candidate_routes: dict, audience: str) -> None:
    removed = sorted(current_routes.keys() - candidate_routes.keys())
    added = sorted(candidate_routes.keys() - current_routes.keys())
    if removed or added:
        _raise(f"{audience} MCP route set changed: removed={removed}; added={added}")


async def _mcp_catalogs(routes: dict, audience: str, generation: str) -> dict:
    catalogs: dict = {}
    for (method, path, name), route in sorted(routes.items()):
        provider = getattr(route.endpoint, "__mcp_contract__", None)
        if method != "POST":
            continue
        label = f"{audience} {generation} MCP {method} {path} {name}"
        if not callable(provider):
            _raise(f"{label}: contract collector missing")
        try:
            surface = await asyncio.wait_for(provider(), timeout=10)
        except Exception as exc:
            # Service exceptions can contain credentials/paths/user data.
            _raise(f"{label}: contract collection failed ({type(exc).__name__})")
        if not isinstance(surface, dict):
            _raise(f"{label}: catalog surface must be an object")
        for catalog, tools in surface.items():
            if not isinstance(catalog, str) or not catalog or not isinstance(tools, list):
                _raise(f"{label}: catalog must have a nonempty name and tools list")
            indexed: dict[str, Any] = {}
            for index, tool in enumerate(tools):
                if not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or not tool["name"].strip():
                    _raise(f"{label} {catalog}: invalid tool name at index {index}")
                tool_name = tool["name"]
                if tool_name in indexed:
                    _raise(f"{label} {catalog}: duplicate tool name {tool_name}")
                if not isinstance(tool.get("inputSchema"), dict):
                    _raise(f"{label} {catalog} {tool_name}: inputSchema must be an object")
                try:
                    detached = _detach_mcp_schema(tool["inputSchema"])
                    positional_arrays = _validate_mcp_schema(detached)
                    indexed[tool_name] = _normalize_mcp_schema(detached, positional_arrays=positional_arrays)
                except _McpSchemaError as exc:
                    _raise(f"{label} {catalog} {tool_name}: invalid inputSchema at {exc}")
                except Exception as exc:
                    _raise(f"{label} {catalog} {tool_name}: invalid inputSchema at inputSchema ({type(exc).__name__})")
            catalogs[(method, path, name, catalog)] = indexed
    return catalogs


def _schema_differences(current: Any, candidate: Any, path: str = "inputSchema") -> list[str]:
    if type(current) is not type(candidate):
        return [path]
    if isinstance(current, dict):
        differences = [f"{path}.{key}" for key in sorted(current.keys() ^ candidate.keys())]
        for key in sorted(current.keys() & candidate.keys()):
            differences.extend(_schema_differences(current[key], candidate[key], f"{path}.{key}"))
        return differences
    if isinstance(current, list):
        if len(current) != len(candidate):
            return [path]
        return [detail for index, (left, right) in enumerate(zip(current, candidate))
                for detail in _schema_differences(left, right, f"{path}[{index}]")]
    return [] if current == candidate else [path]


def _validate_mcp_catalogs(current: dict, candidate: dict, audience: str) -> None:
    removed_catalogs = sorted(current.keys() - candidate.keys())
    added_catalogs = sorted(candidate.keys() - current.keys())
    if removed_catalogs or added_catalogs:
        _raise(f"{audience} MCP catalog set changed: removed={removed_catalogs}; added={added_catalogs}")
    for key in sorted(current):
        label = f"{audience} MCP {' '.join(key)}"
        left, right = current[key], candidate[key]
        removed = sorted(left.keys() - right.keys())
        added = sorted(right.keys() - left.keys())
        if removed or added:
            _raise(f"{label} tool names changed: removed={removed}; added={added}")
        for name in sorted(left.keys() & right.keys()):
            changes = _schema_differences(left[name], right[name])
            if changes:
                _raise(f"{label} tool {name} schema changed: {', '.join(changes)}")


async def validate_contracts(current: Any, candidate: Any) -> None:
    """Pin real route/MCP surfaces, retaining admin/public OpenAPI compatibility."""
    for attribute, audience in _AUDIENCES:
        try:
            current_routes = _route_map(getattr(current, attribute))
            candidate_routes = _route_map(getattr(candidate, attribute))
        except Exception as exc:
            _raise(f"{audience} route collection failed ({type(exc).__name__})")
        _validate_routes(current_routes, candidate_routes, audience)
        current_catalogs = await _mcp_catalogs(current_routes, audience, "current")
        candidate_catalogs = await _mcp_catalogs(candidate_routes, audience, "candidate")
        _validate_mcp_catalogs(current_catalogs, candidate_catalogs, audience)
        try:
            current_document = _export(current, attribute, audience)
            candidate_document = _export(candidate, attribute, audience)
        except Exception as exc:
            _raise(f"{audience} OpenAPI collection failed ({type(exc).__name__})")
        if audience == "user-only":
            _validate_public_surface(candidate, candidate_document)
        _validate_existing_operations(current_document, candidate_document)
