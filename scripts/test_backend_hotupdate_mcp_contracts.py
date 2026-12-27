"""Behavioral tests of actual route and generation-local MCP contract gates."""
from __future__ import annotations

import copy
import inspect
from itertools import product
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
import httpx
from pydantic import BaseModel

from backend.contracts.registry import OperationRegistry
from backend.core.security import Principal, RequestContext
from backend.hotupdate.contracts import (
    _export, _validate_existing_operations, _validate_public_surface, validate_contracts,
)
from backend.hotupdate.loader import GenerationLoader
from backend.hotupdate.snapshot import HotUpdateError

ROOT = Path(__file__).resolve().parents[1]


class _HttpResponse(BaseModel):
    pass


def _tool(name="echo", schema=None):
    return {"name": name, "description": "documentation", "inputSchema": schema if schema is not None else {
        "type": "object", "properties": {"prompt": {"type": "string", "maxLength": 20}},
        "required": ["prompt"], "additionalProperties": False,
    }}


def _app(tools=None, *, catalogs=None):
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.state.registry = OperationRegistry()
    app.state.public_user_only = False

    async def mcp_post():
        return {}

    async def collect():
        return catalogs if catalogs is not None else {"base": [_tool()] if tools is None else tools}

    mcp_post.__mcp_contract__ = collect
    app.add_api_route("/mcp/test", mcp_post, methods=["POST"], include_in_schema=False)
    return app


def _bundle(app):
    return SimpleNamespace(admin_app=app, public_app=app)


def _register_http(app, *, op_id="new_http", path="/api/v1/new_http", access="authenticated"):
    async def handler(_ctx):
        return _HttpResponse()

    async def resolve(_req):
        return RequestContext(request_id="test", principal=Principal("u", "User", "user", True))

    app.state.registry.operation(op_id=op_id, method="GET", path=path, access=access,
                                 summary="HTTP only", response_model=_HttpResponse)(handler)
    app.state.registry.mount_fastapi(app, resolve)


async def _validate(cur, cand):
    # Old gate is sync; preserve behavioral assertion failures in the red run.
    result = validate_contracts(_bundle(cur), _bundle(cand))
    if inspect.isawaitable(result):
        await result


