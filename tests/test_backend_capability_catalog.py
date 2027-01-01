"""Capability catalog consistency between backend execution IDs and frontend builtin UI definitions."""
from __future__ import annotations

from pathlib import Path
import re
import sys
import unittest
import tempfile
from unittest.mock import patch

from backend.contracts.ai_docs import _build_admin_app
from backend.engine.providers import core

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.domains.ops.routes import _CAPABILITY_METADATA
from backend.engine.contracts import CORE_CAPABILITY_IDS


CAPABILITIES_TS = ROOT / "src" / "lib" / "contracts" / "capabilities.ts"
ROUTES_PY = ROOT / "backend" / "domains" / "ops" / "routes.py"


def _builtin_core_ids() -> tuple[str, ...]:
    return tuple(re.findall(r'^\s*id:\s*"(core\.[^"]+)"', CAPABILITIES_TS.read_text(encoding="utf-8"), re.MULTILINE))


class CapabilityCatalogConsistencyTest(unittest.TestCase):
    def test_core_execution_ids_metadata_and_frontend_builtin_agree(self) -> None:
        self.assertEqual(len(CORE_CAPABILITY_IDS), 12)
        self.assertEqual(len(set(CORE_CAPABILITY_IDS)), 12)
        self.assertEqual(set(_CAPABILITY_METADATA), set(CORE_CAPABILITY_IDS))
        self.assertEqual(set(_builtin_core_ids()).intersection(CORE_CAPABILITY_IDS), set(CORE_CAPABILITY_IDS))
    def test_qwen_settings_operations_and_capability_ids_are_absent(self) -> None:
        with tempfile.TemporaryDirectory() as data_dir, patch("backend.contracts.ai_docs._external_data_dir", return_value=Path(data_dir)):
            app = _build_admin_app()
        operations = app.state.registry.operations
        self.assertTrue(any(op.op_id == "get_audiocpp_tts_settings" for op in operations))
        self.assertTrue(any(op.op_id == "get_audiocpp_asr_settings" for op in operations))
        self.assertFalse(hasattr(core, "QwenTtsProvider"))
        registered_ids = core.build_default_provider_registry().registered_ids
        self.assertIn("core.audiocpp_tts", registered_ids)
        self.assertIn("core.audiocpp_asr", registered_ids)
        self.assertIn("core.video_interpolate", registered_ids)
        for ids in (CORE_CAPABILITY_IDS, tuple(_CAPABILITY_METADATA), registered_ids, _builtin_core_ids()):
            self.assertNotIn("core.qwen_tts", ids)
        for op in operations:
            for field in (op.op_id, op.path, op.mcp_tool or ""):
                self.assertNotIn("qwen", field.lower(), f"retired Qwen operation remains: {op}")
        for path in app.openapi()["paths"]:
            self.assertNotIn("qwen", path.lower())

    def test_backend_metadata_comes_from_shared_core_capability_ids(self) -> None:
        routes = ROUTES_PY.read_text(encoding="utf-8")
        self.assertIn("for cap_id in CORE_CAPABILITY_IDS:", routes)
        self.assertIn("assert set(_CAPABILITY_METADATA) == set(CORE_CAPABILITY_IDS)", routes)

    def test_frontend_builtin_overlap_fields_match_backend_metadata(self) -> None:
        source = CAPABILITIES_TS.read_text(encoding="utf-8")
        for cap_id, meta in _CAPABILITY_METADATA.items():
            match = re.search(r'^\s*id:\s*"' + re.escape(cap_id) + r'"', source, re.MULTILINE)
            self.assertIsNotNone(match, f"missing builtin definition: {cap_id}")
            assert match is not None
            next_core = re.search(r'^\s*id:\s*"core\.', source[match.end():], re.MULTILINE)
            end = match.end() + next_core.start() if next_core else len(source)
            block = source[match.start():end]
            self.assertIn(f'category: "{meta["category"]}"', block, f"{cap_id}.category drifted")
            self.assertIn(f'legacy: {{ kind: "{meta["legacy"]["kind"]}"', block)
            if "editor: bindings" not in block:
                self.assertIn(f'inputs: "{meta["editor"]["inputs"]}"', block)
                self.assertIn(f'outputs: "{meta["editor"]["outputs"]}"', block)


if __name__ == "__main__":
    unittest.main()