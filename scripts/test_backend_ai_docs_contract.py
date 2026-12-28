"""Regression tests: the six docs/ai-* artifacts come from backend sources only."""
from __future__ import annotations

from pathlib import Path
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.contracts.ai_docs import (  # noqa: E402
    AI_DOCUMENTS,
    _build_admin_app,
    _external_data_dir,
    _summarize_drift,
    _table_cell,
    render_ai_contracts,
    render_mcp_tools,
    write_or_check,
)
from backend.domains.packages.extensions import ExtensionRegistry, get_default_extension_registry  # noqa: E402
from backend.domains.packages.extensions.contract import AdminMcpContribution, ExtensionContract  # noqa: E402

_SHARED_APP: object | None = None
_SHARED_DOCUMENTS: dict[str, str] | None = None


def _shared_contracts() -> tuple[dict[str, str], dict[str, str]]:
    """Build the admin app and render all contract documents once per test module."""
    global _SHARED_APP, _SHARED_DOCUMENTS
    if _SHARED_APP is None:
        _SHARED_APP = _build_admin_app()
    if _SHARED_DOCUMENTS is None:
        with patch("backend.contracts.ai_docs._build_admin_app", return_value=_SHARED_APP):
            _SHARED_DOCUMENTS = render_ai_contracts()
    registry = _SHARED_APP.state.registry  # type: ignore[attr-defined]
    summaries = {op.mcp_tool: op.summary for op in registry.operations if op.mcp_tool}
    return _SHARED_DOCUMENTS, summaries


def _contribution(endpoint: str, tools: set[str], *, doc_note: str = "测试运营工具 |") -> AdminMcpContribution:
    return AdminMcpContribution(
        endpoint=endpoint,
        path_prefixes=("/api/test/",),
        tool_names=frozenset(tools),
        scoped_tools=lambda ctx: frozenset(tools),
        resolve_key=lambda value: None,
        key_header="x-test-key",
        doc_source="test.TOOLS",
        doc_note=doc_note,
        register_operations=lambda *args: None,
    )


def _registry_with(*contributions: AdminMcpContribution) -> ExtensionRegistry:
    return ExtensionRegistry(
        ExtensionContract(package_ids=(f"pkg_{index}",), admin_mcp=contribution)
        for index, contribution in enumerate(contributions)
    )


def _render_with(registry: ExtensionRegistry) -> str:
    with patch("backend.domains.packages.extensions.get_default_extension_registry", return_value=registry):
        return render_mcp_tools()


def _operator_section(text: str, endpoint: str) -> str:
    marker = f"## `POST {endpoint}` 运营工具"
    start = text.index(marker)
    rest = text[start:]
    end = rest.find("\n## ", len(marker))
    return rest if end < 0 else rest[:end]


class AiDocsContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.documents, _ = _shared_contracts()
        cls.documents = render_ai_contracts()

    def test_generated_documents_match_repository(self) -> None:
        documents = self.documents
        self.assertEqual(set(documents), set(AI_DOCUMENTS))
        self.assertTrue(all(documents[name].strip() for name in AI_DOCUMENTS))
        with patch("backend.contracts.ai_docs.render_ai_contracts", return_value=documents):
            self.assertFalse(write_or_check(ROOT, check=True))

    def test_catalogue_covers_live_registry(self) -> None:
        documents = self.documents
        app_doc = documents["docs/ai-openapi.json"]
        self.assertIn('"x-zane-audience":"admin"', app_doc)
        operations = _operations(app_doc)
        operations_md = documents["docs/ai-operations.md"]
        tools_md = documents["docs/ai-tools.md"]
        for operation in operations:
            self.assertIn(f"## {operation['opId']}", operations_md)
            self.assertNotIn(f"## {operation['opId']}", tools_md)
        self.assertEqual(operations_md.count("\n## "), len(operations))
        for name in _mounted_tool_names():
            self.assertIn(name, tools_md)
        self.assertIn("bun run docs:ai", operations_md)
    def test_export_ignores_tmpdir_inside_source_root(self) -> None:
        with patch.dict(os.environ, {"TMPDIR": str(ROOT), "TEMP": str(ROOT), "TMP": str(ROOT)}):
            data_dir = _external_data_dir()
        self.assertFalse(data_dir.resolve().is_relative_to(ROOT.resolve()))

    def test_external_data_dir_survives_missing_home_directory(self) -> None:
        with (
            patch.dict(os.environ, {"TMPDIR": str(ROOT), "TEMP": str(ROOT), "TMP": str(ROOT)}),
            patch("backend.contracts.ai_docs.Path.home", side_effect=RuntimeError("Could not determine home directory.")),
        ):
            data_dir = _external_data_dir()
        self.assertFalse(data_dir.resolve().is_relative_to(ROOT.resolve()))

    def test_drift_is_detected(self) -> None:
        with patch("backend.contracts.ai_docs.render_ai_contracts", return_value=self.documents):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertTrue(write_or_check(root, check=True))
                self.assertIn("文件缺失", buf.getvalue())
                self.assertIn("bun run check:fast:fix", buf.getvalue())
                for name in AI_DOCUMENTS:
                    target = root / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("stale\n", encoding="utf-8")
                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertTrue(write_or_check(root, check=True))
                self.assertIn("AI contract drift: docs/ai-openapi.json", buf.getvalue())
                with redirect_stdout(io.StringIO()):
                    self.assertFalse(write_or_check(root, check=False))
                    self.assertFalse(write_or_check(root, check=True))

    def test_drift_summary_reports_openapi_operations_and_mcp_tools(self) -> None:
        import json

        expected_openapi = json.dumps(
            {
                "paths": {"/api/a": {}, "/api/b": {}},
                "x-zane-operations": [
                    {"opId": "op_keep", "summary": "v2"},
                    {"opId": "op_added", "summary": "new"},
                ],
            }
        )
        actual_openapi = json.dumps(
            {
                "paths": {"/api/a": {}, "/api/old": {}},
                "x-zane-operations": [
                    {"opId": "op_keep", "summary": "v1"},
                    {"opId": "op_removed", "summary": "old"},
                ],
            }
        )
        openapi_summary = _summarize_drift("docs/ai-openapi.json", actual_openapi, expected_openapi)
        self.assertIn("+opId[op_added]", openapi_summary)
        self.assertIn("-opId[op_removed]", openapi_summary)
        self.assertIn("~opId[op_keep]", openapi_summary)
        self.assertIn("+path[/api/b]", openapi_summary)
        self.assertIn("-path[/api/old]", openapi_summary)

        tools_summary = _summarize_drift(
            "docs/ai-tools.md",
            "| `tool_old` | read | old |\n| `tool_same` | read | same |\n",
            "| `tool_new` | write | new |\n| `tool_same` | read | same |\n",
        )
        self.assertIn("+tool[tool_new]", tools_summary)
        self.assertIn("-tool[tool_old]", tools_summary)

        ops_summary = _summarize_drift("docs/ai-operations.md", "## old_op\n", "## new_op\n")
        self.assertIn("+op[new_op]", ops_summary)
        self.assertIn("-op[old_op]", ops_summary)

        self.assertEqual(_summarize_drift("docs/ai-openapi.json", "{bad json", expected_openapi), "OpenAPI JSON 无法解析")
        self.assertIn("backend/contracts/guide/", _summarize_drift("docs/ai-operator.md", "a", "b"))


