import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts.watch_production_v2 import load_child_environment, build_parser, _apply_config_defaults


class WatchdogEnvironmentTests(unittest.TestCase):
    def test_no_file_preserves_inherited(self):
        source = {"A": "original"}
        self.assertEqual(load_child_environment("", source), source)
        self.assertIsNot(load_child_environment("", source), source)

    def test_literal_values_quotes_and_process_priority(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "providers.env"
            path.write_text('# comment\nA="from-file"\nB=literal=$(not-executed)\nC=\n', encoding="utf-8-sig")
            with patch("scripts.watch_production_v2.HERE", Path(directory) / "source"):
                result = load_child_environment(str(path), {"A": "inherited"})
            self.assertEqual(result, {"A": "inherited", "B": "literal=$(not-executed)", "C": ""})

    def test_rejects_missing_source_root_and_bad_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "bad.env"
            path.write_text('NOT VALID=hidden-value', encoding="utf-8")
            with patch("scripts.watch_production_v2.HERE", root / "source"):
                with self.assertRaises(ValueError):
                    load_child_environment(str(path), {})
                with self.assertRaises(ValueError):
                    load_child_environment(str(root / "missing.env"), {})
            path.write_text('A=valid', encoding="utf-8")
            with patch("scripts.watch_production_v2.HERE", root):
                with self.assertRaises(ValueError):
                    load_child_environment(str(path), {})

    def test_env_file_config_and_cli_override(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "watchdog.json"
            path.write_text('{"envFile":"configured.env"}', encoding="utf-8")
            with patch("scripts.watch_production_v2.HERE", Path(directory) / "source"):
                args = _apply_config_defaults(build_parser(), ["--config-file", str(path)])
                self.assertEqual(args.env_file, "configured.env")
                args = _apply_config_defaults(build_parser(), ["--config-file", str(path), "--env-file", "explicit.env"])
                self.assertEqual(args.env_file, "explicit.env")
