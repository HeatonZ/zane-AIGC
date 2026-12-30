"""Tests for P2-3 ComfyUI negative probe cache and failed child run rerunHint."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from backend.core.errors import ApiError
from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import PackageExecution
from backend.domains.settings.repo import MemorySettingsRepo
from backend.domains.settings.system_models import ConnectionSettingsUpdate
from backend.domains.settings.system_service import SystemSettingsService


class ComfyUiNegativeCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_comfyui_workflows_caches_unavailable_and_clears_on_update_or_ttl(self):
        repo = MemorySettingsRepo()
        svc = SystemSettingsService(repo)
        await svc.put_connections(
            ConnectionSettingsUpdate(comfyuiBaseUrl="http://127.0.0.1:18188", projectDirectory="", workflowTimeoutMinutes=30)
        )
        calls = {"n": 0, "fail": True}

        class _FakeAsyncClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def get(self, _url):
                calls["n"] += 1
                if calls["fail"]:
                    raise httpx.ConnectError("connection refused")
                return httpx.Response(200, json=["wf1.json"])

        with patch("backend.domains.settings.system_service.httpx.AsyncClient", _FakeAsyncClient):
            # 1st call hits network and caches unavailability.
            with self.assertRaises(ApiError) as err1:
                await svc.comfyui_workflows()
            self.assertEqual(err1.exception.code, "COMFYUI_UNAVAILABLE")
            self.assertEqual(calls["n"], 1)

            # 2nd call fails fast from cache without touching httpx.
            with self.assertRaises(ApiError) as err2:
                await svc.comfyui_workflows()
            self.assertEqual(err2.exception.code, "COMFYUI_UNAVAILABLE")
            self.assertIn("快速失败", err2.exception.message)
            self.assertEqual(calls["n"], 1)

            # Updating connections clears cache immediately and succeeds once ComfyUI is up.
            calls["fail"] = False
            await svc.put_connections(
                ConnectionSettingsUpdate(comfyuiBaseUrl="http://127.0.0.1:18188", projectDirectory="", workflowTimeoutMinutes=30)
            )
            workflows = await svc.comfyui_workflows()
            self.assertEqual(workflows, [{"filename": "wf1.json", "name": "wf1.json"}])
            self.assertEqual(calls["n"], 2)


class PackageRerunHintTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_child_run_attaches_rerun_hint_only_when_reusable_steps_exist(self):
        execution = PackageExecution(
            package_id="drama_studio",
            package_run_id="pkg-1",
            owner_user_id="owner-1",
            principal=SimpleNamespace(user_id="owner-1", role="admin"),
        )

        # Case 1: failed after a completed upstream step -> rerunHint present.
        run_partial = SimpleNamespace(
            runId="child-partial",
            sceneId="scene-video",
            status="failed",
            error="boom",
            snapshot={},
            workflow={},
            outputs=[],
            steps=[
                {"stepId": "h3_rewrite", "status": "completed"},
                {"stepId": "tela_reference_video", "status": "failed"},
            ],
        )
        rt = PackageRuntime(
            SimpleNamespace(),
            SimpleNamespace(submit_run=AsyncMock(return_value=run_partial), get_run=AsyncMock(return_value=run_partial)),
            SimpleNamespace(),
            SimpleNamespace(),
            data_dir=Path("."),
        )
        rt._workflow = AsyncMock(return_value=(1, "pub-1", {"inputs": [], "steps": []}))
        res = await rt.run_scene({"sceneId": "scene-video"}, {"inputValues": {}}, execution)
        self.assertEqual(res.get("rerunHint"), {
            "runId": "child-partial",
            "targetStepIds": ["tela_reference_video"],
            "reusableStepCount": 1,
            "action": "plan_run_rerun",
        })

        # Case 2: failed on very first step (0 completed) -> no rerunHint.
        run_first = SimpleNamespace(
            runId="child-first",
            sceneId="scene-video",
            status="failed",
            error="boom",
            snapshot={},
            workflow={},
            outputs=[],
            steps=[{"stepId": "h3_rewrite", "status": "failed"}],
        )
        rt._runs.submit_run.return_value = run_first
        res2 = await rt.run_scene({"sceneId": "scene-video"}, {"inputValues": {}}, execution)
        self.assertNotIn("rerunHint", res2)

        # Case 3: completed run -> no rerunHint.
        run_ok = SimpleNamespace(
            runId="child-ok",
            sceneId="scene-video",
            status="completed",
            error=None,
            snapshot={},
            workflow={},
            outputs=[],
            steps=[{"stepId": "h3_rewrite", "status": "completed"}],
        )
        rt._runs.submit_run.return_value = run_ok
        res3 = await rt.run_scene({"sceneId": "scene-video"}, {"inputValues": {}}, execution)
        self.assertNotIn("rerunHint", res3)


if __name__ == "__main__":
    unittest.main()
