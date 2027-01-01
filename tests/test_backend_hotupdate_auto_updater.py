"""Tests for built-in AutoUpdater, control endpoint, and runtime_config validation."""
from __future__ import annotations

from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import types
import unittest
from typing import Any

import httpx
from fastapi import FastAPI
from pydantic import BaseModel

from backend.contracts.openapi import export_openapi
from backend.contracts.registry import OperationRegistry
from backend.core.config import BackendSettings
from backend.hotupdate.auto_updater import (
    AutoUpdater,
    AutoUpdaterConfig,
    _IDLE_RECEIPT_WINDOW_SECONDS,
    _IDLE_RUN_WINDOW_SECONDS,
)
from backend.hotupdate.control import create_control_app
from backend.hotupdate.host import RuntimeHost
from backend.hotupdate.snapshot import create_snapshot
from scripts.runtime_config import apply_start_config_defaults, validate_hotupdate_config_args
from scripts.start import build_cli_parser

_PROTECTED = (
    "backend/core/db.py", "backend/core/config.py", "backend/core/errors.py",
    "backend/engine/queue.py", "backend/engine/scheduler.py",
    "backend/engine/contracts.py", "backend/engine/tela_serve.py", "backend/domains/credits/units.py",
)
_PACKAGE_JSON = '{"name":"fixture","private":true,"version":"0.15.2","scripts":{"start":"bun src.mjs"}}'


class _Health(BaseModel):
    status: str


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        [
            "git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args,
        ],
        cwd=repo,
        text=True,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    ).strip()


def _init_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "--quiet", "--initial-branch=main", "--template=")
    for rel in _PROTECTED:
        _write(repo / rel, "base")
    _write(repo / "backend/requirements.txt", "same")
    _write(repo / "backend/migrations/0001_initial.sql", "SELECT 1")
    _write(repo / "backend/domains/feature.py", "v = 1")
    _write(repo / "package.json", _PACKAGE_JSON)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    return _git(repo, "rev-parse", "HEAD")


def _commit_on_target(repo: Path, parent: str, rel: str, content: str, msg: str) -> str:
    # Create a commit on a temporary branch so local main worktree stays at base.
    branch = f"remote-sim-{abs(hash((parent, rel, msg))) % 100000}"
    _git(repo, "branch", branch, parent)
    _git(repo, "checkout", "-q", branch)
    _write(repo / rel, content)
    _git(repo, "add", rel)
    _git(repo, "commit", "-qm", msg)
    sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "branch", "-D", branch)
    return sha


def _make_app(*, public: bool) -> FastAPI:
    app = FastAPI(openapi_url=None)
    registry = OperationRegistry()
    app.state.registry = registry

    async def health() -> _Health:
        return _Health(status="ok")

    registry.operation(
        op_id="health", method="GET", path="/api/health", access="public",
        summary="health", response_model=_Health,
    )(health)
    app.add_api_route("/api/health", health, methods=["GET"], response_model=_Health, operation_id="health")

    @app.get("/api/v1/openapi.json", include_in_schema=False)
    async def openapi() -> dict[str, Any]:
        return export_openapi(app, registry, audience="user-only" if public else "admin")

    return app


class _IdleDb:
    def __init__(self, *, active_runs: int = 0, active_packages: int = 0) -> None:
        self.is_open = True
        self.active_runs = active_runs
        self.active_packages = active_packages

    async def close(self) -> None:
        self.is_open = False

    @asynccontextmanager
    async def read_only_tx(self):
        yield _IdleCursor(self)


class _IdleCursor:
    def __init__(self, db: _IdleDb) -> None:
        self.db = db
        self._result: Any = None

    async def execute(self, sql: str, _params: Any = ()) -> None:
        if "MAX(version)" in sql:
            self._result = (1,)
        elif "external_task_receipts" in sql:
            self._result = (self.db.active_runs, self.db.active_packages, 0)
        else:
            raise AssertionError(f"unexpected SQL: {sql}")

    async def fetchone(self) -> Any:
        return self._result


