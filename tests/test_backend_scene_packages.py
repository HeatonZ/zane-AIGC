"""Built-in packages through real Bun, published scenes, queue, executor and owner-scoped assets."""
from __future__ import annotations

import asyncio
from hashlib import sha256
from io import BytesIO
import math
import shutil
import subprocess
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from uuid import UUID, uuid4
from zipfile import ZipFile

from PIL import Image

from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.assets.repo import MemoryAssetRepo
from backend.domains.assets.service import AssetService
from backend.domains.credits.repo import MemoryCreditRepo
from backend.domains.packages.models import StartPackageRunRequest
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import CodePackageService, PackageExecution
from backend.domains.packages.story_video_compose import SubtitleCue, build_story_ass
from backend.domains.runs.service import RunService
from backend.domains.scenes.models import CreateSceneRequest, PublishSceneRequest, UpdateSceneRequest
from backend.domains.scenes.repo import MemorySceneRepo
from backend.domains.scenes.service import SceneService
from backend.engine.archived_media import media_collection
from backend.engine.contracts import ProviderOutcome, ProviderRegistry
from backend.engine.executor import WorkflowExecutor
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler

PACKAGES = Path(__file__).resolve().parents[1] / "scene-packages"


def bindings():
    result = []
    for package_id in ("ai_image", "drama_studio", "story_video"):
        spec = json.loads((PACKAGES / package_id / "package.json").read_text(encoding="utf-8"))["zaneScenePackage"]
        result.extend((package_id, entry) for entry in (spec.get("executors") or [{"key": "default", **spec["executor"]}]))
    return result


class _MediaProvider:
    capability_id = "core.code"
    gpu_mode = "none"
    external_receipt_required = False

    def __init__(self, root):
        self.root = root
        self.calls = []
        self.failure = False
        self.empty = False
        self.ffmpeg = shutil.which("ffmpeg")
        self.ffprobe = shutil.which("ffprobe")

    async def validate_config(self, config):
        pass

    def _make_video(self, ctx, seconds):
        root = self.root / "runs" / str(ctx.run_id) / "outputs" / "media"
        root.mkdir(parents=True, exist_ok=True)
        name = "result.mp4"
        path = root / name
        subprocess.run([self.ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
            f"color=c=blue:s=64x64:r=24:d={seconds}", "-an", "-c:v", "libx264", str(path)],
            check=True, capture_output=True)
        from backend.engine.tela_foundation import write_tela_artifact_meta
        write_tela_artifact_meta(path, {"provider": "core.tela", "audio": "none",
            "checkpoint": "minimax-h3-cpu-fixture.safetensors", "filename": name,
            "sha256": sha256(path.read_bytes()).hexdigest()})
        return name, path

    async def execute(self, ctx):
        self.calls.append(ctx)
        if self.failure:
            return ProviderOutcome(status="failed", error_code="MODEL_FAILED", error_message="model unavailable")
        if self.empty:
            return ProviderOutcome(status="completed", outputs={})
        kind = ctx.config["mediaKind"]
        name = {"image": "result.png", "video": "result.mp4", "audio": "result.mp3"}[kind]
        root = self.root / "runs" / str(ctx.run_id) / "outputs" / "media"
        root.mkdir(parents=True, exist_ok=True)
        if kind == "image":
            Image.new("RGB", (12, 12), (10, 20, 30)).save(root / name)
        else:
            (root / name).write_bytes(b"fake-provider-media")
        return ProviderOutcome(status="completed", outputs={"result": media_collection(kind, [name], ctx.run_id)})


class _CpuH3Provider(_MediaProvider):
    """CPU media fixture behind the real executor, never the live Tela adapter."""
    capability_id = "core.tela"

    async def execute(self, ctx):
        self.calls.append(ctx)
        if ctx.inputs.get("audio") != "none":
            return ProviderOutcome(status="failed", error_code="H3_NATIVE_AUDIO_FORBIDDEN")
        seconds = (5 + math.ceil((math.ceil(max(3, float(ctx.inputs["time"])) * 24) - 5) / 17) * 17) / 24
        name, path = self._make_video(ctx, seconds)
        from backend.engine.tela_foundation import read_tela_artifact_meta
        return ProviderOutcome(status="completed", outputs={"result": media_collection("video",[name],ctx.run_id),
            "meta": read_tela_artifact_meta(path)})


class ScenePackageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="zane_package_test_")
        self.root = Path(self.tmp.name)
        self.credits = MemoryCreditRepo()
        self.repo = MemoryPackageRepo(credit_repo=self.credits)
        self.store = MemoryRunStore(credit_repo=self.credits)
        self.assets = AssetService(MemoryAssetRepo(), blob_root=self.root / "assets", run_store=self.store)
        self.scenes = SceneService(MemorySceneRepo())
        self.provider = _MediaProvider(self.root)
        registry = ProviderRegistry()
        registry.register(self.provider)
        self.video_provider = _CpuH3Provider(self.root)
        registry.register(self.video_provider)
        self.executor = WorkflowExecutor(self.store, registry, ResourceScheduler())
        self.runs = RunService(self.store, executor=self.executor, data_dir=self.root, asset_service=self.assets)
        self.runtime = PackageRuntime(self.scenes, self.runs, self.assets, self.repo, data_dir=self.root)
        self.service = CodePackageService(
            self.repo, packages_root=PACKAGES, scene_runner=self.runtime.run_scene,
            asset_saver=self.runtime.save_asset, export_writer=self.runtime.write_export,
            export_reader=self.runtime.read_export,
        )
        self.user = Principal("user-a", "alice", "user", True, package_ids=("ai_image", "story_video", "drama_studio"))
        self.other = Principal("user-b", "bob", "user", True, package_ids=self.user.package_ids)
        for user in (self.user, self.other):
            await self.credits.apply_delta(user_id=user.user_id, delta_units=10000, kind="adjustment",
                                          ref_type="test", ref_id=user.user_id, idempotency_key=user.user_id,
                                          actor_user_id=None, note="fixture")
        self.pump = asyncio.create_task(self._pump())

    async def asyncTearDown(self):
        self.pump.cancel()
        await asyncio.gather(self.pump, return_exceptions=True)
        self.tmp.cleanup()

    async def _pump(self):
        while True:
            claimed = await self.store.claim_next("default", uuid4(), 30)
            if claimed:
                await self.executor.execute_claimed(claimed)
            else:
                await asyncio.sleep(0.01)

    async def publish(self, package_id, key, *, newer=False):
        entry = next(e for p, e in bindings() if p == package_id and e["key"] == key)
        scene_id = entry["sceneId"]
        kind = "video" if package_id == "drama_studio" and key in ("video", "postproc") else "audio" if key in ("music", "tts") else "json" if key in ("visual_review", "audio_review", "story_review") else "image"
        output_type = "json" if kind == "json" else kind + "_list"
        output_key = "review" if kind == "json" else "result"
        workflow = {
            "inputs": [{"key": k, "type": t} for k, t in [
                ("prompt", "textarea"), ("images", "image_list"), ("reference_images", "image_list"),
                ("shots", "json"), ("content", "textarea"), ("provider", "select"), ("mp", "select"),
                ("ratio", "select"), ("model", "select"), ("time", "number"), ("audio", "select"),
                ("text", "textarea"), ("mode", "text"), ("voice", "text"), ("reference_audio", "audio_list"),
                ("opening_sheet", "image_list"), ("contact_sheet", "image_list"), ("preview_frames", "image_list"),
                ("video", "video_list"), ("brief", "textarea"), ("image_guide", "textarea"),
                ("story", "textarea"), ("title", "text"), ("story_track", "text"),
                ("constraints", "textarea"), ("series_bible", "textarea"), ("symbolic_prop_mode", "text")]],
            "steps": [{"id": "generate", "name": "generate", "kind": "capability",
                       "capabilityId": "core.tela" if package_id == "drama_studio" and key == "video" else "core.code",
                       "capabilityConfig": {"mediaKind": kind, "revisionMarker": key},
                       "inputs": [{"key": k, "sourceRef": f"input.{k}"} for k in
                                  ("prompt", "reference_images", "shots", "content", "provider", "mp",
                                   "ratio", "model", "time", "images", "audio")],
                       "outputs": [{"key": output_key, "type": output_type}]}],
        }
        try:
            row = await self.scenes.create_scene(CreateSceneRequest(sceneId=scene_id, name="fixture", workflow=workflow))
        except ApiError as error:
            if error.status_code != 409:
                raise
            current = await self.scenes._repo.get_scene(scene_id)
            row = await self.scenes.update_scene(scene_id, UpdateSceneRequest(revision=current.revision, workflow=workflow))
        published = False
        cursor = None
        pub_id = f"pub-{scene_id}-v1" if str(entry["versionId"]).strip().lower() == "latest" else entry["versionId"]
        while True:
            page = await self.scenes.list_versions(scene_id, limit=100, cursor=cursor)
            if any(version.publicationId == pub_id for version in page.items):
                published = True
                break
            cursor = page.nextCursor
            if cursor is None:
                break
        if not published:
            await self.scenes.publish_scene(scene_id, PublishSceneRequest(revision=row.revision, publicationId=pub_id), actor_id=None)
        if newer:
            workflow["steps"][0]["capabilityConfig"]["revisionMarker"] = "NEWER-MUST-NOT-RUN"
            row = await self.scenes.update_scene(scene_id, UpdateSceneRequest(revision=row.revision, workflow=workflow))
            await self.scenes.publish_scene(scene_id, PublishSceneRequest(revision=row.revision, publicationId=str(uuid4())), actor_id=None)

    async def run_package(self, package_id, inputs, *, user=None, action=None):
        return await self.service.start_run(package_id, StartPackageRunRequest(inputs=inputs, action=action),
                                            principal=user or self.user, enforce_package_acl=True)

    def output(self, result):
        self.assertEqual(result.status, "completed", result.snapshot)
        value = result.snapshot["result"]
        return value.get("outputs", value)

    async def test_default_discovery_and_missing_host_fail_closed(self):
        service = CodePackageService(MemoryPackageRepo(), packages_root=PACKAGES)
        self.assertEqual([p.packageId for p in (await service.list_admin_packages()).packages],
                         ["ai_image", "drama_studio", "story_video"])
        result = await service.start_run("ai_image", StartPackageRunRequest(inputs={"prompt": "test"}),
                                         principal=None, enforce_package_acl=False)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.snapshot["error"]["code"], "SCENE_HOST_UNAVAILABLE")

    async def test_missing_fixed_versions_fail_closed(self):
        self.assertEqual(len(bindings()), 12)
        for package_id, entry in bindings():
            with self.subTest(package=package_id, key=entry["key"]):
                with self.assertRaises(ApiError) as caught:
                    await self.runtime.run_scene(entry, {"inputValues": {}}, PackageExecution(package_id, "parent", self.user, self.user.user_id))
                self.assertEqual(caught.exception.code, "SCENE_VERSION_NOT_FOUND")
        failed = await self.run_package("ai_image", {"prompt": "missing published version"})
        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.snapshot["error"]["code"], "SCENE_VERSION_NOT_FOUND")
        self.assertEqual(failed.settledCreditsUnits, 0)
        self.assertEqual((await self.credits.get_balance_summary(self.user.user_id))[0], 10000)
        self.assertEqual(self.provider.calls, [])
    async def test_latest_version_id_tracks_newest_published_snapshot(self):
        scene_id = "scene_latest_tracking_test"
        wf1 = {
            "inputs": [{"key": "prompt", "type": "textarea"}],
            "steps": [{"id": "generate", "name": "generate", "kind": "capability", "capabilityId": "core.code",
                       "capabilityConfig": {"mediaKind": "image", "revisionMarker": "v1"},
                       "inputs": [{"key": "prompt", "sourceRef": "input.prompt"}],
                       "outputs": [{"key": "result", "type": "image_list"}]}],
        }
        row = await self.scenes.create_scene(CreateSceneRequest(sceneId=scene_id, name="latest-test", workflow=wf1))
        await self.scenes.publish_scene(scene_id, PublishSceneRequest(revision=row.revision, publicationId="pub-latest-v1"), actor_id=None)
        entry = {"key": "default", "sceneId": scene_id, "versionId": "latest"}
        r1 = await self.runtime.run_scene(entry, {"inputValues": {"prompt": "a"}}, PackageExecution("drama_studio", "parent-1", self.user, self.user.user_id))
        self.assertEqual(r1["status"], "completed")
        self.assertEqual(r1["versionId"], "pub-latest-v1")
        self.assertEqual(self.provider.calls[-1].config["revisionMarker"], "v1")

        wf2 = {
            "inputs": [{"key": "prompt", "type": "textarea"}],
            "steps": [{"id": "generate", "name": "generate", "kind": "capability", "capabilityId": "core.code",
                       "capabilityConfig": {"mediaKind": "image", "revisionMarker": "v2"},
                       "inputs": [{"key": "prompt", "sourceRef": "input.prompt"}],
                       "outputs": [{"key": "result", "type": "image_list"}]}],
        }
        current = await self.scenes._repo.get_scene(scene_id)
        row2 = await self.scenes.update_scene(scene_id, UpdateSceneRequest(revision=current.revision, workflow=wf2))
        await self.scenes.publish_scene(scene_id, PublishSceneRequest(revision=row2.revision, publicationId="pub-latest-v2"), actor_id=None)
        r2 = await self.runtime.run_scene(entry, {"inputValues": {"prompt": "b"}}, PackageExecution("drama_studio", "parent-2", self.user, self.user.user_id))
        self.assertEqual(r2["status"], "completed")
        self.assertEqual(r2["versionId"], "pub-latest-v2")
        self.assertEqual(self.provider.calls[-1].config["revisionMarker"], "v2")

    async def test_ai_image_fixed_publication_archive_and_single_settlement(self):
        await self.publish("ai_image", "default", newer=True)
        result = await self.run_package("ai_image", {"prompt": "cat", "billable": False, "creditCostUnits": 999999})
        output = self.output(result)
        self.assertEqual(len(output["result"]), 1)
        child = await self.runs.get_run(output["sceneRunId"], owner_scope=self.user.user_id)
        self.assertEqual(child.status, "completed")
        self.assertEqual(child.packageRunId, result.packageRunId)
        self.assertEqual(child.sceneVersion, 1)
        self.assertEqual(self.provider.calls[0].config["revisionMarker"], "default")
        sent = self.provider.calls[0].inputs
        self.assertEqual((sent["provider"], sent["mp"], sent["ratio"], sent["model"]),
                         ("auto", "1", "1:1 (Square)", "gpt-image-2.6-sunburst"))
        self.assertEqual(child.maxReservedCreditsUnits, 0)
        self.assertEqual(result.settledCreditsUnits, 5)
        self.assertEqual((await self.credits.get_balance_summary(self.user.user_id))[0], 9995)
        media = await self.runs.read_run_media(child.runId, "result.png", owner_scope=self.user.user_id)
        self.assertTrue(media.raw_body.startswith(b"\x89PNG"))
        with self.assertRaises(ApiError):
            await self.runs.read_run_media(child.runId, "result.png", owner_scope=self.other.user_id)
        for mode in ("failure", "empty"):
            setattr(self.provider, mode, True)
            failed = await self.run_package("ai_image", {"prompt": "must fail"})
            self.assertEqual(failed.status, "failed", failed.snapshot)
            self.assertEqual(failed.settledCreditsUnits, 0 if mode == "failure" else 5)
            setattr(self.provider, mode, False)

    async def test_story_video_compose_subtitles_bgm_and_owner_isolation(self):
        for key in ("image", "music", "tts"):
            await self.publish("story_video", key)

        captured: dict[str, object] = {}

        async def fake_run_process(args, *, cwd, timeout_seconds, cancel_event=None, env=None, stdin_bytes=None):
            exe = Path(args[0]).name.lower()
            if "ffprobe" in exe:
                return 0, b"3.5\n", b""
            captured["cmd"] = list(args)
            ass_path = Path(cwd) / "subtitles.ass"
            if ass_path.is_file():
                captured["ass"] = ass_path.read_text(encoding="utf-8")
            filter_script_path = Path(cwd) / "story_filter.ffscript"
            if filter_script_path.is_file():
                captured["filter_script"] = filter_script_path.read_text(encoding="utf-8")
            Path(args[-1]).write_bytes(b"\x00\x00\x00\x18ftypmp42story-video")
            return 0, b"", b""

        img_buf = BytesIO()
        Image.new("RGB", (16, 16), (40, 80, 120)).save(img_buf, format="PNG")
        uploaded_img = await self.assets.upload_asset(
            raw_bytes=img_buf.getvalue(),
            raw_filename_header="scene1.png",
            asset_id=None,
            name="scene1.png",
            kind="image",
            project="story_video",
            owner_user_id=self.user.user_id,
            expected_revision=None,
            enforce_quota=False,
        )
        uploaded_audio = await self.assets.upload_asset(
            raw_bytes=b"ID3fake-narration-mp3",
            raw_filename_header="voice.mp3",
            asset_id=None,
            name="voice.mp3",
            kind="audio",
            project="story_video",
            owner_user_id=self.user.user_id,
            expected_revision=None,
            enforce_quota=False,
        )

        with mock.patch("backend.domains.packages.runtime.run_process", fake_run_process), \
             mock.patch("backend.domains.packages.story_video_export.run_process", fake_run_process), \
             mock.patch.object(self.runtime, "_ffmpeg_path", return_value="ffmpeg"), \
             mock.patch.object(self.runtime, "_ffprobe_path", return_value="ffprobe"):
            run = await self.run_package("story_video", {
                "story": "雨夜里，老猫推开了阁楼的窗。\n它看见桌上放着一封旧信。",
                "narrative_gate": "off",
                "images": [uploaded_img.reference],
                "voice_audio": [uploaded_audio.reference],
                "bgm_mode": "auto",
            })
            data = self.output(run)
            self.assertIn(run.packageRunId, data["video"])
            self.assertEqual(data["result"], [data["video"]])
            self.assertTrue(data["hasBgm"])
            self.assertEqual(data["subtitle"], {"position": "center", "size": "large", "color": "white_outline"})
            self.assertEqual(data["subtitleCount"], 2)

            ass_text = str(captured.get("ass") or "")
            self.assertIn("Style: Default,Microsoft YaHei,78,", ass_text)
            self.assertIn(",5,65,65,0,1", ass_text)
            filter_text = str(captured.get("filter_script") or "") + " " + " ".join(str(x) for x in captured["cmd"])
            self.assertIn("ass=subtitles.ass", filter_text)
            self.assertIn("amix=inputs=2", filter_text)
            self.assertEqual([str(x) for x in captured["cmd"][-3:-1]], ["-f", "mp4"])

            response = await self.service.read_export(self.user, "story_video", run.packageRunId)
            self.assertEqual(response.media_type, "video/mp4")
            self.assertIn(b"ftypmp42story-video", response.raw_body)

            admin_user = Principal("admin-1", "admin", "admin", True, package_ids=())
            admin_response = await self.service.read_export(admin_user, "story_video", run.packageRunId)
            self.assertEqual(admin_response.media_type, "video/mp4")
            self.assertIn(b"ftypmp42story-video", admin_response.raw_body)

            # Verify /api/v1/assets/<id>/versions/<v>/media previewUrl strings are accepted
            img_preview = f"/api/v1/assets/{uploaded_img.reference['assetId']}/versions/{uploaded_img.reference['assetVersion']}/media"
            aud_preview = f"/api/v1/assets/{uploaded_audio.reference['assetId']}/versions/{uploaded_audio.reference['assetVersion']}/media"
            url_run = await self.run_package("story_video", {
                "story": "素材链接测试。",
                "narrative_gate": "off",
                "images": [img_preview],
                "voice_audio": [aud_preview],
                "bgm_mode": "none",
            })
            self.assertEqual(url_run.status, "completed", url_run.snapshot)

            with self.assertRaises(ApiError):
                await self.service.read_export(self.other, "story_video", run.packageRunId)

            denied = await self.run_package("story_video", {
                "story": "偷用他人素材",
                "narrative_gate": "off",
                "images": [uploaded_img.reference],
                "voice_audio": [uploaded_audio.reference],
                "bgm_mode": "none",
            }, user=self.other)
            self.assertEqual(denied.status, "failed")
            self.assertEqual(denied.snapshot["error"]["code"], "OBJECT_NOT_FOUND")

        # Verify ASS subtitle builder configurability (bottom + xlarge + yellow)
        custom_ass = build_story_ass(
            [SubtitleCue(start=0.0, end=2.0, text="自定义底部超大字幕")],
            width=1080,
            height=1920,
            subtitle_cfg={"position": "bottom", "size": "xlarge", "color": "yellow_outline"},
        )
        self.assertIn("Style: Default,Microsoft YaHei,95,&H0000E5FF,", custom_ass)
        self.assertIn(",2,65,65,307,1", custom_ass)
        self.assertEqual(
            build_story_ass([SubtitleCue(0.0, 1.0, "隐藏")], width=1080, height=1920, subtitle_cfg={"position": "none"}),
            "",
        )
        self.provider.calls.clear()
        await self.publish("drama_studio", "video")

        async def fake_run_process(args, *, cwd, timeout_seconds, cancel_event=None, env=None, stdin_bytes=None):
            if "ffprobe" in Path(args[0]).name.lower() or "-i" not in args or str(args[-1]) == "-":
                return 0, b"", b""
            output = Path(args[-1])
            data = b""
            if "-f" in args and "concat" in args:
                concat = Path(args[args.index("-i") + 1])
                for line in concat.read_text(encoding="utf-8").splitlines():
                    rel = line[len("file '"):-1].replace("'\\''", "'")
                    data += Path(rel).read_bytes()
            else:
                for idx, token in enumerate(args):
                    if token == "-i" and idx + 1 < len(args):
                        p = Path(args[idx + 1])
                        if p.is_file():
                            data += p.read_bytes()
            output.write_bytes(b"\x00\x00\x00\x18ftypmp42" + data)
            return 0, b"", b""
            base = {"series": "短剧", "episode_no": "1", "series_bible": "古代庭院"}
            self.output(await self.run_package("drama_studio", base, action="create_episode"))
            rejected = await self.run_package("drama_studio", {**base, "segment": "1", "shots": [{"prompt": "走进庭院", "seconds": 4}]}, action="run_segment")
            self.assertEqual(rejected.status, "failed")
            self.assertIn("Tela 不支持 shots/storyboard", str(rejected.snapshot["error"]))
            self.assertEqual(self.provider.calls, [])
            self.output(await self.run_package("drama_studio", {**base, "segment": "1", "brief": "走进庭院", "target_seconds": "4"}, action="run_segment"))
            self.assertIn("古代庭院", self.provider.calls[0].inputs["prompt"])
            self.assertEqual(self.provider.calls[0].inputs["time"], 4)
            self.assertFalse(self.provider.calls[0].inputs.get("shots"))
            self.output(await self.run_package("drama_studio", {**base, "segment": "2", "brief": "打开门"}, action="run_segment"))
            self.assertIn("古代庭院", self.provider.calls[-1].inputs["prompt"])
            self.assertEqual(self.provider.calls[-1].inputs["time"], 12)
            state = await self.service.read_self_store(self.user, "drama_studio", "episode-state")
            self.assertEqual(state.value["segments"], ["1", "2"])
            take = state.value["episodes"]["短剧 #1"]["segments"]["1"]["activeTakeId"]
            self.output(await self.run_package("drama_studio", {**base, "segment": "1", "take_id": take}, action="select_take"))
            rebuild = await self.run_package("drama_studio", base, action="rebuild_episode")
            merged = self.output(rebuild)
            self.assertEqual(merged["segments"], ["1", "2"])
            self.assertIn("/export", merged["file"])
            state = await self.service.read_self_store(self.user, "drama_studio", "episode-state")
            self.assertIsNotNone(state.value["mergedAt"])
            response = await self.service.read_export(self.user, "drama_studio", rebuild.packageRunId)
            self.assertEqual(response.media_type, "video/mp4")
            self.assertTrue(response.raw_body.startswith(b"\x00\x00\x00\x18ftypmp42"))
            self.assertEqual(response.raw_body.count(b"fake-provider-media"), 2)
            with self.assertRaises(ApiError):
                await self.service.read_export(self.other, "drama_studio", rebuild.packageRunId)
            self.provider.failure = True
            failed = await self.run_package("drama_studio", {**base, "segment": "3", "brief": "fail"}, action="run_segment")
            self.assertEqual(failed.status, "failed")
            state = await self.service.read_self_store(self.user, "drama_studio", "episode-state")
            self.assertEqual(state.value["episodes"]["短剧 #1"]["segments"]["3"]["status"], "failed")
            with self.assertRaises(ApiError):
                await self.service.read_self_store(self.other, "drama_studio", "episode-state")
    async def test_raw_media_and_child_host_file_access_rejected(self):
        await self.publish("ai_image", "default")
        denied = await self.run_package("ai_image", {"prompt": "cat", "images": ["F:/private.png"]})
        self.assertEqual(denied.status, "failed")
        self.assertEqual(denied.snapshot["error"]["code"], "INVALID_ASSET_REFERENCE")
        entry = next(e for p, e in bindings() if p == "ai_image")
        current = await self.scenes._repo.get_scene(entry["sceneId"])
        workflow = current.draft["workflow"]
        workflow["steps"][0]["capabilityConfig"]["fileAccess"] = {"enabled": True}
        workflow["steps"][0]["capabilityConfig"]["localExport"] = {"enabled": False}
        row = await self.scenes.update_scene(entry["sceneId"], UpdateSceneRequest(revision=current.revision, workflow=workflow))
        allowed_pub = str(uuid4())
        await self.scenes.publish_scene(entry["sceneId"], PublishSceneRequest(revision=row.revision, publicationId=allowed_pub), actor_id=None)
        allowed = await self.runtime.run_scene({**entry, "versionId": allowed_pub}, {"inputValues": {"prompt": "cat"}}, PackageExecution("ai_image", "parent", self.user, self.user.user_id))
        self.assertEqual(allowed["status"], "completed")
        self.assertEqual(len(self.provider.calls), 1)
        workflow["steps"][0]["capabilityConfig"]["localExport"] = {"enabled": True}
        row2 = await self.scenes.update_scene(entry["sceneId"], UpdateSceneRequest(revision=row.revision, workflow=workflow))
        publication = str(uuid4())
        await self.scenes.publish_scene(entry["sceneId"], PublishSceneRequest(revision=row2.revision, publicationId=publication), actor_id=None)
        with self.assertRaises(ApiError) as caught:
            await self.runtime.run_scene({**entry, "versionId": publication}, {"inputValues": {}}, PackageExecution("ai_image", "parent", self.user, self.user.user_id))
        self.assertEqual(caught.exception.code, "PACKAGE_FILE_ACCESS_DENIED")
        self.assertEqual(len(self.provider.calls), 1)
    async def test_self_package_run_outputs_and_legacy_url_rewrite(self):
        await self.publish("ai_image", "default")
        run = await self.run_package("ai_image", {"prompt": "cat"})
        self.assertEqual(run.status, "completed")
        outputs = await self.service.get_self_run_outputs(self.user, run.packageRunId)
        self.assertEqual(len(outputs.items), 1)
        self.assertEqual(len(outputs.items[0].media), 1)
        self.assertTrue(outputs.items[0].media[0].url.startswith("/api/v1/self/runs/"))
        self.assertEqual(outputs.items[0].media[0].kind, "image")
        with self.assertRaises(ApiError) as caught:
            await self.service.get_self_run_outputs(self.other, run.packageRunId)
        self.assertEqual(caught.exception.code, "OBJECT_NOT_FOUND")
        # Legacy admin media URLs and duplicates are rewritten & deduplicated for self portal.
        stored = self.repo._runs[run.packageRunId]
        legacy_url = "/api/v1/runs/50c859f5-faae-417c-9678-68b22788a32a/media/sample.png"
        stored.snapshot["result"] = {"outputs": {"result": [legacy_url, legacy_url]}}
        rewritten = await self.service.get_self_run_outputs(self.user, run.packageRunId)
        self.assertEqual(
            [m.url for m in rewritten.items[0].media],
            ["/api/v1/self/runs/50c859f5-faae-417c-9678-68b22788a32a/media/sample.png"],
        )

    async def test_runtime_outputs_json_nested_media_save_asset_and_archive_media_input(self):
        await self.publish("drama_studio", "video")
        base = {"series": "结构化测试", "episode_no": "1", "series_bible": "赛博天台"}
        self.output(await self.run_package("drama_studio", base, action="create_episode"))
        seg_run = await self.run_package(
            "drama_studio",
            {**base, "segment": "s01", "brief": "雨夜镜头", "target_seconds": "4"},
            action="run_segment",
        )
        seg_out = self.output(seg_run)
        src_run_id = seg_out["sceneRunId"]
        src_video_url = f"/api/v1/self/runs/{src_run_id}/media/result.mp4"
        self.assertNotEqual(seg_out["result"][0],src_video_url)
        self.assertEqual(seg_out["receipt"]["audioReceipt"]["rawAudioStreamCount"],0)
        self.assertEqual(self.video_provider.calls[0].inputs["audio"],"none")

        # 1. _outputs extracts structured JSON and nested batched items[].images
        media_dir = self.runtime._run_root / src_run_id / "outputs" / "media"
        (media_dir / "board-1.png").write_bytes(b"\x89PNG\r\n\x1a\nfake-png-1")
        (media_dir / "board-2.png").write_bytes(b"\x89PNG\r\n\x1a\nfake-png-2")
        fake_detail = await self.runs.get_run(src_run_id, owner_scope=self.user.user_id)
        fake_detail.workflow = {
            "steps": [
                {"id": "prep", "outputs": [{"key": "boards", "type": "json"}]},
                {"id": "gen_final", "outputs": []},
            ]
        }
        fake_detail.outputs = [
            {"key": "prep", "value": {"boards": [{"sheet_index": 1, "summary": "S1"}]}},
            {
                "key": "gen_final",
                "value": {
                    "items": [
                        {"images": {"__zaneRuntime": "media", "mediaKind": "image", "items": [
                            {"kind": "image", "locator": {"type": "url", "value": f"/api/v1/runs/{src_run_id}/media/board-1.png"}}
                        ]}},
                        {"images": {"__zaneRuntime": "media", "mediaKind": "image", "items": [
                            {"kind": "image", "locator": {"type": "url", "value": f"/api/v1/runs/{src_run_id}/media/board-2.png"}}
                        ]}},
                    ]
                },
            },
        ]
        extracted = self.runtime._outputs(fake_detail)
        self.assertTrue(any(o["key"] == "boards" and o["type"] == "json" and o["value"][0]["sheet_index"] == 1 for o in extracted))
        img_out = next(o for o in extracted if o["key"] == "images" and o["type"] == "image_list")
        self.assertEqual(len(img_out["value"]), 2)

        # 2. _resolve_media_input accepts own-package archive video URL and materializes it for target run
        own_exec = PackageExecution("drama_studio", seg_run.packageRunId, self.user, self.user.user_id)
        target_run_id = str(uuid4())
        resolved = await self.runtime._resolve_media_input(
            [src_video_url], key="video", expected_kind="video",
            target_run_id=target_run_id, execution=own_exec,
        )
        self.assertEqual(len(resolved), 1)
        self.assertIn(f"/api/v1/runs/{target_run_id}/media/", resolved[0]["locator"]["value"])
        self.assertTrue((self.runtime._run_root / target_run_id / "outputs" / "media" / resolved[0]["filename"]).is_file())

        # Cross-user archive URL must still be rejected
        other_exec = PackageExecution("drama_studio", seg_run.packageRunId, self.other, self.other.user_id)
        with self.assertRaises(ApiError):
            await self.runtime._resolve_media_input(
                [src_video_url], key="video", expected_kind="video",
                target_run_id=str(uuid4()), execution=other_exec,
            )

        # 3. save_asset allows drama_studio (and still rejects other users)
        await self.publish("drama_studio", "visual_assets")
        va_exec = PackageExecution("drama_studio", seg_run.packageRunId, self.user, self.user.user_id)
        with mock.patch.object(self.runtime, "_source_run", return_value=fake_detail):
            saved = await self.runtime.save_asset(
                {"name": "定妆角色1", "source": {"runId": src_run_id, "outputKey": "images", "mediaIndex": 1}},
                None,
                va_exec,
            )
        self.assertIn("assetId", saved["reference"])
        self.assertEqual(saved["reference"]["assetVersion"], 1)

    async def test_save_asset_prefers_final_step_and_compose_passes_explicit_mp4_muxer(self):
        from backend.domains.packages.story_video_compose import build_story_ffmpeg_args

        # 1. story_video ffmpeg args explicitly pass -f mp4 before .part output
        story_cmd = build_story_ffmpeg_args(
            ffmpeg="ffmpeg",
            image_paths=[self.root / "img1.png"],
            image_durations=[3.0],
            narration_paths=[self.root / "narr1.wav"],
            bgm_path=None,
            bgm_volume=0.18,
            total_duration=3.0,
            width=720,
            height=1280,
            fps=30,
            motion="none",
            transition="none",
            ass_filename=None,
            output_path=self.root / "story.mp4.part",
        )
        self.assertIn("-f", story_cmd)
        f_idx = story_cmd.index("-f")
        self.assertEqual(story_cmd[f_idx + 1], "mp4")

        # 2. save_asset resolves final step's image_list (not intermediate raw step)
        src_run_id = str(uuid4())
        raw_path = self.runtime._run_root / src_run_id / "outputs" / "media" / "raw.png"
        final_path = self.runtime._run_root / src_run_id / "outputs" / "media" / "final.png"
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path.write_bytes(b"\x89PNG\r\n\x1a\nRAW_IMAGE")
        final_path.write_bytes(b"\x89PNG\r\n\x1a\nFINAL_IMAGE")
        raw_url = f"/api/v1/runs/{src_run_id}/media/raw.png"
        final_url = f"/api/v1/runs/{src_run_id}/media/final.png"
        fake_detail = mock.Mock(
            runId=src_run_id,
            status="completed",
            ownerUserId=self.user.user_id,
            packageRunId="pkg-run-final",
            outputs=[
                {"key": "gen_assets__result", "value": {"items": [{"images": {"__zaneRuntime": "media", "mediaKind": "image", "items": [{"kind": "image", "locator": {"type": "url", "value": raw_url}}]}}]}},
                {"key": "gen_assets__final_result", "value": {"items": [{"images": {"__zaneRuntime": "media", "mediaKind": "image", "items": [{"kind": "image", "locator": {"type": "url", "value": final_url}}]}}]}},
            ],
            steps=[],
            workflow={"steps": [{"id": "gen_assets__result", "outputs": []}, {"id": "gen_assets__final_result", "outputs": []}]},
        )
        await self.publish("drama_studio", "visual_assets")
        va_exec = PackageExecution("drama_studio", "pkg-run-final", self.user, self.user.user_id)
        with mock.patch.object(self.runtime, "_source_run", return_value=fake_detail):
            saved = await self.runtime.save_asset(
                {"name": "终态角色", "source": {"runId": src_run_id, "outputKey": "images", "mediaIndex": 0}},
                None,
                va_exec,
            )
        self.assertIn("assetId", saved["reference"])
        uploaded = await self.assets.read_version_image_bytes(
            saved["reference"]["assetId"], saved["reference"]["assetVersion"], principal=self.user
        )
        self.assertIn(b"FINAL_IMAGE", uploaded.content)

        # Explicit media URL in source also resolves directly when approved
        with mock.patch.object(self.runtime, "_source_run", return_value=fake_detail):
            saved_explicit = await self.runtime.save_asset(
                {"name": "指定链接", "source": {"runId": src_run_id, "outputKey": "images", "media": final_url}},
                None,
                va_exec,
            )
        uploaded_explicit = await self.assets.read_version_image_bytes(
            saved_explicit["reference"]["assetId"], saved_explicit["reference"]["assetVersion"], principal=self.user
        )
        self.assertIn(b"FINAL_IMAGE", uploaded_explicit.content)

        # 3. _compose_episode passes -f mp4 before episode.mp4.part
        seg_run_id = str(uuid4())
        seg_mp4 = self.runtime._run_root / seg_run_id / "outputs" / "media" / "clip.mp4"
        seg_mp4.parent.mkdir(parents=True, exist_ok=True)
        seg_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00")
        seg_url = f"/api/v1/runs/{seg_run_id}/media/clip.mp4"
        seg_detail = mock.Mock(
            runId=seg_run_id,
            status="completed",
            ownerUserId=self.user.user_id,
            packageRunId="pkg-run-seg",
            outputs=[{"key": "select_video_output", "value": {"result": {"__zaneRuntime": "media", "mediaKind": "video", "items": [{"kind": "video", "locator": {"type": "url", "value": seg_url}}]}}}],
            steps=[],
            workflow={"steps": [{"id": "select_video_output", "outputs": []}]},
        )
        captured_cmd: list[str] = []

        async def fake_run_process(cmd, **_kwargs):
            captured_cmd.extend(cmd)
            out = Path(cmd[-1])
            out.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00")
            return 0, b"", b""

        fake_pkg_run = mock.Mock(package_id="drama_studio", owner_user_id=self.user.user_id)
        ep_exec = PackageExecution("drama_studio", "pkg-run-assemble", self.user, self.user.user_id)
        with (
            mock.patch.object(self.runtime._packages, "get_package_run", return_value=fake_pkg_run),
            mock.patch.object(self.runs, "get_run", return_value=seg_detail),
            mock.patch.object(self.runtime, "_ffmpeg_path", return_value="ffmpeg"),
            mock.patch("backend.domains.packages.runtime.run_process", side_effect=fake_run_process),
            mock.patch("backend.domains.packages.episode_video_export.run_process", side_effect=fake_run_process),
        ):
            composed = await self.runtime._compose_episode(
                {"kind": "episode-video", "segments": [{"runId": seg_run_id, "files": [seg_url]}]},
                ep_exec,
            )
        self.assertEqual(composed["segments"], 1)
        self.assertTrue(captured_cmd[-1].endswith(".part"))
        self.assertEqual(captured_cmd[-3:-1], ["-f", "mp4"])


    async def test_story_video_tts_speaker_and_auto_bgm_fallback(self):
        await self.publish("story_video", "tts")
        await self.publish("story_video", "image")
        # Intentionally do NOT publish/enable "music" so bgm_mode=auto triggers graceful fallback

        img_buf = BytesIO()
        Image.new("RGB", (16, 16), (20, 40, 80)).save(img_buf, format="PNG")
        uploaded_img = await self.assets.upload_asset(
            raw_bytes=img_buf.getvalue(),
            raw_filename_header="scene1.png",
            asset_id=None,
            name="scene1.png",
            kind="image",
            project="story_video",
            owner_user_id=self.user.user_id,
            expected_revision=None,
            enforce_quota=False,
        )

        async def fake_run_process(args, *, cwd, timeout_seconds, cancel_event=None, env=None, stdin_bytes=None):
            exe = Path(args[0]).name.lower()
            if "ffprobe" in exe:
                return 0, b"2.4\n", b""
            Path(args[-1]).write_bytes(b"\x00\x00\x00\x18ftypmp42fallback-video")
            return 0, b"", b""

        with mock.patch("backend.domains.packages.runtime.run_process", fake_run_process), \
             mock.patch("backend.domains.packages.story_video_export.run_process", fake_run_process), \
             mock.patch.object(self.runtime, "_ffmpeg_path", return_value="ffmpeg"), \
             mock.patch.object(self.runtime, "_ffprobe_path", return_value="ffprobe"):
            run = await self.run_package("story_video", {
                "story": "夜风吹过长街。",
                "narrative_gate": "off",
                "images": [uploaded_img.reference],
                "voice": "dylan",
                "bgm_mode": "auto",
            })

        self.assertEqual(run.status, "completed", run.snapshot)
        data = self.output(run)
        self.assertFalse(data["hasBgm"])
        self.assertTrue(data.get("bgmFallbackReason"))
        self.assertTrue(len(data.get("ttsRunIds") or []) == 1)
        # Verify audio.cpp voice_design receives a Chinese description, not a Qwen voice id
        from uuid import UUID
        tts_run = await self.store.get_run(UUID(data["ttsRunIds"][0]))
        self.assertIsNotNone(tts_run)
        tts_inputs = (tts_run.submission or {}).get("inputValues") or {}
        self.assertEqual(tts_inputs.get("mode"), "voice_design")
        self.assertIsNone(tts_inputs.get("speaker"))
        self.assertIsNone(tts_inputs.get("voice"))
        self.assertIn("普通话男声", tts_inputs.get("instruct") or "")
        self.assertIn("第三人称说书人", tts_inputs.get("instruct") or "")

    async def test_story_video_single_pass_tts_instruct_highres_mp_and_bottom_safe_margin(self):
        from uuid import UUID
        from backend.domains.packages.story_video_compose import SubtitleCue, build_story_ass

        # 1. Bottom subtitle leaves 16% vertical safe zone (307px on 1920h)
        ass_bottom = build_story_ass(
            [SubtitleCue(start=0.0, end=2.0, text="底边安全区测试")],
            width=1080,
            height=1920,
            subtitle_cfg={"position": "bottom", "size": "large", "color": "white_outline"},
        )
        self.assertIn(",2,65,65,307,1", ass_bottom)

        # 2. Multi-sentence story invokes TTS once (full narration + instruct) and image with mp=2
        await self.publish("story_video", "tts")
        await self.publish("story_video", "image")
        await self.publish("story_video", "music")

        async def fake_run_process(args, *, cwd, timeout_seconds, cancel_event=None, env=None, stdin_bytes=None):
            exe = Path(args[0]).name.lower()
            if "ffprobe" in exe:
                return 0, b"6.0\n", b""
            Path(args[-1]).write_bytes(b"\x00\x00\x00\x18ftypmp42single-pass")
            return 0, b"", b""

        with mock.patch("backend.domains.packages.runtime.run_process", fake_run_process), \
             mock.patch("backend.domains.packages.story_video_export.run_process", fake_run_process), \
             mock.patch.object(self.runtime, "_ffmpeg_path", return_value="ffmpeg"), \
             mock.patch.object(self.runtime, "_ffprobe_path", return_value="ffprobe"):
            run = await self.run_package("story_video", {
                "story": "夜风吹过长街。远处的灯火渐渐亮起。",
                "narrative_gate": "off",
                "voice": "dylan",
                "voice_instruct": "像聊天一样娓娓道来，语速偏慢",
                "bgm_mode": "none",
            })

        self.assertEqual(run.status, "completed", run.snapshot)
        data = self.output(run)
        # Single-pass TTS for 2 sentences (1 run, not 2)
        self.assertEqual(len(data.get("ttsRunIds") or []), 1)
        tts_run = await self.store.get_run(UUID(data["ttsRunIds"][0]))
        tts_inputs = (tts_run.submission or {}).get("inputValues") or {}
        self.assertIn("夜风吹过长街", tts_inputs.get("text") or "")
        self.assertIn("远处的灯火渐渐亮起", tts_inputs.get("text") or "")
        self.assertEqual(tts_inputs.get("mode"), "voice_design")
        self.assertIsNone(tts_inputs.get("speaker"))
        self.assertIn("普通话男声", tts_inputs.get("instruct") or "")
        self.assertIn("像聊天一样娓娓道来，语速偏慢", tts_inputs.get("instruct") or "")

        # Default image_mp="1" (auto routing) and unified default style forwarded; shot 2 anchors to shot 1
        self.assertEqual(len(data.get("imageRunIds") or []), 2)
        img_run = await self.store.get_run(UUID(data["imageRunIds"][0]))
        img_inputs = (img_run.submission or {}).get("inputValues") or {}
        self.assertEqual(img_inputs.get("mp"), "1")
        self.assertIn("电影级分镜关键帧", img_inputs.get("prompt") or "")
        self.assertIn("电影级叙事分镜质感", img_inputs.get("prompt") or "")
        self.assertFalse(img_inputs.get("images"))

        img_run_2 = await self.store.get_run(UUID(data["imageRunIds"][1]))
        img_inputs_2 = (img_run_2.submission or {}).get("inputValues") or {}
        self.assertEqual(len(img_inputs_2.get("images") or []), 1)
        self.assertIn("以参考图为绘画媒介与笔触基准", img_inputs_2.get("prompt") or "")
        self.assertIn("光影冷暖与明暗随当前剧情场景自然变化", img_inputs_2.get("prompt") or "")
        self.assertIn("电影级叙事分镜质感", img_inputs_2.get("prompt") or "")

        # Speech rate & cues diagnostics returned
        self.assertEqual(len(data.get("cues") or []), 2)
        sr = data.get("speechRate") or {}
        self.assertGreater(sr.get("totalChars", 0), 10)
        self.assertGreater(sr.get("charsPerSec", 0), 0)

    async def test_story_video_character_reference_locks_all_shots(self):
        from uuid import UUID

        await self.publish("story_video", "tts")
        await self.publish("story_video", "image")
        await self.publish("story_video", "music")

        async def fake_run_process(args, *, cwd, timeout_seconds, cancel_event=None, env=None, stdin_bytes=None):
            exe = Path(args[0]).name.lower()
            if "ffprobe" in exe:
                return 0, b"6.0\n", b""
            Path(args[-1]).write_bytes(b"\x00\x00\x00\x18ftypmp42char-ref")
            return 0, b"", b""

        with mock.patch("backend.domains.packages.runtime.run_process", fake_run_process), \
             mock.patch("backend.domains.packages.story_video_export.run_process", fake_run_process), \
             mock.patch.object(self.runtime, "_ffmpeg_path", return_value="ffmpeg"), \
             mock.patch.object(self.runtime, "_ffprobe_path", return_value="ffprobe"):
            run = await self.run_package("story_video", {
                "story": "这天，她又多摆一副碗筷。她不说话，把筷子摆正。",
                "narrative_gate": "off",
                "character_prompt": "七十岁银发中国老太太，穿深蓝色棉袄，神情慈祥克制",
                "image_style": "温暖写实数字插画，暖黄灯光，画面无文字",
                "bgm_mode": "none",
            })

        self.assertEqual(run.status, "completed", run.snapshot)
        data = self.output(run)
        ref_run_id = data.get("characterReferenceRunId")
        self.assertTrue(ref_run_id)
        self.assertTrue(data.get("characterReferenceImage"))

        ref_run = await self.store.get_run(UUID(ref_run_id))
        ref_inputs = (ref_run.submission or {}).get("inputValues") or {}
        self.assertIn("角色与画风基准参考图", ref_inputs.get("prompt") or "")
        self.assertIn("七十岁银发中国老太太", ref_inputs.get("prompt") or "")
        self.assertIn("温暖写实数字插画", ref_inputs.get("prompt") or "")

        # Every shot receives the generated character reference image and unified style
        self.assertEqual(len(data.get("imageRunIds") or []), 2)
        for shot_run_id in data["imageRunIds"]:
            shot_run = await self.store.get_run(UUID(shot_run_id))
            shot_inputs = (shot_run.submission or {}).get("inputValues") or {}
            self.assertEqual(len(shot_inputs.get("images") or []), 1)
            self.assertIn("以参考图为唯一人物与画风基准", shot_inputs.get("prompt") or "")
            self.assertIn("温暖写实数字插画", shot_inputs.get("prompt") or "")
    def test_derive_package_run_title_formats_drama_studio_actions(self) -> None:
        from backend.domains.packages.service import _derive_package_run_title

        self.assertEqual(
            _derive_package_run_title(
                {"inputs": {"series": "漫剧样例_血色账本", "episode_no": "1", "segment": "s01", "action": "run_segment"}},
                package_id="drama_studio",
                fallback="短剧工坊（全链路）",
            ),
            "漫剧样例_血色账本 第1集 · s01 分段出片",
        )
        self.assertEqual(
            _derive_package_run_title(
                {"inputs": {"series": "漫剧样例_血色账本", "episode_no": "1", "action": "design_short_video"}},
                package_id="drama_studio",
                fallback="短剧工坊（全链路）",
            ),
            "漫剧样例_血色账本 第1集 · 短视频策划",
        )
        self.assertEqual(
            _derive_package_run_title(
                {"title": "drama_studio", "inputs": {"series": "漫剧样例_血色账本", "action": "create_series"}},
                package_id="drama_studio",
                fallback="短剧工坊（全链路）",
            ),
            "漫剧样例_血色账本 · 建剧",
        )
        self.assertEqual(
            _derive_package_run_title(
                {"title": "自定义标题"},
                package_id="drama_studio",
                fallback="短剧工坊（全链路）",
            ),
            "自定义标题",
        )

    def test_detect_storyboard_panel_boxes_supports_3panel_L_and_2x2_and_2panel(self) -> None:
        from PIL import Image, ImageDraw
        from backend.domains.packages.runtime import detect_storyboard_panel_boxes

        # 3-panel L-layout: full vertical divider + right-half horizontal divider
        canvas = Image.new("RGB", (800, 400), (0, 0, 0))
        d = ImageDraw.Draw(canvas)
        d.rectangle([398, 0, 402, 399], fill=(255, 255, 255))
        d.rectangle([403, 198, 799, 202], fill=(255, 255, 255))
        boxes3 = detect_storyboard_panel_boxes(canvas, expected_count=3)
        self.assertEqual(len(boxes3), 3)
        self.assertLessEqual(boxes3[0][2], 396)
        self.assertEqual(boxes3[0][3], 400)
        self.assertGreaterEqual(boxes3[1][0], 405)
        self.assertLessEqual(boxes3[1][3], 196)
        self.assertGreaterEqual(boxes3[2][1], 205)

        # 2x2 4-panel grid
        grid = Image.new("RGB", (800, 400), (0, 0, 0))
        dg = ImageDraw.Draw(grid)
        dg.rectangle([398, 0, 402, 399], fill=(255, 255, 255))
        dg.rectangle([0, 198, 799, 202], fill=(255, 255, 255))
        boxes4 = detect_storyboard_panel_boxes(grid, expected_count=4)
        self.assertEqual(len(boxes4), 4)
        self.assertLessEqual(boxes4[0][2], 396)
        self.assertLessEqual(boxes4[0][3], 196)
        self.assertGreaterEqual(boxes4[3][0], 405)
        self.assertGreaterEqual(boxes4[3][1], 205)

        # 2-panel side-by-side
        two = Image.new("RGB", (800, 400), (0, 0, 0))
        dt = ImageDraw.Draw(two)
        dt.rectangle([398, 0, 402, 399], fill=(255, 255, 255))
        boxes2 = detect_storyboard_panel_boxes(two, expected_count=2)
        self.assertEqual(len(boxes2), 2)
        self.assertLessEqual(boxes2[0][2], 396)
        self.assertGreaterEqual(boxes2[1][0], 405)

    async def test_compose_episode_supports_owner_scoped_video_asset_url_and_blocks_other_user(self) -> None:
        mp4_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00stitched-per-panel"
        uploaded_video = await self.assets.upload_asset(
            raw_bytes=mp4_bytes,
            raw_filename_header="s03-stitched.mp4",
            asset_id=None,
            name="s03-stitched.mp4",
            kind="video",
            project="drama_studio",
            owner_user_id=self.user.user_id,
            expected_revision=None,
            enforce_quota=False,
        )
        asset_url = (
            f"/api/v1/assets/{uploaded_video.reference['assetId']}"
            f"/versions/{uploaded_video.reference['assetVersion']}/media"
        )
        seg_run_id = str(uuid4())
        seg_detail = mock.Mock(
            runId=seg_run_id,
            status="completed",
            ownerUserId=self.user.user_id,
            packageRunId="pkg-run-seg-ffr",
            outputs=[],
            steps=[],
            workflow={"steps": []},
        )
        fake_pkg_run = mock.Mock(package_id="drama_studio", owner_user_id=self.user.user_id)
        ep_exec = PackageExecution("drama_studio", "pkg-run-assemble-ffr", self.user, self.user.user_id)

        async def fake_run_process(cmd, **_kwargs):
            exe = Path(cmd[0]).name.lower()
            if "ffprobe" in exe:
                payload = json.dumps({
                    "format": {"duration": "8.0"},
                    "streams": [{"codec_type": "video", "width": 1024, "height": 608, "r_frame_rate": "24/1"},
                                {"codec_type": "audio"}],
                }).encode("utf-8")
                return 0, payload, b""
            out = Path(cmd[-1])
            if str(out) != "-":
                out.write_bytes(mp4_bytes)
            return 0, b"", b""

        with (
            mock.patch.object(self.runtime._packages, "get_package_run", return_value=fake_pkg_run),
            mock.patch.object(self.runs, "get_run", return_value=seg_detail),
            mock.patch.object(self.runtime, "_ffmpeg_path", return_value="ffmpeg"),
            mock.patch.object(self.runtime, "_ffprobe_path", return_value="ffprobe"),
            mock.patch("backend.domains.packages.runtime.run_process", side_effect=fake_run_process),
            mock.patch("backend.domains.packages.episode_video_export.run_process", side_effect=fake_run_process),
        ):
            # 1. concat_copy without trim
            composed_copy = await self.runtime._compose_episode(
                {"kind": "episode-video", "segments": [{"runId": seg_run_id, "files": [asset_url]}]},
                ep_exec,
            )
            self.assertEqual(composed_copy["mode"], "concat_copy")
            self.assertEqual(composed_copy["segments"], 1)

            # 2. nle_master with trimStart/trimEnd
            composed_nle = await self.runtime._compose_episode(
                {
                    "kind": "episode-video",
                    "segments": [{"runId": seg_run_id, "files": [asset_url], "trimStart": 0.5, "trimEnd": 4.0}],
                    "audioLimiter": False,
                },
                ep_exec,
            )
            self.assertEqual(composed_nle["mode"], "nle_master")
            self.assertEqual(composed_nle["segments"], 1)

            export_dir = self.runtime._export_path(ep_exec.package_run_id, "episode.mp4").parent
            self.assertEqual([p.name for p in export_dir.iterdir() if p.name.startswith(".nle-")], [])

        # 3. Cross-user video asset URL is rejected with 404
        other_seg_detail = mock.Mock(
            runId=seg_run_id,
            status="completed",
            ownerUserId=self.other.user_id,
            packageRunId="pkg-run-seg-other",
            outputs=[],
            steps=[],
            workflow={"steps": []},
        )
        other_pkg_run = mock.Mock(package_id="drama_studio", owner_user_id=self.other.user_id)
        other_exec = PackageExecution("drama_studio", "pkg-run-assemble-other", self.other, self.other.user_id)
        with (
            mock.patch.object(self.runtime._packages, "get_package_run", return_value=other_pkg_run),
            mock.patch.object(self.runs, "get_run", return_value=other_seg_detail),
        ):
            with self.assertRaises(ApiError) as caught:
                await self.runtime._compose_episode(
                    {"kind": "episode-video", "segments": [{"runId": seg_run_id, "files": [asset_url]}]},
                    other_exec,
                )
            self.assertEqual(caught.exception.status_code, 404)

    def test_crop_and_fit_canvas_biases_tall_to_wide_crop_upward(self) -> None:
        from PIL import Image, ImageDraw
        from backend.domains.packages.runtime import _crop_and_fit_canvas

        # Tall portrait (400x800): red head marker near top (y=120..220), blue body below
        tall = Image.new("RGB", (400, 800), (20, 40, 180))
        ImageDraw.Draw(tall).rectangle([150, 120, 250, 220], fill=(240, 30, 30))
        fitted = _crop_and_fit_canvas(tall, 1280, 720)
        self.assertEqual(fitted.size, (1280, 720))
        # Red marker should remain visible in upper portion of the 16:9 crop (offset ~0.22*575=126)
        sample = fitted.getpixel((640, 120))
        self.assertGreater(sample[0], 200)
        self.assertLess(sample[2], 80)

    async def test_compose_episode_supports_10min_limits_and_preserves_60_overlays(self) -> None:
        from backend.domains.packages import episode_video_export, runtime as pkg_runtime

        self.assertGreaterEqual(episode_video_export._COMPOSE_SEGMENT_LIMIT, 400)
        self.assertGreaterEqual(episode_video_export._COMPOSE_OVERLAY_LIMIT, 400)
        self.assertGreaterEqual(episode_video_export._COMPOSE_TIMEOUT_SECONDS, 1200)
        self.assertGreaterEqual(pkg_runtime._EXPORT_LIMIT_BYTES, 2 * 1024 * 1024 * 1024)

        mp4_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64
        uploaded_video = await self.assets.upload_asset(
            raw_bytes=mp4_bytes,
            raw_filename_header="seg-10min.mp4",
            asset_id=None,
            name="seg-10min.mp4",
            kind="video",
            project="drama_studio",
            owner_user_id=self.user.user_id,
            expected_revision=None,
            enforce_quota=False,
        )
        asset_url = (
            f"/api/v1/assets/{uploaded_video.reference['assetId']}"
            f"/versions/{uploaded_video.reference['assetVersion']}/media"
        )
        seg_run_id = str(uuid4())
        seg_detail = mock.Mock(
            runId=seg_run_id,
            status="completed",
            ownerUserId=self.user.user_id,
            packageRunId="pkg-run-seg-10m",
            outputs=[],
            steps=[],
            workflow={"steps": []},
        )
        fake_pkg_run = mock.Mock(package_id="drama_studio", owner_user_id=self.user.user_id)
        ep_exec = PackageExecution("drama_studio", "pkg-run-assemble-10m", self.user, self.user.user_id)
        captured_overlays: list = []

        def fake_build_args(**kwargs):
            captured_overlays.extend(kwargs.get("overlays") or [])
            return (["ffmpeg", "-y", str(kwargs["output_path"])], 600.0)

        async def fake_run_process(cmd, **_kwargs):
            exe = Path(cmd[0]).name.lower()
            if "ffprobe" in exe:
                payload = json.dumps({
                    "format": {"duration": "600.0"},
                    "streams": [{"codec_type": "video", "width": 720, "height": 1280, "r_frame_rate": "24/1"},
                                {"codec_type": "audio"}],
                }).encode("utf-8")
                return 0, payload, b""
            out = Path(cmd[-1])
            if str(out) != "-":
                out.write_bytes(mp4_bytes)
            return 0, b"", b""

        overlays = [
            {"type": "text", "text": f"字幕{i}", "startSec": float(i * 2), "endSec": float(i * 2 + 1.5)}
            for i in range(60)
        ]
        with (
            mock.patch.object(self.runtime._packages, "get_package_run", return_value=fake_pkg_run),
            mock.patch.object(self.runs, "get_run", return_value=seg_detail),
            mock.patch.object(self.runtime, "_ffmpeg_path", return_value="ffmpeg"),
            mock.patch.object(self.runtime, "_ffprobe_path", return_value="ffprobe"),
            mock.patch("backend.domains.packages.episode_video_export.build_episode_ffmpeg_args", side_effect=fake_build_args),
            mock.patch("backend.domains.packages.runtime.run_process", side_effect=fake_run_process),
            mock.patch("backend.domains.packages.episode_video_export.run_process", side_effect=fake_run_process),
        ):
            composed = await self.runtime._compose_episode(
                {"kind": "episode-video", "segments": [{"runId": seg_run_id, "files": [asset_url]}], "overlays": overlays},
                ep_exec,
            )
            self.assertEqual(composed["mode"], "nle_master")
            self.assertEqual(len(captured_overlays), 60)
