"""Tests for native `{assetId, assetVersion}` reference images in run submission."""
from __future__ import annotations

import asyncio
import base64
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
from backend.domains.runs.models import CancelRunRequest, ExecuteRerunRequest, SubmitRunRequest
from backend.domains.runs.service import RunService
from backend.engine.archived_media import media_collection, resolve_media_files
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

    async def test_cross_run_media_url_is_materialized_for_owner_and_admin(self) -> None:
        src_run = await self._submit({"images": [{"assetId": "CHAR_FIXTURE", "assetVersion": 1}]})
        src_inputs = await self._submission(src_run.runId)
        src_item = src_inputs["images"][0]

        # Owner submits a new run referencing the previous run's archived image URL.
        dst_run = await self._submit(
            {"references": [src_item]},
            fields=[{"key": "references", "type": "image_list"}],
        )
        dst_inputs = await self._submission(dst_run.runId)
        resolved = resolve_media_files(
            dst_inputs["references"],
            kind="image",
            run_dir=self.data_dir / "runs" / dst_run.runId,
            max_items=9,
        )
        self.assertEqual(len(resolved), 1)
        self.assertEqual(resolved[0].read_bytes(), self.v1)
        self.assertIn(dst_run.runId, dst_inputs["references"][0]["locator"]["value"])

        # Another non-admin user cannot reference someone else's run media.
        with self.assertRaises(ApiError) as caught:
            await self._submit(
                {"references": [src_item]},
                principal=self.other,
                fields=[{"key": "references", "type": "image_list"}],
            )
        self.assertEqual(caught.exception.code, "OBJECT_NOT_FOUND")

        # Admin can reference any run's archived media.
        admin = Principal(user_id="admin-1", username="admin", role="admin", enabled=True)
        admin_run = await self._submit(
            {"references": [src_item["locator"]["value"]]},
            principal=admin,
            fields=[{"key": "references", "type": "image_list"}],
        )
        admin_inputs = await self._submission(admin_run.runId)
        admin_resolved = resolve_media_files(
            admin_inputs["references"],
            kind="image",
            run_dir=self.data_dir / "runs" / admin_run.runId,
            max_items=9,
        )
        self.assertEqual(len(admin_resolved), 1)
        self.assertEqual(admin_resolved[0].read_bytes(), self.v1)

    async def test_inline_data_url_shapes_are_materialized_and_validated(self) -> None:
        b64_v1 = base64.b64encode(self.v1).decode("ascii")
        b64_v2 = base64.b64encode(self.v2).decode("ascii")
        data_url_v1 = f"data:image/png;base64,{b64_v1}"
        data_url_v2 = f"data:image/png;base64,{b64_v2}"

        run = await self._submit(
            {
                "references": [
                    {"kind": "image", "dataUrl": data_url_v1},
                    {"id": "ref-2", "kind": "image", "locator": {"type": "data_url", "value": data_url_v2}},
                    data_url_v1,
                ]
            },
            fields=[{"key": "references", "type": "image_list"}],
        )
        inputs = await self._submission(run.runId)
        # Base64 payload should be replaced with run-local media locators in stored submission.
        for item in inputs["references"]:
            self.assertNotIn("base64,", str(item))
            self.assertIn(f"/api/v1/runs/{run.runId}/media/inline-", item["locator"]["value"])
        resolved = resolve_media_files(
            inputs["references"],
            kind="image",
            run_dir=self.data_dir / "runs" / run.runId,
            max_items=9,
        )
        self.assertEqual([p.read_bytes() for p in resolved], [self.v1, self.v2, self.v1])

        # Non-image MIME data URL is rejected before run creation.
        runs_before = len(await self._runs())
        with self.assertRaises(ApiError) as bad_mime:
            await self._submit(
                {"references": [{"kind": "image", "dataUrl": "data:text/plain;base64,aGVsbG8="}]},
                fields=[{"key": "references", "type": "image_list"}],
            )
        self.assertEqual(bad_mime.exception.code, "INVALID_IMAGE_DATA_URL")
        self.assertEqual(len(await self._runs()), runs_before)

        # Malformed base64 is rejected before run creation.
        with self.assertRaises(ApiError) as bad_b64:
            await self._submit(
                {"references": [{"kind": "image", "dataUrl": "data:image/png;base64,!!!not-b64!!!"}]},
                fields=[{"key": "references", "type": "image_list"}],
            )
        self.assertEqual(bad_b64.exception.code, "INVALID_IMAGE_DATA_URL")
        self.assertEqual(len(await self._runs()), runs_before)

    async def test_execute_rerun_materializes_source_run_media_into_new_run(self) -> None:
        src_run = await self._submit({"images": [{"assetId": "CHAR_FIXTURE", "assetVersion": 1}]})
        await self.service.cancel_run(
            src_run.runId,
            CancelRunRequest(reason="test rerun"),
            owner_scope=self.user.user_id,
        )
        rerun = await self.service.execute_rerun(
            src_run.runId,
            ExecuteRerunRequest(),
            owner_user_id=self.user.user_id,
            owner_scope=self.user.user_id,
            principal=self.user,
        )
        rerun_inputs = await self._submission(rerun.runId)
        resolved = resolve_media_files(
            rerun_inputs["images"],
            kind="image",
            run_dir=self.data_dir / "runs" / rerun.runId,
            max_items=9,
        )
        self.assertEqual(len(resolved), 1)
        self.assertEqual(resolved[0].read_bytes(), self.v1)
        self.assertIn(rerun.runId, rerun_inputs["images"][0]["locator"]["value"])
    async def test_full_origin_cross_run_and_asset_media_urls_are_materialized(self) -> None:
        src_run = await self._submit({"images": [{"assetId": "CHAR_FIXTURE", "assetVersion": 1}]})
        src_inputs = await self._submission(src_run.runId)
        rel_run_url = src_inputs["images"][0]["locator"]["value"]
        full_run_url = f"http://127.0.0.1:8799{rel_run_url}"

        dst_run = await self._submit(
            {
                "images": [
                    full_run_url,
                    "/api/v1/assets/CHAR_FIXTURE/versions/2/media",
                    "http://127.0.0.1:8799/api/v1/assets/CHAR_FIXTURE/versions/1/media",
                    {"url": "/api/v1/assets/CHAR_FIXTURE/versions/2/media"},
                    {"assetId": "CHAR_FIXTURE", "assetVersion": 1, "previewUrl": "/api/v1/assets/CHAR_FIXTURE/versions/1/media"},
                ]
            }
        )
        dst_inputs = await self._submission(dst_run.runId)
        resolved = resolve_media_files(
            dst_inputs["images"],
            kind="image",
            run_dir=self.data_dir / "runs" / dst_run.runId,
            max_items=9,
        )
        self.assertEqual([p.read_bytes() for p in resolved], [self.v1, self.v2, self.v1, self.v2, self.v1])
        for item in dst_inputs["images"]:
            self.assertIn(dst_run.runId, item["locator"]["value"])

        # Foreign user cannot use full-origin cross-run URL or asset media URL of another user.
        with self.assertRaises(ApiError) as caught_run:
            await self._submit({"images": [full_run_url]}, principal=self.other)
        self.assertEqual(caught_run.exception.code, "OBJECT_NOT_FOUND")

        with self.assertRaises(ApiError) as caught_asset:
            await self._submit({"images": ["/api/v1/assets/CHAR_FIXTURE/versions/1/media"]}, principal=self.other)
        self.assertEqual(caught_asset.exception.code, "OBJECT_NOT_FOUND")

    async def test_mcp_step_reference_images_custom_input_key_is_materialized(self) -> None:
        req = SubmitRunRequest(
            runId=str(uuid4()),
            projectKey="asset-ref-test",
            sceneId="custom_mcp_scene",
            workflow={
                "inputs": [{"key": "custom_refs", "type": "json"}],
                "steps": [
                    {
                        "id": "mcp_gen",
                        "capability": "core.mcp_tool",
                        "inputs": [{"key": "refs", "sourceRef": "input.custom_refs"}],
                        "capabilityConfig": {
                            "connectionId": "magpie",
                            "toolName": "generate_image",
                            "referenceImages": [{"inputKey": "refs", "argument": "reference_images", "mode": "data_url"}],
                        },
                    }
                ],
            },
            inputValues={"custom_refs": ["http://127.0.0.1:8799/api/v1/assets/CHAR_FIXTURE/versions/2/media"]},
        )
        run = await self.service.submit_run(
            req, owner_user_id=self.user.user_id, enforce_user_cap=False, principal=self.user
        )
        inputs = await self._submission(run.runId)
        resolved = resolve_media_files(
            inputs["custom_refs"],
            kind="image",
            run_dir=self.data_dir / "runs" / run.runId,
            max_items=4,
        )
        self.assertEqual([p.read_bytes() for p in resolved], [self.v2])

    async def test_video_and_audio_asset_refs_cross_run_and_data_urls_materialize(self) -> None:
        mp4_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 32
        wav_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80\x3e\x00\x00\x00\x7d\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00"
        await self._upload_image("VID_FIXTURE", mp4_bytes, "clip.mp4", kind="video")
        await self._upload_image("AUD_FIXTURE", wav_bytes, "voice.wav", kind="audio")

        fields = [
            {"key": "video", "type": "video_list"},
            {"key": "audio", "type": "audio_list"},
        ]
        src_run = await self._submit(
            {
                "video": [{"assetId": "VID_FIXTURE", "assetVersion": 1}],
                "audio": [{"assetId": "AUD_FIXTURE", "assetVersion": 1}],
            },
            fields=fields,
        )
        src_inputs = await self._submission(src_run.runId)
        src_dir = self.data_dir / "runs" / src_run.runId
        resolved_vids = resolve_media_files(src_inputs["video"], kind="video", run_dir=src_dir, max_items=2)
        resolved_auds = resolve_media_files(src_inputs["audio"], kind="audio", run_dir=src_dir, max_items=2)
        self.assertEqual([p.read_bytes() for p in resolved_vids], [mp4_bytes])
        self.assertEqual([p.read_bytes() for p in resolved_auds], [wav_bytes])

        # Cross-run URLs, asset media URLs, and inline data URLs all materialize for video/audio.
        src_vid_url = src_inputs["video"][0]["locator"]["value"]
        src_aud_url = src_inputs["audio"][0]["locator"]["value"]
        self_aud_url = src_aud_url.replace("/api/v1/runs/", "/api/v1/self/runs/")
        vid_data_url = "data:video/mp4;base64," + base64.b64encode(mp4_bytes).decode("ascii")
        aud_data_url = "data:audio/wav;base64," + base64.b64encode(wav_bytes).decode("ascii")
        dst_run = await self._submit(
            {
                "video": [
                    f"http://127.0.0.1:8799{src_vid_url}",
                    "/api/v1/self/assets/VID_FIXTURE/versions/1/media",
                    vid_data_url,
                ],
                "audio": [
                    self_aud_url,
                    "http://127.0.0.1:8799/api/v1/assets/AUD_FIXTURE/versions/1/media",
                    aud_data_url,
                ],
            },
            fields=fields,
        )
        dst_inputs = await self._submission(dst_run.runId)
        dst_dir = self.data_dir / "runs" / dst_run.runId
        self.assertEqual(
            [p.read_bytes() for p in resolve_media_files(dst_inputs["video"], kind="video", run_dir=dst_dir, max_items=5)],
            [mp4_bytes, mp4_bytes, mp4_bytes],
        )
        self.assertEqual(
            [p.read_bytes() for p in resolve_media_files(dst_inputs["audio"], kind="audio", run_dir=dst_dir, max_items=5)],
            [wav_bytes, wav_bytes, wav_bytes],
        )

        # Kind mismatch: passing an image asset into a video_list field is rejected.
        with self.assertRaises(ApiError) as caught:
            await self._submit({"video": [{"assetId": "CHAR_FIXTURE", "assetVersion": 1}]}, fields=fields)
        self.assertEqual(caught.exception.code, "INVALID_ASSET_MEDIA")



if __name__ == "__main__":
    unittest.main()
