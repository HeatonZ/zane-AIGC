"""Tests for external CDK-only public user entry (port 8800) vs local/LAN admin entry (port 8799)."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.core.config import BackendSettings
from backend.domains.credits.models import CreateRedeemBatchRequest
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler
from backend.runtime.build import GenerationBuildContext, build_apps, build_services


class PublicCdkExternalEntryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.settings = BackendSettings(
            data_dir=Path(self._tmp.name),
            source_root=ROOT,
            is_production=True,
        )
        self.context = GenerationBuildContext(
            settings=self.settings,
            generation_settings=self.settings,
            db=None,
            run_store=MemoryRunStore(),
            scheduler=ResourceScheduler(),
            cancel_registry=None,
            data_dir=self.settings.data_dir,
            packages_root=ROOT / "scene-packages",
            assets_root=None,
            bun_executable=None,
            static_proxy=None,
            frontend_ready=False,
            secure_cookies=True,
            trusted_origin=None,
            local_only=True,
        )
        self.services = build_services(self.context)
        self.admin_app, self.public_app = build_apps(self.context, self.services, public_enabled=True)
        assert self.public_app is not None

    def _client(self, app: object, *, host: str = "127.0.0.1", base_url: str = "https://studio.example.com") -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(host, 54321)),
            base_url=base_url,
        )

    async def test_admin_stays_local_only_while_public_allows_external_ip(self) -> None:
        async with self._client(self.admin_app, host="203.0.113.42") as admin_ext:
            r = await admin_ext.get("/api/health")
            self.assertEqual(r.status_code, 403)
            self.assertEqual(r.json()["code"], "INGRESS_DENIED")

        async with self._client(self.admin_app, host="127.0.0.1") as admin_local:
            r = await admin_local.get("/api/auth/status")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["entryMode"], "full")

        async with self._client(self.public_app, host="203.0.113.42") as pub_ext:
            health = await pub_ext.get("/api/health")
            self.assertEqual(health.status_code, 200)
            status = await pub_ext.get("/api/auth/status")
            self.assertEqual(status.status_code, 200)
            self.assertTrue(status.json()["initialized"])
            self.assertEqual(status.json()["entryMode"], "cdk_only")
        async with self._client(self.public_app, host="203.0.113.42") as pub:
            for method, path, payload in (
                ("GET", "/api/v1/scenes", None),
                ("GET", "/api/v1/redeem-batches", None),
                ("GET", "/api/v1/settings/tela", None),
                ("POST", "/api/auth/setup", {"username": "adm", "displayName": "A", "password": "password1234"}),
                ("POST", "/api/auth/login", {"username": "adm", "password": "password1234"}),
                ("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
                ("POST", "/mcp/packages/ai_image", {"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
            ):
                resp = await pub.request(method, path, json=payload)
                self.assertEqual(resp.status_code, 404, f"{method} {path}: {resp.text}")
                self.assertEqual(resp.json()["code"], "PUBLIC_ENDPOINT_UNAVAILABLE")

            unauth = await pub.get("/api/v1/self/account")
            self.assertEqual(unauth.status_code, 401)
            self.assertEqual(unauth.json()["code"], "AUTH_REQUIRED")

    async def test_public_cdk_login_credits_origin_guard_and_logout(self) -> None:
        batch = await self.services["credit_service"].create_batch(
            CreateRedeemBatchRequest(
                batchId="ext-cdk-batch-1",
                name="外网测试卡",
                faceValue=50,
                count=1,
                packageId="ai_image",
            ),
            actor_id="local-owner",
        )
        raw_code = batch.codes[0]

        async with self._client(self.public_app, host="127.0.0.1", base_url="https://studio.example.com") as pub:
            insp = await pub.post("/api/auth/cdk/inspect", json={"code": raw_code})
            self.assertEqual(insp.status_code, 200, insp.text)
            self.assertTrue(insp.json()["known"])
            self.assertEqual(insp.json()["faceValue"], 50.0)
            self.assertEqual(insp.json()["packageId"], "ai_image")

            login = await pub.post(
                "/api/auth/cdk/login",
                json={"code": raw_code},
                headers={"Origin": "https://studio.example.com"},
            )
            self.assertEqual(login.status_code, 200, login.text)
            self.assertFalse(login.json()["created"])
            self.assertEqual(login.json()["packageId"], "ai_image")
            self.assertTrue(login.json()["userId"].startswith("card:"))
            set_cookie = login.headers.get("set-cookie", "")
            self.assertIn("HttpOnly", set_cookie)
            self.assertIn("Secure", set_cookie)

            acct = await pub.get("/api/v1/self/account")
            self.assertEqual(acct.status_code, 200, acct.text)
            user = acct.json()["user"]
            self.assertEqual(user["role"], "user")
            self.assertTrue(user["displayName"].startswith("卡密 "))
            # Each CDK strictly maps to its single bound service package.
            self.assertEqual(user["packageIds"], ["ai_image"])

            credits_resp = await pub.get("/api/v1/self/credits")
            self.assertEqual(credits_resp.status_code, 200)
            self.assertEqual(credits_resp.json()["available"], 50.0)

            # Cross-origin mutation must be rejected even without fixed trusted_origin.
            bad_logout = await pub.post(
                "/api/v1/self/logout",
                headers={"Origin": "https://evil.example"},
            )
            self.assertEqual(bad_logout.status_code, 403, bad_logout.text)
            self.assertEqual(bad_logout.json()["code"], "INVALID_REQUEST_ORIGIN")

            # Same-origin logout succeeds and revokes session cookie.
            ok_logout = await pub.post(
                "/api/v1/self/logout",
                headers={"Origin": "https://studio.example.com"},
            )
            self.assertEqual(ok_logout.status_code, 200, ok_logout.text)

            after = await pub.get("/api/v1/self/account")
            self.assertEqual(after.status_code, 401)

    async def test_cdk_requires_single_bound_package(self) -> None:
        from pydantic import ValidationError
        from backend.core.errors import ApiError
        from backend.domains.credits.repo import StoredBatch
        from backend.domains.credits.units import hash_redeem_code

        with self.assertRaises(ValidationError):
            CreateRedeemBatchRequest(batchId="no-pkg-batch", name="无服务卡", faceValue=10, count=1)  # type: ignore[call-arg]

        with self.assertRaises(ApiError) as missing_pkg:
            await self.services["credit_service"].create_batch(
                CreateRedeemBatchRequest(
                    batchId="unknown-pkg-batch",
                    name="不存在服务卡",
                    faceValue=10,
                    count=1,
                    packageId="nonexistent_pkg",
                ),
                actor_id="local-owner",
            )
        self.assertEqual(missing_pkg.exception.code, "PACKAGE_NOT_FOUND")

        # Legacy unbound code in storage must be rejected at CDK inspect and login.
        raw_legacy = "LEGACY-UNBND-00001-AAAAA"
        await self.services["credit_service"]._repo.create_batch(
            StoredBatch(
                batch_id="legacy-unbound",
                name="旧版未绑定卡",
                face_value_units=1000,
                code_count=1,
                package_id=None,
                expires_at=None,
                created_by="local-owner",
                created_at="2026-12-01T00:00:00Z",
            ),
            [("legacy-unbound-0001", hash_redeem_code(raw_legacy), raw_legacy)],
        )
        async with self._client(self.public_app, host="198.51.100.8", base_url="https://studio.example.com") as pub:
            r_insp = await pub.post("/api/auth/cdk/inspect", json={"code": raw_legacy})
            self.assertEqual(r_insp.status_code, 409, r_insp.text)
            self.assertEqual(r_insp.json()["code"], "REDEEM_CODE_UNBOUND")
            r_login = await pub.post(
                "/api/auth/cdk/login",
                json={"code": raw_legacy},
                headers={"Origin": "https://studio.example.com"},
            )
            self.assertEqual(r_login.status_code, 409, r_login.text)
            self.assertEqual(r_login.json()["code"], "REDEEM_CODE_UNBOUND")
    async def test_cdk_inspect_rate_limit_blocks_brute_force(self) -> None:
        async with self._client(self.public_app, host="198.51.100.7") as pub:
            statuses: list[int] = []
            for i in range(12):
                r = await pub.post("/api/auth/cdk/inspect", json={"code": f"FAKE-CODE-{i:04d}"})
                statuses.append(r.status_code)
            self.assertIn(429, statuses)
    async def test_voiding_card_revokes_active_session_and_reclaims_balance(self) -> None:
        batch = await self.services["credit_service"].create_batch(
            CreateRedeemBatchRequest(
                batchId="ext-cdk-void-1",
                name="作废失效测试卡",
                faceValue=30,
                count=1,
                packageId="ai_image",
            ),
            actor_id="local-owner",
        )
        raw_code = batch.codes[0]

        async with self._client(self.public_app, host="198.51.100.9", base_url="https://studio.example.com") as pub:
            login = await pub.post(
                "/api/auth/cdk/login",
                json={"code": raw_code},
                headers={"Origin": "https://studio.example.com"},
            )
            self.assertEqual(login.status_code, 200, login.text)
            card_id = login.json()["cardId"]

            acct = await pub.get("/api/v1/self/account")
            self.assertEqual(acct.status_code, 200, acct.text)
            self.assertEqual(acct.json()["user"]["packageIds"], ["ai_image"])

            # Voiding the card reclaims its balance and immediately invalidates active sessions.
            void_res = await self.services["credit_service"].void_code(card_id, reclaim=True, actor_id="local-owner")
            self.assertEqual(void_res.status, "voided")
            self.assertEqual(void_res.reclaimedFaceValue, 30.0)

            after_void = await pub.get("/api/v1/self/account")
            self.assertEqual(after_void.status_code, 401, after_void.text)

            relogin = await pub.post(
                "/api/auth/cdk/login",
                json={"code": raw_code},
                headers={"Origin": "https://studio.example.com"},
            )
            self.assertEqual(relogin.status_code, 404, relogin.text)


if __name__ == "__main__":
    unittest.main()
