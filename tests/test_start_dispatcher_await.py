"""Regression guard: hot-update startup must await RunDispatcher.start().

RunDispatcher.start() is an async coroutine. Calling it without await only
creates a coroutine object, so no dispatch loop ever starts and every queued
scene run sits in "queued" until the package scene timeout cancels it.
"""

from __future__ import annotations

import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
START_PY = ROOT / "scripts" / "start.py"


def _dispatcher_start_calls(tree: ast.AST) -> list[ast.Call]:
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if (
                node.func.attr == "start"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "dispatcher"
            ):
                calls.append(node)
    return calls


class StartDispatcherAwaitTest(unittest.TestCase):
    def test_dispatcher_start_is_awaited(self) -> None:
        tree = ast.parse(START_PY.read_text(encoding="utf-8"), filename=str(START_PY))
        calls = _dispatcher_start_calls(tree)
        self.assertTrue(calls, "scripts/start.py should start the run dispatcher")

        awaited = {
            call
            for node in ast.walk(tree)
            if isinstance(node, ast.Await)
            and isinstance(node.value, ast.Call)
            for call in _dispatcher_start_calls(node.value)
        }
        self.assertEqual(awaited, set(calls), "dispatcher.start() must be awaited")

    def test_auto_updater_initialized_before_conditional_use(self) -> None:
        source = START_PY.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(START_PY))
        run_servers = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_run_servers"
        )
        init_lines = [
            node.lineno
            for node in ast.walk(run_servers)
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "auto_updater" for t in node.targets)
            and isinstance(node.value, ast.Constant)
            and node.value.value is None
        ]
        conditional_use_lines = [
            node.lineno
            for node in ast.walk(run_servers)
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name)
            and node.test.left.id == "auto_updater"
        ]
        self.assertTrue(init_lines, "auto_updater must be initialized to None in _run_servers")
        self.assertTrue(conditional_use_lines, "expected `if auto_updater is not None:` check")
        self.assertLess(min(init_lines), min(conditional_use_lines))


if __name__ == "__main__":
    unittest.main()
