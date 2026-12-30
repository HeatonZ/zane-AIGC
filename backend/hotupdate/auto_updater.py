"""Built-in polling auto-updater for RuntimeHost (hot-update + idle self-restart)."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any

from backend.core.logging import log
from backend.core.redaction import redact_error_text
from backend.hotupdate.preflight import analyze_hotupdate_eligibility, build_auto_release_id
from backend.hotupdate.snapshot import GIT_TIMEOUT_SECONDS, HotUpdateError, create_snapshot

_BACKUP_TIMEOUT_SECONDS = 300
_GC_GRACE_SECONDS = 120.0
# Historical non-terminal rows must not block restarts forever: only rows whose
# updated_at falls inside these windows count as active work.
_IDLE_RUN_WINDOW_SECONDS = 2 * 60 * 60
_IDLE_RECEIPT_WINDOW_SECONDS = 24 * 60 * 60
_FETCH_BACKOFF_MAX_MULTIPLIER = 8
_FETCH_BACKOFF_MAX_SECONDS = 600.0


def _classify_fetch_error(exc: Exception) -> tuple[str, str]:
    text = str(exc)
    lower = text.casefold()
    if isinstance(exc, subprocess.TimeoutExpired) or "timed out" in lower or "timeout" in lower:
        category = "timeout"
    elif any(k in lower for k in ("authentication failed", "could not read username", "permission denied", "403", "401")):
        category = "auth_failed"
    elif any(k in lower for k in ("could not resolve host", "unable to access", "failed to connect", "connection reset", "proxy", "ssl", "tls")):
        category = "network_error"
    elif any(k in lower for k in ("couldn't find remote ref", "cannot resolve", "not a valid object")):
        category = "ref_not_found"
    elif isinstance(exc, HotUpdateError) or "git fetch failed" in lower:
        category = "git_error"
    else:
        category = "unexpected_error"
    return category, redact_error_text(text).strip()[:160]


@dataclass(frozen=True, slots=True)
class AutoUpdaterConfig:
    enabled: bool = False
    interval_seconds: float = 60.0
    initial_delay_seconds: float = 5.0
    remote: str = "origin"
    branch: str = "main"
    allow_restart: bool = False
    drain_timeout_seconds: float = 60.0
    config_file: str | None = None
    restart_command: tuple[str, ...] = ()
    auto_gc: bool = True


def _run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=GIT_TIMEOUT_SECONDS,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )


def _gc_unreferenced_snapshots(
    update_root: Path,
    snapshot_refs: dict[str, int],
    *,
    grace_seconds: float = _GC_GRACE_SECONDS,
) -> list[str]:
    """Delete unreferenced snapshot directories older than ``grace_seconds``."""
    if not update_root.is_dir():
        return []
    resolved_root = update_root.resolve()
    referenced = {Path(path).resolve() for path in snapshot_refs}
    cutoff = time.time() - max(0.0, grace_seconds)
    deleted: list[str] = []
    stack: list[Path] = [resolved_root]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        manifest_entry = next(
            (entry for entry in entries if entry.name == "manifest.json" and entry.is_file()),
            None,
        )
        if current != resolved_root and manifest_entry is not None:
            resolved = current.resolve()
            if resolved != resolved_root and resolved.is_relative_to(resolved_root) and resolved not in referenced:
                try:
                    mtime = manifest_entry.stat(follow_symlinks=False).st_mtime
                except OSError:
                    continue
                if grace_seconds > 0 and mtime > cutoff:
                    continue
                shutil.rmtree(resolved, ignore_errors=True)
                deleted.append(str(resolved))
            continue
        for entry in entries:
            if entry.name.startswith("."):
                continue
            candidate = Path(entry.path)
            try:
                if candidate.is_symlink() or candidate.is_junction():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append(candidate)
            except OSError:
                continue
    return sorted(deleted)


def _default_backup(config_file: str, repo_root: Path) -> None:
    import sys

    proc = subprocess.run(
        [sys.executable, "-B", str(repo_root / "scripts" / "backup_pg.py"),
         "--config-file", config_file, "--label", "prerestart"],
        cwd=str(repo_root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=_BACKUP_TIMEOUT_SECONDS,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:200]
        raise RuntimeError(f"prerestart backup failed: {detail}")


class AutoUpdater:
    """Periodically fetch ``origin/main`` and apply eligible updates inside RuntimeHost."""

    def __init__(
        self,
        host: Any,
        config: AutoUpdaterConfig,
        *,
        request_shutdown: Callable[[], None] | None = None,
        fetch_fn: Callable[[Path, str, str], str] | None = None,
        handoff_fn: Callable[..., int] | None = None,
        backup_fn: Callable[[str, Path], None] | None = None,
    ) -> None:
        self._host = host
        self._config = config
        self._request_shutdown = request_shutdown
        self._fetch_fn = fetch_fn
        self._handoff_fn = handoff_fn
        self._backup_fn = backup_fn
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._restarting = False

        self._state = "idle"
        self._last_checked_at: float | None = None
        self._last_target_sha: str | None = None
        self._last_applied_sha: str | None = None
        self._last_failed_sha: str | None = None
        self._last_error: str | None = None
        self._restart_reasons: list[str] = []
        self._idle_blockers: list[str] = []
        self._gc_deleted_count = 0
        self._consecutive_fetch_failures = 0
        self._last_fetch_error_category: str | None = None

    def next_poll_delay(self) -> float:
        base = max(10.0, self._config.interval_seconds)
        if self._consecutive_fetch_failures <= 0:
            return base
        factor = min(_FETCH_BACKOFF_MAX_MULTIPLIER, 2 ** min(self._consecutive_fetch_failures, 3))
        return min(max(base, _FETCH_BACKOFF_MAX_SECONDS), base * factor)

    def start(self) -> None:
        if not self._config.enabled or self._task is not None:
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="hotupdate-auto-updater")

    async def stop(self) -> None:
        self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def _loop(self) -> None:
        delay = max(0.0, self._config.initial_delay_seconds)
        while not self._stop_event.is_set() and not self._restarting:
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                return
            except TimeoutError:
                pass
            delay = max(10.0, self._config.interval_seconds)
            if self._stop_event.is_set() or self._restarting:
                return
            try:
                await self.check_once(manual=False)
            except Exception as exc:
                self._state = "failed"
                self._last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
                log("warn", "hotupdate.auto.loop_error", errorType=type(exc).__name__)
            delay = self.next_poll_delay()

    def _fetch_target_sha(self, repo_root: Path) -> str:
        if self._fetch_fn is not None:
            return self._fetch_fn(repo_root, self._config.remote, self._config.branch)
        fetch = _run_git(repo_root, "fetch", "--no-tags", "--quiet", "--", self._config.remote, self._config.branch)
        if fetch.returncode != 0:
            detail = (fetch.stderr or fetch.stdout or "").strip()[:200]
            raise HotUpdateError("HOT_UPDATE_FETCH_FAILED", f"git fetch failed: {detail}", "fetch")
        ref = f"refs/remotes/{self._config.remote}/{self._config.branch}^{{commit}}"
        rev = _run_git(repo_root, "rev-parse", "--verify", "--end-of-options", ref)
        sha = rev.stdout.strip()
        if rev.returncode != 0 or not sha:
            raise HotUpdateError("HOT_UPDATE_FETCH_FAILED", f"cannot resolve {ref}", "fetch")
        return sha

    async def _check_idle_for_restart(self) -> list[str]:
        blockers: list[str] = []
        try:
            activity = self._host.admission_activity()
            for key, count in activity.items():
                if count > 0:
                    blockers.append(f"traffic.{key}={count}")
        except Exception:
            blockers.append("traffic.unknown")

        db = getattr(self._host, "db", None)
        if db is not None and getattr(db, "is_open", False):
            try:
                async with db.read_only_tx() as cursor:
                    await cursor.execute(
                        """
                        SELECT
                            (SELECT count(*) FROM runs
                             WHERE (status IS NULL OR status NOT IN ('completed','failed','cancelled','stale'))
                               AND updated_at >= clock_timestamp() - (%s * interval '1 second')),
                            (SELECT count(*) FROM code_package_runs
                             WHERE (status IS NULL OR status NOT IN ('completed','failed'))
                               AND updated_at >= clock_timestamp() - (%s * interval '1 second')),
                            (SELECT count(*) FROM external_task_receipts r
                             WHERE (r.state IS NULL OR r.state NOT IN ('completed','failed'))
                               AND r.updated_at >= clock_timestamp() - (%s * interval '1 second')
                               -- Receipts of finished runs can never converge again:
                               -- only receipts whose run is missing (conservative) or
                               -- still live count as active work.
                               AND NOT EXISTS (
                                 SELECT 1 FROM runs rr
                                 WHERE rr.run_id = r.run_id
                                   AND rr.status IN ('completed','failed','cancelled','stale')
                               ))
                        """,
                        (
                            _IDLE_RUN_WINDOW_SECONDS,
                            _IDLE_RUN_WINDOW_SECONDS,
                            _IDLE_RECEIPT_WINDOW_SECONDS,
                        ),
                    )
                    row = await cursor.fetchone()
                if row is None or len(row) != 3:
                    blockers.append("db.unknown_result")
                else:
                    for name, count in zip(("runs", "packageRuns", "externalReceipts"), row, strict=True):
                        if int(count) > 0:
                            blockers.append(f"db.{name}={int(count)}")
            except Exception:
                blockers.append("db.read_failed")
        return blockers

    def _can_fast_forward_worktree(self, repo_root: Path, target_sha: str) -> tuple[bool, str]:
        branch = _run_git(repo_root, "rev-parse", "--abbrev-ref", "HEAD")
        if branch.returncode != 0 or branch.stdout.strip() != self._config.branch:
            return False, f"worktree branch is not {self._config.branch!r}"
        status = _run_git(repo_root, "status", "--porcelain", "--untracked-files=all")
        if status.returncode != 0 or status.stdout.strip():
            return False, "worktree has uncommitted or untracked changes"
        anc = _run_git(repo_root, "merge-base", "--is-ancestor", "HEAD", target_sha)
        if anc.returncode != 0:
            return False, "HEAD cannot fast-forward to target commit"
        return True, ""

    @staticmethod
    def _requires_manual_restart(reasons: list[str], *, auto_migrate: bool) -> bool:
        for reason in reasons:
            if "dependency declaration/lock changed" in reason:
                return True
            if "package.json changed outside top-level version" in reason:
                return True
            if "database migration changed" in reason and not auto_migrate:
                return True
        return False

    async def check_once(self, *, manual: bool = False) -> dict[str, Any]:
        """Run one serialized update check cycle."""
        async with self._lock:
            if self._restarting:
                return self.status()
            self._last_checked_at = time.time()
            self._idle_blockers = []
            source_root = getattr(self._host.settings, "source_root", None)
            if source_root is None:
                self._state = "failed"
                self._last_error = "source_root is unavailable"
                return self.status()
            repo_root = Path(source_root)

            try:
                target_sha = await asyncio.to_thread(self._fetch_target_sha, repo_root)
            except Exception as exc:
                self._state = "fetch_failed"
                self._last_error = str(exc)[:200]
                self._consecutive_fetch_failures += 1
                category, summary = _classify_fetch_error(exc)
                should_log = (
                    manual
                    or category != self._last_fetch_error_category
                    or self._consecutive_fetch_failures in (1, 3)
                    or self._consecutive_fetch_failures % 10 == 0
                )
                self._last_fetch_error_category = category
                if should_log:
                    log(
                        "warn",
                        "hotupdate.auto.fetch_failed",
                        errorCategory=category,
                        errorSummary=summary,
                        remote=self._config.remote,
                        branch=self._config.branch,
                        consecutiveFailures=self._consecutive_fetch_failures,
                    )
                return self.status()

            if self._consecutive_fetch_failures > 0:
                log(
                    "info",
                    "hotupdate.auto.fetch_recovered",
                    previousFailures=self._consecutive_fetch_failures,
                    remote=self._config.remote,
                    branch=self._config.branch,
                )
                self._consecutive_fetch_failures = 0
                self._last_fetch_error_category = None

            self._last_target_sha = target_sha
            current_sha = self._host.current.source_sha
            if target_sha == current_sha:
                self._state = "up_to_date"
                self._restart_reasons = []
                self._last_error = None
                return self.status()

            if target_sha == self._last_failed_sha and not manual:
                self._state = "skipped_failed"
                return self.status()

            frontend_managed = getattr(self._host, "_frontend_factory", None) is not None
            try:
                eligibility = await asyncio.to_thread(
                    analyze_hotupdate_eligibility,
                    repo_root,
                    current_sha,
                    target_sha,
                    frontend_managed=frontend_managed,
                )
            except Exception as exc:
                self._state = "failed"
                self._last_error = str(exc)[:200]
                self._last_failed_sha = target_sha
                return self.status()

            if eligibility["canHotUpdate"]:
                await self._apply_hot_update(repo_root, target_sha)
                return self.status()

            reasons = list(eligibility.get("restartReasons") or [])
            self._restart_reasons = reasons
            if self._requires_manual_restart(reasons, auto_migrate=bool(getattr(self._host, "auto_migrate", False))):
                self._state = "manual_restart_required"
                self._last_error = "; ".join(reasons)[:240]
                log("info", "hotupdate.auto.manual_restart_required", targetSha=target_sha[:12], reasons=self._last_error)
                return self.status()

            if not self._config.allow_restart or not self._config.restart_command or self._request_shutdown is None:
                self._state = "restart_required"
                self._last_error = "; ".join(reasons)[:240]
                return self.status()

            await self._attempt_idle_restart(repo_root, target_sha, reasons)
            return self.status()

    async def _apply_hot_update(self, repo_root: Path, target_sha: str) -> None:
        update_root = getattr(self._host, "update_root", None)
        if update_root is None:
            self._state = "failed"
            self._last_error = "update_root is not configured"
            self._last_failed_sha = target_sha
            return
        release_id = await asyncio.to_thread(build_auto_release_id, repo_root, target_sha)
        dest = Path(update_root) / release_id
        created = False
        try:
            await asyncio.to_thread(
                create_snapshot,
                repo_root,
                target_sha,
                dest,
                release_id=release_id,
                provenance_mode="main",
                update_root=Path(update_root),
            )
            created = True
            await self._host.reload_packages(
                dest,
                release_id=release_id,
                expected_sha=target_sha,
            )
        except Exception as exc:
            if created and dest.exists():
                refs = self._host.status().get("snapshotRefs") or {}
                if str(dest.resolve()) not in {str(Path(p).resolve()) for p in refs}:
                    shutil.rmtree(dest, ignore_errors=True)
            self._state = "failed"
            self._last_failed_sha = target_sha
            self._last_error = f"{getattr(exc, 'code', type(exc).__name__)}: {str(exc)[:200]}"
            log("warn", "hotupdate.auto.apply_failed", targetSha=target_sha[:12], error=self._last_error)
            return

        self._last_failed_sha = None
        self._last_applied_sha = target_sha
        self._last_error = None
        self._restart_reasons = []
        self._state = "updated"
        log("info", "hotupdate.auto.updated", targetSha=target_sha[:12], releaseId=release_id)
        if self._config.auto_gc:
            refs = self._host.status().get("snapshotRefs") or {}
            deleted = await asyncio.to_thread(_gc_unreferenced_snapshots, Path(update_root), refs)
            self._gc_deleted_count = len(deleted)

    async def _attempt_idle_restart(self, repo_root: Path, target_sha: str, reasons: list[str]) -> None:
        blockers = await self._check_idle_for_restart()
        if blockers:
            self._state = "waiting_for_idle"
            self._idle_blockers = blockers
            log("info", "hotupdate.auto.waiting_for_idle", targetSha=target_sha[:12], blockers=blockers)
            return

        ok, why = await asyncio.to_thread(self._can_fast_forward_worktree, repo_root, target_sha)
        if not ok:
            self._state = "restart_blocked"
            self._last_error = why
            log("warn", "hotupdate.auto.restart_blocked", targetSha=target_sha[:12], reason=why)
            return

        has_migration = any("database migration changed" in r for r in reasons)
        if has_migration and self._config.config_file:
            backup = self._backup_fn or _default_backup
            try:
                await asyncio.to_thread(backup, self._config.config_file, repo_root)
            except Exception as exc:
                self._state = "failed"
                self._last_failed_sha = target_sha
                self._last_error = str(exc)[:200]
                return

        merge = await asyncio.to_thread(_run_git, repo_root, "merge", "--ff-only", target_sha)
        if merge.returncode != 0:
            self._state = "restart_blocked"
            self._last_error = (merge.stderr or merge.stdout or "git merge --ff-only failed").strip()[:200]
            return

        from scripts.restart_handoff import spawn_restart_handoff

        handoff = self._handoff_fn or spawn_restart_handoff
        try:
            await asyncio.to_thread(
                handoff,
                os.getpid(),
                self._config.restart_command,
                cwd=repo_root,
                timeout_seconds=30.0,
            )
        except Exception as exc:
            self._state = "failed"
            self._last_failed_sha = target_sha
            self._last_error = f"handoff failed: {str(exc)[:200]}"
            return

        self._state = "restarting"
        self._last_error = None
        self._restarting = True
        log("info", "hotupdate.auto.restarting", targetSha=target_sha[:12])
        assert self._request_shutdown is not None
        self._request_shutdown()

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self._config.enabled,
            "intervalSeconds": self._config.interval_seconds,
            "remote": self._config.remote,
            "branch": self._config.branch,
            "allowRestart": self._config.allow_restart,
            "state": self._state,
            "restarting": self._restarting,
            "lastCheckedAt": self._last_checked_at,
            "lastTargetSha": self._last_target_sha,
            "lastAppliedSha": self._last_applied_sha,
            "lastFailedSha": self._last_failed_sha,
            "lastError": self._last_error,
            "restartReasons": list(self._restart_reasons),
            "idleBlockers": list(self._idle_blockers),
            "lastGcDeletedCount": self._gc_deleted_count,
            "consecutiveFetchFailures": self._consecutive_fetch_failures,
        }
