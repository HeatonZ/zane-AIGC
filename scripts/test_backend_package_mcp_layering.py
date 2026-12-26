"""Layering, AST/tokenize cleanliness, export identity, and hot-update loader tests for package_mcp split."""
from __future__ import annotations

import ast
import inspect
import io
from pathlib import Path
import tokenize
import unittest

from backend.contracts import package_mcp, package_mcp_projection, package_mcp_tools
from backend.hotupdate.loader import rewrite_backend_imports

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = ROOT / "backend" / "contracts"
PACKAGE_MCP_PATH = CONTRACTS_DIR / "package_mcp.py"
TOOLS_PATH = CONTRACTS_DIR / "package_mcp_tools.py"
PROJECTION_PATH = CONTRACTS_DIR / "package_mcp_projection.py"

FORBIDDEN_PACKAGE_IDS = ("drama_studio", "story_video", "ai_image", "drama_episode")

EXPECTED_TOOLS_SYMBOLS = (
    "_MEDIA_INPUT_TYPES",
    "_package_has_media_inputs",
    "_planned_credits_float",
    "_field_to_json_schema",
    "_build_action_schema",
    "_format_billable_desc",
    "_auxiliary_tool_definitions",
    "_base_tool_definitions",
)
EXPECTED_PROJECTION_SYMBOLS = (
    "_TOOL_NAME_RE",
    "_RESERVED_TOOL_NAMES",
    "_ProjectedAction",
    "_ProjectedResource",
    "_sanitize_tool_name",
    "_project_package_actions",
    "_project_package_resources",
)


def _is_type_checking_test(test: ast.expr) -> bool:
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return True
    return False


def _runtime_import_modules(tree: ast.Module) -> list[str]:
    """Collect import module names excluding `if TYPE_CHECKING:` subtrees."""
    found: list[str] = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.If) and _is_type_checking_test(node.test):
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level:
                mod = "." * node.level + mod
            found.append(mod)
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return found


def _ast_texts(tree: ast.AST) -> list[str]:
    texts: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            texts.append(node.value)
        elif isinstance(node, ast.Name):
            texts.append(node.id)
        elif isinstance(node, ast.Attribute):
            texts.append(node.attr)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            texts.append(node.name)
        elif isinstance(node, ast.Import):
            texts.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                texts.append(node.module)
            texts.extend(alias.name for alias in node.names)
    return texts


def _comment_texts(source: str) -> list[str]:
    out: list[str] = []
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.COMMENT:
            out.append(tok.string)
    return out


def _contains_token(text: str, tokens: tuple[str, ...]) -> bool:
    return any(t in text for t in tokens)


