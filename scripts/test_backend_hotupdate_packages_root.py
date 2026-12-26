"""Tests for per-generation ``packages_root`` resolution in hot-update vs direct start."""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import types
import unittest
from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from backend.contracts.openapi import export_openapi
from backend.contracts.registry import OperationRegistry
from backend.core.config import BackendSettings
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler
from backend.hotupdate.cancel import CancelRegistry
from backend.hotupdate.host import RuntimeHost
from backend.hotupdate.loader import GenerationLoader, rewrite_backend_imports
from backend.hotupdate.policy import PROTECTED_BACKEND_FILES, protected_alias_modules
from backend.hotupdate.snapshot import create_snapshot
from backend.runtime import build as runtime_build
from backend.runtime.build import GenerationBuildContext, build_services


def _resolve_packages_root(context: GenerationBuildContext) -> Path | None:
    resolver = getattr(runtime_build, "_resolve_packages_root", None)
    if resolver is None:
        raise AssertionError("backend.runtime.build._resolve_packages_root is not implemented")
    return resolver(context)

ROOT = Path(__file__).resolve().parents[1]

_DEPENDENCY_DECLARATIONS = ("package.json", "backend/requirements.txt")
_PACKAGE_JSON = '{"name":"fixture","private":true,"version":"0.15.28"}'


