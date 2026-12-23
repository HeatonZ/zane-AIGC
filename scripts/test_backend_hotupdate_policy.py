"""Tests for hot-update dependency declaration policy."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from backend.hotupdate.policy import validate_dependency_locks
from backend.hotupdate.snapshot import HotUpdateError

_PACKAGE = {
    "name": "fixture",
    "private": True,
    "version": "0.11.3",
    "packageManager": "bun@1.3.14",
    "engines": {"bun": "1.3.14"},
    "scripts": {"build": "tsc -b && vite build", "start": "bun frontend/source.mjs"},
    "dependencies": {"react": "^19.1.0"},
    "devDependencies": {"typescript": "~5.8.3"},
    "overrides": {"engine": {"version": "1.0.0"}},
    "files": ["src", "public"],
}


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _snapshot(root: Path, name: str) -> Path:
    path = root / name
    _write(path / "package.json", json.dumps(_PACKAGE))
    _write(path / "backend/requirements.txt", "fixture==1.0")
    return path


class TestDependencyDeclarationPolicy(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.current = _snapshot(self.root, "current")
        self.candidate = _snapshot(self.root, "candidate")

    def _rejects(self, filename: str) -> None:
        with self.assertRaises(HotUpdateError) as ctx:
            validate_dependency_locks(self.current, self.candidate)
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_DEPENDENCY_CHANGED")
        self.assertEqual(ctx.exception.stage, "policy")
        self.assertIn(filename, ctx.exception.message)

    def _write_candidate(self, package: dict) -> None:
        _write(self.candidate / "package.json", json.dumps(package, indent=2))

    def test_genuine_top_level_patch_bump_and_json_reformat_are_allowed(self) -> None:
        self._write_candidate({**_PACKAGE, "version": "0.11.4"})
        validate_dependency_locks(self.current, self.candidate)

    def test_only_version_may_change_even_when_other_fields_are_unknown(self) -> None:
        cases = (
            ("dependency", "dependencies", {"react": "^20.0.0"}),
            ("compiler", "devDependencies", {"typescript": "~5.9.0"}),
            ("startup", "scripts", {**_PACKAGE["scripts"], "start": "bun other-entry.mjs"}),
            ("build", "scripts", {**_PACKAGE["scripts"], "build": "vite build"}),
            ("package manager", "packageManager", "bun@1.4.0"),
            ("engine", "engines", {"bun": ">=1.4.0"}),
            ("nested version", "overrides", {"engine": {"version": "2.0.0"}}),
            ("array order", "files", ["public", "src"]),
            ("boolean vs number", "private", 1),
            ("new field", "future_dependency_hook", True),
        )
        for desc, key, value in cases:
            with self.subTest(desc=desc):
                self._write_candidate({**_PACKAGE, "version": "0.11.4", key: value})
                self._rejects("package.json")

    def test_invalid_identical_manifests_fail_closed(self) -> None:
        values = (
            "not JSON",
            "[]",
            '{"name":"fixture"}',
            '{"version":3}',
            '{"version":"latest"}',
            '{"version":"01.2.3"}',
            '{"version":"1.2.3-beta.01"}',
            '{"version":"0.11.3","version":"0.11.4"}',
            '{"version":"0.11.3","scripts":{"start":"ok","start":"changed"}}',
            '{"version":"0.11.3","limit":NaN}',
        )
        for value in values:
            with self.subTest(value=value):
                for path in (self.current, self.candidate):
                    _write(path / "package.json", value)
                self._rejects("package.json")

    def test_decimal_values_are_not_rounded_into_equal_configs(self) -> None:
        _write(self.current / "package.json", '{"version":"0.11.3","setting":0.1}')
        _write(self.candidate / "package.json", '{"version":"0.11.4","setting":0.10000000000000000001}')
        self._rejects("package.json")

    def test_conditional_export_priority_cannot_change_with_a_version_bump(self) -> None:
        _write(self.current / "package.json",
               '{"version":"0.11.3","exports":{".":{"node":"./node.js","default":"./default.js"}}}')
        _write(self.candidate / "package.json",
               '{"version":"0.11.4","exports":{".":{"default":"./default.js","node":"./node.js"}}}')
        self._rejects("package.json")

    def test_local_only_package_lock_change_is_ignored(self) -> None:
        _write(self.current / "package-lock.json", '{"version":"0.11.3"}')
        _write(self.candidate / "package-lock.json", '{"version":"0.11.4"}')
        validate_dependency_locks(self.current, self.candidate)

    def test_local_only_package_lock_addition_is_ignored(self) -> None:
        _write(self.candidate / "package-lock.json", "new")
        validate_dependency_locks(self.current, self.candidate)

    def test_local_only_package_lock_deletion_is_ignored(self) -> None:
        _write(self.current / "package-lock.json", "old")
        validate_dependency_locks(self.current, self.candidate)

    def test_local_only_package_lock_missing_in_both_is_allowed(self) -> None:
        validate_dependency_locks(self.current, self.candidate)

    def test_snapshot_locks_require_exact_bytes_and_presence(self) -> None:
        self._write_candidate({**_PACKAGE, "version": "0.11.4"})
        for relative in ("bun.lock", "bun.lockb", "uv.lock", "backend/uv.lock"):
            with self.subTest(file=relative):
                a, b = self.current / relative, self.candidate / relative
                _write(a, "same")
                _write(b, "same")
                validate_dependency_locks(self.current, self.candidate)
                _write(b, "same ")
                self._rejects(relative)
                b.unlink()
                self._rejects(relative)
                a.unlink()
                _write(b, "new")
                self._rejects(relative)
                b.unlink()

    def test_requirements_change_is_rejected_even_with_a_patch_version(self) -> None:
        self._write_candidate({**_PACKAGE, "version": "0.11.4"})
        _write(self.candidate / "backend/requirements.txt", "fixture==2.0")
        self._rejects("backend/requirements.txt")

    def test_missing_declarations_are_rejected(self) -> None:
        for relative in ("backend/requirements.txt", "package.json"):
            with self.subTest(file=relative):
                p = self.candidate / relative
                original = p.read_bytes()
                p.unlink()
                self._rejects(relative)
                p.write_bytes(original)


if __name__ == "__main__":
    unittest.main()
