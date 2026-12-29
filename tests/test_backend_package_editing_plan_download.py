from __future__ import annotations

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from backend.app import create_app
from backend.core.config import BackendSettings
from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import CodePackageService


class EditingPlanDownloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.user = Principal("editing-owner", "Owner", "user", True, package_ids=("drama_studio",))
        self.repo = MemoryPackageRepo()
        parent = SimpleNamespace(package_id="drama_studio", owner_user_id=self.user.user_id, status="completed")
        lookup = patch.object(self.repo, "get_package_run", AsyncMock(return_value=parent))
        lookup.start()
        self.addCleanup(lookup.stop)
        self.runtime = PackageRuntime(None, None, None, self.repo, data_dir=self.root)
        self.export_dir = self.root / "package-exports" / "editing-run"
        (self.export_dir / "editing_media").mkdir(parents=True)
        self.video = b"\x00\x00\x00\x18ftypmp42original-episode-bytes"
        self.plan = b'{"schema":"zane.editing_plan/v1","planId":"editing-run"}'
        self.audio = b"RIFF\x10\x00\x00\x00WAVEfmt original-audio-bytes"
        (self.export_dir / "episode.mp4").write_bytes(self.video)
        (self.export_dir / "editing_plan_v1.json").write_bytes(self.plan)
        (self.export_dir / "editing_media" / "audio-01.wav").write_bytes(self.audio)
        (self.export_dir / "private.txt").write_bytes(b"must-not-download")
        (self.export_dir / "editing_media" / "nested").mkdir()
        (self.export_dir / "editing_media" / "nested" / "audio.wav").write_bytes(b"must-not-download")
        self.service = CodePackageService(
            self.repo,
            packages_root=Path(__file__).resolve().parents[1] / "scene-packages",
            export_reader=self.runtime.read_export,
        )

        async def resolve_principal(_request):
            return self.user

        app = create_app(
            BackendSettings(source_root=self.root / "source", data_dir=self.root, release_id="test"),
            auth_resolver=resolve_principal,
            package_service=self.service,
            public_user_only=True,
            is_public_entry=True,
        )
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        )
        self.url = "/api/v1/self/packages/drama_studio/runs/editing-run/export"
        self.invalid_files = (
            "", "private.txt", "episode.mp4", "other.json", "../private.txt",
            "editing_media/../private.txt", "editing_media/../../private.txt",
            "editing_media/nested/audio.wav", "editing_media/..", "editing_media/.hidden",
            "editing_media/audio..wav", "editing_media/audio:stream.wav",
            "editing_media\\audio-01.wav", "editing_media/..\\private.txt",
            "editing_media/%2e%2e/private.txt", "/editing_plan_v1.json", "C:/private.txt",
        )

    async def test_route_file_allowlist_and_legacy_get_bytes(self) -> None:
        original = await self.client.get(self.url)
        self.assertEqual(original.status_code, 200)
        self.assertEqual(original.content, self.video)
        for filename, expected in (("editing_plan_v1.json", self.plan), ("editing_media/audio-01.wav", self.audio)):
            with self.subTest(filename=filename):
                response = await self.client.get(self.url, params={"file": filename})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.content, expected)
        for filename in self.invalid_files:
            with self.subTest(filename=filename):
                response = await self.client.get(self.url, params={"file": filename})
                self.assertEqual(response.status_code, 404, response.text)
        unchanged = await self.client.get(self.url)
        self.assertEqual(unchanged.content, original.content)
        stable_headers = ("accept-ranges", "cache-control", "content-disposition", "content-length",
                          "content-security-policy", "content-type", "etag", "x-content-type-options")
        self.assertEqual(
            {name: unchanged.headers.get(name) for name in stable_headers},
            {name: original.headers.get(name) for name in stable_headers},
        )

    async def test_read_export_allowlist_traversal_and_owner_isolation(self) -> None:
        for filename, expected in (("editing_plan_v1.json", self.plan), ("editing_media/audio-01.wav", self.audio)):
            with self.subTest(filename=filename):
                result = await self.runtime.read_export("drama_studio", "editing-run", self.user, file=filename)
                self.assertEqual(result.raw_body, expected)
        for filename in self.invalid_files:
            with self.subTest(filename=filename):
                with self.assertRaises(ApiError) as caught:
                    await self.runtime.read_export("drama_studio", "editing-run", self.user, file=filename)
                self.assertEqual(caught.exception.status_code, 404)
        other = Principal("other-owner", "Other", "user", True, package_ids=("drama_studio",))
        with self.assertRaises(ApiError) as caught:
            await self.runtime.read_export("drama_studio", "editing-run", other, file="editing_plan_v1.json")
        self.assertEqual(caught.exception.status_code, 404)
        original = await self.runtime.read_export("drama_studio", "editing-run", self.user)
        self.assertEqual(original.raw_body, self.video)
        self.assertEqual(original.media_type, "video/mp4")

    async def test_edit_result_download_is_json_and_owner_scoped_without_opening_job_files(self) -> None:
        receipt = b'{"exportBackend":"concat","outputSha256":"sample"}'
        (self.export_dir / "edit_result.json").write_bytes(receipt)
        response = await self.client.get(self.url, params={"file": "edit_result.json"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.content, receipt)
        self.assertEqual(response.headers["content-type"], "application/json")
        head = await self.client.head(self.url, params={"file": "edit_result.json"})
        self.assertEqual(head.status_code, 200)
        self.assertEqual(head.content, b"")
        self.assertEqual(head.headers["content-length"], str(len(receipt)))
        other = Principal("other-owner", "Other", "user", True, package_ids=("drama_studio",))
        with self.assertRaises(ApiError) as caught:
            await self.runtime.read_export("drama_studio", "editing-run", other, file="edit_result.json")
        self.assertEqual(caught.exception.status_code, 404)
        for filename in ("../edit_result.json", ".concat-job-one/concat/episode.mp4", ".edit_result-one.tmp"):
            denied = await self.client.get(self.url, params={"file": filename})
            self.assertEqual(denied.status_code, 404, denied.text)

    async def test_episode_otio_download_is_json_head_and_owner_scoped(self) -> None:
        otio_bytes = b'{"OTIO_SCHEMA":"Timeline.1","name":"demo"}\n'
        (self.export_dir / "episode.otio").write_bytes(otio_bytes)
        response = await self.client.get(self.url, params={"file": "episode.otio"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.content, otio_bytes)
        self.assertEqual(response.headers["content-type"], "application/json")
        self.assertIn("attachment", response.headers.get("content-disposition", ""))
        head = await self.client.head(self.url, params={"file": "episode.otio"})
        self.assertEqual(head.status_code, 200)
        self.assertEqual(head.content, b"")
        self.assertEqual(head.headers["content-length"], str(len(otio_bytes)))
        other = Principal("other-owner", "Other", "user", True, package_ids=("drama_studio",))
        with self.assertRaises(ApiError) as caught:
            await self.runtime.read_export("drama_studio", "editing-run", other, file="episode.otio")
        self.assertEqual(caught.exception.status_code, 404)
        for filename in ("../episode.otio", "editing_media/../episode.otio", "nested/episode.otio"):
            denied = await self.client.get(self.url, params={"file": filename})
            self.assertEqual(denied.status_code, 404, denied.text)


if __name__ == "__main__":
    unittest.main()
