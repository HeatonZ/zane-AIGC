"""Runtime hygiene: no dead type shim, portable Bun discovery, portable Qwen guide."""
from __future__ import annotations

import importlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from backend.core.errors import ApiError

ROOT = Path(__file__).resolve().parents[1]
client = importlib.import_module("backend.js_worker.client")


class EmptyTypeShimTests(unittest.TestCase):
    def test_no_runtime_reference_to_removed_js_shim(self):
        self.assertFalse((ROOT / "src/types.js").exists())
        result = subprocess.run(
            ["git", "grep", "-n", "-E", r"['\"](\.{1,2}/)*types\.js['\"]", "--",
             "src", "scripts", "frontend", "index.html", "package.json", "tsconfig.json", "vite.config.ts"],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertIn(result.returncode, (0, 1), result.stderr)
        self.assertEqual(result.stdout, "")


class BunDiscoveryTests(unittest.TestCase):
    def test_home_bun_is_found_without_machine_specific_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            bun = home / ".bun" / "bin" / ("bun.exe" if os.name == "nt" else "bun")
            bun.parent.mkdir(parents=True)
            bun.write_bytes(b"")
            with mock.patch.object(client.shutil, "which", return_value=None), mock.patch.object(
                client.Path, "home", return_value=home
            ):
                self.assertEqual(client.resolve_bun_executable(), str(bun))

    def test_explicit_path_wins_and_missing_bun_keeps_error_contract(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            explicit = home / "custom-bun.exe"
            explicit.write_bytes(b"")
            with mock.patch.object(client.shutil, "which", return_value=None):
                self.assertEqual(client.resolve_bun_executable(str(explicit)), str(explicit))
            with mock.patch.object(client.shutil, "which", return_value=None), mock.patch.object(
                client.Path, "home", return_value=home / "empty-home"
            ):
                with self.assertRaises(ApiError) as raised:
                    client.resolve_bun_executable()
                self.assertEqual((raised.exception.status_code, raised.exception.code), (503, "BUN_NOT_AVAILABLE"))

    def test_client_source_has_no_user_specific_bun_path(self):
        source = (ROOT / "backend/js_worker/client.py").read_text(encoding="utf-8")
        self.assertNotIn("C:\\Users\\", source)
        self.assertIn("Path.home() / \".bun\" / \"bin\"", source)


class PortableGuideTests(unittest.TestCase):
    def test_qwen_guide_uses_placeholders_and_environment_variables(self):
        guide = (ROOT / "docs/guides/qwen3-tts.md").read_text(encoding="utf-8")
        self.assertNotRegex(guide, r"(?i)[a-z]:[\\/](soft|code|users)[\\/]")
        self.assertIn("QWEN3_TTS_HOME", guide)
        self.assertIn("ZANE_REPO_ROOT", guide)


class GitignoreProtectionTests(unittest.TestCase):
    def test_python_name_match_remains_ignored(self):
        result = subprocess.run(["git", "check-ignore", "--no-index", "-q", "nested/Python"], cwd=ROOT)
        self.assertEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
