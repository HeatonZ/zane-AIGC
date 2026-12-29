"""Audio-First segment-audio probe & zero-GPU 2D animatic export tests (CPU only, no GPU)."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import PackageExecution


class DramaAudioFirstAndAnimaticTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="zane-animatic-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ffmpeg = shutil.which("ffmpeg")
        self.ffprobe = shutil.which("ffprobe")
        if not self.ffmpeg or not self.ffprobe:
            self.skipTest("ffmpeg/ffprobe unavailable")
        self.runs: dict[str, SimpleNamespace] = {}
        self.assets: dict[str, dict] = {}
        self.parent = SimpleNamespace(
            package_id="drama_studio",
            owner_user_id="owner",
            status="completed",
        )

        async def get_run(run_id: str, *, owner_scope: str):
            run = self.runs.get(run_id)
            if run is None or run.ownerUserId != owner_scope:
                raise ApiError(404, "OBJECT_NOT_FOUND", "not found")
            return run

        async def read_asset(asset_id: str, version: int, *, expected_kind: str, principal):
            asset = self.assets.get(asset_id)
            if asset is None or asset["kind"] != expected_kind or principal.user_id != asset["owner_user_id"]:
                raise ApiError(404, "OBJECT_NOT_FOUND", "not found")
            return SimpleNamespace(content=asset["raw_bytes"], filename=asset["raw_filename_header"])

        async def upload(**kwargs):
            aid = f"asset-{len(self.assets)}"
            self.assets[aid] = kwargs
            return SimpleNamespace(
                reference={
                    "assetId": aid,
                    "assetVersion": 1,
                    "previewUrl": f"/api/v1/self/assets/{aid}/versions/1/media",
                }
            )

        async def discard(asset_id: str, *, package_run_id: str, owner_user_id: str, project: str, expected_sha256: str, attempt: str):
            current = self.assets[asset_id]
            ctx = current.get("package_attempt") or {}
            if (
                current["owner_user_id"] != owner_user_id
                or current["project"] != project
                or ctx.get("packageRunId") != package_run_id
                or ctx.get("token") != attempt
                or sha256(current["raw_bytes"]).hexdigest() != expected_sha256
            ):
                raise ApiError(409, "ASSET_SOURCE_UNVERIFIED", "not this attempt")
            del self.assets[asset_id]

        self.runtime = PackageRuntime(
            None,
            SimpleNamespace(get_run=get_run),
            SimpleNamespace(upload_asset=upload, read_version_media_bytes=read_asset, discard_package_upload=discard),
            SimpleNamespace(get_package_run=AsyncMock(return_value=self.parent)),
            data_dir=self.root,
        )
        self.owner_principal = Principal(user_id="owner", username="owner", role="user", enabled=True)
        self.execution = PackageExecution("drama_studio", "parent", self.owner_principal, "owner")

    def _make_audio_run(self, run_id: str, *, line: str, seconds: float = 1.2, owner: str = "owner", authenticated: bool = True) -> str:
        path = self.root / "runs" / run_id / "outputs" / "media" / "line.wav"
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                self.ffmpeg, "-v", "error", "-y",
                "-f", "lavfi", "-i", f"sine=frequency=523:sample_rate=48000:duration={seconds}",
                "-c:a", "pcm_s16le", str(path),
            ],
            check=True,
            capture_output=True,
        )
        url = f"/api/v1/self/runs/{run_id}/media/{path.name}"
        self.runs[run_id] = SimpleNamespace(
            runId=run_id,
            status="completed",
            packageRunId="parent",
            ownerUserId=owner,
            workflow={
                "steps": [
                    {
                        "id": "gen",
                        "capabilityId": "core.audiocpp_tts",
                        "outputs": [{"key": "audio", "type": "audio_list"}],
                    }
                ]
            },
            outputs=[{"key": "gen", "value": {"audio": [url]}}],
        )
        if authenticated:
            receipt = {
                "provider": "core.audiocpp_tts",
                "runId": run_id,
                "model": "audiocpp-fixture",
                "sha256": sha256(path.read_bytes()).hexdigest(),
                "textSha256": sha256(line.encode("utf-8")).hexdigest(),
            }
            path.with_suffix(path.suffix + ".audio-source.json").write_text(
                json.dumps(receipt, ensure_ascii=False), encoding="utf-8"
            )
        return url

    def _make_image_asset(self, color: str = "navy", size: str = "180x320") -> dict:
        img_path = self.root / f"frame-{color}.png"
        subprocess.run(
            [
                self.ffmpeg, "-v", "error", "-y",
                "-f", "lavfi", "-i", f"color=c={color}:s={size}:d=1",
                "-frames:v", "1", str(img_path),
            ],
            check=True,
            capture_output=True,
        )
        aid = f"img-{color}"
        self.assets[aid] = {
            "kind": "image",
            "owner_user_id": "owner",
            "raw_bytes": img_path.read_bytes(),
            "raw_filename_header": img_path.name,
        }
        return {"assetId": aid, "assetVersion": 1, "previewUrl": f"/api/v1/self/assets/{aid}/versions/1/media"}

    def _probe_json(self, path: Path) -> dict:
        proc = subprocess.run(
            [self.ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            check=True,
            capture_output=True,
        )
        return json.loads(proc.stdout)

    async def test_segment_audio_probe_returns_real_durations_and_verifies_receipt(self) -> None:
        url1 = self._make_audio_run("tts-1", line="第一句测试台词。", seconds=1.1)
        url2 = self._make_audio_run("tts-2", line="第二句测试台词。", seconds=1.4)

        res = await self.runtime.write_export(
            {
                "kind": "segment-audio",
                "phase": "probe",
                "trackGapSec": 0.25,
                "tracks": [
                    {"audio": url1, "runId": "tts-1", "speaker": "甲", "line": "第一句测试台词。"},
                    {"audio": url2, "runId": "tts-2", "speaker": "乙", "line": "第二句测试台词。"},
                ],
            },
            self.execution,
        )
        self.assertEqual(res["count"], 2)
        self.assertEqual(len(res["tracks"]), 2)
        self.assertAlmostEqual(res["tracks"][0]["durationSec"], 1.1, delta=0.05)
        self.assertAlmostEqual(res["tracks"][1]["durationSec"], 1.4, delta=0.05)
        self.assertAlmostEqual(res["totalDurationSec"], 2.75, delta=0.08)
        self.assertEqual(res["tracks"][0]["audio"], url1)
        self.assertEqual(res["tracks"][0]["runId"], "tts-1")
        # Probe must not upload any asset or persist a ticket.
        self.assertEqual(len(self.assets), 0)

    async def test_segment_audio_probe_rejects_unverified_mismatched_text_and_cross_owner(self) -> None:
        forged_url = self._make_audio_run("tts-forged", line="伪造", authenticated=False)
        with self.assertRaises(ApiError) as err:
            await self.runtime.write_export(
                {
                    "kind": "segment-audio",
                    "phase": "probe",
                    "tracks": [{"audio": forged_url, "runId": "tts-forged", "speaker": "甲", "line": "伪造"}],
                },
                self.execution,
            )
        self.assertEqual(err.exception.code, "AUDIO_SOURCE_UNVERIFIED")

        good_url = self._make_audio_run("tts-good", line="原句")
        with self.assertRaises(ApiError) as err:
            await self.runtime.write_export(
                {
                    "kind": "segment-audio",
                    "phase": "probe",
                    "tracks": [{"audio": good_url, "runId": "tts-good", "speaker": "甲", "line": "篡改后的台词"}],
                },
                self.execution,
            )
        self.assertEqual(err.exception.code, "AUDIO_SOURCE_UNVERIFIED")

        other_url = self._make_audio_run("tts-other", line="别人的", owner="other")
        with self.assertRaises(ApiError) as err:
            await self.runtime.write_export(
                {
                    "kind": "segment-audio",
                    "phase": "probe",
                    "tracks": [{"audio": other_url, "runId": "tts-other", "speaker": "甲", "line": "别人的"}],
                },
                self.execution,
            )
        self.assertEqual(err.exception.status_code, 404)

    async def test_animatic_export_composes_mp4_with_audio_subtitles_and_export_access_control(self) -> None:
        img1 = self._make_image_asset("navy")
        img2 = self._make_image_asset("maroon")
        img3 = self._make_image_asset("teal")
        url1 = self._make_audio_run("anim-tts-1", line="你终于来了。", seconds=1.0)
        url2 = self._make_audio_run("anim-tts-2", line="我等这一刻很久了。", seconds=1.2)

        res = await self.runtime.write_export(
            {
                "kind": "animatic-video",
                "title": "第1集静态预演",
                "ratio": "9:16",
                "fps": 24,
                "padSec": 0.4,
                "trackGapSec": 0.2,
                "defaultSilentSec": 1.5,
                "includeSubtitles": True,
                "shots": [
                    {"segment": "s01", "image": img1, "audios": [url1, url2], "subtitles": ["甲：你终于来了。", "乙：我等这一刻很久了。"]},
                    {"segment": "s02", "image": img2, "audios": [url1], "subtitles": ["甲：回头看。"]},
                    {"segment": "s03", "image": img3, "durationSec": 1.2},
                ],
            },
            self.execution,
        )
        self.assertEqual(res["shotCount"], 3)
        self.assertEqual(res["subtitleCount"], 3)
        self.assertTrue(res["includeSubtitles"])
        self.assertEqual(res["url"].endswith("?file=animatic.mp4"), True)
        # Expected: s01 = (1.0+1.2+0.2)+0.4 = 2.8, s02 = max(1.5, 1.0+0.4) = 1.5, s03 = 1.2 => 5.5s
        self.assertAlmostEqual(res["durationSec"], 5.5, delta=0.2)

        mp4 = self.root / "package-exports" / "parent" / "animatic.mp4"
        self.assertTrue(mp4.is_file())
        info = self._probe_json(mp4)
        codecs = [s["codec_type"] for s in info["streams"]]
        self.assertIn("video", codecs)
        self.assertIn("audio", codecs)

        served = await self.runtime.read_export("drama_studio", "parent", self.owner_principal, file="animatic.mp4")
        self.assertEqual(served.status_code, 200)
        self.assertEqual(served.media_type, "video/mp4")
        self.assertIn("inline", served.headers.get("Content-Disposition", ""))

        other_principal = Principal(user_id="intruder", username="intruder", role="user", enabled=True)
        with self.assertRaises(ApiError) as err:
            await self.runtime.read_export("drama_studio", "parent", other_principal, file="animatic.mp4")
        self.assertEqual(err.exception.status_code, 404)

    async def test_animatic_rejects_duration_shorter_than_audio(self) -> None:
        img1 = self._make_image_asset("black")
        url1 = self._make_audio_run("anim-short-1", line="不能截断。", seconds=2.0)
        with self.assertRaises(ApiError) as err:
            await self.runtime.write_export(
                {
                    "kind": "animatic-video",
                    "shots": [{"segment": "s01", "image": img1, "audios": [url1], "durationSec": 1.0}],
                },
                self.execution,
            )
        self.assertEqual(err.exception.code, "ANIMATIC_AUDIO_TOO_LONG")

    async def test_animatic_defaults_bottom_subtitles_and_skips_freeze_detect(self) -> None:
        from unittest.mock import patch
        from backend.domains.packages import animatic_export as animatic_mod

        img1 = self._make_image_asset("royalblue")
        url1 = self._make_audio_run("anim-sub-1", line="先看预演。", seconds=1.5)
        captured_ass: list[str] = []
        orig_build_ass = animatic_mod.build_story_ass

        def spy_build_ass(cues, *, width, height, subtitle_cfg=None):
            text = orig_build_ass(cues, width=width, height=height, subtitle_cfg=subtitle_cfg)
            captured_ass.append(text)
            return text

        with patch.object(animatic_mod, "build_story_ass", side_effect=spy_build_ass):
            res = await self.runtime.write_export(
                {
                    "kind": "animatic-video",
                    "ratio": "9:16",
                    "fps": 24,
                    "includeSubtitles": True,
                    "shots": [
                        {"segment": "s01", "image": img1, "audios": [url1], "subtitles": ["甲：先看预演。"]},
                    ],
                },
                self.execution,
            )
        self.assertEqual(len(captured_ass), 1)
        # ASS alignment 2 = bottom-center (default changed from center=5)
        self.assertIn(",2,65,65,", captured_ass[0])
        self.assertIsNotNone(res["qc"])
        self.assertEqual(res["qc"]["freezeFrames"], [])
        self.assertEqual(res["qc"]["blackFrames"], [])
        self.assertTrue(res["qc"]["passed"])

    async def test_save_asset_supports_audio_list_outputs(self) -> None:
        url1 = self._make_audio_run("save-aud-1", line="角色音色。", seconds=0.8)
        saved = await self.runtime.save_asset(
            {
                "name": "林默-音色参考",
                "source": {"runId": "save-aud-1", "outputKey": "audio", "mediaIndex": 0},
            },
            None,
            self.execution,
        )
        ref = saved["reference"]
        self.assertTrue(ref["assetId"])
        asset_doc = self.assets[ref["assetId"]]
        self.assertEqual(asset_doc["kind"], "audio")
        self.assertTrue(url1.endswith(".wav"))
