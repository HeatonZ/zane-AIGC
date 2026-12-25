"""Tests for backward-compatible OpenAPI contract validation."""
from __future__ import annotations

import copy
import types
import unittest
from typing import Any

from backend.hotupdate.contracts import _validate_existing_operations, _validate_public_surface
from backend.hotupdate.snapshot import HotUpdateError


def _doc(
    *,
    method: str = "post",
    path: str = "/api/v1/items",
    op_id: str = "create_item",
    access: str = "authenticated",
    mcp_tool: str | None = None,
    summary: str = "Create item",
    description: str = "Old desc",
    parameters: list[dict[str, Any]] | None = None,
    request_schema: dict[str, Any] | None = None,
    request_required: bool = True,
    response_schema: dict[str, Any] | None = None,
    responses: dict[str, Any] | None = None,
    schemas: dict[str, Any] | None = None,
    extra_ops: list[tuple[str, str, dict[str, Any], dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    op: dict[str, Any] = {
        "operationId": op_id,
        "summary": summary,
        "description": description,
        "responses": responses
        if responses is not None
        else {
            "200": {
                "description": "OK",
                "content": {
                    "application/json": {
                        "schema": response_schema
                        if response_schema is not None
                        else {
                            "type": "object",
                            "properties": {"id": {"type": "string"}, "name": {"type": "string"}},
                            "required": ["id"],
                        }
                    }
                },
            }
        },
    }
    if parameters is not None:
        op["parameters"] = parameters
    if request_schema is not None:
        op["requestBody"] = {
            "required": request_required,
            "content": {"application/json": {"schema": request_schema}},
        }
    meta: dict[str, Any] = {
        "opId": op_id,
        "method": method.upper(),
        "path": path,
        "access": access,
        "summary": summary,
    }
    if mcp_tool is not None:
        meta["mcpTool"] = mcp_tool

    paths: dict[str, Any] = {path: {method: op}}
    metas = [meta]
    for e_path, e_method, e_op, e_meta in extra_ops or ():
        paths.setdefault(e_path, {})[e_method] = e_op
        metas.append(e_meta)

    return {
        "paths": paths,
        "x-zane-operations": metas,
        "components": {"schemas": schemas or {}},
    }


class TestBackwardCompatibleContracts(unittest.TestCase):
    def test_allows_doc_only_changes(self) -> None:
        cur = _doc(summary="Old", description="Old")
        cand = _doc(summary="New", description="Updated description")
        cand["paths"]["/api/v1/items"]["post"]["tags"] = ["items"]
        cand["x-zane-operations"][0]["description"] = "New meta desc"
        _validate_existing_operations(cur, cand)

    def test_allows_new_endpoint_and_new_mcp_tool(self) -> None:
        cur = _doc(mcp_tool=None)
        cand = _doc(
            mcp_tool="create_item",
            extra_ops=[
                (
                    "/api/v1/items/search",
                    "get",
                    {"operationId": "search_items", "responses": {"200": {"description": "ok"}}},
                    {"opId": "search_items", "method": "GET", "path": "/api/v1/items/search", "access": "authenticated"},
                )
            ],
        )
        _validate_existing_operations(cur, cand)

    def test_allows_new_response_fields_and_new_status_codes(self) -> None:
        cur = _doc(
            response_schema={
                "type": "object",
                "properties": {"id": {"type": "string"}},
                "required": ["id"],
            }
        )
        cand = _doc(
            response_schema={
                "type": "object",
                "properties": {"id": {"type": "string"}, "note": {"type": "string"}, "extraReq": {"type": "integer"}},
                "required": ["id", "extraReq"],
            }
        )
        cand["paths"]["/api/v1/items"]["post"]["responses"]["201"] = {"description": "created"}
        _validate_existing_operations(cur, cand)

    def test_allows_new_optional_request_field_and_parameter(self) -> None:
        cur = _doc(
            parameters=[{"in": "query", "name": "limit", "required": False, "schema": {"type": "integer"}}],
            request_schema={
                "type": "object",
                "properties": {"title": {"type": "string"}},
                "required": ["title"],
            },
        )
        cand = _doc(
            parameters=[
                {"in": "query", "name": "limit", "required": False, "schema": {"type": "integer"}},
                {"in": "query", "name": "cursor", "required": False, "schema": {"type": "string"}},
            ],
            request_schema={
                "type": "object",
                "properties": {"title": {"type": "string"}, "tag": {"type": "string"}},
                "required": [],
            },
        )
        _validate_existing_operations(cur, cand)

    def test_allows_input_widening_str_to_nullable_and_enum_expand(self) -> None:
        cur = _doc(
            request_schema={
                "type": "object",
                "properties": {
                    "note": {"type": "string"},
                    "mode": {"type": "string", "enum": ["a", "b"]},
                },
                "required": ["note"],
            }
        )
        cand = _doc(
            request_schema={
                "type": "object",
                "properties": {
                    "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "mode": {"type": "string", "enum": ["a", "b", "c"]},
                },
                "required": ["note"],
            }
        )
        _validate_existing_operations(cur, cand)

    def test_allows_output_enum_narrowing_and_nullable_narrowing(self) -> None:
        cur = _doc(
            response_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["ok", "pending"]},
                    "msg": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                },
                "required": ["status"],
            }
        )
        cand = _doc(
            response_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["ok"]},
                    "msg": {"type": "string"},
                },
                "required": ["status"],
            }
        )
        _validate_existing_operations(cur, cand)

    def test_allows_cyclic_schema_refs(self) -> None:
        cur = _doc(
            response_schema={"$ref": "#/components/schemas/Node"},
            schemas={
                "Node": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "child": {"anyOf": [{"$ref": "#/components/schemas/Node"}, {"type": "null"}]},
                    },
                    "required": ["id"],
                }
            },
        )
        cand = copy.deepcopy(cur)
        cand["components"]["schemas"]["Node"]["properties"]["label"] = {"type": "string"}
        _validate_existing_operations(cur, cand)

    def test_rejects_removed_or_renamed_operation(self) -> None:
        cur = _doc()
        cand = _doc(op_id="create_item_v2")
        with self.assertRaises(HotUpdateError) as ctx:
            _validate_existing_operations(cur, cand)
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")

    def test_rejects_access_change(self) -> None:
        cur = _doc(access="admin")
        cand = _doc(access="authenticated")
        with self.assertRaises(HotUpdateError):
            _validate_existing_operations(cur, cand)

    def test_rejects_mcp_tool_removed_or_renamed(self) -> None:
        cur = _doc(mcp_tool="create_item")
        for new_tool in (None, "create_item_new"):
            with self.subTest(new_tool=new_tool):
                cand = _doc(mcp_tool=new_tool)
                with self.assertRaises(HotUpdateError):
                    _validate_existing_operations(cur, cand)

    def test_rejects_response_field_removed_type_changed_or_required_dropped(self) -> None:
        base = {
            "type": "object",
            "properties": {"id": {"type": "string"}, "count": {"type": "integer"}},
            "required": ["id"],
        }
        cur = _doc(response_schema=base)
        mutations = (
            {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
            {"type": "object", "properties": {"id": {"type": "integer"}, "count": {"type": "integer"}}, "required": ["id"]},
            {"type": "object", "properties": {"id": {"type": "string"}, "count": {"type": "integer"}}, "required": []},
        )
        for bad in mutations:
            with self.subTest(bad=bad):
                with self.assertRaises(HotUpdateError):
                    _validate_existing_operations(cur, _doc(response_schema=bad))

    def test_rejects_request_new_required_optional_to_required_and_narrowing(self) -> None:
        base = {
            "type": "object",
            "properties": {"title": {"type": "string"}, "note": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
            "required": ["title"],
        }
        cur = _doc(request_schema=base)
        mutations = (
            {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "must": {"type": "string"},
                },
                "required": ["title", "must"],
            },
            {
                "type": "object",
                "properties": {"title": {"type": "string"}, "note": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
                "required": ["title", "note"],
            },
            {
                "type": "object",
                "properties": {"title": {"type": "string"}, "note": {"type": "string"}},
                "required": ["title"],
            },
        )
        for bad in mutations:
            with self.subTest(bad=bad):
                with self.assertRaises(HotUpdateError):
                    _validate_existing_operations(cur, _doc(request_schema=bad))

    def test_rejects_new_required_parameter_and_optional_becoming_required(self) -> None:
        cur = _doc(parameters=[{"in": "query", "name": "q", "required": False, "schema": {"type": "string"}}])
        with self.assertRaises(HotUpdateError):
            _validate_existing_operations(
                cur,
                _doc(parameters=[{"in": "query", "name": "q", "required": True, "schema": {"type": "string"}}]),
            )
        with self.assertRaises(HotUpdateError):
            _validate_existing_operations(
                cur,
                _doc(
                    parameters=[
                        {"in": "query", "name": "q", "required": False, "schema": {"type": "string"}},
                        {"in": "query", "name": "must", "required": True, "schema": {"type": "string"}},
                    ]
                ),
            )

    def test_rejects_request_body_additional_properties_closed(self) -> None:
        cur = _doc(request_schema={"type": "object", "properties": {"a": {"type": "string"}}})
        cand = _doc(
            request_schema={"type": "object", "properties": {"a": {"type": "string"}}, "additionalProperties": False}
        )
        with self.assertRaises(HotUpdateError):
            _validate_existing_operations(cur, cand)

    def test_rejects_public_surface_admin_leak_with_path_converter(self) -> None:
        doc = {
            "paths": {
                "/api/v1/code-packages/{package_id}/admin-ui/{asset_path}": {
                    "get": {"operationId": "get_admin_asset", "responses": {"200": {"description": "ok"}}}
                }
            },
            "x-zane-operations": [],
        }
        candidate = types.SimpleNamespace(
            public_app=types.SimpleNamespace(
                state=types.SimpleNamespace(
                    registry=types.SimpleNamespace(
                        operations=[
                            types.SimpleNamespace(
                                op_id="get_admin_asset",
                                method="GET",
                                path="/api/v1/code-packages/{package_id}/admin-ui/{asset_path:path}",
                                access="admin",
                            )
                        ]
                    )
                )
            )
        )
        with self.assertRaises(HotUpdateError) as ctx:
            _validate_public_surface(candidate, doc)
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")


if __name__ == "__main__":
    unittest.main()
