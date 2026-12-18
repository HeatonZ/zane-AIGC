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
        # Ensure local owner exists (admin lifespan normally runs this).
        await self.services["auth_service"].ensure_local_owner()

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

    async def test_public_entry_blocks_admin_and_password_login_endpoints(self) -> None:
        async with self._client(self.public_app, host="203.0.113.42") as pub:
            for method, path, payload in (
                ("GET", "/api/v1/scenes", None),
                ("GET", "/api/v1/redeem-batches", None),
                ("GET", "/api/v1/settings/tela", None),
                ("POST", "/api/auth/setup", {"username": "adm", "displayName": "A", "password": "password1234"}),
                ("POST", "/api/auth/login", {"username": "adm", "password": "password1234"}),
            ):
                resp = await pub.request(method, path, json=payload)
                self.assertEqual(resp.status_code, 404, f"{method} {path}: {resp.text}")
                self.assertEqual(resp.json()["code"], "PUBLIC_ENDPOINT_UNAVAILABLE")

            unauth = await pub.get("/api/v1/self/account")
            self.assertEqual(unauth.status_code, 401)
            self.assertEqual(unauth.json()["code"], "AUTH_REQUIRED")

    async def test_public_cdk_login_credits_origin_guard_and_logout(self) -> None:
        batch = await self.services["credit_service"].create_batch(
            CreateRedeemBatchRequest(batchId="ext-cdk-batch-1", name="外网测试卡", faceValue=50, count=1),
            actor_id="local-owner",
        )
        raw_code = batch.codes[0]

        async with self._client(self.public_app, host="127.0.0.1", base_url="https://studio.example.com") as pub:
            insp = await pub.post("/api/auth/cdk/inspect", json={"code": raw_code})
            self.assertEqual(insp.status_code, 200, insp.text)
            self.assertFalse(insp.json()["known"])
            self.assertEqual(insp.json()["faceValue"], 50.0)

            login = await pub.post(
                "/api/auth/cdk/login",
                json={"code": raw_code, "displayName": "外网创作者"},
                headers={"Origin": "https://studio.example.com"},
            )
            self.assertEqual(login.status_code, 200, login.text)
            self.assertTrue(login.json()["created"])
            set_cookie = login.headers.get("set-cookie", "")
            self.assertIn("HttpOnly", set_cookie)
            self.assertIn("Secure", set_cookie)

            acct = await pub.get("/api/v1/self/account")
            self.assertEqual(acct.status_code, 200, acct.text)
            user = acct.json()["user"]
            self.assertEqual(user["role"], "user")
            self.assertEqual(user["displayName"], "外网创作者")
            # Universal CDK card inherits loaded packages from CodePackageService.
            expected_pkgs = self.services["package_service"].loaded_package_ids()
            self.assertEqual(user["packageIds"], expected_pkgs)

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

    async def test_cdk_inspect_rate_limit_blocks_brute_force(self) -> None:
        async with self._client(self.public_app, host="198.51.100.7") as pub:
            statuses: list[int] = []
            for i in range(12):
                r = await pub.post("/api/auth/cdk/inspect", json={"code": f"FAKE-CODE-{i:04d}"})
                statuses.append(r.status_code)
            self.assertIn(429, statuses)


if __name__ == "__main__":
    unittest.main()
