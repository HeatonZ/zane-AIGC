"""Clean snapshot creation and integrity verification for backend hot updates.

Snapshots are produced exclusively from committed git content via ``git archive``;
the working tree is never read.  A ``manifest.json`` alongside the extracted
files records the source commit and the SHA256 of every archived file.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
import subprocess
import tempfile
from typing import Literal
import zipfile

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
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        raise HotUpdateError(
            code="HOT_UPDATE_SNAPSHOT_GIT_FAILED",
            message=f"git {' '.join(args)} failed: {detail.strip()}",
            stage="snapshot",
        ) from exc
    return result.stdout.strip()


def _safe_member(name: str) -> bool:
    """Reject zip entries that could escape the extraction root."""
    if not name or name.endswith("/"):
        return True
    if "\\" in name or name.startswith("/") or PureWindowsPath(name).drive:
        return False
    parts = PurePosixPath(name).parts
    return all(part not in ("", ".", "..") for part in parts)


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
    """
    if provenance_mode not in _PROVENANCE_MODES:
        raise HotUpdateError(
            code="HOT_UPDATE_MANIFEST_INVALID",
            message=f"unsupported provenance_mode: {provenance_mode!r}",
            stage="snapshot",
        )
    if update_root is not None and not dest.resolve().is_relative_to(update_root.resolve()):
        raise HotUpdateError(
            code="HOT_UPDATE_SNAPSHOT_OUTSIDE_ROOT",
            message=f"snapshot destination {dest} is outside update root {update_root}",
            stage="snapshot",
        )

    source_sha = _run_git(repo_root, "rev-parse", "--verify", f"{commit}^{{commit}}")
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    if any(dest.iterdir()):
        raise HotUpdateError(
            code="HOT_UPDATE_SNAPSHOT_DEST_NOT_EMPTY",
            message=f"snapshot destination is not empty: {dest}",
            stage="snapshot",
        )

    with tempfile.TemporaryDirectory(prefix="hotupdate-archive-") as tmp:
        archive = Path(tmp) / "snapshot.zip"
        _run_git(
            repo_root,
            "archive",
            "--format=zip",
            f"--output={archive}",
            source_sha,
        )
        with zipfile.ZipFile(archive) as zf:
            unsafe = [info.filename for info in zf.infolist() if not _safe_member(info.filename)]
            if unsafe:
                raise HotUpdateError(
                    code="HOT_UPDATE_SNAPSHOT_UNSAFE_PATH",
                    message=f"unsafe archive entries: {', '.join(unsafe[:5])}",
                    stage="snapshot",
                )
            zf.extractall(dest)

    if not (dest / "backend").is_dir():
        raise HotUpdateError(
            code="HOT_UPDATE_SNAPSHOT_INVALID",
            message="snapshot does not contain backend/",
            stage="snapshot",
        )

    files: dict[str, str] = {}
    for path in sorted(dest.rglob("*")):
        if not path.is_file() or path.name == MANIFEST_NAME and path.parent == dest:
            continue
        relative = path.relative_to(dest).as_posix()
        files[relative] = hashlib.sha256(path.read_bytes()).hexdigest()

    manifest = SnapshotManifest(
        source_sha=source_sha,
        release_id=release_id,
        provenance_mode=provenance_mode,  # type: ignore[arg-type]
        files=files,
    )
    (dest / MANIFEST_NAME).write_text(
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
    return SnapshotManifest(
        source_sha=str(payload.get("sourceSha", "")),
        release_id=str(payload.get("releaseId", "")),
        provenance_mode=provenance_mode,
        files=dict(files),
    )


def verify_snapshot(root: Path, manifest: SnapshotManifest) -> None:
    """Reject a snapshot whose archived files are missing or altered."""
    for relative, expected in manifest.files.items():
        path = root / relative
        if not path.is_file():
            raise HotUpdateError(
                code="HOT_UPDATE_SNAPSHOT_TAMPERED",
                message=f"snapshot file is missing: {relative}",
                stage="snapshot",
            )
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != expected:
            raise HotUpdateError(
                code="HOT_UPDATE_SNAPSHOT_TAMPERED",
                message=f"snapshot file hash mismatch: {relative}",
                stage="snapshot",
            )
