"""Tests for protected module aliases and hot-update policy gates."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import backend.core.errors
import backend.engine.queue
from backend.hotupdate.policy import (
    PROTECTED_BACKEND_FILES,
    protected_alias_modules,
    validate_dependency_locks,
    validate_migrations,
    validate_protected_files,
)
from backend.hotupdate.snapshot import HotUpdateError

_DEPENDENCY_LOCKS = ("backend/requirements.txt", "package-lock.json")
_MIGRATIONS_DIR = "backend/migrations"


def _write(path: Path, content: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class _SnapshotFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.current = self.root / "current"
        self.candidate = self.root / "candidate"
        for snapshot in (self.current, self.candidate):
            for relative in (*PROTECTED_BACKEND_FILES, *_DEPENDENCY_LOCKS):
                _write(snapshot / relative, f"original {relative}\n")
            _write(snapshot / _MIGRATIONS_DIR / "0001_foundation.sql", "SELECT 1;\n")


class TestBackendHotupdatePolicy(_SnapshotFixture):
    def test_protected_alias_identity_matches_host_modules(self) -> None:
        self.assertEqual(PROTECTED_BACKEND_FILES, (
            "backend/core/db.py",
            "backend/core/config.py",
            "backend/core/errors.py",
            "backend/engine/queue.py",
            "backend/engine/scheduler.py",
            "backend/engine/contracts.py",
            "backend/domains/credits/units.py",
        ))
        aliases = protected_alias_modules()
        self.assertIs(
            aliases["_zane_gen_x.backend.engine.queue"].StoredRun,
            backend.engine.queue.StoredRun,
        )
        self.assertIs(
            aliases["_zane_gen_x.backend.core.errors"].ApiError,
            backend.core.errors.ApiError,
        )
        suffixes = tuple(
            relative.removeprefix("backend/").removesuffix(".py").replace("/", ".")
            for relative in PROTECTED_BACKEND_FILES
        )
        for name in suffixes:
            self.assertIs(aliases[f"backend.{name}"], aliases[f"_zane_gen_x.backend.{name}"])

    def test_protected_file_change_is_rejected(self) -> None:
        validate_protected_files(self.current, self.candidate)
        _write(self.candidate / "backend/core/errors.py", "class ApiError: pass\n")
        with self.assertRaises(HotUpdateError) as ctx:
            validate_protected_files(self.current, self.candidate)
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_PROTECTED_FILE_CHANGED")
        self.assertEqual(ctx.exception.stage, "policy")

    def test_dependency_lock_change_is_rejected(self) -> None:
        validate_dependency_locks(self.current, self.candidate)
        for relative in _DEPENDENCY_LOCKS:
            with self.subTest(relative=relative):
                _write(self.candidate / relative, "new-dependency==1.0\n")
                with self.assertRaises(HotUpdateError) as ctx:
                    validate_dependency_locks(self.current, self.candidate)
                self.assertEqual(ctx.exception.code, "HOT_UPDATE_DEPENDENCY_CHANGED")
                self.assertEqual(ctx.exception.stage, "policy")
                _write(self.candidate / relative, f"original {relative}\n")

    def test_migration_change_is_rejected(self) -> None:
        validate_migrations(self.current, self.candidate, db_schema_version=1)
        _write(self.candidate / _MIGRATIONS_DIR / "0002_new.sql", "SELECT 2;\n")
        with self.assertRaises(HotUpdateError) as ctx:
            validate_migrations(self.current, self.candidate)
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_MIGRATION_REQUIRED")
        self.assertEqual(ctx.exception.stage, "policy")

        # A database behind an unchanged candidate migration head requires a restart.
        _write(self.current / _MIGRATIONS_DIR / "0002_new.sql", "SELECT 2;\n")
        with self.assertRaises(HotUpdateError) as ctx:
            validate_migrations(self.current, self.candidate, db_schema_version=1)
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_MIGRATION_REQUIRED")
        self.assertEqual(ctx.exception.stage, "policy")

        # Editing an existing migration without changing its filename must fail.
        _write(self.candidate / _MIGRATIONS_DIR / "0001_foundation.sql", "SELECT changed;\n")
        with self.assertRaises(HotUpdateError) as ctx:
            validate_migrations(self.current, self.candidate)
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_MIGRATION_REQUIRED")
        self.assertEqual(ctx.exception.stage, "policy")


if __name__ == "__main__":
    unittest.main()
