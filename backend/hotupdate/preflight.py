"""Fast git-diff eligibility checks and naming helpers for scene-package hot-reload."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any

from backend.hotupdate.snapshot import GIT_TIMEOUT_SECONDS, HotUpdateError

_HOST_FILES = frozenset(
    {
        "scripts/start.py",
        "scripts/runtime_config.py",
        "scripts/start-hidden.vbs",
    }
)
_HOST_PREFIX = "backend/hotupdate/"
_FRONTEND_EXACT_PATHS = frozenset({"index.html", "frontend/source.mjs", "package.json"})
_FRONTEND_PREFIX_PATHS = ("src/", "public/")
_DEPENDENCY_DECLARATION_FILES = frozenset(
    {
        "pyproject.toml",
        "uv.lock",
        "requirements.txt",
        "requirements-dev.txt",
        "backend/requirements.txt",
        "bun.lock",
        "bun.lockb",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
    }
)
_MIGRATIONS_DIR = "backend/db/migrations"
_HOTUPDATE_ALLOWED_PREFIXES = ("scene-packages/", "docs/", ".github/")
_HOTUPDATE_ALLOWED_EXACT = frozenset({"AGENTS.md", "README.md"})
_SAFE_RELEASE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _is_frontend_path(relative: str) -> bool:
    normalized = relative.replace("\\", "/").lstrip("./")
    return normalized in _FRONTEND_EXACT_PATHS or normalized.startswith(_FRONTEND_PREFIX_PATHS)


def _is_hotupdate_allowed_path(path: str) -> bool:
    return path in _HOTUPDATE_ALLOWED_EXACT or any(
        path.startswith(prefix) for prefix in _HOTUPDATE_ALLOWED_PREFIXES
    )


def _git_bytes(repo_root: Path, *args: str) -> bytes | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=GIT_TIMEOUT_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    return result.stdout


def _git_text(repo_root: Path, *args: str) -> str | None:
    raw = _git_bytes(repo_root, *args)
    return raw.decode("utf-8", errors="replace").strip() if raw is not None else None


def read_commit_package_version(repo_root: Path, commit: str) -> str | None:
    """Read top-level ``version`` from ``package.json`` at a given commit."""
    raw = _git_bytes(repo_root, "show", f"{commit}:package.json")
    if raw is None:
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    version = payload.get("version") if isinstance(payload, dict) else None
    return version if isinstance(version, str) and version.strip() else None


def build_auto_release_id(repo_root: Path, commit_sha: str, *, now: datetime | None = None) -> str:
    """Generate a readable, unique release ID such as ``v0.15.0-abc12345-20261225120000``."""
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y%m%d%H%M%S")
    short = commit_sha[:8]
    version = read_commit_package_version(repo_root, commit_sha)
    prefix = f"v{version}" if version else "rel"
    raw = f"{prefix}-{short}-{ts}"
    cleaned = _SAFE_RELEASE_RE.sub("-", raw).strip("-.")
    return cleaned[:96] or f"rel-{short}-{ts}"


def _package_only_version_changed(repo_root: Path, current_sha: str, target_sha: str) -> bool:
    cur_raw = _git_bytes(repo_root, "show", f"{current_sha}:package.json")
    cand_raw = _git_bytes(repo_root, "show", f"{target_sha}:package.json")
    if cur_raw is None or cand_raw is None:
        return False
    try:
        cur = json.loads(cur_raw.decode("utf-8"))
        cand = json.loads(cand_raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    if not isinstance(cur, dict) or not isinstance(cand, dict):
        return False
    cur.pop("version", None)
    cand.pop("version", None)
    return cur == cand


def _diff_changed_files(repo_root: Path, current_sha: str, target_sha: str) -> list[str]:
    out = _git_text(repo_root, "diff", "--name-status", "--no-renames", current_sha, target_sha)
    if out is None:
        raise HotUpdateError(
            code="HOT_UPDATE_SNAPSHOT_GIT_FAILED",
            message=f"failed to diff {current_sha}..{target_sha}",
            stage="preflight",
        )
    if not out:
        return []
    files: list[str] = []
    for line in out.splitlines():
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[1].strip():
            files.append(parts[1].strip().replace("\\", "/"))
    return sorted(set(files))


def analyze_hotupdate_eligibility(
    repo_root: Path,
    current_sha: str | None,
    target_sha: str,
    *,
    frontend_managed: bool = False,
) -> dict[str, Any]:
    """Classify whether advancing from ``current_sha`` to ``target_sha`` can hot-reload packages."""
    del frontend_managed
    target_version = read_commit_package_version(repo_root, target_sha)
    suggested_release_id = build_auto_release_id(repo_root, target_sha)

    if not current_sha:
        return {
            "canHotUpdate": False,
            "requiresRestart": True,
            "alreadyUpToDate": False,
            "currentSha": None,
            "targetSha": target_sha,
            "targetVersion": target_version,
            "suggestedReleaseId": suggested_release_id,
            "frontendChanged": False,
            "willRebuildFrontend": False,
            "restartReasons": ["current host source SHA is unavailable"],
            "warnings": [],
            "changedFiles": [],
        }

    if current_sha == target_sha:
        return {
            "canHotUpdate": True,
            "requiresRestart": False,
            "alreadyUpToDate": True,
            "currentSha": current_sha,
            "targetSha": target_sha,
            "targetVersion": target_version,
            "suggestedReleaseId": suggested_release_id,
            "frontendChanged": False,
            "willRebuildFrontend": False,
            "restartReasons": [],
            "warnings": [],
            "changedFiles": [],
        }

    changed_files = _diff_changed_files(repo_root, current_sha, target_sha)
    migration_prefix = f"{_MIGRATIONS_DIR}/"

    restart_reasons: list[str] = []
    warnings: list[str] = []
    frontend_changed = False
    host_changed = False
    for path in changed_files:
        if path in _DEPENDENCY_DECLARATION_FILES:
            restart_reasons.append(f"dependency declaration/lock changed: {path}")
        elif path.startswith(migration_prefix) and path.endswith(".sql"):
            restart_reasons.append(f"database migration changed: {path}")
        elif path == "package.json":
            if not _package_only_version_changed(repo_root, current_sha, target_sha):
                restart_reasons.append("package.json changed outside top-level version")
        elif _is_frontend_path(path):
            frontend_changed = True
            restart_reasons.append(f"frontend file changed (restart required): {path}")
        elif not _is_hotupdate_allowed_path(path):
            restart_reasons.append(f"non-package file changed (restart required): {path}")

        if path in _HOST_FILES or path.startswith(_HOST_PREFIX):
            host_changed = True

    if host_changed:
        warnings.append(
            "host/launcher code changed; running host keeps its boot-time code until restart"
        )
    can_hot_update = len(restart_reasons) == 0
    return {
        "canHotUpdate": can_hot_update,
        "requiresRestart": not can_hot_update,
        "alreadyUpToDate": False,
        "currentSha": current_sha,
        "targetSha": target_sha,
        "targetVersion": target_version,
        "suggestedReleaseId": suggested_release_id,
        "frontendChanged": frontend_changed,
        "willRebuildFrontend": False,
        "restartReasons": restart_reasons,
        "warnings": warnings,
        "changedFiles": changed_files,
    }
