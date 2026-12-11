"""Tests for RuntimeHost generation switching, validation, status, rollback, and worker loop."""
from __future__ import annotations

import asyncio
from typing import Any
import hashlib
import json
from pathlib import Path
import tempfile
import types
import unittest

from fastapi import FastAPI

from backend.contracts.openapi import export_openapi
from backend.contracts.registry import OperationRegistry
from backend.hotupdate.host import GenerationBundle, RuntimeHost
from backend.hotupdate.snapshot import HotUpdateError


def _app(body: str) -> FastAPI:
    """A minimal ASGI app answering the health and OpenAPI checks."""
    app = FastAPI(openapi_url=None)
    registry = OperationRegistry()
    app.state.registry = registry
    app.state.public_user_only = False

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "generation": body}

    @app.get("/api/v1/openapi.json", include_in_schema=False)
    async def openapi() -> Any:
        return export_openapi(app, registry, audience="admin")

    return app


def _bundle(generation_id: str, release_id: str, snapshot: Path, *, health: Any = None) -> GenerationBundle:
    app = _app(release_id)
    if health is not None:
        app.get("/api/health")(health)
        # FastAPI keeps both handlers; the last registered route wins for the path.
    return GenerationBundle(
        generation_id=generation_id,
        release_id=release_id,
        source_sha=f"{snapshot.name}-sha",
        snapshot_root=snapshot,
        admin_app=app,
        public_app=app,
        executor=types.SimpleNamespace(execute_claimed=lambda claimed: None),
    )


class _FakeLoaderFactory:
    def __init__(self) -> None:
        self.snapshots: list[Path] = []
        self.unloaded: list[str] = []

    def __call__(self, snapshot: Path, generation_id: str) -> Any:
        self.snapshots.append(snapshot)
        factory = self

        class _Loader:
            def load_build_module(self) -> Any:
                return types.SimpleNamespace(build=lambda context: None)

            def unload(self) -> None:
                factory.unloaded.append(generation_id)

        return _Loader()


class _FakeGenerationFactory:
    def __init__(self, *, fail_release: str | None = None, unhealthy_release: str | None = None) -> None:
        self.calls: list[tuple[Path, str, str]] = []
        self.bundles: dict[str, GenerationBundle] = {}
        self.fail_release = fail_release
        self.unhealthy_release = unhealthy_release
        self.executor_hook: Any = None

    def __call__(self, snapshot: Path, *, generation_id: str, release_id: str, source_sha: str) -> GenerationBundle:
        self.calls.append((snapshot, generation_id, release_id))
        if release_id == self.fail_release:
            raise RuntimeError("build failed")

        async def unhealthy() -> None:
            raise RuntimeError("unhealthy")

        bundle = _bundle(
            generation_id, release_id, snapshot,
            health=unhealthy if release_id == self.unhealthy_release else None,
        )
        if self.executor_hook is not None:
            bundle.executor = self.executor_hook(bundle)
        self.bundles[generation_id] = bundle
        return bundle


class _FakeDb:
    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class _FakeRunStore:
    def __init__(self, runs: list[dict[str, Any]] | None = None) -> None:
        self.runs = list(runs or [])
        self.claims = 0
        self.recoveries = 0

    async def claim_next(self, project_key: str, claim_token: Any, lease_seconds: int) -> dict[str, Any] | None:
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
    pass


