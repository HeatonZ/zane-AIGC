"""Tests for PackageRuntime asset auto-pinning and save_asset CAS conflict retry."""
from __future__ import annotations

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from backend.core.errors import ApiError
from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import PackageExecution


class PackageAssetResilienceTest(unittest.IsolatedAsyncioTestCase):
    async def test_resolve_media_input_auto_pins_missing_asset_version(self):
        summary = SimpleNamespace(
            assetId="ast-1",
            currentVersion=3,
            archived=False,
            revision=4,
        )
        assets = SimpleNamespace(find_owned_summary=AsyncMock(return_value=summary))
        rt = PackageRuntime(
            SimpleNamespace(),
            SimpleNamespace(),
            assets,
            SimpleNamespace(),
            data_dir=Path("."),
        )
        execution = PackageExecution(
            package_id="drama_studio",
            package_run_id="pkg-1",
            owner_user_id="owner-1",
            principal=SimpleNamespace(user_id="owner-1", role="admin"),
        )
        pinned = await rt._resolve_media_input(
            {"assetId": "ast-1"},
            key="references",
            expected_kind="image",
            target_run_id="run-1",
            execution=execution,
        )
        self.assertEqual(pinned, {"assetId": "ast-1", "assetVersion": 3})
        assets.find_owned_summary.assert_awaited_once_with("ast-1", owner_user_id="owner-1")

        # Explicit invalid version must stay fail-closed (never auto-pinned).
        with self.assertRaises(ApiError) as err_bad:
            await rt._resolve_media_input(
                {"assetId": "ast-1", "assetVersion": 0},
                key="references",
                expected_kind="image",
                target_run_id="run-1",
                execution=execution,
            )
        self.assertEqual(err_bad.exception.code, "INVALID_ASSET_REFERENCE")

        # Archived or missing asset must fail-closed.
        assets.find_owned_summary.return_value = SimpleNamespace(
            assetId="ast-arch", currentVersion=2, archived=True, revision=2
        )
        with self.assertRaises(ApiError) as err_arch:
            await rt._resolve_media_input(
                {"assetId": "ast-arch"},
                key="references",
                expected_kind="image",
                target_run_id="run-1",
                execution=execution,
            )
        self.assertEqual(err_arch.exception.code, "INVALID_ASSET_REFERENCE")

    async def test_save_asset_retries_transient_revision_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "runs" / "r1" / "outputs" / "media" / "shot.png"
            media.parent.mkdir(parents=True)
            media.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
            url = "/api/v1/self/runs/r1/media/shot.png"
            run = SimpleNamespace(
                runId="r1",
                status="completed",
                packageRunId="pkg-1",
                ownerUserId="owner-1",
                workflow={"steps": [{"id": "gen", "outputs": [{"key": "images", "type": "image_list"}]}]},
                outputs=[{"key": "gen", "value": {"images": [url]}}],
            )
            parent = SimpleNamespace(package_id="drama_studio", owner_user_id="owner-1")
            attempts: list[int | None] = []

            async def fake_upload(**kwargs):
                rev = kwargs.get("expected_revision")
                attempts.append(rev)
                if len(attempts) < 3:
                    raise ApiError(409, "ASSET_REVISION_CONFLICT", "conflict")
                return SimpleNamespace(reference={"assetId": "ast-1", "assetVersion": 3})

            find_mock = AsyncMock(
                side_effect=[
                    SimpleNamespace(assetId="ast-1", currentVersion=2, archived=False, revision=2),
                    SimpleNamespace(assetId="ast-1", currentVersion=3, archived=False, revision=3),
                ]
            )
            rt = PackageRuntime(
                SimpleNamespace(),
                SimpleNamespace(get_run=AsyncMock(return_value=run)),
                SimpleNamespace(upload_asset=AsyncMock(side_effect=fake_upload), find_owned_summary=find_mock),
                SimpleNamespace(get_package_run=AsyncMock(return_value=parent)),
                data_dir=root,
            )
            execution = PackageExecution(
                package_id="drama_studio",
                package_run_id="pkg-1",
                owner_user_id="owner-1",
                principal=SimpleNamespace(user_id="owner-1", role="admin"),
            )
            res = await rt.save_asset(
                {"source": {"runId": "r1", "outputKey": "images", "mediaIndex": 0}, "kind": "image", "assetId": "ast-1", "revision": 1},
                None,
                execution,
            )
            self.assertEqual(res["reference"], {"assetId": "ast-1", "assetVersion": 3})
            self.assertEqual(attempts, [1, 2, 3])
            self.assertEqual(find_mock.await_count, 2)


if __name__ == "__main__":
    unittest.main()
