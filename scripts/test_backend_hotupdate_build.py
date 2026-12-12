"""Tests for generation build entry and app worker lifecycle."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
import sys

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import create_app
from backend.core.config import BackendSettings
from backend.engine.queue import MemoryRunStore


class _CountingRunStore(MemoryRunStore):
    def __init__(self) -> None:
        super().__init__()
        self.claim_calls = 0

    async def claim_next(self, project_key: str, claim_token: Any, lease_seconds: int):
        self.claim_calls += 1
        return await super().claim_next(project_key, claim_token, lease_seconds)


def _paths(root: Path) -> tuple[Path, Path]:
    source = root / "src"
    source.mkdir(parents=True, exist_ok=True)
    return source, root / "data"


def _generation_settings(settings: BackendSettings, release_id: str) -> BackendSettings:
    copied = settings.model_copy(deep=True)
    copied.release_id = release_id
    return copied


def _context(root: Path, *, run_store: Any | None = None) -> Any:
    from backend.runtime.build import GenerationBuildContext

    source, data = _paths(root)
    settings = BackendSettings(source_root=source, data_dir=data, release_id="host")
    return GenerationBuildContext(
        settings=settings,
        generation_settings=_generation_settings(settings, "gen-b"),
        db=None,
        run_store=run_store if run_store is not None else MemoryRunStore(),
        scheduler=None,
        cancel_registry=None,
        data_dir=data,
        packages_root=root / "packages",
        assets_root=root / "assets",
        bun_executable=None,
        static_proxy=None,
        frontend_ready=False,
        secure_cookies=False,
        trusted_origin=None,
    )


class TestBackendHotupdateBuild(unittest.TestCase):
    def test_build_generation_returns_admin_and_public_apps(self) -> None:
        from backend.runtime.build import build_generation

        with tempfile.TemporaryDirectory() as tmp:
            ctx = _context(Path(tmp))
            with patch("backend.runtime.build.create_app", wraps=create_app) as create_app_spy:
                bundle = build_generation(ctx)
            try:
                self.assertIn("/api/health", [route.path for route in bundle["admin_app"].routes])
                self.assertIn("/api/health", [route.path for route in bundle["public_app"].routes])
                self.assertEqual(create_app_spy.call_count, 2)
                for call in create_app_spy.call_args_list:
                    self.assertIs(call.args[0], ctx.generation_settings)
                    self.assertFalse(call.kwargs["manage_worker_lifecycle"])
                    self.assertIs(
                        call.kwargs["run_service"],
                        bundle["services"]["run_service"],
                    )
                    self.assertIs(
                        call.kwargs["asset_service"],
                        bundle["services"]["asset_service"],
                    )
                self.assertFalse(create_app_spy.call_args_list[0].kwargs["public_user_only"])
                self.assertTrue(create_app_spy.call_args_list[1].kwargs["public_user_only"])
                self.assertIsNone(create_app_spy.call_args_list[1].kwargs["run_executor"])
            finally:
                bundle["close"]()

    def test_public_app_rejects_admin_operation(self) -> None:
        from backend.runtime.build import build_generation

        async def run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                ctx = _context(Path(tmp))
                bundle = build_generation(ctx)
                try:
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=bundle["public_app"]), base_url="http://test"
                    ) as pub:
                        resp = await pub.get("/api/v1/system/runtime-info")
                    self.assertEqual(resp.status_code, 404)
                finally:
                    bundle["close"]()

        asyncio.run(run())

    def test_manage_worker_lifecycle_false_does_not_claim_runs(self) -> None:
        async def run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                source, data = _paths(root)
                settings = BackendSettings(source_root=source, data_dir=data, release_id="host")
                store = _CountingRunStore()

                claim_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

                async def claim_guard(*args: Any, **kwargs: Any) -> None:
                    claim_calls.append((args, kwargs))
                    return None

                with patch.object(store, "claim_next", side_effect=claim_guard):
                    app = create_app(
                        settings,
                        run_service=type("RunServiceStub", (), {"_store": store})(),
                        run_executor=object(),
                        manage_worker_lifecycle=False,
                    )
                    lifespan_entered = asyncio.Event()

                    async def exercise_lifespan() -> None:
                        async with app.router.lifespan_context(app):
                            lifespan_entered.set()
                            await asyncio.sleep(0.01)

                    lifespan_task = asyncio.create_task(exercise_lifespan())
                    await asyncio.wait_for(lifespan_entered.wait(), timeout=1)
                    await lifespan_task
                    self.assertTrue(lifespan_entered.is_set())
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app), base_url="http://test"
                    ) as client:
                        resp = await client.get("/api/health")
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(claim_calls, [])
                    self.assertEqual(store.claim_calls, 0)

        asyncio.run(run())

    def test_generation_settings_release_id_is_overridden(self) -> None:
        from backend.runtime.build import build_generation

        with tempfile.TemporaryDirectory() as tmp:
            ctx = _context(Path(tmp))
            bundle = build_generation(ctx)
            try:
                self.assertEqual(ctx.generation_settings.release_id, "gen-b")
                self.assertEqual(ctx.settings.release_id, "host")
                self.assertIsNot(ctx.generation_settings, ctx.settings)
                self.assertEqual(bundle["admin_app"].state.settings.release_id, "gen-b")
                self.assertEqual(bundle["public_app"].state.settings.release_id, "gen-b")
            finally:
                bundle["close"]()

    def test_generation_run_service_reads_media_from_host_data_dir(self) -> None:
        from uuid import uuid4
        from backend.runtime.build import build_generation

        async def run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                ctx = _context(Path(tmp))
                bundle = build_generation(ctx)
                run_id = uuid4()
                expected = b"provider-generated-media"
                media_dir = ctx.data_dir / "runs" / str(run_id) / "outputs" / "media"
                media_dir.mkdir(parents=True)
                (media_dir / "clip.mp4").write_bytes(expected)
                store = ctx.run_store
                await store.submit_run(
                    run_id=run_id,
                    project_key="default",
                    scene_id="scene",
                    scene_version=None,
                    owner_user_id="user-1",
                    package_run_id=None,
                    resumed_from_run_id=None,
                    rerun_from_run_id=None,
                    step_count=1,
                    max_reserved_credits=0,
                    submission={"inputValues": {}},
                    snapshot={
                        "outputs": [{
                            "key": "generate",
                            "value": {
                                "video": {
                                    "kind": "media",
                                    "__zaneRuntime": "media",
                                    "mediaKind": "video",
                                    "items": [{
                                        "id": "clip.mp4",
                                        "kind": "video",
                                        "locator": {
                                            "type": "url",
                                            "value": f"/api/v1/runs/{run_id}/media/clip.mp4",
                                        },
                                        "filename": "clip.mp4",
                                    }],
                                }
                            },
                        }],
                    },
                )
                try:
                    response = await bundle["services"]["run_service"].read_run_output_media(
                        str(run_id), output_key="video", step_id="generate", owner_scope="user-1"
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(bytes(response.raw_body), expected)
                finally:
                    bundle["close"]()

        asyncio.run(run())

    def test_generation_provider_registry_receives_settings_and_artifact_root(self) -> None:
        from backend.runtime.build import build_generation

        with tempfile.TemporaryDirectory() as tmp:
            ctx = _context(Path(tmp))
            bundle = build_generation(ctx)
            try:
                registry = bundle["executor"]._providers
                for capability in ("core.mcp_tool", "core.tela"):
                    provider = registry.get(capability)
                    self.assertIs(provider._settings, bundle["services"]["settings_service"]._repo)
                    self.assertEqual(provider._artifacts_root, ctx.data_dir / "runs")
            finally:
                bundle["close"]()


if __name__ == "__main__":
    unittest.main()
