from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock
from urllib.parse import urlencode

from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.packages.editing_plan import canonical_json_bytes, editing_plan_sha256
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import PackageExecution


class EditingPlanRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.principal = Principal("editing-owner", "Owner", "user", True, package_ids=("drama_studio",))
        self.execution = PackageExecution("drama_studio", "editing-plan-run", self.principal, self.principal.user_id)
        self.repo = MemoryPackageRepo()
        parent = SimpleNamespace(package_id="drama_studio", owner_user_id=self.principal.user_id, status="completed")
        lookup = mock.patch.object(self.repo, "get_package_run", mock.AsyncMock(return_value=parent))
        lookup.start()
        self.addCleanup(lookup.stop)
        self.runtime = PackageRuntime(None, SimpleNamespace(get_run=mock.AsyncMock()), None, self.repo, data_dir=self.root)
        self.child_run_id = "child-run-editing-plan"
        self.source_dir = self.root / "runs" / self.child_run_id / "outputs" / "media"
        self.source_dir.mkdir(parents=True)
        self.source_one = self.source_dir / "source one.mp4"
        self.source_two = self.source_dir / "source-two.mp4"
        self.source_one_bytes = b"\x00\x00\x00\x18ftypmp42source-one-bytes"
        self.source_two_bytes = b"\x00\x00\x00\x18ftypmp42source-two-bytes"
        self.source_one.write_bytes(self.source_one_bytes)
        self.source_two.write_bytes(self.source_two_bytes)
        self.source_urls = [
            f"/api/v1/runs/{self.child_run_id}/media/{quote_name(self.source_one.name)}",
            f"/api/v1/runs/{self.child_run_id}/media/{quote_name(self.source_two.name)}",
        ]
        self.segment = {
            "runId": self.child_run_id,
            "files": self.source_urls,
        }
        self.child = SimpleNamespace(
            runId=self.child_run_id,
            status="completed",
            ownerUserId=self.principal.user_id,
            packageRunId="child-package-run",
            outputs=[{
                "key": "result",
                "value": {"result": {"__zaneRuntime": "media", "mediaKind": "video", "items": [
                    {"kind": "video", "locator": {"type": "url", "value": url}} for url in self.source_urls
                ]}},
            }],
            workflow={"steps": [{"id": "result", "outputs": []}]},
            steps=[],
        )
        self.runtime._runs.get_run = mock.AsyncMock(return_value=self.child)
        self.probe_sizes = {
            "source one.mp4": (720, 1280, "24/1", 4.0),
            "source-two.mp4": (720, 1280, "24/1", 4.0),
        }

        async def probe(path: Path) -> dict:
            width, height, rate, duration = self.probe_sizes.get(
                Path(path).name, (720, 1280, "24/1", 4.0)
            )
            return {
                "format": {"duration": str(duration)},
                "streams": [
                    {"index": 0, "codec_type": "video", "width": width, "height": height,
                     "avg_frame_rate": rate, "r_frame_rate": rate},
                    {"index": 1, "codec_type": "audio", "codec_name": "aac"},
                ],
            }

        self.probe = mock.AsyncMock(side_effect=probe)
        self.probe_patch = mock.patch.object(self.runtime, "_probe_media_info", self.probe)
        self.probe_patch.start()
        self.addCleanup(self.probe_patch.stop)
        self.ffmpeg_patch = mock.patch.object(self.runtime, "_ffmpeg_path", mock.AsyncMock(return_value="ffmpeg"))
        self.ffmpeg_patch.start()
        self.addCleanup(self.ffmpeg_patch.stop)
        self.ffprobe_patch = mock.patch.object(self.runtime, "_ffprobe_path", mock.AsyncMock(return_value="ffprobe"))
        self.ffprobe_patch.start()
        self.addCleanup(self.ffprobe_patch.stop)
        self.process_patch = mock.patch(
            "backend.domains.packages.episode_video_export.run_process",
            side_effect=self._fake_run_process,
        )
        self.process_patch.start()
        self.addCleanup(self.process_patch.stop)
        self.export_dir = self.runtime._export_path(self.execution.package_run_id, "episode.mp4").parent

    async def _fake_run_process(self, cmd, **_kwargs):
        executable = Path(cmd[0]).name.lower()
        if "ffprobe" in executable:
            path = Path(cmd[-1])
            width, height, rate, duration = self.probe_sizes.get(path.name, (720, 1280, "24/1", 4.0))
            return 0, json.dumps({
                "format": {"duration": str(duration)},
                "streams": [
                    {"index": 0, "codec_type": "video", "width": width, "height": height,
                     "avg_frame_rate": rate, "r_frame_rate": rate},
                    {"index": 1, "codec_type": "audio", "codec_name": "aac"},
                ],
            }).encode(), b""
        output = Path(cmd[-1])
        if str(output) != "-":
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"\x00\x00\x00\x18ftypmp42composed-output")
        return 0, b"", b""

    async def _compose(
        self, *, emit: bool, nle: bool = False, overlays: list[dict] | None = None,
        trim: tuple[float, float] | None = None,
    ) -> dict:
        plan = {
            "kind": "episode-video",
            "title": "编辑计划测试",
            "segments": [dict(self.segment)],
            "keepOriginalAudio": True,
            "audioLimiter": False,
        }
        if nle:
            plan["segments"][0].update(trimStart=0.5, trimEnd=2.0, jCutSec=0.2)
        if trim is not None:
            plan["segments"][0].update(trimStart=trim[0], trimEnd=trim[1])
        if overlays is not None:
            plan["overlays"] = overlays
        if emit:
            plan["emitEditingPlan"] = True
        return await self.runtime._compose_episode(plan, self.execution)

    async def test_emit_false_keeps_legacy_result_and_creates_no_plan(self) -> None:
        result = await self._compose(emit=False)
        self.assertEqual(result["mode"], "concat_copy")
        self.assertNotIn("editingPlan", result)
        self.assertFalse((self.export_dir / "editing_plan_v1.json").exists())
        self.assertFalse((self.export_dir / "editing_media").exists())

    async def test_emit_true_concat_copy_writes_valid_plan_and_persistent_media(self) -> None:
        result = await self._compose(emit=True)
        self.assertEqual(result["mode"], "concat_copy")
        receipt = result["editingPlan"]
        self.assertEqual(receipt["schema"], "zane.editing_plan/v1")
        self.assertEqual(
            receipt["url"],
            "/api/v1/self/packages/drama_studio/runs/editing-plan-run/export?"
            + urlencode({"file": "editing_plan_v1.json"}),
        )
        plan_path = self.export_dir / "editing_plan_v1.json"
        self.assertTrue(plan_path.is_file())
        raw = plan_path.read_bytes()
        plan = json.loads(raw)
        self.assertEqual(raw, canonical_json_bytes(plan))
        self.assertEqual(receipt["sha256"], editing_plan_sha256(plan))
        self.assertEqual(plan["schema"], "zane.editing_plan/v1")
        self.assertEqual(plan["origin"], {"package": "drama_studio", "runId": "editing-plan-run"})
        self.assertEqual(plan["project"]["dir"], str(self.export_dir.resolve()))
        self.assertEqual(plan["project"]["canvas"], {
            "width": 720, "height": 1280, "rateNum": 24, "rateDen": 1, "colorSpace": "sdr",
        })
        self.assertEqual([clip["start"] for clip in plan["clips"]], [0.0, 4.0])
        self.assertEqual([(clip["sourceIn"], clip["sourceOut"]) for clip in plan["clips"]], [
            (0.0, 4.0), (0.0, 4.0),
        ])
        self.assertTrue(all(clip["audio"] == "keep" for clip in plan["clips"]))
        self.assertEqual(plan["export"], {
            "output": "episode.mp4", "codec": "h264", "crf": 20, "preset": "medium",
        })
        self.assertNotIn("captions", plan)
        media_paths = [Path(item["path"]) for item in plan["media"]]
        self.assertEqual(len(media_paths), 2)
        self.assertTrue(all(path.parent == self.export_dir / "editing_media" for path in media_paths))
        self.assertNotEqual(media_paths[0], self.source_one)
        for media, expected in zip(plan["media"], (self.source_one_bytes, self.source_two_bytes), strict=True):
            copy = Path(media["path"])
            self.assertTrue(copy.is_file())
            self.assertEqual(copy.read_bytes(), expected)
            self.assertEqual(media["sha256"], hashlib.sha256(copy.read_bytes()).hexdigest())
        self.assertTrue(receipt["warnings"])
        self.assertTrue(any("CONCAT_MCP_ROOTS" in warning or "复制" in warning for warning in receipt["warnings"]))
        self.assertFalse(any(path.name.endswith((".tmp", ".part")) for path in self.export_dir.rglob("*")))

    async def test_drama_episode_emit_true_writes_plan_with_origin_package(self) -> None:
        principal = Principal(
            "editing-owner", "Owner", "user", True, package_ids=("drama_episode",),
        )
        self.execution = PackageExecution(
            "drama_episode", self.execution.package_run_id, principal, self.principal.user_id,
        )
        parent = SimpleNamespace(
            package_id="drama_episode", owner_user_id=principal.user_id, status="completed",
        )
        with mock.patch.object(self.repo, "get_package_run", mock.AsyncMock(return_value=parent)):
            result = await self._compose(emit=True)
        self.assertEqual(result["mode"], "concat_copy")
        self.assertIn(
            "/api/v1/self/packages/drama_episode/runs/editing-plan-run/export?",
            result["editingPlan"]["url"],
        )
        plan = json.loads((self.export_dir / "editing_plan_v1.json").read_text(encoding="utf-8"))
        self.assertEqual(plan["origin"], {"package": "drama_episode", "runId": "editing-plan-run"})
        self.assertEqual(result["editingPlan"]["sha256"], editing_plan_sha256(plan))

    async def test_emit_true_nle_master_uses_trims_and_reports_unsupported_features(self) -> None:
        result = await self._compose(emit=True, nle=True)
        self.assertEqual(result["mode"], "nle_master")
        plan = json.loads((self.export_dir / "editing_plan_v1.json").read_text(encoding="utf-8"))
        self.assertEqual([(clip["sourceIn"], clip["sourceOut"], clip["start"]) for clip in plan["clips"]], [
            (0.5, 2.0, 0.0), (0.5, 2.0, 1.5),
        ])
        self.assertTrue(result["editingPlan"]["warnings"])
        self.assertTrue(any("J" in warning or "L" in warning for warning in result["editingPlan"]["warnings"]))

    async def test_emit_true_maps_text_overlays_to_v1_captions(self) -> None:
        with mock.patch("backend.domains.packages.episode_video_export.resolve_cjk_font_path", return_value="C:/Windows/Fonts/msyh.ttc"):
            result = await self._compose(
                emit=True,
                overlays=[
                    {"type": "text", "text": "第一句台词。", "startSec": 0.25, "endSec": 3.5,
                     "fontSize": 48, "position": "bottom", "color": "#ffffff"},
                    {"type": "text", "text": "第二句台词。", "startSec": 4.0, "endSec": 99.0,
                     "fontSize": 36, "position": "top", "color": "#ffff00"},
                ],
            )
        plan = json.loads((self.export_dir / "editing_plan_v1.json").read_text(encoding="utf-8"))
        self.assertIn("captions", plan)
        self.assertEqual(plan["captions"]["burn"], True)
        self.assertEqual(len(plan["captions"]["cues"]), 2)
        self.assertEqual(plan["captions"]["style"], {
            "fontFamily": "Microsoft YaHei", "fontPath": "C:/Windows/Fonts/msyh.ttc",
            "fontSize": 0.032, "maxWidth": 0.9, "color": "#ffffff",
            "background": "#000000aa", "offsetY": 0.34,
        })
        self.assertEqual([cue["text"] for cue in plan["captions"]["cues"]], ["第一句台词。", "第二句台词。"])
        self.assertEqual([(cue["start"], cue["end"]) for cue in plan["captions"]["cues"]], [(0.25, 3.5), (4.0, 8.0)])
        self.assertLessEqual(max(cue["end"] for cue in plan["captions"]["cues"]), 8.0)
        self.assertTrue(any("超出片长" in warning for warning in result["editingPlan"]["warnings"]))
        self.assertTrue(any("逐条" in warning and "样式" in warning for warning in result["editingPlan"]["warnings"]))
        self.assertEqual(result["editingPlan"]["sha256"], hashlib.sha256(canonical_json_bytes(plan)).hexdigest())

    async def test_non_text_overlay_maps_to_captions_with_warning(self) -> None:
        with mock.patch("backend.domains.packages.episode_video_export.resolve_cjk_font_path", return_value="C:/Windows/Fonts/msyh.ttc"):
            result = await self._compose(emit=True, overlays=[
                {"type": "stamp", "text": "视觉印章", "startSec": 0.0, "endSec": 1.0},
            ])
        plan = json.loads((self.export_dir / "editing_plan_v1.json").read_text(encoding="utf-8"))
        self.assertEqual([cue["text"] for cue in plan["captions"]["cues"]], ["视觉印章"])
        self.assertTrue(any("非 text" in warning for warning in result["editingPlan"]["warnings"]))
        self.assertTrue(any("逐条" in warning and "样式" in warning for warning in result["editingPlan"]["warnings"]))

    async def test_short_overlay_uses_minimum_render_duration(self) -> None:
        with mock.patch("backend.domains.packages.episode_video_export.resolve_cjk_font_path", return_value="C:/Windows/Fonts/msyh.ttc"):
            result = await self._compose(emit=True, overlays=[
                {"type": "text", "text": "瞬时", "startSec": 1.0, "endSec": 1.0},
            ])
        plan = json.loads((self.export_dir / "editing_plan_v1.json").read_text(encoding="utf-8"))
        self.assertEqual([(cue["start"], cue["end"]) for cue in plan["captions"]["cues"]], [(1.0, 1.05)])
        self.assertTrue(any("0.05s" in warning for warning in result["editingPlan"]["warnings"]))

    async def test_nle_minimum_trim_is_reflected_in_plan(self) -> None:
        result = await self._compose(emit=True, nle=True, trim=(1.0, 1.04))
        plan = json.loads((self.export_dir / "editing_plan_v1.json").read_text(encoding="utf-8"))
        self.assertEqual([(clip["sourceIn"], clip["sourceOut"], clip["start"]) for clip in plan["clips"]], [
            (1.0, 1.1, 0.0), (1.0, 1.1, 0.1),
        ])
        self.assertTrue(any("0.1s" in warning for warning in result["editingPlan"]["warnings"]))

    async def test_plan_write_failure_keeps_previous_bundle_consistent(self) -> None:
        await self._compose(emit=True)
        old_plan = (self.export_dir / "editing_plan_v1.json").read_bytes()
        old_media = {path.name: path.read_bytes() for path in (self.export_dir / "editing_media").iterdir()}
        with mock.patch(
            "backend.domains.packages.episode_video_export.write_editing_plan_atomic",
            side_effect=OSError("simulated plan write failure"),
        ):
            with self.assertRaises(OSError):
                await self._compose(emit=True)
        self.assertEqual((self.export_dir / "editing_plan_v1.json").read_bytes(), old_plan)
        self.assertEqual(
            {path.name: path.read_bytes() for path in (self.export_dir / "editing_media").iterdir()},
            old_media,
        )

    async def test_resolution_mismatch_fails_closed_without_plan(self) -> None:
        self.probe_sizes["source-two.mp4"] = (1080, 1920, "24/1", 4.0)
        with self.assertRaises(ApiError) as caught:
            await self._compose(emit=True)
        self.assertEqual((caught.exception.status_code, caught.exception.code), (400, "INVALID_EDITING_PLAN"))
        self.assertFalse((self.export_dir / "editing_plan_v1.json").exists())
        self.assertFalse((self.export_dir / "episode.mp4").exists())
        self.assertEqual(list(self.export_dir.rglob("*.tmp")), [])
        self.assertEqual(list(self.export_dir.rglob("*.part")), [])

    async def test_malformed_probe_fails_closed_without_plan(self) -> None:
        self.probe_sizes["source one.mp4"] = (720, 1280, "0/0", 0.0)
        with self.assertRaises(ApiError) as caught:
            await self._compose(emit=True)
        self.assertEqual((caught.exception.status_code, caught.exception.code), (400, "INVALID_EDITING_PLAN"))
        self.assertFalse((self.export_dir / "editing_plan_v1.json").exists())
        self.assertFalse(any(path.name.startswith(".editing") for path in self.export_dir.iterdir()))

    async def test_configured_concat_roots_outside_export_dir_fails_closed(self) -> None:
        with mock.patch.dict(os.environ, {"CONCAT_MCP_ROOTS": str(self.root / "another-root")}):
            with self.assertRaises(ApiError) as caught:
                await self._compose(emit=True)
        self.assertEqual((caught.exception.status_code, caught.exception.code), (400, "INVALID_EDITING_PLAN"))
        self.assertFalse((self.export_dir / "editing_plan_v1.json").exists())
        self.assertFalse((self.export_dir / "editing_media").exists())

    async def test_unconfigured_concat_roots_is_a_warning(self) -> None:
        with mock.patch.dict(os.environ, {"CONCAT_MCP_ROOTS": ""}):
            result = await self._compose(emit=True)
        self.assertTrue((self.export_dir / "editing_plan_v1.json").is_file())
        self.assertTrue(any("未配置" in warning for warning in result["editingPlan"]["warnings"]))

    async def test_configured_concat_roots_inside_export_dir_has_no_warning(self) -> None:
        with mock.patch.dict(os.environ, {"CONCAT_MCP_ROOTS": str(self.export_dir.parent)}):
            result = await self._compose(emit=True)
        self.assertFalse(any("CONCAT_MCP_ROOTS" in warning for warning in result["editingPlan"]["warnings"]))

    async def test_plan_only_writes_plan_and_otio_without_rendering_mp4(self) -> None:
        plan = {
            "kind": "episode-video",
            "title": "零渲染导出测试",
            "segments": [dict(self.segment)],
            "keepOriginalAudio": True,
            "audioLimiter": False,
            "planOnly": True,
            "emitEditingPlan": True,
            "emitOtio": True,
        }
        with mock.patch("backend.domains.packages.episode_video_export.run_process") as run_proc, \
             mock.patch("backend.domains.packages.episode_video_export.concat_backend.export_episode") as concat_export:
            result = await self.runtime._compose_episode(plan, self.execution)
        run_proc.assert_not_called()
        concat_export.assert_not_called()
        self.assertEqual(result["mode"], "editing_plan_only")
        self.assertEqual(result["segments"], 2)
        self.assertFalse((self.export_dir / "episode.mp4").exists())
        self.assertTrue((self.export_dir / "editing_plan_v1.json").is_file())
        self.assertTrue((self.export_dir / "episode.otio").is_file())
        self.assertTrue((self.export_dir / "editing_media").is_dir())
        otio_receipt = result["editingPlan"]["otio"]
        self.assertEqual(result["otio"], otio_receipt)
        self.assertEqual(otio_receipt["schema"], "OTIO.Timeline.1")
        self.assertEqual(
            otio_receipt["url"],
            "/api/v1/self/packages/drama_studio/runs/editing-plan-run/export?" + urlencode({"file": "episode.otio"}),
        )
        otio_bytes = (self.export_dir / "episode.otio").read_bytes()
        self.assertEqual(otio_receipt["sha256"], hashlib.sha256(otio_bytes).hexdigest())
        self.assertEqual(json.loads(otio_bytes)["OTIO_SCHEMA"], "Timeline.1")

    async def test_plan_only_emit_otio_false_skips_otio(self) -> None:
        plan = {
            "kind": "episode-video",
            "title": "仅计划导出",
            "segments": [dict(self.segment)],
            "planOnly": True,
            "emitEditingPlan": True,
            "emitOtio": False,
        }
        with mock.patch("backend.domains.packages.episode_video_export.run_process") as run_proc:
            result = await self.runtime._compose_episode(plan, self.execution)
        run_proc.assert_not_called()
        self.assertEqual(result["mode"], "editing_plan_only")
        self.assertFalse((self.export_dir / "episode.mp4").exists())
        self.assertTrue((self.export_dir / "editing_plan_v1.json").is_file())
        self.assertFalse((self.export_dir / "episode.otio").exists())
        self.assertNotIn("otio", result)
        self.assertNotIn("otio", result["editingPlan"])

    async def test_ffmpeg_emit_otio_true_writes_both_plan_and_otio(self) -> None:
        plan = {
            "kind": "episode-video",
            "title": "合片顺带导出OTIO",
            "segments": [dict(self.segment)],
            "keepOriginalAudio": True,
            "audioLimiter": False,
            "exportBackend": "ffmpeg",
            "emitEditingPlan": True,
            "emitOtio": True,
        }
        result = await self.runtime._compose_episode(plan, self.execution)
        self.assertEqual(result["mode"], "concat_copy")
        self.assertTrue((self.export_dir / "episode.mp4").is_file())
        self.assertTrue((self.export_dir / "editing_plan_v1.json").is_file())
        self.assertTrue((self.export_dir / "episode.otio").is_file())
        self.assertEqual(result["editingPlan"]["otio"]["schema"], "OTIO.Timeline.1")


def quote_name(name: str) -> str:
    from urllib.parse import quote
    return quote(name, safe="")


if __name__ == "__main__":
    unittest.main()
