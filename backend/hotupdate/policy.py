"""Policy gates and host module aliases for backend hot updates.

Protected runtime modules have a single shared identity, so a generation may
only be promoted when those files (and other externally shared contracts) are
byte-for-byte identical to the running generation.
"""
from __future__ import annotations

import hashlib
import importlib
from pathlib import Path
from types import ModuleType

from backend.hotupdate.snapshot import HotUpdateError

PROTECTED_BACKEND_FILES: tuple[str, ...] = (
    "backend/core/db.py",
    "backend/core/config.py",
    "backend/core/errors.py",
    "backend/engine/queue.py",
    "backend/engine/scheduler.py",
    "backend/engine/contracts.py",
    "backend/domains/credits/units.py",
)

_DEPENDENCY_DECLARATION_FILES: tuple[str, ...] = (
    "package.json",
    "backend/requirements.txt",
)

_MIGRATIONS_DIR = "backend/migrations"
_ALIAS_NAMESPACE = "_zane_gen_x"


def protected_alias_modules() -> dict[str, ModuleType]:
    """Return the host modules that generation imports must alias.

    Keys cover both the real host names and a fixed generation namespace used
    by callers/tests to verify identity without constructing a loader.
    """
    aliases: dict[str, ModuleType] = {}
    for relative in PROTECTED_BACKEND_FILES:
        name = relative.removesuffix(".py").replace("/", ".")
        host = importlib.import_module(name)
        aliases[name] = host
        aliases[f"{_ALIAS_NAMESPACE}.{name}"] = host
    return aliases


def _file_hash(root: Path, relative: str, code: str) -> str:
    path = root / relative
    if path.is_symlink() or not path.is_file():
        raise HotUpdateError(
            code=code,
            message=f"required snapshot file is missing or a symlink: {relative}",
            stage="policy",
        )
    if not path.resolve().is_relative_to(root.resolve()):
        raise HotUpdateError(
            code=code,
            message=f"snapshot file escapes root: {relative}",
            stage="policy",
        )
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _compare_hashes(
    current_snapshot: Path,
    candidate_snapshot: Path,
    relatives: tuple[str, ...],
    code: str,
) -> None:
    for relative in relatives:
        current = _file_hash(current_snapshot, relative, code)
        candidate = _file_hash(candidate_snapshot, relative, code)
        if current != candidate:
            raise HotUpdateError(
                code=code,
                message=f"snapshot file changed: {relative}",
                stage="policy",
            )


def validate_protected_files(current_snapshot: Path, candidate_snapshot: Path) -> None:
    """Reject any change to a module aliased directly to the host runtime."""
    _compare_hashes(
        current_snapshot, candidate_snapshot, PROTECTED_BACKEND_FILES,
        "HOT_UPDATE_PROTECTED_FILE_CHANGED",
    )


def validate_dependency_locks(current_snapshot: Path, candidate_snapshot: Path) -> None:
    """Reject changes to real dependency declarations.

    ``package-lock.json`` is deliberately excluded: it is a local-only artifact,
    is not tracked by git, and is not part of hot-update snapshots. Its content,
    presence or absence must not affect promotion.
    """
    _compare_hashes(
        current_snapshot, candidate_snapshot, _DEPENDENCY_DECLARATION_FILES,
        "HOT_UPDATE_DEPENDENCY_CHANGED",
    )


def _migration_files(root: Path, code: str) -> dict[str, str]:
    directory = root / _MIGRATIONS_DIR
    if directory.is_symlink() or not directory.is_dir():
        raise HotUpdateError(
            code=code,
            message=f"snapshot migrations directory is missing or a symlink: {_MIGRATIONS_DIR}",
            stage="policy",
        )
    if not directory.resolve().is_relative_to(root.resolve()):
        raise HotUpdateError(
            code=code,
            message=f"snapshot migrations directory escapes root: {_MIGRATIONS_DIR}",
            stage="policy",
        )
    migrations: dict[str, str] = {}
    for entry in directory.iterdir():
        if entry.name.endswith(".sql") and entry.is_file() and not entry.is_symlink():
            relative = f"{_MIGRATIONS_DIR}/{entry.name}"
            migrations[entry.name] = _file_hash(root, relative, code)
    return migrations


def validate_migrations(
    current_snapshot: Path,
    candidate_snapshot: Path,
    *,
    db_schema_version: int | None = None,
) -> None:
    """Reject changed migrations or a candidate ahead of the applied DB schema."""
    code = "HOT_UPDATE_MIGRATION_REQUIRED"
    current = _migration_files(current_snapshot, code)
    candidate = _migration_files(candidate_snapshot, code)
    if current != candidate:
        raise HotUpdateError(
            code=code,
            message="snapshot migrations changed",
            stage="policy",
        )
    if db_schema_version is not None:
        newest = max(candidate, default="")
        prefix = newest.split("_", 1)[0]
        if newest and (not prefix.isdigit() or int(prefix) > db_schema_version):
            raise HotUpdateError(
                code=code,
                message=f"candidate migration {newest} is not applied to the database",
                stage="policy",
            )
