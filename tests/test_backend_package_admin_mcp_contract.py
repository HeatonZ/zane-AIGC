"""Tests for B-2: admin MCP endpoints declared via extension contracts."""
from __future__ import annotations

import ast
from pathlib import Path
import tempfile
import textwrap
import unittest

from backend.app import create_app
import backend.app as app_module
from backend.contracts.registry import OperationRegistry
from backend.core.config import BackendSettings
from backend.domains.auth.repo import MemoryAuthRepo
from backend.domains.auth.service import AuthService
from backend.domains.packages.extensions import (
    discover_extensions,
    get_default_extension_registry,
)
from backend.domains.packages.extensions import contract as contract_module
from backend.domains.packages.extensions.contract import (
    ExtensionContract,
    ExtensionRegistry,
)

AdminMcpContribution = getattr(contract_module, "AdminMcpContribution", None)
from backend.domains.packages.operator_episode import (
    TOOLS,
    operator_tools,
    resolve_scope,
)
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.service import CodePackageService

ROOT = Path(__file__).resolve().parents[1]


def _make_contribution(
    endpoint: str = "/mcp/test-ops",
    *,
    path_prefixes: tuple[str, ...] = ("/api/v1/test-ops/",),
    key_header: str = "x-test-ops-key",
    scope_value: str = "admin_ops",
) -> AdminMcpContribution:
    return AdminMcpContribution(
        endpoint=endpoint,
        path_prefixes=path_prefixes,
        tool_names=frozenset({"custom_tool_a"}),
        scoped_tools=lambda ctx: frozenset({"custom_tool_a"}),
        resolve_key=lambda key: scope_value if key == "secret" else None,
        key_header=key_header,
        doc_source="custom.TOOLS",
        doc_note=" custom tools |",
        register_operations=lambda registry, package_service, auth_service: None,
    )


