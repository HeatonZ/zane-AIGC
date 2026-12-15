"""Tests for hot-update dependency declaration policy."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from backend.hotupdate.policy import validate_dependency_locks
from backend.hotupdate.snapshot import HotUpdateError

ROOT = Path(__file__).resolve().parents[1]
DECLARATIONS = ("package.json", "backend/requirements.txt")


def _write(path: Path, content: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _snapshot(root: Path, name: str) -> Path:
    path = root / name
    path.mkdir(parents=True)
    for relative in DECLARATIONS:
        _write(path / relative, "same")
    return path


class TestDependencyDeclarationPolicy(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.current = _snapshot(self.root, "current")
        self.candidate = _snapshot(self.root, "candidate")

    def test_package_lock_change_is_ignored(self) -> None:
        _write(self.current / "package-lock.json", '{"version":"0.2.12"}')
        _write(self.candidate / "package-lock.json", '{"version":"0.2.13"}')
        validate_dependency_locks(self.current, self.candidate)

    def test_package_lock_addition_is_ignored(self) -> None:
        _write(self.candidate / "package-lock.json", "new")
        validate_dependency_locks(self.current, self.candidate)

    def test_package_lock_deletion_is_ignored(self) -> None:
        _write(self.current / "package-lock.json", "old")
        validate_dependency_locks(self.current, self.candidate)

    def test_package_lock_missing_in_both_is_allowed(self) -> None:
        validate_dependency_locks(self.current, self.candidate)

    def test_package_json_change_is_rejected(self) -> None:
        _write(self.candidate / "package.json", "changed")
        with self.assertRaises(HotUpdateError) as ctx:
            validate_dependency_locks(self.current, self.candidate)
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_DEPENDENCY_CHANGED")
        self.assertIn("package.json", ctx.exception.message)

    def test_requirements_change_is_rejected(self) -> None:
        _write(self.candidate / "backend/requirements.txt", "changed")
        with self.assertRaises(HotUpdateError) as ctx:
            validate_dependency_locks(self.current, self.candidate)
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_DEPENDENCY_CHANGED")
        self.assertIn("backend/requirements.txt", ctx.exception.message)

    def test_missing_declaration_is_rejected(self) -> None:
        (self.candidate / "backend/requirements.txt").unlink()
        with self.assertRaises(HotUpdateError) as ctx:
            validate_dependency_locks(self.current, self.candidate)
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_DEPENDENCY_CHANGED")
        self.assertEqual(ctx.exception.stage, "policy")


if __name__ == "__main__":
    unittest.main()
