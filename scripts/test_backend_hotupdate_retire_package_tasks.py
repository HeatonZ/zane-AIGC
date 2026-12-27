"""Tests for hot-update retirement waiting on in-flight package runs."""
from __future__ import annotations

import asyncio
import json
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi import FastAPI
from pydantic import BaseModel

from backend.contracts.openapi import export_openapi
from backend.contracts.registry import OperationRegistry
from backend.core.config import BackendSettings
from backend.core.security import Principal
from backend.domains.packages.models import StartPackageRunRequest
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.service import CodePackageService
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler
from backend.hotupdate.cancel import CancelRegistry
from backend.hotupdate.host import GenerationBundle, RuntimeHost
from backend.hotupdate.policy import PROTECTED_BACKEND_FILES
from backend.hotupdate.snapshot import create_snapshot
from backend.js_worker.client import JsWorkerError

_PACKAGE_JSON = '{"name":"fixture","private":true,"version":"0.15.37"}'
_ADMIN = Principal(user_id="u1", username="admin", role="admin", enabled=True)


def _write(path: Path, content: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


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


def _make_fixture_repo(repo: Path, marker: str, pkg_version: str) -> str:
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


async def _noop_execute(_claimed: Any) -> None:
    return None


class _BlockingWorker:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.invocations = 0
        self.fail_with: BaseException | None = None
        self.check_marker = True
        self.observed_marker: str | None = None
        self.entry_path: Path | None = None
        self.wait_on_cancel = False
        self.cleaning = asyncio.Event()
        self.cleanup_release = asyncio.Event()

    def _read_marker(self) -> None:
        if self.check_marker:
            assert self.entry_path is not None
            marker = self.entry_path.parent.parent / "marker.txt"
            self.observed_marker = marker.read_text(encoding="utf-8")

    async def invoke(self, _method: str, payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        self.invocations += 1
        self.entry_path = Path(str(payload.get("entryPath") or ""))
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cleaning.set()
            if self.wait_on_cancel:
                await self.cleanup_release.wait()
                self._read_marker()
            raise
        self._read_marker()
        if self.fail_with is not None:
            raise self.fail_with
        return {"result": {"ok": True}}


def _dummy_tela_manager() -> Any:
    async def _stop() -> None:
        return None

    return types.SimpleNamespace(stop=_stop)


class _RecordingLoaderFactory:
    def __init__(self, workers: dict[str, _BlockingWorker], repo: MemoryPackageRepo) -> None:
        self.workers = workers
        self.repo = repo
        self.contexts: list[Any] = []
        self.services: dict[str, CodePackageService] = {}
        self.closed: list[str] = []
        self.unloaded: list[str] = []

    def __call__(self, snapshot: Path, generation_id: str) -> Any:
        outer = self

        class _Loader:
            def load_build_module(self) -> Any:
                class _BuildModule:
                    def build_generation(self, context: Any) -> dict[str, Any]:
                        outer.contexts.append(context)
                        generation = str(context.generation_id)
                        svc = CodePackageService(
                            outer.repo,
                            packages_root=context.packages_root,
                            js_worker=outer.workers[generation],
                            generation_id=generation,
                        )
                        outer.services[generation] = svc
                        return {
                            "admin_app": _make_app(public=False),
                            "public_app": _make_app(public=True),
                            "executor": types.SimpleNamespace(execute_claimed=_noop_execute),
                            "services": {"package_service": svc},
                            "close": lambda: outer.closed.append(generation),
                        }

                return _BuildModule()

            def unload(self) -> None:
                outer.unloaded.append(generation_id)

        return _Loader()


async def _wait_until(predicate: Any, *, timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not met before timeout")


class HotupdateRetirePackageRunsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._fixture_tmp = tempfile.TemporaryDirectory()
        cls._fixture_root = Path(cls._fixture_tmp.name)
        cls._fixture_repo = cls._fixture_root / "main-checkout"
        cls._fixture_sha_a = _make_fixture_repo(cls._fixture_repo, "GEN_A", "0.1.0")
        cls._fixture_sha_b = _make_fixture_repo(cls._fixture_repo, "GEN_B", "0.2.0")
        cls._fixture_updates = cls._fixture_root / "updates"
        cls._fixture_updates.mkdir()
        cls._fixture_snap_a = cls._fixture_updates / "gen-a"
        cls._fixture_snap_b = cls._fixture_updates / "gen-b"
        create_snapshot(
            cls._fixture_repo, cls._fixture_sha_a, cls._fixture_snap_a,
            release_id="gen-a", provenance_mode="main", update_root=cls._fixture_updates,
        )
        create_snapshot(
            cls._fixture_repo, cls._fixture_sha_b, cls._fixture_snap_b,
            release_id="gen-b", provenance_mode="main", update_root=cls._fixture_updates,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._fixture_tmp.cleanup()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = self._fixture_repo
        self.sha_a = self._fixture_sha_a
        self.sha_b = self._fixture_sha_b
        self.updates = self._fixture_updates
        self.snap_a = self._fixture_snap_a
        self.snap_b = self._fixture_snap_b
        self.settings = BackendSettings(
            source_root=self.repo,
            data_dir=self.root / "data",
            release_id="host",
        )
        self.workers = {"gen_0": _BlockingWorker(), "gen_1": _BlockingWorker()}
        self.pkg_repo = MemoryPackageRepo()
        self.loader = _RecordingLoaderFactory(self.workers, self.pkg_repo)
        self.hosts: list[RuntimeHost] = []

    async def _host(self, *, retain_seconds: float = 0.05) -> RuntimeHost:
        host = RuntimeHost(
            settings=self.settings,
            db=None,
            run_store=MemoryRunStore(),
            scheduler=ResourceScheduler(),
            cancel_registry=CancelRegistry(),
            loader_factory=self.loader,
            generation_factory=None,
            update_root=self.updates,
            require_main_provenance=True,
            deploy_main_sha=self.sha_b,
            retain_seconds=retain_seconds,
            max_retained_generations=4,
            tela_serve_manager=_dummy_tela_manager(),
        )
        self.hosts.append(host)
        return host

    async def _cleanup_hosts(self) -> None:
        for worker in self.workers.values():
            worker.release.set()
            worker.cleanup_release.set()
        pending: list[asyncio.Task[Any]] = []
        for svc in self.loader.services.values():
            pending.extend(task for task in svc._active_tasks.values() if not task.done())
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), 3)
        sync_task = getattr(self, "sync_task", None)
        if sync_task is not None and not sync_task.done():
            await asyncio.wait_for(sync_task, 3)
        for svc in self.loader.services.values():
            await svc.shutdown()
        for host in self.hosts:
            await host.close()

    async def asyncTearDown(self) -> None:
        await self._cleanup_hosts()

    async def _start_host_and_run(
        self, *, async_mode: bool, run_id: str,
    ) -> tuple[RuntimeHost, CodePackageService, Path]:
        host = await self._host()
        await host.start(self.snap_a, release_id="gen-a")
        old_root = host.current.snapshot_root
        svc = self.loader.services["gen_0"]
        self.assertTrue(old_root.exists())
        if async_mode:
            response = await svc.start_run(
                "demo_pkg",
                StartPackageRunRequest(packageRunId=run_id, asyncMode=True),
                principal=_ADMIN,
                enforce_package_acl=True,
            )
            self.assertEqual(response.status, "running")
        else:
            self.sync_task = asyncio.create_task(
                svc.start_run(
                    "demo_pkg",
                    StartPackageRunRequest(packageRunId=run_id, asyncMode=False),
                    principal=_ADMIN,
                    enforce_package_acl=True,
                )
            )
        await asyncio.wait_for(self.workers["gen_0"].started.wait(), 2)
        return host, svc, old_root

    async def test_retirement_waits_for_in_flight_async_package_run(self) -> None:
        host, svc, old_root = await self._start_host_and_run(async_mode=True, run_id="pkg-async-1")

        await host.hot_update(self.snap_b, release_id="gen-b", expected_sha=self.sha_b)
        self.assertEqual(host.current.generation_id, "gen_1")
        await asyncio.sleep(0.25)

        self.assertTrue(old_root.exists(), "retired generation snapshot was removed while its package run was active")
        self.assertNotIn("gen_0", self.loader.unloaded)
        self.assertNotIn("gen_0", self.loader.closed)
        self.assertEqual(svc.in_flight_run_count(), 1)
        self.assertEqual(host.status()["current"]["activePackageRuns"], 0)
        retained = [g for g in host.status()["retainedGenerations"] if g["generationId"] == "gen_0"]
        self.assertEqual(len(retained), 1)
        self.assertEqual(retained[0]["activePackageRuns"], 1)

        self.workers["gen_0"].release.set()
        await _wait_until(
            lambda: "gen_0" in self.loader.unloaded
            and not old_root.exists()
            and svc.in_flight_run_count() == 0
            and not any(g["generationId"] == "gen_0" for g in host.status()["retainedGenerations"]),
        )
        finished = await self.pkg_repo.get_package_run("pkg-async-1")
        self.assertEqual(finished.status, "completed")

    async def test_retirement_without_package_runs_still_closes_promptly(self) -> None:
        host = await self._host(retain_seconds=0.05)
        await host.start(self.snap_a, release_id="gen-a")
        old_root = host.current.snapshot_root
        self.assertTrue(old_root.exists())

        await host.hot_update(self.snap_b, release_id="gen-b", expected_sha=self.sha_b)
        await _wait_until(
            lambda: "gen_0" in self.loader.unloaded
            and "gen_0" in self.loader.closed
            and not old_root.exists()
            and not any(g["generationId"] == "gen_0" for g in host.status()["retainedGenerations"]),
            timeout=2.0,
        )
        self.assertEqual(host.current.generation_id, "gen_1")
        self.assertTrue(host.current.snapshot_root.exists())

    async def test_new_generation_package_run_does_not_block_retired_generation(self) -> None:
        host, svc0, old_root = await self._start_host_and_run(async_mode=True, run_id="pkg-gen0")
        await host.hot_update(self.snap_b, release_id="gen-b", expected_sha=self.sha_b)
        svc1 = self.loader.services["gen_1"]
        await svc1.start_run(
            "demo_pkg",
            StartPackageRunRequest(packageRunId="pkg-gen1", asyncMode=True),
            principal=_ADMIN,
            enforce_package_acl=True,
        )
        await asyncio.wait_for(self.workers["gen_1"].started.wait(), 2)
        await asyncio.sleep(0.2)
        self.assertTrue(old_root.exists())

        self.workers["gen_0"].release.set()
        await _wait_until(
            lambda: "gen_0" in self.loader.unloaded
            and not old_root.exists()
            and svc0.in_flight_run_count() == 0,
            timeout=3.0,
        )
        self.assertEqual(svc1.in_flight_run_count(), 1)
        self.assertTrue(host.current.snapshot_root.exists())
        self.assertEqual(host.current.generation_id, "gen_1")
        self.assertNotIn("gen_1", self.loader.unloaded)

        self.workers["gen_1"].release.set()
        await _wait_until(lambda: svc1.in_flight_run_count() == 0)

    async def test_retirement_waits_for_sync_package_run(self) -> None:
        host, svc, old_root = await self._start_host_and_run(async_mode=False, run_id="pkg-sync-1")
        self.assertFalse(self.sync_task.done())

        await host.hot_update(self.snap_b, release_id="gen-b", expected_sha=self.sha_b)
        await asyncio.sleep(0.25)
        self.assertTrue(old_root.exists(), "retired generation snapshot was removed while its sync run was active")
        self.assertNotIn("gen_0", self.loader.unloaded)
        self.assertEqual(svc.in_flight_run_count(), 1)

        self.workers["gen_0"].release.set()
        result = await asyncio.wait_for(self.sync_task, 2)
        self.assertEqual(result.status, "completed")
        await _wait_until(
            lambda: "gen_0" in self.loader.unloaded
            and not old_root.exists()
            and svc.in_flight_run_count() == 0,
            timeout=3.0,
        )

    async def test_cancel_cleanup_keeps_snapshot_until_task_settles(self) -> None:
        host, svc, old_root = await self._start_host_and_run(async_mode=True, run_id="pkg-cancel")
        worker = self.workers["gen_0"]
        worker.wait_on_cancel = True
        await host.hot_update(self.snap_b, release_id="gen-b", expected_sha=self.sha_b)
        cancel = asyncio.create_task(svc.cancel_run(
            "demo_pkg", "pkg-cancel", principal=_ADMIN, owner_scope=None,
        ))
        try:
            await asyncio.wait_for(worker.cleaning.wait(), 1)
            await asyncio.sleep(0.2)
            self.assertTrue(old_root.exists(), "cancellation is not completion while worker cleanup is pending")
            self.assertNotIn("gen_0", self.loader.unloaded)
            self.assertEqual(svc.in_flight_run_count(), 1)
            worker.cleanup_release.set()
            result = await asyncio.wait_for(cancel, 2)
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.snapshot["error"]["code"], "PACKAGE_RUN_CANCELLED")
            self.assertEqual(worker.observed_marker, "GEN_A_PACKAGES\n")
            await _wait_until(lambda: not old_root.exists() and "gen_0" in self.loader.unloaded)
        finally:
            worker.cleanup_release.set()
            if not cancel.done():
                await asyncio.wait_for(cancel, 2)

    async def test_timeout_settlement_keeps_snapshot_until_finalization_finishes(self) -> None:
        host, svc, old_root = await self._start_host_and_run(async_mode=True, run_id="pkg-timeout")
        worker = self.workers["gen_0"]
        worker.fail_with = JsWorkerError("CODE_TIMEOUT", "fixture worker timed out")
        settling, release_settlement = asyncio.Event(), asyncio.Event()
        original_finalize = self.pkg_repo.finalize_package_run

        async def finalize(*args: Any, **kwargs: Any) -> Any:
            settling.set()
            await release_settlement.wait()
            return await original_finalize(*args, **kwargs)

        with patch.object(self.pkg_repo, "finalize_package_run", new=finalize):
            await host.hot_update(self.snap_b, release_id="gen-b", expected_sha=self.sha_b)
            task = svc._active_tasks["pkg-timeout"]
            worker.release.set()
            try:
                await asyncio.wait_for(settling.wait(), 1)
                await asyncio.sleep(0.2)
                self.assertTrue(old_root.exists(), "timeout is not completion while its receipt is settling")
                self.assertNotIn("gen_0", self.loader.unloaded)
                self.assertEqual(svc.in_flight_run_count(), 1)
                release_settlement.set()
                result = await asyncio.wait_for(asyncio.shield(task), 2)
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.snapshot["error"]["code"], "CODE_TIMEOUT")
                self.assertEqual(worker.observed_marker, "GEN_A_PACKAGES\n")
                await _wait_until(lambda: not old_root.exists() and "gen_0" in self.loader.unloaded)
            finally:
                release_settlement.set()

    async def test_cancelled_sync_caller_does_not_release_shielded_package_task(self) -> None:
        host, svc, old_root = await self._start_host_and_run(async_mode=False, run_id="pkg-disconnected")
        self.sync_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await self.sync_task
        worker = self.workers["gen_0"]
        self.assertFalse(worker.cleaning.is_set())
        task = svc._active_tasks["pkg-disconnected"]
        self.assertFalse(task.done())
        await host.hot_update(self.snap_b, release_id="gen-b", expected_sha=self.sha_b)
        await asyncio.sleep(0.2)
        self.assertTrue(old_root.exists(), "a disconnected sync caller must not release its live shielded task")
        self.assertNotIn("gen_0", self.loader.unloaded)
        worker.release.set()
        result = await asyncio.wait_for(asyncio.shield(task), 2)
        self.assertEqual(result.status, "completed")
        self.assertEqual(worker.observed_marker, "GEN_A_PACKAGES\n")
        await _wait_until(lambda: not old_root.exists() and "gen_0" in self.loader.unloaded)

    async def test_shutdown_does_not_wait_indefinitely_for_package_tasks(self) -> None:
        host, svc, old_root = await self._start_host_and_run(async_mode=True, run_id="pkg-shutdown")
        self.assertEqual(svc.in_flight_run_count(), 1)
        worker = self.workers["gen_0"]
        worker.check_marker = False  # Shutdown closes resources; only retirement promises to retain them.
        await asyncio.wait_for(host.close(), 1)
        self.assertFalse(old_root.exists())
        self.assertIn("gen_0", self.loader.unloaded)
        self.assertEqual(svc.in_flight_run_count(), 1)
        self.assertIsNone(host._retirement_timer)


class PackageRunProbeContractTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _bundle(probe: Any) -> GenerationBundle:
        return GenerationBundle(
            generation_id="gen-probe", release_id="probe", source_sha="sha", snapshot_root=Path("."),
            admin_app=None, public_app=None, executor=None, in_flight_package_runs=probe,
        )

    async def test_invalid_count_never_reports_a_drained_generation(self) -> None:
        for value in (-1, -0.1, 0.1, False, True, "0", None):
            with self.subTest(value=value), patch("backend.hotupdate.host.log") as logged:
                bundle = self._bundle(lambda: value)
                self.assertGreater(RuntimeHost._in_flight_package_runs(bundle), 0)
                self.assertEqual(logged.call_count, 1)

    async def test_exception_is_fail_closed_without_flooding_poll_logs(self) -> None:
        def unavailable() -> int:
            raise OSError("fixture probe unavailable")

        bundle = self._bundle(unavailable)
        with patch("backend.hotupdate.host.log") as logged:
            for _ in range(5):
                self.assertEqual(RuntimeHost._in_flight_package_runs(bundle), 1)
            self.assertEqual(logged.call_count, 1)
            bundle.in_flight_package_runs = lambda: 0
            self.assertEqual(RuntimeHost._in_flight_package_runs(bundle), 0)
            bundle.in_flight_package_runs = unavailable
            self.assertEqual(RuntimeHost._in_flight_package_runs(bundle), 1)
            self.assertEqual(logged.call_count, 2)

    async def test_unknown_nonempty_package_service_cannot_silently_drain(self) -> None:
        with patch("backend.hotupdate.host.log"):
            probe = RuntimeHost._package_run_probe(object())
            self.assertGreater(probe(), 0)
        self.assertEqual(RuntimeHost._package_run_probe(None)(), 0)

    async def test_finished_but_registered_tasks_do_not_block_and_legacy_probe_stays_live(self) -> None:
        finished = asyncio.get_running_loop().create_future()
        finished.set_result(None)
        live = asyncio.get_running_loop().create_future()
        tasks = {"completed": finished, "live": live}
        legacy = types.SimpleNamespace(_active_tasks=tasks)
        probe = RuntimeHost._package_run_probe(legacy)
        self.assertEqual(probe(), 1)
        live.cancel()
        self.assertEqual(probe(), 0)
        successor = asyncio.get_running_loop().create_future()
        tasks["next"] = successor
        self.assertEqual(probe(), 1)
        successor.set_result(None)
        self.assertEqual(probe(), 0)
        svc = CodePackageService(MemoryPackageRepo())
        svc._active_tasks.update(tasks)
        self.assertEqual(svc.in_flight_run_count(), 0)

    async def test_live_task_counts_even_if_database_row_is_already_terminal(self) -> None:
        repo = MemoryPackageRepo()
        await repo.create_package_run(
            package_run_id="terminal-row-live-task", package_id="demo_pkg", owner_user_id=None,
            billable=False, max_reserved_credits=0, snapshot={}, generation_id="gen-probe",
        )
        await repo.finalize_package_run(
            "terminal-row-live-task", status="completed", billable=False,
            actual_charged_credits=0, snapshot={},
        )
        self.assertEqual((await repo.get_package_run("terminal-row-live-task")).status, "completed")
        svc = CodePackageService(repo, generation_id="gen-probe")
        active = asyncio.get_running_loop().create_future()
        svc._active_tasks["terminal-row-live-task"] = active
        self.assertEqual(svc.in_flight_run_count(), 1)
        active.set_result(None)
        self.assertEqual(svc.in_flight_run_count(), 0)