class McpToolsContributionGroupingTest(unittest.TestCase):
    documents: dict[str, str] = {}
    summaries: dict[str, str] = {}

    @classmethod
    def setUpClass(cls) -> None:
        cls.documents, cls.summaries = _shared_contracts()

    def test_each_contribution_renders_its_own_tool_table(self) -> None:
        registry = _registry_with(
            _contribution("/mcp/admin/alpha", {"alpha_tool", "shared_tool"}),
            _contribution("/mcp/admin/beta", {"beta_tool"}),
        )
        text = _render_with(registry)
        self.assertIn("## `POST /mcp/admin/alpha` 运营工具", text)
        self.assertIn("## `POST /mcp/admin/beta` 运营工具", text)
        alpha = _operator_section(text, "/mcp/admin/alpha")
        beta = _operator_section(text, "/mcp/admin/beta")
        self.assertIn("| `alpha_tool` |", alpha)
        self.assertIn("| `shared_tool` |", alpha)
        self.assertNotIn("| `beta_tool` |", alpha)
        self.assertIn("| `beta_tool` |", beta)
        self.assertNotIn("| `alpha_tool` |", beta)
        self.assertNotIn("| `shared_tool` |", beta)

    def test_shared_tool_name_is_not_merged_across_endpoints(self) -> None:
        registry = _registry_with(
            _contribution("/mcp/admin/alpha", {"shared_tool"}),
            _contribution("/mcp/admin/beta", {"shared_tool"}),
        )
        text = _render_with(registry)
        self.assertEqual(text.count("| `shared_tool` |"), 2)
        for endpoint in ("/mcp/admin/alpha", "/mcp/admin/beta"):
            self.assertIn(f"## `POST {endpoint}` 运营工具", text)
            self.assertEqual(_operator_section(text, endpoint).count("| `shared_tool` |"), 1)

    def test_zero_contributions_render_no_drama_operator_section(self) -> None:
        text = _render_with(ExtensionRegistry(()))
        self.assertNotIn("drama-episodes", text)
        self.assertNotIn("分集", text)
        self.assertNotIn("运营工具（", text)
        self.assertIn("## `POST /mcp` 基础工具", text)
        self.assertIn("## `POST /mcp/packages/{package_id}` 场景包工具", text)

    def test_operator_section_uses_contribution_doc_note(self) -> None:
        text = _render_with(_registry_with(_contribution("/mcp/admin/alpha", {"alpha_tool"}, doc_note="测试凭据说明 |")))
        self.assertIn("## `POST /mcp/admin/alpha` 运营工具", text)
        section = _operator_section(text, "/mcp/admin/alpha")
        self.assertIn("测试凭据说明", section)
        self.assertNotIn("测试凭据说明 |", section)

    def test_empty_doc_note_renders_header_directly_before_table(self) -> None:
        text = _render_with(_registry_with(_contribution("/mcp/admin/alpha", {"alpha_tool"}, doc_note="")))
        self.assertIn("## `POST /mcp/admin/alpha` 运营工具", text)
        section = _operator_section(text, "/mcp/admin/alpha")
        self.assertIn("## `POST /mcp/admin/alpha` 运营工具（1）\n\n| 工具 | 说明 |", section)

    def test_default_contribution_section_lists_its_tools(self) -> None:
        tools_md = self.documents["docs/ai-tools.md"]
        contributions = get_default_extension_registry().admin_contributions()
        self.assertTrue(contributions)
        for contribution in contributions:
            self.assertIn(f"## `POST {contribution.endpoint}` 运营工具", tools_md)
            section = _operator_section(tools_md, contribution.endpoint)
            self.assertEqual(section.count("\n| `"), len(contribution.tool_names))
            for name in contribution.tool_names:
                self.assertIn(f"| `{name}` |", section)

    def test_default_operator_rows_keep_registry_summaries(self) -> None:
        tools_md = self.documents["docs/ai-tools.md"]
        for contribution in get_default_extension_registry().admin_contributions():
            section = _operator_section(tools_md, contribution.endpoint)
            for name in contribution.tool_names:
                self.assertIn(f"| `{name}` | {_table_cell(self.summaries[name])} |", section)

    def test_render_ai_contracts_is_byte_identical_across_runs(self) -> None:
        self.assertEqual(render_ai_contracts(), self.documents)


def _operations(app_doc: str):  # pragma: no cover - small helper kept local to the test
    import json

    return json.loads(app_doc)["x-zane-operations"]


def _mounted_tool_names() -> list[str]:
    """Derive the documented MCP tool surface from the code that mounts it."""
    from backend.contracts.package_mcp import _base_tool_definitions

    base = [tool["name"] for tool in _base_tool_definitions(has_credits=True, has_assets=True, has_runs=True)]
    contributions = get_default_extension_registry().admin_contributions()
    operator = sorted({name for contribution in contributions for name in contribution.tool_names})
    return base + operator


if __name__ == "__main__":
    unittest.main()