class PackageMcpLayeringTests(unittest.TestCase):
    def test_token_matcher_controls(self) -> None:
        # Exact business IDs must match; generic hyphenated strings must NOT match
        self.assertTrue(_contains_token("# story_video", FORBIDDEN_PACKAGE_IDS))
        self.assertTrue(_contains_token("# drama_studio", FORBIDDEN_PACKAGE_IDS))
        self.assertFalse(_contains_token("story-timeline", FORBIDDEN_PACKAGE_IDS))
        self.assertFalse(_contains_token("story_video_compose".replace("_", "-"), FORBIDDEN_PACKAGE_IDS))

        # Verify comment tokenizer sees comments AST cannot see
        sample = "# drama_studio note\nVALUE = 1\n"
        self.assertTrue(any("drama_studio" in c for c in _comment_texts(sample)))
        self.assertFalse(any("drama_studio" in t for t in _ast_texts(ast.parse(sample))))

    def test_package_mcp_facade_has_no_business_ids_or_inspect_episode(self) -> None:
        src = PACKAGE_MCP_PATH.read_text(encoding="utf-8")
        tree = ast.parse(src)
        forbidden = FORBIDDEN_PACKAGE_IDS + ("inspect_episode",)

        comment_hits = [c for c in _comment_texts(src) if _contains_token(c, forbidden)]
        ast_hits = [t for t in _ast_texts(tree) if _contains_token(t, forbidden)]
        self.assertEqual(comment_hits, [], f"comments contain business identifiers: {comment_hits}")
        self.assertEqual(ast_hits, [], f"AST contains business identifiers: {ast_hits}")

        # Generic strings like story-timeline (if used by router export) remain allowed
        self.assertTrue(_contains_token("story-timeline", FORBIDDEN_PACKAGE_IDS) is False)

    def test_split_modules_package_id_cleanliness_and_verbatim_descriptions(self) -> None:
        for path in (TOOLS_PATH, PROJECTION_PATH):
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src)
            comment_hits = [c for c in _comment_texts(src) if _contains_token(c, FORBIDDEN_PACKAGE_IDS)]
            ast_hits = [t for t in _ast_texts(tree) if _contains_token(t, FORBIDDEN_PACKAGE_IDS)]
            self.assertEqual(comment_hits, [], f"{path.name} comments: {comment_hits}")
            self.assertEqual(ast_hits, [], f"{path.name} AST: {ast_hits}")

        # Historical external descriptions are intentionally preserved verbatim in package_mcp_tools.py
        # (PR-3c wording neutralization is out of scope; external description must not silently change).
        tools_str_constants = [
            n.value for n in ast.walk(ast.parse(TOOLS_PATH.read_text(encoding="utf-8")))
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
        ]
        joined = "\n".join(tools_str_constants)
        self.assertIn("inspect_episode", joined)
        self.assertTrue(any("角色定妆图、场景图、道具图、分镜图或联系表" in s for s in tools_str_constants))
        self.assertTrue(any("定妆图、分镜图、联系表等" in s for s in tools_str_constants))
        self.assertTrue(any("资产 ID（来自 inspect_episode 或运行结果）" == s for s in tools_str_constants))

        # Spot-check runtime tool descriptions via public tools/list definitions
        base_tools = package_mcp._base_tool_definitions(has_credits=True, has_assets=True, has_runs=True)
        view_asset = next(t for t in base_tools if t["name"] == "view_asset_image")
        self.assertIn("定妆图、分镜图、联系表等", view_asset["description"])

    def test_reexport_identity_and_original_import_surface_preserved(self) -> None:
        self.assertIs(package_mcp._base_tool_definitions, package_mcp_tools._base_tool_definitions)
        for name in EXPECTED_TOOLS_SYMBOLS:
            self.assertIs(getattr(package_mcp, name), getattr(package_mcp_tools, name), name)
        for name in EXPECTED_PROJECTION_SYMBOLS:
            self.assertIs(getattr(package_mcp, name), getattr(package_mcp_projection, name), name)

        # Direct from-imports used by ai_docs.py, ai_doctor.py, scripts/test_backend_ai_docs_contract.py
        from backend.contracts.package_mcp import _base_tool_definitions, create_package_mcp_router

        self.assertIs(_base_tool_definitions, package_mcp_tools._base_tool_definitions)
        self.assertIs(create_package_mcp_router, package_mcp.create_package_mcp_router)

        # Verify ai_docs / ai_doctor import bindings resolve to the exact relocated function
        from backend.contracts import ai_docs, ai_doctor

        self.assertIs(ai_doctor._base_tool_definitions, package_mcp_tools._base_tool_definitions)
        self.assertTrue(callable(ai_docs.render_mcp_tools))

    def test_public_router_signature_unchanged(self) -> None:
        sig = inspect.signature(package_mcp.create_package_mcp_router)
        params = list(sig.parameters.values())
        self.assertEqual(
            [(p.name, p.kind, p.default) for p in params],
            [
                ("package_service", inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.empty),
                ("resolve_context", inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.empty),
                ("run_service", inspect.Parameter.KEYWORD_ONLY, None),
                ("credit_service", inspect.Parameter.KEYWORD_ONLY, None),
                ("asset_service", inspect.Parameter.KEYWORD_ONLY, None),
                ("release_id", inspect.Parameter.KEYWORD_ONLY, "1.0.0"),
                ("mount_root_mcp", inspect.Parameter.KEYWORD_ONLY, False),
            ],
        )

    def test_pure_modules_dependency_direction_and_zero_await(self) -> None:
        tools_tree = ast.parse(TOOLS_PATH.read_text(encoding="utf-8"))
        proj_tree = ast.parse(PROJECTION_PATH.read_text(encoding="utf-8"))

        for label, tree in (("package_mcp_tools", tools_tree), ("package_mcp_projection", proj_tree)):
            awaits = [n for n in ast.walk(tree) if isinstance(n, ast.Await)]
            async_defs = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)]
            self.assertEqual(awaits, [], f"{label} must remain pure (no await)")
            self.assertEqual(async_defs, [], f"{label} must remain pure (no async def)")
            runtime_mods = _runtime_import_modules(tree)
            for m in runtime_mods:
                self.assertNotIn("package_mcp", m.replace("package_mcp_tools", "").replace("package_mcp_projection", ""), f"{label} imports facade: {m}")
                self.assertNotIn("operator_episode", m)
                self.assertNotIn("compat", m)
                self.assertFalse(m.endswith(".service") or m == "service", f"{label} runtime service import: {m}")

        # One-way dependency: projection may import tools; tools must NOT import projection or package_mcp
        tools_runtime = _runtime_import_modules(tools_tree)
        self.assertFalse(any("package_mcp_projection" in m for m in tools_runtime), tools_runtime)

        proj_runtime = _runtime_import_modules(proj_tree)
        proj_local_imports = [m for m in proj_runtime if "package_mcp" in m]
        self.assertTrue(proj_local_imports, "projection is expected to import schema helpers from package_mcp_tools")
        for m in proj_local_imports:
            # Enforce relative one-way import or canonical backend import without facade coupling
            self.assertIn(m, (".package_mcp_tools", "backend.contracts.package_mcp_tools"))

        # tools runtime imports restricted to stdlib + credits.units (pure data/schema module)
        for m in tools_runtime:
            root_mod = m.lstrip(".")
            self.assertTrue(
                root_mod in ("__future__", "typing", "backend.domains.credits.units"),
                f"unexpected runtime import in package_mcp_tools: {m}",
            )

    def test_all_route_decorators_keep_include_in_schema_false(self) -> None:
        tree = ast.parse(PACKAGE_MCP_PATH.read_text(encoding="utf-8"))
        router_calls: list[ast.Call] = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute):
                        if isinstance(dec.func.value, ast.Name) and dec.func.value.id == "router":
                            router_calls.append(dec)
        self.assertEqual(len(router_calls), 4, "expected exactly 4 @router route decorators")
        for call in router_calls:
            kw = {k.arg: k.value for k in call.keywords}
            self.assertIn("include_in_schema", kw)
            val = kw["include_in_schema"]
            self.assertIsInstance(val, ast.Constant)
            self.assertIs(val.value, False)  # type: ignore[union-attr]

    def test_hot_update_loader_rewrite_and_no_dynamic_imports(self) -> None:
        files = sorted(CONTRACTS_DIR.glob("package_mcp*.py"))
        self.assertEqual(
            {p.name for p in files},
            {"package_mcp.py", "package_mcp_tools.py", "package_mcp_projection.py"},
        )
        for path in files:
            src = path.read_text(encoding="utf-8")
            rewritten = rewrite_backend_imports(src, "_zane_gen_contract_test")
            self.assertEqual(len(rewritten.splitlines()), len(src.splitlines()), path.name)
            compile(rewritten, str(path), "exec")

            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name):
                        self.assertNotEqual(node.func.id, "__import__", path.name)
                    if isinstance(node.func, ast.Attribute):
                        self.assertNotEqual(node.func.attr, "import_module", path.name)
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotEqual(alias.name.split(".")[0], "importlib", path.name)
                if isinstance(node, ast.ImportFrom):
                    if node.module == "importlib" or (node.module or "").startswith("importlib."):
                        self.fail(f"importlib import in {path.name}")


if __name__ == "__main__":
    unittest.main()
