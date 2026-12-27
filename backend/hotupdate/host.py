"""Stable runtime host owning generations, shared infrastructure, and the worker loop."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
import logging
import os
from functools import partial
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Callable
from uuid import uuid4

from backend.core.errors import ApiError
from backend.core.logging import log
from backend.engine.dispatcher import RunDispatcher, RunTarget
from backend.hotupdate.admission import format_drain_blockers
from backend.hotupdate.contracts import validate_contracts
from backend.hotupdate.frontend import frontend_snapshot_changed
from backend.hotupdate.policy import (
    protected_alias_modules,
    validate_dependency_locks,
    validate_migrations,
    validate_protected_files,
)
from backend.hotupdate.snapshot import (
    GIT_TIMEOUT_SECONDS,
    HotUpdateError,
    SnapshotManifest,
    load_manifest,
    verify_snapshot,
    verify_snapshot_from_git,
)

_APP_PATHS = (("/api/health", 200), ("/api/v1/openapi.json", 200))
_DRAIN_POLL_SECONDS = 0.05
_DRAIN_SWITCH_POLL_SECONDS = 0.2
_PROJECT_KEY = "default"
_logger = logging.getLogger(__name__)


async def _run_validation_in_thread(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Wait for blocking validation to finish even when its caller is cancelled."""
    worker = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except BaseException:
                break
        with suppress(BaseException):
            worker.result()
        raise


@dataclass(eq=False)
class GenerationBundle:
    """One hot-updatable generation and the resources it exclusively owns."""

    generation_id: str
    release_id: str
    source_sha: str
    snapshot_root: Path
    admin_app: Any
    public_app: Any
    executor: Any
    close: Callable[[], None] = field(default=lambda: None)
    frontend_release_id: str | None = field(default=None)
    frontend_handle: Any | None = field(default=None, repr=False)
    active_requests: int = field(default=0, init=False)
    active_workers: int = field(default=0, init=False)
    in_flight_package_runs: Callable[[], int] = field(default=lambda: 0, repr=False)
    retiring: bool = field(default=False, init=False)
    closed: bool = field(default=False, init=False)
    started_at: float = field(default_factory=time.time, init=False)
    activated_at: float | None = field(default=None, init=False)
    retired_at: float | None = field(default=None, init=False)
    _drained_since: float | None = field(default=None, init=False, repr=False)
    _package_probe_failed: bool = field(default=False, init=False, repr=False)

    def close_once(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.close()

    def app_for(self, audience: str) -> Any:
        return self.public_app if audience == "public" else self.admin_app


async def _check_health(generation: GenerationBundle) -> None:
    """Run health/OpenAPI checks directly through ASGI, without opening a listener."""
    import httpx

    for attribute in ("admin_app", "public_app"):
        app = getattr(generation, attribute)
        for path, expected_status in _APP_PATHS:
            try:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://generation.local"
                ) as client:
                    response = await client.get(path)
            except Exception as exc:
                raise HotUpdateError(
                    code="HOT_UPDATE_HEALTH_CHECK_FAILED",
                    message=f"{attribute} {path} failed: {exc}",
                    stage="health",
                ) from exc
            if response.status_code != expected_status:
                raise HotUpdateError(
                    code="HOT_UPDATE_HEALTH_CHECK_FAILED",
                    message=f"{attribute} {path} returned {response.status_code}",
                    stage="health",
                )
    if generation.frontend_handle is not None:
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=generation.admin_app), base_url="http://generation.local"
            ) as client:
                response = await client.get("/")
        except Exception as exc:
            raise HotUpdateError(
                code="HOT_UPDATE_HEALTH_CHECK_FAILED",
                message=f"admin_app / failed: {exc}",
                stage="health",
            ) from exc
        if response.status_code != 200:
            raise HotUpdateError(
                code="HOT_UPDATE_HEALTH_CHECK_FAILED",
                message=f"admin_app / returned {response.status_code}",
                stage="health",
            )


