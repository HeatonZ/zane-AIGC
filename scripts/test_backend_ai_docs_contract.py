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
    _external_data_dir,
    render_ai_contracts,
    write_or_check,
)


class AiDocsContractTest(unittest.TestCase):
    documents: dict[str, str] = {}

    @classmethod
    def setUpClass(cls) -> None:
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
        self.assertIn("bun run docs:ai", tools_md)

    def test_export_ignores_tmpdir_inside_source_root(self) -> None:
        with patch.dict(os.environ, {"TMPDIR": str(ROOT), "TEMP": str(ROOT), "TMP": str(ROOT)}):
            data_dir = _external_data_dir()
        self.assertFalse(data_dir.resolve().is_relative_to(ROOT.resolve()))

    def test_drift_is_detected(self) -> None:
        with patch("backend.contracts.ai_docs.render_ai_contracts", return_value=self.documents):
            with redirect_stdout(io.StringIO()), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.assertTrue(write_or_check(root, check=True))
                for name in AI_DOCUMENTS:
                    target = root / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("stale\n", encoding="utf-8")
                self.assertTrue(write_or_check(root, check=True))
                self.assertFalse(write_or_check(root, check=False))
                self.assertFalse(write_or_check(root, check=True))


def _operations(app_doc: str):  # pragma: no cover - small helper kept local to the test
    import json

    return json.loads(app_doc)["x-zane-operations"]


def _mounted_tool_names() -> list[str]:
    """Derive the documented MCP tool surface from the code that mounts it."""
    from backend.contracts.package_mcp import _base_tool_definitions
    from backend.domains.packages.operator_episode import TOOLS

    base = [tool["name"] for tool in _base_tool_definitions(has_credits=True, has_assets=True, has_runs=True)]
    return base + sorted(TOOLS)


if __name__ == "__main__":
    unittest.main()