class AdminMcpContractTests(unittest.TestCase):
    def _assert_clean_ast(self) -> None:
        for rel in ("backend/app.py", "backend/contracts/ai_docs.py", "backend/contracts/ai_doctor.py"):
            with self.subTest(file=rel):
                tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            self.assertNotIn("operator_episode", alias.name)
                    elif isinstance(node, ast.ImportFrom):
                        self.assertNotIn("operator_episode", node.module or "")

    def test_no_operator_episode_imports_in_platform_files(self) -> None:
        self._assert_clean_ast()

    def test_app_has_no_hardcoded_operator_path_or_header_constants(self) -> None:
        tree = ast.parse((ROOT / "backend/app.py").read_text(encoding="utf-8"))
        forbidden = {"/mcp/admin/drama-episodes", "/api/v1/admin/drama-episodes/", "x-zane-episode-key"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.assertNotIn(node.value, forbidden)

    def test_resolve_extension_scope_matches_endpoint_prefix_and_header(self) -> None:
        helper = getattr(app_module, "_resolve_extension_scope", None)
        self.assertTrue(callable(helper), "_resolve_extension_scope helper missing")
        custom = _make_contribution()
        contributions = (_make_contribution("/mcp/other-ops", path_prefixes=("/api/v1/other/",), key_header="x-other-key"), custom)
        self.assertEqual(helper(contributions, "/mcp/test-ops", {"x-test-ops-key": "secret"}, True), "admin_ops")
        self.assertEqual(helper(contributions, "/api/v1/test-ops/list", {"x-test-ops-key": "secret"}, True), "admin_ops")
        self.assertEqual(helper(contributions, "/mcp/other-ops", {"x-other-key": "secret"}, True), "admin_ops")
        self.assertIsNone(helper(contributions, "/api/v1/test-ops", {"x-test-ops-key": "secret"}, True))  # no trailing slash prefix
        self.assertIsNone(helper(contributions, "/mcp/unrelated", {"x-test-ops-key": "secret"}, True))
        self.assertIsNone(helper(contributions, "/api/v1/test-ops/list", {"x-wrong-header": "secret"}, True))
        self.assertIsNone(helper(contributions, "/mcp/test-ops", {"x-test-ops-key": "secret"}, False))
        self.assertIsNone(helper((), "/mcp/test-ops", {"x-test-ops-key": "secret"}, True))

    def test_discovered_custom_contribution_drives_scope_resolution(self) -> None:
        helper = getattr(app_module, "_resolve_extension_scope", None)
        self.assertTrue(callable(helper), "_resolve_extension_scope helper missing")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "custom_ops.py").write_text(textwrap.dedent("""\
                from .contract import AdminMcpContribution, ExtensionContract

                CONTRACTS = (
                    ExtensionContract(
                        package_ids=("custom_ext_pkg",),
                        admin_mcp=AdminMcpContribution(
                            endpoint="/mcp/test-custom-ext",
                            path_prefixes=("/api/v1/custom-ext/",),
                            tool_names=frozenset({"custom_ep_tool"}),
                            scoped_tools=lambda ctx: frozenset({"custom_ep_tool"}),
                            resolve_key=lambda key: "admin_safe" if key == "abc" else None,
                            key_header="x-custom-key",
                            doc_source="custom_ext.TOOLS",
                            doc_note=" custom ext |",
                            register_operations=lambda registry, package_service, auth_service: None,
                        ),
                    ),
                )
                """), encoding="utf-8")
            reg = discover_extensions(root)
        self.assertEqual(helper(reg.admin_contributions(), "/mcp/test-custom-ext", {"x-custom-key": "abc"}, True), "admin_safe")
        self.assertEqual(helper(reg.admin_contributions(), "/api/v1/custom-ext/list", {"x-custom-key": "abc"}, True), "admin_safe")
        self.assertIsNone(helper(reg.admin_contributions(), "/mcp/admin/drama-episodes", {"x-zane-episode-key": "abc"}, True))

    def test_platform_wiring_registers_operations_and_mounts_routes(self) -> None:
        import asyncio
        import httpx

        async def _run() -> None:
            reg = get_default_extension_registry()
            c = reg.admin_contributions()[0]
            with tempfile.TemporaryDirectory() as tmp:
                settings = BackendSettings(source_root=ROOT, data_dir=Path(tmp), release_id="fixture")
                pkg_service = CodePackageService(MemoryPackageRepo())
                auth_service = AuthService(MemoryAuthRepo())
                principal = {"admin": True}
                from backend.core.security import Principal

                async def resolver(_req):
                    return Principal("admin-1", "admin", "admin", True) if principal["admin"] else None

                rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
                admin_app = create_app(settings, package_service=pkg_service, auth_service=auth_service, auth_resolver=resolver)
                op_ids = {op.op_id for op in admin_app.state.registry.operations}
                self.assertTrue(c.tool_names.issubset(op_ids))
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=admin_app), base_url="http://localhost") as client:
                    resp = await client.post(c.endpoint, json=rpc)
                    self.assertEqual(resp.status_code, 403, resp.text)
                    for prefix in c.path_prefixes:
                        h = await client.post(prefix + "list", json={})
                        self.assertNotEqual(h.status_code, 404, h.text)

                # Public listener neither registers operator operations nor mounts the operator MCP endpoint.
                public_app = create_app(settings, package_service=pkg_service, auth_service=auth_service,
                                        public_user_only=True, is_public_entry=True, auth_resolver=resolver)
                public_ops = {op.op_id for op in public_app.state.registry.operations}
                self.assertFalse(c.tool_names & public_ops)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=public_app), base_url="http://localhost") as client:
                    self.assertEqual((await client.post(c.endpoint, json=rpc)).status_code, 404)
                    for prefix in c.path_prefixes:
                        self.assertEqual((await client.post(prefix + "list", json={})).status_code, 404)

                # Missing auth_service: no operator registration or MCP mount.
                no_auth_app = create_app(settings, package_service=pkg_service, auth_service=None, auth_resolver=resolver)
                self.assertFalse(c.tool_names & {op.op_id for op in no_auth_app.state.registry.operations})
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=no_auth_app), base_url="http://localhost") as client:
                    self.assertEqual((await client.post(c.endpoint, json=rpc)).status_code, 404)

        asyncio.run(_run())

    def test_ai_docs_and_doctor_use_contract_tool_names_without_drift(self) -> None:
        from backend.contracts.ai_docs import render_mcp_tools, write_or_check

        text = render_mcp_tools()
        self.assertIn(
            "| `POST /mcp/admin/drama-episodes` | `operator_episode.TOOLS` | 5 | 运营分集工具；要求 admin 角色与分集操作凭据 |",
            text,
        )
        self.assertFalse(write_or_check(ROOT, check=True))

    def test_contract_admin_mcp_defaults_to_none_and_dataclass_fields(self) -> None:
        base = ExtensionContract(package_ids=("plain_pkg",))
        self.assertIsNone(base.admin_mcp)

        c = _make_contribution()
        self.assertEqual(c.endpoint, "/mcp/test-ops")
        self.assertEqual(c.path_prefixes, ("/api/v1/test-ops/",))
        self.assertEqual(c.tool_names, frozenset({"custom_tool_a"}))
        self.assertEqual(c.resolve_key("secret"), "admin_ops")
        self.assertIsNone(c.resolve_key("wrong"))
        self.assertEqual(c.key_header, "x-test-ops-key")
        self.assertEqual(c.doc_source, "custom.TOOLS")
        self.assertEqual(c.doc_note, " custom tools |")
        with self.assertRaises(Exception):
            c.endpoint = "/mcp/other"  # frozen dataclass

        attached = ExtensionContract(package_ids=("pkg_ops",), admin_mcp=c)
        self.assertIs(attached.admin_mcp, c)

    def test_admin_contributions_collects_non_none_in_order(self) -> None:
        first = _make_contribution("/mcp/first")
        second = _make_contribution("/mcp/second")
        reg = ExtensionRegistry((
            ExtensionContract(package_ids=("p1",), admin_mcp=first),
            ExtensionContract(package_ids=("p2",)),
            ExtensionContract(package_ids=("p3",), admin_mcp=second),
        ))
        self.assertEqual(reg.admin_contributions(), (first, second))

    def test_duplicate_admin_endpoint_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            ExtensionRegistry((
                ExtensionContract(package_ids=("p1",), admin_mcp=_make_contribution("/mcp/dup")),
                ExtensionContract(package_ids=("p2",), admin_mcp=_make_contribution("/mcp/dup")),
            ))

    def test_default_registry_has_exactly_one_drama_contribution(self) -> None:
        registry = get_default_extension_registry()
        self.assertIsNone(registry.for_package("drama_episode").admin_mcp)
        items = registry.admin_contributions()
        self.assertEqual(len(items), 1)
        c = items[0]
        self.assertEqual(c.endpoint, "/mcp/admin/drama-episodes")
        self.assertEqual(c.path_prefixes, ("/api/v1/admin/drama-episodes/",))
        self.assertEqual(c.tool_names, TOOLS)
        self.assertEqual(len(c.tool_names), 5)
        self.assertIs(c.scoped_tools, operator_tools)
        self.assertIs(c.resolve_key, resolve_scope)
        self.assertEqual(c.key_header, "x-zane-episode-key")
        self.assertEqual(c.doc_source, "operator_episode.TOOLS")
        self.assertEqual(c.doc_note, " 运营分集工具；要求 admin 角色与分集操作凭据 |")

        op_registry = OperationRegistry()
        pkg_service = CodePackageService(MemoryPackageRepo())
        auth_service = AuthService(MemoryAuthRepo())
        c.register_operations(op_registry, pkg_service, auth_service)
        self.assertEqual({op.op_id for op in op_registry.operations}, set(TOOLS))

    def test_custom_discovered_extension_contributes_admin_mcp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "custom_ops.py").write_text(textwrap.dedent("""\
                from .contract import AdminMcpContribution, ExtensionContract

                def _register(registry, package_service, auth_service):
                    pass

                CONTRACTS = (
                    ExtensionContract(
                        package_ids=("custom_drama_a",),
                        admin_mcp=AdminMcpContribution(
                            endpoint="/mcp/test-custom-ext",
                            path_prefixes=("/api/v1/custom-ext/",),
                            tool_names=frozenset({"custom_ep_tool"}),
                            scoped_tools=lambda ctx: frozenset({"custom_ep_tool"}),
                            resolve_key=lambda key: "custom_scope" if key == "abc" else None,
                            key_header="x-custom-key",
                            doc_source="custom_ext.TOOLS",
                            doc_note=" custom ext tools |",
                            register_operations=_register,
                        ),
                    ),
                    ExtensionContract(package_ids=("custom_drama_b",)),
                )
                """), encoding="utf-8")
            discovered = discover_extensions(root)
        self.assertIsNone(discovered.for_package("custom_drama_b").admin_mcp)
        items = discovered.admin_contributions()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].endpoint, "/mcp/test-custom-ext")
        self.assertEqual(items[0].path_prefixes, ("/api/v1/custom-ext/",))
        self.assertEqual(items[0].key_header, "x-custom-key")


if __name__ == "__main__":
    unittest.main()
