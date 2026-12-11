"""M6b production cutover readiness tests: dual-listener launcher, settings parity, gzip merge, feedback, compat aliases, and live PG19 cutover."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import gzip
import http.client
import json
import os
from pathlib import Path
import queue
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.core.config import BackendSettings
from backend.core.db import Database
from backend.domains.auth.models import CreateUserRequest
from backend.domains.auth.repo import MemoryAuthRepo
from backend.domains.auth.service import AuthService
from backend.domains.credits.models import CreateRedeemBatchRequest
from backend.domains.credits.repo import MemoryCreditRepo
from backend.domains.credits.service import CreditService
from backend.domains.feedback.repo import MemoryFeedbackRepo
from backend.domains.feedback.service import FeedbackService
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.service import CodePackageService
from backend.domains.scenes.repo import MemorySceneRepo
from backend.domains.scenes.service import SceneService
from backend.domains.settings.repo import MemorySettingsRepo
from backend.domains.settings.service import QwenTtsSettingsService
from backend.domains.settings.system_service import SystemSettingsService
from backend.engine.scheduler import ResourceScheduler
from backend.js_worker.client import BunJsWorkerClient
from backend.migrations.runner import apply_migrations
from scripts.migrate_sqlite_to_pg import migrate_sqlite_to_pg
from scripts.test_backend_m6_migration_cutover import _build_synthetic_legacy_sqlite, _node_legacy_hash

HERE = Path(__file__).resolve().parents[1]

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


def _read_json_line(proc: subprocess.Popen[bytes], *, timeout: float = 20.0) -> dict[str, object]:
    out_q: queue.Queue[bytes] = queue.Queue(1)
    threading.Thread(target=lambda: out_q.put(proc.stdout.readline(4096) if proc.stdout else b""), daemon=True).start()
    raw = out_q.get(timeout=timeout)
    if not raw:
        err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
        raise RuntimeError(f"process exited before emitting listening line (rc={proc.poll()}): {err}")
    return json.loads(raw.decode("utf-8"))


def _stop_launcher(proc: subprocess.Popen[bytes]) -> int:
    try:
        if proc.stdin:
            proc.stdin.write(b"stop\n")
            proc.stdin.flush()
            proc.stdin.close()
    except OSError:
        pass
    try:
        return proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            return proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
            return proc.wait(timeout=2)
    finally:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


def _http_json(
    port: int,
    method: str,
    path: str,
    *,
    body: dict[str, object] | None = None,
    cookie: str | None = None,
    origin: str | None = None,
) -> tuple[int, dict[str, str], dict[str, object]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
    headers: dict[str, str] = {}
    raw_body: bytes | None = None
    if body is not None:
        raw_body = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if cookie:
        headers["Cookie"] = cookie
    if origin:
        headers["Origin"] = origin
    try:
        conn.request(method, path, body=raw_body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
        return resp.status, resp_headers, parsed
    finally:
        conn.close()


def _build_test_stack(tmp_dir: Path, *, packages_root: Path | None = None):
    settings = BackendSettings(data_dir=tmp_dir / "data", source_root=HERE, release_id="test-m6b")
    auth_repo = MemoryAuthRepo()
    credit_repo = MemoryCreditRepo()
    settings_repo = MemorySettingsRepo()
    scene_repo = MemorySceneRepo()
    pkg_repo = MemoryPackageRepo(credit_repo=credit_repo)
    fb_repo = MemoryFeedbackRepo()

    scheduler = ResourceScheduler()
    auth_svc = AuthService(auth_repo)
    credit_svc = CreditService(credit_repo)
    qwen_svc = QwenTtsSettingsService(settings_repo)
    sys_svc = SystemSettingsService(settings_repo, qwen_service=qwen_svc, scheduler=scheduler, data_dir=settings.data_dir)
    scene_svc = SceneService(scene_repo, settings_repo=settings_repo)
    pkg_svc = CodePackageService(pkg_repo, packages_root=packages_root, js_worker=BunJsWorkerClient())
    fb_svc = FeedbackService(fb_repo, auth_service=auth_svc)

    app = create_app(
        settings,
        auth_service=auth_svc,
        credit_service=credit_svc,
        settings_service=qwen_svc,
        system_settings_service=sys_svc,
        scene_service=scene_svc,
        package_service=pkg_svc,
        feedback_service=fb_svc,
    )
    return app, scheduler, credit_repo, pkg_repo


class M6bDualPortSettingsAndCompatTests(unittest.TestCase):
    def test_dual_port_launcher_isolation_and_watch_check_only(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zane-m6b-dual-") as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    str(HERE / "scripts" / "start.py"),
                    "--backend-v2-preview",
                    "--port",
                    "0",
                    "--public-port",
                    "0",
                    "--data-dir",
                    str(data_dir),
                    "--control-stdin",
                ],
                cwd=str(HERE),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                hello = _read_json_line(proc)
                self.assertEqual(hello.get("event"), "backend-v2-listening")
                admin_port = int(hello["port"])  # type: ignore[arg-type]
                public_port = int(hello["publicPort"])  # type: ignore[arg-type]
                self.assertGreater(admin_port, 0)
                self.assertGreater(public_port, 0)
                self.assertNotEqual(admin_port, public_port)

                chk_ok = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(HERE / "scripts" / "watch_production_v2.py"),
                        "--admin-port",
                        str(admin_port),
                        "--public-port",
                        str(public_port),
                        "--check-only",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(chk_ok.returncode, 0, chk_ok.stderr)
                self.assertTrue(json.loads(chk_ok.stdout)["healthy"])

                dead_port = _free_port()
                chk_dead = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(HERE / "scripts" / "watch_production_v2.py"),
                        "--admin-port",
                        str(dead_port),
                        "--public-port",
                        str(public_port),
                        "--check-only",
                        "--timeout",
                        "0.5",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(chk_dead.returncode, 1)
                self.assertFalse(json.loads(chk_dead.stdout)["healthy"])

                # Admin setup on admin port
                st, hdrs, setup_res = _http_json(
                    admin_port,
                    "POST",
                    "/api/auth/setup",
                    body={"username": "admin_m6b", "displayName": "Admin M6b", "password": "AdminPassword123!"},
                    origin=f"http://127.0.0.1:{admin_port}",
                )
                self.assertEqual(st, 200, setup_res)
                admin_cookie = hdrs["set-cookie"].split(";", 1)[0]

                st_set, _, _ = _http_json(admin_port, "GET", "/api/settings", cookie=admin_cookie)
                self.assertEqual(st_set, 200)

                # Public port rejects admin endpoint (404) & blocks admin credentials (403)
                st_pub_set, _, pub_err = _http_json(public_port, "GET", "/api/settings")
                self.assertEqual(st_pub_set, 404)
                self.assertEqual(pub_err.get("code"), "PUBLIC_ENDPOINT_UNAVAILABLE")

                st_pub_admin, _, pub_admin_err = _http_json(
                    public_port, "GET", "/api/v1/self/tokens", cookie=admin_cookie
                )
                self.assertEqual(st_pub_admin, 403)
                self.assertEqual(pub_admin_err.get("code"), "PUBLIC_USER_ONLY")

                # Regular user works on public port
                st_u, _, user_res = _http_json(
                    admin_port,
                    "POST",
                    "/api/v1/users",
                    body={
                        "userId": "u-pub-1",
                        "username": "portal_user",
                        "displayName": "Portal User",
                        "password": "UserPass123!",
                        "role": "user",
                    },
                    cookie=admin_cookie,
                    origin=f"http://127.0.0.1:{admin_port}",
                )
                self.assertEqual(st_u, 200, user_res)

                st_login, pub_hdrs, _ = _http_json(
                    public_port,
                    "POST",
                    "/api/auth/login",
                    body={"username": "portal_user", "password": "UserPass123!"},
                    origin=f"http://127.0.0.1:{public_port}",
                )
                self.assertEqual(st_login, 200)
                user_cookie = pub_hdrs["set-cookie"].split(";", 1)[0]

                st_toks, _, toks = _http_json(public_port, "GET", "/api/v1/self/tokens", cookie=user_cookie)
                self.assertEqual(st_toks, 200)
                self.assertEqual(toks.get("items"), [])
            finally:
                rc = _stop_launcher(proc)
            self.assertEqual(rc, 0)

    def test_settings_parity_three_state_masking_and_scheduler_hot_update(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zane-m6b-set-") as tmp:
            app, scheduler, _, _ = _build_test_stack(Path(tmp))
            with TestClient(app) as client:
                r = client.post(
                    "/api/auth/setup",
                    json={"username": "admin1", "displayName": "Admin", "password": "Password123!"},
                )
                self.assertEqual(r.status_code, 200)

                # Connections & check endpoints
                self.assertEqual(client.get("/api/settings").status_code, 200)
                self.assertEqual(
                    client.put("/api/settings", json={"comfyuiBaseUrl": "http://169.254.169.254"}).status_code,
                    403,
                )
                self.assertEqual(
                    client.put("/api/settings", json={"comfyuiBaseUrl": "http://user:pw@127.0.0.1:8188"}).status_code,
                    400,
                )
                put_conn = client.put(
                    "/api/settings",
                    json={
                        "comfyuiBaseUrl": "http://127.0.0.1:8188/",
                        "projectDirectory": tmp,
                        "workflowTimeoutMinutes": 45,
                    },
                )
                self.assertEqual(put_conn.status_code, 200)
                self.assertEqual(put_conn.json()["comfyuiBaseUrl"], "http://127.0.0.1:8188")
                self.assertEqual(client.post("/api/integrations/check").status_code, 200)
                self.assertEqual(client.post("/api/v1/settings/qwen-tts/check").status_code, 200)

                # Tela & local-export
                tela = client.get("/api/v1/settings/tela").json()
                self.assertEqual(tela["format"], "zane-studio.tela/v1")
                tela2 = client.patch(
                    "/api/v1/settings/tela",
                    json={"revision": tela["revision"], "enabled": True, "timeoutMinutes": 20},
                )
                self.assertEqual(tela2.status_code, 200)
                self.assertEqual(client.get("/api/v1/settings/tela/models").status_code, 200)

                le = client.patch("/api/v1/settings/local-export", json={"revision": 0, "root": tmp})
                self.assertEqual(le.status_code, 200)
                self.assertTrue(le.json()["configured"])

                # Task concurrency hot-updates scheduler + enforces CAS 409
                tc0 = client.get("/api/v1/settings/task-concurrency").json()
                tc1 = client.patch(
                    "/api/v1/settings/task-concurrency",
                    json={"revision": tc0["revision"], "maxActiveGpuSteps": 3, "maxActiveGeneralSteps": 7},
                )
                self.assertEqual(tc1.status_code, 200)
                self.assertEqual(scheduler._general_limit, 7)
                self.assertEqual(scheduler._comfy_limit, 3)
                self.assertEqual(
                    client.patch(
                        "/api/v1/settings/task-concurrency",
                        json={"revision": tc0["revision"], "maxActiveGpuSteps": 2},
                    ).status_code,
                    409,
                )

                # Notification webhook SSRF check + 3-state URL masking
                bad_wh = client.patch(
                    "/api/v1/settings/notification-webhook",
                    json={"revision": 0, "enabled": True, "url": "http://127.0.0.1:9999/hook"},
                )
                self.assertEqual(bad_wh.status_code, 403)
                wh1 = client.patch(
                    "/api/v1/settings/notification-webhook",
                    json={"revision": 0, "enabled": True, "url": "https://example.com/hook/secret-token"},
                ).json()
                self.assertEqual(wh1["urlMasked"], "https://example.com/****")
                wh2 = client.patch(
                    "/api/v1/settings/notification-webhook",
                    json={"revision": wh1["revision"], "enabled": False},
                ).json()
                self.assertEqual(wh2["urlMasked"], "https://example.com/****")
                wh3 = client.patch(
                    "/api/v1/settings/notification-webhook",
                    json={"revision": wh2["revision"], "url": ""},
                ).json()
                self.assertEqual(wh3["urlMasked"], "")

                # Direct LLM 3-state apiKey masking (keep / replace / clear) & SSRF validation
                self.assertEqual(
                    client.post(
                        "/api/v1/settings/direct-llm/providers",
                        json={
                            "providerId": "bad-local",
                            "name": "Bad",
                            "protocol": "openai-chat",
                            "baseUrl": "http://127.0.0.1:8000",
                        },
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    client.post(
                        "/api/v1/settings/direct-llm/providers",
                        json={
                            "providerId": "bad-creds",
                            "name": "Bad",
                            "protocol": "openai-chat",
                            "baseUrl": "https://user:pw@api.openai.com/v1",
                        },
                    ).status_code,
                    400,
                )
                llm1 = client.post(
                    "/api/v1/settings/direct-llm/providers",
                    json={
                        "providerId": "openai-main",
                        "name": "OpenAI",
                        "protocol": "openai-chat",
                        "baseUrl": "https://api.openai.com/v1",
                        "apiKey": "sk-supersecret-9876",
                        "models": ["gpt-4o"],
                    },
                )
                self.assertEqual(llm1.status_code, 200)
                self.assertNotIn("sk-supersecret", llm1.text)
                self.assertEqual(llm1.json()["credential"]["apiKeyMasked"], "****9876")

                llm_keep = client.patch(
                    "/api/v1/settings/direct-llm/providers/openai-main",
                    json={
                        "revision": llm1.json()["revision"],
                        "name": "OpenAI Renamed",
                        "protocol": "openai-chat",
                        "baseUrl": "https://api.openai.com/v1",
                    },
                ).json()
                self.assertEqual(llm_keep["credential"]["apiKeyMasked"], "****9876")

                llm_clear = client.patch(
                    "/api/v1/settings/direct-llm/providers/openai-main",
                    json={
                        "revision": llm_keep["revision"],
                        "name": "OpenAI Renamed",
                        "protocol": "openai-chat",
                        "baseUrl": "https://api.openai.com/v1",
                        "apiKey": "",
                    },
                ).json()
                self.assertFalse(llm_clear["hasApiKey"])
                self.assertEqual(llm_clear["credential"]["apiKeyMasked"], "")
                self.assertEqual(client.get("/api/v1/settings/direct-llm/providers").json()["total"], 1)
                self.assertEqual(client.get("/api/v1/settings/direct-llm/providers?limit=abc").status_code, 400)
                self.assertEqual(client.get("/api/v1/settings/tela/models?offset=xyz").status_code, 400)
                self.assertEqual(
                    client.request(
                        "DELETE",
                        "/api/v1/settings/direct-llm/providers/openai-main",
                        json={"revision": llm_clear["revision"]},
                    ).status_code,
                    200,
                )

                # MCP server CRUD & SSRF validation
                self.assertEqual(
                    client.post(
                        "/api/v1/settings/mcp-servers",
                        json={"serverId": "bad-mcp", "name": "Bad", "url": "http://169.254.169.254/mcp"},
                    ).status_code,
                    403,
                )
                self.assertEqual(client.get("/api/v1/settings/mcp-servers?limit=abc").status_code, 400)
                m1 = client.post(
                    "/api/v1/settings/mcp-servers",
                    json={"serverId": "mcp-1", "name": "Tools", "url": "https://mcp.example.com/sse", "enabled": True},
                )
                self.assertEqual(m1.status_code, 200)
                self.assertEqual(client.get("/api/v1/settings/mcp-servers/mcp-1").status_code, 200)
                m2 = client.patch(
                    "/api/v1/settings/mcp-servers/mcp-1",
                    json={"revision": m1.json()["revision"], "name": "Tools2", "url": "https://mcp.example.com/sse"},
                )
                self.assertEqual(m2.status_code, 200)
                self.assertEqual(
                    client.request("DELETE", "/api/v1/settings/mcp-servers/mcp-1", json={"revision": m2.json()["revision"]}).status_code,
                    200,
                )

    def test_gzip_workspace_merge_and_decompression_limits(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zane-m6b-gz-") as tmp:
            app, _, _, _ = _build_test_stack(Path(tmp))
            with TestClient(app) as client:
                client.post(
                    "/api/auth/setup",
                    json={"username": "admin1", "displayName": "Admin", "password": "Password123!"},
                )
                wf1 = {"id": "s1", "sceneId": "s1", "name": "Scene One", "inputs": [], "outputs": [], "steps": []}
                wf2 = {"id": "s2", "sceneId": "s2", "name": "Scene Two", "inputs": [], "outputs": [], "steps": []}
                ws1 = {
                    "scenes": [{"id": "s1", "title": "Scene One"}, {"id": "s2", "title": "Scene Two"}],
                    "workflows": {"s1": wf1, "s2": wf2},
                    "optionPresets": [{"id": "p1", "name": "Fast", "values": ["a"]}],
                    "drafts": [{"id": "d1", "sceneId": "s1", "title": "Draft 1", "status": "draft", "inputValues": {}}],
                }
                gz1 = gzip.compress(json.dumps({"base": {}, "workspace": ws1}).encode("utf-8"))
                r1 = client.post(
                    "/api/workspace/merge",
                    content=gz1,
                    headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
                )
                self.assertEqual(r1.status_code, 200, r1.text)
                snap1 = r1.json()["workspace"]
                self.assertEqual([s["id"] for s in snap1["scenes"]], ["s1", "s2"])
                self.assertEqual(len(snap1["optionPresets"]), 1)

                # Update s1 and delete s2 while preserving p1
                ws2 = {
                    "scenes": [{"id": "s1", "title": "Scene One Updated"}],
                    "workflows": {"s1": {**wf1, "name": "Scene One Updated"}},
                    "optionPresets": [{"id": "p1", "name": "Fast", "values": ["a"]}],
                    "drafts": ws1["drafts"],
                }
                gz2 = gzip.compress(json.dumps({"base": ws1, "workspace": ws2}).encode("utf-8"))
                r2 = client.post(
                    "/api/workspace/merge",
                    content=gz2,
                    headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
                )
                self.assertEqual(r2.status_code, 200, r2.text)
                snap2 = client.get("/api/workspace").json()["workspace"]
                self.assertEqual([s["id"] for s in snap2["scenes"]], ["s1"])
                self.assertEqual(snap2["scenes"][0]["title"], "Scene One Updated")
                self.assertEqual(len(snap2["optionPresets"]), 1)

                # Corrupt gzip -> 400; Oversized decompressed (> 32 MiB) -> 413
                bad = client.post(
                    "/api/workspace/merge",
                    content=b"not-valid-gzip",
                    headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
                )
                self.assertEqual(bad.status_code, 400)
                self.assertEqual(bad.json()["code"], "INVALID_GZIP_BODY")

                bomb = gzip.compress(b"A" * (33 * 1024 * 1024))
                too_big = client.post(
                    "/api/workspace/merge",
                    content=bomb,
                    headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
                )
                self.assertEqual(too_big.status_code, 413)
                self.assertEqual(too_big.json()["code"], "PAYLOAD_TOO_LARGE")

    def test_feedback_critiques_and_compat_routes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zane-m6b-compat-") as tmp:
            tmp_path = Path(tmp)
            pkg_root = tmp_path / "pkgs"
            pdir = pkg_root / "demo-pack"
            pdir.mkdir(parents=True)
            (pdir / "index.mjs").write_text("export default {};\n", encoding="utf-8")
            (pdir / "package.json").write_text(
                json.dumps(
                    {
                        "name": "demo-pack",
                        "zaneScenePackage": {
                            "title": "Demo Pack",
                            "version": "1.2.3",
                            "entry": "index.mjs",
                            "inputs": [{"key": "topic", "label": "Topic", "type": "text", "defaultValue": "cats"}],
                            "pricing": {"base": 2.5},
                            "executors": [{"key": "main", "sceneId": "sc1", "versionId": "v1"}],
                            "presentation": {"workspace": {"multiTurn": {"stateKey": "proj"}}},
                        },
                    }
                ),
                encoding="utf-8",
            )
            log_file = tmp_path / "data" / "watchdog-server.log"
            log_file.parent.mkdir(parents=True, exist_ok=True)
            log_file.write_text('{"event":"boot"}\n{"event":"ready"}\n', encoding="utf-8")

            app, _, credit_repo, pkg_repo = _build_test_stack(tmp_path, packages_root=pkg_root)
            with TestClient(app) as client:
                setup = client.post(
                    "/api/auth/setup",
                    json={"username": "admin1", "displayName": "Admin", "password": "Password123!"},
                )
                admin_cookie = setup.cookies.get("zane_v2_session")
                self.assertIsNotNone(admin_cookie)

                # Explicit userId + GET /api/v1/users/{id}
                u_resp = client.post(
                    "/api/v1/users",
                    json={
                        "userId": "u-explicit-1",
                        "username": "creator_a",
                        "displayName": "Creator A",
                        "password": "Password123!",
                        "packageIds": ["demo-pack"],
                    },
                )
                self.assertEqual(u_resp.status_code, 200)
                self.assertEqual(u_resp.json()["id"], "u-explicit-1")
                self.assertEqual(client.get("/api/v1/users/u-explicit-1").json()["user"]["username"], "creator_a")

                u2_resp = client.post(
                    "/api/v1/users",
                    json={
                        "userId": "u-explicit-2",
                        "username": "creator_b",
                        "displayName": "Creator B",
                        "password": "Password123!",
                        "packageIds": [],
                    },
                )
                self.assertEqual(u2_resp.status_code, 200)

                # Seed credits first, then create package KV + package run & batch
                adj = client.post(
                    "/api/v1/users/u-explicit-1/credits/adjust",
                    json={"revision": 0, "delta": 100.0, "note": "seed"},
                )
                self.assertEqual(adj.status_code, 200, adj.text)
                _run_async(pkg_repo.kv_set("demo-pack", "proj", value={"episode": 1}, expected_revision=None))
                _run_async(
                    pkg_repo.create_package_run(
                        package_run_id="prun-compat-1",
                        package_id="demo-pack",
                        owner_user_id="u-explicit-1",
                        billable=True,
                        max_reserved_credits=250,
                        snapshot={"title": "Demo Run 1"},
                    )
                )
                batch_resp = client.post(
                    "/api/v1/redeem-batches",
                    json={"batchId": "batch-m6b-1", "name": "Batch1", "faceValue": 10.0, "count": 2},
                )
                self.assertEqual(batch_resp.status_code, 200, batch_resp.text)
                voided = client.post("/api/v1/redeem-batches/batch-m6b-1/void", json={})
                self.assertEqual(voided.status_code, 200)
                self.assertEqual(voided.json()["voided"], 2)
                self.assertEqual(client.get("/api/v1/settings/credits/reconciliation").status_code, 200)

                # Admin critiques + invalid run UUID & non-integer query checks
                self.assertEqual(client.get("/api/v1/runs/not-a-uuid/critiques").status_code, 400)
                self.assertEqual(client.get("/api/v1/system-feedback?limit=abc").status_code, 400)
                rid = str(uuid4())
                cr = client.post(
                    f"/api/v1/runs/{rid}/critiques",
                    json={"critiqueId": "crit-a", "verdict": "warn", "severity": "minor", "summary": "Check audio"},
                )
                self.assertEqual(cr.status_code, 200)
                cr_id = cr.json()["critique"]["id"]
                self.assertEqual(client.get(f"/api/v1/runs/{rid}/critiques").json()["total"], 1)
                cr_up = client.patch(
                    f"/api/v1/quality/critiques/{cr_id}",
                    json={"revision": 1, "status": "fixed", "note": "resolved"},
                )
                self.assertEqual(cr_up.status_code, 200)
                self.assertEqual(cr_up.json()["critique"]["status"], "fixed")

                # Ops logs + traversal reject
                self.assertEqual(client.get("/api/v1/maintenance/logs").status_code, 200)
                ops_log = client.get("/api/v1/maintenance/logs/ops?file=watchdog-server.log&tailLines=5")
                self.assertEqual(ops_log.status_code, 200)
                self.assertEqual(len(ops_log.json()["lines"]), 2)
                self.assertEqual(
                    client.get("/api/v1/maintenance/logs/ops?file=../../etc/passwd").status_code,
                    400,
                )

                # Switch to creator_a session
                client.post("/api/auth/login", json={"username": "creator_a", "password": "Password123!"})

                # Tokens compat (/api/v1/self/tokens)
                tok = client.post("/api/v1/self/tokens", json={"tokenId": "tok-custom-1", "name": "cli"})
                self.assertEqual(tok.status_code, 200)
                self.assertEqual(tok.json()["id"], "tok-custom-1")
                self.assertEqual(len(client.get("/api/v1/self/tokens").json()["items"]), 1)
                rev = client.post("/api/v1/self/tokens/tok-custom-1/revoke", json={"revision": 1})
                self.assertEqual(rev.status_code, 200)
                self.assertTrue(rev.json()["revoked"])

                # Self credits entries alias + feedback
                self.assertGreaterEqual(len(client.get("/api/v1/self/credits/entries").json()["items"]), 1)
                fb = client.post(
                    "/api/v1/self/system-feedback",
                    json={"feedbackId": "fb-self-1", "title": "Need feature", "category": "suggestion"},
                )
                self.assertEqual(fb.status_code, 200)
                self.assertEqual(client.get("/api/v1/self/system-feedback/fb-self-1").status_code, 200)

                # Packages self compat
                pkg_det = client.get("/api/v1/self/packages/demo-pack")
                self.assertEqual(pkg_det.status_code, 200)
                self.assertEqual(pkg_det.json()["inputDefaults"], {"topic": "cats"})
                pkg_state = client.get("/api/v1/self/packages/demo-pack/state")
                self.assertEqual(pkg_state.status_code, 200)
                self.assertEqual(pkg_state.json()["value"], {"episode": 1})
                pkg_prep = client.post("/api/v1/self/packages/demo-pack/prepare", json={"inputValues": {}})
                self.assertEqual(pkg_prep.status_code, 200)
                self.assertEqual(pkg_prep.json()["costPlan"]["total"], 2.5)
                self.assertEqual(len(client.get("/api/v1/self/package-runs").json()["items"]), 1)
                run_det = client.get("/api/v1/self/package-runs/prun-compat-1")
                self.assertEqual(run_det.status_code, 200)
                self.assertEqual(run_det.json()["credit"]["total"], 2.5)

                # Switch to creator_b -> ACL 403 & cross-owner 404
                client.post("/api/auth/login", json={"username": "creator_b", "password": "Password123!"})
                self.assertEqual(client.get("/api/v1/self/packages/demo-pack").status_code, 403)
                self.assertEqual(client.get("/api/v1/self/package-runs/prun-compat-1").status_code, 404)
                self.assertEqual(client.get("/api/v1/self/system-feedback/fb-self-1").status_code, 404)

                # Switch back to admin cookie -> handle feedback CAS
                client.cookies.set("zane_v2_session", str(admin_cookie))
                fb_patch = client.patch(
                    "/api/v1/system-feedback/fb-self-1",
                    json={"revision": 1, "status": "resolved", "reply": "Done"},
                )
                self.assertEqual(fb_patch.status_code, 200)
                self.assertEqual(
                    client.patch(
                        "/api/v1/system-feedback/fb-self-1",
                        json={"revision": 1, "status": "rejected"},
                    ).status_code,
                    409,
                )

    def test_setup_backend_venv_guards(self) -> None:
        inside = subprocess.run(
            [sys.executable, "-B", str(HERE / "scripts" / "setup_backend_venv.py"), "--venv-dir", str(HERE / "bad-venv")],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(inside.returncode, 2)

        with tempfile.TemporaryDirectory(prefix="zane-m6b-venv-") as tmp:
            missing = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(HERE / "scripts" / "setup_backend_venv.py"),
                    "--venv-dir",
                    str(Path(tmp) / "missing-venv"),
                    "--verify-only",
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(missing.returncode, 1)

    def test_legacy_asset_blob_fallback_config_watchdog_and_external_roots(self) -> None:
        from backend.domains.assets.repo import MemoryAssetRepo
        from backend.domains.assets.service import AssetService

        with tempfile.TemporaryDirectory(prefix="zane-m6c-roots-") as tmp:
            root = Path(tmp)
            assets_root = root / "ext-assets"
            blobs_dir = assets_root / "blobs"
            blobs_dir.mkdir(parents=True)
            img_bytes = b"\x89PNG\r\n\x1a\nm6c-legacy-blob"
            (blobs_dir / "legacy1.png").write_bytes(img_bytes)

            settings = BackendSettings(data_dir=root / "data", source_root=HERE, release_id="test-m6c")
            auth_repo = MemoryAuthRepo()
            auth_svc = AuthService(auth_repo)
            asset_repo = MemoryAssetRepo()
            asset_svc = AssetService(asset_repo, blob_root=assets_root)
            _run_async(
                asset_repo.upsert_uploaded_asset(
                    asset_id="asset-leg-1",
                    project="demo",
                    owner_user_id=None,
                    kind="image",
                    blob_relpath="",
                    version_record={"relpath": "", "filename": "legacy1.png", "mimeType": "image/png"},
                    name="Legacy 1",
                    expected_revision=None,
                )
            )
            _run_async(
                asset_repo.upsert_uploaded_asset(
                    asset_id="asset-leg-bad",
                    project="demo",
                    owner_user_id=None,
                    kind="image",
                    blob_relpath="",
                    version_record={"relpath": "", "filename": "../secret.png", "mimeType": "image/png"},
                    name="Bad Traversal",
                    expected_revision=None,
                )
            )

            app = create_app(settings, auth_service=auth_svc, asset_service=asset_svc)
            with TestClient(app) as client:
                client.post(
                    "/api/auth/setup",
                    json={"username": "admin1", "displayName": "Admin", "password": "Password123!"},
                )
                ok_media = client.get("/api/v1/assets/asset-leg-1/versions/1/media")
                self.assertEqual(ok_media.status_code, 200)
                self.assertEqual(ok_media.content, img_bytes)
                bad_media = client.get("/api/v1/assets/asset-leg-bad/versions/1/media")
                self.assertEqual(bad_media.status_code, 404)

            # watch_production_v2 rejects --config-file inside repo and honors external config
            inside_cfg = HERE / "tmp-bad-watchdog-cfg.json"
            inside_cfg.write_text("{}", encoding="utf-8")
            try:
                bad_cfg = subprocess.run(
                    [sys.executable, "-B", str(HERE / "scripts" / "watch_production_v2.py"), "--config-file", str(inside_cfg), "--check-only"],
                    capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(bad_cfg.returncode, 2)
            finally:
                inside_cfg.unlink(missing_ok=True)

            dead_port = _free_port()
            ext_cfg = root / "watchdog-v2.json"
            ext_cfg.write_text(json.dumps({"adminPort": dead_port, "publicPort": 0, "timeout": 0.5}), encoding="utf-8")
            chk_ext = subprocess.run(
                [sys.executable, "-B", str(HERE / "scripts" / "watch_production_v2.py"), "--config-file", str(ext_cfg), "--check-only"],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(chk_ext.returncode, 1)
            self.assertFalse(json.loads(chk_ext.stdout)["healthy"])

            # start.py & watch_production_v2 reject --assets-root inside source root
            bad_start = subprocess.run(
                [sys.executable, "-B", str(HERE / "scripts" / "start.py"), "--backend-v2-preview", "--assets-root", str(HERE / "bad-assets")],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(bad_start.returncode, 2)
            bad_watch = subprocess.run(
                [
                    sys.executable, "-B", str(HERE / "scripts" / "watch_production_v2.py"),
                    "--admin-port", str(dead_port), "--public-port", "0",
                    "--data-dir", str(root / "w-data"),
                    "--assets-root", str(HERE / "bad-assets"),
                ],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(bad_watch.returncode, 2)

            # start.py honors --packages-root & --assets-root
            ext_pkgs = root / "ext-packages"
            pdir = ext_pkgs / "ext-pack-1"
            pdir.mkdir(parents=True)
            (pdir / "index.mjs").write_text("export default {};\n", encoding="utf-8")
            (pdir / "package.json").write_text(
                json.dumps({"name": "ext-pack-1", "zaneScenePackage": {"title": "External Pack", "version": "1.0.0", "entry": "index.mjs"}}),
                encoding="utf-8",
            )
            data_dir = root / "srv-data"
            data_dir.mkdir(parents=True)
            proc = subprocess.Popen(
                [
                    sys.executable, "-B", str(HERE / "scripts" / "start.py"),
                    "--backend-v2-preview", "--port", "0",
                    "--data-dir", str(data_dir),
                    "--packages-root", str(ext_pkgs),
                    "--assets-root", str(assets_root),
                    "--control-stdin",
                ],
                cwd=str(HERE),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            try:
                hello = _read_json_line(proc)
                admin_port = int(hello["port"])  # type: ignore[arg-type]
                st_s, hdrs, _ = _http_json(
                    admin_port, "POST", "/api/auth/setup",
                    body={"username": "admin_m6c", "displayName": "Admin", "password": "Password123!"},
                    origin=f"http://127.0.0.1:{admin_port}",
                )
                self.assertEqual(st_s, 200)
                cookie = hdrs["set-cookie"].split(";", 1)[0]
                st_p, _, pkgs = _http_json(admin_port, "GET", "/api/v1/code-packages", cookie=cookie)
                self.assertEqual(st_p, 200)
                self.assertEqual([p["packageId"] for p in pkgs["packages"]], ["ext-pack-1"])  # type: ignore[index]
            finally:
                rc = _stop_launcher(proc)
            self.assertEqual(rc, 0)


@unittest.skipUnless(HAS_PSYCOPG and INITDB and PG_CTL, "requires psycopg, psycopg_pool, and local PostgreSQL 19 binaries")
class LivePostgres19M6bCutoverTests(unittest.TestCase):
    _tmp_dir: tempfile.TemporaryDirectory[str] | None = None
    _pgdata: Path | None = None
    _port: int = 0
    _dsn: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        assert INITDB and PG_CTL
        cls._tmp_dir = tempfile.TemporaryDirectory(prefix="zane_pg19_m6b_")
        base = Path(cls._tmp_dir.name)
        cls._pgdata = base / "pgdata"
        cls._port = _free_port()

        subprocess.run(
            [INITDB, "-D", str(cls._pgdata), "-U", "postgres", "-A", "trust", "-E", "UTF8", "--no-locale"],
            check=True,
            capture_output=True,
            text=True,
        )
        pg_log = base / "pg19.log"
        # Do not capture stdout/stderr on pg_ctl start (Windows postgres.exe inherits pipe handles).
        proc = subprocess.run(
            [PG_CTL, "-D", str(cls._pgdata), "-l", str(pg_log), "-w", "-t", "30", "-o", f"-h 127.0.0.1 -p {cls._port} -F", "start"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if proc.returncode != 0:
            log_txt = pg_log.read_text(encoding="utf-8", errors="replace") if pg_log.is_file() else ""
            raise RuntimeError(f"pg_ctl start failed ({proc.returncode}):\n{log_txt}")
        cls._dsn = f"postgresql://postgres@127.0.0.1:{cls._port}/postgres"

        async def apply_schema() -> None:
            db = Database(cls._dsn, min_size=1, max_size=4)
            await db.open()
            try:
                async with db.write_tx() as cur:
                    await apply_migrations(cur)
            finally:
                await db.close()

        _run_async(apply_schema())

    @classmethod
    def tearDownClass(cls) -> None:
        if PG_CTL and cls._pgdata and cls._pgdata.exists():
            subprocess.run([PG_CTL, "-D", str(cls._pgdata), "-m", "immediate", "stop"], check=False, capture_output=True, text=True)
        if cls._tmp_dir is not None:
            cls._tmp_dir.cleanup()

    def test_auto_migrate_dual_port_serves_migrated_sqlite_data_and_isolates_public(self) -> None:
        base = Path(self._tmp_dir.name)  # type: ignore[union-attr]
        sqlite_path = base / "legacy.db"
        fixture = _build_synthetic_legacy_sqlite(sqlite_path, _node_legacy_hash("LegacyAdminPass!99"))

        # Seed connections setting in legacy SQLite as well
        conn = sqlite3.connect(str(sqlite_path))
        try:
            conn.execute(
                "INSERT INTO production_documents VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "@zane-system",
                    "settings",
                    "connections",
                    1,
                    json.dumps({"comfyuiBaseUrl": "http://127.0.0.1:8188", "projectDirectory": str(base), "workflowTimeoutMinutes": 40}),
                    datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                ),
            )
            conn.commit()
        finally:
            conn.close()

        _run_async(migrate_sqlite_to_pg(sqlite_path, self._dsn, allow_stale_inflight=True))

        data_dir = base / "v2-data"
        data_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(
            [
                sys.executable,
                "-B",
                str(HERE / "scripts" / "start.py"),
                "--backend-v2-preview",
                "--production",
                "--auto-migrate",
                "--database-dsn",
                self._dsn,
                "--port",
                "0",
                "--public-port",
                "0",
                "--data-dir",
                str(data_dir),
                "--control-stdin",
            ],
            cwd=str(HERE),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            hello = _read_json_line(proc)
            self.assertTrue(hello.get("dbVerified"))
            admin_port = int(hello["port"])  # type: ignore[arg-type]
            public_port = int(hello["publicPort"])  # type: ignore[arg-type]

            st_login, hdrs, _ = _http_json(
                admin_port,
                "POST",
                "/api/auth/login",
                body={"username": "legacyadmin", "password": "LegacyAdminPass!99"},
                origin=f"http://127.0.0.1:{admin_port}",
            )
            self.assertEqual(st_login, 200)
            cookie = hdrs["set-cookie"].split(";", 1)[0]

            st_conn, _, conn_res = _http_json(admin_port, "GET", "/api/settings", cookie=cookie)
            self.assertEqual(st_conn, 200)
            self.assertEqual(conn_res.get("workflowTimeoutMinutes"), 40)

            st_fb, _, fb_res = _http_json(admin_port, "GET", "/api/v1/system-feedback", cookie=cookie)
            self.assertEqual(st_fb, 200)
            self.assertEqual(fb_res.get("total"), 1)

            st_cr, _, cr_res = _http_json(
                admin_port,
                "GET",
                f"/api/v1/runs/11111111-1111-4111-8111-111111111111/critiques",
                cookie=cookie,
            )
            self.assertEqual(st_cr, 200)
            self.assertGreaterEqual(int(cr_res.get("total", 0)), 1)

            # Verify public listener isolation on shared PG19 pool
            st_pub_404, _, _ = _http_json(public_port, "GET", "/api/settings")
            self.assertEqual(st_pub_404, 404)
            st_pub_403, _, _ = _http_json(public_port, "GET", "/api/v1/self/tokens", cookie=cookie)
            self.assertEqual(st_pub_403, 403)
            self.assertTrue(fixture["rawApiToken"])
        finally:
            rc = _stop_launcher(proc)
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
