"""M6 tests: offline SQLite->PG19 migration, full reconciliation, legacy password compat, cutover/rollback guards & cleanup."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import create_app
from backend.core.config import BackendSettings
from backend.core.db import Database
from backend.core.security import (
    Principal,
    hash_password_scrypt,
    hash_token,
    normalize_legacy_password_hash,
    verify_password_scrypt,
)
from backend.domains.auth.repo import PostgresAuthRepo
from backend.domains.auth.service import AuthService
from backend.domains.packages.repo import PostgresPackageRepo
from backend.domains.scenes.models import CreateSceneRequest
from backend.domains.scenes.repo import MemorySceneRepo, PostgresSceneRepo
from backend.domains.scenes.service import SceneService
from backend.domains.settings.repo import MemorySettingsRepo, PostgresSettingsRepo
from backend.engine.contracts import CORE_CAPABILITY_IDS
from backend.engine.queue import MemoryRunStore
from backend.domains.runs.service import RunService
from backend.migration.sqlite_to_pg import (
    MigrationPreflightError,
    inspect_sqlite_source,
    migrate_sqlite_to_pg,
    open_sqlite_readonly,
)
from backend.migrations.runner import IncompatibleSchemaError, apply_migrations, check_schema_compatibility

try:
    import psycopg  # type: ignore[import-not-found]  # noqa: F401
    import psycopg_pool  # type: ignore[import-not-found]  # noqa: F401

    HAS_PSYCOPG = True
except Exception:
    HAS_PSYCOPG = False


def _find_pg_bin(exe: str) -> str | None:
    found = shutil.which(exe)
    if found:
        return found
    for candidate_dir in (
        Path(r"F:\soft\PostgreSQL\bin"),
        Path(r"C:\Program Files\PostgreSQL\19\bin"),
        Path(r"D:\Program Files\PostgreSQL\19\bin"),
    ):
        cand = candidate_dir / exe
        if cand.is_file():
            return str(cand)
    return None


INITDB = _find_pg_bin("initdb.exe")
PG_CTL = _find_pg_bin("pg_ctl.exe")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _run_async(coro):
    loop_factory = getattr(asyncio, "SelectorEventLoop", None)
    if loop_factory is not None:
        with asyncio.Runner(loop_factory=loop_factory) as runner:
            return runner.run(coro)
    return asyncio.run(coro)


def _node_legacy_hash(password: str, salt_hex: str = "0123456789abcdef0123456789abcdef") -> str:
    node = shutil.which("node") or "node"
    script = (
        "const c=require('node:crypto');"
        f"const dk=c.scryptSync({json.dumps(password)},{json.dumps(salt_hex)},64).toString('hex');"
        f"process.stdout.write({json.dumps(salt_hex)}+':'+dk);"
    )
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _build_synthetic_legacy_sqlite(db_path: Path, legacy_hash: str) -> dict[str, Any]:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            PRAGMA journal_mode = WAL;
            CREATE TABLE workspace (id INTEGER PRIMARY KEY CHECK(id = 1), revision INTEGER NOT NULL, snapshot_json TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE runs (
              project_directory TEXT NOT NULL, run_id TEXT NOT NULL, status TEXT NOT NULL,
              scene_id TEXT NOT NULL, created_at TEXT NOT NULL, snapshot_json TEXT NOT NULL,
              submission_json TEXT, updated_at TEXT NOT NULL,
              PRIMARY KEY(project_directory, run_id)
            );
            CREATE TABLE run_steps (
              project_directory TEXT NOT NULL, run_id TEXT NOT NULL, step_id TEXT NOT NULL,
              step_index INTEGER NOT NULL, status TEXT NOT NULL, snapshot_json TEXT NOT NULL,
              PRIMARY KEY(project_directory, run_id, step_id)
            );
            CREATE TABLE run_events (
              project_directory TEXT NOT NULL, run_id TEXT NOT NULL, sequence INTEGER NOT NULL,
              type TEXT NOT NULL, created_at TEXT NOT NULL, payload_json TEXT NOT NULL,
              PRIMARY KEY(project_directory, run_id, sequence)
            );
            CREATE TABLE imports (project_directory TEXT PRIMARY KEY, completed_at TEXT NOT NULL);
            CREATE TABLE production_documents (
              project_directory TEXT NOT NULL, collection TEXT NOT NULL, id TEXT NOT NULL,
              revision INTEGER NOT NULL, snapshot_json TEXT NOT NULL, updated_at TEXT NOT NULL,
              PRIMARY KEY(project_directory, collection, id)
            );
            CREATE TABLE credit_accounts (
              user_id TEXT PRIMARY KEY, balance INTEGER NOT NULL CHECK(balance >= 0),
              revision INTEGER NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE credit_entries (
              entry_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, delta INTEGER NOT NULL, balance_after INTEGER NOT NULL,
              kind TEXT NOT NULL, ref_type TEXT, ref_id TEXT, idempotency_key TEXT NOT NULL UNIQUE,
              actor_user_id TEXT, note TEXT, created_at TEXT NOT NULL
            );
            CREATE TABLE redeem_batches (
              batch_id TEXT PRIMARY KEY, name TEXT NOT NULL, face_value INTEGER NOT NULL, code_count INTEGER NOT NULL,
              expires_at TEXT, created_by TEXT, created_at TEXT NOT NULL, note TEXT, package_id TEXT
            );
            CREATE TABLE redeem_codes (
              code_id TEXT PRIMARY KEY, batch_id TEXT NOT NULL, code_hash TEXT NOT NULL UNIQUE, code_hint TEXT NOT NULL,
              face_value INTEGER NOT NULL, status TEXT NOT NULL, redeemed_by TEXT, redeemed_at TEXT, redeem_entry_id TEXT,
              expires_at TEXT, created_at TEXT NOT NULL, code_plain TEXT,
              voided_at TEXT, voided_by TEXT, refund_entry_id TEXT, reclaimed_face_value INTEGER
            );
            PRAGMA user_version = 6;
            """
        )
        now = "2026-12-10T10:00:00.000Z"
        sys_proj = "@zane-system"
        work_proj = r"F:\legacy-projects\demo"
        put_doc = lambda p, c, i, rev, obj: conn.execute(
            "INSERT INTO production_documents VALUES (?, ?, ?, ?, ?, ?)",
            (p, c, i, rev, json.dumps(obj, ensure_ascii=False), now),
        )

        # Users
        put_doc(sys_proj, "users", "u-admin", 2, {
            "id": "u-admin", "revision": 2, "username": "LegacyAdmin", "displayName": "Legacy Admin",
            "passwordHash": legacy_hash, "authVersion": 1, "role": "admin", "enabled": True,
            "sceneIds": ["scene-a"], "packageIds": [], "createdAt": now, "updatedAt": now,
        })
        put_doc(sys_proj, "users", "u-creator", 1, {
            "id": "u-creator", "revision": 1, "username": "creator1", "displayName": "Creator One",
            "passwordHash": hash_password_scrypt("CreatorPass123!"), "authVersion": 1, "role": "user", "enabled": True,
            "sceneIds": ["scene-a"], "packageIds": ["commerce-pack"], "createdAt": now, "updatedAt": now,
        })

        # Credentials & audit-log
        raw_api_token = "legacy_api_secret_token_m6"
        token_sha = hashlib.sha256(raw_api_token.encode("utf-8")).hexdigest()
        put_doc(sys_proj, "credentials", "cred-api-1", 1, {
            "id": "cred-api-1", "revision": 1, "userId": "u-admin", "authVersion": 1,
            "hash": token_sha, "name": "ci-token", "kind": "api", "revoked": False,
            "createdAt": now, "expiresAt": "2099-01-01T00:00:00Z",
        })
        put_doc(sys_proj, "credentials", "audit-log", 1, {
            "id": "audit-log", "revision": 1,
            "entries": [
                {"at": now, "action": "user.create", "actor": "u-admin", "target": "u-creator", "username": "creator1"}
            ],
        })

        # Credits & redeem batches/codes (real Node CreditEntryKind enum values & integer 'li' units)
        conn.execute("INSERT INTO credit_accounts VALUES (?, ?, ?, ?)", ("u-admin", 15000, 2, now))
        conn.execute("INSERT INTO credit_accounts VALUES (?, ?, ?, ?)", ("u-creator", 1000, 3, now))
        entries = [
            ("e1", "u-admin", 20000, 20000, "admin_grant", "admin", "u-admin", "mig:e1", "u-admin", "init", now),
            ("e2", "u-admin", -5000, 15000, "run_settle", "run", "r1", "mig:e2", "u-admin", "run cost", now),
            ("e3", "u-creator", 2000, 2000, "cdk_redeem", "code", "b1-0001", "mig:e3", "u-creator", "redeem", now),
            ("e4", "u-creator", 2000, 4000, "cdk_redeem", "code", "b1-0002", "mig:e4", "u-creator", "redeem2", now),
            ("e5", "u-creator", -2000, 2000, "cdk_refund", "code", "b1-0002", "mig:e5", "u-admin", "void reclaim", now),
            ("e6", "u-creator", -1000, 1000, "run_reserve", "run", "r2", "mig:e6", "u-creator", "run spend", now),
        ]
        conn.executemany("INSERT INTO credit_entries VALUES (?,?,?,?,?,?,?,?,?,?,?)", entries)
        conn.execute(
            "INSERT INTO redeem_batches VALUES (?,?,?,?,?,?,?,?,?)",
            ("b1", "M6 Batch", 2000, 3, None, "u-admin", now, "note", None),
        )
        conn.executemany(
            "INSERT INTO redeem_codes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                ("b1-0001", "b1", hashlib.sha256(b"CODE1").hexdigest(), "ODE1", 2000, "redeemed", "u-creator", now, "e3", None, now, None, None, None, None, 0),
                ("b1-0002", "b1", hashlib.sha256(b"CODE2").hexdigest(), "ODE2", 2000, "void", "u-creator", now, "e4", None, now, "CODE2", now, "u-admin", "e5", 2000),
                ("b1-0003", "b1", hashlib.sha256(b"CODE3").hexdigest(), "ODE3", 2000, "unused", None, None, None, None, now, "CODE3", None, None, None, 0),
            ],
        )

        # Workspace (real Node sceneVersions wrapper shape: { publishedVersionId, versions: [...] })
        wf_a = {
            "id": "scene-a", "sceneId": "scene-a", "name": "Scene Alpha",
            "inputs": [{"key": "prompt", "label": "Prompt", "type": "text"}],
            "outputs": [{"key": "out", "label": "Out", "type": "json"}],
            "steps": [{"id": "s1", "name": "Code", "kind": "capability", "capabilityId": "core.code", "capabilityVersion": "1", "capabilityConfig": {"code": "return { out: 1 };"}}],
        }
        ws_snap = {
            "format": "zane-studio.workspace/v1",
            "revision": 4,
            "scenes": [
                {"id": "scene-a", "title": "Scene Alpha", "shortTitle": "Alpha", "summary": "S", "description": "D", "cover": "/a.svg", "accent": "green", "stages": []}
            ],
            "workflows": {"scene-a": wf_a},
            "sceneVersions": {
                "scene-a": {
                    "publishedVersionId": "pub-a-2",
                    "versions": [
                        {
                            "id": "pub-a-2",
                            "version": "deadbeef",
                            "publishedAt": "2026-12-10T10:05:00.000Z",
                            "scene": {"id": "scene-a", "title": "Scene Alpha v2"},
                            "workflow": wf_a,
                            "optionPresets": [{"id": "preset-1", "name": "Preset 1", "values": ["fast"]}],
                        },
                        {
                            "id": "pub-a-1",
                            "version": "cafebabe",
                            "publishedAt": "2026-12-10T10:00:00.000Z",
                            "scene": {"id": "scene-a", "title": "Scene Alpha v1"},
                            "workflow": wf_a,
                            "optionPresets": [],
                        },
                    ],
                }
            },
            "optionPresets": [{"id": "preset-1", "name": "Preset 1", "values": ["fast"]}],
            "drafts": [{"id": "td-1", "revision": 2, "sceneId": "scene-a", "title": "Admin Draft", "status": "draft", "isFavorite": True}],
        }
        conn.execute("INSERT INTO workspace VALUES (1, 4, ?, ?)", (json.dumps(ws_snap, ensure_ascii=False), now))

        # User drafts
        put_doc(work_proj, "user-drafts", "ud-1", 1, {
            "id": "ud-1", "revision": 1, "userId": "u-creator", "sceneId": "scene-a", "title": "My Draft",
            "inputValues": {"prompt": "hello"}, "updatedAt": now,
        })

        # Runs: completed, queued, waiting, running (inflight!), and retired commerce_pack
        r_done = "11111111-1111-4111-8111-111111111111"
        r_queue = "22222222-2222-4222-8222-222222222222"
        r_wait = "33333333-3333-4333-8333-333333333333"
        r_inflight = "44444444-4444-4444-8444-444444444444"
        r_retired = "55555555-5555-4555-8555-555555555555"

        conn.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)", (
            work_proj, r_done, "completed", "scene-a", now,
            json.dumps({
                "ownerUserId": "u-creator",
                "workflow": wf_a,
                "outputs": [{"a": 1}],
                "revision": 2,
                "credit": {"plan": {"total": 12.5}, "settlement": {"charged": 7.25}},
            }),
            json.dumps({"workflow": wf_a, "inputValues": {}}), now,
        ))
        conn.execute("INSERT INTO run_steps VALUES (?,?,?,?,?,?)", (
            work_proj, r_done, "s1", 0, "completed", json.dumps({"status": "completed", "outputs": {"out": 1}}),
        ))
        conn.execute("INSERT INTO run_events VALUES (?,?,?,?,?,?)", (
            work_proj, r_done, 0, "run.completed", now, json.dumps({"status": "completed"}),
        ))
        conn.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)", (
            work_proj, r_queue, "queued", "scene-a", now,
            json.dumps({"ownerUserId": "u-creator", "workflow": wf_a}),
            json.dumps({"workflow": wf_a, "inputValues": {}}), now,
        ))
        conn.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)", (
            work_proj, r_wait, "waiting", "scene-a", now,
            json.dumps({"ownerUserId": "u-creator", "pendingReview": {"id": "rev-wait-1"}, "workflow": wf_a}),
            json.dumps({"workflow": wf_a, "inputValues": {}}), now,
        ))
        conn.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)", (
            work_proj, r_inflight, "running", "scene-a", now,
            json.dumps({"ownerUserId": "u-creator", "workflow": wf_a}),
            json.dumps({"workflow": wf_a, "inputValues": {}}), now,
        ))
        wf_ret = {"steps": [{"id": "old", "kind": "comfyui", "capabilityId": "comfyui.commerce_pack"}]}
        conn.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)", (
            work_proj, r_retired, "completed", "scene-legacy", now,
            json.dumps({"ownerUserId": "u-creator", "workflow": wf_ret}),
            json.dumps({"workflow": wf_ret, "inputValues": {}}), now,
        ))

        # Pending credit finalization to test fail-closed guard
        put_doc(work_proj, "pendingSceneCreditFinalizations", r_inflight, 1, {"runId": r_inflight, "reason": "crash"})

        # Assets, clip-selections, critiques (on active + retired runs), feedback
        put_doc(work_proj, "assets", "asset-1", 1, {
            "id": "asset-1", "revision": 1, "ownerUserId": "u-creator", "kind": "image",
            "name": "Hero", "project": "demo", "createdAt": now, "updatedAt": now,
        })
        put_doc(work_proj, "clip-selections", "cs-1", 1, {
            "id": "cs-1", "revision": 1, "ownerUserId": "u-creator", "name": "Sel 1", "updatedAt": now,
        })
        put_doc(work_proj, "run-critiques", "crit-1", 1, {
            "id": "crit-1", "revision": 1, "runId": r_done, "authorUserId": "u-admin", "verdict": "pass", "createdAt": now,
        })
        put_doc(work_proj, "run-critiques", "crit-ret", 1, {
            "id": "crit-ret", "revision": 1, "runId": r_retired, "authorUserId": "u-admin", "verdict": "pass", "createdAt": now,
        })
        put_doc(work_proj, "system-feedback", "fb-1", 1, {
            "id": "fb-1", "revision": 1, "ownerUserId": "u-creator", "message": "Great", "createdAt": now,
        })

        # Code packages + retired packages
        put_doc(work_proj, "codePackageConfigs", "commerce-pack", 1, {"packageId": "commerce-pack", "revision": 1, "concurrency": 2, "updatedAt": now})
        put_doc(work_proj, "codeScenePackageRuns", "prun-1", 2, {"id": "prun-1", "packageId": "commerce-pack", "ownerUserId": "u-creator", "status": "completed", "revision": 2, "createdAt": now, "updatedAt": now})
        put_doc(work_proj, "codeScenePackageStore", "commerce-pack::cursor", 1, {"packageId": "commerce-pack", "key": "cursor", "revision": 1, "value": {"page": 3}, "updatedAt": now})
        put_doc(work_proj, "packages", "old-cfg-pkg", 1, {"id": "old-cfg-pkg", "title": "Legacy Cfg", "ownerUserId": "u-creator", "createdAt": now})
        put_doc(work_proj, "packageVersions", "old-cfg-ver-1", 1, {"versionId": "old-cfg-ver-1", "packageId": "old-cfg-pkg", "publishedAt": now})
        put_doc(work_proj, "packageRuns", "old-cfg-run-1", 1, {"id": "old-cfg-run-1", "packageId": "old-cfg-pkg", "ownerUserId": "u-creator", "createdAt": now})

        # System settings
        put_doc(sys_proj, "settings", "qwen-tts", 3, {"id": "qwen-tts", "revision": 3, "pythonPath": "python3", "model": "Qwen/Qwen3-TTS"})
        conn.commit()
        return {"rawApiToken": raw_api_token, "runWait": r_wait, "runQueue": r_queue, "runInflight": r_inflight, "runRetired": r_retired}
    finally:
        conn.close()


