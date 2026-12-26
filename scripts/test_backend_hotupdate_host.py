"""Tests for RuntimeHost generation switching, validation, status, rollback, and worker loop."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from backend.contracts.openapi import export_openapi
from backend.contracts.registry import OperationRegistry
from backend.core.config import BackendSettings
from backend.hotupdate.host import GenerationBundle, RuntimeHost
from backend.hotupdate.snapshot import HotUpdateError, create_snapshot

ROOT = Path(__file__).resolve().parents[1]
_PROTECTED = (
    "backend/core/db.py", "backend/core/config.py", "backend/core/errors.py",
    "backend/engine/queue.py", "backend/engine/scheduler.py",
    "backend/engine/contracts.py", "backend/engine/tela_serve.py", "backend/domains/credits/units.py",
)
_DEPENDENCY_DECLARATIONS = ("package.json", "backend/requirements.txt")
_PACKAGE_JSON = '{"name":"fixture","private":true,"version":"0.11.3","scripts":{"start":"bun src.mjs"}}'
_DEFAULT_OPS = (
    ("ping", "GET", "/api/ping", "authenticated"),
    ("admin_runs", "GET", "/api/runs", "admin"),
)
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class _Empty(BaseModel):
    pass


class _Health(BaseModel):
    status: str


def _write(path: Path, content: str = "") -> None:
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


def _make_snapshot(
    path: Path,
    *,
    release_id: str,
    provenance_mode: str = "dev",
    source_sha: str | None = None,
) -> Path:
    path.mkdir(parents=True)
    (path / "backend").mkdir()
    for relative in (*_PROTECTED, *_DEPENDENCY_DECLARATIONS):
        _write(path / relative, _PACKAGE_JSON if relative == "package.json" else "same")
    migrations = path / "backend" / "migrations"
    migrations.mkdir()
    _write(migrations / "0001_initial.sql", "SELECT 1")
    manifest = {
        "sourceSha": source_sha or f"{release_id}-sha",
        "releaseId": release_id,
        "provenanceMode": provenance_mode,
        "files": {},
    }
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    _refresh_manifest(path)
    return path


def _register(
    app: FastAPI,
    registry: OperationRegistry,
    *,
    op_id: str,
    method: str,
    path: str,
    access: str,
    response_model: type[BaseModel],
    handler: Any,
) -> None:
    registry.operation(
        op_id=op_id,
        method=method,
        path=path,
        access=access,  # type: ignore[arg-type]
        summary=op_id,
        response_model=response_model,
    )(handler)
    app.add_api_route(
        path,
        handler,
        methods=[method],
        response_model=response_model,
        operation_id=op_id,
        summary=op_id,
    )


def _make_app(
    *,
    public: bool,
    health_status: int = 200,
    operations: tuple[tuple[str, str, str, str], ...] = _DEFAULT_OPS,
) -> FastAPI:
    app = FastAPI(openapi_url=None)
    registry = OperationRegistry()
    app.state.registry = registry
    app.state.public_user_only = public

    async def health() -> _Health:
        if health_status != 200:
            raise HTTPException(status_code=health_status, detail="unhealthy")
        return _Health(status="ok")

    _register(
        app,
        registry,
        op_id="health",
        method="GET",
        path="/api/health",
        access="public",
        response_model=_Health,
        handler=health,
    )
    for op_id, method, path, access in operations:
        async def handler() -> None:
            return None

        _register(
            app,
            registry,
            op_id=op_id,
            method=method,
            path=path,
            access=access,
            response_model=_Empty,
            handler=handler,
        )

    @app.get("/api/v1/openapi.json", include_in_schema=False)
    async def openapi() -> dict[str, Any]:
        return export_openapi(app, registry, audience="user-only" if public else "admin")

    return app


async def _noop_execute(_claimed: Any) -> None:
    return None


def _make_bundle(
    generation_id: str,
    release_id: str,
    snapshot: Path,
    *,
    health_status: int = 200,
    public_health_status: int | None = None,
    executor: Any = None,
    operations: tuple[tuple[str, str, str, str], ...] = _DEFAULT_OPS,
) -> GenerationBundle:
    admin_app = _make_app(
        public=False,
        health_status=health_status,
        operations=operations,
    )
    public_app = _make_app(
        public=True,
        health_status=health_status if public_health_status is None else public_health_status,
        operations=operations,
    )
    return GenerationBundle(
        generation_id=generation_id,
        release_id=release_id,
        source_sha=f"{snapshot.name}-sha",
        snapshot_root=snapshot,
        admin_app=admin_app,
        public_app=public_app,
        executor=executor or types.SimpleNamespace(execute_claimed=_noop_execute),
    )


class _FakeLoaderFactory:
    def __init__(self, build_generation: Any = None) -> None:
        self.build_generation = build_generation
        self.snapshots: list[Path] = []
        self.unloaded: list[str] = []
        self.contexts: list[Any] = []

    def __call__(self, snapshot: Path, generation_id: str) -> Any:
        self.snapshots.append(snapshot)
        factory = self

        class _Loader:
            def load_build_module(self) -> Any:
                class _BuildModule:
                    def build_generation(self, context: Any) -> Any:
                        factory.contexts.append(context)
                        if factory.build_generation is None:
                            raise AssertionError("unexpected build_generation call")
                        return factory.build_generation(context)

                return _BuildModule()

            def unload(self) -> None:
                factory.unloaded.append(generation_id)

        return _Loader()


class _FakeGenerationFactory:
    def __init__(self, *, fail_release: str | None = None) -> None:
        self.calls: list[tuple[Path, str, str]] = []
        self.bundles: dict[str, GenerationBundle] = {}
        self.fail_release = fail_release
        self.health_status = 200
        self.public_health_status: int | None = None
        self.executor_factory: Any = None

    def __call__(self, snapshot: Path, *, generation_id: str, release_id: str, source_sha: str) -> GenerationBundle:
        self.calls.append((snapshot, generation_id, release_id))
        if release_id == self.fail_release:
            raise RuntimeError("build failed")
        executor = None if self.executor_factory is None else self.executor_factory(generation_id, release_id)
        bundle = _make_bundle(
            generation_id,
            release_id,
            snapshot,
            health_status=self.health_status,
            public_health_status=self.public_health_status,
            executor=executor,
        )
        self.bundles[generation_id] = bundle
        return bundle


class _FakeDb:
    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class _MigrationCursor:
    def __init__(self, version: int) -> None:
        self.version = version

    async def execute(self, _sql: str) -> None:
        return None

    async def fetchone(self) -> tuple[int]:
        return (self.version,)


class _MigrationDb(_FakeDb):
    def __init__(self, version: int) -> None:
        super().__init__()
        self.version = version

    @asynccontextmanager
    async def read_only_tx(self) -> Any:
        yield _MigrationCursor(self.version)


class _SchemaFailureDb(_FakeDb):
    @asynccontextmanager
    async def read_only_tx(self) -> Any:
        raise RuntimeError("connection lost mid-query")
        yield  # pragma: no cover - makes this an async context manager


class _FakeRunStore:
    def __init__(self, runs: list[Any] | None = None) -> None:
        self.runs = list(runs or [])
        self.claims = 0
        self.recoveries = 0

    async def claim_next(self, project_key: str, claim_token: Any, lease_seconds: int) -> Any | None:
        self.claims += 1
        if not self.runs:
            return None
        return self.runs.pop(0)

    async def recover_expired(self, project_key: str, *, limit: int = 32) -> int:
        self.recoveries += 1
        return 0


class _FakeScheduler:
    pass


class _FakeCancelRegistry:
    pass


class _Settings:
    def __init__(self, *, source_root: Path | None = None) -> None:
        self.source_root = source_root or Path(tempfile.gettempdir())


_MISSING = object()


class _HostFixture(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.snapshots = {
            name: _make_snapshot(self.root / name, release_id=name)
            for name in ("gen0", "gen1", "gen2")
        }

    def make_host(self, **kwargs: Any) -> RuntimeHost:
        loader_factory = kwargs.pop("loader_factory", _MISSING)
        generation_factory = kwargs.pop("generation_factory", _MISSING)
        self.loader_factory = _FakeLoaderFactory() if loader_factory is _MISSING else loader_factory
        self.generation_factory = (
            _FakeGenerationFactory() if generation_factory is _MISSING else generation_factory
        )
        self.db = kwargs.pop("db", None) or _FakeDb()
        self.run_store = kwargs.pop("run_store", None) or _FakeRunStore()
        settings = kwargs.pop("settings", None) or _Settings()
        return RuntimeHost(
            settings=settings,
            db=self.db,
            run_store=self.run_store,
            scheduler=_FakeScheduler(),
            cancel_registry=_FakeCancelRegistry(),
            loader_factory=self.loader_factory,
            generation_factory=self.generation_factory,
            **kwargs,
        )


class TestBackendHotupdateHost(_HostFixture):
    async def test_cancelled_validation_waits_for_worker_before_releasing_candidate(self) -> None:
        from contextlib import suppress

        host = self.make_host()
        entered = threading.Event()
        release = threading.Event()
        task: asyncio.Task[dict[str, Any]] | None = None

        def blocking_validate(*_args: Any) -> None:
            entered.set()
            if not release.wait(timeout=10):
                raise AssertionError("validation worker was not released")

        try:
            await host.start(self.snapshots["gen0"], release_id="gen0")
            with patch("backend.hotupdate.host.validate_protected_files", side_effect=blocking_validate):
                task = asyncio.create_task(
                    host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
                )
                self.assertTrue(await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), timeout=3))
                candidate = self.generation_factory.bundles["gen_1"]
                candidate_root = str(self.snapshots["gen1"].resolve())

                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done(), "hot_update returned while its validation thread was still running")
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done(), "a repeated cancellation bypassed the validation thread join")
                self.assertFalse(candidate.closed)
                self.assertEqual(host.status()["snapshotRefs"].get(candidate_root), 1)

                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertTrue(candidate.closed)
                self.assertNotIn(candidate_root, host.status()["snapshotRefs"])
        finally:
            release.set()
            if task is not None and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
            await host.close()

    async def test_hot_update_switches_current_generation(self) -> None:
        host = self.make_host()
        await host.start(self.snapshots["gen0"], release_id="gen0")
        self.assertEqual(host.current.generation_id, "gen_0")
        self.assertRegex(host.current.generation_id, _IDENTIFIER)
        result = await host.hot_update(
            self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha"
        )
        self.assertEqual(host.current.generation_id, "gen_1")
        self.assertRegex(host.current.generation_id, _IDENTIFIER)
        self.assertEqual(host.status()["current"]["generationId"], "gen_1")
        self.assertEqual(result["current"]["generationId"], "gen_1")
        await host.close()
        self.assertCountEqual(self.loader_factory.unloaded, ["gen_0", "gen_1"])

    async def test_failed_validation_keeps_current_generation(self) -> None:
        host = self.make_host()
        await host.start(self.snapshots["gen0"], release_id="gen0")
        _write(self.snapshots["gen1"] / "backend/core/errors.py", "changed")
        _refresh_manifest(self.snapshots["gen1"])
        with self.assertRaises(HotUpdateError) as ctx:
            await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_PROTECTED_FILE_CHANGED")
        self.assertEqual(host.current.generation_id, "gen_0")
        self.assertTrue(self.generation_factory.bundles["gen_1"].closed)
        self.assertIn("gen_1", self.loader_factory.unloaded)
        await host.close()

    async def test_package_lock_change_does_not_block_hot_update(self) -> None:
        host = self.make_host()
        await host.start(self.snapshots["gen0"], release_id="gen0")
        _write(self.snapshots["gen0"] / "package-lock.json", "old-lock")
        _write(self.snapshots["gen1"] / "package-lock.json", "new-lock")
        _refresh_manifest(self.snapshots["gen0"])
        _refresh_manifest(self.snapshots["gen1"])
        result = await host.hot_update(
            self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha"
        )
        self.assertEqual(result["current"]["generationId"], "gen_1")
        await host.close()

    async def test_package_lock_removal_does_not_block_hot_update(self) -> None:
        host = self.make_host()
        await host.start(self.snapshots["gen0"], release_id="gen0")
        _write(self.snapshots["gen0"] / "package-lock.json", "old-lock")
        _refresh_manifest(self.snapshots["gen0"])
        _refresh_manifest(self.snapshots["gen1"])
        result = await host.hot_update(
            self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha"
        )
        self.assertEqual(result["current"]["generationId"], "gen_1")
        await host.close()

    async def test_package_json_change_blocks_hot_update(self) -> None:
        host = self.make_host()
        await host.start(self.snapshots["gen0"], release_id="gen0")
        _write(self.snapshots["gen1"] / "package.json", "changed")
        _refresh_manifest(self.snapshots["gen1"])
        with self.assertRaises(HotUpdateError) as ctx:
            await host.hot_update(
                self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha"
            )
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_DEPENDENCY_CHANGED")
        self.assertEqual(host.current.generation_id, "gen_0")
        await host.close()

    async def test_requirements_change_blocks_hot_update(self) -> None:
        host = self.make_host()
        await host.start(self.snapshots["gen0"], release_id="gen0")
        _write(self.snapshots["gen1"] / "backend/requirements.txt", "changed")
        _refresh_manifest(self.snapshots["gen1"])
        with self.assertRaises(HotUpdateError) as ctx:
            await host.hot_update(
                self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha"
            )
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_DEPENDENCY_CHANGED")
        self.assertEqual(host.current.generation_id, "gen_0")
        await host.close()

    async def test_health_check_failure_keeps_current_generation(self) -> None:
        host = self.make_host()
        await host.start(self.snapshots["gen0"], release_id="gen0")
        self.generation_factory.health_status = 500
        with self.assertRaises(HotUpdateError) as ctx:
            await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_HEALTH_CHECK_FAILED")
        self.assertIn("admin_app", ctx.exception.message)
        self.assertEqual(host.current.generation_id, "gen_0")
        self.assertTrue(self.generation_factory.bundles["gen_1"].closed)
        await host.close()

    async def test_public_health_check_failure_keeps_current_generation(self) -> None:
        host = self.make_host()
        await host.start(self.snapshots["gen0"], release_id="gen0")
        self.generation_factory.public_health_status = 500
        with self.assertRaises(HotUpdateError) as ctx:
            await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_HEALTH_CHECK_FAILED")
        self.assertIn("public_app", ctx.exception.message)
        self.assertEqual(host.current.generation_id, "gen_0")
        await host.close()

    async def test_start_health_failure_closes_generation(self) -> None:
        factory = _FakeGenerationFactory()
        factory.health_status = 500
        host = self.make_host(generation_factory=factory)
        with self.assertRaises(HotUpdateError) as ctx:
            await host.start(self.snapshots["gen0"], release_id="gen0")
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_HEALTH_CHECK_FAILED")
        self.assertTrue(factory.bundles["gen_0"].closed)
        self.assertIn("gen_0", self.loader_factory.unloaded)
        self.assertEqual(host.status()["snapshotRefs"], {})

    async def test_rollback_restores_previous_generation(self) -> None:
        host = self.make_host()
        await host.start(self.snapshots["gen0"], release_id="gen0")
        await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
        result = await host.rollback("gen_0")
        self.assertEqual(host.current.generation_id, "gen_0")
        self.assertEqual(result["current"]["generationId"], "gen_0")
        self.assertEqual(result["retainedGenerations"][0]["generationId"], "gen_1")
        await host.close()

    async def test_status_reports_active_requests_and_retained_generations(self) -> None:
        host = self.make_host()
        await host.start(self.snapshots["gen0"], release_id="gen0")
        await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
        host.current.active_requests = 2
        host.current.active_workers = 1
        status = host.status()
        self.assertEqual(status["current"]["activeRequests"], 2)
        self.assertEqual(status["current"]["activeWorkers"], 1)
        self.assertEqual(len(status["retainedGenerations"]), 1)
        self.assertEqual(status["retainedGenerations"][0]["generationId"], "gen_0")
        await host.close()

    async def test_snapshot_is_retained_while_generation_is_alive(self) -> None:
        host = self.make_host()
        await host.start(self.snapshots["gen0"], release_id="gen0")
        await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
        self.assertTrue(self.snapshots["gen0"].exists())
        self.assertTrue(self.snapshots["gen1"].exists())
        self.assertEqual(host.status()["snapshotRefs"][str(self.snapshots["gen0"])], 1)
        self.assertEqual(host.status()["snapshotRefs"][str(self.snapshots["gen1"])], 1)
        self.assertEqual(
            host.status()["retainedGenerations"][0]["snapshotRoot"], str(self.snapshots["gen0"])
        )
        await host.close()
        self.assertTrue(self.snapshots["gen0"].exists())
        self.assertEqual(host.status()["snapshotRefs"], {})

    async def test_worker_loop_claims_once_and_tracks_generation(self) -> None:
        seen: list[tuple[int, str]] = []
        entered = asyncio.Event()
        release = asyncio.Event()

        class _Executor:
            def __init__(self, generation_id: str) -> None:
                self.generation_id = generation_id

            async def execute_claimed(self, claimed: Any) -> None:
                seen.append((int(claimed.run_id), self.generation_id))
                if self.generation_id == "gen_0":
                    entered.set()
                    await release.wait()

        factory = _FakeGenerationFactory()
        factory.executor_factory = lambda generation_id, _release_id: _Executor(generation_id)
        run_store = _FakeRunStore([types.SimpleNamespace(run_id="1")])
        host = self.make_host(run_store=run_store, generation_factory=factory)
        await host.start(self.snapshots["gen0"], release_id="gen0")
        await asyncio.wait_for(entered.wait(), timeout=2)
        self.assertEqual(host.current.active_workers, 1)
        await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
        run_store.runs.append(types.SimpleNamespace(run_id="2"))
        release.set()
        for _ in range(200):
            if len(seen) == 2:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(seen, [(1, "gen_0"), (2, "gen_1")])
        self.assertEqual(host.status()["retainedGenerations"][0]["activeWorkers"], 0)
        await host.close()

    async def test_worker_claims_concurrently_and_binds_generation_at_claim(self) -> None:
        seen: list[tuple[str, str]] = []
        entered = asyncio.Event()
        release = asyncio.Event()
        second_started = asyncio.Event()

        class _Executor:
            def __init__(self, generation_id: str) -> None:
                self.generation_id = generation_id

            async def execute_claimed(self, claimed: Any) -> None:
                seen.append((claimed.run_id, self.generation_id))
                if self.generation_id == "gen_0":
                    entered.set()
                    await release.wait()
                else:
                    second_started.set()

        factory = _FakeGenerationFactory()
        factory.executor_factory = lambda generation_id, _release_id: _Executor(generation_id)
        run_store = _FakeRunStore([types.SimpleNamespace(run_id="1")])
        host = self.make_host(run_store=run_store, generation_factory=factory)
        await host.start(self.snapshots["gen0"], release_id="gen0")
        await asyncio.wait_for(entered.wait(), 2)
        self.assertEqual(host.current.active_workers, 1)
        await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
        run_store.runs.append(types.SimpleNamespace(run_id="2"))
        # Run 2 starts in gen_1 while run 1 is still executing in gen_0.
        await asyncio.wait_for(second_started.wait(), 2)
        self.assertEqual(seen, [("1", "gen_0"), ("2", "gen_1")])
        self.assertEqual(host.current.active_workers, 0)
        self.assertEqual(host.status()["retainedGenerations"][0]["activeWorkers"], 1)
        release.set()
        for _ in range(200):
            if host.status()["retainedGenerations"][0]["activeWorkers"] == 0:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(host.status()["retainedGenerations"][0]["activeWorkers"], 0)
        await host.close()

    async def test_worker_loop_logs_executor_failure(self) -> None:
        class _FailingExecutor:
            async def execute_claimed(self, _claimed: Any) -> None:
                raise RuntimeError("boom")

        factory = _FakeGenerationFactory()
        factory.executor_factory = lambda _generation_id, _release_id: _FailingExecutor()
        run_store = _FakeRunStore([types.SimpleNamespace(run_id="7")])
        host = self.make_host(run_store=run_store, generation_factory=factory)
        with self.assertLogs("backend.hotupdate.host", level="ERROR") as logs:
            await host.start(self.snapshots["gen0"], release_id="gen0")
            for _ in range(200):
                if run_store.claims > 0:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            await host.close()
        self.assertTrue(any("generation=gen_0" in line and "run=7" in line for line in logs.output))

    async def test_build_context_uses_host_owned_config(self) -> None:
        settings = BackendSettings(
            source_root=ROOT,
            data_dir=self.root / "data",
            release_id="host",
        )
        packages = self.root / "packages"
        assets = self.root / "assets"
        packages.mkdir()
        assets.mkdir()
        proxy = object()

        def build(context: Any) -> dict[str, Any]:
            return {
                "admin_app": _make_app(public=False),
                "public_app": _make_app(public=True),
                "executor": types.SimpleNamespace(execute_claimed=_noop_execute),
                "close": lambda: None,
            }

        loader = _FakeLoaderFactory(build_generation=build)
        host = self.make_host(
            settings=settings,
            loader_factory=loader,
            generation_factory=None,
            packages_root=packages,
            assets_root=assets,
            static_proxy=proxy,
            frontend_ready=True,
            secure_cookies=True,
            trusted_origin="https://example.test",
        )
        await host.start(self.snapshots["gen0"], release_id="gen-a")
        self.assertEqual(len(loader.contexts), 1)
        context = loader.contexts[0]
        self.assertIs(context.settings, settings)
        self.assertEqual(context.generation_settings.release_id, "gen-a")
        self.assertEqual(context.data_dir, settings.data_dir)
        self.assertEqual(context.snapshot_root, self.snapshots["gen0"].resolve())
        self.assertEqual(context.packages_root, context.snapshot_root / "scene-packages")
        self.assertNotEqual(context.packages_root.resolve(), packages.resolve())
        self.assertIs(context.assets_root, assets)
        self.assertIs(context.static_proxy, proxy)
        self.assertTrue(context.frontend_ready)
        self.assertTrue(context.secure_cookies)
        self.assertEqual(context.trusted_origin, "https://example.test")
        await host.close()
        self.assertEqual(loader.unloaded, ["gen_0"])

    async def test_provenance_required_rejects_dev_snapshot(self) -> None:
        factory = _FakeGenerationFactory()
        host = self.make_host(
            generation_factory=factory,
            require_main_provenance=True,
            deploy_main_sha="gen0-sha",
        )
        with self.assertRaises(HotUpdateError) as ctx:
            await host.start(self.snapshots["gen0"], release_id="gen0")
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_PROVENANCE_REQUIRED")
        self.assertEqual(factory.calls, [])

    async def test_provenance_main_matching_deploy_sha_is_allowed(self) -> None:
        snapshot = _make_snapshot(
            self.root / "main-gen",
            release_id="main-gen",
            provenance_mode="main",
            source_sha="main-sha",
        )
        host = self.make_host(
            require_main_provenance=True,
            deploy_main_sha="main-sha",
        )
        await host.start(snapshot, release_id="main-gen")
        self.assertEqual(host.current.generation_id, "gen_0")
        await host.close()

    async def test_provenance_mismatched_deploy_sha_is_rejected(self) -> None:
        snapshot = _make_snapshot(
            self.root / "main-gen-2",
            release_id="main-gen-2",
            provenance_mode="main",
            source_sha="main-sha",
        )
        host = self.make_host(
            settings=_Settings(source_root=self.root),
            require_main_provenance=True,
            deploy_main_sha="other-sha",
        )
        with self.assertRaises(HotUpdateError) as ctx:
            await host.start(snapshot, release_id="main-gen-2")
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_PROVENANCE_REQUIRED")

    @unittest.skipUnless(shutil.which("git"), "requires local Git archives")
    async def test_version_only_git_candidate_still_requires_the_launch_pin(self) -> None:
        repo, updates = self.root / "source", self.root / "approved-updates"
        repo.mkdir()
        updates.mkdir()

        def git(*args: str) -> str:
            return subprocess.check_output(
                ["git", "-c", "user.name=Test Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={self.root / 'no-hooks'}",
                 "-c", "core.autocrlf=false", *args],
                cwd=repo, text=True, stderr=subprocess.DEVNULL, timeout=20,
            ).strip()

        git("init", "--quiet", "--initial-branch=main", "--template=")
        for path in self.snapshots["gen0"].rglob("*"):
            if path.is_file() and path.name != "manifest.json":
                dest = repo / path.relative_to(self.snapshots["gen0"])
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)
        git("add", ".")
        git("commit", "-qm", "release 0.11.3")
        baseline_sha = git("rev-parse", "HEAD")
        _write(repo / "package.json", _PACKAGE_JSON.replace("0.11.3", "0.11.4"))
        git("add", "package.json")
        git("commit", "-qm", "release 0.11.4")
        candidate_sha = git("rev-parse", "HEAD")
        self.assertEqual(git("diff", "--name-only", baseline_sha, candidate_sha), "package.json")

        baseline, candidate = updates / "baseline", updates / "candidate"
        create_snapshot(repo, baseline_sha, baseline, release_id="baseline", provenance_mode="main", update_root=updates)
        create_snapshot(repo, candidate_sha, candidate, release_id="candidate", provenance_mode="main", update_root=updates)

        def host_pinned_to(sha: str) -> RuntimeHost:
            # Substitute application objects, not snapshot verification or the Git ancestry gate.
            loader = _FakeLoaderFactory(build_generation=lambda _context: {
                "admin_app": _make_app(public=False),
                "public_app": _make_app(public=True),
                "executor": types.SimpleNamespace(execute_claimed=_noop_execute),
                "close": lambda: None,
            })
            host = self.make_host(
                settings=BackendSettings(source_root=repo, data_dir=self.root / "fake-data"),
                generation_factory=None, loader_factory=loader, update_root=updates,
                require_main_provenance=True, deploy_main_sha=sha,
            )
            self.addAsyncCleanup(host.close)
            return host

        old_pin = host_pinned_to(baseline_sha)
        await old_pin.start(baseline, release_id="baseline")
        with self.assertRaises(HotUpdateError) as rejected:
            await old_pin.hot_update(candidate, release_id="candidate", expected_sha=candidate_sha)
        self.assertEqual(rejected.exception.code, "HOT_UPDATE_PROVENANCE_REQUIRED")
        self.assertEqual(old_pin.current.source_sha, baseline_sha)
        await old_pin.close()

        approved_pin = host_pinned_to(candidate_sha)
        await approved_pin.start(baseline, release_id="baseline")

        altered = updates / "altered"
        shutil.copytree(candidate, altered)
        _write(altered / "package.json", _PACKAGE_JSON.replace("0.11.3", "0.11.5"))
        _refresh_manifest(altered)
        with self.assertRaises(HotUpdateError) as unverified:
            await approved_pin.hot_update(altered, release_id="candidate", expected_sha=candidate_sha)
        self.assertEqual(unverified.exception.code, "HOT_UPDATE_PROVENANCE_REQUIRED")
        self.assertEqual(approved_pin.current.source_sha, baseline_sha)

        result = await approved_pin.hot_update(candidate, release_id="candidate", expected_sha=candidate_sha)
        self.assertEqual(approved_pin.current.source_sha, candidate_sha)
        self.assertEqual(result["current"]["generationId"], "gen_1")

    @unittest.skipUnless(shutil.which("git"), "requires local Git archives")
    async def test_provenance_allows_forward_hot_update_to_origin_main_and_rejects_unmerged_branch(self) -> None:
        repo, updates = self.root / "source-forward", self.root / "forward-updates"
        repo.mkdir()
        updates.mkdir()

        def git(*args: str) -> str:
            return subprocess.check_output(
                ["git", "-c", "user.name=Test Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={self.root / 'no-hooks'}",
                 "-c", "core.autocrlf=false", *args],
                cwd=repo, text=True, stderr=subprocess.DEVNULL, timeout=20,
            ).strip()

        git("init", "--quiet", "--initial-branch=main", "--template=")
        for path in self.snapshots["gen0"].rglob("*"):
            if path.is_file() and path.name != "manifest.json":
                dest = repo / path.relative_to(self.snapshots["gen0"])
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)
        git("add", ".")
        git("commit", "-qm", "release 0.11.3")
        baseline_sha = git("rev-parse", "HEAD")

        # Create a newer commit on main and advance refs/remotes/origin/main to it.
        _write(repo / "package.json", _PACKAGE_JSON.replace("0.11.3", "0.11.4"))
        git("add", "package.json")
        git("commit", "-qm", "release 0.11.4")
        next_main_sha = git("rev-parse", "HEAD")
        git("update-ref", "refs/remotes/origin/main", next_main_sha)

        # Create an unmerged branch commit NOT reachable from refs/remotes/origin/main.
        git("checkout", "-qb", "feature/unmerged", baseline_sha)
        _write(repo / "package.json", _PACKAGE_JSON.replace("0.11.3", "0.11.9"))
        git("add", "package.json")
        git("commit", "-qm", "unmerged feature")
        unmerged_sha = git("rev-parse", "HEAD")
        git("checkout", "-q", "main")

        baseline = updates / "baseline"
        next_main = updates / "next-main"
        unmerged = updates / "unmerged"
        create_snapshot(repo, baseline_sha, baseline, release_id="baseline", provenance_mode="main", update_root=updates)
        create_snapshot(repo, next_main_sha, next_main, release_id="next-main", provenance_mode="main", update_root=updates)
        create_snapshot(repo, unmerged_sha, unmerged, release_id="unmerged", provenance_mode="main", update_root=updates)

        loader = _FakeLoaderFactory(build_generation=lambda _context: {
            "admin_app": _make_app(public=False),
            "public_app": _make_app(public=True),
            "executor": types.SimpleNamespace(execute_claimed=_noop_execute),
            "close": lambda: None,
        })
        host = self.make_host(
            settings=BackendSettings(source_root=repo, data_dir=self.root / "fake-data-forward"),
            generation_factory=None, loader_factory=loader, update_root=updates,
            require_main_provenance=True, deploy_main_sha=baseline_sha,
        )
        self.addAsyncCleanup(host.close)
        await host.start(baseline, release_id="baseline")

        # Unmerged branch commit is still rejected.
        with self.assertRaises(HotUpdateError) as rejected:
            await host.hot_update(unmerged, release_id="unmerged", expected_sha=unmerged_sha)
        self.assertEqual(rejected.exception.code, "HOT_UPDATE_PROVENANCE_REQUIRED")
        self.assertEqual(host.current.source_sha, baseline_sha)

        # Forward hot-update to a newer commit on refs/remotes/origin/main succeeds without restart.
        result = await host.hot_update(next_main, release_id="next-main", expected_sha=next_main_sha)
        self.assertEqual(host.current.source_sha, next_main_sha)
        self.assertEqual(result["current"]["generationId"], "gen_1")

    async def test_snapshot_outside_update_root_is_rejected(self) -> None:
        updates = self.root / "updates"
        updates.mkdir()
        host = self.make_host(update_root=updates)
        with self.assertRaises(HotUpdateError) as ctx:
            await host.start(self.snapshots["gen0"], release_id="gen0")
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_SNAPSHOT_OUTSIDE_ROOT")

    async def test_snapshot_inside_update_root_is_allowed(self) -> None:
        updates = self.root / "updates"
        updates.mkdir()
        snapshot = _make_snapshot(updates / "gen0", release_id="gen0")
        host = self.make_host(update_root=updates)
        await host.start(snapshot, release_id="gen0")
        self.assertEqual(host.current.generation_id, "gen_0")
        await host.close()

    async def test_migration_ahead_of_db_is_rejected(self) -> None:
        host = self.make_host(db=_MigrationDb(version=0))
        await host.start(self.snapshots["gen0"], release_id="gen0")
        with self.assertRaises(HotUpdateError) as ctx:
            await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_MIGRATION_REQUIRED")
        self.assertEqual(host.current.generation_id, "gen_0")
        self.assertTrue(self.generation_factory.bundles["gen_1"].closed)
        await host.close()

    async def test_migration_at_db_head_is_allowed(self) -> None:
        host = self.make_host(db=_MigrationDb(version=1))
        await host.start(self.snapshots["gen0"], release_id="gen0")
        await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
        self.assertEqual(host.current.generation_id, "gen_1")
        await host.close()

    async def test_schema_version_read_failure_is_structured_and_recorded(self) -> None:
        host = self.make_host(db=_SchemaFailureDb())
        await host.start(self.snapshots["gen0"], release_id="gen0")
        with self.assertRaises(HotUpdateError) as ctx:
            await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
        self.assertEqual(ctx.exception.code, "HOT_UPDATE_VALIDATION_FAILED")
        self.assertEqual(ctx.exception.stage, "validation")
        self.assertIn("could not read database schema version", ctx.exception.message)
        self.assertIn("connection lost", ctx.exception.message)
        self.assertLessEqual(len(ctx.exception.message), 256)
        self.assertEqual(host.current.generation_id, "gen_0")
        self.assertTrue(self.generation_factory.bundles["gen_1"].closed)
        last_validation = host.status()["lastValidation"]
        assert last_validation is not None
        self.assertIs(last_validation["ok"], False)
        self.assertEqual(last_validation["code"], "HOT_UPDATE_VALIDATION_FAILED")
        self.assertEqual(last_validation["stage"], "validation")
        await host.close()


class TestHostConcurrencyBootstrap(_HostFixture):
    """The shared scheduler's saved step caps are applied once at host startup.

    In hot-update mode GenerationRouter short-circuits ASGI lifespan, so the
    create_app bootstrap never runs; host.start() must own this, before workers.
    """

    async def test_start_applies_saved_caps_to_shared_scheduler(self) -> None:
        configured: list[tuple[int, int]] = []

        class _SpyScheduler:
            def configure(self, *, gpu_limit: int | None = None, general_limit: int | None = None, **_: Any) -> None:
                configured.append((int(gpu_limit or 0), int(general_limit or 0)))

        import backend.domains.settings.system_service as sysmod

        bootstraps: list[Any] = []

        async def spy(scheduler: Any, repo: Any) -> None:
            bootstraps.append(scheduler)
            scheduler.configure(gpu_limit=1, general_limit=4)

        host = self.make_host()
        host.scheduler = _SpyScheduler()
        with patch.object(sysmod, "apply_saved_step_limits", spy):
            await host.start(self.snapshots["gen0"], release_id="gen0")
            self.assertEqual(len(bootstraps), 1, "bootstrap runs once at host start")
            self.assertIs(bootstraps[0], host.scheduler, "bootstrap targets the shared scheduler")
            self.assertEqual(configured, [(1, 4)], configured)
            # Switching generations must not re-bootstrap the shared scheduler.
            await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
            self.assertEqual(len(bootstraps), 1, "generation switch must not re-bootstrap")
            self.assertEqual(configured, [(1, 4)], configured)
        await host.close()

    async def test_start_survives_settings_read_failure(self) -> None:
        import backend.domains.settings.system_service as sysmod

        async def boom(_scheduler: Any, _repo: Any) -> None:
            raise RuntimeError("settings unavailable")

        host = self.make_host()
        with patch.object(sysmod, "apply_saved_step_limits", boom):
            await host.start(self.snapshots["gen0"], release_id="gen0")
        self.assertEqual(host.current.generation_id, "gen_0")
        await host.close()
    def test_contracts_normalize_starlette_path_converters(self) -> None:
        from backend.hotupdate.contracts import _validate_existing_operations, _validate_public_surface

        doc = {
            "paths": {
                "/api/v1/code-packages/{package_id}/admin-ui/{asset_path}": {
                    "get": {"operationId": "get_code_package_admin_ui_asset", "responses": {"200": {"description": "ok"}}},
                },
            },
            "x-zane-operations": [
                {
                    "opId": "get_code_package_admin_ui_asset",
                    "method": "GET",
                    "path": "/api/v1/code-packages/{package_id}/admin-ui/{asset_path:path}",
                    "access": "admin",
                },
            ],
            "components": {"schemas": {}},
        }
        # Matching Starlette :path metadata against OpenAPI stripped path must pass.
        _validate_existing_operations(doc, doc)

        # Public surface guard must also catch leaked admin routes that use :path converters.
        leaked_candidate = types.SimpleNamespace(
            public_app=types.SimpleNamespace(
                state=types.SimpleNamespace(
                    registry=types.SimpleNamespace(
                        operations=[
                            types.SimpleNamespace(
                                op_id="get_code_package_admin_ui_asset",
                                method="GET",
                                path="/api/v1/code-packages/{package_id}/admin-ui/{asset_path:path}",
                                access="admin",
                            )
                        ]
                    )
                )
            )
        )
        with self.assertRaises(HotUpdateError) as leaked:
            _validate_public_surface(leaked_candidate, {"paths": doc["paths"], "x-zane-operations": []})
        self.assertEqual(leaked.exception.code, "HOT_UPDATE_CONTRACT_CHANGED")



if __name__ == "__main__":
    unittest.main()
