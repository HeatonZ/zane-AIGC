"""Tests for hot_update.py check/deploy/auto-prepare/--config-file and cutover_control --config-file."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import cutover_control, hot_update

_PACKAGE_JSON = '{"name":"fixture","private":true,"version":"0.15.0","scripts":{"start":"bun src.mjs"}}'


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _git_init_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    def git(*args: str) -> str:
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

    git("init", "--quiet", "--initial-branch=main", "--template=")
    _write(repo / "backend/core/errors.py", "base")
    _write(repo / "backend/domains/feature.py", "v = 1")
    _write(repo / "backend/requirements.txt", "same")
    _write(repo / "backend/migrations/0001_initial.sql", "SELECT 1")
    _write(repo / "package.json", _PACKAGE_JSON)
    _write(repo / "src/App.tsx", "export const v = 1;")
    git("add", ".")
    git("commit", "-qm", "initial")
    return git("rev-parse", "HEAD")


def _commit(repo: Path, rel: str, content: str, msg: str) -> str:
    _write(repo / rel, content)
    def git(*args: str) -> str:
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
    git("add", rel)
    git("commit", "-qm", msg)
    return git("rev-parse", "HEAD")


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict:
        return self._payload


class _FakeControlClient:
    def __init__(self, *, current_sha: str, frontend_managed: bool = True, release_switch: bool = True,
                 fail_validate: bool = False, update_root: Path | None = None) -> None:
        self.current_sha = current_sha
        self.current_release = "base"
        self.frontend_managed = frontend_managed
        self.release_switch = release_switch
        self.fail_validate = fail_validate
        self.calls: list[tuple[str, str, dict | None]] = []
        self.snapshot_refs: dict[str, int] = {}
        if update_root is not None:
            old_snap = update_root / "old-unreferenced"
            _write(old_snap / "manifest.json", "{}")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def request(self, method: str, path: str, **kwargs):
        body = kwargs.get("json")
        self.calls.append((method, path, body))
        if method == "GET" and path == "/status":
            return _FakeResponse({
                "current": {
                    "generationId": "gen_1",
                    "releaseId": self.current_release,
                    "frontendReleaseId": self.current_release,
                    "sourceSha": self.current_sha,
                },
                "frontendManaged": self.frontend_managed,
                "admission": {
                    "pauseEnabled": self.release_switch,
                    "releaseSwitchSupported": self.release_switch,
                    "uncertain": False,
                },
                "snapshotRefs": self.snapshot_refs,
                "lastValidation": None,
            })
        if method == "POST" and path == "/update":
            if body.get("validateOnly"):
                if self.fail_validate:
                    return _FakeResponse({"detail": {"code": "HOT_UPDATE_VALIDATION_FAILED", "message": "boom"}}, 400)
                return _FakeResponse({"ok": True})
            self.current_sha = body["expectedSha"]
            self.current_release = body["releaseId"]
            self.snapshot_refs = {str(Path(body["snapshotPath"]).resolve()): 1}
            return _FakeResponse({"ok": True})
        raise AssertionError(f"unexpected call: {method} {path}")


class HotUpdateCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.updates = self.root / "updates"
        self.updates.mkdir()
        self.data_dir = self.root / "data"
        self.data_dir.mkdir()
        self.cfg_path = self.root / "watchdog.json"
        self.cfg_path.write_text(json.dumps({
            "dataDir": str(self.data_dir),
            "updateRoot": str(self.updates),
            "databaseDsn": "postgresql://example/db",
            "requireMainProvenance": False,
        }), encoding="utf-8")
        self.base_sha = _git_init_repo(self.repo)

    def _run_cli(self, argv: list[str], client: _FakeControlClient | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        ctx = patch.object(hot_update, "_client", return_value=client) if client is not None else contextlib.nullcontext()
        with ctx, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = hot_update.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_config_file_rejects_path_inside_source_root(self) -> None:
        inside = hot_update.ROOT / ".tmp-bad-cfg.json"
        with self.assertRaises(hot_update.CliError) as ctx:
            hot_update.load_external_config(str(inside))
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_CONFIG_INVALID")

    def test_cutover_control_reads_dsn_from_config_file(self) -> None:
        self.assertEqual(cutover_control._load_config_dsn(str(self.cfg_path)), "postgresql://example/db")

    def test_prepare_auto_generates_release_id_and_dest(self) -> None:
        code, out, err = self._run_cli([
            "prepare", "--config-file", str(self.cfg_path), "--repo-root", str(self.repo), "--commit", self.base_sha,
        ])
        self.assertEqual(code, 0, err)
        manifest_path = Path(out.strip())
        self.assertTrue(manifest_path.is_file())
        self.assertTrue(manifest_path.resolve().is_relative_to(self.updates.resolve()))
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["sourceSha"], self.base_sha)
        self.assertTrue(payload["releaseId"].startswith(f"v0.15.0-{self.base_sha[:8]}-"))

    def test_check_classifies_scene_packages_only_and_restart_reasons(self) -> None:
        # Pure scene-packages change can hot-update without rebuilding frontend.
        pkg_sha = _commit(self.repo, "scene-packages/drama_studio/index.mjs", "export const v = 2;", "package only")
        code, out, _ = self._run_cli([
            "check", "--config-file", str(self.cfg_path), "--repo-root", str(self.repo),
            "--from-commit", self.base_sha, "--commit", pkg_sha, "--skip-preflight",
        ])
        self.assertEqual(code, 0)
        res = json.loads(out)
        self.assertTrue(res["canHotUpdate"])
        self.assertFalse(res["frontendChanged"])
        self.assertFalse(res["willRebuildFrontend"])

        # Version-only package.json bump alongside scene-packages is allowed.
        ver_sha = _commit(
            self.repo, "package.json", _PACKAGE_JSON.replace("0.15.0", "0.15.1"), "bump version"
        )
        code, out, _ = self._run_cli([
            "check", "--config-file", str(self.cfg_path), "--repo-root", str(self.repo),
            "--from-commit", pkg_sha, "--commit", ver_sha, "--skip-preflight",
        ])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["canHotUpdate"])

        # Backend Python code changes now require idle restart rather than Python hot-update.
        backend_sha = _commit(self.repo, "backend/domains/feature.py", "v = 2", "backend only")
        code, out, _ = self._run_cli([
            "check", "--config-file", str(self.cfg_path), "--repo-root", str(self.repo),
            "--from-commit", ver_sha, "--commit", backend_sha, "--skip-preflight",
        ])
        self.assertEqual(code, 2)
        res = json.loads(out)
        self.assertFalse(res["canHotUpdate"])
        self.assertTrue(res["requiresRestart"])
        self.assertIn("non-package file changed", json.dumps(res["restartReasons"]))

        # Frontend changes also require restart (even when frontendManaged=True).
        ui_sha = _commit(self.repo, "src/App.tsx", "export const v = 2;", "ui change")
        code, out, _ = self._run_cli(
            ["check", "--config-file", str(self.cfg_path), "--repo-root", str(self.repo),
             "--commit", ui_sha, "--skip-preflight"],
            client=_FakeControlClient(current_sha=backend_sha, frontend_managed=True),
        )
        self.assertEqual(code, 2)
        res = json.loads(out)
        self.assertFalse(res["canHotUpdate"])
        self.assertTrue(res["frontendChanged"])
        self.assertFalse(res["willRebuildFrontend"])

        prot_sha = _commit(self.repo, "backend/core/errors.py", "changed", "protected change")
        code, out, _ = self._run_cli([
            "check", "--config-file", str(self.cfg_path), "--repo-root", str(self.repo),
            "--from-commit", ui_sha, "--commit", prot_sha, "--skip-preflight",
        ])
        self.assertEqual(code, 2)
        self.assertIn("protected runtime file changed", json.dumps(json.loads(out)["restartReasons"]))

    def test_deploy_noop_and_fail_fast(self) -> None:
        client = _FakeControlClient(current_sha=self.base_sha)
        code, out, _ = self._run_cli(
            ["deploy", "--config-file", str(self.cfg_path), "--repo-root", str(self.repo),
             "--commit", self.base_sha, "--skip-backup", "--skip-preflight"],
            client=client,
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["action"], "noop")
        self.assertFalse(any(m == "POST" for m, _, _ in client.calls))

        prot_sha = _commit(self.repo, "backend/core/errors.py", "changed", "protected")
        client2 = _FakeControlClient(current_sha=self.base_sha)
        code, out, _ = self._run_cli(
            ["deploy", "--config-file", str(self.cfg_path), "--repo-root", str(self.repo),
             "--commit", prot_sha, "--skip-backup", "--skip-preflight"],
            client=client2,
        )
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["action"], "restart-required")
        self.assertFalse(any(m == "POST" for m, _, _ in client2.calls))

    def test_deploy_dry_run_cleans_snapshot_and_full_deploy_runs_drain_and_gc(self) -> None:
        feat_sha = _commit(self.repo, "scene-packages/drama_studio/index.mjs", "export const v = 2;", "package feature")
        client = _FakeControlClient(current_sha=self.base_sha, release_switch=True, update_root=self.updates)

        # Dry run validates and removes temporary snapshot.
        code, out, err = self._run_cli(
            ["deploy", "--config-file", str(self.cfg_path), "--repo-root", str(self.repo),
             "--commit", feat_sha, "--dry-run", "--skip-preflight"],
            client=client,
        )
        self.assertEqual(code, 0, err)
        dry = json.loads(out)
        self.assertEqual(dry["action"], "dry-run-validated")
        self.assertTrue(dry["wouldDrain"])
        # Only old-unreferenced remains.
        self.assertEqual([p.name for p in self.updates.iterdir()], ["old-unreferenced"])
        client.calls.clear()

        # Full deploy runs validate -> apply(drain=True) -> gc.
        code, out, err = self._run_cli(
            ["deploy", "--config-file", str(self.cfg_path), "--repo-root", str(self.repo),
             "--commit", feat_sha, "--skip-backup", "--skip-preflight"],
            client=client,
        )
        self.assertEqual(code, 0, err)
        deployed = json.loads(out)
        self.assertEqual(deployed["action"], "deployed")
        self.assertTrue(deployed["usedDrain"])
        self.assertEqual(deployed["sourceSha"], feat_sha)
        self.assertEqual(len(deployed["gc"]["deleted"]), 1)
        update_posts = [body for m, p, body in client.calls if m == "POST" and p == "/update"]
        self.assertEqual(len(update_posts), 2)
        self.assertTrue(update_posts[0]["validateOnly"])
        self.assertTrue(update_posts[1]["drain"])

    def test_deploy_validate_failure_cleans_created_snapshot(self) -> None:
        feat_sha = _commit(self.repo, "scene-packages/drama_studio/index.mjs", "export const v = 2;", "package feature")
        client = _FakeControlClient(current_sha=self.base_sha, fail_validate=True)
        code, _out, err = self._run_cli(
            ["deploy", "--config-file", str(self.cfg_path), "--repo-root", str(self.repo),
             "--commit", feat_sha, "--skip-backup", "--skip-preflight"],
            client=client,
        )
        self.assertNotEqual(code, 0)
        self.assertIn("HOT_UPDATE_VALIDATION_FAILED", err)
        self.assertEqual(list(self.updates.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
