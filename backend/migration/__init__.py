"""Offline read-only SQLite -> PostgreSQL migration and reconciliation package."""
from .sqlite_to_pg import (
    RETIRED_CAPABILITY_IDS,
    MigrationPreflightError,
    inspect_sqlite_source,
    migrate_sqlite_to_pg,
    open_sqlite_readonly,
    verify_migration,
)

__all__ = [
    "MigrationPreflightError",
    "RETIRED_CAPABILITY_IDS",
    "inspect_sqlite_source",
    "migrate_sqlite_to_pg",
    "open_sqlite_readonly",
    "verify_migration",
]