_TERMINAL_STATUSES = {
    "runs": {"completed", "failed", "cancelled", "stale"},
    "code_package_runs": {"completed", "failed"},
    "external_task_receipts": {"completed", "failed"},
}


# Idle-SQL run guard: the receipt sub-query must exclude receipts whose run is
# already terminal. ``NOT EXISTS`` is required (fail-closed): a receipt without a
# matching ``runs`` row must keep blocking idle.
_RECEIPT_RUN_GUARD = re.compile(
    r"(NOT )?EXISTS \( SELECT 1 FROM runs rr WHERE rr\.run_id = r\.run_id"
    r" AND rr\.status (NOT )?IN \(([^)]*)\) \)",
    re.IGNORECASE,
)


def _receipt_run_guard(sql: str) -> tuple[bool, bool, set[str]] | None:
    """Derive the receipt→run filter the executed SQL actually asks for."""
    match = _RECEIPT_RUN_GUARD.search(" ".join(sql.split()))
    if match is None:
        return None
    statuses = {item.strip().strip("'") for item in match.group(3).split(",")}
    return bool(match.group(1)), bool(match.group(2)), statuses


class _WindowedIdleDb:
    """In-memory stand-in for the idle-check SQL that honours ``updated_at`` windows.

    ``receipt_runs`` maps a receipt row index to its run status; a missing entry
    means the receipt has no matching ``runs`` row at all.
    """

    def __init__(
        self,
        *,
        runs: list[tuple[str | None, float]] = (),
        package_runs: list[tuple[str | None, float]] = (),
        receipts: list[tuple[str | None, float]] = (),
        receipt_runs: dict[int, str | None] | None = None,
    ) -> None:
        self.is_open = True
        self.rows = {
            "runs": list(runs),
            "code_package_runs": list(package_runs),
            "external_task_receipts": list(receipts),
        }
        self.receipt_runs = dict(receipt_runs or {})
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    async def close(self) -> None:
        self.is_open = False

    @asynccontextmanager
    async def read_only_tx(self):
        yield _WindowedIdleCursor(self)


class _WindowedIdleCursor:
    def __init__(self, db: _WindowedIdleDb) -> None:
        self.db = db
        self._result: Any = None

    async def execute(self, sql: str, params: Any = ()) -> None:
        bound = tuple(params)
        self.db.executed.append((sql, bound))
        if "external_task_receipts" not in sql:
            raise AssertionError(f"unexpected SQL: {sql}")
        if sql.count("%s") != len(bound) or len(bound) != 3:
            raise AssertionError(f"expected 3 bound window params, got {bound!r} for SQL: {sql}")
        windowed = sql.count("updated_at") >= 3
        run_guard = _receipt_run_guard(sql)
        counts: list[int] = []
        for table, window_seconds in zip(
            ("runs", "code_package_runs", "external_task_receipts"), bound, strict=True
        ):
            terminal = _TERMINAL_STATUSES[table]
            count = 0
            for index, (status, age_seconds) in enumerate(self.db.rows[table]):
                if status is not None and status in terminal:
                    continue
                if windowed and age_seconds > window_seconds:
                    continue
                if table == "external_task_receipts" and run_guard is not None:
                    exists_negated, status_negated, run_statuses = run_guard
                    run_status = self.db.receipt_runs.get(index)
                    run_exists = run_status is not None
                    matched = run_exists and ((run_status in run_statuses) != status_negated)
                    # ``NOT EXISTS`` drops rows whose run sub-query matched.
                    if matched if exists_negated else not matched:
                        continue
                count += 1
            counts.append(count)
        self._result = tuple(counts)

    async def fetchone(self) -> Any:
        return self._result


class _FakeRunStore:
    async def claim_next(self, *_args: Any) -> None:
        return None

    async def recover_expired(self, *_args: Any, **_kwargs: Any) -> int:
        return 0


