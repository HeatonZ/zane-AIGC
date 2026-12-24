"""Compatibility gates for admin/public API contracts across generations."""
from __future__ import annotations

import json
import re
from typing import Any

from backend.hotupdate.snapshot import HotUpdateError

_AUDIENCES = (("admin_app", "admin"), ("public_app", "user-only"))
_METHODS = frozenset(("get", "post", "put", "patch", "delete", "head", "options"))
_PATH_CONVERTER_RE = re.compile(r"\{([^{}:]+):[^{}]+\}")


def _normalize_openapi_path(path: str) -> str:
    return _PATH_CONVERTER_RE.sub(r"{\1}", path)


def _canonical(value: Any) -> str:
    from fastapi.encoders import jsonable_encoder

    return json.dumps(jsonable_encoder(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _export(bundle: Any, attribute: str, audience: str) -> dict[str, Any]:
    from backend.contracts.openapi import export_openapi

    app = getattr(bundle, attribute)
    return export_openapi(app, app.state.registry, audience=audience)  # type: ignore[arg-type]


def _operation_map(document: dict[str, Any]) -> dict[tuple[str, str, str], dict[str, Any]]:
    operations: dict[tuple[str, str, str], dict[str, Any]] = {}
    for path, path_item in document.get("paths", {}).items():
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


def _collect_schema_refs(node: Any, out: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            out.add(ref.removeprefix("#/components/schemas/"))
        for value in node.values():
            _collect_schema_refs(value, out)
    elif isinstance(node, list):
        for item in node:
            _collect_schema_refs(item, out)


def _referenced_schema_names(document: dict[str, Any], fragment: dict[str, Any]) -> set[str]:
    schemas = document.get("components", {}).get("schemas", {})
    pending: set[str] = set()
    _collect_schema_refs(fragment, pending)
    names: set[str] = set()
    while pending:
        name = pending.pop()
        if name in names:
            continue
        names.add(name)
        schema = schemas.get(name)
        if isinstance(schema, dict):
            _collect_schema_refs(schema, pending)
    return names


def _raise(message: str) -> None:
    raise HotUpdateError(
        code="HOT_UPDATE_CONTRACT_CHANGED",
        message=message,
        stage="contracts",
    )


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

    for key, fragment in current_operations.items():
        if key not in candidate_operations:
            _raise(f"operation removed or renamed: {key[1]} {key[0]} {key[2]}")
        if _canonical(fragment) != _canonical(candidate_operations[key]):
            _raise(f"operation OpenAPI changed: {key[1]} {key[0]} {key[2]}")
        if key not in current_metadata or key not in candidate_metadata:
            _raise(f"operation metadata missing: {key[1]} {key[0]} {key[2]}")
        if _canonical(current_metadata[key]) != _canonical(candidate_metadata[key]):
            _raise(f"operation access/MCP changed: {key[1]} {key[0]} {key[2]}")
        for name in _referenced_schema_names(current_document, fragment):
            if name not in candidate_schemas or name not in current_schemas:
                _raise(f"referenced schema missing: {name}")
            if _canonical(current_schemas[name]) != _canonical(candidate_schemas[name]):
                _raise(f"referenced schema changed: {name}")


def validate_contracts(current: Any, candidate: Any) -> None:
    """Reject removal or mutation of operations exposed by either audience."""
    for attribute, audience in _AUDIENCES:
        current_document = _export(current, attribute, audience)
        candidate_document = _export(candidate, attribute, audience)
        if audience == "user-only":
            _validate_public_surface(candidate, candidate_document)
        _validate_existing_operations(current_document, candidate_document)
