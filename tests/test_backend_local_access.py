"""Tests for single-tenant local/LAN access: fixed identity, ingress IP allowlist, no-login app."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import tempfile
import unittest

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import create_app
from backend.contracts.registry import enforce_access
from backend.core.config import BackendSettings
from backend.core.errors import ApiError
from backend.core.local_access import (
    LOCAL_ONLY_BLOCKED_OP_IDS,
    LOCAL_OWNER_USER_ID,
    is_allowed_ingress_ip,
    local_owner_principal,
)
from backend.core.security import Principal, RequestContext
from backend.domains.auth.repo import MemoryAuthRepo
from backend.domains.auth.service import AuthService
from backend.domains.credits.repo import MemoryCreditRepo
from backend.domains.credits.service import CreditService
from backend.domains.runs.models import SubmitRunRequest
from backend.domains.runs.service import RunService
from backend.engine.queue import MemoryRunStore


class LocalAccessPolicyTests(unittest.TestCase):
    def test_ingress_allows_loopback_private_and_link_local(self) -> None:
        for host in (
            "127.0.0.1",
            "127.255.255.254",
            "::1",
            "::ffff:127.0.0.1",
            "::ffff:192.168.1.2",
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
        for host in (
            "8.8.8.8",
            "1.1.1.1",
            "203.0.113.10",
            "::ffff:8.8.8.8",
            "2001:4860:4860::8888",
            "",
            None,
            "not-an-ip",
        ):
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
        self.app = create_app(
            self.settings,
            manage_db_lifecycle=False,
            auth_service=self.auth,
            local_only=True,
        )

    def _client(self, host: str, app: object | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app or self.app, client=(host, 54321)),
            base_url="http://127.0.0.1:8799",
        )

    async def test_local_only_resolves_fixed_principal_without_db_user_row(self) -> None:
        # Local/LAN workbench needs no database user row or lifespan bootstrap.
        async with self._client("127.0.0.1") as ac:
            r = await ac.get("/api/v1/self/account")
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["user"]["id"], LOCAL_OWNER_USER_ID)
            self.assertEqual(r.json()["user"]["role"], "admin")
    async def test_local_only_blocks_legacy_account_permission_endpoints(self) -> None:
        registry = self.app.state.registry
        for op_id in sorted(LOCAL_ONLY_BLOCKED_OP_IDS):
            op = registry.get_by_id(op_id)
            self.assertIsNotNone(op, op_id)
            assert op is not None
            ctx = RequestContext(
                request_id="t",
                principal=local_owner_principal(),
                local_only=True,
                method=op.method,
                host="127.0.0.1:8799",
            )
            with self.assertRaises(ApiError) as caught:
                await enforce_access(op, ctx)
            self.assertEqual(caught.exception.status_code, 404, op_id)
        async with self._client("127.0.0.1") as ac:
            r = await ac.get("/api/v1/users")
            self.assertEqual(r.status_code, 404, r.text)
            self.assertEqual(r.json()["code"], "OBJECT_NOT_FOUND")

    async def test_local_only_rejects_cross_site_origin_on_mutation(self) -> None:
        registry = self.app.state.registry
        op = next(
            o
            for o in registry.operations
            if o.method == "POST" and o.enforce_cookie_csrf and o.op_id not in LOCAL_ONLY_BLOCKED_OP_IDS
        )
        cross = RequestContext(
            request_id="t",
            principal=local_owner_principal(),
            local_only=True,
            method="POST",
            host="127.0.0.1:8799",
            origin="http://evil.example",
            sec_fetch_site="cross-site",
        )
        with self.assertRaises(ApiError) as caught:
            await enforce_access(op, cross)
        self.assertEqual(caught.exception.code, "INVALID_REQUEST_ORIGIN")
        # Origin without matching host (even without sec-fetch-site) is rejected.
        bad_origin = RequestContext(
            request_id="t",
            principal=local_owner_principal(),
            local_only=True,
            method="POST",
            host="127.0.0.1:8799",
            origin="http://evil.example",
        )
        with self.assertRaises(ApiError) as caught2:
            await enforce_access(op, bad_origin)
        self.assertEqual(caught2.exception.code, "INVALID_REQUEST_ORIGIN")
        same = RequestContext(
            request_id="t",
            principal=local_owner_principal(),
            local_only=True,
            method="POST",
            host="127.0.0.1:8799",
            origin="http://127.0.0.1:8799",
            sec_fetch_site="same-origin",
        )
        await enforce_access(op, same)

    async def test_local_only_rejects_public_source_ip(self) -> None:
        async with self._client("8.8.8.8") as ac:
            r = await ac.get("/api/health")
            self.assertEqual(r.status_code, 403, r.text)
            self.assertEqual(r.json()["code"], "INGRESS_DENIED")

    async def test_create_app_default_enforces_ingress(self) -> None:
        default_app = create_app(self.settings, manage_db_lifecycle=False)
        async with self._client("8.8.8.8", default_app) as ac:
            self.assertEqual((await ac.get("/api/health")).status_code, 403)
        async with self._client("127.0.0.1", default_app) as ac:
            self.assertEqual((await ac.get("/api/health")).status_code, 200)

    async def test_admin_static_proxy_serves_frontend_root_and_admin_paths(self) -> None:
        from types import SimpleNamespace

        async def fake_static(_method: str, path: str) -> object:
            return SimpleNamespace(
                status_code=200,
                headers={"content-type": "text/html; charset=utf-8"},
                body=f"<html>{path}</html>".encode("utf-8"),
            )
        admin_app = create_app(
            self.settings,
            manage_db_lifecycle=False,
            auth_service=self.auth,
            local_only=True,
            public_user_only=False,
            static_proxy=fake_static,
        )
        async with self._client("192.168.31.143", admin_app) as ac:
            r_root = await ac.get("/")
            self.assertEqual(r_root.status_code, 200, r_root.text)
            self.assertIn("<html>/</html>", r_root.text)
            r_admin = await ac.get("/admin")
            self.assertEqual(r_admin.status_code, 200, r_admin.text)
            self.assertIn("<html>/admin</html>", r_admin.text)

    async def test_legacy_mode_still_requires_auth(self) -> None:
        legacy = create_app(
            self.settings,
            manage_db_lifecycle=False,
            auth_service=self.auth,
            local_only=False,
        )
        async with self._client("127.0.0.1", legacy) as ac:
            r = await ac.get("/api/v1/self/account")
            self.assertEqual(r.status_code, 401, r.text)

    def _regular_user(self) -> Principal:
        return Principal(
            user_id="regular-user-1",
            username="regular-user",
            role="user",
            enabled=True,
        )

    async def test_workflow_unit_credits_cannot_be_skipped_with_zero_reserve(self) -> None:
        store = MemoryRunStore(credit_repo=MemoryCreditRepo())
        svc = RunService(store)
        body = SubmitRunRequest(
            workflow={"steps": [{"id": "s1", "unitCredits": 100}]},
            maxReservedCreditsUnits=0,
        )
        user = self._regular_user()
        with self.assertRaises(ApiError) as caught:
            await svc.submit_run(
                body,
                owner_user_id=user.user_id,
                enforce_user_cap=False,
                principal=user,
            )
        self.assertEqual(caught.exception.status_code, 402)
        self.assertEqual(caught.exception.code, "CREDIT_INSUFFICIENT")

    async def test_admin_has_unlimited_credits_on_run_and_self_credits_endpoint(self) -> None:
        store = MemoryRunStore(credit_repo=MemoryCreditRepo())
        svc = RunService(store)
        body = SubmitRunRequest(
            workflow={"steps": [{"id": "s1", "unitCredits": 100}]},
            maxReservedCreditsUnits=0,
        )
        created = await svc.submit_run(
            body,
            owner_user_id=LOCAL_OWNER_USER_ID,
            enforce_user_cap=False,
            principal=local_owner_principal(),
        )
        self.assertEqual(created.status, "queued")
        credit_app = create_app(
            self.settings,
            manage_db_lifecycle=False,
            auth_service=self.auth,
            credit_service=CreditService(MemoryCreditRepo()),
            local_only=True,
        )
        async with self._client("127.0.0.1", credit_app) as ac:
            r = await ac.get("/api/v1/self/credits")
            self.assertEqual(r.status_code, 200, r.text)
            self.assertTrue(r.json().get("unlimited"))

    async def test_for_each_reserve_multiplies_by_item_count(self) -> None:
        user = self._regular_user()
        credit_repo = MemoryCreditRepo()
        await credit_repo.apply_delta(
            user_id=user.user_id,
            delta_units=150,  # enough for one item, not for all three
            kind="adjust",
            ref_type="",
            ref_id="",
            idempotency_key="seed-regular-user",
            actor_user_id=None,
            note="seed",
        )
        store = MemoryRunStore(credit_repo=credit_repo)
        svc = RunService(store)
        body = SubmitRunRequest(
            workflow={
                "steps": [
                    {
                        "id": "loop",
                        "unitCredits": 100,
                        "execution": {"mode": "for_each", "sourceRef": "input.items"},
                    }
                ]
            },
            inputValues={"items": [1, 2, 3]},
            maxReservedCreditsUnits=0,
        )
        with self.assertRaises(ApiError) as caught:
            await svc.submit_run(
                body,
                owner_user_id=user.user_id,
                enforce_user_cap=False,
                principal=user,
            )
        self.assertEqual(caught.exception.status_code, 402)
        self.assertEqual(caught.exception.code, "CREDIT_INSUFFICIENT")

    async def test_for_each_reserve_matches_executor_reference_semantics(self) -> None:
        # Executor resolves input.* as a flat key after strip(); the reserve
        # calculation must use the same semantics or these two forms under-reserve.
        user = self._regular_user()
        for source_ref, inputs in (
            ("input.batch.items", {"batch.items": [1, 2, 3]}),
            ("input.items ", {"items": [1, 2, 3]}),
        ):
            credit_repo = MemoryCreditRepo()
            await credit_repo.apply_delta(
                user_id=user.user_id,
                delta_units=150,
                kind="adjust",
                ref_type="",
                ref_id="",
                idempotency_key=f"seed-{source_ref.strip()}",
                actor_user_id=None,
                note="seed",
            )
            svc = RunService(MemoryRunStore(credit_repo=credit_repo))
            body = SubmitRunRequest(
                workflow={
                    "steps": [
                        {
                            "id": "loop",
                            "unitCredits": 100,
                            "execution": {"mode": "for_each", "sourceRef": source_ref},
                        }
                    ]
                },
                inputValues=dict(inputs),
                maxReservedCreditsUnits=0,
            )
            with self.assertRaises(ApiError) as caught:
                await svc.submit_run(
                    body,
                    owner_user_id=user.user_id,
                    enforce_user_cap=False,
                    principal=user,
                )
            self.assertEqual(caught.exception.status_code, 402, source_ref)
    async def test_priced_for_each_with_step_source_is_rejected(self) -> None:
        svc = RunService(MemoryRunStore(credit_repo=MemoryCreditRepo()))
        body = SubmitRunRequest(
            workflow={
                "steps": [
                    {
                        "id": "loop",
                        "unitCredits": 10,
                        "execution": {"mode": "for_each", "sourceRef": "step.prev.outputs.rows"},
                    }
                ]
            },
            maxReservedCreditsUnits=0,
        )
        with self.assertRaises(ApiError) as caught:
            await svc.submit_run(
                body,
                owner_user_id=LOCAL_OWNER_USER_ID,
                enforce_user_cap=False,
                principal=local_owner_principal(),
            )
        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(caught.exception.code, "INVALID_WORKFLOW")


if __name__ == "__main__":
    unittest.main()
