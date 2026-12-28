"""Tests verifying /api/v1/self/runtime-release tracks the served frontend release."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import httpx

from backend.app import create_app
from backend.core.config import BackendSettings
from backend.core.security import Principal
from backend.domains.credits.models import CreateRedeemBatchRequest
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler
from backend.runtime.build import GenerationBuildContext, build_apps, build_services

ROOT = Path(__file__).resolve().parent.parent


class RuntimeReleaseEndpointTest(unittest.IsolatedAsyncioTestCase):
    async def test_hot_updated_generation_reports_host_frontend_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            host_settings = BackendSettings(
                source_root=ROOT,
                data_dir=data_dir,
                release_id="boot-22a81bc",
            )
            gen_settings = host_settings.model_copy(update={"release_id": "hot-311c365"})
            context = GenerationBuildContext(
                settings=host_settings,
                generation_settings=gen_settings,
                db=None,
                run_store=MemoryRunStore(),
                scheduler=ResourceScheduler(),
                cancel_registry=None,
                data_dir=data_dir,
                packages_root=ROOT / "scene-packages",
                assets_root=None,
                bun_executable=None,
                static_proxy=None,
                frontend_ready=True,
                secure_cookies=False,
                trusted_origin=None,
            )
            services = build_services(context)
            admin_app, public_app = build_apps(context, services, public_enabled=True)
            assert public_app is not None

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=admin_app), base_url="http://127.0.0.1"
            ) as admin_client:
                rel_resp = await admin_client.get("/api/v1/self/runtime-release")
                self.assertEqual(rel_resp.status_code, 200)
                self.assertEqual(rel_resp.json()["releaseId"], "boot-22a81bc")

                info_resp = await admin_client.get("/api/v1/system/runtime-info")
                self.assertEqual(info_resp.status_code, 200)
                self.assertEqual(info_resp.json()["releaseId"], "hot-311c365")

            # Public listener also uses host frontend release for authenticated users.
            credit_svc = services["credit_service"]
            auth_svc = services["auth_service"]
            created = await credit_svc.create_batch(
                CreateRedeemBatchRequest(
                    batchId="batch-rel-test",
                    name="release-test",
                    faceValue=10,
                    count=1,
                    packageId="drama_studio",
                ),
                actor_id="local-owner",
            )
            _session, token = await auth_svc.cdk_login(created.codes[0])
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=public_app), base_url="http://127.0.0.1"
            ) as public_client:
                pub_resp = await public_client.get(
                    "/api/v1/self/runtime-release",
                    headers={"Authorization": f"Bearer {token}"},
                )
                self.assertEqual(pub_resp.status_code, 200)
                self.assertEqual(pub_resp.json()["releaseId"], "boot-22a81bc")

    async def test_create_app_falls_back_to_settings_release_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            settings = BackendSettings(
                source_root=ROOT,
                data_dir=data_dir,
                release_id="standalone-123",
            )

            async def _principal(_request: object) -> Principal:
                return Principal(user_id="u1", username="admin", role="admin", enabled=True)
            app = create_app(settings, auth_resolver=_principal, local_only=False)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
            ) as client:
                resp = await client.get("/api/v1/self/runtime-release")
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json()["releaseId"], "standalone-123")


if __name__ == "__main__":
    unittest.main()
