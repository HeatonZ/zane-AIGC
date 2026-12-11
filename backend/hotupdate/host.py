"""Stable runtime host owning generations, shared infrastructure, and the worker loop."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
import time
from typing import Any, Callable
import uuid

from backend.hotupdate.contracts import validate_contracts
from backend.hotupdate.policy import (
    protected_alias_modules,
    validate_dependency_locks,
    validate_migrations,
    validate_protected_files,
)
from backend.hotupdate.snapshot import HotUpdateError, load_manifest, verify_snapshot

_APP_PATHS = (("/api/health", 200), ("/api/v1/openapi.json", 200))
_MAX_RETAINED = 2
_PROJECT_KEY = "default"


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
    active_requests: int = field(default=0, init=False)
    active_workers: int = field(default=0, init=False)
    retiring: bool = field(default=False, init=False)
    closed: bool = field(default=False, init=False)
    started_at: float = field(default_factory=time.time, init=False)
    activated_at: float | None = field(default=None, init=False)
    retired_at: float | None = field(default=None, init=False)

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

    for path, expected_status in _APP_PATHS:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=generation.admin_app), base_url="http://generation.local"
        ) as client:
            try:
                response = await client.get(path)
            except Exception as exc:
                raise HotUpdateError(
                    code="HOT_UPDATE_HEALTH_CHECK_FAILED",
                    message=f"{path} failed: {exc}",
                    stage="health",
                ) from exc
        if response.status_code != expected_status:
            raise HotUpdateError(
                code="HOT_UPDATE_HEALTH_CHECK_FAILED",
                message=f"{path} returned {response.status_code}",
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
    ) -> None:
        self.settings = settings
        self.db = db
        self.run_store = run_store
        self.scheduler = scheduler
        self.cancel_registry = cancel_registry
        self.manage_db_lifecycle = manage_db_lifecycle
        self._loader_factory = loader_factory
        self._generation_factory = generation_factory
        self._current: GenerationBundle | None = None
        self._retained: list[GenerationBundle] = []
        self._snapshot_refs: dict[Path, int] = {}
        self._worker_task: asyncio.Task[None] | None = None
        self._closed = False
        self._generation_counter = 0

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

    def _build_bundle(
        self,
        snapshot: Path,
        *,
        release_id: str,
        expected_sha: str,
        generation_id: str,
    ) -> GenerationBundle:
        manifest = load_manifest(snapshot)
        verify_snapshot(snapshot, manifest)
        if manifest.source_sha != expected_sha:
            raise HotUpdateError(
                code="HOT_UPDATE_SOURCE_SHA_MISMATCH",
                message=f"manifest source SHA {manifest.source_sha} != expected {expected_sha}",
                stage="snapshot",
            )
        loader = self._loader(snapshot, generation_id)
        try:
            if self._generation_factory is not None:
                built = self._generation_factory(
                    snapshot,
                    generation_id=generation_id,
                    release_id=release_id,
                    source_sha=manifest.source_sha,
                )
            else:
                from backend.runtime.build import GenerationBuildContext, build_generation

                build_module = loader.load_build_module()
                settings = self.settings.model_copy(update={"release_id": release_id})
                context = GenerationBuildContext(
                    settings=self.settings,
                    generation_settings=settings,
                    db=self.db,
                    run_store=self.run_store,
                    scheduler=self.scheduler,
                    cancel_registry=self.cancel_registry,
                    data_dir=Path(getattr(self.settings, "data_dir", snapshot)),
                    packages_root=getattr(self.settings, "packages_root", None),
                    assets_root=getattr(self.settings, "assets_root", None),
                    bun_executable=getattr(self.settings, "bun_executable", None),
                    static_proxy=getattr(self.settings, "static_proxy", None),
                    frontend_ready=bool(getattr(self.settings, "frontend_ready", False)),
                    secure_cookies=bool(getattr(self.settings, "secure_cookies", False)),
                    trusted_origin=getattr(self.settings, "trusted_origin", None),
                )
                result = build_module.build(context)
                built = GenerationBundle(
                    generation_id=generation_id,
                    release_id=release_id,
                    source_sha=manifest.source_sha,
                    snapshot_root=snapshot,
                    admin_app=result["admin_app"],
                    public_app=result["public_app"],
                    executor=result["executor"],
                    close=result["close"],
                )
        except BaseException:
            getattr(loader, "unload", lambda: None)()
            raise
        built.snapshot_root = snapshot
        built.generation_id = generation_id
        built.release_id = release_id
        built.source_sha = manifest.source_sha
        return built

    def _validate_candidate(self, candidate: GenerationBundle) -> None:
        assert self._current is not None
        validate_protected_files(self._current.snapshot_root, candidate.snapshot_root)
        validate_dependency_locks(self._current.snapshot_root, candidate.snapshot_root)
        validate_migrations(self._current.snapshot_root, candidate.snapshot_root)
        validate_contracts(self._current, candidate)

    async def start(self, initial_snapshot: Path, *, release_id: str) -> None:
        if self._closed:
            raise RuntimeError("runtime host is closed")
        if self._current is not None:
            raise RuntimeError("runtime host already started")
        snapshot = initial_snapshot.resolve()
        generation = await asyncio.to_thread(
            self._build_bundle,
            snapshot,
            release_id=release_id,
            expected_sha=load_manifest(snapshot).source_sha,
            generation_id="gen-0",
        )
        self._generation_counter = 0
        await _check_health(generation)
        generation.activated_at = time.time()
        self._current = generation
        self._retain_snapshot(snapshot)
        self._worker_task = asyncio.create_task(self._worker_loop(), name="hotupdate-worker")

    async def hot_update(
        self,
        snapshot: Path,
        *,
        release_id: str,
        expected_sha: str,
        validate_only: bool = False,
    ) -> dict[str, Any]:
        if self._current is None:
            raise RuntimeError("runtime host has not been started")
        if self._closed:
            raise RuntimeError("runtime host is closed")
        if len(self._retained) >= _MAX_RETAINED:
            raise HotUpdateError(
                code="HOT_UPDATE_DRAIN_BACKLOG",
                message="too many retained generations; drain or roll back first",
                stage="lifecycle",
            )
        resolved = snapshot.resolve()
        generation_id = f"gen-{self._generation_counter + 1}"
        candidate = await asyncio.to_thread(
            self._build_bundle,
            resolved,
            release_id=release_id,
            expected_sha=expected_sha,
            generation_id=generation_id,
        )
        try:
            self._validate_candidate(candidate)
            await _check_health(candidate)
        except BaseException:
            self._close_bundle(candidate)
            raise
        if validate_only:
            self._close_bundle(candidate)
            return self.status()
        self._generation_counter += 1
        previous = self._current
        previous.retiring = True
        previous.retired_at = time.time()
        self._current = candidate
        candidate.activated_at = time.time()
        self._retained.append(previous)
        self._retain_snapshot(resolved)
        self._retain_snapshot(previous.snapshot_root)
        return self.status()

    async def rollback(self, generation_id: str) -> dict[str, Any]:
        if self._current is None:
            raise RuntimeError("runtime host has not been started")
        if self._closed:
            raise RuntimeError("runtime host is closed")
        target = next(
            (gen for gen in self._retained if gen.generation_id == generation_id),
            None,
        )
        if target is None or target.closed:
            raise HotUpdateError(
                code="HOT_UPDATE_GENERATION_UNAVAILABLE",
                message=f"generation is not retained for rollback: {generation_id}",
                stage="lifecycle",
            )
        if target in self._retained:
            self._retained.remove(target)
        outgoing = self._current
        outgoing.retiring = True
        outgoing.retired_at = time.time()
        self._current = target
        target.retiring = False
        target.retired_at = None
        self._retained.append(outgoing)
        self._retain_snapshot(outgoing.snapshot_root)
        return self.status()

    @staticmethod
    def _generation_status(generation: GenerationBundle, *, current: bool) -> dict[str, Any]:
        return {
            "generationId": generation.generation_id,
            "releaseId": generation.release_id,
            "sourceSha": generation.source_sha,
            "snapshotRoot": str(generation.snapshot_root),
            "activeRequests": generation.active_requests,
            "activeWorkers": generation.active_workers,
            "retiring": generation.retiring,
            "closed": generation.closed,
            "current": current,
            "startedAt": generation.started_at,
            "activatedAt": generation.activated_at,
            "retiredAt": generation.retired_at,
        }

    def status(self) -> dict[str, Any]:
        current = {
            "generationId": None,
            "releaseId": None,
            "sourceSha": None,
            "activeRequests": 0,
            "activeWorkers": 0,
        }
        retained: list[dict[str, Any]] = []
        if self._current is not None:
            current = self._generation_status(self._current, current=True)
            retained = [
                self._generation_status(generation, current=False)
                for generation in self._retained
                if not generation.closed
            ]
        return {
            "current": current,
            "previous": retained[0] if retained else None,
            "retainedGenerations": retained,
            "retainedCount": len(retained),
            "snapshotRefs": {str(path): count for path, count in self._snapshot_refs.items() if count > 0},
            "activeRequests": current.get("activeRequests", 0),
            "activeWorkers": current.get("activeWorkers", 0),
        }

    def _retain_snapshot(self, snapshot: Path) -> None:
        self._snapshot_refs[snapshot] = self._snapshot_refs.get(snapshot, 0) + 1

    def _close_bundle(self, generation: GenerationBundle) -> None:
        close_once = getattr(generation, "close_once", None)
        if close_once is not None:
            close_once()
        elif not getattr(generation, "closed", False):
            generation.close()
            if hasattr(generation, "closed"):
                generation.closed = True
        path = generation.snapshot_root.resolve()
        remaining = self._snapshot_refs.get(path, 1) - 1
        if remaining > 0:
            self._snapshot_refs[path] = remaining
        else:
            # The snapshot directory itself is retained on disk; only the host's
            # reference count is released here (CLI GC owns physical deletion).
            self._snapshot_refs.pop(path, None)

    async def _worker_loop(self) -> None:
        while True:
            try:
                claimed = await self.run_store.claim_next(_PROJECT_KEY, uuid.uuid4(), 30)
                if claimed is not None:
                    generation = self.current
                    generation.active_workers += 1
                    try:
                        await generation.executor.execute_claimed(claimed)
                    finally:
                        generation.active_workers -= 1
                    continue
                await self.run_store.recover_expired(_PROJECT_KEY, limit=32)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(0.05)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._worker_task is not None:
            self._worker_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._worker_task
            self._worker_task = None
        for generation in (self._current, *self._retained):
            if generation is not None:
                self._close_bundle(generation)
        self._retained.clear()
        self._current = None
        if self.manage_db_lifecycle and self.db is not None:
            await self.db.close()
