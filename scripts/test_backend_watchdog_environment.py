import argparse
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts.watch_production_v2 import (
    load_child_environment,
    build_parser,
    _apply_config_defaults,
    hotupdate_cmd_args,
)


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


class WatchdogHotUpdateTests(unittest.TestCase):
    def test_plain_mode_adds_no_hotupdate_flags(self):
        args = build_parser().parse_args([])
        self.assertFalse(args.hot_update_enabled)
        self.assertEqual(hotupdate_cmd_args(args), [])

    def test_config_enables_hotupdate_passthrough(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "watchdog.json"
            path.write_text(
                '{"hotUpdateEnabled":true,"updateRoot":"F:/updates","controlPort":0}',
                encoding="utf-8",
            )
            with patch("scripts.watch_production_v2.HERE", Path(directory) / "source"):
                args = _apply_config_defaults(build_parser(), ["--config-file", str(path)])
            self.assertTrue(args.hot_update_enabled)
            self.assertEqual(args.update_root, "F:/updates")
            self.assertEqual(
                hotupdate_cmd_args(args),
                ["--hot-update-enabled", "--update-root", "F:/updates", "--control-port", "0"],
            )

    def test_hotupdate_without_update_root_fails_closed(self):
        args = build_parser().parse_args(["--hot-update-enabled"])
        with self.assertRaises(ValueError):
            hotupdate_cmd_args(args)

    def test_provenance_requires_sha_and_passes_both(self):
        args = build_parser().parse_args([
            "--hot-update-enabled", "--update-root", "F:/updates",
            "--require-main-provenance",
        ])
        with self.assertRaises(ValueError):
            hotupdate_cmd_args(args)
        args = build_parser().parse_args([
            "--hot-update-enabled", "--update-root", "F:/updates",
            "--require-main-provenance", "--deploy-main-sha", "abc123",
        ])
        self.assertEqual(
            hotupdate_cmd_args(args),
            [
                "--hot-update-enabled", "--update-root", "F:/updates", "--control-port", "0",
                "--require-main-provenance", "--deploy-main-sha", "abc123",
            ],
        )

    def test_cli_flag_overrides_config_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "watchdog.json"
            path.write_text('{"hotUpdateEnabled":false,"updateRoot":"F:/from-config"}', encoding="utf-8")
            with patch("scripts.watch_production_v2.HERE", Path(directory) / "source"):
                args = _apply_config_defaults(
                    build_parser(),
                    ["--config-file", str(path), "--hot-update-enabled", "--update-root", "F:/from-cli"],
                )
            self.assertTrue(args.hot_update_enabled)
            self.assertEqual(args.update_root, "F:/from-cli")

    def test_pause_only_needs_explicit_flag_and_pinned_main(self):
        config = dict(hot_update_enabled=True, update_root="fixture", control_port=0,
                      require_main_provenance=True, deploy_main_sha="a" * 40)
        self.assertNotIn("--admission-pause-only", hotupdate_cmd_args(argparse.Namespace(**config)))
        self.assertIn("--admission-pause-only",
                      hotupdate_cmd_args(argparse.Namespace(**config, admission_pause_only=True)))
        with self.assertRaises(ValueError):
            hotupdate_cmd_args(argparse.Namespace(**config, admission_pause_only="false"))
        config["require_main_provenance"] = False
        with self.assertRaises(ValueError):
            hotupdate_cmd_args(argparse.Namespace(**config, admission_pause_only=True))
