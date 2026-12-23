import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import PackageExecution

from backend.domains.packages.frame_extract import final_ref, frame_args, video_end_seek


class DramaTailTest(unittest.TestCase):
    def test_missing_end_never_reports_a_preview_as_final(self):
        self.assertIsNone(final_ref([{"position": "mid", "ref": "middle"}, {"position": "start", "ref": "first"}]))
        self.assertIsNone(final_ref([{"position": "end", "ref": "legacy-near-end"}]))
        self.assertEqual(final_ref([{"position": "end", "exactEnd": True, "ref": "last"}]), "last")

    def test_video_seek_offsets_respect_stream_start_and_bad_metadata(self):
        self.assertEqual(video_end_seek({"format": {"start_time": 1}, "streams": [
            {"codec_type": "audio", "duration": 20}, {"codec_type": "video", "start_time": 2, "duration": 4}]}), ["-ss", "4.000000"])
        self.assertEqual(video_end_seek({"streams": [{"codec_type": "video", "duration": "N/A"}]}), ["-sseof", "-1"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg and ffprobe")
    def test_last_displayed_frame_even_with_b_frames_and_a_longer_soundtrack(self):
        with tempfile.TemporaryDirectory() as d:
            video, target = Path(d) / "last.mp4", Path(d) / "end.png"
            ffmpeg = shutil.which("ffmpeg")
            # 175 frames; only the very last is white, then audio continues for 2 s.
            subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                "color=black:s=32x32:r=25:d=7", "-f", "lavfi", "-i", "anullsrc=d=9",
                "-vf", "drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='eq(n,174)'",
                "-c:v", "libx264", "-bf", "3", "-c:a", "aac", str(video)], check=True, timeout=30)
            probe = json.loads(subprocess.check_output([shutil.which("ffprobe"), "-v", "error",
                "-show_streams", "-show_format", "-of", "json", str(video)], timeout=20))
            def pixel_at(ts):
                subprocess.run(frame_args(ffmpeg, video, target, ts, probe), check=True, timeout=20)
                return subprocess.check_output([ffmpeg, "-v", "error", "-i", str(target),
                    "-pix_fmt", "gray", "-f", "rawvideo", "-"], timeout=20)
            self.assertLess(max(pixel_at(6.85)), 3)
            self.assertGreater(min(pixel_at(None)), 250)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg and ffprobe")
class DramaTailRuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def test_export_makes_and_cleans_private_scratch_with_real_ffmpeg(self):
        ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
        with tempfile.TemporaryDirectory(prefix="drama-tail-") as temp:
            data = Path(temp)
            video = data / "runs" / "fixture-scene" / "outputs" / "media" / "clip.mp4"
            video.parent.mkdir(parents=True)
            subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                "color=black:s=32x32:r=25:d=2",
                "-vf", "drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='eq(n,49)'",
                "-c:v", "libx264", str(video)], check=True, timeout=30)
            url = "/api/v1/self/runs/fixture-scene/media/clip.mp4"
            run = SimpleNamespace(
                runId="fixture-scene", status="completed", packageRunId="fixture-package", ownerUserId="fixture-owner",
                workflow={"steps": [{"id": "fixture-step", "outputs": [{"key": "video", "type": "video_list"}]}]},
                outputs=[{"key": "fixture-step", "value": {"video": [url]}}],
            )
            owner_package = SimpleNamespace(package_id="drama_studio", owner_user_id="fixture-owner")
            assets = {}

            async def upload(**kwargs):
                name = kwargs["raw_filename_header"]
                self.assertTrue(kwargs["raw_bytes"].startswith(b"\x89PNG\r\n\x1a\n"))
                assets[name] = kwargs["raw_bytes"]
                return SimpleNamespace(reference={"assetId": name, "assetVersion": 1})

            asset_service = SimpleNamespace(upload_asset=AsyncMock(side_effect=upload))
            entry = PackageRuntime(None, SimpleNamespace(get_run=AsyncMock(return_value=run)), asset_service,
                SimpleNamespace(get_package_run=AsyncMock(return_value=owner_package)), data_dir=data)
            execution = PackageExecution("drama_studio", "fixture-package", None, "fixture-owner")
            plan = {"kind": "video-keyframes", "runId": "fixture-scene", "files": [url]}
            scratch = data / "package-exports" / "fixture-package"
            self.assertFalse(scratch.exists())
            with patch.dict(os.environ, {"FFMPEG_PATH": ffmpeg, "FFPROBE_PATH": ffprobe}):
                result = await entry.write_export(plan, execution)
                self.assertEqual([f["position"] for f in result["frames"]], ["start", "mid", "end"])
                self.assertEqual(result["lastFrame"], {"assetId": "end.png", "assetVersion": 1})
                self.assertTrue(result["frames"][-1]["exactEnd"])
                self.assertIsNotNone(result["contactSheet"])
                self.assertIn("end.png", assets)
                self.assertFalse(list(scratch.glob(".keyframes-*")))
                self.assertTrue(video.is_file())

                # An error after a decoded frame is written must also clean scratch, never touch the source.
                asset_service.upload_asset.side_effect = RuntimeError("fixture asset upload failed")
                with self.assertRaisesRegex(RuntimeError, "fixture asset upload failed"):
                    await entry.write_export(plan, execution)
                self.assertFalse(list(scratch.glob(".keyframes-*")))
                self.assertTrue(video.is_file())


if __name__ == "__main__":
    unittest.main()
