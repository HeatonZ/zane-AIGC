"""Tests for single-tenant local/LAN access: fixed identity, ingress IP allowlist, no-login app."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import create_app
from backend.core.config import BackendSettings
from backend.core.local_access import (
    LOCAL_OWNER_USER_ID,
    is_allowed_ingress_ip,
    local_owner_principal,
)
from backend.domains.auth.repo import MemoryAuthRepo
from backend.domains.auth.service import AuthService


class LocalAccessPolicyTests(unittest.TestCase):
    def test_ingress_allows_loopback_private_and_link_local(self) -> None:
        for host in (
            "127.0.0.1",
            "127.255.255.254",
            "::1",
            "10.0.0.5",
            "172.16.0.1",
            "172.31.255.254",
            "192.168.1.10",
            "169.254.10.20",
            "fe80::1%eth0",
            "fd00::1234",
        ):
            self.assertTrue(is_allowed_ingress_ip(host), host)

    def test_ingress_denies_public_and_invalid_sources(self) -> None:
        for host in ("8.8.8.8", "1.1.1.1", "203.0.113.10", "2001:4860:4860::8888", "", None, "not-an-ip"):
            self.assertFalse(is_allowed_ingress_ip(host), repr(host))

    def test_local_owner_principal_is_fixed_admin(self) -> None:
        p = local_owner_principal()
        self.assertEqual(p.user_id, LOCAL_OWNER_USER_ID)
        self.assertEqual(p.role, "admin")
        self.assertTrue(p.enabled)


class LocalOnlyAppTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.settings = BackendSettings(data_dir=Path(self._tmp.name), source_root=ROOT)
        self.repo = MemoryAuthRepo()
        self.auth = AuthService(self.repo)
        await self.auth.ensure_local_owner()
        self.app = create_app(
            self.settings,
            manage_db_lifecycle=False,
            auth_service=self.auth,
            local_only=True,
        )

    def _client(self, host: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, client=(host, 54321)),
            base_url="http://127.0.0.1:8799",
        )

    async def test_ensure_local_owner_is_idempotent(self) -> None:
        await self.auth.ensure_local_owner()
        user = await self.repo.get_user_by_id(LOCAL_OWNER_USER_ID)
        self.assertIsNotNone(user)
        assert user is not None
        self.assertEqual(user.role, "admin")
        self.assertTrue(user.enabled)

    async def test_local_only_grants_fixed_identity_without_credentials(self) -> None:
        async with self._client("127.0.0.1") as ac:
            r = await ac.get("/api/v1/self/account")
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["user"]["id"], LOCAL_OWNER_USER_ID)
            # admin-only operation is reachable without login in single-tenant mode
            r_admin = await ac.get("/api/v1/users")
            self.assertEqual(r_admin.status_code, 200, r_admin.text)

    async def test_local_only_rejects_public_source_ip(self) -> None:
        async with self._client("8.8.8.8") as ac:
            r = await ac.get("/api/health")
            self.assertEqual(r.status_code, 403, r.text)
            self.assertEqual(r.json()["code"], "INGRESS_DENIED")

    async def test_default_mode_still_requires_auth(self) -> None:
        legacy = create_app(
            self.settings,
            manage_db_lifecycle=False,
            auth_service=self.auth,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=legacy, client=("127.0.0.1", 54321)),
            base_url="http://127.0.0.1:8799",
        ) as ac:
            r = await ac.get("/api/v1/self/account")
            self.assertEqual(r.status_code, 401, r.text)


if __name__ == "__main__":
    unittest.main()
