"""Comprehensive unit, ASGI, 19-golden Qwen, MCP, and PG SQL contract tests for M1 domains."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import unittest

import httpx

from backend.app import create_app
from backend.contracts.openapi import generate_typescript_types
from backend.core.config import BackendSettings
from backend.core.db import Database
from backend.core.errors import ApiError
from backend.core.security import LoginLimiter, hash_password_scrypt, verify_password_scrypt
from backend.domains.auth.models import CreateUserRequest
from backend.domains.auth.repo import MemoryAuthRepo, PostgresAuthRepo
from backend.domains.auth.service import AuthService
from backend.domains.credits.repo import MemoryCreditRepo, PostgresCreditRepo
from backend.domains.credits.service import CreditService
from backend.domains.credits.units import from_units, has_at_most_two_decimals, to_units
from backend.domains.settings.repo import MemorySettingsRepo, PostgresSettingsRepo, StoredSetting
from backend.domains.settings.service import QwenTtsSettingsService

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_FILE = ROOT / "scripts" / "fixtures" / "qwen-read-golden.json"


class _SqlRecorderCursor:
    def __init__(self, answers: list[object]) -> None:
        self.answers = list(answers)
        self.queries: list[tuple[str, tuple[object, ...]]] = []

    async def execute(self, sql: str, params=()) -> None:
        self.queries.append((" ".join(sql.split()), tuple(params)))

    async def fetchone(self):
        return self.answers.pop(0) if self.answers else None

    async def fetchall(self):
        val = self.answers.pop(0) if self.answers else []
        return val

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class _SqlRecorderTx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class _SqlRecorderConn:
    def __init__(self, cur: _SqlRecorderCursor) -> None:
        self._cur = cur

    def transaction(self):
        return _SqlRecorderTx()

    def cursor(self):
        return self._cur

    async def close(self) -> None:
        pass


def _build_m1_stack(tmp_dir: str, *, trusted_origin: str = "http://admin.local"):
    clock_now = [datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)]
    auth_repo = MemoryAuthRepo(clock=lambda: clock_now[0])
    credit_repo = MemoryCreditRepo(clock=lambda: clock_now[0])
    settings_repo = MemorySettingsRepo()

    auth_svc = AuthService(
        auth_repo,
        login_limiter=LoginLimiter(max_attempts=5, max_concurrent=4),
        default_package_ids=lambda: ["pkg-default"],
        clock=lambda: clock_now[0],
    )
    credit_svc = CreditService(credit_repo, clock=lambda: clock_now[0])
    settings_svc = QwenTtsSettingsService(settings_repo)

    settings = BackendSettings(source_root=ROOT, data_dir=Path(tmp_dir) / "data", release_id="m1-test")
    admin_app = create_app(
        settings,
        auth_service=auth_svc,
        credit_service=credit_svc,
        settings_service=settings_svc,
        trusted_origin=trusted_origin,
        public_user_only=False,
    )
    public_app = create_app(
        settings,
        auth_service=auth_svc,
        credit_service=credit_svc,
        settings_service=settings_svc,
        trusted_origin="http://public.local",
        public_user_only=True,
    )
    return clock_now, auth_repo, credit_repo, settings_repo, auth_svc, credit_svc, settings_svc, admin_app, public_app


class AuthAndCdkTests(unittest.TestCase):
    def test_scrypt_and_strict_bearer_priority_and_auth_version_revocation(self) -> None:
        import tempfile

        ver = hash_password_scrypt("StrongPass123!")
        self.assertRegex(ver, r"^scrypt-v1:[0-9a-f]{32}:[0-9a-f]{64}$")
        self.assertTrue(verify_password_scrypt("StrongPass123!", ver))
        self.assertFalse(verify_password_scrypt("WrongPass", ver))

        with tempfile.TemporaryDirectory() as tmp:
            clock_now, _ar, _cr, _sr, auth_svc, _cs, _ss, admin_app, public_app = _build_m1_stack(tmp)

            async def run() -> None:
                admin = await auth_svc.create_user(
                    CreateUserRequest(username="rootadmin", displayName="Root", password="AdminPassword1!", role="admin"),
                    actor_id=None,
                )
                user = await auth_svc.create_user(
                    CreateUserRequest(username="alice", displayName="Alice", password="UserPassword1!", role="user"),
                    actor_id=admin.id,
                )

                async with (
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=admin_app), base_url="http://admin.local") as ac,
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=public_app), base_url="http://public.local") as pc,
                ):
                    st = await pc.get("/api/auth/status")
                    self.assertEqual(st.json(), {"initialized": True, "entryMode": "full", "selfSignup": False})

                    # Wrong password never leaks account existence
                    bad_login = await ac.post("/api/auth/login", json={"username": "nobody", "password": "x"})
                    bad_login2 = await ac.post("/api/auth/login", json={"username": "alice", "password": "wrong"})
                    self.assertEqual((bad_login.status_code, bad_login.json()["code"]), (401, "LOGIN_FAILED"))
                    self.assertEqual((bad_login2.status_code, bad_login2.json()["code"]), (401, "LOGIN_FAILED"))

                    # Cookie login + self account + API token
                    r_login = await ac.post("/api/auth/login", json={"username": "rootadmin", "password": "AdminPassword1!"})
                    self.assertEqual(r_login.status_code, 200)
                    admin_cookie = r_login.cookies[auth_svc.session_cookie_name]
                    self.assertIn("httponly", r_login.headers.get("set-cookie", "").lower())
                    self.assertIn("samesite=strict", r_login.headers.get("set-cookie", "").lower())

                    # Bearer priority: unissued or malformed Bearer NEVER falls back to valid Cookie!
                    for bad_auth in ("", "Basic xyz", "Bearer ", "Bearer unissued-token"):
                        r_fb = await ac.get(
                            "/api/v1/self/account",
                            headers={"Authorization": bad_auth, "Cookie": f"{auth_svc.session_cookie_name}={admin_cookie}"},
                        )
                        self.assertEqual((r_fb.status_code, r_fb.json()["code"]), (401, "AUTH_REQUIRED"))

                    # Cookie mutation CSRF check (missing/wrong Origin -> 403)
                    r_csrf = await ac.post(
                        "/api/v1/self/api-tokens",
                        headers={"Cookie": f"{auth_svc.session_cookie_name}={admin_cookie}"},
                        json={"name": "cli"},
                    )
                    self.assertEqual((r_csrf.status_code, r_csrf.json()["code"]), (403, "INVALID_REQUEST_ORIGIN"))

                    r_tok = await ac.post(
                        "/api/v1/self/api-tokens",
                        headers={
                            "Cookie": f"{auth_svc.session_cookie_name}={admin_cookie}",
                            "Origin": "http://admin.local",
                        },
                        json={"name": "cli"},
                    )
                    self.assertEqual(r_tok.status_code, 200)
                    admin_bearer = r_tok.json()["token"]

                    # User login on public listener
                    r_ulogin = await pc.post("/api/auth/login", json={"username": "alice", "password": "UserPassword1!"})
                    self.assertEqual(r_ulogin.status_code, 200)
                    user_cookie = r_ulogin.cookies[auth_svc.session_cookie_name]

                    # Dual port: public rejects admin credential (403) and admin endpoints (404)
                    r_pub_adm = await pc.get("/api/v1/self/account", headers={"Authorization": f"Bearer {admin_bearer}"})
                    self.assertEqual((r_pub_adm.status_code, r_pub_adm.json()["code"]), (403, "PUBLIC_USER_ONLY"))
                    r_pub_users = await pc.get("/api/v1/users", headers={"Cookie": f"{auth_svc.session_cookie_name}={user_cookie}"})
                    self.assertEqual((r_pub_users.status_code, r_pub_users.json()["code"]), (404, "PUBLIC_ENDPOINT_UNAVAILABLE"))

                    # Role/password/enabled change bumps auth_version -> immediately revokes user's active session!
                    r_u_tok = await pc.post(
                        "/api/v1/self/api-tokens",
                        headers={"Cookie": f"{auth_svc.session_cookie_name}={user_cookie}", "Origin": "http://public.local"},
                        json={"name": "user-cli"},
                    )
                    user_bearer = r_u_tok.json()["token"]

                    r_patch_u = await ac.patch(
                        f"/api/v1/users/{user.id}",
                        headers={"Authorization": f"Bearer {admin_bearer}"},
                        json={"revision": 1, "password": "NewUserPass2!"},
                    )
                    self.assertEqual(r_patch_u.status_code, 200)
                    self.assertEqual(r_patch_u.json()["revision"], 2)

                    # Stale revision -> 409 USER_REVISION_CONFLICT
                    r_stale_u = await ac.patch(
                        f"/api/v1/users/{user.id}",
                        headers={"Authorization": f"Bearer {admin_bearer}"},
                        json={"revision": 1, "displayName": "Stale"},
                    )
                    self.assertEqual((r_stale_u.status_code, r_stale_u.json()["code"]), (409, "USER_REVISION_CONFLICT"))

                    # Both user's cookie and API bearer must be dead now
                    self.assertEqual(
                        (await pc.get("/api/v1/self/account", headers={"Cookie": f"{auth_svc.session_cookie_name}={user_cookie}"})).status_code,
                        401,
                    )
                    self.assertEqual(
                        (await pc.get("/api/v1/self/account", headers={"Authorization": f"Bearer {user_bearer}"})).status_code,
                        401,
                    )

                    # Logout revokes only that session
                    r_out = await ac.post(
                        "/api/v1/self/logout",
                        headers={"Cookie": f"{auth_svc.session_cookie_name}={admin_cookie}", "Origin": "http://admin.local"},
                    )
                    self.assertEqual(r_out.json(), {"loggedOut": True})
                    self.assertEqual(
                        (await ac.get("/api/v1/self/account", headers={"Cookie": f"{auth_svc.session_cookie_name}={admin_cookie}"})).status_code,
                        401,
                    )
                    # Admin bearer stays valid because it's a separate credential
                    self.assertEqual(
                        (await ac.get("/api/v1/self/account", headers={"Authorization": f"Bearer {admin_bearer}"})).status_code,
                        200,
                    )

                    # Rate limit triggers 429 LOGIN_RATE_LIMITED
                    for _ in range(5):
                        await ac.post("/api/auth/login", json={"username": "ratecheck", "password": "bad"})
                    r_rl = await ac.post("/api/auth/login", json={"username": "ratecheck", "password": "bad"})
                    self.assertEqual((r_rl.status_code, r_rl.json()["code"]), (429, "LOGIN_RATE_LIMITED"))
                    self.assertTrue(int(r_rl.headers.get("retry-after", "0")) >= 1)

            asyncio.run(run())


class CreditsAndCdkFlowTests(unittest.TestCase):
    def test_integer_li_precision_reserve_settle_and_cdk_void_suspension(self) -> None:
        import tempfile

        self.assertEqual(from_units(to_units(0.1) + to_units(0.2)), 0.3)
        self.assertTrue(has_at_most_two_decimals(0.05))
        self.assertFalse(has_at_most_two_decimals(0.145))
        self.assertFalse(has_at_most_two_decimals(1.005))

        with tempfile.TemporaryDirectory() as tmp:
            clock_now, auth_repo, credit_repo, _sr, auth_svc, credit_svc, _ss, admin_app, public_app = _build_m1_stack(tmp)

            async def run() -> None:
                admin = await auth_svc.create_user(
                    CreateUserRequest(username="admin1", displayName="Admin", password="AdminPassword1!", role="admin"),
                    actor_id=None,
                )
                _, adm_tok = await auth_svc.login("admin1", "AdminPassword1!", client_ip="127.0.0.1")

                async with (
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=admin_app), base_url="http://admin.local") as ac,
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=public_app), base_url="http://public.local") as pc,
                ):
                    adm_hdr = {"Cookie": f"{auth_svc.session_cookie_name}={adm_tok}", "Origin": "http://admin.local"}

                    # Idempotent batch creation with difference warning
                    r_b1 = await ac.post(
                        "/api/v1/redeem-batches",
                        headers=adm_hdr,
                        json={"batchId": "batch-1", "name": "体验卡", "faceValue": 12.5, "count": 2, "packageId": "pkg-a"},
                    )
                    self.assertEqual(r_b1.status_code, 200)
                    self.assertTrue(r_b1.json()["created"])
                    code1, code2 = r_b1.json()["codes"]

                    r_b_dup = await ac.post(
                        "/api/v1/redeem-batches",
                        headers=adm_hdr,
                        json={"batchId": "batch-1", "name": "改名", "faceValue": 99.0, "count": 2},
                    )
                    self.assertFalse(r_b_dup.json()["created"])
                    self.assertEqual(r_b_dup.json()["codes"], [code1, code2])
                    self.assertIn("名称", r_b_dup.json()["warning"])

                    # Inspect & first CDK login creates account + redeems + grants bound package
                    r_insp = await pc.post("/api/auth/cdk/inspect", json={"code": code1.lower().replace("-", " ")})
                    self.assertEqual((r_insp.status_code, r_insp.json()["known"], r_insp.json()["faceValue"]), (200, False, 12.5))

                    r_cdk1 = await pc.post("/api/auth/cdk/login", json={"code": code1, "displayName": "创作者A"})
                    self.assertEqual(r_cdk1.status_code, 200)
                    self.assertTrue(r_cdk1.json()["created"])
                    self.assertEqual(r_cdk1.json()["packageId"], "pkg-a")
                    cdk_user_id = r_cdk1.json()["userId"]
                    cdk_cookie = r_cdk1.cookies[auth_svc.session_cookie_name]

                    # Repeat CDK login returns the exact same user
                    r_cdk_again = await pc.post("/api/auth/cdk/login", json={"code": code1})
                    self.assertFalse(r_cdk_again.json()["created"])
                    self.assertEqual(r_cdk_again.json()["userId"], cdk_user_id)

                    # Reserve & Settle (refund-only, never over-charge, idempotent)
                    bal0 = (await pc.get("/api/v1/self/credits", headers={"Cookie": f"{auth_svc.session_cookie_name}={cdk_cookie}"})).json()
                    self.assertEqual((bal0["balance"], bal0["available"], bal0["reserved"]), (12.5, 12.5, 0.0))

                    res_amt, bal1 = await credit_svc.reserve(cdk_user_id, "run-1", 10.0)
                    self.assertEqual((res_amt, bal1.balance, bal1.available, bal1.reserved), (10.0, 2.5, 2.5, 10.0))
                    # Idempotent reserve replay
                    await credit_svc.reserve(cdk_user_id, "run-1", 10.0)
                    self.assertEqual((await credit_svc.balance(cdk_user_id)).balance, 2.5)

                    # Insufficient credits raises 402 with shortfall
                    with self.assertRaises(ApiError) as ins_err:
                        await credit_svc.reserve(cdk_user_id, "run-2", 5.0)
                    self.assertEqual((ins_err.exception.status_code, ins_err.exception.code), (402, "CREDIT_INSUFFICIENT"))
                    self.assertEqual(ins_err.exception.details["shortfall"], 2.5)

                    # Settle only 3.25 out of 10.0 reserved -> refunds 6.75 -> balance 9.25
                    actual_amt, bal2 = await credit_svc.settle(cdk_user_id, "run-1", 10.0, 3.25)
                    self.assertEqual((actual_amt, bal2.balance, bal2.reserved), (3.25, 9.25, 0.0))
                    # Trying to settle MORE than reserved caps at reserved (refund-only invariant)
                    actual_idemp, bal2_again = await credit_svc.settle(cdk_user_id, "run-1", 10.0, 50.0)
                    self.assertEqual((actual_idemp, bal2_again.balance), (10.0, 9.25))

                    # Ledger pagination
                    p1 = (await pc.get("/api/v1/self/credits/ledger?limit=2", headers={"Cookie": f"{auth_svc.session_cookie_name}={cdk_cookie}"})).json()
                    self.assertTrue(p1["hasMore"])
                    self.assertEqual(len(p1["items"]), 2)
                    p2 = (await pc.get(f"/api/v1/self/credits/ledger?limit=2&cursor={p1['nextCursor']}", headers={"Cookie": f"{auth_svc.session_cookie_name}={cdk_cookie}"})).json()
                    self.assertEqual(len(p2["items"]), 1)

                    # Reconciliation is healthy
                    rec = (await ac.get("/api/v1/credits/reconciliation", headers=adm_hdr)).json()
                    self.assertTrue(rec["healthy"])

                    # Void code1 (faceValue 12.5, balance 9.25) -> reclaims 9.25, shortfall 3.25, suspends cdk_user_id!
                    r_void = await ac.post("/api/v1/redeem-codes/batch-1-0001/void", headers=adm_hdr, json={"reclaim": True})
                    self.assertEqual(r_void.status_code, 200)
                    self.assertEqual((r_void.json()["reclaimedFaceValue"], r_void.json()["shortfall"]), (9.25, 3.25))
                    self.assertEqual(r_void.json()["suspendedUsers"], [cdk_user_id])

                    # Suspended user's existing cookie fails immediately
                    r_dead = await pc.get("/api/v1/self/account", headers={"Cookie": f"{auth_svc.session_cookie_name}={cdk_cookie}"})
                    self.assertEqual((r_dead.status_code, r_dead.json()["code"]), (401, "ACCOUNT_DISABLED"))

                    # Redeeming code2 for that user reactivates them
                    res_redeem2 = await credit_svc.redeem(cdk_user_id, code2)
                    self.assertTrue(res_redeem2.redeemed)
                    self.assertTrue((await auth_repo.get_user_by_id(cdk_user_id)).enabled)

                    # Voided code cannot be inspected or redeemed
                    self.assertEqual((await pc.post("/api/auth/cdk/inspect", json={"code": code1})).status_code, 404)

                    # Naive expiresAt (missing timezone offset) must be rejected with 400 INVALID_REDEEM_EXPIRY
                    r_bad_exp = await ac.post(
                        "/api/v1/redeem-batches",
                        headers=adm_hdr,
                        json={
                            "batchId": "batch-naive-exp",
                            "name": "无时区有效期",
                            "faceValue": 10.0,
                            "count": 1,
                            "expiresAt": "2027-01-01T00:00:00",
                        },
                    )
                    self.assertEqual((r_bad_exp.status_code, r_bad_exp.json()["code"]), (400, "INVALID_REDEEM_EXPIRY"))

                    # Adjust CAS conflict check
                    bal_now = (await credit_svc.balance(cdk_user_id))
                    r_adj_bad = await ac.post(
                        f"/api/v1/users/{cdk_user_id}/credits/adjust",
                        headers=adm_hdr,
                        json={"revision": bal_now.revision + 9, "delta": 1.0, "note": "wrong rev"},
                    )
                    self.assertEqual((r_adj_bad.status_code, r_adj_bad.json()["code"]), (409, "CREDIT_REVISION_CONFLICT"))

                    # Detect tampered account balance in reconciliation
                    acc = credit_repo._accounts[cdk_user_id]
                    credit_repo._accounts[cdk_user_id] = type(acc)(acc.user_id, acc.balance_units + 500, acc.revision, acc.updated_at)
                    rec_bad = (await ac.get("/api/v1/credits/reconciliation", headers=adm_hdr)).json()
                    self.assertFalse(rec_bad["healthy"])
                    self.assertEqual(len(rec_bad["mismatchedBalances"]), 1)

            asyncio.run(run())


class Qwen19GoldenAndMcpTests(unittest.TestCase):
    def test_qwen_19_golden_observations_patch_and_in_process_mcp(self) -> None:
        import tempfile

        golden = json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))["observations"]
        self.assertEqual(len(golden), 19)

        with tempfile.TemporaryDirectory() as tmp:
            _clk, _ar, _cr, settings_repo, auth_svc, _cs, _ss, admin_app, public_app = _build_m1_stack(tmp)

            async def run() -> None:
                admin = await auth_svc.create_user(
                    CreateUserRequest(username="qadmin", displayName="QAdmin", password="AdminPassword1!", role="admin"),
                    actor_id=None,
                )
                user = await auth_svc.create_user(
                    CreateUserRequest(username="quser", displayName="QUser", password="UserPassword1!", role="user"),
                    actor_id=admin.id,
                )
                _, adm_cookie = await auth_svc.login("qadmin", "AdminPassword1!", client_ip="127.0.0.1")
                adm_bearer = (await auth_svc.create_api_token(admin.id, "adm-tok")).token
                usr_bearer = (await auth_svc.create_api_token(user.id, "usr-tok")).token

                async with (
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=admin_app), base_url="http://admin.local") as ac,
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=public_app), base_url="http://public.local") as pc,
                ):
                    def resolve_ref(name: str):
                        v = golden[name]
                        return resolve_ref(v) if isinstance(v, str) else v

                    async def replay(name: str, client: httpx.AsyncClient, method: str, path: str, headers: dict[str, str]):
                        exp = resolve_ref(name)
                        resp = await client.request(method, path, headers=headers)
                        self.assertEqual(resp.status_code, exp["status"], name)
                        self.assertEqual(resp.headers.get("cache-control"), exp["cache"], name)
                        self.assertEqual(resp.headers.get("vary"), exp["vary"], name)
                        if exp["requestIdHeader"]:
                            self.assertTrue(resp.headers.get("x-request-id"), name)
                        if exp["length"] is not None:
                            self.assertEqual(resp.headers.get("content-length"), exp["length"], name)
                        if exp["type"] is not None:
                            self.assertEqual(resp.headers.get("content-type"), exp["type"], name)
                        if not exp["etag"].startswith("<"):
                            self.assertEqual(resp.headers.get("etag"), exp["etag"], name)
                        if exp["body"] == "":
                            self.assertEqual(resp.content, b"", name)
                        elif isinstance(exp["body"], dict):
                            body_json = resp.json()
                            if exp["body"].get("requestId") == "<matches-header>":
                                expected_body = {**exp["body"], "requestId": resp.headers["x-request-id"]}
                            else:
                                expected_body = exp["body"]
                            self.assertEqual(body_json, expected_body, name)

                    adm_h = {"Authorization": f"Bearer {adm_bearer}"}
                    qpath = "/api/v1/settings/qwen-tts"

                    await replay("fresh", ac, "GET", qpath, adm_h)
                    await replay("repeat", ac, "GET", qpath, adm_h)
                    await replay("bareQuestion", ac, "GET", qpath + "?", adm_h)
                    await replay("unknownKeyEmptyValue", ac, "GET", qpath + "?foo=", adm_h)
                    await replay("unknownKeyRepeated", ac, "GET", qpath + "?a=1&a=2", adm_h)
                    await replay("unauth", ac, "GET", qpath, {})
                    await replay("badBearer", ac, "GET", qpath, {"Authorization": "Bearer unknown"})
                    await replay("userBadQuery", ac, "GET", qpath + "?foo=1", {"Authorization": f"Bearer {usr_bearer}"})
                    await replay("wrongActor", ac, "GET", qpath, {**adm_h, "X-Zane-Actor": "wrong"})
                    await replay("cookieAdmin", ac, "GET", qpath, {"Cookie": f"{auth_svc.session_cookie_name}={adm_cookie}"})
                    await replay(
                        "cookieAdminButBadBearer",
                        ac,
                        "GET",
                        qpath,
                        {"Cookie": f"{auth_svc.session_cookie_name}={adm_cookie}", "Authorization": "Bearer wrong"},
                    )
                    await replay("head", ac, "HEAD", qpath, adm_h)
                    fresh_etag = resolve_ref("fresh")["etag"]
                    await replay("conditional", ac, "GET", qpath, {**adm_h, "If-None-Match": fresh_etag})
                    await replay("conditionalNoCache", ac, "GET", qpath, {**adm_h, "If-None-Match": fresh_etag, "Cache-Control": "no-cache"})
                    await replay("slash", ac, "GET", qpath + "/", adm_h)
                    await replay("publicEvenAdmin", pc, "GET", qpath, adm_h)

                    # Seed saved snapshot (revision=1)
                    settings_repo._rows["qwen-tts"] = StoredSetting(
                        key="qwen-tts",
                        revision=1,
                        value={
                            "enabled": False,
                            "pythonPath": "S:/synthetic/python.exe",
                            "runnerPath": "S:/synthetic/runner.py",
                            "modelPath": "S:/synthetic/models",
                            "device": "cpu",
                            "timeoutSeconds": 18,
                        },
                        updated_at="2026-12-10T00:00:00Z",
                    )
                    await replay("saved", ac, "GET", qpath, adm_h)
                    await replay("afterStale", ac, "GET", qpath, adm_h)

                    # Seed partialImport snapshot (revision=2)
                    settings_repo._rows["qwen-tts"] = StoredSetting(
                        key="qwen-tts",
                        revision=2,
                        value={"pythonPath": "S:/synthetic/only"},
                        updated_at="2026-12-10T00:00:00Z",
                    )
                    await replay("partialImport", ac, "GET", qpath, adm_h)

                    # PATCH via HTTP & MCP parity + CAS conflict + semantic validation
                    r_patch = await ac.patch(
                        qpath + "/",
                        headers=adm_h,
                        json={
                            "revision": 2,
                            "enabled": True,
                            "pythonPath": "S:/synthetic/python.exe",
                            "runnerPath": "/synthetic/runner.py",
                            "modelPath": "S:/synthetic/models",
                            "device": "cuda:0",
                            "timeoutSeconds": 30,
                        },
                    )
                    self.assertEqual((r_patch.status_code, r_patch.json()["revision"], r_patch.json()["configured"]), (200, 3, True))

                    r_bad_path = await ac.patch(
                        qpath,
                        headers=adm_h,
                        json={
                            "revision": 3,
                            "enabled": True,
                            "pythonPath": "relative/path",
                            "runnerPath": "/synthetic/runner.py",
                            "modelPath": "S:/synthetic/models",
                        },
                    )
                    self.assertEqual((r_bad_path.status_code, r_bad_path.json()["code"]), (400, "QWEN_TTS_INVALID_CONFIG"))

                    r_stale_patch = await ac.patch(
                        qpath,
                        headers=adm_h,
                        json={
                            "revision": 2,
                            "enabled": False,
                            "pythonPath": "/a",
                            "runnerPath": "/b",
                            "modelPath": "/c",
                        },
                    )
                    self.assertEqual((r_stale_patch.status_code, r_stale_patch.json()["code"]), (409, "RESOURCE_REVISION_CONFLICT"))

                    # In-process MCP calls: get_qwen_tts_settings + update_qwen_tts_settings + list_redeem_codes (path param!)
                    mcp_get = (
                        await ac.post(
                            "/mcp",
                            headers=adm_h,
                            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_qwen_tts_settings", "arguments": {}}},
                        )
                    ).json()["result"]
                    self.assertFalse(mcp_get["isError"])
                    self.assertEqual(mcp_get["structuredContent"]["data"], r_patch.json())

                    mcp_upd = (
                        await ac.post(
                            "/mcp",
                            headers=adm_h,
                            json={
                                "jsonrpc": "2.0",
                                "id": 2,
                                "method": "tools/call",
                                "params": {
                                    "name": "update_qwen_tts_settings",
                                    "arguments": {
                                        "revision": 3,
                                        "enabled": False,
                                        "pythonPath": "/opt/py",
                                        "runnerPath": "/opt/run.py",
                                        "modelPath": "/opt/model",
                                        "device": "cpu",
                                        "timeoutSeconds": 60,
                                    },
                                },
                            },
                        )
                    ).json()["result"]
                    self.assertFalse(mcp_upd["isError"])
                    self.assertEqual(mcp_upd["structuredContent"]["data"]["revision"], 4)

                    # MCP path parameter extraction + users keyset pagination
                    r_b = await ac.post(
                        "/api/v1/redeem-batches",
                        headers=adm_h,
                        json={"batchId": "mcp-b1", "name": "MCP批次", "faceValue": 5.0, "count": 1},
                    )
                    self.assertEqual(r_b.status_code, 200)
                    mcp_codes = (
                        await ac.post(
                            "/mcp",
                            headers=adm_h,
                            json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_redeem_codes", "arguments": {"batch_id": "mcp-b1"}}},
                        )
                    ).json()["result"]
                    self.assertFalse(mcp_codes["isError"])
                    self.assertEqual(len(mcp_codes["structuredContent"]["data"]["codes"]), 1)

                    # Cookie-authenticated mutating /mcp tools/call enforces CSRF origin check
                    mcp_csrf_bad = (
                        await ac.post(
                            "/mcp",
                            headers={"Cookie": f"{auth_svc.session_cookie_name}={adm_cookie}", "Origin": "http://evil.example"},
                            json={
                                "jsonrpc": "2.0",
                                "id": 4,
                                "method": "tools/call",
                                "params": {
                                    "name": "update_qwen_tts_settings",
                                    "arguments": {
                                        "revision": 4,
                                        "enabled": False,
                                        "pythonPath": "/opt/py",
                                        "runnerPath": "/opt/run.py",
                                        "modelPath": "/opt/model",
                                        "device": "cpu",
                                        "timeoutSeconds": 60,
                                    },
                                },
                            },
                        )
                    ).json()["result"]
                    self.assertTrue(mcp_csrf_bad["isError"])
                    self.assertEqual(mcp_csrf_bad["structuredContent"]["error"]["code"], "INVALID_REQUEST_ORIGIN")

                    mcp_csrf_ok = (
                        await ac.post(
                            "/mcp",
                            headers={"Cookie": f"{auth_svc.session_cookie_name}={adm_cookie}", "Origin": "http://admin.local"},
                            json={
                                "jsonrpc": "2.0",
                                "id": 5,
                                "method": "tools/call",
                                "params": {
                                    "name": "update_qwen_tts_settings",
                                    "arguments": {
                                        "revision": 4,
                                        "enabled": False,
                                        "pythonPath": "/opt/py",
                                        "runnerPath": "/opt/run.py",
                                        "modelPath": "/opt/model",
                                        "device": "cpu",
                                        "timeoutSeconds": 60,
                                    },
                                },
                            },
                        )
                    ).json()["result"]
                    self.assertFalse(mcp_csrf_ok["isError"])
                    self.assertEqual(mcp_csrf_ok["structuredContent"]["data"]["revision"], 5)

                    u_p1 = (await ac.get("/api/v1/users?limit=1", headers=adm_h)).json()
                    self.assertTrue(u_p1["hasMore"])
                    u_p2 = (await ac.get(f"/api/v1/users?limit=1&cursor={u_p1['nextCursor']}", headers=adm_h)).json()
                    self.assertEqual(len(u_p2["items"]), 1)
                    self.assertNotEqual(u_p1["items"][0]["id"], u_p2["items"][0]["id"])

                    # Verify OpenAPI user-only strips all admin schemas
                    pub_oas = (await pc.get("/api/v1/openapi.json")).json()
                    self.assertNotIn("/api/v1/settings/qwen-tts", pub_oas["paths"])
                    self.assertIn("/api/auth/cdk/login", pub_oas["paths"])
                    ts_user = generate_typescript_types(pub_oas)
                    self.assertIn("export interface CdkLoginResponse", ts_user)
                    self.assertNotIn("QwenTtsSettingsResponse", ts_user)

            asyncio.run(run())


class PostgresRepoSqlContractTests(unittest.TestCase):
    def test_postgres_repos_execute_normalized_0001_queries(self) -> None:
        cur = _SqlRecorderCursor(
            answers=[
                ("u1", "OK"),
                None,
                (1000, 1),
                ("2026-12-10T00:00:00Z",),
                ("qwen-tts", 1, {"enabled": True}, "2026-12-10T00:00:00Z"),
            ]
        )
        conn = _SqlRecorderConn(cur)

        async def connect():
            return conn

        db = Database(async_connect_factory=connect)
        auth_repo = PostgresAuthRepo(db)
        credit_repo = PostgresCreditRepo(db)
        settings_repo = PostgresSettingsRepo(db)

        async def run() -> None:
            uid, dec = await auth_repo.pin_admin_in_tx(cur, b"\x01" * 32, "u1")
            self.assertEqual((uid, dec), ("u1", "OK"))
            applied, entry, rev = await credit_repo.apply_delta(
                user_id="u1",
                delta_units=500,
                kind="adjust",
                ref_type="user",
                ref_id="u1",
                idempotency_key="k1",
                actor_user_id="admin1",
                note="grant",
                expected_revision=1,
            )
            self.assertTrue(applied)
            self.assertEqual((entry.balance_after_units, rev), (1500, 2))
            got = await settings_repo.get("qwen-tts")
            self.assertIsNotNone(got)
            self.assertEqual(got.revision, 1)

        asyncio.run(run())
        sql_text = "\n".join(q[0] for q in cur.queries)
        self.assertIn("SELECT user_id, decision FROM public.pin_admin", sql_text)
        self.assertIn("FROM credit_accounts WHERE user_id = %s FOR UPDATE", sql_text)
        self.assertIn("INSERT INTO credit_entries", sql_text)
        self.assertIn("FROM system_settings WHERE setting_key = %s", sql_text)

    def test_postgres_credit_apply_delta_handles_missing_account_revision_zero(self) -> None:
        async def run() -> None:
            # 1) expected_revision=0 when credit_accounts row is absent -> inserts revision=1 cleanly
            cur_ok = _SqlRecorderCursor(
                answers=[
                    None,  # SELECT idempotency_key -> not duplicate
                    None,  # SELECT balance, revision FOR UPDATE -> missing row (cur_rev=0)
                    (1,),  # INSERT credit_accounts ... RETURNING revision
                    ("2026-12-10T00:00:00Z",),  # INSERT credit_entries RETURNING created_at
                ]
            )
            repo_ok = PostgresCreditRepo(Database(async_connect_factory=lambda: asyncio.sleep(0, result=_SqlRecorderConn(cur_ok))))
            applied, entry, rev = await repo_ok.apply_delta(
                user_id="u-new",
                delta_units=500,
                kind="adjust",
                ref_type="user",
                ref_id="u-new",
                idempotency_key="k-new-0",
                actor_user_id="admin1",
                note="init",
                expected_revision=0,
            )
            self.assertTrue(applied)
            self.assertIsNotNone(entry)
            self.assertEqual((entry.balance_after_units, rev), (500, 1))
            sql_ok = "\n".join(q[0] for q in cur_ok.queries)
            self.assertIn("INSERT INTO credit_accounts (user_id, balance, revision) VALUES (%s, %s, 1) ON CONFLICT (user_id) DO NOTHING RETURNING revision", sql_ok)

            # 2) expected_revision=1 when credit_accounts row is absent -> 409 CREDIT_REVISION_CONFLICT (currentRevision=0), no insert
            cur_bad = _SqlRecorderCursor(
                answers=[
                    None,  # SELECT idempotency_key
                    None,  # SELECT balance, revision FOR UPDATE -> missing row (cur_rev=0)
                ]
            )
            repo_bad = PostgresCreditRepo(Database(async_connect_factory=lambda: asyncio.sleep(0, result=_SqlRecorderConn(cur_bad))))
            with self.assertRaises(ApiError) as err:
                await repo_bad.apply_delta(
                    user_id="u-new",
                    delta_units=500,
                    kind="adjust",
                    ref_type="user",
                    ref_id="u-new",
                    idempotency_key="k-new-1",
                    actor_user_id="admin1",
                    note="stale",
                    expected_revision=1,
                )
            self.assertEqual((err.exception.status_code, err.exception.code), (409, "CREDIT_REVISION_CONFLICT"))
            self.assertEqual(err.exception.details["currentRevision"], 0)
            self.assertNotIn("INSERT INTO credit_accounts", "\n".join(q[0] for q in cur_bad.queries))

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
