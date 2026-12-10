"""Role-filtered OpenAPI 3.1 exporter and deterministic TypeScript type generator."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI

from .registry import OperationRegistry

Audience = Literal["admin", "user-only"]


def _collect_schema_refs(node: Any, out: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            out.add(ref.removeprefix("#/components/schemas/"))
        for val in node.values():
            _collect_schema_refs(val, out)
    elif isinstance(node, list):
        for item in node:
            _collect_schema_refs(item, out)


def export_openapi(
    app: FastAPI,
    registry: OperationRegistry,
    *,
    audience: Audience = "admin",
) -> dict[str, Any]:
    """Export OpenAPI 3.1 filtered to the target audience from the single OperationRegistry."""
    doc = deepcopy(app.openapi())
    allowed_routes = registry.public_allowed_routes()

    if audience == "user-only":
        filtered_paths: dict[str, Any] = {}
        for path, path_item in doc.get("paths", {}).items():
            kept_methods = {
                method: spec
                for method, spec in path_item.items()
                if (method.upper(), path) in allowed_routes
            }
            if kept_methods:
                filtered_paths[path] = kept_methods
        doc["paths"] = filtered_paths

        all_schemas: dict[str, Any] = doc.get("components", {}).get("schemas", {})
        pending: set[str] = set()
        _collect_schema_refs(filtered_paths, pending)
        kept_names: set[str] = set()
        while pending:
            name = pending.pop()
            if name in kept_names or name not in all_schemas:
                continue
            kept_names.add(name)
            _collect_schema_refs(all_schemas[name], pending)
        if "components" in doc and "schemas" in doc["components"]:
            doc["components"]["schemas"] = {k: v for k, v in all_schemas.items() if k in kept_names}

    ops_meta = [
        {
            "opId": op.op_id,
            "method": op.method,
            "path": op.path,
            "access": op.access,
            "mcpTool": op.mcp_tool,
            "idempotency": op.idempotency,
        }
        for op in registry.operations
        if audience == "admin" or op.access in ("public", "authenticated")
    ]
    doc["x-zane-audience"] = audience
    doc["x-zane-operations"] = ops_meta
    return doc


def _ts_type(schema: dict[str, Any]) -> str:
    if "$ref" in schema:
        return schema["$ref"].rsplit("/", 1)[-1]
    if "enum" in schema:
        return " | ".join(json.dumps(v) for v in schema["enum"])
    if "const" in schema:
        return json.dumps(schema["const"])
    if "anyOf" in schema:
        return " | ".join(_ts_type(sub) for sub in schema["anyOf"])
    if "oneOf" in schema:
        return " | ".join(_ts_type(sub) for sub in schema["oneOf"])
    kind = schema.get("type")
    if isinstance(kind, list):
        return " | ".join(_ts_type({**schema, "type": item}) for item in kind)
    if kind == "string":
        return "string"
    if kind in ("integer", "number"):
        return "number"
    if kind == "boolean":
        return "boolean"
    if kind == "null":
        return "null"
    if kind == "array":
        item_ts = _ts_type(schema.get("items", {}))
        return f"Array<{item_ts}>"
    if kind == "object":
        props = schema.get("properties")
        if not props:
            addl = schema.get("additionalProperties")
            if isinstance(addl, dict):
                return f"Record<string, {_ts_type(addl)}>"
            return "Record<string, unknown>"
        required = set(schema.get("required", ()))
        parts = []
        for prop_name, prop_schema in props.items():
            opt = "" if prop_name in required else "?"
            parts.append(f"{prop_name}{opt}: {_ts_type(prop_schema)}")
        return "{ " + "; ".join(parts) + " }"
    return "unknown"


def generate_typescript_types(openapi_doc: dict[str, Any]) -> str:
    """Deterministically generate TypeScript schema interfaces from OpenAPI components.schemas."""
    schemas: dict[str, Any] = openapi_doc.get("components", {}).get("schemas", {})
    lines = [
        "// Auto-generated from backend OpenAPI 3.1 single-source contract. Do not edit by hand.",
        f"// Audience: {openapi_doc.get('x-zane-audience', 'admin')}",
        "",
    ]
    for name in sorted(schemas):
        schema = schemas[name]
        if schema.get("type") == "object" and "properties" in schema:
            required = set(schema.get("required", ()))
            lines.append(f"export interface {name} {{")
            for prop_name, prop_schema in schema["properties"].items():
                opt = "" if prop_name in required else "?"
                lines.append(f"  {prop_name}{opt}: {_ts_type(prop_schema)};")
            lines.append("}")
            lines.append("")
        else:
            lines.append(f"export type {name} = {_ts_type(schema)};")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export single-source OpenAPI 3.1 or TS contracts.")
    parser.add_argument("--audience", choices=("admin", "user-only"), default="admin")
    parser.add_argument("--format", choices=("json", "ts"), default="json")
    cli = parser.parse_args(argv)

    import tempfile
    from backend.app import create_app
    from backend.core.config import BackendSettings

    root = Path(__file__).resolve().parents[2]
    settings = BackendSettings(
        source_root=root,
        data_dir=Path(tempfile.gettempdir()) / "zane-contract-export-scratch",
        release_id="contract-export",
    )
    app = create_app(settings)
    doc = export_openapi(app, app.state.registry, audience=cli.audience)
    if cli.format == "ts":
        print(generate_typescript_types(doc), end="")
    else:
        print(json.dumps(doc, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
