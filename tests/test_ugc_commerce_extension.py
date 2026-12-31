"""Unit tests for the ugc_commerce package extension contract."""
from __future__ import annotations

import json
from pathlib import Path
import unittest

from backend.domains.packages.extensions import discover_extensions


class TestUgcCommerceExtension(unittest.TestCase):
    def test_extension_discovered_with_expected_capabilities(self) -> None:
        registry = discover_extensions()
        contract = registry.for_package("ugc_commerce")
        self.assertIsNotNone(contract)
        assert contract is not None
        self.assertTrue(contract.user_state)
        self.assertTrue(contract.asset_save)
        self.assertIn("episode-video", contract.export_kinds)
        self.assertIn("episode-video", contract.export_handlers)
        self.assertIn("segment-audio", contract.export_handlers)
        self.assertEqual(contract.input_compatibility.default_action, "produce_clip")
        self.assertIsNotNone(contract.title_projection)
        assert contract.title_projection is not None
        self.assertEqual(
            contract.title_projection(
                {"product_id": "轻透防晒乳", "video_no": "v01", "clip_id": "c01"},
                "单镜出片",
            ),
            "轻透防晒乳 · v01 · c01 单镜出片",
        )
        self.assertEqual(
            contract.title_projection({"creator_id": "小美"}, "保存达人档案"),
            "达人 小美 · 保存达人档案",
        )

    def test_manifest_and_admin_ui_exist(self) -> None:
        root = Path(__file__).resolve().parents[1] / "scene-packages" / "ugc_commerce"
        manifest = json.loads((root / "package.json").read_text(encoding="utf-8"))
        pkg = manifest["zaneScenePackage"]
        self.assertEqual(pkg["title"], "AI 真人 UGC 带货")
        self.assertTrue(pkg["adminRuns"]["enabled"])
        self.assertTrue((root / pkg["adminRuns"]["uiEntry"]).is_file())
        self.assertTrue((root / pkg["entry"]).is_file())


if __name__ == "__main__":
    unittest.main()
