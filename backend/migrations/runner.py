"""Ordered, checksum-verified pure SQL migration runner with rollback compatibility check."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Any

_MIGRATION_FILE_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")


class MigrationError(RuntimeError):
    """Base error for migration discovery or execution failures."""


class MigrationChecksumError(MigrationError):
    """Raised when an already-applied migration file has drifted from its recorded checksum."""


class IncompatibleSchemaError(MigrationError):
    """Raised on rollback preflight when the DB contains versions unknown to this codebase."""


@dataclass(frozen=True, slots=True)
class MigrationFile:
    """One immutable, ordered SQL migration script."""

    version: int
    name: str
    path: Path
    checksum: str
    sql: str


def default_migrations_dir() -> Path:
    return Path(__file__).resolve().parent


def discover_migrations(directory: Path | None = None) -> list[MigrationFile]:
    """Discover and validate ordered NNNN_name.sql files without connecting to a database."""
    target = directory or default_migrations_dir()
    if not target.is_dir():
        raise MigrationError(f"Migrations directory not found: {target}")
    found: list[MigrationFile] = []
    seen_versions: set[int] = set()
    for entry in sorted(target.iterdir(), key=lambda p: p.name):
        if not entry.is_file() or entry.suffix != ".sql":
            continue
        match = _MIGRATION_FILE_RE.fullmatch(entry.name)
        if not match:
            raise MigrationError(f"Invalid migration filename: {entry.name}")
        version = int(match.group(1))
        if version in seen_versions:
            raise MigrationError(f"Duplicate migration version: {version}")
        seen_versions.add(version)
        sql = entry.read_text(encoding="utf-8")
        if not sql.strip():
            raise MigrationError(f"Empty migration file: {entry.name}")
        checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
        found.append(MigrationFile(version=version, name=match.group(2), path=entry, checksum=checksum, sql=sql))
    found.sort(key=lambda m: m.version)
    return found


def check_schema_compatibility(
    applied_versions: dict[int, str],
    directory: Path | None = None,
) -> list[MigrationFile]:
    """Verify rollback/startup compatibility and return pending migrations to apply."""
    available = discover_migrations(directory)
    by_version = {m.version: m for m in available}
    unknown = sorted(v for v in applied_versions if v not in by_version)
    if unknown:
        raise IncompatibleSchemaError(
            f"Database contains schema versions unknown to this release: {unknown}"
        )
    for version, recorded_checksum in applied_versions.items():
        expected = by_version[version].checksum
        if recorded_checksum != expected:
            raise MigrationChecksumError(
                f"Migration {version:04d} checksum mismatch: expected {expected}, db has {recorded_checksum}"
            )
    return [m for m in available if m.version not in applied_versions]


async def apply_migrations(
    cursor: Any,
    directory: Path | None = None,
) -> list[int]:
    """Idempotently apply pending migrations inside the caller's PostgreSQL transaction."""
    await cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY CHECK (version > 0),
            name TEXT NOT NULL,
            checksum CHAR(64) NOT NULL,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        )
        """
    )
    await cursor.execute("SELECT version, checksum FROM schema_migrations ORDER BY version ASC")
    rows = await cursor.fetchall()
    applied = {int(row[0]): str(row[1]) for row in rows}
    pending = check_schema_compatibility(applied, directory)
    executed: list[int] = []
    for migration in pending:
        await cursor.execute(migration.sql)
        await cursor.execute(
            "INSERT INTO schema_migrations (version, name, checksum) VALUES (%s, %s, %s)",
            (migration.version, migration.name, migration.checksum),
        )
        executed.append(migration.version)
    return executed
