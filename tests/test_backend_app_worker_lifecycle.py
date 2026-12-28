"""P0-2: create_app worker lifecycle guard, dead-parameter wiring and structural contracts.

Covers the leftover P0 from the architecture review:
- the public listener (run_executor=None) must never start a RunDispatcher;
- generation builds (manage_worker_lifecycle=False) must not start a dispatcher;
- the direct-start admin listener (manage_worker_lifecycle=True + executor present)
  starts exactly one dispatcher and recovers orphans once;
- a lifespan without package_service must exit cleanly (no unbound dispatcher);
- AST structural bindings for the guard condition and the call-site wiring.
"""
from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from backend.app import create_app
from backend.core.config import BackendSettings
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.service import CodePackageService
from backend.domains.runs.service import RunService
from backend.engine.queue import MemoryRunStore

ROOT = Path(__file__).resolve().parent.parent


class _FakeDispatcher:
    instances: list["_FakeDispatcher"] = []

    def __init__(self, store, target_factory, *, project_key=None, admission_gate=None) -> None:
        self.store = store
        self.target_factory = target_factory
        self.project_key = project_key
        self.admission_gate = admission_gate
        self.started = False
        self.stopped = False
        _FakeDispatcher.instances.append(self)

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True


class WorkerLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        _FakeDispatcher.instances.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.settings = BackendSettings(
            source_root=ROOT, data_dir=Path(self._tmp.name), release_id="fixture"
        )
        self.package_service = CodePackageService(MemoryPackageRepo())
        self.run_service = RunService(MemoryRunStore())

    async def test_public_listener_without_executor_never_starts_dispatcher(self) -> None:
        app = create_app(
            self.settings,
            package_service=self.package_service,
            run_service=self.run_service,
            run_executor=None,
            manage_worker_lifecycle=True,
            public_user_only=True,
            is_public_entry=True,
        )
        with (
            patch.object(
                self.package_service, "recover_orphaned_runs", new=AsyncMock(return_value=0)
            ) as recover,
            patch("backend.engine.dispatcher.RunDispatcher", _FakeDispatcher),
        ):
            async with app.router.lifespan_context(app):
                pass
        self.assertEqual(_FakeDispatcher.instances, [])
        self.assertEqual(recover.await_count, 0)

    async def test_generation_apps_never_start_dispatcher(self) -> None:
        app = create_app(
            self.settings,
            package_service=self.package_service,
            run_service=self.run_service,
            run_executor=object(),
            manage_worker_lifecycle=False,
        )
        with (
            patch.object(
                self.package_service, "recover_orphaned_runs", new=AsyncMock(return_value=0)
            ) as recover,
            patch("backend.engine.dispatcher.RunDispatcher", _FakeDispatcher),
        ):
            async with app.router.lifespan_context(app):
                pass
        self.assertEqual(_FakeDispatcher.instances, [])
        self.assertEqual(recover.await_count, 0)

    async def test_admin_direct_app_starts_exactly_one_dispatcher(self) -> None:
        executor = object()
        app = create_app(
            self.settings,
            package_service=self.package_service,
            run_service=self.run_service,
            run_executor=executor,
            manage_worker_lifecycle=True,
        )
        with (
            patch.object(
                self.package_service, "recover_orphaned_runs", new=AsyncMock(return_value=0)
            ) as recover,
            patch("backend.engine.dispatcher.RunDispatcher", _FakeDispatcher),
        ):
            async with app.router.lifespan_context(app):
                self.assertEqual(len(_FakeDispatcher.instances), 1)
                dispatcher = _FakeDispatcher.instances[0]
                self.assertTrue(dispatcher.started)
                self.assertIs(dispatcher.store, self.run_service._store)
                self.assertIs(dispatcher.target_factory().executor, executor)
        self.assertTrue(dispatcher.stopped)
        self.assertEqual(recover.await_count, 1)

    async def test_lifespan_without_package_service_exits_cleanly(self) -> None:
        app = create_app(self.settings)
        with patch("backend.engine.dispatcher.RunDispatcher", _FakeDispatcher):
            async with app.router.lifespan_context(app):
                pass
        self.assertEqual(_FakeDispatcher.instances, [])


def _top_function(tree: ast.Module, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name:
            return node
    raise AssertionError(f"missing top-level function {name}")


def _keyword_default(fn: ast.FunctionDef | ast.AsyncFunctionDef, name: str) -> ast.expr | None:
    for arg, default in zip(fn.args.kwonlyargs, fn.args.kw_defaults, strict=True):
        if arg.arg == name:
            return default
    raise AssertionError(f"missing keyword-only argument {name}")


def _calls_name(node: ast.AST, name: str) -> bool:
    return any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == name
        for n in ast.walk(node)
    )