class AutoUpdaterTests(unittest.IsolatedAsyncioTestCase):
    async def _make_host(self, root: Path, repo: Path, updates: Path, base_sha: str, *, db: _IdleDb | None = None):
        snap0 = updates / "baseline"
        create_snapshot(repo, base_sha, snap0, release_id="base", provenance_mode="main", update_root=updates)
        settings = BackendSettings(source_root=repo, data_dir=root / "data", release_id="base")
        host = RuntimeHost(
            settings=settings,
            db=db or _IdleDb(),
            run_store=_FakeRunStore(),
            update_root=updates,
            dispatcher=types.SimpleNamespace(in_flight=0, running=True),
        )
        await host.start(snap0, release_id="base")
        self.addAsyncCleanup(host.close)
        return host

    async def test_hot_update_auto_gc_and_up_to_date(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, updates = root / "repo", root / "updates"
            updates.mkdir()
            base_sha = _init_repo(repo)
            host = await self._make_host(root, repo, updates, base_sha)

            # Create an old unreferenced snapshot (aged past GC grace window)
            # and a brand-new unreferenced snapshot (must be preserved during grace window).
            import time as _time
            stale = updates / "stale-old"
            _write(stale / "manifest.json", "{}")
            old_ts = _time.time() - 600.0
            os.utime(stale / "manifest.json", (old_ts, old_ts))
            fresh = updates / "fresh-manual"
            _write(fresh / "manifest.json", "{}")

            feat_sha = _commit_on_target(repo, base_sha, "scene-packages/drama_studio/index.mjs", "export const v = 2;", "pkg feat")
            updater = AutoUpdater(
                host,
                AutoUpdaterConfig(enabled=True, auto_gc=True),
                fetch_fn=lambda *_a: feat_sha,
            )
            host.attach_auto_updater(updater)

            res = await updater.check_once()
            self.assertEqual(res["state"], "updated")
            self.assertEqual(host.current.source_sha, feat_sha)
            self.assertFalse(stale.exists())
            self.assertTrue(fresh.exists())
            self.assertEqual(res["lastGcDeletedCount"], 1)

            res2 = await updater.check_once()
            self.assertEqual(res2["state"], "up_to_date")
            self.assertEqual(host.status()["autoUpdate"]["state"], "up_to_date")

    async def test_failed_sha_is_skipped_until_manual_or_new_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, updates = root / "repo", root / "updates"
            updates.mkdir()
            base_sha = _init_repo(repo)
            host = await self._make_host(root, repo, updates, base_sha)
            bad_sha = _commit_on_target(repo, base_sha, "scene-packages/drama_studio/index.mjs", "export const v = 2;", "pkg feat")

            calls = 0
            orig_reload = host.reload_packages

            async def flaky(*args: Any, **kwargs: Any) -> dict[str, Any]:
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise RuntimeError("boom")
                return await orig_reload(*args, **kwargs)

            host.reload_packages = flaky  # type: ignore[method-assign]
            updater = AutoUpdater(host, AutoUpdaterConfig(enabled=True), fetch_fn=lambda *_a: bad_sha)
            r1 = await updater.check_once(manual=False)
            self.assertEqual(r1["state"], "failed")
            self.assertEqual(r1["lastFailedSha"], bad_sha)

            r2 = await updater.check_once(manual=False)
            self.assertEqual(r2["state"], "skipped_failed")
            self.assertEqual(calls, 1)

            r3 = await updater.check_once(manual=True)
            self.assertEqual(r3["state"], "updated")
            self.assertEqual(calls, 2)

    async def test_fetch_failure_is_non_fatal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, updates = root / "repo", root / "updates"
            updates.mkdir()
            base_sha = _init_repo(repo)
            host = await self._make_host(root, repo, updates, base_sha)

            def fail_fetch(*_a: Any) -> str:
                raise RuntimeError("network offline")

            updater = AutoUpdater(host, AutoUpdaterConfig(enabled=True), fetch_fn=fail_fetch)
            res = await updater.check_once()
            self.assertEqual(res["state"], "fetch_failed")
            self.assertIn("network offline", res["lastError"])

    async def test_dependency_change_stays_manual_restart_required(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, updates = root / "repo", root / "updates"
            updates.mkdir()
            base_sha = _init_repo(repo)
            host = await self._make_host(root, repo, updates, base_sha)
            dep_sha = _commit_on_target(repo, base_sha, "backend/requirements.txt", "changed==2.0", "deps")

            shutdowns: list[bool] = []
            updater = AutoUpdater(
                host,
                AutoUpdaterConfig(enabled=True, allow_restart=True, restart_command=("py", "start.py")),
                request_shutdown=lambda: shutdowns.append(True),
                fetch_fn=lambda *_a: dep_sha,
            )
            res = await updater.check_once()
            self.assertEqual(res["state"], "manual_restart_required")
            self.assertEqual(shutdowns, [])

    async def test_protected_change_waits_for_idle_checks_dirty_then_self_restarts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, updates = root / "repo", root / "updates"
            updates.mkdir()
            base_sha = _init_repo(repo)
            db = _IdleDb(active_packages=1)
            host = await self._make_host(root, repo, updates, base_sha, db=db)
            prot_sha = _commit_on_target(repo, base_sha, "backend/core/errors.py", "updated", "protected")

            handoffs: list[tuple[int, tuple[str, ...]]] = []
            shutdowns: list[bool] = []
            updater = AutoUpdater(
                host,
                AutoUpdaterConfig(enabled=True, allow_restart=True, restart_command=("py", "start.py")),
                request_shutdown=lambda: shutdowns.append(True),
                fetch_fn=lambda *_a: prot_sha,
                handoff_fn=lambda wait_pid, cmd, **_kw: handoffs.append((wait_pid, tuple(cmd))) or 12345,
            )

            # Active package row blocks restart.
            r_busy = await updater.check_once()
            self.assertEqual(r_busy["state"], "waiting_for_idle")
            self.assertIn("db.packageRuns=1", r_busy["idleBlockers"])
            self.assertEqual(handoffs, [])

            # Dirty worktree blocks restart.
            db.active_packages = 0
            dirty_file = repo / "untracked.tmp"
            dirty_file.write_text("dirty", encoding="utf-8")
            r_dirty = await updater.check_once()
            self.assertEqual(r_dirty["state"], "restart_blocked")
            self.assertEqual(handoffs, [])
            dirty_file.unlink()

            # Idle + clean fast-forwards main, spawns handoff, requests shutdown.
            r_restart = await updater.check_once()
            self.assertEqual(r_restart["state"], "restarting")
            self.assertTrue(r_restart["restarting"])
            self.assertEqual(len(handoffs), 1)
            self.assertEqual(shutdowns, [True])
            self.assertEqual(_git(repo, "rev-parse", "HEAD"), prot_sha)

    async def _idle_blockers(self, db: _WindowedIdleDb) -> tuple[list[str], list[tuple[str, tuple[Any, ...]]]]:
        host = types.SimpleNamespace(admission_activity=lambda: {}, db=db)
        updater = AutoUpdater(host, AutoUpdaterConfig(enabled=True))
        return await updater._check_idle_for_restart(), db.executed

    async def test_idle_check_ignores_historical_non_terminal_rows(self) -> None:
        three_days = 3 * 24 * 60 * 60
        db = _WindowedIdleDb(
            runs=[("running", three_days)],
            package_runs=[("running", three_days)],
            receipts=[("submitted", three_days)],
        )
        blockers, executed = await self._idle_blockers(db)
        self.assertEqual(blockers, [])
        self.assertEqual(len(executed), 1)

    async def test_idle_check_counts_recent_non_terminal_rows(self) -> None:
        db = _WindowedIdleDb(
            runs=[("running", 60.0), ("completed", 60.0)],
            package_runs=[("running", 60.0), ("failed", 60.0)],
            receipts=[("submitted", 60.0), ("completed", 60.0)],
        )
        blockers, _ = await self._idle_blockers(db)
        self.assertEqual(blockers, ["db.runs=1", "db.packageRuns=1", "db.externalReceipts=1"])

    async def test_idle_check_window_boundaries(self) -> None:
        db = _WindowedIdleDb(
            runs=[
                ("running", _IDLE_RUN_WINDOW_SECONDS),
                ("queued", _IDLE_RUN_WINDOW_SECONDS + 1),
            ],
            package_runs=[("running", _IDLE_RUN_WINDOW_SECONDS + 1)],
            receipts=[
                ("submitted", _IDLE_RECEIPT_WINDOW_SECONDS),
                ("unknown", _IDLE_RECEIPT_WINDOW_SECONDS + 1),
            ],
        )
        blockers, _ = await self._idle_blockers(db)
        self.assertEqual(blockers, ["db.runs=1", "db.externalReceipts=1"])

    async def test_idle_check_ignores_receipts_of_completed_run(self) -> None:
        # Production shape (2026-12-27): receipts still submitted/unknown while
        # their run already reached a terminal state must not block idle.
        db = _WindowedIdleDb(
            receipts=[("submitted", 60.0), ("unknown", 60.0)],
            receipt_runs={0: "completed", 1: "completed"},
        )
        blockers, _ = await self._idle_blockers(db)
        self.assertEqual(blockers, [])

    async def test_idle_check_ignores_receipts_of_stale_or_failed_run(self) -> None:
        db = _WindowedIdleDb(
            receipts=[("submitted", 60.0), ("submitting", 60.0), ("unknown", 60.0)],
            receipt_runs={0: "stale", 1: "failed", 2: "cancelled"},
        )
        blockers, _ = await self._idle_blockers(db)
        self.assertEqual(blockers, [])

    async def test_idle_check_counts_receipts_of_live_run(self) -> None:
        db = _WindowedIdleDb(
            receipts=[("submitted", 60.0), ("submitted", 60.0), ("submitted", 60.0)],
            receipt_runs={0: "running", 1: "queued", 2: "waiting"},
        )
        blockers, _ = await self._idle_blockers(db)
        self.assertEqual(blockers, ["db.externalReceipts=3"])

    async def test_idle_check_keeps_receipts_without_run_row(self) -> None:
        # Fail-closed: a receipt whose run row is missing cannot be proven done.
        db = _WindowedIdleDb(
            receipts=[("submitted", 60.0)],
            receipt_runs={},
        )
        blockers, _ = await self._idle_blockers(db)
        self.assertEqual(blockers, ["db.externalReceipts=1"])

    async def test_idle_check_window_still_applies_to_live_run_receipts(self) -> None:
        db = _WindowedIdleDb(
            receipts=[
                ("submitted", _IDLE_RECEIPT_WINDOW_SECONDS),
                ("submitted", _IDLE_RECEIPT_WINDOW_SECONDS + 1),
            ],
            receipt_runs={0: "running", 1: "running"},
        )
        blockers, _ = await self._idle_blockers(db)
        self.assertEqual(blockers, ["db.externalReceipts=1"])

    async def test_idle_check_sql_binds_recent_window_parameters(self) -> None:
        db = _WindowedIdleDb()
        _, executed = await self._idle_blockers(db)
        self.assertEqual(len(executed), 1)
        sql, params = executed[0]
        self.assertEqual(_IDLE_RUN_WINDOW_SECONDS, 2 * 60 * 60)
        self.assertEqual(_IDLE_RECEIPT_WINDOW_SECONDS, 24 * 60 * 60)
        self.assertEqual(
            params,
            (_IDLE_RUN_WINDOW_SECONDS, _IDLE_RUN_WINDOW_SECONDS, _IDLE_RECEIPT_WINDOW_SECONDS),
        )
        self.assertEqual(sql.count("%s"), 3)
        self.assertEqual(sql.count("updated_at"), 3)
        for table in ("FROM runs", "FROM code_package_runs", "FROM external_task_receipts"):
            self.assertIn(table, sql)
        # The receipt sub-query must keep excluding receipts of terminal runs,
        # fail-closed on missing run rows; deleting the guard must not stay green.
        flat = " ".join(sql.split())
        self.assertIn("NOT EXISTS ( SELECT 1 FROM runs rr", flat)
        self.assertIn("rr.run_id = r.run_id", flat)
        self.assertIn("rr.status IN (", flat)
        self.assertNotIn("rr.status NOT IN", flat)
        guard = _receipt_run_guard(sql)
        self.assertIsNotNone(guard)
        assert guard is not None
        self.assertEqual(guard, (True, False, {"completed", "failed", "cancelled", "stale"}))
        for literal in ("7200", "86400", "2 hours", "24 hours", "interval '2", "interval '24"):
            self.assertNotIn(literal, sql)

    async def test_control_endpoint_triggers_manual_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, updates = root / "repo", root / "updates"
            updates.mkdir()
            base_sha = _init_repo(repo)
            host = await self._make_host(root, repo, updates, base_sha)
            updater = AutoUpdater(host, AutoUpdaterConfig(enabled=True), fetch_fn=lambda *_a: base_sha)
            host.attach_auto_updater(updater)

            app = create_control_app(host, token="tok")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ctl") as client:
                resp = await client.post("/auto-update/check", headers={"Authorization": "Bearer tok"})
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json()["state"], "up_to_date")

    async def test_fetch_failure_logs_category_and_scrubbed_summary(self) -> None:
        from backend.core.log_buffer import LogFilter
        from backend.core.logging import configure_logging, reset_logging_for_tests
        from backend.hotupdate.snapshot import HotUpdateError

        cases = [
            (
                HotUpdateError(
                    "HOT_UPDATE_FETCH_FAILED",
                    r"git fetch failed: fatal: unable to access 'https://u:pw@github.com/org/repo.git/': Could not resolve host: github.com",
                    "fetch",
                ),
                "network_error",
            ),
            (
                HotUpdateError(
                    "HOT_UPDATE_FETCH_FAILED",
                    "git fetch failed: fatal: Authentication failed for 'https://token@github.com/org/repo.git/'",
                    "fetch",
                ),
                "auth_failed",
            ),
            (
                subprocess.TimeoutExpired(cmd=["git", "fetch"], timeout=30),
                "timeout",
            ),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            sha = _init_repo(repo)
            host = types.SimpleNamespace(
                settings=types.SimpleNamespace(source_root=repo),
                current=types.SimpleNamespace(source_sha=sha),
            )
            for exc, expected_category in cases:
                runtime = configure_logging(db_enabled=False, stderr=False)
                try:
                    def _boom(*_args: Any, _exc: Exception = exc) -> str:
                        raise _exc

                    updater = AutoUpdater(
                        host,
                        AutoUpdaterConfig(enabled=True, remote="origin", branch="main"),
                        fetch_fn=_boom,
                    )
                    status = await updater.check_once(manual=True)
                    self.assertEqual(status["state"], "fetch_failed")
                    entries = runtime.buffer.query(
                        LogFilter(event="hotupdate.auto.fetch_failed"), limit=5
                    ).entries
                    self.assertEqual(len(entries), 1)
                    fields = entries[0].fields
                    self.assertNotIn("error", fields)
                    self.assertEqual(fields["errorCategory"], expected_category)
                    self.assertEqual(fields["remote"], "origin")
                    self.assertEqual(fields["branch"], "main")
                    self.assertTrue(fields["errorSummary"])
                    self.assertNotIn("u:pw@", fields["errorSummary"])
                    self.assertNotIn("token@", fields["errorSummary"])
                finally:
                    reset_logging_for_tests()

    async def test_fetch_backoff_log_throttling_and_recovery(self) -> None:
        from backend.core.log_buffer import LogFilter
        from backend.core.logging import configure_logging, reset_logging_for_tests
        from backend.hotupdate.snapshot import HotUpdateError

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            sha = _init_repo(repo)
            host = types.SimpleNamespace(
                settings=types.SimpleNamespace(source_root=repo),
                current=types.SimpleNamespace(source_sha=sha),
            )
            state: dict[str, Any] = {"fail": True, "err": HotUpdateError("HOT_UPDATE_FETCH_FAILED", "git fetch failed: connection reset", "fetch")}

            def _fetch(*_args: Any) -> str:
                if state["fail"]:
                    raise state["err"]
                return sha

            runtime = configure_logging(db_enabled=False, stderr=False)
            try:
                updater = AutoUpdater(
                    host,
                    AutoUpdaterConfig(enabled=True, interval_seconds=60.0, remote="origin", branch="main"),
                    fetch_fn=_fetch,
                )
                self.assertEqual(updater.next_poll_delay(), 60.0)

                delays: list[float] = []
                for i in range(1, 11):
                    st = await updater.check_once(manual=False)
                    self.assertEqual(st["consecutiveFetchFailures"], i)
                    delays.append(updater.next_poll_delay())
                self.assertEqual(delays[:4], [120.0, 240.0, 480.0, 480.0])
                self.assertTrue(all(d <= 600.0 for d in delays))

                # Logged only on failures 1, 3, and 10 (throttled!).
                entries = runtime.buffer.query(LogFilter(event="hotupdate.auto.fetch_failed"), limit=50).entries
                counts = sorted(e.fields.get("consecutiveFailures") for e in entries)
                self.assertEqual(counts, [1, 3, 10])

                # Category change logs immediately.
                state["err"] = HotUpdateError("HOT_UPDATE_FETCH_FAILED", "git fetch failed: Authentication failed", "fetch")
                await updater.check_once(manual=False)
                entries_cat = runtime.buffer.query(LogFilter(event="hotupdate.auto.fetch_failed"), limit=50).entries
                self.assertEqual(entries_cat[0].fields.get("errorCategory"), "auth_failed")
                self.assertEqual(entries_cat[0].fields.get("consecutiveFailures"), 11)

                # Manual check logs immediately even if category unchanged.
                await updater.check_once(manual=True)
                entries_manual = runtime.buffer.query(LogFilter(event="hotupdate.auto.fetch_failed"), limit=50).entries
                self.assertEqual(entries_manual[0].fields.get("consecutiveFailures"), 12)

                # Recovery resets counter, delay, and emits hotupdate.auto.fetch_recovered.
                state["fail"] = False
                ok_status = await updater.check_once(manual=False)
                self.assertEqual(ok_status["state"], "up_to_date")
                self.assertEqual(ok_status["consecutiveFetchFailures"], 0)
                self.assertEqual(updater.next_poll_delay(), 60.0)
                rec_entries = runtime.buffer.query(LogFilter(event="hotupdate.auto.fetch_recovered"), limit=5).entries
                self.assertEqual(len(rec_entries), 1)
                self.assertEqual(rec_entries[0].fields.get("previousFailures"), 12)
            finally:
                reset_logging_for_tests()

    @staticmethod
    async def _noop(_claimed: Any) -> None:
        return None


class AutoUpdaterConfigValidationTests(unittest.TestCase):
    def test_config_validation_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "workbench.json"
            cfg.write_text(json.dumps({
                "hotUpdateEnabled": True,
                "updateRoot": str(root / "updates"),
                "autoUpdateEnabled": True,
                "autoUpdateIntervalSeconds": 60,
                "autoUpdateAllowRestart": True,
            }), encoding="utf-8")
            args = apply_start_config_defaults(
                build_cli_parser(), ["--config-file", str(cfg)], source_root=root / "source"
            )
            validate_hotupdate_config_args(args)
            self.assertTrue(args.auto_update_enabled)
            self.assertTrue(args.auto_update_allow_restart)

            cfg.write_text(json.dumps({
                "hotUpdateEnabled": True,
                "updateRoot": str(root / "updates"),
                "autoUpdateEnabled": True,
                "autoUpdateIntervalSeconds": 2,
            }), encoding="utf-8")
            too_fast = apply_start_config_defaults(
                build_cli_parser(), ["--config-file", str(cfg)], source_root=root / "source"
            )
            with self.assertRaises(ValueError):
                validate_hotupdate_config_args(too_fast)

            cfg.write_text(json.dumps({"autoUpdateAllowRestart": True}), encoding="utf-8")
            no_auto = apply_start_config_defaults(
                build_cli_parser(), ["--config-file", str(cfg)], source_root=root / "source"
            )
            with self.assertRaises(ValueError):
                validate_hotupdate_config_args(no_auto)

            cfg.write_text(json.dumps({
                "hotUpdateEnabled": True,
                "updateRoot": str(root / "updates"),
                "autoUpdateEnabled": True,
                "autoUpdateRemote": "--upload-pack=bad",
            }), encoding="utf-8")
            bad_remote = apply_start_config_defaults(
                build_cli_parser(), ["--config-file", str(cfg)], source_root=root / "source"
            )
            with self.assertRaises(ValueError):
                validate_hotupdate_config_args(bad_remote)

    def test_restart_handoff_wait_for_pid_handles_access_denied_and_missing(self) -> None:
        from unittest.mock import MagicMock, patch
        from scripts import restart_handoff

        if os.name == "nt":
            fake_k32 = MagicMock()
            fake_k32.OpenProcess.return_value = 0
            with patch("scripts.restart_handoff.ctypes.WinDLL", return_value=fake_k32):
                # ERROR_ACCESS_DENIED (5) must fail closed (treat as alive).
                with patch("scripts.restart_handoff.ctypes.get_last_error", return_value=5):
                    self.assertFalse(restart_handoff._win32_wait_for_pid(999999, 0.1))
                # ERROR_INVALID_PARAMETER (87) confirms PID exited.
                with patch("scripts.restart_handoff.ctypes.get_last_error", return_value=87):
                    self.assertTrue(restart_handoff._win32_wait_for_pid(999999, 0.1))
            # Self PID with 0s timeout must return False.
            self.assertFalse(restart_handoff.wait_for_pid(os.getpid(), 0.0))

    def test_restart_handoff_spawn_flags_hide_console_without_detaching(self) -> None:
        from unittest.mock import patch
        from scripts import restart_handoff

        fake_proc = types.SimpleNamespace(pid=4242)
        # Windows branch: hide the console but never use DETACHED_PROCESS, because the
        # venv launcher stub would then create a *visible* console for its child.
        with patch("scripts.restart_handoff.os.name", "nt"), patch(
            "scripts.restart_handoff.subprocess.Popen", return_value=fake_proc
        ) as popen:
            pid = restart_handoff.spawn_detached(["python", "-c", "pass"], cwd=Path.cwd())

        self.assertEqual(pid, 4242)
        kwargs = popen.call_args.kwargs
        flags = kwargs["creationflags"]
        self.assertEqual(flags & subprocess.CREATE_NO_WINDOW, subprocess.CREATE_NO_WINDOW)
        self.assertEqual(
            flags & subprocess.CREATE_NEW_PROCESS_GROUP, subprocess.CREATE_NEW_PROCESS_GROUP
        )
        self.assertEqual(flags & subprocess.DETACHED_PROCESS, 0)
        self.assertNotIn("start_new_session", kwargs)
        for key in ("stdin", "stdout", "stderr"):
            self.assertIs(kwargs[key], subprocess.DEVNULL)

        # POSIX branch: session leader instead of Windows creation flags.
        with patch("scripts.restart_handoff.os.name", "posix"), patch(
            "scripts.restart_handoff.subprocess.Popen", return_value=fake_proc
        ) as popen_posix:
            restart_handoff.spawn_detached(["python"], cwd=Path.cwd())

        posix_kwargs = popen_posix.call_args.kwargs
        self.assertTrue(posix_kwargs["start_new_session"])
        self.assertNotIn("creationflags", posix_kwargs)


if __name__ == "__main__":
    unittest.main()
