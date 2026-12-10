"""Unit and ASGI contract tests for the M0 unified Python+PostgreSQL foundation."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import httpx
from pydantic import BaseModel, Field

from backend.app import ProxiedAsset, create_app
from backend.contracts.mcp import create_mcp_router, list_guide_resources, read_guide_resource
from backend.contracts.openapi import export_openapi, generate_typescript_types
from backend.contracts.registry import OperationRegistry
from backend.core.config import BackendSettings, is_loopback_host
from backend.core.db import Database
from backend.core.errors import ApiError, error_payload, redact_error_text
from backend.core.pagination import decode_cursor, encode_cursor
from backend.core.security import (
    LoginLimiter,
    Principal,
    RequestContext,
    is_public_ip,
    resolve_contained_path,
    validate_actor_header,
    validate_public_http_url,
    validate_same_origin,
)
from backend.engine.contracts import CORE_CAPABILITY_IDS, ExternalReceiptState
from backend.migrations.runner import (
    IncompatibleSchemaError,
    MigrationChecksumError,
    apply_migrations,
    check_schema_compatibility,
    discover_migrations,
)
from scripts import start as launcher

ROOT = Path(__file__).resolve().parents[1]


class _DummyCursor:
    def __init__(self) -> None:
        self.applied: dict[int, tuple[str, str]] = {}
        self.executed_sql: list[str] = []

    async def execute(self, sql: str, params=()) -> None:
        self.executed_sql.append(sql)
        norm = " ".join(sql.split())
        if norm.startswith("INSERT INTO schema_migrations"):
            version, name, checksum = params
            self.applied[int(version)] = (str(name), str(checksum))

    async def fetchall(self):
        return [(v, cs) for v, (_name, cs) in sorted(self.applied.items())]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class _DummyTx:
    def __init__(self, conn) -> None:
        self._conn = conn

    async def __aenter__(self):
        self._conn.events.append("tx_begin")
        return self

    async def __aexit__(self, exc_type, *_args):
        self._conn.events.append("tx_rollback" if exc_type else "tx_commit")
        return False


class _DummyConn:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.cursor_obj = _DummyCursor()

    def transaction(self):
        return _DummyTx(self)

    def cursor(self):
        return self.cursor_obj

    async def close(self) -> None:
        self.events.append("close")


class ConfigAndSecurityTests(unittest.TestCase):
    def test_settings_reject_data_dir_inside_source_and_unsafe_public_lan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "data"
            s = BackendSettings(source_root=ROOT, data_dir=outside, release_id="m0.1", public_port=8800)
            self.assertTrue(is_loopback_host(s.host))
            with self.assertRaises(ValueError):
                BackendSettings(source_root=ROOT, data_dir=ROOT / "data-inside")
            with self.assertRaises(ValueError):
                BackendSettings(source_root=ROOT, data_dir=outside, release_id="bad release!")
            with self.assertRaises(ValueError):
                BackendSettings(source_root=ROOT, data_dir=outside, host="0.0.0.0", public_port=8800, allow_lan_ingress=False)
            with self.assertRaises(ValueError):
                BackendSettings(source_root=ROOT, data_dir=outside, host="127.0.0.1", public_host="0.0.0.0", public_port=8800, allow_lan_ingress=False)
            allowed = BackendSettings(source_root=ROOT, data_dir=outside, host="0.0.0.0", public_port=8800, allow_lan_ingress=True)
            self.assertTrue(allowed.allow_lan_ingress)

    def test_redaction_and_error_envelope(self) -> None:
        raw = r"Failed C:\Users\alice\secret.json bearer Bearer abc.123 postgres://u:pw@127.0.0.1:5432/db password=xyz"
        redacted = redact_error_text(raw)
        self.assertNotIn("alice", redacted)
        self.assertNotIn("abc.123", redacted)
        self.assertNotIn("pw@", redacted)
        self.assertNotIn("127.0.0.1:5432", redacted)
        self.assertNotIn("xyz", redacted)
        payload = error_payload("INTERNAL_ERROR", raw, "req-1", details={"secret": 1}, redact=True)
        self.assertEqual(set(payload), {"error", "code", "requestId"})

    def test_cursor_pagination_and_filter_drift(self) -> None:
        token = encode_cursor({"createdAt": "2026-12-10T00:00:00Z", "id": "r1"}, filter_hash="abc")
        self.assertEqual(decode_cursor(token, expected_filter_hash="abc"), {"createdAt": "2026-12-10T00:00:00Z", "id": "r1"})
        with self.assertRaises(ApiError) as bad:
            decode_cursor("not-base64!!!")
        self.assertEqual((bad.exception.status_code, bad.exception.code), (400, "INVALID_CURSOR"))
        with self.assertRaises(ApiError) as changed:
            decode_cursor(token, expected_filter_hash="def")
        self.assertEqual((changed.exception.status_code, changed.exception.code), (409, "PAGE_CHANGED"))

    def test_origin_actor_rate_limit_ssrf_and_path_containment(self) -> None:
        validate_same_origin(
            origin="http://127.0.0.1:8799",
            host="127.0.0.1:8799",
            sec_fetch_site="same-origin",
            trusted_origin="http://127.0.0.1:8799",
        )
        for kwargs in (
            {"origin": None, "host": "127.0.0.1:8799", "sec_fetch_site": "same-origin"},
            {"origin": "http://evil.example", "host": "127.0.0.1:8799", "sec_fetch_site": "same-origin"},
            {"origin": "http://127.0.0.1:8799", "host": "127.0.0.1:8799", "sec_fetch_site": "cross-site"},
        ):
            with self.assertRaises(ApiError) as err:
                validate_same_origin(trusted_origin="http://127.0.0.1:8799", **kwargs)
            self.assertEqual(err.exception.status_code, 403)

        admin = Principal(user_id="u-1", username="admin", role="admin", enabled=True)
        validate_actor_header("u-1", admin)
        with self.assertRaises(ApiError) as actor_err:
            validate_actor_header("u-2", admin)
        self.assertEqual((actor_err.exception.status_code, actor_err.exception.code), (409, "IDENTITY_CHANGED"))

        now = [100.0]
        limiter = LoginLimiter(window_seconds=60.0, max_attempts=2, max_concurrent=1, clock=lambda: now[0])
        limiter.enter("ip1")
        with self.assertRaises(ApiError) as conc_err:
            limiter.enter("ip1")
        self.assertEqual((conc_err.exception.status_code, conc_err.exception.code), (429, "LOGIN_RATE_LIMITED"))
        limiter.leave("ip1")
        limiter.enter("ip1")
        limiter.leave("ip1")
        with self.assertRaises(ApiError) as win_err:
            limiter.enter("ip1")
        self.assertEqual(win_err.exception.status_code, 429)
        now[0] += 61.0
        limiter.enter("ip1")
        limiter.leave("ip1")

        self.assertTrue(is_public_ip("93.184.216.34"))
        for bad_ip in ("127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "::1", "fc00::1", "fe80::1%eth0"):
            self.assertFalse(is_public_ip(bad_ip), bad_ip)
        self.assertEqual(validate_public_http_url("https://example.com/hook", resolver=lambda _h, _p: ["93.184.216.34"]), ["93.184.216.34"])
        for bad_url, resolver in (
            ("file:///etc/passwd", lambda _h, _p: ["93.184.216.34"]),
            ("http://user:pass@example.com/", lambda _h, _p: ["93.184.216.34"]),
            ("https://internal.test/a", lambda _h, _p: ["93.184.216.34", "127.0.0.1"]),
        ):
            with self.assertRaises(ApiError):
                validate_public_http_url(bad_url, resolver=resolver)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sub").mkdir()
            (root / "sub" / "ok.txt").write_text("hi", encoding="utf-8")
            self.assertEqual(resolve_contained_path(root, "sub/ok.txt"), (root / "sub" / "ok.txt").resolve())
            for bad_rel in ("", "a\0b", str(root / "sub" / "ok.txt"), "../outside.txt"):
                with self.assertRaises(ApiError):
                    resolve_contained_path(root, bad_rel)


class DatabaseAndMigrationTests(unittest.TestCase):
    def test_database_transactions_apply_bounded_timeouts_and_lazy_import(self) -> None:
        conn = _DummyConn()

        async def connect():
            return conn

        db = Database(async_connect_factory=connect, lock_timeout_ms=1500, statement_timeout_ms=4000, transaction_timeout_ms=9000)

        async def run() -> None:
            async with db.read_only_tx() as cur:
                await cur.execute("SELECT 1")
            async with db.write_tx() as cur:
                await cur.execute("UPDATE system_settings SET revision = 2")

        asyncio.run(run())
        self.assertEqual(conn.events, ["tx_begin", "tx_commit", "close", "tx_begin", "tx_commit", "close"])
        sql_log = "\n".join(conn.cursor_obj.executed_sql)
        self.assertIn("SET TRANSACTION READ ONLY", sql_log)
        self.assertIn("SET LOCAL lock_timeout = '1500ms'", sql_log)
        self.assertIn("SET LOCAL statement_timeout = '4000ms'", sql_log)
        self.assertIn("SET LOCAL transaction_timeout = '9000ms'", sql_log)

    def test_foundation_sql_contains_all_normalized_tables_and_invariants(self) -> None:
        migrations = discover_migrations()
        self.assertEqual([m.version for m in migrations], [1, 2])
        sql = migrations[0].sql
        required_objects = (
            "CREATE TABLE users",
            "CREATE TABLE credentials",
            "CREATE TABLE audit_logs",
            "CREATE FUNCTION pin_identity",
            "FROM public.credentials",
            "FROM public.users",
            "CREATE FUNCTION pin_admin",
            "FROM public.pin_identity",
            "CREATE TABLE credit_accounts",
            "CREATE TABLE credit_entries",
            "CREATE TABLE redeem_batches",
            "CREATE TABLE redeem_codes",
            "CREATE TABLE scenes",
            "CREATE TABLE scene_versions",
            "CREATE TABLE option_presets",
            "CREATE TABLE user_drafts",
            "CREATE TABLE task_drafts",
            "CREATE TABLE runs",
            "CREATE TABLE run_steps",
            "CREATE TABLE run_events",
            "CREATE TABLE external_task_receipts",
            "CREATE TABLE run_transition_journal",
            "CREATE TABLE run_subscriptions",
            "CREATE TABLE run_wake_outbox",
            "CREATE TABLE assets",
            "CREATE TABLE clip_selections",
            "CREATE TABLE run_critiques",
            "CREATE TABLE system_feedback",
            "CREATE TABLE code_package_configs",
            "CREATE TABLE code_package_runs",
            "CREATE TABLE code_package_kv",
            "CREATE TABLE legacy_package_archive",
            "CREATE TABLE system_settings",
        )
        for marker in required_objects:
            self.assertIn(marker, sql)
        self.assertEqual(len(CORE_CAPABILITY_IDS), 7)
        self.assertEqual(ExternalReceiptState.UNKNOWN.value, "unknown")

    def test_migration_runner_idempotency_checksum_and_rollback_guard(self) -> None:
        cur = _DummyCursor()
        first = asyncio.run(apply_migrations(cur))
        second = asyncio.run(apply_migrations(cur))
        self.assertEqual(first, [1, 2])
        self.assertEqual(second, [])
        applied = {v: cs for v, (_name, cs) in cur.applied.items()}
        self.assertEqual(check_schema_compatibility(applied), [])
        with self.assertRaises(MigrationChecksumError):
            check_schema_compatibility({1: "0" * 64})
        with self.assertRaises(IncompatibleSchemaError):
            check_schema_compatibility({**applied, 99: "f" * 64})


class SingleSourceContractAndDualPortTests(unittest.TestCase):
    def test_registry_rejects_duplicate_declarations(self) -> None:
        class Out(BaseModel):
            ok: bool

        reg = OperationRegistry()

        @reg.operation(op_id="op1", method="GET", path="/api/x", access="public", summary="x", response_model=Out, mcp_tool="tool_x")
        async def h1(_ctx: RequestContext) -> Out:
            return Out(ok=True)

        with self.assertRaises(ValueError):
            @reg.operation(op_id="op1", method="GET", path="/api/y", access="public", summary="y", response_model=Out)
            async def h2(_ctx: RequestContext) -> Out:
                return Out(ok=True)

        with self.assertRaises(ValueError):
            @reg.operation(op_id="op2", method="GET", path="/api/x", access="public", summary="y", response_model=Out)
            async def h3(_ctx: RequestContext) -> Out:
                return Out(ok=True)

        with self.assertRaises(ValueError):
            @reg.operation(op_id="op3", method="GET", path="/api/z", access="public", summary="z", response_model=Out, mcp_tool="tool_x")
            async def h4(_ctx: RequestContext) -> Out:
                return Out(ok=True)

    def test_dual_port_isolation_openapi_ts_and_in_process_mcp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = BackendSettings(source_root=ROOT, data_dir=Path(tmp) / "data", release_id="m0-test", is_production=False)
            principals = {
                "Bearer admin-tok": Principal(user_id="u-admin", username="root", role="admin", enabled=True),
                "Bearer user-tok": Principal(user_id="u-user", username="alice", role="user", enabled=True),
                "Bearer disabled-tok": Principal(user_id="u-off", username="off", role="user", enabled=False),
            }

            async def auth_resolver(request) -> Principal | None:
                return principals.get(request.headers.get("authorization", ""))

            seen_proxy_paths: list[tuple[str, str]] = []

            async def static_proxy(method: str, path: str) -> ProxiedAsset | None:
                seen_proxy_paths.append((method, path))
                if path == "/":
                    return ProxiedAsset(200, b"<html>ok</html>", {"content-type": "text/html; charset=utf-8", "set-cookie": "must-strip=1"})
                return None

            admin_app = create_app(settings, auth_resolver=auth_resolver, public_user_only=False, frontend_ready=True, static_proxy=static_proxy)
            public_app = create_app(settings, auth_resolver=auth_resolver, public_user_only=True, frontend_ready=True, static_proxy=static_proxy)

            async def exercise() -> None:
                async with (
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=admin_app), base_url="http://admin.local") as admin_c,
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=public_app), base_url="http://public.local") as pub_c,
                ):
                    # Health & Ready
                    self.assertEqual((await admin_c.get("/api/health")).json(), {"ok": True, "service": "zane-aigc-backend"})
                    ready = (await admin_c.get("/api/ready")).json()
                    self.assertEqual(ready, {"ready": True, "dbConfigured": False, "dbVerified": False, "frontendReady": True})

                    # Admin vs User vs Unauth vs Disabled vs Actor conflict on admin app
                    r_unauth = await admin_c.get("/api/v1/system/runtime-info")
                    self.assertEqual((r_unauth.status_code, r_unauth.json()["code"]), (401, "AUTH_REQUIRED"))
                    self.assertEqual(r_unauth.headers.get("cache-control"), "no-store")
                    self.assertTrue(r_unauth.headers.get("x-request-id"))

                    r_off = await admin_c.get("/api/v1/self/runtime-release", headers={"Authorization": "Bearer disabled-tok"})
                    self.assertEqual((r_off.status_code, r_off.json()["code"]), (401, "ACCOUNT_DISABLED"))

                    r_user_admin = await admin_c.get("/api/v1/system/runtime-info", headers={"Authorization": "Bearer user-tok"})
                    self.assertEqual((r_user_admin.status_code, r_user_admin.json()["code"]), (403, "ADMIN_REQUIRED"))

                    r_actor = await admin_c.get(
                        "/api/v1/self/runtime-release",
                        headers={"Authorization": "Bearer user-tok", "X-Zane-Actor": "wrong-actor"},
                    )
                    self.assertEqual((r_actor.status_code, r_actor.json()["code"]), (409, "IDENTITY_CHANGED"))

                    r_admin_ok = await admin_c.get("/api/v1/system/runtime-info", headers={"Authorization": "Bearer admin-tok"})
                    self.assertEqual(r_admin_ok.status_code, 200)
                    self.assertEqual(r_admin_ok.json()["coreCapabilities"], list(CORE_CAPABILITY_IDS))

                    # Public user listener fail-closed checks
                    r_pub_admin_route = await pub_c.get("/api/v1/system/runtime-info", headers={"Authorization": "Bearer user-tok"})
                    self.assertEqual((r_pub_admin_route.status_code, r_pub_admin_route.json()["code"]), (404, "PUBLIC_ENDPOINT_UNAVAILABLE"))

                    r_pub_unknown = await pub_c.get("/api/v1/not-migrated", headers={"Authorization": "Bearer user-tok"})
                    self.assertEqual((r_pub_unknown.status_code, r_pub_unknown.json()["code"]), (404, "PUBLIC_ENDPOINT_UNAVAILABLE"))

                    r_pub_admin_cred = await pub_c.get("/api/v1/self/runtime-release", headers={"Authorization": "Bearer admin-tok"})
                    self.assertEqual((r_pub_admin_cred.status_code, r_pub_admin_cred.json()["code"]), (403, "PUBLIC_USER_ONLY"))
                    r_pub_oas_admin = await pub_c.get("/api/v1/openapi.json", headers={"Authorization": "Bearer admin-tok"})
                    self.assertEqual((r_pub_oas_admin.status_code, r_pub_oas_admin.json()["code"]), (403, "PUBLIC_USER_ONLY"))

                    r_pub_user_ok = await pub_c.get("/api/v1/self/runtime-release", headers={"Authorization": "Bearer user-tok"})
                    self.assertEqual(r_pub_user_ok.status_code, 200)
                    self.assertEqual(r_pub_user_ok.json(), {"releaseId": "m0-test", "actorId": "u-user", "role": "user"})

                    # OpenAPI audience filtering & TS generation
                    admin_oas = (await admin_c.get("/api/v1/openapi.json")).json()
                    pub_oas = (await pub_c.get("/api/v1/openapi.json")).json()
                    self.assertIn("/api/v1/system/runtime-info", admin_oas["paths"])
                    self.assertNotIn("/api/v1/system/runtime-info", pub_oas["paths"])
                    self.assertIn("/api/v1/self/runtime-release", pub_oas["paths"])
                    self.assertEqual(pub_oas["x-zane-audience"], "user-only")
                    ts_out = generate_typescript_types(pub_oas)
                    self.assertIn("export interface RuntimeReleaseResponse", ts_out)
                    self.assertNotIn("RuntimeInfoResponse", ts_out)

                    # Static proxy strips Set-Cookie and ignores auth headers
                    r_static = await admin_c.get("/", headers={"Cookie": "zane_session=secret", "Authorization": "Bearer admin-tok"})
                    self.assertEqual(r_static.status_code, 200)
                    self.assertNotIn("set-cookie", r_static.headers)
                    self.assertEqual(seen_proxy_paths, [("GET", "/")])

                    # In-process Streamable HTTP /mcp
                    r_mcp_get = await admin_c.get("/mcp")
                    self.assertEqual((r_mcp_get.status_code, r_mcp_get.headers.get("allow")), (405, "POST"))

                    r_mcp_unauth = await admin_c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                    self.assertEqual((r_mcp_unauth.status_code, r_mcp_unauth.json()["code"]), (401, "AUTH_REQUIRED"))

                    r_mcp_pub_admin = await pub_c.post(
                        "/mcp",
                        headers={"Authorization": "Bearer admin-tok"},
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    )
                    self.assertEqual((r_mcp_pub_admin.status_code, r_mcp_pub_admin.json()["code"]), (403, "PUBLIC_USER_ONLY"))

                    init_resp = await admin_c.post(
                        "/mcp",
                        headers={"Authorization": "Bearer admin-tok"},
                        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                    )
                    self.assertIn("tools", init_resp.json()["result"]["capabilities"])

                    admin_tools = (
                        await admin_c.post("/mcp", headers={"Authorization": "Bearer admin-tok"}, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
                    ).json()["result"]["tools"]
                    pub_tools = (
                        await pub_c.post("/mcp", headers={"Authorization": "Bearer user-tok"}, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
                    ).json()["result"]["tools"]
                    self.assertEqual({t["name"] for t in admin_tools}, {"get_runtime_info", "get_runtime_release"})
                    self.assertEqual({t["name"] for t in pub_tools}, {"get_runtime_release"})

                    # Direct in-process tools/call and public boundary enforcement
                    call_ok = (
                        await admin_c.post(
                            "/mcp",
                            headers={"Authorization": "Bearer admin-tok"},
                            json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_runtime_info", "arguments": {}}},
                        )
                    ).json()["result"]
                    self.assertFalse(call_ok["isError"])
                    self.assertTrue(call_ok["structuredContent"]["ok"])
                    self.assertEqual(call_ok["structuredContent"]["data"]["releaseId"], "m0-test")

                    call_blocked = (
                        await pub_c.post(
                            "/mcp",
                            headers={"Authorization": "Bearer user-tok"},
                            json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_runtime_info", "arguments": {}}},
                        )
                    ).json()["result"]
                    self.assertTrue(call_blocked["isError"])
                    self.assertEqual(call_blocked["structuredContent"]["error"]["code"], "TOOL_UNAVAILABLE")

                    # Resources list/read from static guide markdown
                    res_list = (
                        await pub_c.post("/mcp", headers={"Authorization": "Bearer user-tok"}, json={"jsonrpc": "2.0", "id": 5, "method": "resources/list"})
                    ).json()["result"]["resources"]
                    self.assertTrue(any(r["uri"] == "zane://guide/overview" for r in res_list))
                    res_read = (
                        await pub_c.post(
                            "/mcp",
                            headers={"Authorization": "Bearer user-tok"},
                            json={"jsonrpc": "2.0", "id": 6, "method": "resources/read", "params": {"uri": "zane://guide/overview"}},
                        )
                    ).json()["result"]["contents"]
                    self.assertIn("@operation", res_read[0]["text"])

            asyncio.run(exercise())

    def test_mcp_request_model_validation_and_ts_generation(self) -> None:
        class EchoIn(BaseModel):
            count: int = Field(ge=1, le=5)

        class EchoOut(BaseModel):
            doubled: int

        reg = OperationRegistry()

        @reg.operation(
            op_id="echo_double",
            method="POST",
            path="/api/v1/self/echo",
            access="authenticated",
            mcp_tool="echo_double",
            summary="翻倍测试",
            request_model=EchoIn,
            response_model=EchoOut,
        )
        async def echo_double(_ctx: RequestContext, body: EchoIn) -> EchoOut:
            return EchoOut(doubled=body.count * 2)

        from fastapi import FastAPI

        app = FastAPI()

        async def resolve_ctx(_req) -> RequestContext:
            return RequestContext(
                request_id="r1",
                principal=Principal(user_id="u1", username="u", role="user", enabled=True),
            )

        reg.mount_fastapi(app, resolve_ctx)
        app.include_router(create_mcp_router(reg, resolve_ctx, release_id="test"))
        oas = export_openapi(app, reg, audience="user-only")
        ts = generate_typescript_types(oas)
        self.assertIn("export interface EchoIn", ts)
        self.assertIn("export interface EchoOut", ts)

        async def run() -> None:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test.local") as client:
                bad = (
                    await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "echo_double", "arguments": {"count": 99}}})
                ).json()["result"]
                self.assertTrue(bad["isError"])
                self.assertEqual(bad["structuredContent"]["error"]["code"], "INVALID_REQUEST")
                ok = (
                    await client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "echo_double", "arguments": {"count": 3}}})
                ).json()["result"]
                self.assertFalse(ok["isError"])
                self.assertEqual(ok["structuredContent"]["data"], {"doubled": 6})

        asyncio.run(run())
        self.assertTrue(list_guide_resources())
        self.assertIn("registry.py", read_guide_resource("zane://guide/overview"))


class LauncherTests(unittest.TestCase):
    def test_launcher_requires_explicit_opt_in_and_isolates_frontend_env(self) -> None:
        proc = subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / "start.py")], cwd=ROOT, capture_output=True, timeout=10)
        self.assertEqual((proc.returncode, proc.stdout), (2, b""))
        self.assertIn(b"--backend-v2-preview", proc.stderr)

        dirty = {
            **os.environ,
            "PGPASSWORD": "secret",
            "ZANE_ADMIN_TOKEN": "secret",
            "ZANE_DATABASE_DSN": "postgres://secret",
            "HTTP_PROXY": "http://127.0.0.1:8888",
            "PYTHONPATH": "/tmp/evil",
        }
        with tempfile.TemporaryDirectory() as tmp:
            clean = launcher.frontend_env(ROOT, "m0-test", tmp, dirty)
            launcher.assert_clean_frontend_env(clean)
            self.assertEqual((clean["NODE_ENV"], clean["BUN_RUNTIME_TRANSPILER_CACHE_PATH"]), ("production", "0"))
            for forbidden in ("PGPASSWORD", "ZANE_ADMIN_TOKEN", "ZANE_DATABASE_DSN", "HTTP_PROXY", "PYTHONPATH"):
                self.assertNotIn(forbidden, clean)
            with self.assertRaises(launcher.LauncherUnavailable):
                launcher.assert_clean_frontend_env({**clean, "PGHOST": "127.0.0.1"})

    def test_launcher_starts_preview_and_stops_on_control_pipe(self) -> None:
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "scripts" / "start.py"), "--backend-v2-preview", "--control-stdin"],
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            line = proc.stdout.readline().decode("utf-8").strip()
            hello = json.loads(line)
            self.assertEqual(hello["event"], "backend-v2-listening")
            self.assertFalse(hello["dbVerified"])
            self.assertFalse(hello["frontendReady"])
            resp = httpx.get(f"http://{hello['host']}:{hello['port']}/api/health", timeout=3.0)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["ok"], True)
            proc.stdin.write(b"stop\n")
            proc.stdin.flush()
            self.assertEqual(proc.wait(timeout=8), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()


if __name__ == "__main__":
    unittest.main()