class WorkerLifecycleStructureTests(unittest.TestCase):
    """AST structural checks: bind guard and wiring nodes, never whole-file substrings."""

    @staticmethod
    def _tree(rel: str) -> ast.Module:
        return ast.parse((ROOT / rel).read_text(encoding="utf-8"))

    def test_create_app_guard_requires_flag_package_service_run_service_and_executor(self) -> None:
        tree = self._tree("backend/app.py")
        create = _top_function(tree, "create_app")
        lifespan = next(
            (
                n
                for n in ast.walk(create)
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "lifespan"
            ),
            None,
        )
        self.assertIsNotNone(lifespan, "create_app must define lifespan")
        guard_if: ast.If | None = None
        for node in ast.walk(lifespan):
            if isinstance(node, ast.If) and any(_calls_name(stmt, "RunDispatcher") for stmt in node.body):
                guard_if = node
                break
        self.assertIsNotNone(guard_if, "RunDispatcher must start inside an explicit If guard")
        test = guard_if.test
        self.assertIsInstance(test, ast.BoolOp)
        self.assertIsInstance(test.op, ast.And)
        names: set[str] = set()
        none_checks: set[str] = set()
        for value in test.values:
            if isinstance(value, ast.Name):
                names.add(value.id)
            elif isinstance(value, ast.Compare):
                ok = (
                    len(value.ops) == 1
                    and isinstance(value.ops[0], ast.IsNot)
                    and isinstance(value.left, ast.Name)
                    and len(value.comparators) == 1
                    and isinstance(value.comparators[0], ast.Constant)
                    and value.comparators[0].value is None
                )
                if ok:
                    none_checks.add(value.left.id)
        self.assertIn("manage_worker_lifecycle", names)
        for required in ("package_service", "run_service", "run_executor"):
            self.assertIn(required, none_checks, f"guard must require {required} is not None")

    def test_create_app_flag_defaults_true_and_build_apps_defaults_false(self) -> None:
        create = _top_function(self._tree("backend/app.py"), "create_app")
        default = _keyword_default(create, "manage_worker_lifecycle")
        self.assertIsInstance(default, ast.Constant)
        self.assertIs(default.value, True)

        build = self._tree("backend/runtime/build.py")
        build_apps = _top_function(build, "build_apps")
        default = _keyword_default(build_apps, "manage_worker_lifecycle")
        self.assertIsInstance(default, ast.Constant)
        self.assertIs(default.value, False)

    def test_build_apps_forwards_flag_via_common_dict_to_create_app(self) -> None:
        build = self._tree("backend/runtime/build.py")
        build_apps = _top_function(build, "build_apps")
        dict_assigns: dict[str, ast.Dict] = {}
        for node in ast.walk(build_apps):
            if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Dict):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name):
                    dict_assigns[target.id] = node.value
        self.assertIn("common", dict_assigns)
        common_keys = [k.value for k in dict_assigns["common"].keys if isinstance(k, ast.Constant)]
        self.assertIn("manage_worker_lifecycle", common_keys)
        common_values = [
            value
            for key, value in zip(
                dict_assigns["common"].keys, dict_assigns["common"].values, strict=True
            )
            if isinstance(key, ast.Constant) and key.value == "manage_worker_lifecycle"
        ]
        self.assertEqual(len(common_values), 1)
        self.assertIsInstance(common_values[0], ast.Name)
        self.assertEqual(common_values[0].id, "manage_worker_lifecycle")
        public_common = dict_assigns.get("public_common")
        if public_common is not None:
            spreads_common = any(
                key is None and isinstance(value, ast.Name) and value.id == "common"
                for key, value in zip(public_common.keys, public_common.values, strict=True)
            )
            self.assertTrue(spreads_common, "public_common must spread **common")
        allowed_unpacks = {name for name in ("common", "public_common") if name in dict_assigns}
        create_calls = [
            node
            for node in ast.walk(build_apps)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "create_app"
        ]
        self.assertGreaterEqual(len(create_calls), 2)
        for call in create_calls:
            unpacked = {
                kw.value.id
                for kw in call.keywords
                if kw.arg is None and isinstance(kw.value, ast.Name)
            }
            self.assertTrue(
                unpacked & allowed_unpacks,
                "create_app call must unpack common/public_common (carrying manage_worker_lifecycle)",
            )

    def test_direct_start_enables_worker_lifecycle_and_ai_docs_disables_it(self) -> None:
        def _build_apps_flags(tree: ast.Module) -> list[bool]:
            flags: list[bool] = []
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "build_apps"
                ):
                    for kw in node.keywords:
                        if kw.arg == "manage_worker_lifecycle" and isinstance(kw.value, ast.Constant):
                            flags.append(bool(kw.value.value))
            return flags

        start_flags = _build_apps_flags(self._tree("scripts/start.py"))
        self.assertIn(True, start_flags)
        ai_docs_flags = _build_apps_flags(self._tree("backend/contracts/ai_docs.py"))
        self.assertIn(False, ai_docs_flags)


if __name__ == "__main__":
    unittest.main()
