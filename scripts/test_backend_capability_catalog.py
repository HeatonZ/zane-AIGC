"""Capability catalog consistency between backend execution IDs and frontend builtin UI definitions."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.domains.ops.routes import _CAPABILITY_METADATA, register_ops_routes
from backend.engine.contracts import CORE_CAPABILITY_IDS
from backend.contracts.registry import OperationRegistry
from backend.core.config import BackendSettings


CAPABILITIES_TS = ROOT / "src" / "lib" / "contracts" / "capabilities.ts"


def _builtin_core_ids() -> tuple[str, ...]:
    text = CAPABILITIES_TS.read_text(encoding="utf-8")
    start = text.index("export const builtinCapabilities")
    return tuple(re.findall(r'^\s*id:\s*"([^"]+)"\s*,\s*version:', text[start:], re.MULTILINE))


class CapabilityCatalogConsistencyTest(unittest.TestCase):
    def test_core_execution_ids_metadata_and_frontend_builtin_agree(self) -> None:
        self.assertEqual(len(CORE_CAPABILITY_IDS), 7)
        self.assertEqual(len(set(CORE_CAPABILITY_IDS)), 7)
        self.assertEqual(set(_CAPABILITY_METADATA), set(CORE_CAPABILITY_IDS))
        builtins = set(_builtin_core_ids())
        self.assertTrue(builtins.intersection(CORE_CAPABILITY_IDS))

    def test_backend_metadata_comes_from_shared_core_capability_ids(self) -> None:
        routes = (ROOT / "backend" / "domains" / "ops" / "routes.py").read_text(encoding="utf-8")
        self.assertIn("for cap_id in CORE_CAPABILITY_IDS:", routes)
        self.assertIn("assert set(_CAPABILITY_METADATA) == set(CORE_CAPABILITY_IDS)", routes)


if __name__ == "__main__":
    unittest.main()