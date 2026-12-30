"""Tests for ZANE_MAX_ACTIVE_RUNS_PER_USER env parsing and PackageRuntime 429 retry."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from backend.core.errors import ApiError
from backend.domains.packages import runtime as pkg_runtime
from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import PackageExecution
from backend.runtime.build import _resolve_max_active_runs_per_user


class UserRunLimitResilienceTest(unittest.IsolatedAsyncioTestCase):
    def test_resolve_max_active_runs_per_user_env(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ZANE_MAX_ACTIVE_RUNS_PER_USER", None)
            self.assertIsNone(_resolve_max_active_runs_per_user())
        for raw, expected in (("0", None), ("-1", None), (" ", None), ("bad", None), ("12", 12)):
            with patch.dict(os.environ, {"ZANE_MAX_ACTIVE_RUNS_PER_USER": raw}, clear=False):
                self.assertEqual(_resolve_max_active_runs_per_user(), expected)

    async def test_package_runtime_retries_on_user_run_limit_reached(self):
        attempts = 0
        seen_run_ids: list[str] = []

        async def fake_submit_run(request, **_kwargs):
            nonlocal attempts
            attempts += 1
            seen_run_ids.append(str(request.runId))
            if attempts < 3:
                raise ApiError(429, "USER_RUN_LIMIT_REACHED", "并发运行数量已达账号上限")
            return SimpleNamespace(
                runId=str(request.runId),
                sceneId="scene-video",
                status="completed",
                workflow={},
                outputs={"ok": True},
                error=None,
                ownerUserId="local-owner",
            )

        fake_runs = SimpleNamespace(
            submit_run=AsyncMock(side_effect=fake_submit_run),
            get_run=AsyncMock(),
        )
        fake_scenes = SimpleNamespace()
        fake_assets = SimpleNamespace()
        fake_repo = SimpleNamespace()
        rt = PackageRuntime(fake_scenes, fake_runs, fake_assets, fake_repo, data_dir=Path("."))
        rt._workflow = AsyncMock(return_value=(1, "pub-1", {"inputs": [], "steps": []}))

        execution = PackageExecution(
            package_id="drama_studio",
            package_run_id="pkg-run-1",
            owner_user_id="local-owner",
            principal=SimpleNamespace(user_id="local-owner", role="admin"),
        )

        with patch.object(pkg_runtime, "_USER_RUN_LIMIT_RETRY_DELAY_SECONDS", 0.01):
            result = await rt.run_scene({"sceneId": "scene-video"}, {"inputValues": {}}, execution)

        self.assertEqual(attempts, 3)
        self.assertEqual(len(set(seen_run_ids)), 1)
        self.assertEqual(result["status"], "completed")

    async def test_package_runtime_stops_retrying_when_cancelled(self):
        cancelled = False

        async def fake_submit_run(_request, **_kwargs):
            nonlocal cancelled
            cancelled = True
            raise ApiError(429, "USER_RUN_LIMIT_REACHED", "并发运行数量已达账号上限")

        fake_runs = SimpleNamespace(submit_run=AsyncMock(side_effect=fake_submit_run))
        rt = PackageRuntime(SimpleNamespace(), fake_runs, SimpleNamespace(), SimpleNamespace(), data_dir=Path("."))
        rt._workflow = AsyncMock(return_value=(1, "pub-1", {"inputs": [], "steps": []}))

        execution = PackageExecution(
            package_id="drama_studio",
            package_run_id="pkg-run-2",
            owner_user_id="local-owner",
            principal=SimpleNamespace(user_id="local-owner", role="admin"),
            is_cancel_requested=lambda: cancelled,
        )

        with patch.object(pkg_runtime, "_USER_RUN_LIMIT_RETRY_DELAY_SECONDS", 0.01):
            with self.assertRaises(ApiError) as ctx:
                await rt.run_scene({"sceneId": "scene-video"}, {"inputValues": {}}, execution)
        self.assertEqual(ctx.exception.code, "RUN_CANCELLED")

    async def test_package_runtime_enforce_user_cap_parity_for_admin_and_owner_grant(self):
        captured: list[bool] = []

        async def fake_submit_run(request, **kwargs):
            captured.append(bool(kwargs.get("enforce_user_cap")))
            return SimpleNamespace(
                runId=str(request.runId),
                sceneId="scene-video",
                status="completed",
                workflow={},
                outputs={"ok": True},
                error=None,
                ownerUserId=kwargs.get("owner_user_id"),
            )

        rt = PackageRuntime(
            SimpleNamespace(),
            SimpleNamespace(submit_run=AsyncMock(side_effect=fake_submit_run), get_run=AsyncMock()),
            SimpleNamespace(),
            SimpleNamespace(),
            data_dir=Path("."),
        )
        rt._workflow = AsyncMock(return_value=(1, "pub-1", {"inputs": [], "steps": []}))

        # 1. Admin without episode_child_admission -> enforce_user_cap=False
        exec_admin = PackageExecution(
            package_id="drama_studio",
            package_run_id="pkg-admin",
            owner_user_id="local-owner",
            principal=SimpleNamespace(user_id="local-owner", role="admin"),
        )
        await rt.run_scene({"sceneId": "scene-video"}, {"inputValues": {}}, exec_admin)

        # 2. Regular user -> enforce_user_cap=True
        exec_user = PackageExecution(
            package_id="drama_studio",
            package_run_id="pkg-user",
            owner_user_id="user-1",
            principal=SimpleNamespace(user_id="user-1", role="user"),
        )
        await rt.run_scene({"sceneId": "scene-video"}, {"inputValues": {}}, exec_user)

        # 3. Admin acting on behalf of owner (grant present) -> enforce_user_cap=True
        fake_grant = SimpleNamespace(verify=AsyncMock(return_value=None))
        exec_grant = PackageExecution(
            package_id="drama_studio",
            package_run_id="pkg-grant",
            owner_user_id="user-2",
            principal=SimpleNamespace(user_id="local-owner", role="admin"),
            episode_child_admission=fake_grant,
        )
        await rt.run_scene({"sceneId": "scene-video"}, {"inputValues": {}}, exec_grant)

        self.assertEqual(captured, [False, True, True])
        fake_grant.verify.assert_awaited_once_with("user-2", "pkg-grant")

    async def test_package_runtime_user_limit_retry_exponential_backoff(self):
        attempts = 0
        sleeps: list[float] = []

        async def fake_submit_run(request, **_kwargs):
            nonlocal attempts
            attempts += 1
            if attempts <= 4:
                raise ApiError(429, "USER_RUN_LIMIT_REACHED", "并发运行数量已达账号上限")
            return SimpleNamespace(
                runId=str(request.runId),
                sceneId="scene-video",
                status="completed",
                workflow={},
                outputs={"ok": True},
                error=None,
                ownerUserId="user-1",
            )

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        rt = PackageRuntime(
            SimpleNamespace(),
            SimpleNamespace(submit_run=AsyncMock(side_effect=fake_submit_run), get_run=AsyncMock()),
            SimpleNamespace(),
            SimpleNamespace(),
            data_dir=Path("."),
        )
        rt._workflow = AsyncMock(return_value=(1, "pub-1", {"inputs": [], "steps": []}))
        execution = PackageExecution(
            package_id="story_video",
            package_run_id="pkg-backoff",
            owner_user_id="user-1",
            principal=SimpleNamespace(user_id="user-1", role="user"),
        )

        with patch.object(pkg_runtime, "_USER_RUN_LIMIT_RETRY_DELAY_SECONDS", 0.01), patch.object(
            pkg_runtime.asyncio, "sleep", side_effect=fake_sleep
        ):
            result = await rt.run_scene({"sceneId": "scene-video"}, {"inputValues": {}}, execution)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(sleeps, [0.01, 0.02, 0.04, 0.08])
        self.assertTrue(all(d <= 15.0 for d in sleeps))


if __name__ == "__main__":
    unittest.main()
