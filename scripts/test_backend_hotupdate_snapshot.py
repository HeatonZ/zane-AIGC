"""Tests for clean git snapshots and manifest verification."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.hotupdate.snapshot import (
    HotUpdateError,
    create_snapshot,
    load_manifest,
    verify_snapshot,
)


MANIFEST_NAME = "manifest.json"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


class TestBackendHotupdateSnapshot(unittest.TestCase):
    def test_manifest_hashes_every_file_and_round_trips(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hotupdate-manifest-") as tmp:
            base = Path(tmp)
            dest = base / "snapshot"
            manifest = create_snapshot(ROOT, "HEAD", dest, release_id="test-1", provenance_mode="dev")
            self.assertEqual(manifest.release_id, "test-1")
            self.assertEqual(manifest.provenance_mode, "dev")
            self.assertEqual(manifest.source_sha, _git_output(ROOT, "rev-parse", "HEAD"))
            self.assertIn("backend/app.py", manifest.files)
            self.assertIn("backend/requirements.txt", manifest.files)
            self.assertNotIn(MANIFEST_NAME, manifest.files)
            for relative, digest in manifest.files.items():
                self.assertEqual(len(digest), 64, relative)
                self.assertTrue((dest / relative).is_file(), relative)
            self.assertEqual(load_manifest(dest), manifest)

    def test_verify_snapshot_detects_tampering(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hotupdate-tamper-") as tmp:
            base = Path(tmp)
            dest = base / "snapshot"
            manifest = create_snapshot(ROOT, "HEAD", dest, release_id="test-2")
            verify_snapshot(dest, manifest)

            (dest / "backend" / "app.py").write_text("tampered", encoding="utf-8")
            with self.assertRaises(HotUpdateError) as ctx:
                verify_snapshot(dest, manifest)
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_SNAPSHOT_TAMPERED")
            self.assertEqual(ctx.exception.stage, "snapshot")

            (dest / "backend" / "app.py").unlink()
            with self.assertRaises(HotUpdateError) as missing:
                verify_snapshot(dest, manifest)
            self.assertEqual(missing.exception.code, "HOT_UPDATE_SNAPSHOT_TAMPERED")

    def test_create_snapshot_archives_git_commit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hotupdate-git-") as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            _git(repo, "init", "-q")
            _git(repo, "config", "user.email", "test@example.invalid")
            _git(repo, "config", "user.name", "test")
            (repo / "backend").mkdir()
            (repo / "backend" / "app.py").write_text("committed = True\n", encoding="utf-8")
            (repo / "package-lock.json").write_text("{}\n", encoding="utf-8")
            _git(repo, "add", "backend/app.py", "package-lock.json")
            _git(repo, "commit", "-qm", "initial")

            commit = _git_output(repo, "rev-parse", "HEAD")
            (repo / "backend" / "app.py").write_text("working = True\n", encoding="utf-8")
            (repo / "backend" / "dirty.py").write_text("dirty = True\n", encoding="utf-8")

            dest = base / "snapshot"
            manifest = create_snapshot(repo, commit, dest, release_id="test-3")
            self.assertEqual(
                (dest / "backend" / "app.py").read_text(encoding="utf-8"),
                "committed = True\n",
            )
            self.assertFalse((dest / "backend" / "dirty.py").exists())
            self.assertEqual(manifest.source_sha, commit)
            verify_snapshot(dest, manifest)

    def test_snapshot_path_outside_update_root_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hotupdate-root-") as tmp:
            base = Path(tmp)
            update_root = base / "updates"
            update_root.mkdir()
            dest = base / "outside"
            with self.assertRaises(HotUpdateError) as ctx:
                create_snapshot(
                    ROOT,
                    "HEAD",
                    dest,
                    release_id="test-4",
                    update_root=update_root,
                )
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_SNAPSHOT_OUTSIDE_ROOT")
            self.assertEqual(ctx.exception.stage, "snapshot")
            self.assertFalse(dest.exists())

            inside = update_root / "snapshot"
            create_snapshot(ROOT, "HEAD", inside, release_id="test-4", update_root=update_root)
            self.assertTrue((inside / MANIFEST_NAME).is_file())


def _git_output(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ).stdout.strip()


if __name__ == "__main__":
    unittest.main()
