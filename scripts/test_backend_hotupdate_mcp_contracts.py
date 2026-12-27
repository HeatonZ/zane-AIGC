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

from backend.contracts.registry import OperationRegistry
from backend.hotupdate.contracts import validate_contracts
from backend.hotupdate.loader import GenerationLoader
from backend.hotupdate.snapshot import HotUpdateError

ROOT = Path(__file__).resolve().parents[1]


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
        for mutation, detail in (("method", "GET"), ("path", "/mcp/changed"), ("name", "renamed"), ("added", "/hidden")):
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
                    cand.add_api_route("/hidden", hidden, methods=["GET"], include_in_schema=False)
                await self.assert_drift(cur, cand, "route", detail)

    async def test_route_removal_and_converter_change_rejected(self):
        cand = _app()
        cand.routes.clear()
        await self.assert_drift(_app(), cand, "route", "removed", "/mcp/test")
        cur, cand = _app(), _app()
        cur.routes[0].path = "/mcp/{rest:path}"
        cand.routes[0].path = "/mcp/{rest}"
        await self.assert_drift(cur, cand, "route", "{rest:path}")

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
        await self.assert_rejected(self.make_app(), self.make_app(flags=(False, False, True)), "route set changed")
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


from scripts import test_backend_hotupdate_host as host_fixtures


class HostMcpContractIntegrationTests(host_fixtures._HostFixture):
    def setUp(self):
        scratch = ROOT / ".run-artifacts" / "mcp-host-contract-tests"
        scratch.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.snapshots = {name: host_fixtures._make_snapshot(self.root / name, release_id=name) for name in ("gen0", "gen1")}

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
