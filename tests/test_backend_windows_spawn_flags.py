"""Contract: headless Windows workbench children must not allocate console windows.

The launcher starts ``scripts/start.py`` detached without a console.  Every
console-subsystem child (git, powershell, python helpers, ffmpeg) spawned on
Windows must pass ``CREATE_NO_WINDOW`` in ``creationflags``; otherwise Windows
allocates a visible console (Windows Terminal) window for each one.

These assertions bind to the AST of each real ``subprocess`` call site, so
comments or dead string literals cannot satisfy them.
"""
from __future__ import annotations

import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]

# Minimum number of subprocess spawn calls expected in each audited file.  A
# drop below this means a call site moved and this contract needs revisiting.
AUDITED_FILES: dict[str, int] = {
    "scripts/start.py": 3,
    "backend/hotupdate/auto_updater.py": 2,
    "backend/runtime/frontend.py": 1,
    "backend/hotupdate/preflight.py": 1,
    "backend/hotupdate/snapshot.py": 1,
    "backend/hotupdate/host.py": 1,
    "scripts/hot_update.py": 3,
    "scripts/tela_lease_lifecycle.py": 3,
    "scripts/video_postproc_runner.py": 1,
    "backend/engine/providers/direct_llm.py": 2,
}

_SPAWN_ATTRS = frozenset({"run", "Popen", "call", "check_call", "check_output"})


def _is_os_name(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "name"
        and isinstance(node.value, ast.Name)
        and node.value.id == "os"
    )


def _is_nt_test(node: ast.AST) -> bool:
    if not isinstance(node, ast.Compare) or len(node.ops) != 1 or len(node.comparators) != 1:
        return False
    if not isinstance(node.ops[0], ast.Eq):
        return False
    left, right = node.left, node.comparators[0]
    is_nt = lambda n: isinstance(n, ast.Constant) and n.value == "nt"  # noqa: E731
    return (_is_os_name(left) and is_nt(right)) or (_is_os_name(right) and is_nt(left))


def _is_subprocess_attr(node: ast.AST, attr: str) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == attr
        and isinstance(node.value, ast.Name)
        and node.value.id == "subprocess"
    )


def _is_create_no_window_flag(node: ast.AST, constants: dict[str, ast.AST], seen: frozenset[str] = frozenset()) -> bool:
    if _is_subprocess_attr(node, "CREATE_NO_WINDOW"):
        return True
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name) and func.id == "getattr" and len(node.args) >= 2:
            target, name = node.args[0], node.args[1]
            return (
                isinstance(target, ast.Name)
                and target.id == "subprocess"
                and isinstance(name, ast.Constant)
                and name.value == "CREATE_NO_WINDOW"
            )
        return False
    if isinstance(node, ast.Name) and node.id in constants and node.id not in seen:
        return _is_create_no_window_flag(constants[node.id], constants, seen | {node.id})
    return False


def _is_windows_guarded_flag(node: ast.AST, constants: dict[str, ast.AST]) -> bool:
    if isinstance(node, ast.Name) and node.id in constants:
        return _is_windows_guarded_flag(constants[node.id], constants)
    if not isinstance(node, ast.IfExp):
        return False
    if not _is_nt_test(node.test):
        return False
    if not _is_create_no_window_flag(node.body, constants):
        return False
    return isinstance(node.orelse, ast.Constant) and node.orelse.value == 0


def _module_constants(tree: ast.Module) -> dict[str, ast.AST]:
    constants: dict[str, ast.AST] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            constants[stmt.targets[0].id] = stmt.value
    return constants


def _spawn_calls(tree: ast.Module) -> list[ast.Call]:
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            func = node.func
            if (
                isinstance(func.value, ast.Name)
                and func.value.id == "subprocess"
                and func.attr in _SPAWN_ATTRS
            ):
                calls.append(node)
    return calls


class WindowsSpawnFlagsContractTests(unittest.TestCase):
    def test_every_audited_spawn_site_hides_console_window_on_windows(self) -> None:
        failures: list[str] = []
        for relative, minimum in AUDITED_FILES.items():
            path = ROOT / relative
            self.assertTrue(path.is_file(), f"missing audited file: {relative}")
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            constants = _module_constants(tree)
            calls = _spawn_calls(tree)
            self.assertGreaterEqual(
                len(calls), minimum,
                f"{relative}: expected at least {minimum} subprocess spawn calls, found {len(calls)}",
            )
            for call in calls:
                keyword = next((kw for kw in call.keywords if kw.arg == "creationflags"), None)
                if keyword is None:
                    failures.append(f"{relative}:{call.lineno} subprocess.{call.func.attr} missing creationflags")
                elif not _is_windows_guarded_flag(keyword.value, constants):
                    failures.append(
                        f"{relative}:{call.lineno} subprocess.{call.func.attr} creationflags must be "
                        "CREATE_NO_WINDOW on Windows (getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0)"
                    )
        self.assertEqual(failures, [], "\n".join(failures))

    def test_guard_rejects_plain_zero_and_unconditional_flags(self) -> None:
        # Self-check of the AST matcher: a bare 0 or an unguarded flag must not pass.
        for source in (
            "subprocess.run(['git'], creationflags=0)",
            "subprocess.run(['git'], creationflags=subprocess.CREATE_NO_WINDOW)",
            "subprocess.run(['git'], creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))",
            "subprocess.run(['git'], creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if sys.platform == 'win32' else 0)",
            "subprocess.run(['git'])",
        ):
            tree = ast.parse(source)
            calls = _spawn_calls(tree)
            self.assertEqual(len(calls), 1)
            keyword = next((kw for kw in calls[0].keywords if kw.arg == "creationflags"), None)
            if keyword is None:
                self.assertEqual(source, "subprocess.run(['git'])")
                continue
            self.assertFalse(_is_windows_guarded_flag(keyword.value, {}), source)

    def test_guard_accepts_inline_and_named_constant(self) -> None:
        for source in (
            "subprocess.run(['git'], creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0)",
            "subprocess.Popen(['x'], creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)",
            "_FLAG = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0\nsubprocess.run(['git'], creationflags=_FLAG)",
        ):
            tree = ast.parse(source)
            constants = _module_constants(tree)
            calls = _spawn_calls(tree)
            self.assertEqual(len(calls), 1)
            keyword = next((kw for kw in calls[0].keywords if kw.arg == "creationflags"), None)
            self.assertIsNotNone(keyword, source)
            self.assertTrue(_is_windows_guarded_flag(keyword.value, constants), source)


if __name__ == "__main__":
    unittest.main()