class McpContractGateTests(unittest.IsolatedAsyncioTestCase):
    async def assert_drift(self, cur, cand, *details):
        with self.assertRaises(HotUpdateError) as caught:
            await _validate(cur, cand)
        self.assertEqual(caught.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")
        self.assertEqual(caught.exception.stage, "contracts")
        for detail in details:
            self.assertIn(detail, caught.exception.message)

    async def test_hidden_routes_method_path_name_and_addition_rejected(self):
        for mutation, detail in (("method", "GET"), ("path", "/mcp/changed"), ("name", "renamed"), ("added", "/mcp/hidden")):
            with self.subTest(mutation=mutation):
                cur, cand = _app(), _app()
                if mutation == "method":
                    cand.routes[0].methods = {"GET"}
                elif mutation == "path":
                    cand.routes[0].path = "/mcp/changed"
                elif mutation == "name":
                    cand.routes[0].name = "renamed"
                else:
                    async def hidden():
                        return {}
                    cand.add_api_route("/mcp/hidden", hidden, methods=["GET"], include_in_schema=False)
                await self.assert_drift(cur, cand, "route", detail)

    async def test_route_removal_and_converter_change_rejected(self):
        cand = _app()
        cand.routes.clear()
        await self.assert_drift(_app(), cand, "route", "removed", "/mcp/test")
        cur, cand = _app(), _app()
        cur.routes[0].path = "/mcp/{rest:path}"
        cand.routes[0].path = "/mcp/{rest}"
        await self.assert_drift(cur, cand, "route", "{rest:path}")

    async def test_authenticated_http_addition_preserves_both_openapi_audiences(self):
        # Reverting MCP-only selection rejects this legitimate additive HTTP operation.
        cur, cand = _app(), _app()
        _register_http(cand)
        route = next(r for r in cand.routes if r.path == "/api/v1/new_http" and "GET" in r.methods)
        self.assertEqual(route.name, "op_new_http")
        for attribute, audience in (("admin_app", "admin"), ("public_app", "user-only")):
            left, right = _export(_bundle(cur), attribute, audience), _export(_bundle(cand), attribute, audience)
            self.assertNotIn("/api/v1/new_http", left["paths"])
            self.assertIn("get", right["paths"]["/api/v1/new_http"])
            entry = next(op for op in right["x-zane-operations"] if op["opId"] == "new_http")
            self.assertEqual(entry["access"], "authenticated")
            self.assertIsNone(entry["mcpTool"])
            _validate_existing_operations(left, right)
            if audience == "user-only":
                _validate_public_surface(_bundle(cand), right)
        await _validate(cur, cand)

    async def test_non_mcp_hidden_routes_and_similar_prefix_are_not_frozen(self):
        # Prefix-only mistakes also over-freeze /mcpish; metadata-free HTTP is not MCP.
        for path in ("/hidden", "/mcpish", "/api/v1/mcp-helper"):
            with self.subTest(path=path):
                cur, cand = _app(), _app()
                async def hidden():
                    return {}
                cand.add_api_route(path, hidden, methods=["GET"], include_in_schema=False)
                await _validate(cur, cand)

    async def test_existing_http_removal_and_access_change_still_rejected(self):
        for change, detail in (("remove", "operation removed"), ("access", "metadata access")):
            with self.subTest(change=change):
                cur, cand = _app(), _app()
                _register_http(cur, op_id="stable", path="/api/v1/stable")
                _register_http(cand, op_id="stable", path="/api/v1/stable",
                               access="admin" if change == "access" else "authenticated")
                if change == "remove":
                    cand.routes[:] = [route for route in cand.routes if route.path != "/api/v1/stable"]
                await self.assert_drift(cur, cand, detail, "stable")

    async def test_mcp_renaming_outside_prefix_and_custom_metadata_remain_strict(self):
        # Removing prefix/collector discovery loses a renamed/custom MCP surface.
        cur, cand = _app(), _app()
        cand.routes[0].path = "/rpc/renamed"
        cand.routes[0].name = "new_endpoint_name"
        await self.assert_drift(cur, cand, "route", "removed", "/mcp/test", "/rpc/renamed")
        cur, cand = _app(), _app()
        for app in (cur, cand):
            app.routes[0].path = "/rpc/custom"
            app.routes[0].name = "endpoint_not_named_mcp"
        await _validate(cur, cand)
        cand.routes[0].name = "another_name"
        await self.assert_drift(cur, cand, "route", "endpoint_not_named_mcp", "another_name")
        cur, cand = _app(), _app()
        for app in (cur, cand):
            app.routes[0].path = "/rpc/custom"
            app.routes[0].name = "endpoint_not_named_mcp"
        cand.routes[0].endpoint.__mcp_contract__ = None
        await self.assert_drift(cur, cand, "candidate", "/rpc/custom", "collector missing")
        # Even an uninstrumented renamed MCP deletion must not disappear from current.
        cur, cand = _app(), _app()
        del cand.routes[0].endpoint.__mcp_contract__
        cand.routes[0].path = "/rpc/unmarked"
        await self.assert_drift(cur, cand, "route", "removed", "/mcp/test")

    async def test_only_new_tool_rejected(self):
        await self.assert_drift(_app(), _app([_tool(), _tool("new_tool")]), "added=['new_tool']")

    async def test_duplicate_tool_names_and_invalid_schema_have_details(self):
        await self.assert_drift(_app(), _app([_tool(), _tool()]), "duplicate tool name echo", "base")
        await self.assert_drift(_app(), _app([{"name": "bad", "inputSchema": {"properties": []}}]), "bad", "invalid inputSchema")
        # Bad current catalogs must be rejected too, not treated as an empty baseline.
        await self.assert_drift(_app([_tool(), _tool()]), _app(), "current", "duplicate tool")

    async def test_included_router_prefix_is_effective_route_contract(self):
        from fastapi import APIRouter
        async def endpoint():
            return {}
        endpoint.__mcp_route__ = True
        router = APIRouter()
        router.add_api_route("/hidden", endpoint, methods=["GET"], include_in_schema=False)
        cur, cand = _app(), _app()
        cur.include_router(router, prefix="/left")
        cand.include_router(router, prefix="/right")
        await self.assert_drift(cur, cand, "/left/hidden", "/right/hidden")

    async def test_tool_names_renamed_removed_and_added_rejected(self):
        for tools, detail in (([_tool("other")], "other"), ([], "removed"), ([_tool(), _tool("new_tool")], "added")):
            with self.subTest(detail=detail):
                await self.assert_drift(_app(), _app(tools), "MCP", "/mcp/test", detail)

    async def test_schema_changes_are_strict_and_have_field_detail(self):
        for key, value in (("maxLength", 21), ("type", "integer"), ("default", "hello")):
            cand = _tool()
            cand["inputSchema"]["properties"]["prompt"][key] = value
            await self.assert_drift(_app(), _app([cand]), "echo", "inputSchema", key)
        cand = _tool()
        cand["inputSchema"]["required"] = []
        await self.assert_drift(_app(), _app([cand]), "required")
        cand = _tool()
        cand["inputSchema"]["properties"]["optional"] = {"type": "string"}
        await self.assert_drift(_app(), _app([cand]), "optional")

    async def test_review_invalid_schemas_fail_closed_in_each_generation(self):
        # Skipping declaration validation accepts all five identical bad baselines.
        cases = [
            ({"type": "object", "properties": {"prompt": {"type": "banana"}}}, "properties.prompt.type"),
            ({"type": "object", "properties": {"prompt": {"type": []}}}, "properties.prompt.type"),
            ({"type": "object", "properties": {"prompt": {"type": "string", "minLength": -1}}}, "properties.prompt.minLength"),
            ({"type": "object", "required": ["prompt", "prompt"]}, "inputSchema.required"),
            ({"type": "object", "properties": {"refs": {"type": "array", "maxItems": "bad"}}}, "properties.refs.maxItems"),
        ]
        for schema, field in cases:
            for generation in ("both", "current", "candidate"):
                with self.subTest(field=field, generation=generation):
                    left = schema if generation != "candidate" else {}
                    right = schema if generation != "current" else {}
                    await self.assert_drift(_app([_tool(schema=left)]), _app([_tool(schema=right)]),
                                            "admin", "current" if generation == "both" else generation,
                                            "/mcp/test", "base", "echo", "invalid inputSchema", field)

    async def test_legal_schema_boundaries_and_literal_values_are_accepted(self):
        # Treating literals as schemas, or requiring positive rather than nonnegative counts, over-rejects these.
        literal = {"type": "banana", "required": ["x", "x"], "minLength": -1,
                   "$ref": "not-a-schema-ref", "properties": {"anything": []}}
        cases = [
            {"type": ["string", "null"], "minLength": 0, "maxLength": 0, "required": []},
            {"type": "array", "minItems": 0, "maxItems": 0, "minContains": 0, "maxContains": 0,
             "items": False, "contains": True, "uniqueItems": True},
            {"type": "number", "minimum": -5, "maximum": -1, "exclusiveMinimum": -9,
             "exclusiveMaximum": -0.5, "multipleOf": 0.125},
            {"properties": {"description": True, "required": False}, "required": ["undeclared"],
             "minProperties": 0, "maxProperties": 0, "additionalProperties": False,
             "patternProperties": {"^x": {"type": "integer"}}, "propertyNames": True,
             "dependentRequired": {"x": [], "y": ["x", "z"]}, "dependentSchemas": {"x": False}},
            {"anyOf": [True, {"type": "string"}], "allOf": [False, {}], "oneOf": [True, True],
             "not": False, "if": True, "then": False, "else": {}, "unevaluatedProperties": True,
             "unevaluatedItems": False, "contentSchema": True},
            {"type": "array", "items": [True, {"type": "string"}], "additionalItems": False},
            {"type": "array", "prefixItems": [False, {"type": "integer"}], "items": True},
            {"default": literal, "const": [literal, ["z", "a"]], "enum": [["z", "a"], literal, None],
             "examples": [literal], "x-extension": literal},
            {"minimum": 3, "maximum": -3, "minLength": 2, "maxLength": 1},
        ]
        for schema in cases:
            with self.subTest(schema=schema):
                await _validate(_app([_tool(schema=schema)]), _app([_tool(schema=copy.deepcopy(schema))]))
        ordered = {"dependentRequired": {"a": ["b", "c"]},
                   "dependencies": {"x": ["y", "z"], "y": {"required": ["a", "b"]}}}
        reordered = {"dependencies": {"y": {"required": ["b", "a"]}, "x": ["z", "y"]},
                     "dependentRequired": {"a": ["c", "b"]}}
        await _validate(_app([_tool(schema=ordered)]), _app([_tool(schema=reordered)]))

    async def test_supported_keyword_declarations_are_recursively_validated(self):
        # Omitting any supported keyword branch or only validating the root loses its field-specific rejection.
        cases = [
            ({"type": ["string", "string"]}, "inputSchema.type"),
            ({"type": ["string", "banana"]}, "inputSchema.type"),
            ({"type": ["string", False]}, "inputSchema.type"),
            ({"required": [1]}, "inputSchema.required"),
            ({"enum": []}, "inputSchema.enum"),
            ({"enum": [{"a": 1}, {"a": 1.0}]}, "inputSchema.enum"),
            ({"dependentRequired": {"x": ["y", "y"]}}, "dependentRequired.x"),
            ({"dependencies": {"x": ["y", "y"]}}, "dependencies.x"),
            ({"multipleOf": 0}, "inputSchema.multipleOf"),
            ({"minimum": True}, "inputSchema.minimum"),
            ({"exclusiveMaximum": "2"}, "inputSchema.exclusiveMaximum"),
            ({"uniqueItems": 1}, "inputSchema.uniqueItems"),
            ({"pattern": []}, "inputSchema.pattern"),
            ({"properties": []}, "inputSchema.properties"),
            ({"dependentRequired": {"x": {}}}, "dependentRequired.x"),
            ({"dependencies": {"x": "y"}}, "dependencies.x"),
            ({"anyOf": []}, "inputSchema.anyOf"),
            ({"oneOf": [{"properties": {"x": {"type": "banana"}}}]}, "oneOf[0].properties.x.type"),
            ({"allOf": [True, {"maxItems": -1}]}, "allOf[1].maxItems"),
            ({"prefixItems": [{"maxLength": "2"}]}, "prefixItems[0].maxLength"),
            ({"items": [True, {"type": []}]}, "items[1].type"),
            ({"items": "string"}, "inputSchema.items"),
            ({"patternProperties": {"^x": {"required": ["a", "a"]}}}, "patternProperties.^x.required"),
            ({"$defs": {"bad": {"type": "banana"}}}, "$defs.bad.type"),
            ({"definitions": {"bad": {"minLength": -1}}}, "definitions.bad.minLength"),
            ({"dependentSchemas": {"x": {"type": []}}}, "dependentSchemas.x.type"),
            ({"not": {"type": "banana"}}, "not.type"),
            ({"if": {"maxItems": "bad"}}, "if.maxItems"),
            ({"then": {"type": []}}, "then.type"),
            ({"else": {"minLength": -1}}, "else.minLength"),
            ({"additionalProperties": {"type": "banana"}}, "additionalProperties.type"),
            ({"additionalItems": {"minItems": -1}}, "additionalItems.minItems"),
            ({"contains": {"maxLength": "bad"}}, "contains.maxLength"),
            ({"propertyNames": {"type": []}}, "propertyNames.type"),
            ({"unevaluatedProperties": {"type": "banana"}}, "unevaluatedProperties.type"),
            ({"unevaluatedItems": {"minItems": -1}}, "unevaluatedItems.minItems"),
            ({"contentSchema": {"type": "banana"}}, "contentSchema.type"),
        ]
        for keyword in ("minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties", "minContains", "maxContains"):
            for bad in (-1, True, 0.5, "bad"):
                cases.append(({keyword: bad}, f"inputSchema.{keyword}"))
        for schema, field in cases:
            with self.subTest(field=field, schema=schema):
                await self.assert_drift(_app([_tool(schema=schema)]), _app([_tool(schema=copy.deepcopy(schema))]),
                                        "current", "invalid inputSchema", field)
        # JSON equality for enum distinguishes booleans from numbers but not 1 from 1.0.
        for schema in ({"enum": [True, 1, False, 0]}, {"enum": [["a", "b"], ["b", "a"]]}):
            await _validate(_app([_tool(schema=schema)]), _app([_tool(schema=copy.deepcopy(schema))]))

    async def test_document_local_and_recursive_references_are_accepted(self):
        cases = [
            {"$defs": {"node": {"type": "object", "properties": {"next": {"anyOf": [{"$ref": "#/$defs/node"}, {"type": "null"}]}}}},
             "$ref": "#/$defs/node"},
            {"type": "object", "properties": {"next": {"$ref": "#"}}},
            {"$defs": {"a/b~c": {"type": "string"}}, "$ref": "#/$defs/a~1b~0c"},
            {"$defs": {"text value": {"type": "string"}}, "$ref": "#/%24defs/text%20value"},
            {"definitions": {"flag": False}, "$ref": "#/definitions/flag"},
            {"anyOf": [False, {"$ref": "#/anyOf/0"}]},
        ]
        for schema in cases:
            with self.subTest(schema=schema):
                await _validate(_app([_tool(schema=schema)]), _app([_tool(schema=copy.deepcopy(schema))]))

    async def test_unresolvable_unsupported_and_invalid_target_references_fail_closed(self):
        # Resolving without validation, or silently ignoring unavailable refs, treats bad schemas as a baseline.
        cases = [
            ({"$ref": "#/$defs/missing"}, "inputSchema.$ref"),
            ({"$ref": "#/$defs/bad~2escape", "$defs": {}}, "inputSchema.$ref"),
            ({"$ref": 3}, "inputSchema.$ref"),
            ({"$ref": "https://example.invalid/schema"}, "inputSchema.$ref"),
            ({"$ref": "#named_anchor"}, "inputSchema.$ref"),
            ({"$ref": "#/default", "default": [1, 2]}, "inputSchema.$ref"),
            ({"$ref": "#/x-schema", "x-schema": {"type": "banana"}}, "inputSchema.$ref"),
            ({"$dynamicRef": "#node"}, "inputSchema.$dynamicRef"),
            ({"$recursiveRef": "#"}, "inputSchema.$recursiveRef"),
        ]
        for schema, field in cases:
            with self.subTest(schema=schema):
                await self.assert_drift(_app([_tool(schema=schema)]), _app([_tool(schema=copy.deepcopy(schema))]),
                                        "current", "invalid inputSchema", field)

    async def test_invalid_public_schema_has_audience_tool_field_without_value_leak(self):
        schema = {"properties": {"prompt": {"type": "SECRET_BAD_TYPE"}}}
        current = SimpleNamespace(admin_app=_app(), public_app=_app([_tool(schema=schema)]))
        candidate = SimpleNamespace(admin_app=_app(), public_app=_app([_tool(schema=copy.deepcopy(schema))]))
        with self.assertRaises(HotUpdateError) as caught:
            await validate_contracts(current, candidate)
        for detail in ("user-only", "current", "/mcp/test", "base", "echo", "properties.prompt.type"):
            self.assertIn(detail, caught.exception.message)
        self.assertNotIn("SECRET_BAD_TYPE", caught.exception.message)

    async def test_normalization_ignores_only_semantic_set_order_and_documentation(self):
        schema = {"type": "object", "properties": {
            "a": {"type": ["string", "null"], "enum": ["b", "a", None]},
            "b": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
            "c": {"oneOf": [{"const": "a"}, {"const": "b"}]},
            "d": {"allOf": [{"minimum": 1}, {"maximum": 9}]},
        }, "required": ["a", "b"], "description": "old"}
        changed = copy.deepcopy(schema)
        changed["properties"] = dict(reversed(list(changed["properties"].items())))
        for field, keyword in (("a", "type"), ("a", "enum"), ("b", "anyOf"), ("c", "oneOf"), ("d", "allOf")):
            changed["properties"][field][keyword].reverse()
        changed["required"].reverse()
        changed["description"] = "new"
        left = [_tool("z", schema), _tool("a")]
        right = [_tool("a"), _tool("z", changed)]
        right[0]["description"] = "changed tool doc"
        await _validate(_app(left), _app(right))

    async def test_positional_and_literal_arrays_not_sorted(self):
        cases = [
            {"type": "array", "prefixItems": [{"type": "string"}, {"type": "integer"}]},
            {"type": "array", "items": [{"type": "string"}, {"type": "integer"}]},
            {"type": "array", "default": ["a", "b"]},
            {"type": "array", "const": ["a", "b"]},
            {"type": "array", "enum": [["a", "b"], ["c"]]},
            {"type": "object", "default": {"required": ["a", "b"], "description": "literal"}},
            {"type": "object", "properties": {"description": {"type": "string"}, "required": {"type": "array", "default": ["a", "b"]}}},
        ]
        for schema in cases:
            with self.subTest(schema=schema):
                changed = copy.deepcopy(schema)
                if "prefixItems" in changed:
                    changed["prefixItems"].reverse()
                elif "items" in changed:
                    changed["items"].reverse()
                elif "enum" in changed:
                    changed["enum"][0].reverse()
                elif "const" in changed:
                    changed["const"].reverse()
                elif "default" in changed and isinstance(changed["default"], list):
                    changed["default"].reverse()
                elif "default" in changed:
                    changed["default"]["description"] = "changed literal"
                else:
                    changed["properties"]["description"]["type"] = "integer"
                await self.assert_drift(_app([_tool(schema=schema)]), _app([_tool(schema=changed)]), "inputSchema")

    async def test_empty_catalogs_are_valid_but_catalog_addition_removal_rejected(self):
        await _validate(_app([]), _app([]))
        await _validate(_app(catalogs={}), _app(catalogs={}))
        await self.assert_drift(_app(catalogs={}), _app(catalogs={"package:p": []}), "catalog", "package:p")
        await self.assert_drift(_app(catalogs={"package:p": []}), _app(catalogs={}), "catalog", "package:p")

    async def test_invalid_duplicate_missing_and_exception_fail_closed(self):
        for bad in (None, {}, "tools", [_tool(), _tool()], [{"name": "", "inputSchema": {}}], [{"name": "x"}], [_tool(schema={"default": float("nan")})]):
            cand = _app(catalogs={"base": bad})
            with self.subTest(bad=bad):
                await self.assert_drift(_app(), cand, "MCP")
        cand = _app()
        del cand.routes[0].endpoint.__mcp_contract__
        await self.assert_drift(_app(), cand, "MCP", "collector")
        cand = _app()
        async def broken():
            raise ValueError("SECRET should not leak")
        cand.routes[0].endpoint.__mcp_contract__ = broken
        with self.assertRaises(HotUpdateError) as caught:
            await _validate(_app(), cand)
        self.assertIn("ValueError", caught.exception.message)
        self.assertNotIn("SECRET", caught.exception.message)

    async def test_public_app_checked_independently(self):
        current = SimpleNamespace(admin_app=_app(), public_app=_app())
        candidate = SimpleNamespace(admin_app=_app(), public_app=_app([_tool("leak")]))
        with self.assertRaises(HotUpdateError) as caught:
            result = validate_contracts(current, candidate)
            if inspect.isawaitable(result):
                await result
        self.assertIn("user-only", caught.exception.message)

    async def test_hash_seed_stability(self):
        code = '''import json
from backend.hotupdate.contracts import _normalize_mcp_schema
schema = {"type": list({"object", "null"}), "required": list({"a", "b"}),
"properties": {k: {"type": "string"} for k in {"a", "b"}}}
print(json.dumps(_normalize_mcp_schema(schema), sort_keys=True))'''
        outputs = []
        for seed in ("1", "7", "99"):
            result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT,
                                    env={**os.environ, "PYTHONHASHSEED": seed}, capture_output=True, text=True, check=True)
            outputs.append(result.stdout)
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(outputs[1], outputs[2])


