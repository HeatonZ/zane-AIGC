import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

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


if __name__ == "__main__":
    unittest.main()
