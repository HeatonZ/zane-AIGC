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


if __name__ == "__main__":
    unittest.main()
