"""Tests for clean git snapshots and manifest verification."""
from __future__ import annotations

from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.hotupdate.snapshot import (
    HotUpdateError,
    SnapshotManifest,
    create_snapshot,
    load_manifest,
    require_update_root,
    verify_snapshot,
    verify_snapshot_from_git,
    _run_git,
)


MANIFEST_NAME = "manifest.json"


def _write_manifest(
    root: Path,
    *,
    source_sha: str = "sha",
    release_id: str = "release-1",
    provenance_mode: str = "dev",
    files: dict[str, str] | None = None,
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / MANIFEST_NAME).write_text(
        json.dumps(
            {
                "sourceSha": source_sha,
                "releaseId": release_id,
                "provenanceMode": provenance_mode,
                "files": files if files is not None else {},
            }
        ),
        encoding="utf-8",
    )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _make_committed_repo(repo: Path) -> tuple[Path, str]:
    """Create a minimal committed git repo with backend/app.py."""
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "test")
    (repo / "backend").mkdir()
    (repo / "backend" / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "backend/app.py")
    _git(repo, "commit", "-qm", "initial")
    return repo, _git_output(repo, "rev-parse", "HEAD")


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

    def test_production_verification_returns_independent_git_copy(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hotupdate-verified-copy-") as tmp:
            base = Path(tmp)
            repo, commit = _make_committed_repo(base / "repo")
            update_root = base / "updates"
            update_root.mkdir()
            supplied = update_root / "supplied"
            manifest = create_snapshot(
                repo, commit, supplied, release_id="production", provenance_mode="main",
                update_root=update_root,
            )

            verified = verify_snapshot_from_git(repo, supplied, manifest, update_root=update_root)
            self.assertIsInstance(verified, Path)
            self.assertNotEqual(verified, supplied)
            self.assertTrue(verified.is_relative_to(update_root))
            self.assertEqual((verified / "backend" / "app.py").read_text(encoding="utf-8"), "x = 1\n")
            self.assertEqual(load_manifest(verified), manifest)
            verify_snapshot(verified, manifest)

            # Changes after provenance verification affect only the untrusted input.
            (supplied / "backend" / "app.py").write_text("x = 2\n", encoding="utf-8")
            (supplied / "backend" / "extra.py").write_text("unapproved = True\n", encoding="utf-8")
            self.assertEqual((verified / "backend" / "app.py").read_text(encoding="utf-8"), "x = 1\n")
            self.assertFalse((verified / "backend" / "extra.py").exists())

    def test_git_timeout_is_reported_as_structured_hotupdate_error(self) -> None:
        with mock.patch(
            "backend.hotupdate.snapshot.subprocess.run",
            side_effect=subprocess.TimeoutExpired("git", timeout=0.01),
        ) as run:
            with self.assertRaises(HotUpdateError) as ctx:
                _run_git(Path("unused"), "rev-parse", "HEAD")
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_SNAPSHOT_GIT_TIMEOUT")
        self.assertEqual(ctx.exception.stage, "snapshot")
        self.assertGreater(run.call_args.kwargs["timeout"], 0)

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

    def test_manifest_path_escape_is_rejected(self) -> None:
        """Manifest file keys must not escape the snapshot root (review finding 1)."""
        with tempfile.TemporaryDirectory(prefix="hotupdate-escape-") as tmp:
            base = Path(tmp)
            root = base / "snapshot"
            outside = base / "outside.txt"
            outside.write_text("secret", encoding="utf-8")
            outside_digest = "2bb80d537b1da3e38bd30361aa855686bde0eacd7162fef6a25fe97bf527a25b"  # sha256("secret")

            manifest = SnapshotManifest(
                source_sha="sha",
                release_id="release-1",
                provenance_mode="dev",
                files={"../outside.txt": outside_digest},
            )
            with self.assertRaises(HotUpdateError) as ctx:
                verify_snapshot(root, manifest)
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_SNAPSHOT_TAMPERED")

            absolute = SnapshotManifest(
                source_sha="sha",
                release_id="release-1",
                provenance_mode="dev",
                files={str(outside): outside_digest},
            )
            with self.assertRaises(HotUpdateError) as abs_ctx:
                verify_snapshot(root, absolute)
            self.assertEqual(abs_ctx.exception.code, "HOT_UPDATE_SNAPSHOT_TAMPERED")

            # load_manifest must also reject unsafe keys before any verification.
            _write_manifest(root, files={"../outside.txt": outside_digest})
            with self.assertRaises(HotUpdateError) as load_ctx:
                load_manifest(root)
            self.assertEqual(load_ctx.exception.code, "HOT_UPDATE_MANIFEST_INVALID")

    def test_symlink_escape_is_rejected(self) -> None:
        """Symlinks that resolve outside the snapshot root must be rejected (review finding 3)."""
        if not hasattr(Path, "symlink_to"):
            self.skipTest("symlinks not supported")
        with tempfile.TemporaryDirectory(prefix="hotupdate-symlink-") as tmp:
            base = Path(tmp)
            root = base / "snapshot"
            root.mkdir()
            outside = base / "outside.txt"
            outside.write_text("secret", encoding="utf-8")
            link = root / "link.txt"
            try:
                link.symlink_to(outside)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")
            digest = "2bb80d537b1da3e38bd30361aa855686bde0eacd7162fef6a25fe97bf527a25b"
            manifest = SnapshotManifest(
                source_sha="sha",
                release_id="release-1",
                provenance_mode="dev",
                files={"link.txt": digest},
            )
            with self.assertRaises(HotUpdateError) as ctx:
                verify_snapshot(root, manifest)
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_SNAPSHOT_TAMPERED")

    def test_load_manifest_rejects_missing_identity(self) -> None:
        """Manifest must carry non-empty sourceSha and releaseId (review finding 5)."""
        with tempfile.TemporaryDirectory(prefix="hotupdate-identity-") as tmp:
            root = Path(tmp) / "snapshot"
            _write_manifest(root, source_sha="")
            with self.assertRaises(HotUpdateError) as ctx:
                load_manifest(root)
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_MANIFEST_INVALID")

            _write_manifest(root, source_sha="sha", release_id="")
            with self.assertRaises(HotUpdateError) as release_ctx:
                load_manifest(root)
            self.assertEqual(release_ctx.exception.code, "HOT_UPDATE_MANIFEST_INVALID")

    def test_require_update_root_guards_callers(self) -> None:
        """Host/CLI callers must obtain an explicit update root (review finding 2)."""
        with tempfile.TemporaryDirectory(prefix="hotupdate-require-root-") as tmp:
            base = Path(tmp)
            with self.assertRaises(HotUpdateError) as ctx:
                require_update_root(None)
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_SNAPSHOT_OUTSIDE_ROOT")
            self.assertEqual(ctx.exception.stage, "snapshot")
            self.assertEqual(require_update_root(base), base.resolve())

    def test_failed_snapshot_leaves_no_partial_destination(self) -> None:
        """A failed extraction must not leave a partially populated destination (review finding 4)."""
        with tempfile.TemporaryDirectory(prefix="hotupdate-atomic-") as tmp:
            base = Path(tmp)
            repo, commit = _make_committed_repo(base / "repo")

            dest = base / "snapshot"
            with self.assertRaises(HotUpdateError) as ctx:
                create_snapshot(repo, commit, dest, release_id="bad", provenance_mode="invalid")
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_MANIFEST_INVALID")
            self.assertFalse(dest.exists())
            self.assertEqual(list(base.glob(".hotupdate-staging-*")), [])

    def test_atomic_promotion_happens_only_after_full_validation(self) -> None:
        """A real extraction failure must not publish a partial destination (round 2)."""
        with tempfile.TemporaryDirectory(prefix="hotupdate-promotion-") as tmp:
            base = Path(tmp)
            repo, commit = _make_committed_repo(base / "repo")

            # A commit that yields an archive with no backend/ forces validation failure
            # *after* extraction has already occurred into staging.
            empty_repo = base / "empty_repo"
            empty_repo.mkdir()
            _git(empty_repo, "init", "-q")
            _git(empty_repo, "config", "user.email", "test@example.invalid")
            _git(empty_repo, "config", "user.name", "test")
            (empty_repo / "README.md").write_text("no backend here\n", encoding="utf-8")
            _git(empty_repo, "add", "README.md")
            _git(empty_repo, "commit", "-qm", "initial")
            empty_commit = _git_output(empty_repo, "rev-parse", "HEAD")

            dest = base / "snapshot"
            with self.assertRaises(HotUpdateError) as ctx:
                create_snapshot(empty_repo, empty_commit, dest, release_id="test-atomic")
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_SNAPSHOT_INVALID")
            self.assertFalse(dest.exists(), "partial snapshot must not be promoted")
            self.assertEqual(list(base.glob(".hotupdate-staging-*")), [])

            # A successful creation promotes the fully validated tree atomically.
            manifest = create_snapshot(repo, commit, dest, release_id="test-atomic")
            self.assertEqual(load_manifest(dest), manifest)
            self.assertTrue((dest / "backend" / "app.py").is_file())
            verify_snapshot(dest, manifest)

    def test_existing_destination_is_never_overwritten(self) -> None:
        """Promotion must never delete a populated destination (round 2 finding 1)."""
        with tempfile.TemporaryDirectory(prefix="hotupdate-overwrite-") as tmp:
            base = Path(tmp)
            repo, commit = _make_committed_repo(base / "repo")

            dest = base / "snapshot"
            dest.mkdir()
            sentinel = dest / "concurrent.txt"
            sentinel.write_text("do not delete", encoding="utf-8")

            with self.assertRaises(HotUpdateError) as ctx:
                create_snapshot(repo, commit, dest, release_id="test-overwrite")
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_SNAPSHOT_DEST_NOT_EMPTY")
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "do not delete")
            self.assertFalse((dest / MANIFEST_NAME).exists())

    def test_create_snapshot_rejects_empty_identity(self) -> None:
        """Creation must not publish a manifest it would itself reject (round 2 finding 2)."""
        with tempfile.TemporaryDirectory(prefix="hotupdate-create-identity-") as tmp:
            base = Path(tmp)
            repo, commit = _make_committed_repo(base / "repo")
            dest = base / "snapshot"

            with self.assertRaises(HotUpdateError) as ctx:
                create_snapshot(repo, commit, dest, release_id="")
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_MANIFEST_INVALID")
            self.assertFalse(dest.exists())

    def test_staging_stays_inside_update_root(self) -> None:
        """Staging must not escape update_root, including for shallow destinations (round 2 finding 3)."""
        with tempfile.TemporaryDirectory(prefix="hotupdate-stage-root-") as tmp:
            base = Path(tmp)
            repo, commit = _make_committed_repo(base / "repo")

            update_root = base / "updates"
            update_root.mkdir()
            # dest is directly inside root; staging must also be inside root,
            # not in the parent of root.
            dest = update_root / "snapshot"
            manifest = create_snapshot(
                repo, commit, dest, release_id="test-stage", update_root=update_root
            )
            self.assertEqual(load_manifest(dest), manifest)
            self.assertEqual(list(base.glob(".hotupdate-staging-*")), [])
            self.assertEqual(list(update_root.glob(".hotupdate-staging-*")), [])
            self.assertTrue((dest / "backend" / "app.py").is_file())

    def test_create_snapshot_creates_missing_nested_parent(self) -> None:
        """Nested destination parents must be created recursively (round 3 finding 2)."""
        with tempfile.TemporaryDirectory(prefix="hotupdate-nested-") as tmp:
            base = Path(tmp)
            repo, commit = _make_committed_repo(base / "repo")

            update_root = base / "updates"
            update_root.mkdir()
            dest = update_root / "releases" / "release-1"
            self.assertFalse(dest.parent.exists())

            manifest = create_snapshot(
                repo, commit, dest, release_id="test-nested", update_root=update_root
            )
            self.assertEqual(load_manifest(dest), manifest)
            self.assertTrue((dest / "backend" / "app.py").is_file())
            verify_snapshot(dest, manifest)

    def test_update_root_itself_is_rejected_as_destination(self) -> None:
        """dest == update_root must be rejected before staging (round 3 finding 3)."""
        with tempfile.TemporaryDirectory(prefix="hotupdate-equal-root-") as tmp:
            base = Path(tmp)
            repo, commit = _make_committed_repo(base / "repo")

            update_root = base / "updates"
            update_root.mkdir()
            with self.assertRaises(HotUpdateError) as ctx:
                create_snapshot(
                    repo, commit, update_root, release_id="test-equal", update_root=update_root
                )
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_SNAPSHOT_OUTSIDE_ROOT")
            # Root must not be polluted with staging or manifest from the failed call.
            self.assertFalse((update_root / MANIFEST_NAME).exists())
            self.assertEqual(list(update_root.glob(".hotupdate-staging-*")), [])
            self.assertFalse((update_root / "backend").exists())

    def test_failed_extraction_leaves_no_destination(self) -> None:
        """A failed git archive must not create dest or leave staging residue (round 3 finding 1)."""
        with tempfile.TemporaryDirectory(prefix="hotupdate-fail-extract-") as tmp:
            base = Path(tmp)
            repo, commit = _make_committed_repo(base / "repo")

            update_root = base / "updates"
            update_root.mkdir()
            dest = update_root / "releases" / "release-1"

            with self.assertRaises(HotUpdateError) as ctx:
                create_snapshot(
                    repo,
                    "does-not-exist",
                    dest,
                    release_id="test-fail-extract",
                    update_root=update_root,
                )
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_SNAPSHOT_GIT_FAILED")
            self.assertFalse(dest.exists(), "failed extraction must not create destination")
            self.assertEqual(list(update_root.glob(".hotupdate-staging-*")), [])

    def test_zip_extraction_failure_leaves_no_destination_or_staging(self) -> None:
        """A failure during zip extraction must leave no destination or staging residue."""
        with tempfile.TemporaryDirectory(prefix="hotupdate-extract-fail-") as tmp:
            base = Path(tmp)
            repo, commit = _make_committed_repo(base / "repo")
            update_root = base / "updates"
            update_root.mkdir()
            dest = update_root / "releases" / "release-1"

            real_extractall = zipfile.ZipFile.extractall
            outer = self
            extraction_failures: list[str] = []

            def fail_after_staging(zf, staging, *args, **kwargs):
                staging = Path(staging)
                staging_dirs = list(staging.parent.glob(".hotupdate-staging-*"))
                outer.assertEqual(len(staging_dirs), 1, "staging must exist before extraction")
                real_extractall(zf, staging, *args, **kwargs)
                extraction_failures.append("forced zip extraction failure")
                raise RuntimeError(extraction_failures[-1])

            with mock.patch(
                "backend.hotupdate.snapshot.zipfile.ZipFile.extractall",
                autospec=True,
                side_effect=fail_after_staging,
            ):
                with self.assertRaisesRegex(RuntimeError, "forced zip extraction failure"):
                    create_snapshot(
                        repo,
                        commit,
                        dest,
                        release_id="test-extract-fail",
                        update_root=update_root,
                    )

            self.assertFalse(dest.exists(), "failed extraction must not publish destination")
            self.assertEqual(list(update_root.glob(".hotupdate-staging-*")), [])
            self.assertFalse(dest.parent.joinpath(MANIFEST_NAME).exists())

    def test_rename_failure_leaves_no_destination_or_staging(self) -> None:
        """A failure during promotion rename must leave no destination or staging residue."""
        with tempfile.TemporaryDirectory(prefix="hotupdate-rename-fail-") as tmp:
            base = Path(tmp)
            repo, commit = _make_committed_repo(base / "repo")
            update_root = base / "updates"
            update_root.mkdir()
            dest = update_root / "releases" / "release-1"

            rename_calls: list[tuple[Path, Path]] = []

            def fail_after_validation(staging, target):
                self.assertEqual(target, dest.resolve())
                self.assertTrue((staging / MANIFEST_NAME).is_file())
                self.assertTrue((staging / "backend" / "app.py").is_file())
                verify_snapshot(staging, load_manifest(staging))
                rename_calls.append((staging, target))
                raise OSError("forced rename failure")

            with mock.patch.object(
                Path, "rename", autospec=True, side_effect=fail_after_validation
            ):
                with self.assertRaisesRegex(OSError, "forced rename failure"):
                    create_snapshot(
                        repo,
                        commit,
                        dest,
                        release_id="test-rename-fail",
                        update_root=update_root,
                    )

            self.assertFalse(dest.exists(), "failed promotion must not publish destination")
            self.assertEqual(list(update_root.glob(".hotupdate-staging-*")), [])
            self.assertEqual(len(rename_calls), 1)
            self.assertEqual(rename_calls[0][1], dest.resolve())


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
