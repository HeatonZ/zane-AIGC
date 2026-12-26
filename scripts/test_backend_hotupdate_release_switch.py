"""Tests for AdmissionGate automated drain-then-switch releases and watchdog config."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
from fastapi import FastAPI
from pydantic import BaseModel

from backend.contracts.openapi import export_openapi
from backend.contracts.registry import OperationRegistry
from backend.core.config import BackendSettings
from backend.core.errors import ApiError
from backend.hotupdate.admission import AdmissionGate
from backend.hotupdate.control import create_control_app
from backend.hotupdate.host import GenerationBundle, RuntimeHost
from backend.hotupdate.snapshot import HotUpdateError
from scripts.runtime_config import apply_start_config_defaults, validate_hotupdate_config_args
from scripts.start import build_cli_parser

_SOURCE_SHA = "a" * 40
_PROTECTED = (
    "backend/core/db.py", "backend/core/config.py", "backend/core/errors.py",
    "backend/engine/queue.py", "backend/engine/scheduler.py",
    "backend/engine/contracts.py", "backend/engine/tela_serve.py", "backend/domains/credits/units.py",
)
_PACKAGE_JSON = '{"name":"fixture","private":true,"version":"0.15.0","scripts":{"start":"bun src.mjs"}}'


class _Health(BaseModel):
    status: str


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _make_snapshot(path: Path, *, release_id: str) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    for rel in _PROTECTED:
        _write(path / rel, "same")
    _write(path / "backend/requirements.txt", "same")
    _write(path / "backend/migrations/0001_initial.sql", "SELECT 1")
    _write(path / "package.json", _PACKAGE_JSON)
    files = {
        item.relative_to(path).as_posix(): hashlib.sha256(item.read_bytes()).hexdigest()
        for item in sorted(path.rglob("*"))
        if item.is_file()
    }
    _write(path / "manifest.json", json.dumps({
        "sourceSha": f"{release_id}-sha",
        "releaseId": release_id,
        "provenanceMode": "dev",
        "files": files,
    }, sort_keys=True))
    return path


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
    async def openapi() -> dict:
        return export_openapi(app, registry, audience="user-only" if public else "admin")

    return app


class _AdmissionDb:
    def __init__(self) -> None:
        self.row: tuple[str, int, UUID | None] = ("open", 0, None)
        self.busy = False
        self.drain_counts = (0, 0, 0, 0, 0)

    async def close(self) -> None:
        return None

    @asynccontextmanager
    async def read_only_tx(self):
        yield _AdmissionCursor(self)

    @asynccontextmanager
    async def write_tx(self):
        yield _AdmissionCursor(self)


class _AdmissionCursor:
    def __init__(self, db: _AdmissionDb) -> None:
        self.db = db
        self._result = None

    async def execute(self, sql: str, params=()):
        q = " ".join(sql.split())
        if q.startswith("SELECT phase, epoch, operation_id FROM release_work_admission"):
            self._result = self.db.row
        elif q.startswith("SELECT COALESCE(MAX(version), 0) FROM schema_migrations"):
            self._result = (1,)
        elif q.startswith("SELECT version, checksum") or q.startswith("SELECT version FROM schema_migrations"):
            self._result = (1,)
        elif q.startswith("UPDATE release_work_admission SET"):
            phase, epoch, op = params
            self.db.row = (phase, epoch, op)
            self._result = (epoch,)
        elif "SELECT EXISTS (" in q:
            self._result = (self.db.busy, False, False, False)
        elif "SELECT (SELECT count(*)" in q:
            self._result = self.db.drain_counts
        else:
            raise AssertionError(f"unexpected SQL: {q}")

    async def fetchone(self):
        return self._result


class _FakeRunStore:
    def __init__(self) -> None:
        self.admission_gate = None

    async def claim_next(self, *_args):
        return None

    async def recover_expired(self, *_args, **_kwargs):
        return 0


class ReleaseSwitchTests(unittest.IsolatedAsyncioTestCase):
    def _make_host(self, db: _AdmissionDb, gate: AdmissionGate, *, fail_validation: bool = False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        snap0 = _make_snapshot(root / "g0", release_id="g0")
        snap1 = _make_snapshot(root / "g1", release_id="g1")
        if fail_validation:
            _write(snap1 / "backend/core/errors.py", "changed")
            files = {
                item.relative_to(snap1).as_posix(): hashlib.sha256(item.read_bytes()).hexdigest()
                for item in sorted(snap1.rglob("*"))
                if item.is_file() and item.name != "manifest.json"
            }
            _write(snap1 / "manifest.json", json.dumps({
                "sourceSha": "g1-sha",
                "releaseId": "g1",
                "provenanceMode": "dev",
                "files": files,
            }, sort_keys=True))

        (root / "src").mkdir(exist_ok=True)
        run_store = _FakeRunStore()
        run_store.admission_gate = gate
        settings = BackendSettings(source_root=root / "src", data_dir=root / "data", is_production=False)

        def build_gen(ctx):
            return {
                "admin_app": _make_app(public=False),
                "public_app": _make_app(public=True),
                "executor": types.SimpleNamespace(execute_claimed=self._noop),
                "services": {
                    "run_service": types.SimpleNamespace(_admission_gate=gate),
                    "package_service": types.SimpleNamespace(_admission_gate=gate),
                },
                "close": lambda: None,
            }

        class _Loader:
            def load_build_module(self):
                return types.SimpleNamespace(build_generation=build_gen)

            def unload(self):
                return None

        host = RuntimeHost(
            settings=settings,
            db=db,
            run_store=run_store,
            scheduler=object(),
            cancel_registry=object(),
            loader_factory=lambda _s, _g: _Loader(),
            admission_gate=gate,
        )
        return host, snap0, snap1

    async def test_enroll_production_auto_opens_only_when_safe(self) -> None:
        db = _AdmissionDb()
        writer = types.SimpleNamespace(db=db, prove=AsyncMock(), lock_foundation=AsyncMock())
        gate = AdmissionGate(db, production_writer=writer, pause_enabled=True, allow_release_switch=True)
        await gate.enroll_production()
        self.assertEqual(db.row, ("open", 1, None))
        self.assertFalse(gate.uncertain)

        # Restart mid-drain must stay uncertain and NOT auto-reopen.
        db2 = _AdmissionDb()
        db2.row = ("draining", 5, UUID(int=1))
        writer2 = types.SimpleNamespace(db=db2, prove=AsyncMock(), lock_foundation=AsyncMock())
        gate2 = AdmissionGate(db2, production_writer=writer2, pause_enabled=True, allow_release_switch=True)
        await gate2.enroll_production()
        self.assertEqual(db2.row[0], "draining")
        self.assertTrue(gate2.uncertain)

    async def test_drain_switch_waits_for_work_then_switches_and_reopens(self) -> None:
        db = _AdmissionDb()
        gate = AdmissionGate(db, pause_enabled=True, allow_release_switch=True)
        host, snap0, snap1 = self._make_host(db, gate)
        await host.start(snap0, release_id="g0")
        try:
            self.assertTrue(host.status()["admission"]["releaseSwitchSupported"])
            # Reject switch without drain while gate is open.
            with self.assertRaises(HotUpdateError) as req:
                await host.hot_update(snap1, release_id="g1", expected_sha="g1-sha", drain=False)
            self.assertEqual(req.exception.code, "HOT_UPDATE_DRAIN_REQUIRED")
            self.assertEqual(host.current.generation_id, "gen_0")

            # Simulate active work clearing shortly after drain starts.
            db.busy = True
            db.drain_counts = (1, 0, 0, 0, 0)

            async def clear_work() -> None:
                await asyncio.sleep(0.25)
                db.busy = False
                db.drain_counts = (0, 0, 0, 0, 0)

            clearer = asyncio.create_task(clear_work())
            result = await host.hot_update(
                snap1, release_id="g1", expected_sha="g1-sha", drain=True, drain_timeout_seconds=5.0
            )
            await clearer
            self.assertEqual(result["current"]["generationId"], "gen_1")
            self.assertEqual(db.row[0], "open")

            # Rollback also drains and reopens cleanly.
            rolled = await host.rollback("gen_0", drain=True, drain_timeout_seconds=5.0)
            self.assertEqual(rolled["current"]["generationId"], "gen_0")
            self.assertEqual(db.row[0], "open")
        finally:
            await host.close()

    async def test_drain_timeout_reopens_gate_and_reports_blockers(self) -> None:
        db = _AdmissionDb()
        gate = AdmissionGate(db, pause_enabled=True, allow_release_switch=True)
        host, snap0, snap1 = self._make_host(db, gate)
        await host.start(snap0, release_id="g0")
        try:
            db.busy = True
            db.drain_counts = (2, 1, 0, 0, 0)
            with self.assertRaises(HotUpdateError) as ctx:
                await host.hot_update(
                    snap1, release_id="g1", expected_sha="g1-sha", drain=True, drain_timeout_seconds=0.15
                )
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_DRAIN_TIMEOUT")
            self.assertIn("runs=2", ctx.exception.message)
            self.assertEqual(host.current.generation_id, "gen_0")
            self.assertEqual(db.row[0], "open")
        finally:
            await host.close()

    async def test_validation_failure_does_not_touch_admission_gate(self) -> None:
        db = _AdmissionDb()
        gate = AdmissionGate(db, pause_enabled=True, allow_release_switch=True)
        host, snap0, snap1 = self._make_host(db, gate, fail_validation=True)
        await host.start(snap0, release_id="g0")
        try:
            with self.assertRaises(HotUpdateError) as ctx:
                await host.hot_update(snap1, release_id="g1", expected_sha="g1-sha", drain=True)
            self.assertEqual(ctx.exception.code, "HOT_UPDATE_PROTECTED_FILE_CHANGED")
            self.assertEqual(db.row, ("open", 0, None))
            self.assertEqual(host.current.generation_id, "gen_0")
        finally:
            await host.close()

    async def test_control_app_reports_release_switch_supported(self) -> None:
        db = _AdmissionDb()
        gate = AdmissionGate(db, pause_enabled=True, allow_release_switch=True)
        host = types.SimpleNamespace(
            admission_gate=gate,
            admission_source_sha=lambda: _SOURCE_SHA,
            admission_worker_count=lambda: 0,
        )
        app = create_control_app(host, token="tok")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ctl") as client:
            resp = await client.get("/admission/status", headers={"Authorization": "Bearer tok"})
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.json()["releaseSwitchSupported"])

    @staticmethod
    async def _noop(_claimed):
        return None


class StartReleaseSwitchConfigTests(unittest.TestCase):
    def test_release_switch_flag_and_mutual_exclusion(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg = root / "workbench.json"
            cfg.write_text(json.dumps({
                "hotUpdateEnabled": True,
                "updateRoot": "F:/updates",
                "requireMainProvenance": True,
                "deployMainSha": _SOURCE_SHA,
                "admissionReleaseSwitch": True,
            }), encoding="utf-8")
            args = apply_start_config_defaults(
                build_cli_parser(), ["--config-file", str(cfg)], source_root=root / "source"
            )
            validate_hotupdate_config_args(args)
            self.assertTrue(args.admission_release_switch)
            self.assertFalse(args.admission_pause_only)

            cfg.write_text(json.dumps({
                "hotUpdateEnabled": True,
                "updateRoot": "F:/updates",
                "requireMainProvenance": True,
                "deployMainSha": _SOURCE_SHA,
                "admissionPauseOnly": True,
                "admissionReleaseSwitch": True,
            }), encoding="utf-8")
            both = apply_start_config_defaults(
                build_cli_parser(), ["--config-file", str(cfg)], source_root=root / "source"
            )
            with self.assertRaises(ValueError):
                validate_hotupdate_config_args(both)


if __name__ == "__main__":
    unittest.main()