class RuntimeHost:
    """Own stable runtime objects and atomically switch between generations."""

    def __init__(
        self,
        *,
        settings: Any,
        db: Any,
        run_store: Any,
        scheduler: Any,
        cancel_registry: Any,
        loader_factory: Callable[[Path, str], Any] | None = None,
        generation_factory: Callable[..., GenerationBundle] | None = None,
        manage_db_lifecycle: bool = False,
        auto_migrate: bool = False,
        packages_root: Path | None = None,
        assets_root: Path | None = None,
        static_proxy: Any | None = None,
        frontend_ready: bool = False,
        frontend_factory: Callable[[Path, str], Any] | None = None,
        secure_cookies: bool = False,
        trusted_origin: str | None = None,
        update_root: Path | None = None,
        require_main_provenance: bool = False,
        deploy_main_sha: str | None = None,
        baseline_dirty: bool = False,
        retain_seconds: float = 300,
        max_retained_generations: int = 2,
        admission_gate: Any | None = None,
        tela_serve_manager: Any | None = None,
    ) -> None:
        if not 0 <= retain_seconds < float("inf") or max_retained_generations < 1:
            raise ValueError("invalid generation retention settings")
        if admission_gate is not None:
            production_writer = getattr(admission_gate, "production_writer", None)
            same_store = (
                db is not None and admission_gate.db is db
                and getattr(run_store, "admission_gate", None) is admission_gate
                and generation_factory is None
            )
            if production_writer is None:
                if not same_store or require_main_provenance or getattr(settings, "is_production", False):
                    raise ValueError("admission gate requires an explicit isolated host and its fenced PostgreSQL store")
            elif (
                not same_store or production_writer.db is not db or manage_db_lifecycle
                or loader_factory is not None or not getattr(db, "is_open", False)
            ):
                raise ValueError("PostgreSQL ownership requires the verified launcher and fenced store")
            elif admission_gate.pause_enabled and (
                not require_main_provenance or not deploy_main_sha or baseline_dirty
                or not getattr(settings, "is_production", False)
            ):
                raise ValueError("production pause requires pinned clean main")
        self.retain_seconds = retain_seconds
        self.max_retained_generations = max_retained_generations
        self.settings = settings
        self.db = db
        self.run_store = run_store
        self.scheduler = scheduler
        self.cancel_registry = cancel_registry
        if tela_serve_manager is None:
            from backend.engine.tela_serve import TelaServeManager

            async def _is_run_active() -> bool:
                for status in ("queued", "running", "cancelling", "waiting"):
                    rows = await self.run_store.list_runs(
                        project_key=None,
                        owner_user_id=None,
                        status=status,
                        limit=1,
                        after_created_at=None,
                        after_run_id=None,
                    )
                    if rows:
                        return True
                return False

            tela_serve_manager = TelaServeManager(is_run_active=_is_run_active)
        self.tela_serve_manager = tela_serve_manager
        self.admission_gate = admission_gate
        self.manage_db_lifecycle = manage_db_lifecycle
        self.auto_migrate = auto_migrate
        self._db_needs_close = False
        self.baseline_dirty = baseline_dirty
        self._baseline_provenance: str | None = None
        self.packages_root = packages_root
        self.assets_root = assets_root
        self.static_proxy = static_proxy
        self.frontend_ready = frontend_ready
        self._frontend_factory = frontend_factory
        self.secure_cookies = secure_cookies
        self.trusted_origin = trusted_origin
        self.update_root = update_root.resolve() if update_root is not None else None
        self.require_main_provenance = require_main_provenance
        self.deploy_main_sha = deploy_main_sha
        self._loader_factory = loader_factory
        self._generation_factory = generation_factory
        self._current: GenerationBundle | None = None
        self._retained: list[GenerationBundle] = []
        self._snapshot_refs: dict[Path, int] = {}
        self._retirement_timer: asyncio.TimerHandle | None = None
        self._lifecycle_lock = asyncio.Lock()
        self._last_validation: dict[str, Any] | None = None
        self._dispatcher: RunDispatcher | None = None
        self._auto_updater: Any | None = None
        self._closed = False
        self._generation_counter = 0

    @property
    def auto_updater(self) -> Any | None:
        return self._auto_updater

    def attach_auto_updater(self, updater: Any) -> None:
        self._auto_updater = updater

    @property
    def current(self) -> GenerationBundle:
        if self._current is None:
            raise RuntimeError("runtime host has not been started")
        return self._current

    def _loader(self, snapshot: Path, generation_id: str) -> Any:
        if self._loader_factory is not None:
            return self._loader_factory(snapshot, generation_id)
        from backend.hotupdate.loader import GenerationLoader

        return GenerationLoader(snapshot, generation_id, protected_alias_modules())

    @staticmethod
    def _package_run_probe(package_service: Any | None) -> Callable[[], int]:
        """Bind to this generation's service, never the host's current generation or a shared DB."""
        if package_service is None:
            return lambda: 0  # Legacy builds/test factories without a package service own no package tasks.
        count = getattr(package_service, "in_flight_run_count", None)
        if callable(count):
            return count
        # Rollback can load a pre-probe service; it already owns the same task registry.
        active_tasks = getattr(package_service, "_active_tasks", None)
        if isinstance(active_tasks, dict):
            return lambda: sum(1 for task in tuple(active_tasks.values()) if not task.done())
        log("warn", "hotupdate.package_run_probe_unavailable")
        return lambda: 1  # An unobservable nonempty service must not release a live snapshot.

    @staticmethod
    def _in_flight_package_runs(generation: GenerationBundle) -> int:
        try:
            count = generation.in_flight_package_runs()
            if type(count) is not int or count < 0:
                raise ValueError("invalid in-flight package run count")
            generation._package_probe_failed = False
            return count
        except Exception as exc:
            if not generation._package_probe_failed:
                generation._package_probe_failed = True
                log(
                    "warn",
                    "hotupdate.package_run_probe_failed",
                    generationId=generation.generation_id,
                    errorType=type(exc).__name__,
                )
            return 1

    def _check_update_root(self, snapshot: Path) -> Path:
        resolved = snapshot.resolve()
        if self.update_root is not None:
            root = self.update_root.resolve()
            if resolved == root or not resolved.is_relative_to(root):
                raise HotUpdateError(
                    code="HOT_UPDATE_SNAPSHOT_OUTSIDE_ROOT",
                    message=f"snapshot {resolved} is outside update root {root}",
                    stage="snapshot",
                )
        return resolved

    def _resolve_origin_main_sha(self, source_root: Path) -> str | None:
        try:
            res = subprocess.run(
                [
                    "git", "-C", str(source_root), "rev-parse", "--verify", "--end-of-options",
                    "refs/remotes/origin/main^{commit}",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=GIT_TIMEOUT_SECONDS,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            sha = res.stdout.strip()
            return sha or None
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
            return None

    def _check_provenance(self, manifest: SnapshotManifest) -> None:
        if not self.require_main_provenance:
            return
        if manifest.provenance_mode != "main":
            raise HotUpdateError(
                code="HOT_UPDATE_PROVENANCE_REQUIRED",
                message=f"snapshot provenance is {manifest.provenance_mode!r}, expected 'main'",
                stage="provenance",
            )
        if not self.deploy_main_sha or manifest.source_sha == self.deploy_main_sha:
            return
        source_root = getattr(self.settings, "source_root", None)
        if source_root is None:
            raise HotUpdateError(
                code="HOT_UPDATE_PROVENANCE_REQUIRED",
                message="deploy_main_sha is configured but source_root is unavailable",
                stage="provenance",
            )
        target_sha = self._resolve_origin_main_sha(Path(source_root)) or self.deploy_main_sha
        if manifest.source_sha == target_sha:
            return
        try:
            subprocess.run(
                [
                    "git", "-C", str(source_root), "merge-base", "--is-ancestor",
                    manifest.source_sha, target_sha,
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=GIT_TIMEOUT_SECONDS,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        except subprocess.TimeoutExpired as exc:
            raise HotUpdateError(
                code="HOT_UPDATE_SNAPSHOT_GIT_TIMEOUT",
                message="git provenance check timed out",
                stage="snapshot",
            ) from exc
        except (OSError, subprocess.CalledProcessError) as exc:
            raise HotUpdateError(
                code="HOT_UPDATE_PROVENANCE_REQUIRED",
                message=f"source {manifest.source_sha} is not an ancestor of deploy main {target_sha}",
                stage="provenance",
            ) from exc

    def _attach_loader_close(
        self,
        built: GenerationBundle,
        loader: Any,
        *,
        owned_snapshot: Path | None = None,
        frontend_handle: Any | None = None,
    ) -> None:
        original_close = getattr(built, "close", None)
        released = False

        def close() -> None:
            nonlocal released
            if released:
                return
            released = True
            try:
                if callable(original_close):
                    original_close()
            finally:
                try:
                    unload = getattr(loader, "unload", None)
                    if callable(unload):
                        unload()
                finally:
                    try:
                        if frontend_handle is not None:
                            frontend_handle.release()
                    finally:
                        if owned_snapshot is not None:
                            shutil.rmtree(owned_snapshot, ignore_errors=True)

        built.close = close

    def _build_context(
        self,
        *,
        release_id: str,
        generation_id: str | None = None,
        frontend_handle: Any | None = None,
        snapshot_root: Path | None = None,
    ) -> Any:
        from backend.runtime.build import GenerationBuildContext

        settings = self.settings.model_copy(update={"release_id": release_id})
        static_proxy = frontend_handle.proxy if frontend_handle is not None else self.static_proxy
        frontend_ready = True if frontend_handle is not None else self.frontend_ready
        frontend_release_id = getattr(frontend_handle, "release_id", None)
        resolved_snapshot: Path | None = None
        packages_root = self.packages_root
        if snapshot_root is not None:
            raw_snapshot = str(snapshot_root).strip()
            if not raw_snapshot:
                raise ValueError("snapshot_root must not be empty")
            resolved_snapshot = Path(raw_snapshot).resolve()
            packages_root = resolved_snapshot / "scene-packages"
        return GenerationBuildContext(
            settings=self.settings,
            generation_settings=settings,
            db=self.db,
            run_store=self.run_store,
            scheduler=self.scheduler,
            cancel_registry=self.cancel_registry,
            data_dir=Path(self.settings.data_dir),
            packages_root=packages_root,
            assets_root=self.assets_root,
            bun_executable=getattr(self.settings, "bun_executable", None),
            static_proxy=static_proxy,
            frontend_ready=frontend_ready,
            frontend_release_id=frontend_release_id,
            secure_cookies=self.secure_cookies,
            trusted_origin=self.trusted_origin,
            admission_gate=self.admission_gate,
            tela_serve_manager=self.tela_serve_manager,
            generation_id=generation_id,
            snapshot_root=resolved_snapshot,
        )

    def _acquire_frontend(self, code_snapshot: Path, release_id: str) -> Any | None:
        if self._frontend_factory is None:
            return None
        current = self._current
        current_handle = getattr(current, "frontend_handle", None) if current is not None else None
        if (
            current is not None
            and current_handle is not None
            and not getattr(current_handle, "closed", False)
            and not frontend_snapshot_changed(current.snapshot_root, code_snapshot)
        ):
            return current_handle.retain()
        return self._frontend_factory(code_snapshot, release_id)

    def _build_bundle(
        self,
        snapshot: Path,
        *,
        release_id: str,
        expected_sha: str,
        generation_id: str,
        verified_snapshot: Path | None = None,
    ) -> GenerationBundle:
        manifest = load_manifest(snapshot)
        verify_snapshot(snapshot, manifest)
        self._check_provenance(manifest)
        if self.require_main_provenance and self._generation_factory is None:
            # An injected generation factory is a test seam and does not load
            # snapshot code. Every normal build verifies the exact archived tree.
            source_root = getattr(self.settings, "source_root", None)
            if source_root is None or self.update_root is None or not self.deploy_main_sha:
                raise HotUpdateError(
                    code="HOT_UPDATE_PROVENANCE_REQUIRED",
                    message="production snapshots require a source checkout, update root and deployed main SHA",
                    stage="provenance",
                )
            verified_snapshot = verify_snapshot_from_git(source_root, snapshot, manifest, update_root=self.update_root)
        if manifest.source_sha != expected_sha:
            if verified_snapshot is not None:
                shutil.rmtree(verified_snapshot, ignore_errors=True)
            raise HotUpdateError(
                code="HOT_UPDATE_SOURCE_SHA_MISMATCH",
                message=f"manifest source SHA {manifest.source_sha} != expected {expected_sha}",
                stage="snapshot",
            )
        code_snapshot = verified_snapshot or snapshot
        frontend_handle: Any | None = None
        try:
            frontend_handle = self._acquire_frontend(code_snapshot, release_id)
        except BaseException:
            if verified_snapshot is not None:
                shutil.rmtree(verified_snapshot, ignore_errors=True)
            raise
        loader = self._loader(code_snapshot, generation_id)
        try:
            if self._generation_factory is not None:
                built = self._generation_factory(
                    code_snapshot,
                    generation_id=generation_id,
                    release_id=release_id,
                    source_sha=manifest.source_sha,
                )
            else:
                build_module = loader.load_build_module()
                result = build_module.build_generation(
                    self._build_context(
                        release_id=release_id,
                        generation_id=generation_id,
                        frontend_handle=frontend_handle,
                        snapshot_root=code_snapshot,
                    )
                )
                services = result.get("services") or {}
                if self.admission_gate is not None:
                    if any(
                        getattr(services.get(name), "_admission_gate", None) is not self.admission_gate
                        for name in ("run_service", "package_service")
                    ):
                        result["close"]()
                        raise HotUpdateError(
                            code="HOT_UPDATE_ADMISSION_UNSUPPORTED",
                            message="candidate services do not share the configured admission gate",
                            stage="lifecycle",
                        )
                package_service = services.get("package_service") if isinstance(services, dict) else None
                built = GenerationBundle(
                    generation_id=generation_id,
                    release_id=release_id,
                    source_sha=manifest.source_sha,
                    snapshot_root=code_snapshot,
                    admin_app=result["admin_app"],
                    public_app=result["public_app"],
                    executor=result["executor"],
                    close=result["close"],
                    in_flight_package_runs=self._package_run_probe(package_service),
                )
        except BaseException:
            if frontend_handle is not None:
                frontend_handle.release()
            if verified_snapshot is not None:
                shutil.rmtree(verified_snapshot, ignore_errors=True)
            unload = getattr(loader, "unload", None)
            if callable(unload):
                unload()
            raise
        built.snapshot_root = code_snapshot
        built.generation_id = generation_id
        built.release_id = release_id
        built.source_sha = manifest.source_sha
        built.frontend_handle = frontend_handle
        built.frontend_release_id = getattr(frontend_handle, "release_id", None)
        self._attach_loader_close(
            built, loader, owned_snapshot=verified_snapshot, frontend_handle=frontend_handle
        )
        return built

    async def _prepare_bundle(self, snapshot: Path, **kwargs: Any) -> GenerationBundle:
        loop = asyncio.get_running_loop()
        build = loop.run_in_executor(None, partial(self._build_bundle, snapshot, **kwargs))
        try:
            bundle = await asyncio.shield(build)
        except asyncio.CancelledError:
            with suppress(Exception):
                (await build).close_once()
            raise
        self._retain_snapshot(bundle.snapshot_root)
        return bundle

    async def _db_schema_version(self) -> int | None:
        if self.db is None:
            return None
        read_only_tx = getattr(self.db, "read_only_tx", None)
        if not callable(read_only_tx):
            return None
        try:
            async with read_only_tx() as cursor:
                await cursor.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations")
                row = await cursor.fetchone()
        except Exception as exc:
            reason = " ".join(str(exc).split())[:200] or type(exc).__name__
            raise HotUpdateError(
                code="HOT_UPDATE_VALIDATION_FAILED",
                message=f"could not read database schema version: {reason}",
                stage="validation",
            ) from exc
        return 0 if row is None else int(row[0])

    async def _validate_candidate(self, candidate: GenerationBundle) -> None:
        assert self._current is not None
        await _run_validation_in_thread(
            validate_protected_files, self._current.snapshot_root, candidate.snapshot_root,
        )
        await _run_validation_in_thread(
            validate_dependency_locks, self._current.snapshot_root, candidate.snapshot_root,
        )
        db_schema_version = await self._db_schema_version()
        await _run_validation_in_thread(
            validate_migrations,
            self._current.snapshot_root,
            candidate.snapshot_root,
            db_schema_version=db_schema_version,
        )
        await validate_contracts(self._current, candidate)

    async def start(self, initial_snapshot: Path, *, release_id: str) -> None:
        async with self._lifecycle_lock:
            if self._closed:
                raise RuntimeError("runtime host is closed")
            if self._current is not None:
                raise RuntimeError("runtime host already started")
            snapshot = self._check_update_root(initial_snapshot)
            manifest = load_manifest(snapshot)
            if (self.admission_gate is not None and self.admission_gate.production_writer is not None
                    and self.admission_gate.pause_enabled):
                if manifest.source_sha != self.deploy_main_sha:
                    raise HotUpdateError("HOT_UPDATE_ADMISSION_SOURCE", "pause-only boot must match pinned main", "provenance")
            generation = await self._prepare_bundle(
                snapshot, release_id=release_id, expected_sha=manifest.source_sha, generation_id="gen_0",
            )
            try:
                if self.manage_db_lifecycle and self.db is not None:
                    self._db_needs_close = True
                    await self.db.open()
                    if self.auto_migrate:
                        from backend.migrations.runner import apply_migrations

                        async with self.db.write_tx() as cursor:
                            await apply_migrations(cursor)
                # Apply saved step caps to the shared scheduler exactly once, before
                # the worker claims any run. GenerationRouter short-circuits ASGI
                # lifespan, so the direct-app bootstrap never runs in hot-update mode.
                from backend.domains.settings.repo import MemorySettingsRepo, PostgresSettingsRepo
                from backend.domains.settings.system_service import apply_saved_step_limits

                concurrency_repo = PostgresSettingsRepo(self.db) if self.db is not None else MemorySettingsRepo()
                try:
                    await apply_saved_step_limits(self.scheduler, concurrency_repo)
                except Exception as exc:
                    # The scheduler already holds env/default caps (1/4). A failed
                    # settings read must not block startup or lose those defaults.
                    log("warn", "concurrency.bootstrap_skipped", error=str(exc))
                await _check_health(generation)
                if (self.admission_gate is not None and self.admission_gate.production_writer is not None
                        and self.admission_gate.pause_enabled):
                    try:
                        await self.admission_gate.enroll_production()
                    except Exception as exc:
                        raise HotUpdateError(
                            "HOT_UPDATE_ADMISSION_BOOT", "pause-only enrollment is unconfirmed", "lifecycle",
                        ) from exc
            except BaseException:
                try:
                    self._close_bundle(generation)
                finally:
                    await self._close_database()
                raise
            self._baseline_provenance = manifest.provenance_mode
            self._generation_counter = 0
            generation.activated_at = time.time()
            self._current = generation
            self._dispatcher = RunDispatcher(
                self.run_store, self._run_target, project_key=_PROJECT_KEY, admission_gate=self.admission_gate
            )
            await self._dispatcher.start()

    async def _close_database(self) -> None:
        if self._db_needs_close:
            self._db_needs_close = False
            await self.db.close()

    def _check_running(self) -> None:
        if self._closed:
            raise RuntimeError("runtime host is closed")
        if self._current is None:
            raise RuntimeError("runtime host has not been started")

    def _retire(self, generation: GenerationBundle) -> None:
        generation.retiring = True
        generation.retired_at = time.time()
        generation._drained_since = None
        self._retained.append(generation)
        self._schedule_retirement()

    def _schedule_retirement(self) -> None:
        if self._retirement_timer is not None:
            self._retirement_timer.cancel()
            self._retirement_timer = None
        loop = asyncio.get_running_loop()
        now = loop.time()
        next_check = None
        for generation in tuple(self._retained):
            if generation.closed:
                self._retained.remove(generation)
                continue
            if (
                generation.active_requests
                or generation.active_workers
                or self._in_flight_package_runs(generation)
            ):
                generation._drained_since = None
                delay = _DRAIN_POLL_SECONDS
            else:
                if generation._drained_since is None:
                    generation._drained_since = now
                delay = generation._drained_since + self.retain_seconds - now
                if delay <= 0:
                    try:
                        self._close_bundle(generation)
                    except Exception as exc:
                        _logger.exception("retired generation cleanup failed: %s", generation.generation_id)
                        log(
                            "warn",
                            "hotupdate.retirement_failed",
                            generationId=generation.generation_id,
                            errorType=type(exc).__name__,
                        )
                    continue
            next_check = delay if next_check is None else min(next_check, delay)
        if next_check is not None:
            self._retirement_timer = loop.call_later(next_check, self._schedule_retirement)

    async def _drain_and_run_switch(
        self,
        *,
        action_label: str,
        drain: bool,
        drain_timeout_seconds: float,
        switch_fn: Callable[[], None],
    ) -> None:
        gate = self.admission_gate
        if gate is None:
            switch_fn()
            return
        if not gate.pause_enabled:
            await gate.require_release_writer()
            switch_fn()
            return
        if not getattr(gate, "allow_release_switch", False):
            raise HotUpdateError(
                code="HOT_UPDATE_ADMISSION_STAGED",
                message=f"the pause-only admission gate does not authorize a {action_label}",
                stage="lifecycle",
            )
        report = await gate.status()
        if report.get("unconfirmed"):
            raise HotUpdateError(
                code="ADMISSION_STATE_UNAVAILABLE",
                message="admission gate state is unconfirmed; confirm observed state first",
                stage="drain",
            )
        phase = report.get("phase")
        epoch = report.get("epoch")
        if phase == "sealed" and not drain:
            switch_fn()
            return
        if phase == "open" and not drain:
            raise HotUpdateError(
                code="HOT_UPDATE_DRAIN_REQUIRED",
                message=f"admission gate is open; pass drain=True or drain and seal before {action_label}",
                stage="drain",
            )
        if phase != "open":
            raise HotUpdateError(
                code="HOT_UPDATE_ADMISSION_BUSY",
                message=f"admission gate is in phase {phase!r}; cannot start {action_label}",
                stage="drain",
            )

        op_id = uuid4()
        drain_state = await gate.begin(op_id, epoch)
        draining_epoch = drain_state["epoch"]
        deadline = time.monotonic() + drain_timeout_seconds
        workers = self.admission_worker_count
        activity = self.admission_activity if gate.production_writer is not None else None
        sealed_state: dict[str, Any] | None = None
        try:
            while True:
                try:
                    sealed_state = await gate.seal(
                        op_id, draining_epoch, workers=workers, activity=activity
                    )
                    break
                except ApiError as exc:
                    if exc.code != "ADMISSION_NOT_DRAINED":
                        raise
                    if time.monotonic() >= deadline:
                        blockers = "unknown"
                        with suppress(Exception):
                            status_activity = activity
                            if status_activity is None and self._dispatcher is not None and self._dispatcher.running:
                                status_activity = self.admission_activity
                            latest = await gate.status(activity=status_activity)
                            blockers = format_drain_blockers(latest)
                        with suppress(Exception):
                            await gate.reopen(op_id, draining_epoch)
                        raise HotUpdateError(
                            code="HOT_UPDATE_DRAIN_TIMEOUT",
                            message=(
                                f"timed out waiting for active work to drain before {action_label}: "
                                f"{blockers}"
                            ),
                            stage="drain",
                        ) from None
                    await asyncio.sleep(_DRAIN_SWITCH_POLL_SECONDS)
        except HotUpdateError:
            raise
        except BaseException:
            try:
                await gate.reopen(op_id, draining_epoch)
            except Exception as reopen_exc:
                log(
                    "warn",
                    "hotupdate.drain_reopen_failed",
                    errorType=type(reopen_exc).__name__,
                )
            raise

        assert sealed_state is not None
        sealed_epoch = sealed_state["epoch"]
        switch_fn()
        try:
            await gate.reopen(op_id, sealed_epoch)
        except Exception as exc:
            raise HotUpdateError(
                code="HOT_UPDATE_REOPEN_FAILED",
                message=(
                    f"{action_label} succeeded but reopening admission failed; "
                    f"inspect /admission/status and reopen epoch {sealed_epoch}"
                ),
                stage="drain",
            ) from exc

    async def hot_update(
        self,
        snapshot: Path,
        *,
        release_id: str,
        expected_sha: str,
        validate_only: bool = False,
        drain: bool = False,
        drain_timeout_seconds: float = 60.0,
    ) -> dict[str, Any]:
        # Serialize promotions and rollback so admission, validation against the
        # current generation, and the retained limit are consistent.
        async with self._lifecycle_lock:
            self._check_running()
            if self.admission_gate is not None and not validate_only:
                if self.admission_gate.pause_enabled:
                    if not getattr(self.admission_gate, "allow_release_switch", False):
                        raise HotUpdateError(
                            code="HOT_UPDATE_ADMISSION_STAGED",
                            message="the pause-only admission gate does not authorize a release switch",
                            stage="lifecycle",
                        )
                else:
                    await self.admission_gate.require_release_writer()
            self._schedule_retirement()
            if len(self._retained) >= self.max_retained_generations:
                raise HotUpdateError(
                    code="HOT_UPDATE_DRAIN_BACKLOG",
                    message="too many retained generations; wait for retirement",
                    stage="lifecycle",
                )
            validation = {"releaseId": release_id, "expectedSha": expected_sha, "validateOnly": validate_only}
            candidate = None
            stage = "snapshot"
            promoted = False
            try:
                resolved = self._check_update_root(snapshot)
                stage = "build"
                candidate = await self._prepare_bundle(
                    resolved, release_id=release_id, expected_sha=expected_sha,
                    generation_id=f"gen_{self._generation_counter + 1}",
                )
                stage = "validation"
                await self._validate_candidate(candidate)
                stage = "health"
                await _check_health(candidate)
                if not validate_only and self.admission_gate is not None and not self.admission_gate.pause_enabled:
                    await self.admission_gate.require_release_writer()
            except BaseException as exc:
                if candidate is not None:
                    self._close_bundle(candidate)
                if isinstance(exc, Exception):
                    self._last_validation = {
                        **validation, "ok": False, "checkedAt": time.time(),
                        "code": exc.code if isinstance(exc, HotUpdateError) else "HOT_UPDATE_VALIDATION_FAILED",
                        "stage": exc.stage if isinstance(exc, HotUpdateError) else stage,
                    }
                    log(
                        "error",
                        "hotupdate.failed",
                        stage=str(self._last_validation["stage"]),
                        code=str(self._last_validation["code"]),
                        releaseId=release_id[:96],
                        errorType=type(exc).__name__,
                    )
                raise
            self._last_validation = {**validation, "ok": True, "checkedAt": time.time()}
            log("info", "hotupdate.validated", releaseId=release_id[:96], validateOnly=validate_only)
            if validate_only:
                self._close_bundle(candidate)
                return self.status()

            def _promote() -> None:
                nonlocal promoted
                self._generation_counter += 1
                previous = self.current
                self._current = candidate
                candidate.activated_at = time.time()
                self._retire(previous)
                promoted = True
                log(
                    "info",
                    "hotupdate.activated",
                    releaseId=release_id[:96],
                    generationId=candidate.generation_id,
                    previousGenerationId=previous.generation_id,
                )

            try:
                await self._drain_and_run_switch(
                    action_label="release switch",
                    drain=drain,
                    drain_timeout_seconds=drain_timeout_seconds,
                    switch_fn=_promote,
                )
            except BaseException:
                if not promoted:
                    self._close_bundle(candidate)
                raise
            return self.status()

    async def rollback(
        self,
        generation_id: str,
        *,
        drain: bool = False,
        drain_timeout_seconds: float = 60.0,
    ) -> dict[str, Any]:
        async with self._lifecycle_lock:
            self._check_running()
            if self.admission_gate is not None:
                if self.admission_gate.pause_enabled:
                    if not getattr(self.admission_gate, "allow_release_switch", False):
                        raise HotUpdateError(
                            code="HOT_UPDATE_ADMISSION_STAGED",
                            message="the pause-only admission gate does not authorize a rollback",
                            stage="lifecycle",
                        )
                else:
                    await self.admission_gate.require_release_writer()
            self._schedule_retirement()
            target = next(
                (generation for generation in self._retained if generation.generation_id == generation_id),
                None,
            )
            if target is None:
                raise HotUpdateError(
                    code="HOT_UPDATE_GENERATION_UNAVAILABLE",
                    message=f"generation is not retained for rollback: {generation_id}",
                    stage="lifecycle",
                )

            def _swap_back() -> None:
                self._retained.remove(target)
                outgoing = self.current
                self._current = target
                target.retiring = False
                target.retired_at = None
                target._drained_since = None
                self._retire(outgoing)

            await self._drain_and_run_switch(
                action_label="rollback",
                drain=drain,
                drain_timeout_seconds=drain_timeout_seconds,
                switch_fn=_swap_back,
            )
            return self.status()

    def _generation_status(self, generation: GenerationBundle, *, current: bool) -> dict[str, Any]:
        return {
            "generationId": generation.generation_id,
            "releaseId": generation.release_id,
            "frontendReleaseId": generation.frontend_release_id,
            "sourceSha": generation.source_sha,
            "snapshotRoot": str(generation.snapshot_root),
            "activeRequests": generation.active_requests,
            "activeWorkers": generation.active_workers,
            "activePackageRuns": self._in_flight_package_runs(generation),
            "retiring": generation.retiring,
            "closed": generation.closed,
            "current": current,
            "startedAt": generation.started_at,
            "activatedAt": generation.activated_at,
            "retiredAt": generation.retired_at,
        }

    def status(self) -> dict[str, Any]:
        current: dict[str, Any] = {
            "generationId": None,
            "releaseId": None,
            "frontendReleaseId": None,
            "sourceSha": None,
            "activeRequests": 0,
            "activeWorkers": 0,
            "activePackageRuns": 0,
        }
        retained: list[dict[str, Any]] = []
        if self._current is not None:
            current = self._generation_status(self._current, current=True)
            retained = [
                self._generation_status(generation, current=False)
                for generation in self._retained
                if not generation.closed
            ]
        admission_status: dict[str, Any] | None = None
        if self.admission_gate is not None:
            admission_status = {
                "pauseEnabled": bool(self.admission_gate.pause_enabled),
                "releaseSwitchSupported": bool(getattr(self.admission_gate, "allow_release_switch", False)),
                "uncertain": bool(self.admission_gate.uncertain),
            }
        return {
            "current": current,
            "previous": retained[-1] if retained else None,
            "lastValidation": dict(self._last_validation) if self._last_validation is not None else None,
            "retainedGenerations": retained,
            "retainedCount": len(retained),
            "baselineDirty": self.baseline_dirty,
            "baselineProvenanceMode": self._baseline_provenance,
            "frontendManaged": self._frontend_factory is not None,
            "admission": admission_status,
            "autoUpdate": self._auto_updater.status() if self._auto_updater is not None else None,
            "snapshotRefs": {str(path): count for path, count in self._snapshot_refs.items() if count > 0},
            "activeRequests": current.get("activeRequests", 0),
            "activeWorkers": current.get("activeWorkers", 0),
            "activePackageRuns": current.get("activePackageRuns", 0),
        }

    def _retain_snapshot(self, snapshot: Path) -> None:
        path = snapshot.resolve()
        self._snapshot_refs[path] = self._snapshot_refs.get(path, 0) + 1

    def _release_snapshot(self, snapshot: Path) -> None:
        path = snapshot.resolve()
        remaining = self._snapshot_refs.get(path, 0) - 1
        if remaining > 0:
            self._snapshot_refs[path] = remaining
        else:
            self._snapshot_refs.pop(path, None)

    def _close_bundle(self, generation: GenerationBundle) -> None:
        if generation.closed:
            return
        try:
            generation.close_once()
        finally:
            self._release_snapshot(generation.snapshot_root)
            if generation in self._retained:
                self._retained.remove(generation)

    def _run_target(self) -> RunTarget:
        """Bind a claimed run to the generation that is current at claim time."""
        generation = self.current
        generation_id = generation.generation_id

        def _start() -> None:
            generation.active_workers += 1

        def _finish() -> None:
            generation.active_workers -= 1

        def _error(claimed: Any, exc: BaseException) -> None:
            run_id = getattr(claimed, "run_id", None)
            _logger.exception(
                "hot-update worker failed generation=%s run=%s",
                generation_id,
                run_id,
            )
            log(
                "error",
                "worker.loop_failed",
                generationId=generation_id,
                runId=str(run_id) if run_id is not None else None,
                errorType=type(exc).__name__,
                code=getattr(exc, "code", None),
            )

        return RunTarget(
            executor=generation.executor,
            on_start=_start,
            on_finish=_finish,
            on_error=_error,
        )

    def admission_source_sha(self) -> str:
        self._check_running()
        return self.current.source_sha


    def admission_worker_count(self) -> int:
        self._check_running()
        if self._dispatcher is None:
            raise RuntimeError("dispatcher evidence unavailable")
        return self._dispatcher.in_flight

    def admission_activity(self) -> dict[str, int]:
        self._check_running()
        if self._dispatcher is None or not self._dispatcher.running:
            raise RuntimeError("dispatcher evidence unavailable")
        live = [g for g in (self.current, *self._retained) if not g.closed]
        return {
            "activeRequests": sum(g.active_requests for g in live),
            "activeWorkers": sum(g.active_workers for g in live),
            "dispatcherTasks": self._dispatcher.in_flight,
        }

    async def close(self) -> None:
        async with self._lifecycle_lock:
            if self._closed:
                return
            self._closed = True
            if self._retirement_timer is not None:
                self._retirement_timer.cancel()
                self._retirement_timer = None
            try:
                if self._auto_updater is not None:
                    await self._auto_updater.stop()
                if self._dispatcher is not None:
                    await self._dispatcher.stop()
                    self._dispatcher = None
                for generation in (self._current, *self._retained):
                    if generation is not None:
                        try:
                            self._close_bundle(generation)
                        except Exception:
                            _logger.exception("generation shutdown failed: %s", generation.generation_id)
                self._retained.clear()
                self._current = None
                if self.tela_serve_manager is not None:
                    try:
                        await self.tela_serve_manager.stop()
                    except Exception:
                        _logger.exception("host tela_serve_manager shutdown failed")
            finally:
                await self._close_database()