class _HostFixture(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.snapshots: dict[str, Path] = {}
        for name in ("gen0", "gen1", "gen2"):
            path = self.root / name
            path.mkdir()
            (path / "backend").mkdir()
            for relative in (
                "backend/core/db.py", "backend/core/config.py", "backend/core/errors.py",
                "backend/engine/queue.py", "backend/engine/scheduler.py",
                "backend/engine/contracts.py", "backend/domains/credits/units.py",
                "backend/requirements.txt", "package-lock.json",
            ):
                target = path / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("same", encoding="utf-8")
            migrations = path / "backend" / "migrations"
            migrations.mkdir()
            (migrations / "0001_initial.sql").write_text("SELECT 1", encoding="utf-8")
            files = {
                item.relative_to(path).as_posix(): hashlib.sha256(item.read_bytes()).hexdigest()
                for item in sorted(path.rglob("*"))
                if item.is_file()
            }
            (path / "manifest.json").write_text(json.dumps({
                "sourceSha": f"{name}-sha",
                "releaseId": name,
                "provenanceMode": "dev",
                "files": files,
            }, sort_keys=True), encoding="utf-8")
            self.snapshots[name] = path

    def make_host(self, **kwargs: Any) -> RuntimeHost:
        self.loader_factory = kwargs.pop("loader_factory", None) or _FakeLoaderFactory()
        self.generation_factory = kwargs.pop("generation_factory", None) or _FakeGenerationFactory()
        self.db = kwargs.pop("db", None) or _FakeDb()
        self.run_store = kwargs.pop("run_store", None) or _FakeRunStore()
        return RuntimeHost(
            settings=_Settings(),
            db=self.db,
            run_store=self.run_store,
            scheduler=_FakeScheduler(),
            cancel_registry=_FakeCancelRegistry(),
            loader_factory=self.loader_factory,
            generation_factory=self.generation_factory,
            **kwargs,
        )


class TestBackendHotupdateHost(_HostFixture):
    async def test_hot_update_switches_current_generation(self) -> None:
        host = self.make_host()
        await host.start(self.snapshots["gen0"], release_id="gen0")
        self.assertEqual(host.current.generation_id, "gen-0")
        result = await host.hot_update(
            self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha"
        )
        self.assertEqual(host.current.generation_id, "gen-1")
        self.assertEqual(host.status()["current"]["generationId"], "gen-1")
        self.assertEqual(result["current"]["generationId"], "gen-1")
        await host.close()

    async def test_failed_validation_keeps_current_generation(self) -> None:
        factory = _FakeGenerationFactory(fail_release="bad")
        host = self.make_host(generation_factory=factory)
        await host.start(self.snapshots["gen0"], release_id="gen0")
        with self.assertRaises(RuntimeError):
            await host.hot_update(self.snapshots["gen1"], release_id="bad", expected_sha="gen1-sha")
        self.assertEqual(host.current.generation_id, "gen-0")
        await host.close()

    async def test_health_check_failure_keeps_current_generation(self) -> None:
        factory = _FakeGenerationFactory(unhealthy_release="gen1")
        host = self.make_host(generation_factory=factory)
        await host.start(self.snapshots["gen0"], release_id="gen0")
        with self.assertRaises(Exception) as ctx:
            await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
        self.assertIn("health", str(ctx.exception).lower() + ctx.exception.code.lower())
        self.assertEqual(host.current.generation_id, "gen-0")
        self.assertTrue(factory.bundles["gen-1"].closed)
        await host.close()

    async def test_rollback_restores_previous_generation(self) -> None:
        host = self.make_host()
        await host.start(self.snapshots["gen0"], release_id="gen0")
        await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
        result = await host.rollback("gen-0")
        self.assertEqual(host.current.generation_id, "gen-0")
        self.assertEqual(result["current"]["generationId"], "gen-0")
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
        self.assertEqual(status["retainedGenerations"][0]["generationId"], "gen-0")
        await host.close()

    async def test_snapshot_is_retained_while_generation_is_alive(self) -> None:
        host = self.make_host()
        await host.start(self.snapshots["gen0"], release_id="gen0")
        await host.hot_update(self.snapshots["gen1"], release_id="gen1", expected_sha="gen1-sha")
        self.assertTrue(self.snapshots["gen0"].exists())
        self.assertTrue(self.snapshots["gen1"].exists())
        self.assertEqual(
            host.status()["retainedGenerations"][0]["snapshotRoot"], str(self.snapshots["gen0"])
        )
        await host.close()
        self.assertTrue(self.snapshots["gen0"].exists())

    async def test_worker_loop_claims_once_and_tracks_generation(self) -> None:
        seen: list[tuple[int, str]] = []

        class _Executor:
            def __init__(self, generation_id: str) -> None:
                self.generation_id = generation_id

            async def execute_claimed(self, claimed: dict[str, Any]) -> None:
                seen.append((int(claimed["id"]), self.generation_id))

        factory = _FakeGenerationFactory()
        factory.executor_hook = lambda bundle: _Executor(bundle.generation_id)
        run_store = _FakeRunStore([{"id": "1"}])
        host = self.make_host(run_store=run_store, generation_factory=factory)
        await host.start(self.snapshots["gen0"], release_id="gen0")
        for _ in range(100):
            if seen:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(seen, [(1, "gen-0")])
        self.assertGreaterEqual(run_store.claims, 1)
        self.assertEqual(host.current.active_workers, 0)
        await host.close()


if __name__ == "__main__":
    unittest.main()
