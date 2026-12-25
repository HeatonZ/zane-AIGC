"""Tests for scripts/runtime_config.py and direct start.py config/provenance handling."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts.runtime_config import (
    apply_start_config_defaults,
    load_child_environment,
    validate_hotupdate_config_args,
)
from scripts.start import LauncherUnavailable, _prepare_initial_snapshot, build_cli_parser


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        [
            "git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args,
        ],
        cwd=repo,
        text=True,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    ).strip()


class RuntimeConfigTests(unittest.TestCase):
    def test_no_env_file_preserves_inherited(self) -> None:
        source = {"A": "original"}
        self.assertEqual(load_child_environment("", source), source)
        self.assertIsNot(load_child_environment("", source), source)

    def test_literal_values_quotes_and_process_priority(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "providers.env"
            path.write_text('# comment\nA="from-file"\nB=literal=$(not-executed)\nC=\n', encoding="utf-8-sig")
            result = load_child_environment(str(path), {"A": "inherited"}, source_root=root / "source")
            self.assertEqual(result, {"A": "inherited", "B": "literal=$(not-executed)", "C": ""})

    def test_rejects_missing_source_root_and_bad_entries(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "bad.env"
            path.write_text("NOT VALID=hidden-value", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_child_environment(str(path), {}, source_root=root / "source")
            with self.assertRaises(ValueError):
                load_child_environment(str(root / "missing.env"), {}, source_root=root / "source")
            path.write_text("A=valid", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_child_environment(str(path), {}, source_root=root)

    def test_apply_start_config_defaults_reads_utf8_bom_and_allows_cli_override(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg = root / "workbench.json"
            cfg.write_bytes(
                b"\xef\xbb\xbf"
                + json.dumps({
                    "bindAdminHost": "0.0.0.0",
                    "adminPort": 8799,
                    "publicPort": 8800,
                    "withFrontend": True,
                    "envFile": "providers.env",
                    "hotUpdateEnabled": True,
                    "updateRoot": str(root / "updates"),
                    "requireMainProvenance": True,
                    "deployMainSha": "a" * 40,
                    "admissionReleaseSwitch": True,
                }).encode("utf-8")
            )
            args = apply_start_config_defaults(
                build_cli_parser(),
                ["--config-file", str(cfg), "--port", "9001"],
                source_root=root / "source",
            )
            self.assertTrue(args.backend_v2_preview)
            self.assertTrue(args.production)
            self.assertEqual(args.host, "0.0.0.0")
            self.assertEqual(args.port, 9001)
            self.assertEqual(args.public_port, 8800)
            self.assertEqual(args.env_file, "providers.env")
            self.assertTrue(args.with_frontend)
            self.assertTrue(args.admission_release_switch)
            validate_hotupdate_config_args(args)

    def test_rejects_invalid_boolean_and_mutual_exclusion(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg = root / "bad.json"
            cfg.write_text(json.dumps({"admissionPauseOnly": "false"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                apply_start_config_defaults(
                    build_cli_parser(), ["--config-file", str(cfg)], source_root=root / "source"
                )

            cfg.write_text(json.dumps({
                "hotUpdateEnabled": True,
                "updateRoot": str(root / "updates"),
                "requireMainProvenance": True,
                "admissionPauseOnly": True,
                "admissionReleaseSwitch": True,
            }), encoding="utf-8")
            both = apply_start_config_defaults(
                build_cli_parser(), ["--config-file", str(cfg)], source_root=root / "source"
            )
            with self.assertRaises(ValueError):
                validate_hotupdate_config_args(both)

    def test_hotupdate_requires_update_root(self) -> None:
        args = build_cli_parser().parse_args(["--hot-update-enabled"])
        with self.assertRaises(ValueError):
            validate_hotupdate_config_args(args)

    def test_env_file_supplies_database_dsn_and_roots_after_parse(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env_file = root / "providers.env"
            env_file.write_text(
                "ZANE_DATABASE_DSN=postgresql://from-env-file/db\n"
                "ZANE_RELEASE_ID=rel-from-env\n"
                f"ZANE_PACKAGES_ROOT={root / 'pkgs'}\n"
                f"ZANE_ASSETS_ROOT={root / 'assets'}\n",
                encoding="utf-8",
            )
            cfg = root / "workbench.json"
            cfg.write_text(json.dumps({"envFile": str(env_file)}), encoding="utf-8")

            from scripts.start import main as start_main

            captured_env: dict[str, str] = {}

            def _stop_early(_self, **_kwargs):
                raise ValueError("stop-test")

            with patch.dict(os.environ, {}, clear=False):
                for key in ("ZANE_DATABASE_DSN", "ZANE_RELEASE_ID", "ZANE_PACKAGES_ROOT", "ZANE_ASSETS_ROOT"):
                    os.environ.pop(key, None)
                with (
                    patch("scripts.start.HERE", root / "source"),
                    patch("backend.core.config.BackendSettings", side_effect=lambda **kw: captured_env.update(kw) or _stop_early(None)),
                ):
                    code = start_main(["--config-file", str(cfg)])
            self.assertEqual(code, 2)
            self.assertEqual(captured_env["database_dsn"], "postgresql://from-env-file/db")
            self.assertEqual(captured_env["release_id"], "rel-from-env")


class StartProvenanceBaselineTests(unittest.TestCase):
    def test_head_ahead_of_stale_deploy_sha_but_on_origin_main_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            updates = root / "updates"
            repo.mkdir()
            updates.mkdir()
            _git(repo, "init", "--quiet", "--initial-branch=main", "--template=")
            (repo / "backend").mkdir()
            (repo / "backend" / "app.py").write_text("x = 1", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-qm", "old")
            old_sha = _git(repo, "rev-parse", "HEAD")

            (repo / "backend" / "app.py").write_text("x = 2", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-qm", "new")
            new_sha = _git(repo, "rev-parse", "HEAD")
            _git(repo, "update-ref", "refs/remotes/origin/main", new_sha)

            args = build_cli_parser().parse_args([
                "--hot-update-enabled",
                "--update-root", str(updates),
                "--require-main-provenance",
                "--deploy-main-sha", old_sha,
            ])
            with patch("scripts.start.HERE", repo):
                _root, snapshot, deploy_sha, dirty = _prepare_initial_snapshot(
                    args, "rel-test", database_configured=True
                )
            self.assertFalse(dirty)
            self.assertEqual(deploy_sha, new_sha)
            self.assertTrue((snapshot / "manifest.json").is_file())

            # Unmerged branch commit must still be rejected.
            _git(repo, "checkout", "-qb", "feature/unmerged", old_sha)
            (repo / "backend" / "app.py").write_text("x = 999", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-qm", "unmerged")
            with patch("scripts.start.HERE", repo):
                with self.assertRaises(LauncherUnavailable):
                    _prepare_initial_snapshot(args, "rel-bad", database_configured=True)


if __name__ == "__main__":
    unittest.main()
