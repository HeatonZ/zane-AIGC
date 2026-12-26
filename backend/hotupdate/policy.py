"""Policy gates and host module aliases for backend hot updates.

Protected runtime modules have a single shared identity, so a generation may
only be promoted when those files (and other externally shared contracts) are
byte-for-byte identical to the running generation.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import hashlib
import importlib
import json
from pathlib import Path
import re
from types import ModuleType

from backend.hotupdate.snapshot import HotUpdateError

PROTECTED_BACKEND_FILES: tuple[str, ...] = (
    "backend/core/db.py",
    "backend/core/config.py",
    "backend/core/errors.py",
    "backend/engine/queue.py",
    "backend/engine/scheduler.py",
    "backend/engine/contracts.py",
    "backend/engine/tela_serve.py",
    "backend/domains/credits/units.py",
)

_PACKAGE_JSON = "package.json"
_DEPENDENCY_DECLARATION_FILES = ("backend/requirements.txt",)
_OPTIONAL_SNAPSHOT_LOCKS = ("bun.lock", "bun.lockb", "uv.lock", "backend/uv.lock")
_PACKAGE_VERSION = re.compile(
    r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-(?P<prerelease>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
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


def _snapshot_file_bytes(root: Path, relative: str, code: str) -> bytes:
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
    return path.read_bytes()


def _file_hash(root: Path, relative: str, code: str) -> str:
    return hashlib.sha256(_snapshot_file_bytes(root, relative, code)).hexdigest()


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


class _PackageObject(tuple):
    """A JSON object in parser order (unlike JSON arrays, which remain lists)."""


def _ordered_package_keys(pairs: list[tuple[str, object]]) -> _PackageObject:
    if len(dict(pairs)) != len(pairs):
        raise ValueError("JSON object contains duplicate keys")
    return _PackageObject(pairs)


def _package_number(token: str) -> tuple[Decimal, bool]:
    # JSON has no tuples: keep numbers distinct from booleans/arrays and avoid binary rounding.
    value = Decimal(token)
    return value, value.is_zero() and value.is_signed()


def _reject_non_json_number(_token: str) -> None:
    raise ValueError("invalid JSON number")


def package_without_version_bytes(raw: bytes, code: str = "HOT_UPDATE_DEPENDENCY_CHANGED") -> _PackageObject:
    """Parse ``package.json`` bytes and return its ordered structure excluding top-level ``version``."""
    try:
        obj = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_ordered_package_keys,
            parse_int=_package_number,
            parse_float=_package_number,
            parse_constant=_reject_non_json_number,
        )
        if not isinstance(obj, _PackageObject):
            raise ValueError("expected a JSON object")
        version = dict(obj).get("version")
        match = _PACKAGE_VERSION.fullmatch(version) if isinstance(version, str) else None
        if match is None or any(
            len(part) > 1 and part.startswith("0") and part.isdigit()
            for part in (match.group("prerelease") or "").split(".")
        ):
            raise ValueError("expected a valid top-level SemVer")
        return _PackageObject((key, value) for key, value in obj if key != "version")
    except (OSError, ValueError, InvalidOperation, RecursionError) as exc:
        raise HotUpdateError(
            code=code, message="invalid snapshot package.json (expected valid JSON and top-level SemVer)",
            stage="policy",
        ) from exc


def _package_without_version(snapshot: Path, code: str) -> _PackageObject:
    return package_without_version_bytes(_snapshot_file_bytes(snapshot, _PACKAGE_JSON, code), code)


def validate_dependency_locks(current_snapshot: Path, candidate_snapshot: Path) -> None:
    """Allow version metadata only; require all other package policy and snapshot locks to match.

    Keep object key order: for example, Node's conditional exports are evaluated
    in that order. The independently provisioned package-lock.json stays outside
    the snapshot policy and is still used by the frontend to verify its installation.
    """
    code = "HOT_UPDATE_DEPENDENCY_CHANGED"
    current = _package_without_version(current_snapshot, code)
    candidate = _package_without_version(candidate_snapshot, code)
    try:
        same_package_policy = current == candidate
    except RecursionError:
        same_package_policy = False
    if not same_package_policy:
        raise HotUpdateError(code=code, message="snapshot package.json changed outside top-level version", stage="policy")

    locks = tuple(relative for relative in _OPTIONAL_SNAPSHOT_LOCKS if any(
        (root / relative).exists() or (root / relative).is_symlink()
        for root in (current_snapshot, candidate_snapshot)
    ))
    _compare_hashes(current_snapshot, candidate_snapshot, (*_DEPENDENCY_DECLARATION_FILES, *locks), code)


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
