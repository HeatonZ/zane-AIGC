"""Tests for snapshot import rewriting and generation module isolation."""
from __future__ import annotations

import importlib
import sys
import tempfile
import unittest
from pathlib import Path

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
            with self.subTest(source=source), self.assertRaises(HotUpdateError) as ctx:
                rewrite_backend_imports(source, "_zane_gen_test")
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_DYNAMIC_IMPORT")
            self.assertEqual(ctx.exception.stage, "load")

        allowed = 'importlib.import_module("backend_other"); importlib.import_module(".app", __package__)\n'
        self.assertEqual(rewrite_backend_imports(allowed, "_zane_gen_test"), allowed)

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
