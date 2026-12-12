"""Tests for snapshot import rewriting and generation module isolation."""
from __future__ import annotations

import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from backend.hotupdate import snapshot
from backend.hotupdate.loader import GenerationLoader, rewrite_backend_imports
from backend.hotupdate.snapshot import HotUpdateError


class TestBackendHotupdateLoader(unittest.TestCase):
    def test_rewrites_absolute_backend_imports(self) -> None:
        rewritten = rewrite_backend_imports(
            "from backend.core.errors import ApiError\n"
            "import backend.engine.queue as q, backend_other\n",
            "_zane_gen_test",
        )
        self.assertIn("from _zane_gen_test.backend.core.errors import ApiError", rewritten)
        self.assertIn("import _zane_gen_test.backend.engine.queue as q, backend_other", rewritten)

    def test_leaves_relative_imports_unchanged(self) -> None:
        source = (
            "from . import engine\n"
            "from ..backend.core import errors  # from backend.core import errors\n"
            "marker = \"importlib.import_module('backend.app')\"\n"
            "é = 1; from \\\n"
            "    backend import core  # keep formatting and comments\n"
        )
        self.assertEqual(
            rewrite_backend_imports(source, "_zane_gen_test"),
            source.replace("    backend import core", "    _zane_gen_test.backend import core"),
        )

    def test_rejects_dynamic_backend_import(self) -> None:
        for source in (
            'importlib.import_module("backend.app")\n',
            '__import__("backend")\n',
            'import importlib as il\nil.import_module(name="backend.app")\n',
            'from importlib import import_module as load\nload("backend.app")\n',
            'import builtins as b\nb.__import__("backend.app")\n',
        ):
            with self.subTest(source=source):
                with self.assertRaises(HotUpdateError) as ctx:
                    rewrite_backend_imports(source, "_zane_gen_test")
                self.assertEqual(ctx.exception.code, "HOT_UPDATE_DYNAMIC_IMPORT")
                self.assertEqual(ctx.exception.stage, "load")

        allowed = 'importlib.import_module("backend_other"); importlib.import_module(".app", __package__)\n'
        self.assertEqual(rewrite_backend_imports(allowed, "_zane_gen_test"), allowed)

    def test_rejects_computed_dynamic_backend_import(self) -> None:
        for source in (
            'name = "backend.app"\nimportlib.import_module(name)\n',
            'importlib.import_module(f"backend.app")\n',
            'from importlib import import_module as load\nload("back" + "end.app")\n',
            'from builtins import __import__ as load\nload(*("backend.app",))\n',
            'name = "backend.app"\nimportlib.import_module(**{"name": name})\n',
        ):
            with self.subTest(source=source):
                with self.assertRaises(HotUpdateError) as ctx:
                    rewrite_backend_imports(source, "_zane_gen_test")
                self.assertEqual(ctx.exception.code, "HOT_UPDATE_DYNAMIC_IMPORT")
                self.assertEqual(ctx.exception.stage, "load")

    def test_ignores_shadowed_dynamic_import_aliases(self) -> None:
        for source in (
            'def first():\n    from importlib import import_module as load\n'
            'def second(load):\n    return load("backend.app")\n',
            'import importlib as il\n'
            'def second(il):\n    return il.import_module("backend.app")\n',
            'from importlib import import_module as load\n'
            'def second():\n    load = str\n    return load("backend.app")\n',
            'class Example:\n    from importlib import import_module as load\n'
            '    def method(self):\n        return load("backend.app")\n',
            'from importlib import import_module as load\n'
            'f = lambda load: load("backend.app")\n',
            'from importlib import import_module as load\n'
            'items = [load("backend.app") for load in (str,)]\n',
        ):
            with self.subTest(source=source):
                self.assertEqual(rewrite_backend_imports(source, "_zane_gen_test"), source)

    def test_rejects_class_body_dynamic_import_before_shadowing(self) -> None:
        for source in (
            'from importlib import import_module as load\n'
            'class Example:\n    value = load("backend.app")\n    load = str\n',
            'import importlib as il\n'
            'class Example:\n    value = il.import_module(f"backend.app")\n    il = object()\n',
            'class Example:\n    name = "backend.app"\n'
            '    value = __import__(name)\n    __import__ = str\n',
            'from importlib import import_module as load\n'
            'class Example:\n    load = load("backend.app")\n',
            'from importlib import import_module as load\n'
            'class Example:\n    if flag:\n        load = str\n    value = load("backend.app")\n',
            'from importlib import import_module as load\n'
            'class Example:\n    load: object\n    value = load("backend.app")\n',
            'from importlib import import_module as load\n'
            'class Example:\n    load = str\n    del load\n    value = load("backend.app")\n',
            'from importlib import import_module as load\n'
            'def outer(load):\n    class Example:\n'
            '        value = load("backend.app")\n        load = str\n',
        ):
            with self.subTest(source=source):
                with self.assertRaises(HotUpdateError) as ctx:
                    rewrite_backend_imports(source, "_zane_gen_test")
                self.assertEqual(ctx.exception.code, "HOT_UPDATE_DYNAMIC_IMPORT")
                self.assertEqual(ctx.exception.stage, "load")

    def test_allows_unrelated_class_body_calls_after_shadowing(self) -> None:
        for source in (
            'from importlib import import_module as load\n'
            'class Example:\n    load = str\n    value = load("backend.app")\n',
            'class Example:\n    from importlib import import_module as load\n'
            '    load = str\n    value = load("backend.app")\n',
            'class Example:\n    load = str\n    value = load("backend.app")\n'
            '    from importlib import import_module as load\n',
        ):
            with self.subTest(source=source):
                self.assertEqual(rewrite_backend_imports(source, "_zane_gen_test"), source)

    def test_rejects_dynamic_import_aliases_from_enclosing_scope(self) -> None:
        for source in (
            'def outer():\n    import importlib as il\n'
            '    def inner():\n        return il.import_module("backend.app")\n',
            'from importlib import import_module as load\n'
            'def inner():\n    global load\n    return load("backend.app")\n',
            'from importlib import import_module as load\n'
            'def inner(arg=load("backend.app")):\n    pass\n',
        ):
            with self.subTest(source=source):
                with self.assertRaises(HotUpdateError) as ctx:
                    rewrite_backend_imports(source, "_zane_gen_test")
                self.assertEqual(ctx.exception.code, "HOT_UPDATE_DYNAMIC_IMPORT")
                self.assertEqual(ctx.exception.stage, "load")

    def test_registration_uses_stable_module_snapshot(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hotupdate-registration-") as tmp:
            root = Path(tmp)
            build_path = root / "backend" / "runtime" / "build.py"
            build_path.parent.mkdir(parents=True)
            build_path.write_text("value = 1\n", encoding="utf-8")
            loader = GenerationLoader(root, "registration")
            sentinel = "_hotupdate_concurrent_import_stub"
            owns_name = loader._owns_name

            def concurrent_import(name: str) -> bool:
                # Mutate the real module cache between scan steps, deterministically.
                sys.modules.setdefault(sentinel, stub)
                return owns_name(name)

            stub = ModuleType(sentinel)
            try:
                with patch.object(loader, "_owns_name", side_effect=concurrent_import):
                    build = loader.load_build_module()
                self.assertEqual(build.value, 1)
                self.assertIs(sys.modules[sentinel], stub)
            finally:
                loader.unload()
                sys.modules.pop(sentinel, None)

    def test_rejects_package_aliases(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hotupdate-package-alias-") as tmp:
            root = Path(tmp)
            build_path = root / "backend" / "runtime" / "build.py"
            build_path.parent.mkdir(parents=True)
            build_path.write_text("import backend.protected\n", encoding="utf-8")
            package = ModuleType("host_protected")
            package.__path__ = [str(root)]
            loader = GenerationLoader(root, "package_alias", {"backend.protected": package})
            try:
                with self.assertRaises(HotUpdateError) as ctx:
                    loader.load_build_module()
                self.assertEqual(ctx.exception.code, "HOT_UPDATE_INVALID_ALIAS")
                self.assertEqual(ctx.exception.stage, "load")
                self.assertNotIn("_zane_gen_package_alias.backend.protected", sys.modules)
            finally:
                loader.unload()

    def test_loads_build_module_from_snapshot_namespace(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hotupdate-loader-") as tmp:
            root = Path(tmp).resolve()
            runtime = root / "backend" / "runtime"
            runtime.mkdir(parents=True)
            (root / "backend" / "__init__.py").write_text("label = 'snapshot'\n", encoding="utf-8")
            (runtime / "value.py").write_text("token = object()\n", encoding="utf-8")
            (runtime / "late.py").write_text("answer = 42\n", encoding="utf-8")
            build_path = runtime / "build.py"
            build_path.write_text(
                "import backend\n"
                "package = backend\n"
                "import backend.runtime.value\n"
                "from .value import token\n"
                "from .. import protected\n"
                "def late_import():\n"
                "    import backend.runtime.late\n"
                "    return backend.runtime.late.answer\n",
                encoding="utf-8",
            )
            loader = GenerationLoader(root, "test", {"backend.protected": snapshot})
            other = GenerationLoader(root, "other", {"_zane_gen_other.backend.protected": snapshot})
            before = sys.path[:]
            meta_path_before = sys.meta_path[:]
            host_spec = snapshot.__spec__
            try:
                first = loader.load_build_module()
                second = other.load_build_module()
                self.assertEqual(first.__name__, "_zane_gen_test.backend.runtime.build")
                self.assertEqual(Path(first.__file__), build_path)
                self.assertEqual(first.package.label, "snapshot")
                self.assertIs(first.backend, first.package)
                self.assertIs(first.backend.runtime.value.token, first.token)
                self.assertIsNot(first.token, second.token)
                self.assertIs(first.protected, snapshot)
                self.assertIs(second.protected, snapshot)
                self.assertIs(snapshot.__spec__, host_spec)
                self.assertIs(loader.load_build_module(), first)
                self.assertEqual(sys.path, before)
                self.assertEqual(first.late_import(), 42)
                loader.unload()
                self.assertFalse(any(name == "_zane_gen_test" or name.startswith("_zane_gen_test.")
                                     for name in sys.modules))
                self.assertIs(importlib.import_module(second.__name__), second)
                self.assertIs(sys.modules["backend.hotupdate.snapshot"], snapshot)
                self.assertEqual(second.late_import(), 42)
            finally:
                loader.unload()
                other.unload()
            self.assertEqual(sys.meta_path, meta_path_before)
            self.assertEqual(sys.path, before)
            self.assertFalse(list(root.rglob("*.pyc")))


if __name__ == "__main__":
    unittest.main()
