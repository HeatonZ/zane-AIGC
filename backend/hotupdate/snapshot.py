"""Clean snapshot creation and integrity verification for backend hot updates.

Snapshots are produced exclusively from committed git content via ``git archive``;
the working tree is never read.  A ``manifest.json`` alongside the extracted
files records the source commit and the SHA256 of every archived file.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import subprocess
import tempfile
from typing import Literal
import zipfile

GIT_TIMEOUT_SECONDS = 30
MANIFEST_NAME = "manifest.json"
_PROVENANCE_MODES = ("main", "dev")


class HotUpdateError(Exception):
    """A hot-update failure carrying a stable machine-readable code and stage."""

    def __init__(self, code: str, message: str = "", stage: str = "") -> None:
        self.code = code
        self.message = message
        self.stage = stage
        super().__init__(message or code)


@dataclass(frozen=True)
class SnapshotManifest:
    source_sha: str
    release_id: str
    provenance_mode: Literal["main", "dev"]
    files: dict[str, str] = field(default_factory=dict)


def _run_git(repo_root: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired as exc:
        raise HotUpdateError(
            code="HOT_UPDATE_SNAPSHOT_GIT_TIMEOUT",
            message=f"git {' '.join(args)} timed out after {GIT_TIMEOUT_SECONDS}s",
            stage="snapshot",
        ) from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        raise HotUpdateError(
            code="HOT_UPDATE_SNAPSHOT_GIT_FAILED",
            message=f"git {' '.join(args)} failed: {detail.strip()}",
            stage="snapshot",
        ) from exc
    return result.stdout.strip()


def _archive_commit(repo_root: Path, source_sha: str, archive: Path) -> None:
    _run_git(repo_root, "archive", "--format=zip", f"--output={archive}", source_sha)


def verify_snapshot_from_git(
    repo_root: Path, snapshot: Path, manifest: SnapshotManifest, *, update_root: Path,
) -> Path:
    """Materialize and return an independent, verified copy of an approved commit."""
    def reject(reason: str) -> HotUpdateError:
        return HotUpdateError(code="HOT_UPDATE_PROVENANCE_REQUIRED", stage="provenance", message=reason)

    def file_hashes(root: Path) -> dict[str, str]:
        files: dict[str, str] = {}
        for directory, dirs, names in root.walk():
            for name in (*dirs, *names):
                path = directory / name
                if path.is_symlink() or path.is_junction():
                    raise reject("production snapshot contains a symlink or junction")
            for name in names:
                path = directory / name
                relative = path.relative_to(root).as_posix()
                if relative != MANIFEST_NAME:
                    with path.open("rb") as stream:
                        files[relative] = hashlib.file_digest(stream, "sha256").hexdigest()
        return files

    update_root = update_root.resolve()
    snapshot = snapshot.resolve()
    if not snapshot.is_relative_to(update_root):
        raise HotUpdateError(
            code="HOT_UPDATE_SNAPSHOT_OUTSIDE_ROOT",
            message="production snapshot must reside under update_root",
            stage="snapshot",
        )

    verified_root: Path | None = None
    try:
        sha = _run_git(repo_root, "rev-parse", "--verify", "--end-of-options", f"{manifest.source_sha}^{{commit}}")
        if sha != manifest.source_sha:
            raise reject("snapshot source SHA must be the full commit hash")
        with tempfile.TemporaryDirectory(prefix="hotupdate-provenance-", dir=update_root) as tmp:
            archive = Path(tmp) / "approved.zip"
            _archive_commit(repo_root, sha, archive)
            with zipfile.ZipFile(archive) as zf:
                unsafe = [entry.filename for entry in zf.infolist() if not _safe_member(entry.filename)]
                if unsafe:
                    raise reject("approved git archive contains an unsafe path")
                approved: dict[str, str] = {}
                for entry in zf.infolist():
                    if entry.is_dir() or entry.filename == MANIFEST_NAME:
                        continue
                    with zf.open(entry) as stream:
                        approved[entry.filename] = hashlib.file_digest(stream, "sha256").hexdigest()
                if manifest.files != approved:
                    raise reject("snapshot manifest does not match the approved git archive")
                if file_hashes(snapshot) != approved:
                    raise reject("supplied production snapshot does not match the approved git archive")

                verified_root = Path(tempfile.mkdtemp(prefix=".hotupdate-verified-", dir=update_root))
                zf.extractall(verified_root)

            if file_hashes(verified_root) != approved:
                raise reject("extracted production snapshot does not match the approved git archive")
            verified_manifest = SnapshotManifest(
                source_sha=sha,
                release_id=manifest.release_id,
                provenance_mode="main",
                files=approved,
            )
            (verified_root / MANIFEST_NAME).write_text(
                json.dumps(
                    {
                        "sourceSha": verified_manifest.source_sha,
                        "releaseId": verified_manifest.release_id,
                        "provenanceMode": verified_manifest.provenance_mode,
                        "files": verified_manifest.files,
                    },
                    indent=2,
                    sort_keys=True,
                    ensure_ascii=False,
                ) + "\n",
                encoding="utf-8",
            )
            # file_hashes(verified_root) already checked every extracted file's SHA256
            # and rejected symlinks/junctions against the approved archive digest map.
            return verified_root
    except (OSError, zipfile.BadZipFile) as exc:
        if verified_root is not None:
            shutil.rmtree(verified_root, ignore_errors=True)
        raise reject("could not verify the production snapshot against git") from exc
    except BaseException:
        if verified_root is not None:
            shutil.rmtree(verified_root, ignore_errors=True)
        raise


def _safe_member(name: str) -> bool:
    """Reject zip entries / manifest keys that could escape an extraction root."""
    if not name or name.endswith("/"):
        return True
    if "\\" in name or name.startswith("/") or PureWindowsPath(name).drive:
        return False
    parts = PurePosixPath(name).parts
    return all(part not in ("", ".", "..") for part in parts)


def require_update_root(update_root: Path | None) -> Path:
    """Return a resolved update root, failing closed when none was configured.

    Host / launcher / CLI callers MUST pass a non-null configured root to
    :func:`create_snapshot` (directly or via this helper).  The optional
    ``update_root`` signature on ``create_snapshot`` is retained only for unit
    compatibility; production call paths must not rely on ``None``.
    """
    if update_root is None:
        raise HotUpdateError(
            code="HOT_UPDATE_SNAPSHOT_OUTSIDE_ROOT",
            message="no update root configured; refusing unmanaged snapshot path",
            stage="snapshot",
        )
    return update_root.resolve()


def create_snapshot(
    repo_root: Path,
    commit: str,
    dest: Path,
    *,
    release_id: str,
    provenance_mode: str = "dev",
    update_root: Path | None = None,
) -> SnapshotManifest:
    """Archive ``commit`` from ``repo_root`` into ``dest`` and return its manifest.

    ``update_root``, when supplied, constrains ``dest`` to that directory tree so
    a snapshot can never be materialized somewhere the host does not manage.

    Production callers (host / launcher / CLI) must pass a non-null configured
    root. See :func:`require_update_root`.
    """
    if provenance_mode not in _PROVENANCE_MODES:
        raise HotUpdateError(
            code="HOT_UPDATE_MANIFEST_INVALID",
            message=f"unsupported provenance_mode: {provenance_mode!r}",
            stage="snapshot",
        )
    if not isinstance(release_id, str) or not release_id.strip():
        raise HotUpdateError(
            code="HOT_UPDATE_MANIFEST_INVALID",
            message="release_id must be a non-empty string",
            stage="snapshot",
        )
    dest = dest.resolve()
    if update_root is not None:
        resolved_root = update_root.resolve()
        if not dest.is_relative_to(resolved_root):
            raise HotUpdateError(
                code="HOT_UPDATE_SNAPSHOT_OUTSIDE_ROOT",
                message=f"snapshot destination {dest} is outside update root {update_root}",
                stage="snapshot",
            )
        if dest == resolved_root:
            raise HotUpdateError(
                code="HOT_UPDATE_SNAPSHOT_OUTSIDE_ROOT",
                message="snapshot destination must be a strict child of update root",
                stage="snapshot",
            )

    source_sha = _run_git(repo_root, "rev-parse", "--verify", f"{commit}^{{commit}}")
    if not source_sha:
        raise HotUpdateError(
            code="HOT_UPDATE_MANIFEST_INVALID",
            message="resolved source commit is empty",
            stage="snapshot",
        )
    # Never overwrite a caller-managed destination: the promotion step only
    # creates a new directory, so concurrent writes cannot be deleted.
    if dest.exists():
        raise HotUpdateError(
            code="HOT_UPDATE_SNAPSHOT_DEST_NOT_EMPTY",
            message=f"snapshot destination already exists: {dest}",
            stage="snapshot",
        )

    # Create the destination's parent chain recursively (never ``dest`` itself),
    # so nested release paths work. Staging lives under update_root when given,
    # otherwise beside dest; either way its parent must exist first.
    dest.parent.mkdir(parents=True, exist_ok=True)
    if update_root is not None:
        staging_parent = resolved_root
    else:
        staging_parent = dest.parent
    staging_parent.mkdir(parents=True, exist_ok=True)

    staging = Path(tempfile.mkdtemp(prefix=".hotupdate-staging-", dir=staging_parent))
    staging = staging.resolve()
    if update_root is not None and not staging.is_relative_to(resolved_root):
        raise HotUpdateError(
            code="HOT_UPDATE_SNAPSHOT_OUTSIDE_ROOT",
            message=f"staging path {staging} is outside update root {update_root}",
            stage="snapshot",
        )
    try:
        with tempfile.TemporaryDirectory(prefix="hotupdate-archive-", dir=staging_parent) as tmp:
            archive = Path(tmp) / "snapshot.zip"
            _archive_commit(repo_root, source_sha, archive)
            with zipfile.ZipFile(archive) as zf:
                unsafe = [info.filename for info in zf.infolist() if not _safe_member(info.filename)]
                if unsafe:
                    raise HotUpdateError(
                        code="HOT_UPDATE_SNAPSHOT_UNSAFE_PATH",
                        message=f"unsafe archive entries: {', '.join(unsafe[:5])}",
                        stage="snapshot",
                    )
                zf.extractall(staging)

        if not (staging / "backend").is_dir():
            raise HotUpdateError(
                code="HOT_UPDATE_SNAPSHOT_INVALID",
                message="snapshot does not contain backend/",
                stage="snapshot",
            )

        files: dict[str, str] = {}
        for path in sorted(staging.rglob("*")):
            if path.is_symlink():
                raise HotUpdateError(
                    code="HOT_UPDATE_SNAPSHOT_UNSAFE_PATH",
                    message=f"snapshot contains a symlink: {path.relative_to(staging).as_posix()}",
                    stage="snapshot",
                )
            if not path.is_file():
                continue
            if path.name == MANIFEST_NAME and path.parent == staging:
                continue
            relative = path.relative_to(staging).as_posix()
            files[relative] = hashlib.sha256(path.read_bytes()).hexdigest()

        manifest = SnapshotManifest(
            source_sha=source_sha,
            release_id=release_id,
            provenance_mode=provenance_mode,  # type: ignore[arg-type]
            files=files,
        )
        (staging / MANIFEST_NAME).write_text(
            json.dumps(
                {
                    "sourceSha": manifest.source_sha,
                    "releaseId": manifest.release_id,
                    "provenanceMode": manifest.provenance_mode,
                    "files": manifest.files,
                },
                indent=2,
                sort_keys=True,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        verify_snapshot(staging, manifest)

        # Promote atomically: rename the fully validated staging tree into place.
        # ``dest`` is required not to exist (checked above), so this rename can
        # never delete or replace a concurrent caller's directory.
        staging.rename(dest)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return manifest


def load_manifest(root: Path) -> SnapshotManifest:
    """Load the manifest written by :func:`create_snapshot` from ``root``."""
    path = root / MANIFEST_NAME
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HotUpdateError(
            code="HOT_UPDATE_MANIFEST_INVALID",
            message=f"cannot read manifest at {path}: {exc}",
            stage="snapshot",
        ) from exc
    if not isinstance(payload, dict):
        raise HotUpdateError(
            code="HOT_UPDATE_MANIFEST_INVALID",
            message="manifest root must be an object",
            stage="snapshot",
        )
    source_sha = payload.get("sourceSha")
    if not isinstance(source_sha, str) or not source_sha:
        raise HotUpdateError(
            code="HOT_UPDATE_MANIFEST_INVALID",
            message="manifest sourceSha must be a non-empty string",
            stage="snapshot",
        )
    release_id = payload.get("releaseId")
    if not isinstance(release_id, str) or not release_id:
        raise HotUpdateError(
            code="HOT_UPDATE_MANIFEST_INVALID",
            message="manifest releaseId must be a non-empty string",
            stage="snapshot",
        )
    provenance_mode = payload.get("provenanceMode")
    if provenance_mode not in _PROVENANCE_MODES:
        raise HotUpdateError(
            code="HOT_UPDATE_MANIFEST_INVALID",
            message=f"unsupported manifest provenanceMode: {provenance_mode!r}",
            stage="snapshot",
        )
    files = payload.get("files")
    if not isinstance(files, dict) or any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in files.items()
    ):
        raise HotUpdateError(
            code="HOT_UPDATE_MANIFEST_INVALID",
            message="manifest files must be a string-to-string mapping",
            stage="snapshot",
        )
    if any(not _safe_member(relative) or relative.endswith("/") for relative in files):
        raise HotUpdateError(
            code="HOT_UPDATE_MANIFEST_INVALID",
            message="manifest files contain an unsafe path",
            stage="snapshot",
        )
    return SnapshotManifest(
        source_sha=source_sha,
        release_id=release_id,
        provenance_mode=provenance_mode,
        files=dict(files),
    )


def verify_snapshot(root: Path, manifest: SnapshotManifest) -> None:
    """Reject a snapshot whose archived files are missing or altered."""
    root_resolved = root.resolve()
    for relative, expected in manifest.files.items():
        if not _safe_member(relative) or relative.endswith("/"):
            raise HotUpdateError(
                code="HOT_UPDATE_SNAPSHOT_TAMPERED",
                message=f"snapshot entry has an unsafe path: {relative}",
                stage="snapshot",
            )
        path = root / relative
        resolved = path.resolve()
        if not resolved.is_relative_to(root_resolved):
            raise HotUpdateError(
                code="HOT_UPDATE_SNAPSHOT_TAMPERED",
                message=f"snapshot entry escapes root: {relative}",
                stage="snapshot",
            )
        if path.is_symlink() or not path.is_file():
            raise HotUpdateError(
                code="HOT_UPDATE_SNAPSHOT_TAMPERED",
                message=f"snapshot file is missing or a symlink: {relative}",
                stage="snapshot",
            )
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != expected:
            raise HotUpdateError(
                code="HOT_UPDATE_SNAPSHOT_TAMPERED",
                message=f"snapshot file hash mismatch: {relative}",
                stage="snapshot",
            )