class McpBlockFollowupTests(unittest.IsolatedAsyncioTestCase):
    async def assert_bundle_drift(self, current, candidate, *details):
        with self.assertRaises(HotUpdateError) as caught:
            await validate_contracts(current, candidate)
        self.assertEqual(caught.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")
        self.assertEqual(caught.exception.stage, "contracts")
        for detail in details:
            self.assertIn(detail, caught.exception.message)

    async def assert_schema_invalid(self, schema, field, *, side="both", attribute="admin_app"):
        current = SimpleNamespace(admin_app=_app(), public_app=_app())
        candidate = SimpleNamespace(admin_app=_app(), public_app=_app())
        if side in ("both", "current"):
            setattr(current, attribute, _app([_tool(schema=copy.deepcopy(schema))]))
        if side in ("both", "candidate"):
            setattr(candidate, attribute, _app([_tool(schema=copy.deepcopy(schema))]))
        await self.assert_bundle_drift(
            current, candidate, "admin" if attribute == "admin_app" else "user-only",
            "current" if side != "candidate" else "candidate", "/mcp/test", "base", "echo",
            "invalid inputSchema", field,
        )

    async def test_http_addition_is_accepted_in_each_audience_independently(self):
        # Reintroducing all-HTTP route freezing rejects either legal entry independently.
        for attribute, audience in (("admin_app", "admin"), ("public_app", "user-only")):
            with self.subTest(audience=audience):
                current = SimpleNamespace(admin_app=_app(), public_app=_app())
                candidate = SimpleNamespace(admin_app=_app(), public_app=_app())
                _register_http(getattr(candidate, attribute))
                left, right = _export(current, attribute, audience), _export(candidate, attribute, audience)
                _validate_existing_operations(left, right)
                if audience == "user-only":
                    _validate_public_surface(candidate, right)
                try:
                    await validate_contracts(current, candidate)
                except HotUpdateError as exc:
                    self.fail(f"compatible {audience} HTTP addition rejected: {exc.message}")

    async def test_ordinary_http_route_name_is_not_an_mcp_identity(self):
        # A HTTP-only function name is not its stable OpenAPI operationId.
        current, candidate = _app(), _app()
        for app in (current, candidate):
            _register_http(app, op_id="stable", path="/api/v1/stable")
        route = next(r for r in candidate.routes if r.path == "/api/v1/stable")
        route.name = "renamed_http_handler"
        await _validate(current, candidate)

    async def test_five_identical_invalid_review_schemas_fail_closed(self):
        # Skipping declaration validation trusts an equally malformed current catalog.
        cases = (
            ({"type": "object", "properties": {"prompt": {"type": "banana"}}}, "properties.prompt.type"),
            ({"type": "object", "properties": {"prompt": {"type": []}}}, "properties.prompt.type"),
            ({"type": "object", "properties": {"prompt": {"type": "string", "minLength": -1}}}, "properties.prompt.minLength"),
            ({"type": "object", "required": ["prompt", "prompt"]}, "inputSchema.required"),
            ({"type": "object", "properties": {"refs": {"type": "array", "maxItems": "bad"}}}, "properties.refs.maxItems"),
        )
        for attribute, (schema, field) in product(("admin_app", "public_app"), cases):
            with self.subTest(attribute=attribute, field=field, schema=schema):
                await self.assert_schema_invalid(schema, field, attribute=attribute)

    async def test_single_invalid_generation_is_not_hidden_by_schema_differences(self):
        # Validating only one generation, or merely comparing, loses the invalid-side coordinate.
        cases = (
            ({"type": "object", "properties": {"prompt": {"type": "banana"}}}, "properties.prompt.type"),
            ({"type": "object", "properties": {"prompt": {"type": []}}}, "properties.prompt.type"),
            ({"type": "object", "properties": {"prompt": {"type": "string", "minLength": -1}}}, "properties.prompt.minLength"),
            ({"type": "object", "required": ["prompt", "prompt"]}, "inputSchema.required"),
            ({"type": "object", "properties": {"refs": {"type": "array", "maxItems": "bad"}}}, "properties.refs.maxItems"),
        )
        for attribute, side, (schema, field) in product(("admin_app", "public_app"), ("current", "candidate"), cases):
            with self.subTest(attribute=attribute, side=side, field=field):
                await self.assert_schema_invalid(schema, field, side=side, attribute=attribute)

    async def test_invalid_subschemas_are_checked_recursively_with_coordinates(self):
        # A root-only validator misses declaration errors inside maps and positional/combinator arrays.
        for keyword in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"):
            with self.subTest(keyword=keyword):
                await self.assert_schema_invalid({keyword: {"nested": {"type": "banana"}}}, f"{keyword}.nested.type")
        for keyword in ("anyOf", "oneOf", "allOf", "prefixItems", "items"):
            with self.subTest(keyword=keyword):
                await self.assert_schema_invalid({keyword: [True, {"type": "banana"}]}, f"{keyword}[1].type")
        for keyword in ("items", "additionalProperties", "unevaluatedProperties", "unevaluatedItems",
                        "contains", "propertyNames", "not", "if", "then", "else", "additionalItems"):
            with self.subTest(keyword=keyword):
                await self.assert_schema_invalid({keyword: {"type": "banana"}}, f"{keyword}.type")

    async def test_invalid_keyword_shapes_and_local_references_have_field_detail(self):
        # Dropping keyword/ref checks makes identical invalid catalogs pass or loses the field.
        cases = (
            ({"type": ["string", "string"]}, "type"),
            ({"type": ["string", 1]}, "type"),
            ({"type": True}, "type"),
            ({"required": ["x", 1]}, "required"),
            ({"required": "x"}, "required"),
            ({"dependentRequired": {"x": ["y", "y"]}}, "dependentRequired.x"),
            ({"dependentRequired": {"x": "y"}}, "dependentRequired.x"),
            ({"minItems": True}, "minItems"),
            ({"minProperties": -1}, "minProperties"),
            ({"maxLength": 1.5}, "maxLength"),
            ({"minimum": "bad"}, "minimum"),
            ({"exclusiveMaximum": False}, "exclusiveMaximum"),
            ({"multipleOf": 0}, "multipleOf"),
            ({"uniqueItems": "yes"}, "uniqueItems"),
            ({"properties": {"x": []}}, "properties.x"),
            ({"prefixItems": {}}, "prefixItems"),
            ({"prefixItems": []}, "prefixItems"),
            ({"items": []}, "items"),
            ({"anyOf": []}, "anyOf"),
            ({"$ref": "#/$defs/missing"}, "$ref"),
            ({"$ref": "https://invalid.example/schema"}, "$ref"),
            ({"$ref": 1}, "$ref"),
            ({"$defs": {"x": 1}, "$ref": "#/$defs/x"}, "$defs.x"),
            ({"$defs": {"x": {}}, "$ref": "#/$defs/~2x"}, "$ref"),
        )
        for schema, field in cases:
            with self.subTest(schema=schema, field=field):
                await self.assert_schema_invalid(schema, "inputSchema." + field)

    async def test_legal_schema_boundaries_refs_and_literal_data_remain_valid(self):
        # Treating literal/extension objects as schemas, or requiring positive counts, over-rejects.
        literal = {"type": "banana", "required": ["x", "x"], "minLength": -1,
                   "description": "literal", "nested": ["b", "a"]}
        cases = (
            {},
            {"type": ["string", "null"], "minLength": 0, "maxLength": 0},
            {"type": "array", "minItems": 0, "maxItems": 0, "minContains": 0, "maxContains": 0},
            {"minLength": 0.0, "maxLength": 1.0, "minItems": -0.0, "maxItems": 2.0,
             "minProperties": 0.0, "maxProperties": 1.0, "minContains": 0.0, "maxContains": 1.0},
            {"type": "object", "required": [], "minProperties": 0, "maxProperties": 0,
             "dependentRequired": {"x": []}},
            {"type": "number", "minimum": -2.5, "maximum": -1, "exclusiveMinimum": -3,
             "exclusiveMaximum": 0, "multipleOf": 0.5},
            {"properties": {"x": True, "y": False}, "additionalProperties": False,
             "not": False, "if": True, "then": {}, "else": False, "unevaluatedProperties": True},
            {"type": "array", "items": [True, {"type": "string"}], "additionalItems": False},
            {"type": "array", "prefixItems": [False, {"type": "integer"}], "items": True},
            {"type": "array", "prefixItems": [{"type": "string"}], "$ref": "#/prefixItems/0"},
            {"properties": {"x": {"type": "string"}}, "$ref": "#/properties/x"},
            {"anyOf": [True, {"type": "string"}], "oneOf": [False, {}], "allOf": [{}, True]},
            {"default": literal, "const": literal, "enum": [literal, ["b", "a"], None], "x-data": literal},
            {"$defs": {"Node": {"type": "object", "properties": {"next": {"$ref": "#/$defs/Node"}}}},
             "$ref": "#/$defs/Node"},
            {"definitions": {"a/b~c": {"type": "string"}}, "$ref": "#/definitions/a~1b~0c"},
            {"$defs": {"with space": {"type": "string"}}, "$ref": "#/$defs/with%20space"},
            {"properties": {"self": {"$ref": "#"}}},
        )
        for schema in cases:
            with self.subTest(schema=schema):
                await _validate(_app([_tool(schema=schema)]), _app([_tool(schema=copy.deepcopy(schema))]))

    async def test_references_make_combinator_indices_positional(self):
        # Sorting a pointer-addressed combinator hides a real change of its referenced target.
        for keyword in ("anyOf", "oneOf", "allOf"):
            with self.subTest(keyword=keyword):
                schema = {keyword: [{"type": "string"}, {"type": "integer"}], "$ref": f"#/{keyword}/0"}
                changed = copy.deepcopy(schema)
                changed[keyword].reverse()
                await _validate(_app([_tool(schema=schema)]), _app([_tool(schema=copy.deepcopy(schema))]))
                await self.assert_bundle_drift(_bundle(_app([_tool(schema=schema)])),
                                               _bundle(_app([_tool(schema=changed)])), f"inputSchema.{keyword}")
        schema = {"properties": {"prompt": {"anyOf": [{"minLength": 1}, {"maxLength": 20}]}},
                  "$ref": "#/properties/prompt/anyOf/0"}
        changed = copy.deepcopy(schema)
        changed["properties"]["prompt"]["anyOf"].reverse()
        await self.assert_bundle_drift(_bundle(_app([_tool(schema=schema)])),
                                       _bundle(_app([_tool(schema=changed)])), "inputSchema.properties.prompt.anyOf")

    async def test_reference_into_annotation_or_literal_fails_closed_per_audience(self):
        # A ref target under examples/description/default would otherwise be dropped or hidden by normalization.
        cases = (
            ("examples_target", {
                "type": "object", "properties": {"prompt": {"$ref": "#/examples/0"}},
                "examples": [{"type": "string"}],
            }, lambda schema: schema["examples"][0].update(type="integer")),
            ("examples_nested_target", {
                "type": "object", "properties": {"prompt": {"$ref": "#/examples/0/items"}},
                "examples": [{"items": {"type": "string"}}],
            }, lambda schema: schema["examples"][0]["items"].update(type="integer")),
            ("description_target", {
                "type": "object", "properties": {"prompt": {"$ref": "#/description"}},
                "description": {"type": "string"},
            }, lambda schema: schema["description"].update(type="integer")),
            ("default_identical", {
                "properties": {"prompt": {"$ref": "#/default/0"}},
                "default": [{"type": "string"}],
            }, lambda schema: None),
        )
        for attribute, audience in (("admin_app", "admin"), ("public_app", "user-only")):
            for label, schema, mutate in cases:
                with self.subTest(attribute=attribute, case=label):
                    changed = copy.deepcopy(schema)
                    mutate(changed)
                    current = SimpleNamespace(admin_app=_app(), public_app=_app())
                    candidate = SimpleNamespace(admin_app=_app(), public_app=_app())
                    setattr(current, attribute, _app([_tool(schema=schema)]))
                    setattr(candidate, attribute, _app([_tool(schema=changed)]))
                    await self.assert_bundle_drift(
                        current, candidate, audience, "invalid inputSchema", "$ref", "unsupported",
                    )

    async def test_unreferenced_annotations_and_defs_refs_remain_supported(self):
        # Free text/illustrations stay outside the gate; normal schema $refs keep drift detection.
        schema = {
            "type": "object", "properties": {"prompt": {"type": "string"}},
            "title": "old", "description": "old", "examples": [{"note": "old"}],
            "example": {"note": "old"}, "deprecated": False, "$comment": "old",
        }
        changed = copy.deepcopy(schema)
        changed.update(title="new", description="new", examples=[{"note": "new", "type": "integer"}],
                       example={"note": "new"}, deprecated=True)
        changed["$comment"] = "new"
        await _validate(_app([_tool(schema=schema)]), _app([_tool(schema=changed)]))

        for label, schema in (
            ("defs", {"$defs": {"x": {"type": "string"}},
                      "properties": {"prompt": {"$ref": "#/$defs/x"}}}),
            ("definitions", {"definitions": {"x": {"type": "string"}},
                             "properties": {"prompt": {"$ref": "#/definitions/x"}}}),
            ("properties", {"properties": {"prompt": {"type": "string"}},
                            "$ref": "#/properties/prompt"}),
        ):
            with self.subTest(legal_ref=label):
                await _validate(_app([_tool(schema=schema)]), _app([_tool(schema=copy.deepcopy(schema))]))

        for attribute, audience in (("admin_app", "admin"), ("public_app", "user-only")):
            with self.subTest(drift=audience):
                schema = {"$defs": {"x": {"type": "string"}},
                          "properties": {"prompt": {"$ref": "#/$defs/x"}}}
                changed = copy.deepcopy(schema)
                changed["$defs"]["x"]["type"] = "integer"
                current = SimpleNamespace(admin_app=_app(), public_app=_app())
                candidate = SimpleNamespace(admin_app=_app(), public_app=_app())
                setattr(current, attribute, _app([_tool(schema=schema)]))
                setattr(candidate, attribute, _app([_tool(schema=changed)]))
                await self.assert_bundle_drift(current, candidate, audience, "$defs.x.type")

    async def test_shared_schema_alias_paths_are_checked_per_audience(self):
        # A shared Python dict under a/b must not lose the b/examples path during alias dedup.
        part = {"examples": [{"type": "string"}]}
        schema = {"type": "object", "properties": {
            "a": part, "b": part, "prompt": {"$ref": "#/properties/b/examples/0"},
        }}
        changed = copy.deepcopy(schema)
        self.assertIs(changed["properties"]["a"], changed["properties"]["b"])
        changed["properties"]["b"]["examples"][0]["type"] = "integer"
        detached = json.loads(json.dumps(schema))
        detached_changed = json.loads(json.dumps(changed))
        self.assertIsNot(detached["properties"]["a"], detached["properties"]["b"])
        for attribute, audience in (("admin_app", "admin"), ("public_app", "user-only")):
            for label, left, right in (
                ("shared_drift", schema, changed),
                ("shared_identical", schema, copy.deepcopy(schema)),
                ("detached_drift", detached, detached_changed),
                ("detached_identical", detached, copy.deepcopy(detached)),
            ):
                with self.subTest(attribute=attribute, case=label):
                    current = SimpleNamespace(admin_app=_app(), public_app=_app())
                    candidate = SimpleNamespace(admin_app=_app(), public_app=_app())
                    setattr(current, attribute, _app([_tool(schema=left)]))
                    setattr(candidate, attribute, _app([_tool(schema=right)]))
                    await self.assert_bundle_drift(
                        current, candidate, audience, "invalid inputSchema", "$ref", "unsupported",
                    )

    async def test_shared_schema_legal_neighbors(self):
        # Shared objects without an annotation ref stay legal; docs remain free and $defs refs work.
        shared = {"type": "string", "description": "old", "examples": [{"note": "old"}]}
        schema = {"type": "object", "properties": {"a": shared, "b": shared},
                  "$defs": {"x": shared, "y": shared}}
        changed = copy.deepcopy(schema)
        changed["properties"]["a"]["description"] = "new"
        changed["properties"]["a"]["examples"][0]["note"] = "new"
        await _validate(_app([_tool(schema=schema)]), _app([_tool(schema=changed)]))
        ref_schema = {"$defs": {"x": shared, "y": shared},
                      "properties": {"a": {"$ref": "#/$defs/x"}, "b": {"$ref": "#/$defs/y"}}}
        await _validate(_app([_tool(schema=ref_schema)]),
                        _app([_tool(schema=copy.deepcopy(ref_schema))]))

    async def test_shared_schema_rejection_is_hash_seed_stable(self):
        # Detaching the JSON tree must make a/b aliases independent under every hash seed.
        code = '''import asyncio, copy
from types import SimpleNamespace
from scripts.test_backend_hotupdate_mcp_contracts import _app, _tool
from backend.hotupdate.contracts import validate_contracts
from backend.hotupdate.snapshot import HotUpdateError
async def main():
    part = {"examples": [{"type": "string"}]}
    left = {"type": "object", "properties": {
        "a": part, "b": part, "prompt": {"$ref": "#/properties/b/examples/0"}}}
    right = copy.deepcopy(left)
    right["properties"]["b"]["examples"][0]["type"] = "integer"
    current = SimpleNamespace(admin_app=_app(), public_app=_app())
    candidate = SimpleNamespace(admin_app=_app(), public_app=_app())
    current.admin_app = _app([_tool(schema=left)])
    candidate.admin_app = _app([_tool(schema=right)])
    try:
        await validate_contracts(current, candidate)
        print("ACCEPTED")
    except HotUpdateError as exc:
        print("REJECTED", exc.code, exc.stage)
asyncio.run(main())'''
        outputs = []
        for seed in ("1", "7", "99"):
            result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT,
                                    env={**os.environ, "PYTHONHASHSEED": seed},
                                    capture_output=True, text=True, check=True)
            outputs.append(result.stdout.strip())
        self.assertEqual(outputs, ["REJECTED HOT_UPDATE_CONTRACT_CHANGED contracts"] * 3)

    async def test_dependent_required_and_combinators_are_semantic_sets_not_literals(self):
        schema = {"type": "object", "required": [], "dependentRequired": {"a": ["b", "c"]},
                  "properties": {"a": {"type": ["null", "string"], "minLength": 0}},
                  "allOf": [{"minProperties": 0}, True], "default": {"required": ["c", "b"]}}
        changed = copy.deepcopy(schema)
        changed["dependentRequired"]["a"].reverse()
        changed["properties"]["a"]["type"].reverse()
        changed["allOf"].reverse()
        await _validate(_app([_tool(schema=schema)]), _app([_tool(schema=changed)]))
        changed["default"]["required"].reverse()
        await self.assert_bundle_drift(_bundle(_app([_tool(schema=schema)])),
                                       _bundle(_app([_tool(schema=changed)])), "inputSchema.default.required")
        changed = copy.deepcopy(schema)
        changed["oneOf"] = [True, True]
        schema["oneOf"] = [True]
        await self.assert_bundle_drift(_bundle(_app([_tool(schema=schema)])),
                                       _bundle(_app([_tool(schema=changed)])), "inputSchema.oneOf")

    async def assert_audience_route_drift(self, attribute, audience):
        # Only this audience changes; deleting its opt-in must not be masked by the sibling app.
        current = SimpleNamespace(admin_app=_app(), public_app=_app())
        candidate = SimpleNamespace(admin_app=_app(), public_app=_app())
        async def hidden_get():
            return {}
        getattr(candidate, attribute).add_api_route("/mcp/independent", hidden_get, methods=["GET"], include_in_schema=False)
        await self.assert_bundle_drift(current, candidate, audience, "route", "added", "/mcp/independent")

    async def test_admin_route_gate_is_independent(self):
        await self.assert_audience_route_drift("admin_app", "admin")

    async def test_public_route_gate_is_independent(self):
        await self.assert_audience_route_drift("public_app", "user-only")

    async def assert_audience_catalog_drift(self, attribute, audience):
        # A schema-only change cannot be caught by route identities or the unchanged sibling catalog.
        current = SimpleNamespace(admin_app=_app(), public_app=_app())
        candidate = SimpleNamespace(admin_app=_app(), public_app=_app())
        tool = _tool()
        tool["inputSchema"]["properties"]["prompt"]["maxLength"] = 21
        setattr(candidate, attribute, _app([tool]))
        await self.assert_bundle_drift(current, candidate, audience, "MCP", "prompt.maxLength")

    async def test_admin_catalog_gate_is_independent(self):
        await self.assert_audience_catalog_drift("admin_app", "admin")

    async def test_public_catalog_gate_is_independent(self):
        await self.assert_audience_catalog_drift("public_app", "user-only")


class RealGenerationMcpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from backend.core.config import BackendSettings
        from backend.domains.auth.repo import MemoryAuthRepo
        from backend.domains.auth.service import AuthService
        from backend.domains.packages.repo import MemoryPackageRepo
        from backend.domains.packages.service import CodePackageService
        self.settings_type = BackendSettings
        self.auth = AuthService(MemoryAuthRepo())
        self.repo_type = MemoryPackageRepo
        self.service_type = CodePackageService
        self.scratch = ROOT / ".run-artifacts" / "mcp-contract-tests"
        self.scratch.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=self.scratch)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def make_app(self, *, packages_root=None, flags=(False, False, False), public=False):
        from backend.app import create_app
        return create_app(self.settings_type(source_root=self.root / "source", data_dir=self.root / "data", release_id="test"),
                          package_service=self.service_type(self.repo_type(), packages_root=packages_root),
                          auth_service=self.auth, run_service=SimpleNamespace() if flags[0] else None,
                          credit_service=None, asset_service=SimpleNamespace() if flags[2] else None,
                          public_user_only=public, local_only=False, manage_worker_lifecycle=False)

    async def test_actual_registration_empty_packages_optional_services_and_public_openapi(self):
        from backend.app import create_app
        from backend.core.security import Principal
        from backend.domains.credits.repo import MemoryCreditRepo
        from backend.domains.credits.service import CreditService
        for flags in product((False, True), repeat=3):
            # Minimal doubles for unrelated HTTP registration; catalog reads never execute tools.
            async def resolver(_req):
                return Principal("u-test", "Test", "user", True)
            app = create_app(self.settings_type(source_root=self.root / "source", data_dir=self.root / "data", release_id="test"),
                             package_service=self.service_type(self.repo_type()), auth_resolver=resolver,
                             run_service=SimpleNamespace() if flags[0] else None,
                             credit_service=CreditService(MemoryCreditRepo()) if flags[1] else None,
                             asset_service=SimpleNamespace() if flags[2] else None,
                             local_only=False, manage_worker_lifecycle=False)
            import fastapi.routing

            iterator = getattr(fastapi.routing, "iter_route_contexts", None)
            routes = iterator(app.routes) if iterator else app.routes
            route = next(r for r in routes if getattr(r, "path", "") == "/mcp" and "POST" in r.methods)
            collector = getattr(route.endpoint, "__mcp_contract__", None)
            self.assertTrue(callable(collector), "registered MCP endpoint must carry its generation collector")
            catalogs = await collector()
            self.assertEqual(set(catalogs), {"base"})
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                listed = (await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})).json()["result"]["tools"]
                self.assertEqual(catalogs["base"], listed)
            names = {t["name"] for t in listed}
            self.assertEqual("view_run_image" in names, flags[0])
            self.assertEqual("get_account_credits" in names, flags[1])
            self.assertEqual("upload_media" in names, flags[2])
        await self.assert_rejected(self.make_app(), self.make_app(flags=(False, False, True)), "upload_media")
        public = self.make_app(public=True)
        await _validate(public, self.make_app(public=True))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=public), base_url="http://test") as client:
            self.assertEqual((await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})).status_code, 404)
            doc = (await client.get("/api/v1/openapi.json")).json()
            self.assertFalse(any(op["access"] == "admin" for op in doc["x-zane-operations"]))

    async def assert_rejected(self, cur, cand, detail):
        with self.assertRaises(HotUpdateError) as caught:
            await _validate(cur, cand)
        self.assertIn(detail, caught.exception.message)

    async def test_registered_guard_metadata_pins_renamed_transports_outside_prefix(self):
        from backend.contracts.mcp import create_mcp_router
        from backend.contracts.package_mcp import create_package_mcp_router

        async def context(_req):
            return RequestContext(request_id="test", principal=Principal("a", "Admin", "admin", True))

        guards = (("registry", "mcp_method_not_allowed"), ("package", "package_mcp_method_not_allowed"),
                  ("root", "root_package_mcp_method_not_allowed"))
        for kind, endpoint_name in guards:
            with self.subTest(kind=kind):
                apps = []
                for index in range(2):
                    app = _app()
                    if kind == "registry":
                        router = create_mcp_router(app.state.registry, context, release_id="test", endpoint="/rpc/registry")
                    else:
                        router = create_package_mcp_router(self.service_type(self.repo_type()), context, mount_root_mcp=True)
                    guard = next(route for route in router.routes if route.endpoint.__name__ == endpoint_name)
                    # Endpoint metadata, not its old name or /mcp prefix, must pin this guard.
                    guard.path = f"/rpc/{kind}"
                    guard.name = "guard_before" if index == 0 else "guard_after"
                    app.include_router(router)
                    apps.append(app)
                await self.assert_rejected(*apps, "guard_after")

    async def test_public_mcp_deny_fallback_raw_route_changes_are_rejected(self):
        for change, detail in (("path", "/rpc/denied"), ("method", "DELETE"), ("name", "denied_renamed")):
            with self.subTest(change=change):
                cur, cand = self.make_app(public=True), self.make_app(public=True)
                route = next(route for route in cand.routes if getattr(route, "name", "") == "public_mcp_fallback"
                             and route.path == "/mcp")
                if change == "path":
                    route.path = detail
                elif change == "method":
                    route.methods.remove(detail)
                else:
                    route.name = detail
                await self.assert_rejected(cur, cand, detail)

    async def test_real_package_catalog_matches_tools_list_and_pins_disabled_packages(self):
        from backend.contracts.package_mcp import create_package_mcp_router
        from backend.core.security import Principal, RequestContext
        from backend.domains.packages.repo import StoredPackageConfig
        package_dir = self.root / "packages" / "fixture"
        package_dir.mkdir(parents=True)
        (package_dir / "index.mjs").write_text("export default {}", encoding="utf-8")
        (package_dir / "package.json").write_text(json.dumps({"zaneScenePackage": {
            "title": "Fixture", "version": "1.0.0", "inputs": [{"key": "prompt", "type": "text"}],
            "mcp": {"toolName": "generate"}}}), encoding="utf-8")
        async def context(_req):
            return RequestContext(request_id="test", principal=Principal("u", "User", "user", True, package_ids=("fixture",)))
        apps = []
        services = []
        for _ in range(2):
            service = self.service_type(self.repo_type(), packages_root=package_dir.parent)
            services.append(service)
            app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
            app.state.registry = OperationRegistry()
            app.state.public_user_only = False
            router = create_package_mcp_router(service, context, mount_root_mcp=True)
            app.include_router(router)
            apps.append(app)
            route = next(r for r in router.routes if r.path == "/mcp/packages/{package_id}" and "POST" in r.methods)
            catalogs = await route.endpoint.__mcp_contract__()
            self.assertEqual(set(catalogs), {"package:fixture"})
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                body = (await client.post("/mcp/packages/fixture", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})).json()
                self.assertEqual(catalogs["package:fixture"], body["result"]["tools"])
        await _validate(*apps)
        services[1]._repo._configs["fixture"] = StoredPackageConfig("fixture", 1, {"enabled": False}, "fixed")
        await _validate(*apps)  # Disabled package remains pinned, not silently omitted.
        services[1]._manifests["fixture"].inputs[0]["type"] = "number"
        await self.assert_rejected(*apps, "prompt.type")

    async def assert_package_endpoint_independent(self, target_path):
        from backend.contracts.package_mcp import create_package_mcp_router

        async def context(_req):
            return RequestContext(request_id="test", principal=Principal("u", "User", "user", True,
                                                                         package_ids=("fixture",)))

        apps = []
        for tag, input_type, schema_type in (("old", "text", "string"), ("new", "number", "number")):
            package_dir = self.root / tag / "packages" / "fixture"
            package_dir.mkdir(parents=True)
            (package_dir / "index.mjs").write_text("export default {}", encoding="utf-8")
            (package_dir / "package.json").write_text(json.dumps({"zaneScenePackage": {
                "title": "Fixture", "version": "1.0.0", "inputs": [{"key": "prompt", "type": input_type}],
                "mcp": {"toolName": "generate"}}}), encoding="utf-8")
            changing = self.service_type(self.repo_type(), packages_root=package_dir.parent)
            unchanged = self.service_type(self.repo_type())
            app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
            app.state.registry = OperationRegistry()
            app.state.public_user_only = False
            for service, target in ((changing, True), (unchanged, False)):
                router = create_package_mcp_router(service, context, mount_root_mcp=True)
                # Both transports remain mounted, but only the target's actual service/catalog changes.
                router.routes[:] = [r for r in router.routes if (r.path == target_path) == target]
                app.include_router(router)
            request_path = target_path.replace("{package_id}", "fixture")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post(request_path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                self.assertEqual(response.status_code, 200)
                tools = response.json()["result"]["tools"]
                generated = next(tool for tool in tools if tool["name"] == "generate")
                self.assertEqual(generated["inputSchema"]["properties"]["prompt"]["type"], schema_type)
            apps.append(app)
        with self.assertRaises(HotUpdateError) as caught:
            await _validate(*apps)
        self.assertEqual(caught.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")
        self.assertEqual(caught.exception.stage, "contracts")
        self.assertIn(target_path, caught.exception.message)
        self.assertIn("prompt.type", caught.exception.message)

    async def test_package_scoped_tools_gate_is_independent(self):
        # Skipping only /mcp/packages must not be masked by an unchanged real root collector.
        await self.assert_package_endpoint_independent("/mcp/packages/{package_id}")

    async def test_package_root_tools_gate_is_independent(self):
        # Skipping only /mcp must not be masked by the unchanged package-scoped collector.
        await self.assert_package_endpoint_independent("/mcp")

    async def test_registry_scope_filter_changes_are_detected(self):
        from backend.contracts.mcp import create_mcp_router
        from backend.core.security import Principal, RequestContext
        from pydantic import BaseModel
        async def context(_req):
            return RequestContext(request_id="test", principal=Principal("a", "Admin", "admin", True), episode_operator_scope="admin_ops")
        apps = []
        for hide in (False, True):
            app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
            registry = OperationRegistry()
            app.state.registry = registry
            app.state.public_user_only = False
            async def handler(_ctx):
                return {}
            registry.operation(op_id="echo", method="GET", path="/echo", access="admin", summary="echo",
                               response_model=BaseModel, mcp_tool="echo")(handler)
            def scope(ctx, hide=hide):
                return frozenset() if hide and ctx.episode_operator_scope == "admin_safe" else frozenset({"echo"})
            app.include_router(create_mcp_router(registry, context, release_id="test", endpoint="/mcp/scoped", scoped_tools=scope))
            apps.append(app)
        await self.assert_rejected(*apps, "admin_safe")

    async def test_real_registry_scope_and_schema_drift(self):
        from backend.contracts.mcp import create_mcp_router
        from backend.core.security import Principal, RequestContext
        from pydantic import BaseModel, create_model
        async def context(_req):
            return RequestContext(request_id="test", principal=Principal("a", "Admin", "admin", True), episode_operator_scope="admin_ops")
        apps = []
        for field in (str, int):
            app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
            registry = OperationRegistry()
            app.state.registry = registry
            app.state.public_user_only = False
            async def handler(_ctx, _body):
                return BaseModel()
            registry.operation(op_id="echo", method="POST", path="/echo", access="admin", summary="echo",
                               request_model=create_model("Input", value=(field, ...)), response_model=BaseModel, mcp_tool="echo")(handler)
            app.include_router(create_mcp_router(registry, context, release_id="test", endpoint="/mcp/custom", scoped_tools=lambda ctx: frozenset({"echo"})))
            apps.append(app)
        await self.assert_rejected(apps[0], apps[1], "value")

    async def test_two_loaded_generations_use_own_projection_and_package_service(self):
        # Real loader + real package router; no globally current projection used by the gate.
        for tag in ("left", "right"):
            target = self.root / tag
            shutil.copytree(ROOT / "backend", target / "backend", ignore=shutil.ignore_patterns("__pycache__"))
            package = target / "scene-packages" / "fixture"
            package.mkdir(parents=True)
            (package / "index.mjs").write_text("export default {}", encoding="utf-8")
            (package / "package.json").write_text(json.dumps({"zaneScenePackage": {"title": "Fixture", "version": "1.0.0", "inputs": [{"key": "prompt", "type": "text"}], "mcp": {"toolName": tag}}}), encoding="utf-8")
        loaders = [GenerationLoader(self.root / tag, f"mcp_contract_{tag}") for tag in ("left", "right")]
        modules = [loader.load_build_module() for loader in loaders]
        for loader in loaders:
            self.addCleanup(loader.unload)
        apps = []
        for tag, module in zip(("left", "right"), modules):
            # Construct only services required for catalog inspection, never an executor/GPU.
            import importlib

            namespace = module.create_app.__module__.removesuffix(".app")
            service_module = importlib.import_module(namespace + ".domains.packages.service")
            repo_module = importlib.import_module(namespace + ".domains.packages.repo")
            service = service_module.CodePackageService(repo_module.MemoryPackageRepo(), packages_root=self.root / tag / "scene-packages")
            app = module.create_app(self.settings_type(source_root=self.root / "source", data_dir=self.root / "data", release_id="test"),
                                    package_service=service, manage_worker_lifecycle=False)
            apps.append(app)
        # Poison the global current module: both generation-local providers must ignore it.
        import backend.contracts.package_mcp as global_mcp
        with patch.object(global_mcp, "_project_package_actions", side_effect=AssertionError("global projection used")):
            await self.assert_rejected(apps[0], apps[1], "left")
        # Make the manifests equal and verify two namespaces are a legal neighbor.
        service._manifests["fixture"].mcp["toolName"] = "left"
        await _validate(apps[0], apps[1])
        # Same manifest in two namespaces, but candidate implementation changes schema.
        right_mod = sys.modules[modules[1].__name__.removesuffix(".runtime.build") + ".contracts.package_mcp"]
        service = right_mod.create_package_mcp_router  # verify namespace identity, not strings in files
        self.assertNotEqual(service.__module__, global_mcp.create_package_mcp_router.__module__)
        original = right_mod._base_tool_definitions
        def changed_base(**kwargs):
            tools = original(**kwargs)
            tools[0]["inputSchema"]["properties"]["new_field"] = {"type": "string"}
            return tools
        with patch.object(right_mod, "_base_tool_definitions", changed_base):
            await self.assert_rejected(apps[0], apps[1], "new_field")

    def make_real_app(self, packages_root: Path, *, public: bool = False):
        from backend.app import create_app

        async def resolver(_request):
            return Principal("u-drama", "Drama", "user", True, package_ids=("drama_studio",))

        return create_app(
            self.settings_type(source_root=self.root / "source", data_dir=self.root / "data", release_id="test"),
            package_service=self.service_type(self.repo_type(), packages_root=packages_root),
            auth_resolver=resolver,
            public_user_only=public,
            is_public_entry=public,
            local_only=False,
            manage_worker_lifecycle=False,
        )

    async def real_drama_tools(self, app, path="/mcp/packages/drama_studio"):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                path,
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["result"]["tools"]

    async def test_real_editing_plan_surface_is_accepted_and_schema_drift_rejected(self):
        # #360 adds optional emit_editing_plan and a file= export query; pin the real
        # generation-local surface without changing the externally published descriptor.
        # The existing root resolution must expose the same #360 schema for a sole authorized package.
        source = ROOT / "scene-packages"
        copied = self.root / "scene-packages"
        shutil.copytree(source, copied)
        current = SimpleNamespace(
            admin_app=self.make_real_app(source),
            public_app=self.make_real_app(source, public=True),
        )
        candidate = SimpleNamespace(
            admin_app=self.make_real_app(copied),
            public_app=self.make_real_app(copied, public=True),
        )
        tools = await self.real_drama_tools(candidate.admin_app)
        self.assertEqual(await self.real_drama_tools(current.admin_app), tools)
        self.assertEqual(await self.real_drama_tools(candidate.admin_app, "/mcp"), tools)
        self.assertEqual(await self.real_drama_tools(current.admin_app, "/mcp"), tools)
        tool = next(item for item in tools if item["name"] == "assemble_episode")
        schema = tool["inputSchema"]
        self.assertIn("emit_editing_plan", schema["properties"])
        self.assertEqual(schema["properties"]["emit_editing_plan"]["type"], "boolean")
        self.assertIs(schema["properties"]["emit_editing_plan"].get("default"), False)
        self.assertNotIn("emit_editing_plan", schema.get("required", []))
        await validate_contracts(current, candidate)

        export_path = "/api/v1/self/packages/{package_id}/runs/{package_run_id}/export"
        for attribute in ("admin_app", "public_app"):
            routes = [route for route in getattr(candidate, attribute).routes
                      if getattr(route, "path", "") == export_path]
            self.assertEqual({method for route in routes for method in route.methods}, {"GET", "HEAD"})
            # Ordinary HTTP handler names are not MCP identities; its operationId stays fixed.
            for route in routes:
                route.name = "renamed_export_http_handler"
            await validate_contracts(current, candidate)

        manifest = copied / "drama_studio" / "package.json"
        data = json.loads(manifest.read_text(encoding="utf-8"))
        field = next(item for item in data["zaneScenePackage"]["inputs"] if item["key"] == "emit_editing_plan")
        field["type"] = "number"
        manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        changed = SimpleNamespace(
            admin_app=self.make_real_app(copied),
            public_app=self.make_real_app(copied, public=True),
        )
        changed_tools = await self.real_drama_tools(changed.admin_app)
        changed_tool = next(item for item in changed_tools if item["name"] == "assemble_episode")
        self.assertEqual(changed_tool["inputSchema"]["properties"]["emit_editing_plan"]["type"], "number")
        with self.assertRaises(HotUpdateError) as caught:
            await validate_contracts(current, changed)
        self.assertEqual(caught.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")
        self.assertEqual(caught.exception.stage, "contracts")
        self.assertIn("emit_editing_plan.type", caught.exception.message)


from scripts import test_backend_hotupdate_host as host_fixtures


class HostMcpContractIntegrationTests(host_fixtures._HostFixture):
    def setUp(self):
        scratch = ROOT / ".run-artifacts" / "mcp-host-contract-tests"
        scratch.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.snapshots = {name: host_fixtures._make_snapshot(self.root / name, release_id=name) for name in ("gen0", "gen1")}

    async def test_compatible_authenticated_http_addition_promotes_candidate(self):
        factory = host_fixtures._FakeGenerationFactory()

        def build(snapshot, **kwargs):
            bundle = factory(snapshot, **kwargs)
            for app in (bundle.admin_app, bundle.public_app):
                if kwargs["release_id"] == "gen1":
                    _register_http(app)
                app.routes.extend(_app().routes)
            return bundle

        host = self.make_host(generation_factory=build)
        try:
            await host.start(self.snapshots["gen0"], release_id="gen0")
            await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
            self.assertEqual(host.current.generation_id, "gen_1")
            self.assertTrue(host.status()["lastValidation"]["ok"])
            self.assertFalse(factory.bundles["gen_1"].closed)
        finally:
            await host.close()

    async def test_invalid_candidate_schema_does_not_promote_and_closes_candidate(self):
        factory = host_fixtures._FakeGenerationFactory()

        def build(snapshot, **kwargs):
            bundle = factory(snapshot, **kwargs)
            schema = {"properties": {"prompt": {"type": "string"}}}
            if kwargs["release_id"] == "gen1":
                schema["properties"]["prompt"]["minLength"] = -1
            for app in (bundle.admin_app, bundle.public_app):
                app.routes.extend(_app([_tool(schema=schema)]).routes)
            return bundle

        host = self.make_host(generation_factory=build)
        try:
            await host.start(self.snapshots["gen0"], release_id="gen0")
            with self.assertRaises(HotUpdateError) as caught:
                await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
            self.assertEqual(caught.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")
            self.assertIn("invalid inputSchema", caught.exception.message)
            self.assertIn("candidate", caught.exception.message)
            self.assertIn("properties.prompt.minLength", caught.exception.message)
            self.assertEqual(host.current.generation_id, "gen_0")
            self.assertTrue(factory.bundles["gen_1"].closed)
            self.assertFalse(host.status()["lastValidation"]["ok"])
            self.assertEqual(host.status()["lastValidation"]["stage"], "contracts")
        finally:
            await host.close()

    async def test_http_addition_promotes_each_audience_independently(self):
        # A compatible addition in only one host entry must not be rejected by a global route freeze.
        for attribute in ("admin_app", "public_app"):
            with self.subTest(attribute=attribute):
                factory = host_fixtures._FakeGenerationFactory()

                def build(snapshot, **kwargs):
                    bundle = factory(snapshot, **kwargs)
                    for app in (bundle.admin_app, bundle.public_app):
                        app.routes.extend(_app().routes)
                    if kwargs["release_id"] == "gen1":
                        _register_http(getattr(bundle, attribute))
                    return bundle

                host = self.make_host(generation_factory=build)
                try:
                    await host.start(self.snapshots["gen0"], release_id="gen0")
                    await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
                    self.assertEqual(host.current.generation_id, "gen_1")
                    self.assertTrue(host.status()["lastValidation"]["ok"])
                    self.assertFalse(factory.bundles["gen_1"].closed)
                    app = getattr(host.current, attribute)
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                        self.assertEqual((await client.get("/api/v1/new_http")).status_code, 200)
                finally:
                    await host.close()

    async def test_identical_invalid_schema_rejects_each_host_entry_without_promotion(self):
        # A bad current schema in either entry is not a trusted baseline merely because candidate is equal.
        for attribute, audience in (("admin_app", "admin"), ("public_app", "user-only")):
            with self.subTest(attribute=attribute):
                factory = host_fixtures._FakeGenerationFactory()

                def build(snapshot, **kwargs):
                    bundle = factory(snapshot, **kwargs)
                    bad = _tool(schema={"properties": {"prompt": {"type": "string", "minLength": -1}}})
                    for name in ("admin_app", "public_app"):
                        getattr(bundle, name).routes.extend(_app([bad] if name == attribute else None).routes)
                    return bundle

                host = self.make_host(generation_factory=build)
                try:
                    await host.start(self.snapshots["gen0"], release_id="gen0")
                    with self.assertRaises(HotUpdateError) as caught:
                        await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
                    for detail in (audience, "current", "invalid inputSchema", "properties.prompt.minLength"):
                        self.assertIn(detail, caught.exception.message)
                    self.assertEqual(caught.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")
                    self.assertEqual(caught.exception.stage, "contracts")
                    self.assertEqual(host.current.generation_id, "gen_0")
                    self.assertTrue(factory.bundles["gen_1"].closed)
                    self.assertFalse(host.status()["lastValidation"]["ok"])
                    self.assertEqual(host.status()["lastValidation"]["stage"], "contracts")
                finally:
                    await host.close()

    async def test_schema_drift_does_not_promote_and_closes_candidate(self):
        factory = host_fixtures._FakeGenerationFactory()
        def build(snapshot, **kwargs):
            bundle = factory(snapshot, **kwargs)
            tool = _tool()
            if kwargs["release_id"] == "gen1":
                tool["inputSchema"]["properties"]["prompt"]["maxLength"] = 21
            for app in (bundle.admin_app, bundle.public_app):
                app.routes.extend(_app([tool]).routes)
            return bundle
        host = self.make_host(generation_factory=build)
        try:
            await host.start(self.snapshots["gen0"], release_id="gen0")
            with self.assertRaises(HotUpdateError) as caught:
                await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
            self.assertEqual(caught.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")
            self.assertIn("maxLength", caught.exception.message)
            self.assertEqual(host.current.generation_id, "gen_0")
            self.assertTrue(factory.bundles["gen_1"].closed)
            self.assertFalse(host.status()["lastValidation"]["ok"])
            self.assertEqual(host.status()["lastValidation"]["stage"], "contracts")
        finally:
            await host.close()


if __name__ == "__main__":
    unittest.main()