def _write(path: Path, content: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _make_fixture_repo(repo: Path, marker: str, pkg_version: str) -> str:
    """Create a tiny git repo commit with real ``scene-packages`` layout and required policy files."""
    repo.mkdir(parents=True, exist_ok=True)

    def git(*args: str) -> str:
        return subprocess.check_output(
            [
                "git",
                "-c", "user.name=Test Fixture",
                "-c", "user.email=fixture@example.invalid",
                "-c", "commit.gpgsign=false",
                "-c", f"core.hooksPath={repo.parent / 'no-hooks'}",
                "-c", "core.autocrlf=false",
                *args,
            ],
            cwd=repo,
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=20,
        ).strip()

    if not (repo / ".git").exists():
        git("init", "--quiet", "--initial-branch=main", "--template=")
    for relative in (*PROTECTED_BACKEND_FILES, "backend/requirements.txt"):
        _write(repo / relative, "same\n")
    _write(repo / "package.json", _PACKAGE_JSON)
    _write(repo / "backend/migrations/0001_initial.sql", "SELECT 1")
    _write_package_tree(repo / "scene-packages", marker, pkg_version)
    git("add", ".")
    git("commit", "--allow-empty", "-qm", f"snapshot {marker}")
    return git("rev-parse", "HEAD")


def _write_package_tree(packages_root: Path, marker: str, pkg_version: str) -> None:
    _write(packages_root / "marker.txt", f"{marker}_PACKAGES\n")
    pkg_json = packages_root / "demo_pkg" / "package.json"
    pkg_json.parent.mkdir(parents=True, exist_ok=True)
    pkg_json.write_text(
        json.dumps(
            {
                "name": "demo_pkg",
                "version": pkg_version,
                "zaneScenePackage": {
                    "title": "Demo",
                    "version": pkg_version,
                    "entry": "index.mjs",
                    "inputs": [],
                },
            }
        ),
        encoding="utf-8",
    )
    _write(
        packages_root / "demo_pkg" / "index.mjs",
        f'export const MARKER = "{marker}_JS";\nexport default function run() {{ return MARKER; }}\n',
    )


def _refresh_manifest(path: Path) -> None:
    manifest_path = path / "manifest.json"
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload["files"] = {
        item.relative_to(path).as_posix(): hashlib.sha256(item.read_bytes()).hexdigest()
        for item in sorted(path.rglob("*"))
        if item.is_file() and item != manifest_path
    }
    manifest_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")


def _make_snapshot(path: Path, *, release_id: str, source_sha: str) -> Path:
    """Filesystem-only snapshot (for GenerationLoader tests, no git provenance needed)."""
    path.mkdir(parents=True)
    shutil.copytree(
        ROOT / "backend",
        path / "backend",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    for relative in _DEPENDENCY_DECLARATIONS:
        _write(path / relative, _PACKAGE_JSON if relative == "package.json" else "same\n")
    _write(path / "backend/migrations/0001_initial.sql", "SELECT 1")
    for relative in PROTECTED_BACKEND_FILES:
        _write(path / relative, "same\n")
    manifest = {
        "sourceSha": source_sha,
        "releaseId": release_id,
        "provenanceMode": "dev",
        "files": {},
    }
    _write(path / "manifest.json", json.dumps(manifest))
    _refresh_manifest(path)
    return path


class _Health(BaseModel):
    status: str


def _make_app(*, public: bool) -> FastAPI:
    app = FastAPI(openapi_url=None)
    registry = OperationRegistry()
    app.state.registry = registry
    app.state.public_user_only = public

    async def health() -> _Health:
        return _Health(status="ok")

    registry.operation(
        op_id="health",
        method="GET",
        path="/api/health",
        access="public",
        summary="health",
        response_model=_Health,
    )(health)
    app.add_api_route("/api/health", health, methods=["GET"], response_model=_Health, operation_id="health")

    @app.get("/api/v1/openapi.json", include_in_schema=False)
    async def openapi() -> dict[str, Any]:
        return export_openapi(app, registry, audience="user-only" if public else "admin")

    return app


def _noop_executor(*_args: Any, **_kwargs: Any) -> Any:
    async def _execute(_claimed: Any) -> None:
        return None

    return types.SimpleNamespace(execute_claimed=_execute)


def _dummy_tela_manager() -> Any:
    async def _stop() -> None:
        return None

    return types.SimpleNamespace(stop=_stop)


class _RecordingLoaderFactory:
    """Loader factory that records contexts while returning minimal healthy apps."""

    def __init__(self) -> None:
        self.contexts: list[Any] = []

    def __call__(self, snapshot: Path, generation_id: str) -> Any:
        outer = self

        class _Loader:
            def load_build_module(self) -> Any:
                def build_generation(context: Any) -> dict[str, Any]:
                    outer.contexts.append(context)
                    return {
                        "admin_app": _make_app(public=False),
                        "public_app": _make_app(public=True),
                        "executor": _noop_executor(),
                        "close": lambda: None,
                    }

                return types.SimpleNamespace(build_generation=build_generation)

            def unload(self) -> None:
                return None

        return _Loader()


class HotupdateGenerationPackagesRootHostTests(unittest.IsolatedAsyncioTestCase):
    async def test_host_hot_update_context_uses_each_generation_snapshot_and_isolates_old_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "main-checkout"
            sha_a = _make_fixture_repo(repo, "GEN_A", "0.1.0")
            sha_b = _make_fixture_repo(repo, "GEN_B", "0.2.0")
            updates = root / "updates"
            updates.mkdir()
            snap_a = updates / "gen-a"
            snap_b = updates / "gen-b"
            create_snapshot(repo, sha_a, snap_a, release_id="gen-a", provenance_mode="main", update_root=updates)
            create_snapshot(repo, sha_b, snap_b, release_id="gen-b", provenance_mode="main", update_root=updates)

            # Simulate main checkout still sitting on old code (or diverged) on disk.
            main_packages = root / "main-packages-live"
            _write_package_tree(main_packages, "MAIN_CHECKOUT", "0.0.1")

            settings = BackendSettings(
                source_root=repo,
                data_dir=root / "data",
                release_id="host",
            )
            loader_factory = _RecordingLoaderFactory()
            host = RuntimeHost(
                settings=settings,
                db=None,
                run_store=MemoryRunStore(),
                scheduler=ResourceScheduler(),
                cancel_registry=CancelRegistry(),
                loader_factory=loader_factory,
                generation_factory=None,
                packages_root=main_packages,
                update_root=updates,
                require_main_provenance=True,
                deploy_main_sha=sha_b,
                retain_seconds=3600.0,
                max_retained_generations=4,
                tela_serve_manager=_dummy_tela_manager(),
            )
            self.addAsyncCleanup(host.close)
            await host.start(snap_a, release_id="gen-a")
            self.assertEqual(len(loader_factory.contexts), 1)
            ctx_a = loader_factory.contexts[0]

            # code_snapshot is the verified materialized copy used by loader and GenerationBundle.
            gen_a_snapshot_root = host.current.snapshot_root
            self.assertEqual(Path(ctx_a.snapshot_root).resolve(), gen_a_snapshot_root.resolve())
            self.assertEqual(Path(ctx_a.packages_root).resolve(), (gen_a_snapshot_root / "scene-packages").resolve())
            self.assertNotEqual(Path(ctx_a.packages_root).resolve(), main_packages.resolve())
            self.assertEqual((Path(ctx_a.packages_root) / "marker.txt").read_text(encoding="utf-8").strip(), "GEN_A_PACKAGES")

            await host.hot_update(snap_b, release_id="gen-b", expected_sha=sha_b)
            self.assertEqual(len(loader_factory.contexts), 2)
            ctx_b = loader_factory.contexts[1]
            gen_b_snapshot_root = host.current.snapshot_root

            self.assertNotEqual(gen_a_snapshot_root.resolve(), gen_b_snapshot_root.resolve())
            self.assertEqual(host.current.generation_id, "gen_1")
            self.assertEqual(host.status()["retainedGenerations"][0]["generationId"], "gen_0")
            self.assertEqual(Path(ctx_b.snapshot_root).resolve(), gen_b_snapshot_root.resolve())
            self.assertEqual(Path(ctx_b.packages_root).resolve(), (gen_b_snapshot_root / "scene-packages").resolve())
            self.assertNotEqual(Path(ctx_b.packages_root).resolve(), main_packages.resolve())
            self.assertNotEqual(Path(ctx_b.packages_root).resolve(), Path(ctx_a.packages_root).resolve())
            self.assertEqual((Path(ctx_b.packages_root) / "marker.txt").read_text(encoding="utf-8").strip(), "GEN_B_PACKAGES")

            # Old generation's packages_root is untouched and isolated from later main-checkout edits.
            _write(main_packages / "marker.txt", "MAIN_CHECKOUT_MUTATED\n")
            self.assertEqual(Path(ctx_a.packages_root).resolve(), (gen_a_snapshot_root / "scene-packages").resolve())
            self.assertEqual((Path(ctx_a.packages_root) / "marker.txt").read_text(encoding="utf-8").strip(), "GEN_A_PACKAGES")
            self.assertEqual((Path(ctx_b.packages_root) / "marker.txt").read_text(encoding="utf-8").strip(), "GEN_B_PACKAGES")


class GenerationBuildServicesPackagesRootTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.main_packages = self.root / "main-checkout" / "scene-packages"
        _write_package_tree(self.main_packages, "MAIN_CHECKOUT", "0.0.1-main")

        self.snap_a = _make_snapshot(self.root / "snap-a", release_id="a", source_sha="sha-a")
        self.snap_b = _make_snapshot(self.root / "snap-b", release_id="b", source_sha="sha-b")
        _write_package_tree(self.snap_a / "scene-packages", "GEN_A", "1.0.0")
        _write_package_tree(self.snap_b / "scene-packages", "GEN_B", "2.0.0")

        self.settings = BackendSettings(
            source_root=self.root / "main-checkout",
            data_dir=self.root / "data",
            release_id="boot",
        )

    def _context_kwargs(self, packages_root: Path | None, snapshot_root: Path | None) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "settings": self.settings,
            "generation_settings": self.settings,
            "db": None,
            "run_store": MemoryRunStore(),
            "scheduler": ResourceScheduler(),
            "cancel_registry": CancelRegistry(),
            "data_dir": self.settings.data_dir,
            "packages_root": packages_root,
            "assets_root": None,
            "bun_executable": None,
            "static_proxy": None,
            "frontend_ready": False,
            "secure_cookies": False,
            "trusted_origin": None,
            "generation_id": "gen_test",
            "tela_serve_manager": _dummy_tela_manager(),
        }
        if snapshot_root is not None:
            kwargs["snapshot_root"] = snapshot_root
        return kwargs

    async def _service_for(self, build_module: Any, context: Any) -> Any:
        services = build_module.build_services(context)
        svc = services["package_service"]
        self.addAsyncCleanup(svc.shutdown)
        return svc

    def _assert_service_reads(self, svc: Any, expected_root: Path, marker: str, version: str) -> None:
        resolved_expected = (expected_root).resolve()
        self.assertEqual(svc._packages_root, resolved_expected)
        man = svc._manifests["demo_pkg"]
        self.assertEqual(man.version, version)
        self.assertEqual(man.entry_path.resolve(), (resolved_expected / "demo_pkg" / "index.mjs").resolve())
        self.assertEqual((svc._packages_root / "marker.txt").read_text(encoding="utf-8").strip(), f"{marker}_PACKAGES")
        self.assertIn(f"{marker}_JS", man.entry_path.read_text(encoding="utf-8"))

    async def test_generation_loader_build_services_reads_own_snapshot_packages(self) -> None:
        loader_a = GenerationLoader(self.snap_a, "gen_a1", protected_alias_modules())
        loader_b = GenerationLoader(self.snap_b, "gen_b1", protected_alias_modules())
        try:
            mod_a = loader_a.load_build_module()
            mod_b = loader_b.load_build_module()
            self.assertTrue(mod_a.__name__.startswith("_zane_gen_gen_a1."))

            # New host passes snapshot_root explicitly on GenerationBuildContext.
            svc_a = await self._service_for(
                mod_a,
                GenerationBuildContext(**self._context_kwargs(self.main_packages, self.snap_a)),
            )
            self._assert_service_reads(svc_a, self.snap_a / "scene-packages", "GEN_A", "1.0.0")

            svc_b = await self._service_for(
                mod_b,
                GenerationBuildContext(**self._context_kwargs(self.main_packages, self.snap_b)),
            )
            self._assert_service_reads(svc_b, self.snap_b / "scene-packages", "GEN_B", "2.0.0")
        finally:
            loader_a.unload()
            loader_b.unload()

    async def test_old_boot_host_context_without_snapshot_root_still_uses_generation_snapshot(self) -> None:
        """Simulate a boot-time RuntimeHost from before this fix (context lacks snapshot_root attr)."""
        loader_a = GenerationLoader(self.snap_a, "gen_a2", protected_alias_modules())
        loader_b = GenerationLoader(self.snap_b, "gen_b2", protected_alias_modules())
        try:
            mod_a = loader_a.load_build_module()
            mod_b = loader_b.load_build_module()

            kwargs_a = self._context_kwargs(self.main_packages, None)
            kwargs_a["generation_id"] = "gen_a2"
            old_ctx_a = types.SimpleNamespace(**kwargs_a)
            self.assertFalse(hasattr(old_ctx_a, "snapshot_root"))

            kwargs_b = dict(kwargs_a)
            kwargs_b["generation_id"] = "gen_b2"
            old_ctx_b = types.SimpleNamespace(**kwargs_b)
            self.assertFalse(hasattr(old_ctx_b, "snapshot_root"))

            svc_a = await self._service_for(mod_a, old_ctx_a)
            self._assert_service_reads(svc_a, self.snap_a / "scene-packages", "GEN_A", "1.0.0")

            svc_b = await self._service_for(mod_b, old_ctx_b)
            self._assert_service_reads(svc_b, self.snap_b / "scene-packages", "GEN_B", "2.0.0")

            # Even if someone later edits the main checkout directory, neither service changes root.
            _write(self.main_packages / "marker.txt", "MAIN_LATER_FF\n")
            self.assertEqual((svc_a._packages_root / "marker.txt").read_text(encoding="utf-8").strip(), "GEN_A_PACKAGES")
            self.assertEqual((svc_b._packages_root / "marker.txt").read_text(encoding="utf-8").strip(), "GEN_B_PACKAGES")
        finally:
            loader_a.unload()
            loader_b.unload()

    async def test_direct_start_keeps_explicit_packages_root_even_with_generation_id(self) -> None:
        custom_packages = self.root / "custom-direct-packages"
        _write_package_tree(custom_packages, "DIRECT_CUSTOM", "9.9.9")
        ctx = GenerationBuildContext(**self._context_kwargs(custom_packages, None))
        svc = await self._service_for(
            types.SimpleNamespace(build_services=build_services), ctx
        )
        self._assert_service_reads(svc, custom_packages, "DIRECT_CUSTOM", "9.9.9")

        default_main_ctx = GenerationBuildContext(**self._context_kwargs(self.main_packages, None))
        svc_main = await self._service_for(
            types.SimpleNamespace(build_services=build_services), default_main_ctx
        )
        self._assert_service_reads(svc_main, self.main_packages, "MAIN_CHECKOUT", "0.0.1-main")

    async def test_snapshot_root_empty_or_missing_scene_packages_fails_closed(self) -> None:
        for bad in ("", "   "):
            with self.assertRaises(ValueError):
                _resolve_packages_root(GenerationBuildContext(**self._context_kwargs(None, bad)))  # type: ignore[arg-type]

        missing_dir = self.root / "missing-snapshot"
        with self.assertRaises(ValueError):
            _resolve_packages_root(GenerationBuildContext(**self._context_kwargs(None, missing_dir)))

        no_packages = self.root / "snapshot-without-packages"
        no_packages.mkdir()
        with self.assertRaises(ValueError):
            _resolve_packages_root(GenerationBuildContext(**self._context_kwargs(None, no_packages)))

    def test_resolver_unit_contract_with_snapshot_root(self) -> None:
        ctx = GenerationBuildContext(**self._context_kwargs(self.main_packages, self.snap_b))
        self.assertEqual(_resolve_packages_root(ctx), (self.snap_b / "scene-packages").resolve())
        ctx_direct = GenerationBuildContext(**self._context_kwargs(self.main_packages, None))
        self.assertEqual(_resolve_packages_root(ctx_direct), self.main_packages)


class PackagesRootStructuralTests(unittest.TestCase):
    """AST structural checks binding wiring without relying on whole-file substrings."""

    @staticmethod
    def _tree(relative: str) -> ast.Module:
        return ast.parse((ROOT / relative).read_text(encoding="utf-8"), filename=relative)

    @staticmethod
    def _find_function(tree: ast.AST, name: str) -> ast.FunctionDef:
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == name:
                return node
        raise AssertionError(f"function {name} not found")

    def test_generation_context_dataclass_has_optional_snapshot_root_field(self) -> None:
        tree = self._tree("backend/runtime/build.py")
        cls = next(
            (n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "GenerationBuildContext"),
            None,
        )
        self.assertIsNotNone(cls)
        ann = next(
            (
                item for item in cls.body  # type: ignore[union-attr]
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name) and item.target.id == "snapshot_root"
            ),
            None,
        )
        self.assertIsNotNone(ann, "GenerationBuildContext must declare snapshot_root field")
        self.assertIsInstance(ann.value, ast.Constant)  # type: ignore[union-attr]
        self.assertIsNone(ann.value.value)  # type: ignore[union-attr]

    def test_build_services_passes_resolved_packages_root_to_code_package_service(self) -> None:
        tree = self._tree("backend/runtime/build.py")
        fn = self._find_function(tree, "build_services")
        calls = [
            n for n in ast.walk(fn)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "CodePackageService"
        ]
        self.assertEqual(len(calls), 1)
        kw = next((k for k in calls[0].keywords if k.arg == "packages_root"), None)
        self.assertIsNotNone(kw)
        self.assertIsInstance(kw.value, ast.Call)  # type: ignore[union-attr]
        value: ast.Call = kw.value  # type: ignore[assignment]
        self.assertIsInstance(value.func, ast.Name)
        self.assertEqual(value.func.id, "_resolve_packages_root")  # type: ignore[union-attr]
        self.assertEqual(len(value.args), 1)
        self.assertIsInstance(value.args[0], ast.Name)
        self.assertEqual(value.args[0].id, "context")  # type: ignore[union-attr]

    def test_host_build_context_derives_packages_root_from_snapshot_root(self) -> None:
        tree = self._tree("backend/hotupdate/host.py")
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "RuntimeHost")
        method = next(
            item for item in cls.body
            if isinstance(item, ast.FunctionDef) and item.name == "_build_context"
        )
        # Keyword-only parameter snapshot_root declared.
        kw_names = [a.arg for a in method.args.kwonlyargs]
        self.assertIn("snapshot_root", kw_names)

        ctx_calls = [
            n for n in ast.walk(method)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "GenerationBuildContext"
        ]
        self.assertEqual(len(ctx_calls), 1)
        keywords = {k.arg: k.value for k in ctx_calls[0].keywords if k.arg}
        self.assertIn("snapshot_root", keywords)
        self.assertIn("packages_root", keywords)
        # packages_root must come from the local computed variable, never directly self.packages_root.
        self.assertIsInstance(keywords["packages_root"], ast.Name)
        self.assertEqual(keywords["packages_root"].id, "packages_root")  # type: ignore[union-attr]

        # Must compute a local `packages_root` from snapshot_root (never self.settings.source_root).
        assignments = [
            n for n in ast.walk(method)
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "packages_root" for t in n.targets)
        ]
        computed_from_snapshot = False
        for assign in assignments:
            names_in_value = {n.id for n in ast.walk(assign.value) if isinstance(n, ast.Name)}
            consts = {n.value for n in ast.walk(assign.value) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
            attrs = {
                (n.value.id, n.attr)
                for n in ast.walk(assign.value)
                if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
            }
            self.assertNotIn(("self", "settings"), attrs)
            if "snapshot_root" in names_in_value or "resolved_snapshot" in names_in_value:
                self.assertIn("scene-packages", consts)
                computed_from_snapshot = True
        self.assertTrue(computed_from_snapshot, "packages_root must be derived from snapshot_root with 'scene-packages'")

    def test_host_build_bundle_passes_code_snapshot_as_context_snapshot_root(self) -> None:
        tree = self._tree("backend/hotupdate/host.py")
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "RuntimeHost")
        method = next(
            item for item in cls.body
            if isinstance(item, ast.FunctionDef) and item.name == "_build_bundle"
        )
        calls = [
            n for n in ast.walk(method)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "_build_context"
        ]
        self.assertEqual(len(calls), 1)
        kw = next((k for k in calls[0].keywords if k.arg == "snapshot_root"), None)
        self.assertIsNotNone(kw, "_build_bundle must pass snapshot_root to _build_context")
        self.assertIsInstance(kw.value, ast.Name)  # type: ignore[union-attr]
        self.assertEqual(kw.value.id, "code_snapshot")  # type: ignore[union-attr]

    def test_start_py_direct_start_branch_keeps_resolved_packages_without_snapshot_root(self) -> None:
        tree = self._tree("scripts/start.py")
        candidates = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.If):
                continue
            test = node.test
            if not isinstance(test, ast.Compare) or len(test.ops) != 1 or not isinstance(test.ops[0], ast.IsNot):
                continue
            if not isinstance(test.left, ast.Name) or test.left.id != "baseline":
                continue
            orelse_ctx = [
                sub for stmt in node.orelse for sub in ast.walk(stmt)
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "GenerationBuildContext"
            ]
            if orelse_ctx:
                candidates.append(orelse_ctx)
        self.assertEqual(len(candidates), 1, "expected exactly one direct-start baseline-else GenerationBuildContext call")
        calls = candidates[0]
        self.assertEqual(len(calls), 1)
        keywords = {k.arg: k.value for k in calls[0].keywords if k.arg}
        self.assertIn("packages_root", keywords)
        self.assertIsInstance(keywords["packages_root"], ast.Name)
        self.assertEqual(keywords["packages_root"].id, "resolved_packages")  # type: ignore[union-attr]
        self.assertNotIn("snapshot_root", keywords)

    def test_changed_backend_modules_pass_hotupdate_dynamic_import_policy(self) -> None:
        for relative in ("backend/runtime/build.py", "backend/hotupdate/host.py"):
            source = (ROOT / relative).read_text(encoding="utf-8")
            # Raises HotUpdateError if _DynamicImportCheck rejects any dynamic import.
            rewrite_backend_imports(source, "_zane_gen_policy_check")


if __name__ == "__main__":
    unittest.main()
