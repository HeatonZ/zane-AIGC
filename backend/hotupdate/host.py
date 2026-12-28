"""Single-host runtime coordinator supporting atomic scene-package hot-reload."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any

from backend.core.logging import log
from backend.hotupdate.snapshot import (
    GIT_TIMEOUT_SECONDS,
    HotUpdateError,
    SnapshotManifest,
    load_manifest,
    verify_snapshot,
    verify_snapshot_from_git,
)


@dataclass(slots=True)
class HostState:
    """Current active release metadata tracked by the single-host runtime."""

    release_id: str
    source_sha: str
    snapshot_root: Path
    packages_root: Path | None = None
    started_at: float = field(default_factory=time.time)
    activated_at: float = field(default_factory=time.time)


class RuntimeHost:
    """Single-host coordinator owning ``scene-packages/`` hot-reload, admission, and auto-updater."""

    def __init__(
        self,
        *,
        settings: Any,
        db: Any = None,
        run_store: Any = None,
        package_service: Any | None = None,
        dispatcher: Any | None = None,
        admission_gate: Any | None = None,
        update_root: Path | None = None,
        auto_migrate: bool = False,
        baseline_dirty: bool = False,
        require_main_provenance: bool = False,
        deploy_main_sha: str | None = None,
        tela_serve_manager: Any | None = None,
        packages_root: Path | None = None,
    ) -> None:
        if admission_gate is not None:
            production_writer = getattr(admission_gate, "production_writer", None)
            same_store = (
                db is not None and admission_gate.db is db
                and getattr(run_store, "admission_gate", None) is admission_gate
            )
            if production_writer is None:
                if not same_store or require_main_provenance or getattr(settings, "is_production", False):
                    raise ValueError("admission gate requires an explicit isolated host and its fenced PostgreSQL store")
            elif not same_store or production_writer.db is not db or not getattr(db, "is_open", False):
                raise ValueError("PostgreSQL ownership requires the verified launcher and fenced store")
            elif admission_gate.pause_enabled and (
                not require_main_provenance or not deploy_main_sha or baseline_dirty
                or not getattr(settings, "is_production", False)
            ):
                raise ValueError("production pause requires pinned clean main")
        self.settings = settings
        self.db = db
        self.run_store = run_store
        self.package_service = package_service
        self._dispatcher = dispatcher
        self.admission_gate = admission_gate
        self.update_root = update_root.resolve() if update_root is not None else None
        self.auto_migrate = auto_migrate
        self.baseline_dirty = baseline_dirty
        self.require_main_provenance = require_main_provenance
        self.deploy_main_sha = deploy_main_sha
        self.tela_serve_manager = tela_serve_manager
        self.packages_root = packages_root.resolve() if packages_root is not None else None
        self._baseline_provenance: str | None = None
        self._current: HostState | None = None
        self._snapshot_refs: dict[Path, int] = {}
        self._owned_snapshots: set[Path] = set()
        self._last_validation: dict[str, Any] | None = None
        self._auto_updater: Any | None = None
        self._lock = asyncio.Lock()
        self._active_requests = 0
        self._closed = False

    @property
    def auto_updater(self) -> Any | None:
        return self._auto_updater

    def attach_auto_updater(self, updater: Any) -> None:
        self._auto_updater = updater

    @property
    def current(self) -> HostState:
        if self._current is None:
            raise RuntimeError("runtime host has not been started")
        return self._current

    def attach_runtime(
        self,
        *,
        package_service: Any | None = None,
        dispatcher: Any | None = None,
        tela_serve_manager: Any | None = None,
    ) -> None:
        if package_service is not None:
            self.package_service = package_service
        if dispatcher is not None:
            self._dispatcher = dispatcher
        if tela_serve_manager is not None:
            self.tela_serve_manager = tela_serve_manager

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
            if path in self._owned_snapshots:
                self._owned_snapshots.discard(path)
                shutil.rmtree(path, ignore_errors=True)

    async def start(self, snapshot: Path, *, release_id: str) -> HostState:
        """Record the verified baseline snapshot for this single-host runtime."""
        async with self._lock:
            resolved = self._check_update_root(snapshot)
            manifest = await asyncio.to_thread(load_manifest, resolved)
            await asyncio.to_thread(verify_snapshot, resolved, manifest)
            await asyncio.to_thread(self._check_provenance, manifest)
            self._baseline_provenance = manifest.provenance_mode
            pkgs_root = resolved / "scene-packages"
            state = HostState(
                release_id=release_id,
                source_sha=manifest.source_sha,
                snapshot_root=resolved,
                packages_root=pkgs_root if pkgs_root.is_dir() else self.packages_root,
            )
            self._current = state
            self._retain_snapshot(resolved)
            return state

    async def reload_packages(
        self,
        snapshot: Path,
        *,
        release_id: str,
        expected_sha: str,
        validate_only: bool = False,
        drain: bool = False,
        drain_timeout_seconds: float = 60.0,
    ) -> dict[str, Any]:
        """Validate a snapshot and atomically switch ``scene-packages/`` on the running host."""
        del drain, drain_timeout_seconds
        async with self._lock:
            if self._closed:
                raise HotUpdateError("HOT_UPDATE_HOST_CLOSED", "runtime host is closed", "lifecycle")
            if self._current is None:
                raise HotUpdateError("HOT_UPDATE_HOST_NOT_STARTED", "runtime host has not been started", "lifecycle")

            resolved = self._check_update_root(snapshot)
            manifest = await asyncio.to_thread(load_manifest, resolved)
            await asyncio.to_thread(verify_snapshot, resolved, manifest)
            await asyncio.to_thread(self._check_provenance, manifest)
            if manifest.source_sha != expected_sha:
                raise HotUpdateError(
                    code="HOT_UPDATE_SOURCE_SHA_MISMATCH",
                    message=f"manifest source SHA {manifest.source_sha} != expected {expected_sha}",
                    stage="snapshot",
                )

            verified_snapshot: Path | None = None
            code_snapshot = resolved
            if self.require_main_provenance:
                source_root = getattr(self.settings, "source_root", None)
                if source_root is None or self.update_root is None or not self.deploy_main_sha:
                    raise HotUpdateError(
                        code="HOT_UPDATE_PROVENANCE_REQUIRED",
                        message="production snapshots require a source checkout, update root and deployed main SHA",
                        stage="provenance",
                    )
                verified_snapshot = await asyncio.to_thread(
                    verify_snapshot_from_git,
                    source_root,
                    resolved,
                    manifest,
                    update_root=self.update_root,
                )
                code_snapshot = verified_snapshot

            candidate_packages = code_snapshot / "scene-packages"
            loaded_manifests: dict[str, Any] = {}
            try:
                if self.package_service is not None:
                    loaded_manifests = await asyncio.to_thread(
                        self.package_service.validate_packages_root,
                        candidate_packages,
                    )
                elif not candidate_packages.is_dir():
                    raise HotUpdateError(
                        code="HOT_UPDATE_VALIDATION_FAILED",
                        message=f"scene-packages directory missing in snapshot: {candidate_packages}",
                        stage="validation",
                    )
            except HotUpdateError:
                if verified_snapshot is not None:
                    shutil.rmtree(verified_snapshot, ignore_errors=True)
                raise
            except Exception as exc:
                if verified_snapshot is not None:
                    shutil.rmtree(verified_snapshot, ignore_errors=True)
                raise HotUpdateError(
                    code="HOT_UPDATE_VALIDATION_FAILED",
                    message=f"package validation failed: {exc}",
                    stage="validation",
                ) from exc

            validation = {
                "ok": True,
                "releaseId": release_id,
                "sourceSha": manifest.source_sha,
                "packageCount": len(loaded_manifests),
                "validatedAt": time.time(),
            }
            self._last_validation = validation
            if validate_only:
                if verified_snapshot is not None:
                    shutil.rmtree(verified_snapshot, ignore_errors=True)
                return {**self.status(), "validated": True}

            if self.package_service is not None:
                await asyncio.to_thread(
                    self.package_service.swap_packages_root,
                    candidate_packages,
                    manifests=loaded_manifests,
                )

            previous_snapshot = self._current.snapshot_root
            if verified_snapshot is not None:
                self._owned_snapshots.add(verified_snapshot.resolve())
            self._retain_snapshot(code_snapshot)
            now = time.time()
            self._current = HostState(
                release_id=release_id,
                source_sha=manifest.source_sha,
                snapshot_root=code_snapshot,
                packages_root=candidate_packages,
                started_at=self._current.started_at,
                activated_at=now,
            )
            self._release_snapshot(previous_snapshot)
            log(
                "info",
                "hotupdate.packages.reloaded",
                releaseId=release_id,
                sourceSha=manifest.source_sha[:12],
                packageCount=len(loaded_manifests),
            )
            return self.status()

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
        """Backward-compatible alias for ``reload_packages``."""
        return await self.reload_packages(
            snapshot,
            release_id=release_id,
            expected_sha=expected_sha,
            validate_only=validate_only,
            drain=drain,
            drain_timeout_seconds=drain_timeout_seconds,
        )

    def _in_flight_package_runs(self) -> int:
        if self.package_service is None:
            return 0
        count_fn = getattr(self.package_service, "in_flight_run_count", None)
        if callable(count_fn):
            try:
                value = count_fn()
                return value if type(value) is int and value >= 0 else 1
            except Exception:
                return 1
        return 0

    def status(self) -> dict[str, Any]:
        pkg_runs = self._in_flight_package_runs()
        workers = int(getattr(self._dispatcher, "in_flight", 0)) if self._dispatcher is not None else 0
        if self._current is not None:
            current: dict[str, Any] = {
                "generationId": "single",
                "releaseId": self._current.release_id,
                "frontendReleaseId": None,
                "sourceSha": self._current.source_sha,
                "snapshotRoot": str(self._current.snapshot_root),
                "activeRequests": self._active_requests,
                "activeWorkers": workers,
                "activePackageRuns": pkg_runs,
                "retiring": False,
                "closed": self._closed,
                "current": True,
                "startedAt": self._current.started_at,
                "activatedAt": self._current.activated_at,
                "retiredAt": None,
            }
        else:
            current = {
                "generationId": None,
                "releaseId": None,
                "frontendReleaseId": None,
                "sourceSha": None,
                "activeRequests": 0,
                "activeWorkers": 0,
                "activePackageRuns": 0,
            }
        admission_status: dict[str, Any] | None = None
        if self.admission_gate is not None:
            admission_status = {
                "pauseEnabled": bool(self.admission_gate.pause_enabled),
                "releaseSwitchSupported": bool(getattr(self.admission_gate, "allow_release_switch", False)),
                "uncertain": bool(self.admission_gate.uncertain),
            }
        return {
            "current": current,
            "previous": None,
            "lastValidation": dict(self._last_validation) if self._last_validation is not None else None,
            "retainedGenerations": [],
            "retainedCount": 0,
            "baselineDirty": self.baseline_dirty,
            "baselineProvenanceMode": self._baseline_provenance,
            "frontendManaged": False,
            "admission": admission_status,
            "autoUpdate": self._auto_updater.status() if self._auto_updater is not None else None,
            "snapshotRefs": {str(path): count for path, count in self._snapshot_refs.items() if count > 0},
            "activeRequests": current["activeRequests"],
            "activeWorkers": current["activeWorkers"],
            "activePackageRuns": current["activePackageRuns"],
        }

    def admission_source_sha(self) -> str:
        return self.current.source_sha

    def admission_worker_count(self) -> int:
        if self._dispatcher is None:
            raise RuntimeError("dispatcher evidence unavailable")
        return int(self._dispatcher.in_flight)

    def admission_activity(self) -> dict[str, int]:
        if self._dispatcher is None or not getattr(self._dispatcher, "running", False):
            raise RuntimeError("dispatcher evidence unavailable")
        return {
            "activeRequests": self._active_requests,
            "activeWorkers": int(self._dispatcher.in_flight),
            "dispatcherTasks": int(self._dispatcher.in_flight),
        }

    async def close(self) -> None:
        async with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._auto_updater is not None:
                await self._auto_updater.stop()
            for path in list(self._owned_snapshots):
                self._owned_snapshots.discard(path)
                shutil.rmtree(path, ignore_errors=True)
            self._snapshot_refs.clear()
