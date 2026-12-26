"""Tests for frontend hot-update detection, ManagedFrontend lifecycle, and RuntimeHost integration."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import types
import unittest
from typing import Any

import httpx
from fastapi import FastAPI
from pydantic import BaseModel

from backend.app import ProxiedAsset
from backend.contracts.openapi import export_openapi
from backend.contracts.registry import OperationRegistry
from backend.core.config import BackendSettings
from backend.hotupdate.frontend import (
    ManagedFrontend,
    frontend_snapshot_changed,
    is_frontend_path,
    start_managed_frontend,
)
from backend.hotupdate.host import GenerationBundle, RuntimeHost
from backend.hotupdate.snapshot import create_snapshot

ROOT = Path(__file__).resolve().parents[1]
_PROTECTED = (
    "backend/core/db.py", "backend/core/config.py", "backend/core/errors.py",
    "backend/engine/queue.py", "backend/engine/scheduler.py",
    "backend/engine/contracts.py", "backend/engine/tela_serve.py", "backend/domains/credits/units.py",
)
_PACKAGE_JSON = '{"name":"fixture","private":true,"version":"0.15.0","scripts":{"start":"bun src.mjs"}}'


class _Health(BaseModel):
    status: str


class _Release(BaseModel):
    releaseId: str


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _refresh_manifest(path: Path) -> None:
    manifest_path = path / "manifest.json"
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload["files"] = {
        item.relative_to(path).as_posix(): hashlib.sha256(item.read_bytes()).hexdigest()
        for item in sorted(path.rglob("*"))
        if item.is_file() and item != manifest_path
    }
    manifest_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")


def _make_snapshot(path: Path, *, release_id: str, app_tsx: str = "export const v = 1;") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    for rel in _PROTECTED:
        _write(path / rel, "same")
    _write(path / "backend/requirements.txt", "same")
    _write(path / "backend/migrations/0001_initial.sql", "SELECT 1")
    _write(path / "package.json", _PACKAGE_JSON)
    _write(path / "index.html", "<html></html>")
    _write(path / "src/App.tsx", app_tsx)
    _write(path / "manifest.json", json.dumps({
        "sourceSha": f"{release_id}-sha",
        "releaseId": release_id,
        "provenanceMode": "dev",
        "files": {},
    }))
    _refresh_manifest(path)
    return path


def _make_app(*, public: bool, frontend_release_id: str | None, proxy: Any) -> FastAPI:
    app = FastAPI(openapi_url=None)
    registry = OperationRegistry()
    app.state.registry = registry

    async def health() -> _Health:
        return _Health(status="ok")

    async def release() -> _Release:
        return _Release(releaseId=frontend_release_id or "none")

    registry.operation(
        op_id="health", method="GET", path="/api/health", access="public",
        summary="health", response_model=_Health,
    )(health)
    app.add_api_route("/api/health", health, methods=["GET"], response_model=_Health, operation_id="health")

    registry.operation(
        op_id="runtime_release", method="GET", path="/api/v1/self/runtime-release", access="authenticated",
        summary="release", response_model=_Release,
    )(release)
    app.add_api_route(
        "/api/v1/self/runtime-release", release, methods=["GET"], response_model=_Release, operation_id="runtime_release"
    )

    @app.get("/api/v1/openapi.json", include_in_schema=False)
    async def openapi() -> dict[str, Any]:
        return export_openapi(app, registry, audience="user-only" if public else "admin")

    if proxy is not None:
        from fastapi import Response

        @app.get("/", include_in_schema=False)
        async def root_page() -> Response:
            asset = await proxy("GET", "/")
            return Response(content=asset.body, status_code=asset.status_code, headers=asset.headers)

    return app


class _FakeDb:
    async def close(self) -> None:
        return None


class _FakeRunStore:
    async def claim_next(self, *_args: Any) -> None:
        return None

    async def recover_expired(self, *_args: Any, **_kwargs: Any) -> int:
        return 0


class _FakeFrontendFactory:
    def __init__(self) -> None:
        self.started: list[ManagedFrontend] = []
        self.closed_releases: list[str] = []

    def __call__(self, snapshot_root: Path, release_id: str) -> ManagedFrontend:
        idx = len(self.started)

        async def proxy(_method: str, _path: str) -> ProxiedAsset:
            return ProxiedAsset(
                status_code=200,
                body=f"ui:{release_id}".encode("utf-8"),
                headers={"content-type": "text/html; charset=utf-8"},
            )

        def on_close() -> None:
            self.closed_releases.append(release_id)

        handle = ManagedFrontend(
            release_id=release_id,
            port=40000 + idx,
            proxy=proxy,
            child=None,  # type: ignore[arg-type]
            close_callback=on_close,
        )
        self.started.append(handle)
        return handle


class FrontendSnapshotDetectionTests(unittest.TestCase):
    def test_is_frontend_path(self) -> None:
        self.assertTrue(is_frontend_path("src/main.tsx"))
        self.assertTrue(is_frontend_path("public/logo.svg"))
        self.assertTrue(is_frontend_path("index.html"))
        self.assertTrue(is_frontend_path("frontend/source.mjs"))
        self.assertTrue(is_frontend_path("package.json"))
        self.assertFalse(is_frontend_path("backend/app.py"))
        self.assertFalse(is_frontend_path("docs/README.md"))

    def test_detects_backend_only_vs_frontend_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = _make_snapshot(root / "a", release_id="a", app_tsx="export const v = 1;")
            b = _make_snapshot(root / "b", release_id="b", app_tsx="export const v = 1;")
            _write(b / "backend/feature.py", "x = 2")
            _refresh_manifest(b)
            self.assertFalse(frontend_snapshot_changed(a, b))

            c = _make_snapshot(root / "c", release_id="c", app_tsx="export const v = 2;")
            self.assertTrue(frontend_snapshot_changed(a, c))

            d = _make_snapshot(root / "d", release_id="d", app_tsx="export const v = 1;")
            _write(d / "public/icon.svg", "<svg/>")
            _refresh_manifest(d)
            self.assertTrue(frontend_snapshot_changed(a, d))


class HostFrontendHotUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_reuses_frontend_for_backend_only_and_swaps_for_ui_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap0 = _make_snapshot(root / "g0", release_id="g0", app_tsx="export const v = 1;")
            snap1 = _make_snapshot(root / "g1", release_id="g1", app_tsx="export const v = 1;")
            _write(snap1 / "backend/domain.py", "updated")
            _refresh_manifest(snap1)
            snap2 = _make_snapshot(root / "g2", release_id="g2", app_tsx="export const v = 2;")

            fe_factory = _FakeFrontendFactory()
            settings = BackendSettings(source_root=ROOT, data_dir=root / "data", release_id="g0")

            def build_gen(context: Any) -> dict[str, Any]:
                return {
                    "admin_app": _make_app(
                        public=False, frontend_release_id=context.frontend_release_id, proxy=context.static_proxy
                    ),
                    "public_app": _make_app(
                        public=True, frontend_release_id=context.frontend_release_id, proxy=context.static_proxy
                    ),
                    "executor": types.SimpleNamespace(execute_claimed=self._noop),
                    "close": lambda: None,
                }

            class _Loader:
                def load_build_module(self) -> Any:
                    return types.SimpleNamespace(build_generation=build_gen)

                def unload(self) -> None:
                    return None

            host = RuntimeHost(
                settings=settings,
                db=_FakeDb(),
                run_store=_FakeRunStore(),
                scheduler=object(),
                cancel_registry=object(),
                loader_factory=lambda _snap, _gid: _Loader(),
                frontend_factory=fe_factory,
                retain_seconds=60.0,
            )
            await host.start(snap0, release_id="g0")
            try:
                self.assertEqual(len(fe_factory.started), 1)
                self.assertTrue(host.status()["frontendManaged"])
                self.assertEqual(host.status()["current"]["frontendReleaseId"], "g0")

                # Backend-only update reuses existing frontend handle.
                await host.hot_update(snap1, release_id="g1", expected_sha="g1-sha")
                self.assertEqual(len(fe_factory.started), 1)
                self.assertEqual(fe_factory.started[0].ref_count, 2)
                self.assertEqual(host.status()["current"]["frontendReleaseId"], "g0")

                # Frontend update spawns a new frontend while old stays alive for rollback.
                await host.hot_update(snap2, release_id="g2", expected_sha="g2-sha")
                self.assertEqual(len(fe_factory.started), 2)
                self.assertEqual(host.status()["current"]["frontendReleaseId"], "g2")
                self.assertFalse(fe_factory.started[0].closed)
                self.assertFalse(fe_factory.started[1].closed)

                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=host.current.admin_app), base_url="http://gen.local"
                ) as client:
                    self.assertEqual((await client.get("/api/v1/self/runtime-release")).json()["releaseId"], "g2")
                    self.assertEqual((await client.get("/")).text, "ui:g2")

                # Rollback restores the old frontend release immediately.
                await host.rollback("gen_1")
                self.assertEqual(host.status()["current"]["frontendReleaseId"], "g0")
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=host.current.admin_app), base_url="http://gen.local"
                ) as client:
                    self.assertEqual((await client.get("/api/v1/self/runtime-release")).json()["releaseId"], "g0")
                    self.assertEqual((await client.get("/")).text, "ui:g0")
            finally:
                await host.close()

            self.assertCountEqual(fe_factory.closed_releases, ["g0", "g2"])

    async def test_failed_ui_candidate_releases_new_frontend_without_affecting_current(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap0 = _make_snapshot(root / "g0", release_id="g0", app_tsx="export const v = 1;")
            snap1 = _make_snapshot(root / "g1", release_id="g1", app_tsx="export const v = 2;")
            # Mutate protected file so validation fails AFTER frontend spawned.
            _write(snap1 / "backend/core/errors.py", "changed")
            _refresh_manifest(snap1)

            fe_factory = _FakeFrontendFactory()
            settings = BackendSettings(source_root=ROOT, data_dir=root / "data", release_id="g0")

            def build_gen(context: Any) -> dict[str, Any]:
                return {
                    "admin_app": _make_app(
                        public=False, frontend_release_id=context.frontend_release_id, proxy=context.static_proxy
                    ),
                    "public_app": _make_app(
                        public=True, frontend_release_id=context.frontend_release_id, proxy=context.static_proxy
                    ),
                    "executor": types.SimpleNamespace(execute_claimed=self._noop),
                    "close": lambda: None,
                }

            class _Loader:
                def load_build_module(self) -> Any:
                    return types.SimpleNamespace(build_generation=build_gen)

                def unload(self) -> None:
                    return None

            host = RuntimeHost(
                settings=settings,
                db=_FakeDb(),
                run_store=_FakeRunStore(),
                scheduler=object(),
                cancel_registry=object(),
                loader_factory=lambda _snap, _gid: _Loader(),
                frontend_factory=fe_factory,
            )
            await host.start(snap0, release_id="g0")
            try:
                with self.assertRaises(Exception):
                    await host.hot_update(snap1, release_id="g1", expected_sha="g1-sha")
                self.assertEqual(host.current.generation_id, "gen_0")
                self.assertFalse(fe_factory.started[0].closed)
                self.assertTrue(fe_factory.started[1].closed)
                self.assertEqual(fe_factory.closed_releases, ["g1"])
            finally:
                await host.close()

    @staticmethod
    async def _noop(_claimed: Any) -> None:
        return None


class RealBunExternalDepsFrontendTests(unittest.IsolatedAsyncioTestCase):
    async def test_compiles_clean_snapshot_without_node_modules_using_deps_root(self) -> None:
        bun_exe = os.environ.get("ZANE_SOURCE_BUN") or shutil.which("bun")
        if not bun_exe or not Path(bun_exe).is_file():
            self.skipTest("Bun executable not available")
        deps_root = next(
            (
                cand
                for cand in (ROOT, ROOT.parent.parent if ROOT.parent.name == ".worktrees" else ROOT)
                if (cand / "node_modules").is_dir() and (cand / "package-lock.json").is_file()
            ),
            None,
        )
        if deps_root is None:
            self.skipTest("no checkout with preprovisioned node_modules/package-lock.json")

        with tempfile.TemporaryDirectory() as tmp:
            update_root = Path(tmp) / "updates"
            update_root.mkdir()
            snap = update_root / "snap"
            commit = subprocess.check_output(
                ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                text=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            ).strip()
            create_snapshot(ROOT, commit, snap, release_id="fe-smoke-1", provenance_mode="dev", update_root=update_root)
            self.assertFalse((snap / "node_modules").exists())
            # Copy the worktree's updated frontend/source.mjs into the snapshot so we exercise
            # the new ZANE_DEPS_ROOT resolver before committing it.
            shutil.copyfile(ROOT / "frontend/source.mjs", snap / "frontend/source.mjs")

            handle = start_managed_frontend(snap, "fe-smoke-1", deps_root=deps_root, bun_exe=bun_exe)
            try:
                index = await handle.proxy("GET", "/")
                self.assertIsNotNone(index)
                assert index is not None
                self.assertEqual(index.status_code, 200)
                html = index.body.decode("utf-8")
                self.assertIn("/assets/", html)

                ready = await handle.proxy("GET", "/frontend/ready")
                self.assertIsNotNone(ready)
                assert ready is not None
                self.assertEqual(ready.status_code, 200)
                self.assertEqual(json.loads(ready.body.decode("utf-8"))["release"], "fe-smoke-1")
            finally:
                handle.release()
            self.assertTrue(handle.closed)


if __name__ == "__main__":
    unittest.main()