class M6OfflineUnitTests(unittest.TestCase):
    def test_legacy_scrypt_password_verification_matches_node_format(self) -> None:
        raw_legacy = _node_legacy_hash("M6SecretPassword!99")
        normalized = normalize_legacy_password_hash(raw_legacy)
        self.assertTrue(normalized.startswith("legacy-scrypt:"))
        self.assertTrue(verify_password_scrypt("M6SecretPassword!99", normalized))
        self.assertFalse(verify_password_scrypt("wrong-password", normalized))

        modern = hash_password_scrypt("ModernPass!23")
        self.assertEqual(normalize_legacy_password_hash(modern), modern)
        self.assertTrue(verify_password_scrypt("ModernPass!23", modern))
        with self.assertRaises(ValueError):
            normalize_legacy_password_hash("md5:bad")

    def test_worker_loop_stop_event_halts_even_if_executor_swallows_cancel(self) -> None:
        calls = 0

        class _SwallowingExecutor:
            async def execute_claimed(self, _claimed) -> None:
                nonlocal calls
                calls += 1
                await asyncio.sleep(0.05)

        class _SingleRunStore(MemoryRunStore):
            async def claim_next(self, project_key: str, claim_token, lease_seconds: int):
                return object() if calls == 0 else None

        with tempfile.TemporaryDirectory(prefix="zane-m6-stop-") as tmp:
            settings = BackendSettings(host="127.0.0.1", port=0, source_root=ROOT, data_dir=Path(tmp), release_id="m6")
            run_svc = RunService(_SingleRunStore(), executor=_SwallowingExecutor())
            app = create_app(settings, run_service=run_svc, run_executor=_SwallowingExecutor())
            with TestClient(app):
                pass
            self.assertLessEqual(calls, 1)

    def test_workspace_projection_pagination_beyond_100_and_capabilities_metadata(self) -> None:
        scene_repo = MemorySceneRepo()
        settings_repo = MemorySettingsRepo()
        scene_svc = SceneService(scene_repo, settings_repo=settings_repo)

        async def _seed_and_check() -> None:
            for idx in range(105):
                sid = f"scene-{idx:03d}"
                await scene_svc.create_scene(
                    CreateSceneRequest(
                        sceneId=sid,
                        name=f"Scene {idx:03d}",
                        sortOrder=idx,
                        scene={"id": sid, "title": f"Scene {idx:03d}"},
                        workflow={"steps": []},
                    )
                )
            env = await scene_svc.workspace_snapshot(auto_initialize=True)
            self.assertIsNotNone(env.workspace)
            assert env.workspace is not None
            self.assertEqual(len(env.workspace["scenes"]), 105)
            # Fresh SceneService instance reads persisted workspace-initialized setting
            fresh_svc = SceneService(MemorySceneRepo(), settings_repo=settings_repo)
            st = await fresh_svc.workspace_status()
            self.assertTrue(st.initialized)

        _run_async(_seed_and_check())

        with tempfile.TemporaryDirectory(prefix="zane-m6-caps-") as tmp:
            settings = BackendSettings(host="127.0.0.1", port=0, source_root=ROOT, data_dir=Path(tmp), release_id="m6-caps")

            async def _admin_resolver(_req) -> Principal:
                return Principal(
                    user_id="u-cap-admin",
                    username="capadmin",
                    role="admin",
                    enabled=True,
                    auth_version=1,
                    scene_ids=(),
                    package_ids=(),
                )

            app = create_app(settings, auth_resolver=_admin_resolver)
            with TestClient(app) as client:
                resp = client.get("/api/v1/capabilities")
                self.assertEqual(resp.status_code, 200, resp.text)
                caps = resp.json()["capabilities"]
                self.assertEqual([c["id"] for c in caps], list(CORE_CAPABILITY_IDS))
                labels = {c["id"]: c["label"] for c in caps}
                self.assertEqual(labels["core.llm"], "大语言模型")
                self.assertEqual(labels["core.code"], "自定义代码")

    def test_sqlite_readonly_inspection_and_rollback_compatibility_guard(self) -> None:
        raw_legacy = _node_legacy_hash("ReadOnlyCheck!1")
        with tempfile.TemporaryDirectory(prefix="zane-m6-ro-") as tmp:
            db_path = Path(tmp) / "legacy.db"
            _build_synthetic_legacy_sqlite(db_path, raw_legacy)
            conn = open_sqlite_readonly(db_path)
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    conn.execute("DELETE FROM redeem_batches")
                summary = inspect_sqlite_source(conn)
                self.assertEqual(summary["counts"]["users"], 2)
                self.assertEqual(summary["counts"]["scene_versions"], 2)
                self.assertEqual(summary["credits"]["totalBalance"], 16000)
                self.assertEqual(len(summary["activeInflightRuns"]), 1)
                self.assertEqual(summary["pendingCreditFinalizations"], 1)
                self.assertEqual(summary["counts"]["legacy_package_archive"]["legacy_run"], 1)
                self.assertEqual(summary["counts"]["legacy_package_archive"]["package"], 1)
            finally:
                conn.close()

            # Check rollback guard fails if live DB has version 2 while rollback release only knows [1]
            v1_only_dir = Path(tmp) / "old_migrations"
            v1_only_dir.mkdir()
            sql_1 = (ROOT / "backend" / "migrations" / "0001_foundation.sql").read_text(encoding="utf-8")
            (v1_only_dir / "0001_foundation.sql").write_text(sql_1, encoding="utf-8")
            sha_1 = hashlib.sha256(sql_1.encode("utf-8")).hexdigest()
            with self.assertRaises(IncompatibleSchemaError):
                check_schema_compatibility({1: sha_1, 2: "a" * 64}, v1_only_dir)

    def test_multiple_package_runs_sharing_version_id_keep_distinct_archive_ids(self) -> None:
        from backend.migration.sqlite_to_pg import _extract_source_dataset, open_sqlite_readonly

        with tempfile.TemporaryDirectory(prefix="zane_m6c_arch_") as tmp:
            db_path = Path(tmp) / "legacy.db"
            meta = _build_synthetic_legacy_sqlite(db_path, _node_legacy_hash("Pw!123456"))
            self.assertTrue(meta["rawApiToken"])
            conn = sqlite3.connect(str(db_path))
            try:
                now = "2026-12-10T10:00:00.000Z"
                work_proj = r"F:\legacy-projects\demo"
                for rid in ("old-cfg-run-a", "old-cfg-run-b"):
                    conn.execute(
                        "INSERT INTO production_documents VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            work_proj,
                            "packageRuns",
                            rid,
                            1,
                            json.dumps(
                                {
                                    "packageRunId": rid,
                                    "packageId": "old-cfg-pkg",
                                    "versionId": "old-cfg-ver-1",
                                    "ownerUserId": "u-creator",
                                    "createdAt": now,
                                }
                            ),
                            now,
                        ),
                    )
                conn.commit()
            finally:
                conn.close()

            ro = open_sqlite_readonly(db_path)
            try:
                dataset = _extract_source_dataset(ro)
            finally:
                ro.close()

            pkg_run_ids = sorted(
                item["archive_id"] for item in dataset["legacy_archives"] if item["kind"] == "package_run"
            )
            self.assertEqual(pkg_run_ids, ["old-cfg-run-1", "old-cfg-run-a", "old-cfg-run-b"])


