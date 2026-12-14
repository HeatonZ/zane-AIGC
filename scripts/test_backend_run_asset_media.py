"""Tests for native `{assetId, assetVersion}` reference images in run submission."""
from __future__ import annotations

import asyncio
import hashlib
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from uuid import UUID, uuid4

from PIL import Image

from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.assets.repo import MemoryAssetRepo
from backend.domains.assets.service import AssetService
from backend.domains.runs.models import SubmitRunRequest
from backend.domains.runs.service import RunService
from backend.engine.archived_media import media_collection
from backend.engine.contracts import ProviderContext
from backend.engine.providers.core import HttpRequestProvider
from backend.engine.queue import MemoryRunStore


def _png(color: tuple[int, int, int]) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (12, 12), color).save(buf, format="PNG")
    return buf.getvalue()


class _AssetSubmitTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "data"
        self.blob_root = self.root / "assets"
        self.blob_root.mkdir()
        self.repo = MemoryAssetRepo()
        self.assets = AssetService(self.repo, blob_root=self.blob_root)
        self.store = MemoryRunStore()
        self.user = Principal(
            user_id="user-a", username="alice", role="user", enabled=True
        )
        self.other = Principal(
            user_id="user-b", username="bob", role="user", enabled=True
        )
        self.v1 = _png((10, 20, 30))
        self.v2 = _png((200, 100, 50))
        await self._upload_image("CHAR_FIXTURE", self.v1, "char.png")
        await self._upload_image(
            "CHAR_FIXTURE", self.v2, "char.png", expected_revision=1
        )
        self.service = RunService(
            self.store,
            asset_service=self.assets,
            data_dir=self.data_dir,
        )

    async def asyncTearDown(self) -> None:
        self.tmp.cleanup()

    async def _upload_image(
        self,
        asset_id: str,
        content: bytes,
        filename: str,
        *,
        expected_revision: int | None = None,
        kind: str = "image",
        owner: str = "user-a",
    ) -> None:
        await self.assets.upload_asset(
            raw_bytes=content,
            raw_filename_header=filename,
            asset_id=asset_id,
            name=asset_id,
            kind=kind,
            project="tests",
            owner_user_id=owner,
            expected_revision=expected_revision,
            enforce_quota=False,
        )

    def _request(
        self,
        input_values: dict[str, object],
        *,
        run_id: str | None = None,
        fields: list[dict[str, object]] | None = None,
    ) -> SubmitRunRequest:
        return SubmitRunRequest(
            runId=run_id or str(uuid4()),
            projectKey="asset-ref-test",
            sceneId="image_generation",
            workflow={
                "inputs": fields or [{"key": "images", "type": "image_list"}],
                "steps": [],
            },
            inputValues=input_values,
        )

    async def _submit(
        self,
        input_values: dict[str, object],
        *,
        run_id: str | None = None,
        principal: Principal | None = None,
        fields: list[dict[str, object]] | None = None,
        service: RunService | None = None,
    ):
        return await (service or self.service).submit_run(
            self._request(input_values, run_id=run_id, fields=fields),
            owner_user_id=(principal or self.user).user_id,
            enforce_user_cap=False,
            principal=principal or self.user,
        )

    async def _submission(self, run_id: str) -> dict[str, object]:
        row = await self.store.get_run(UUID(run_id))
        assert row is not None
        return dict(row.submission["inputValues"])

    async def _runs(self) -> list[object]:
        return await self.store.list_runs(
            project_key=None, owner_user_id=None, status=None, query=None,
            limit=10, after_created_at=None, after_run_id=None,
        )

    async def test_provider_receives_exact_version_bytes(self) -> None:
        run_id = str(uuid4())
        result = await self._submit(
            {"images": [{"assetId": "CHAR_FIXTURE", "assetVersion": 1}]},
            run_id=run_id,
        )
        inputs = await self._submission(result.runId)
        provider = HttpRequestProvider(artifacts_root=self.data_dir / "runs")
        ctx = ProviderContext(
            run_id=UUID(result.runId),
            step_id="gpt_edit",
            item_key="default",
            inputs=inputs,
            config={"multipartImages": [{"inputKey": "images", "fieldName": "image[]"}]},
            cancel_event=asyncio.Event(),
        )
        files = provider._multipart_files(ctx)
        self.assertEqual(len(files), 1)
        field, (filename, content, mime) = files[0]
        self.assertEqual(field, "image[]")
        self.assertTrue(filename.endswith(".png"))
        self.assertEqual(content, self.v1)
        self.assertEqual(
            hashlib.sha256(content).hexdigest(),
            hashlib.sha256(self.v1).hexdigest(),
        )
        self.assertNotEqual(content, self.v2)

        # The same assetId with version 2 resolves independently to the v2 bytes.
        result2 = await self._submit(
            {"images": [{"assetId": "CHAR_FIXTURE", "assetVersion": 2}]},
        )
        ctx2 = ProviderContext(
            run_id=UUID(result2.runId),
            step_id="gpt_edit",
            item_key="default",
            inputs=await self._submission(result2.runId),
            config={"multipartImages": [{"inputKey": "images", "fieldName": "image[]"}]},
            cancel_event=asyncio.Event(),
        )
        files2 = provider._multipart_files(ctx2)
        self.assertEqual(files2[0][1][1], self.v2)

    async def test_legacy_path_and_url_locators_are_untouched(self) -> None:
        path_run = str(uuid4())
        path_file = self.data_dir / "runs" / path_run / "inputs" / "files" / "legacy.png"
        path_file.parent.mkdir(parents=True, exist_ok=True)
        path_file.write_bytes(self.v1)
        path_value = [{"kind": "image", "locator": {"type": "path", "value": str(path_file)}}]
        path_result = await self._submit({"images": path_value}, run_id=path_run)
        self.assertEqual((await self._submission(path_result.runId))["images"], path_value)

        url_run = str(uuid4())
        url_file = self.data_dir / "runs" / url_run / "outputs" / "media" / "legacy.png"
        url_file.parent.mkdir(parents=True, exist_ok=True)
        url_file.write_bytes(self.v1)
        url_value = media_collection("image", ["legacy.png"], url_run)
        url_result = await self._submit({"images": url_value}, run_id=url_run)
        self.assertEqual((await self._submission(url_result.runId))["images"], url_value)

    async def test_text_only_needs_no_asset_service_or_principal(self) -> None:
        bare = RunService(self.store, data_dir=self.data_dir)
        result = await bare.submit_run(
            self._request({"prompt": "plain text", "images": []}),
            owner_user_id=None,
            enforce_user_cap=False,
        )
        self.assertEqual(
            await self._submission(result.runId), {"prompt": "plain text", "images": []}
        )

    async def test_missing_version_fails_before_run_creation(self) -> None:
        with self.assertRaises(ApiError) as caught:
            await self._submit({"images": [{"assetId": "CHAR_FIXTURE", "assetVersion": 99}]})
        self.assertEqual(caught.exception.code, "OBJECT_NOT_FOUND")
        self.assertEqual(await self._runs(), [])
        self.assertFalse((self.data_dir / "runs").exists())

    async def test_foreign_asset_is_not_readable(self) -> None:
        with self.assertRaises(ApiError) as caught:
            await self._submit(
                {"images": [{"assetId": "CHAR_FIXTURE", "assetVersion": 1}]},
                principal=self.other,
            )
        self.assertEqual(caught.exception.code, "OBJECT_NOT_FOUND")
        self.assertEqual(await self._runs(), [])

    async def test_non_image_asset_is_rejected(self) -> None:
        await self._upload_image(
            "VIDEO_FIXTURE", b"not-an-image", "movie.mp4", kind="video"
        )
        with self.assertRaises(ApiError) as caught:
            await self._submit({"images": [{"assetId": "VIDEO_FIXTURE", "assetVersion": 1}]})
        self.assertEqual(caught.exception.code, "INVALID_ASSET_MEDIA")
        self.assertEqual(await self._runs(), [])

    async def test_unreadable_blob_fails_before_run_creation(self) -> None:
        for blob in (self.blob_root / "CHAR_FIXTURE").iterdir():
            if blob.is_file():
                blob.unlink()
        with self.assertRaises(ApiError) as caught:
            await self._submit({"images": [{"assetId": "CHAR_FIXTURE", "assetVersion": 1}]})
        self.assertEqual(caught.exception.code, "OBJECT_NOT_FOUND")
        self.assertEqual(await self._runs(), [])

    async def test_malformed_reference_is_rejected(self) -> None:
        with self.assertRaises(ApiError) as caught:
            await self._submit({"images": [{"assetId": "CHAR_FIXTURE"}]})
        self.assertEqual(caught.exception.code, "INVALID_ASSET_REFERENCE")
        self.assertEqual(await self._runs(), [])

    async def test_store_failure_cleans_materialized_media(self) -> None:
        original = self.store.submit_run

        async def failing(*args: object, **kwargs: object):
            raise ApiError(500, "STORE_FAILED", "mock store failure")

        self.store.submit_run = failing  # type: ignore[method-assign]
        try:
            with self.assertRaises(ApiError) as caught:
                await self._submit(
                    {"images": [{"assetId": "CHAR_FIXTURE", "assetVersion": 1}]}
                )
        finally:
            self.store.submit_run = original  # type: ignore[method-assign]
        self.assertEqual(caught.exception.code, "STORE_FAILED")
        self.assertFalse((self.data_dir / "runs").exists())

    async def test_duplicate_and_retry_keep_original_submission(self) -> None:
        run_id = str(uuid4())
        first = await self._submit(
            {"images": [{"assetId": "CHAR_FIXTURE", "assetVersion": 1}]},
            run_id=run_id,
        )
        media_dir = self.data_dir / "runs" / run_id / "outputs" / "media"
        before = sorted(p.name for p in media_dir.iterdir() if p.is_file())
        original = await self._submission(run_id)

        with self.assertRaises(ApiError) as caught:
            await self._submit(
                {"images": [{"assetId": "CHAR_FIXTURE", "assetVersion": 2}]},
                run_id=run_id,
            )
        self.assertEqual(caught.exception.code, "RUN_ALREADY_EXISTS")
        self.assertEqual(sorted(p.name for p in media_dir.iterdir() if p.is_file()), before)
        self.assertEqual(await self._submission(run_id), original)
        self.assertEqual(first.status, "queued")


if __name__ == "__main__":
    unittest.main()
