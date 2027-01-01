"""Contract tests for ugc_commerce dialogue QA manifest + input compatibility."""
from __future__ import annotations

import json
from pathlib import Path
import unittest

from backend.domains.packages.extensions import discover_extensions
from backend.domains.packages.input_validation import validate_package_inputs


class TestUgcDialogueQaContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        root = Path(__file__).resolve().parents[1] / "scene-packages" / "ugc_commerce"
        cls.manifest = json.loads((root / "package.json").read_text(encoding="utf-8"))["zaneScenePackage"]
        cls.by_key = {field["key"]: field for field in cls.manifest["inputs"]}

    def test_asr_executor_and_dialogue_inputs_declared(self) -> None:
        executors = {e["key"]: e for e in self.manifest["executors"]}
        self.assertIn("asr", executors)
        self.assertEqual(executors["asr"]["sceneId"], "video_audio_review")
        self.assertEqual(executors["asr"]["versionId"], "latest")

        qa = self.by_key["dialogue_qa"]
        self.assertEqual(qa["type"], "select")
        self.assertEqual(qa["options"], ["auto", "off", "strict"])
        self.assertEqual(qa["defaultValue"], "auto")

        retries = self.by_key["dialogue_max_retries"]
        self.assertEqual(retries["type"], "number")
        self.assertEqual(retries["minimum"], 0)
        self.assertEqual(retries["maximum"], 2)
        self.assertEqual(retries["defaultValue"], 1)
        self.assertEqual(
            self.by_key["voice_sample_text"]["label"],
            "人物音色样音台词（可选；须与口播语言一致，留空按音色描述语言自动选中/英文样句）",
        )

    def test_dialogue_max_retries_numeric_text_coercion(self) -> None:
        contract = discover_extensions().for_package("ugc_commerce")
        self.assertIsNotNone(contract)
        assert contract is not None
        policy = contract.input_compatibility
        self.assertIn("dialogue_max_retries", policy.numeric_text_fields)
        payload = validate_package_inputs(
            "ugc_commerce",
            self.manifest["inputs"],
            {"dialogue_max_retries": "2", "dialogue_qa": "auto"},
            policy=policy,
        )
        self.assertEqual(payload["dialogue_max_retries"], 2)
        self.assertIsInstance(payload["dialogue_max_retries"], int)

        with self.assertRaises(Exception):
            validate_package_inputs(
                "ugc_commerce",
                self.manifest["inputs"],
                {"dialogue_max_retries": 5, "dialogue_qa": "turbo"},
                policy=policy,
            )


if __name__ == "__main__":
    unittest.main()