@unittest.skipUnless(HAS_PSYCOPG and INITDB and PG_CTL, "requires psycopg==3.3.10, psycopg_pool, and local PostgreSQL 19 initdb/pg_ctl")
class M6LivePostgresMigrationTests(unittest.TestCase):
    _tmp_dir: tempfile.TemporaryDirectory[str] | None = None
    _pgdata: Path | None = None
    _port: int = 0
    _dsn: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        assert INITDB and PG_CTL
        cls._tmp_dir = tempfile.TemporaryDirectory(prefix="zane_m6_pg19_")
        base = Path(cls._tmp_dir.name)
        cls._pgdata = base / "pgdata"
        cls._port = _free_port()
        subprocess.run(
            [INITDB, "-D", str(cls._pgdata), "-U", "postgres", "-A", "trust", "-E", "UTF8", "--no-locale"],
            check=True, capture_output=True, text=True,
        )
        log_file = base / "postgres.log"
        # Do not capture stdout/stderr on pg_ctl start (Windows postgres.exe inherits pipe handles).
        proc = subprocess.run(
            [PG_CTL, "-D", str(cls._pgdata), "-l", str(log_file), "-w", "-t", "30", "-o", f"-h 127.0.0.1 -p {cls._port} -F", "start"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if proc.returncode != 0:
            log_txt = log_file.read_text(encoding="utf-8", errors="replace") if log_file.is_file() else ""
            raise RuntimeError(f"pg_ctl start failed ({proc.returncode}):\n{log_txt}")
        cls._dsn = f"postgresql://postgres@127.0.0.1:{cls._port}/postgres"

    @classmethod
    def tearDownClass(cls) -> None:
        if PG_CTL and cls._pgdata and cls._pgdata.exists():
            subprocess.run([PG_CTL, "-D", str(cls._pgdata), "-m", "immediate", "stop"], check=False, capture_output=True, text=True)
        if cls._tmp_dir is not None:
            cls._tmp_dir.cleanup()

    def test_end_to_end_migration_reconciliation_legacy_login_cutover_and_rollback(self) -> None:
        admin_pw = "LegacyAdminPass!2026"
        legacy_hash = _node_legacy_hash(admin_pw)

        with tempfile.TemporaryDirectory(prefix="zane_m6_src_") as tmp:
            db_path = Path(tmp) / "metadata.db"
            conn_json = Path(tmp) / "connections.json"
            conn_json.write_text(json.dumps({"comfyuiBaseUrl": "http://127.0.0.1:8188"}), encoding="utf-8")
            meta = _build_synthetic_legacy_sqlite(db_path, legacy_hash)
            before_sha = hashlib.sha256(db_path.read_bytes()).hexdigest()

            # 1. Fail closed without --allow-stale-inflight
            with self.assertRaises(MigrationPreflightError):
                _run_async(migrate_sqlite_to_pg(db_path, self._dsn, allow_stale_inflight=False, connections_json=conn_json))

            # 2. Dry-run rolls back cleanly and leaves DB empty
            dry = subprocess.run(
                [sys.executable, "-B", str(ROOT / "scripts" / "migrate_sqlite_to_pg.py"),
                 "--sqlite", str(db_path), "--dsn", self._dsn, "--connections-json", str(conn_json),
                 "--allow-stale-inflight", "--dry-run"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            self.assertTrue(json.loads(dry.stdout)["dryRun"])

            # 3. Real one-shot migration + byte-for-byte SQLite immutability check
            mig = subprocess.run(
                [sys.executable, "-B", str(ROOT / "scripts" / "migrate_sqlite_to_pg.py"),
                 "--sqlite", str(db_path), "--dsn", self._dsn, "--connections-json", str(conn_json),
                 "--allow-stale-inflight"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(mig.returncode, 0, mig.stdout + mig.stderr)
            mig_json = json.loads(mig.stdout)
            self.assertTrue(mig_json["ok"])
            self.assertEqual(mig_json["transitionedToStale"], 1)
            self.assertEqual(hashlib.sha256(db_path.read_bytes()).hexdigest(), before_sha)

            # 4. Full verification CLI passes with zero mismatches
            ver = subprocess.run(
                [sys.executable, "-B", str(ROOT / "scripts" / "migrate_sqlite_to_pg.py"),
                 "--sqlite", str(db_path), "--dsn", self._dsn, "--connections-json", str(conn_json),
                 "--allow-stale-inflight", "--verify-only"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(ver.returncode, 0, ver.stdout + ver.stderr)
            ver_json = json.loads(ver.stdout)
            self.assertTrue(ver_json["ok"], ver_json)
            self.assertEqual(ver_json["mismatches"], [])
            self.assertEqual(ver_json["credits"]["totalBalance"], 16000)
            self.assertEqual(ver_json["credits"]["totalLedgerDelta"], 16000)
            self.assertEqual(ver_json["unsettledRunsChecked"], 3)

            # 5. Re-running migration fails closed against non-empty PG target (no dual-write/overwrite)
            with self.assertRaises(MigrationPreflightError):
                _run_async(migrate_sqlite_to_pg(db_path, self._dsn, allow_stale_inflight=True, connections_json=conn_json))

            # 6. Verify live authentication with migrated Node password hash, Bearer token, archive & workspace reads
            async def _check_live_repos() -> None:
                db = Database(self._dsn, min_size=1, max_size=2)
                await db.open()
                try:
                    auth_repo = PostgresAuthRepo(db)
                    auth_svc = AuthService(auth_repo)
                    user_proj, raw_tok = await auth_svc.login("legacyadmin", admin_pw, client_ip="127.0.0.1")
                    self.assertEqual(user_proj.username, "legacyadmin")
                    self.assertEqual(user_proj.role, "admin")
                    self.assertTrue(raw_tok)

                    async with db.write_tx() as cur:
                        await cur.execute("SELECT decision, user_id FROM pin_identity(%s, NULL)", (hash_token(meta["rawApiToken"]),))
                        pin_row = await cur.fetchone()
                        self.assertEqual(pin_row[0], "OK")
                        self.assertEqual(pin_row[1], "u-admin")

                    pkg_repo = PostgresPackageRepo(db)
                    arch_runs = await pkg_repo.list_archive(kind="legacy_run", owner_user_id=None, limit=10, after_created_at=None, after_archive_id=None)
                    self.assertEqual(len(arch_runs), 1)
                    self.assertEqual(arch_runs[0].archive_id, meta["runRetired"])
                    self.assertEqual(len(arch_runs[0].snapshot["_migratedCritiques"]), 1)

                    sc_svc = SceneService(PostgresSceneRepo(db), settings_repo=PostgresSettingsRepo(db))
                    env = await sc_svc.workspace_snapshot(auto_initialize=False)
                    self.assertIsNotNone(env.workspace)
                    assert env.workspace is not None
                    self.assertEqual(len(env.workspace["scenes"]), 1)
                    self.assertIn("scene-a", env.workspace["sceneVersions"])
                    latest_ver = await sc_svc.get_version("scene-a", 2)
                    self.assertEqual(latest_ver.publicationId, "pub-a-2")
                    self.assertIsInstance(latest_ver.snapshot["optionPresets"], list)
                    self.assertEqual(len(latest_ver.snapshot["optionPresets"]), 1)
                    async with db.read_only_tx() as cur:
                        await cur.execute(
                            "SELECT max_reserved_credits, settled_credits FROM runs WHERE run_id = '11111111-1111-4111-8111-111111111111'"
                        )
                        credit_row = await cur.fetchone()
                        self.assertEqual((int(credit_row[0]), int(credit_row[1])), (1250, 725))
                        await cur.execute("SELECT actor_user_id, target_id FROM audit_logs WHERE action = 'user.create'")
                        aud = await cur.fetchone()
                        self.assertEqual((aud[0], aud[1]), ("u-admin", "u-creator"))
                finally:
                    await db.close()

            _run_async(_check_live_repos())

            # 7. Cutover preflight & rollback compatibility check
            pre_busy = subprocess.run(
                [sys.executable, "-B", str(ROOT / "scripts" / "cutover_control.py"), "preflight", "--dsn", self._dsn, "--sqlite", str(db_path)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(pre_busy.returncode, 2)
            pre_busy_json = json.loads(pre_busy.stdout)
            self.assertFalse(pre_busy_json["ok"])
            self.assertEqual(pre_busy_json["pgActiveRuns"], {"queued": 1, "waiting": 1})

            # Mark PG unsettled runs terminal & drop SQLite active run check -> PG-only preflight passes
            async def _drain_pg_runs() -> None:
                db = Database(self._dsn, min_size=1, max_size=2)
                await db.open()
                try:
                    async with db.write_tx() as cur:
                        await cur.execute("UPDATE runs SET status = 'cancelled', review_id = NULL WHERE status IN ('queued', 'waiting')")
                finally:
                    await db.close()

            _run_async(_drain_pg_runs())
            pre_idle = subprocess.run(
                [sys.executable, "-B", str(ROOT / "scripts" / "cutover_control.py"), "preflight", "--dsn", self._dsn],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(pre_idle.returncode, 0, pre_idle.stdout + pre_idle.stderr)
            self.assertTrue(json.loads(pre_idle.stdout)["ok"])

            # Rollback check succeeds against current migrations dir, fails against v1-only dir
            rb_ok = subprocess.run(
                [sys.executable, "-B", str(ROOT / "scripts" / "cutover_control.py"),
                 "rollback-check", "--dsn", self._dsn, "--target-migrations-dir", str(ROOT / "backend" / "migrations")],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(rb_ok.returncode, 0, rb_ok.stdout)

            v1_dir = Path(tmp) / "v1_only"
            v1_dir.mkdir()
            (v1_dir / "0001_foundation.sql").write_text(
                (ROOT / "backend" / "migrations" / "0001_foundation.sql").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            rb_fail = subprocess.run(
                [sys.executable, "-B", str(ROOT / "scripts" / "cutover_control.py"),
                 "rollback-check", "--dsn", self._dsn, "--target-migrations-dir", str(v1_dir)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(rb_fail.returncode, 2, rb_fail.stdout)
            self.assertEqual(json.loads(rb_fail.stdout)["errorCode"], "INCOMPATIBLE_SCHEMA")


if __name__ == "__main__":
    unittest.main()
