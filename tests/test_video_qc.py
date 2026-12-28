"""Unit tests for ffmpeg/ffprobe video QC parsing in backend.domains.packages.runtime."""

from __future__ import annotations

import unittest

from backend.domains.packages.runtime import parse_video_qc_output


class VideoQcParseTest(unittest.TestCase):
    def test_clean_video_passes_qc(self) -> None:
        probe = {
            "format": {"duration": "8.04"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 720,
                    "height": 1280,
                    "avg_frame_rate": "24000/1001",
                },
                {
                    "codec_type": "audio",
                    "codec_name": "aac",
                },
            ],
        }
        stderr = (
            "[Parsed_volumedetect_2 @ 0x1] n_samples: 384000\n"
            "[Parsed_volumedetect_2 @ 0x1] mean_volume: -14.8 dB\n"
            "[Parsed_volumedetect_2 @ 0x1] max_volume: -2.4 dB\n"
        )
        qc = parse_video_qc_output(stderr, probe)
        self.assertTrue(qc["passed"])
        self.assertEqual(qc["warningCount"], 0)
        self.assertEqual(qc["warnings"], [])
        self.assertEqual(qc["probe"]["durationSec"], 8.04)
        self.assertEqual(qc["probe"]["width"], 720)
        self.assertEqual(qc["probe"]["height"], 1280)
        self.assertEqual(qc["probe"]["fps"], 23.98)
        self.assertTrue(qc["probe"]["hasAudio"])
        self.assertEqual(qc["audio"]["meanVolumeDb"], -14.8)
        self.assertEqual(qc["audio"]["maxVolumeDb"], -2.4)
        self.assertFalse(qc["audio"]["clippingRisk"])

    def test_detects_black_freeze_and_audio_clipping(self) -> None:
        probe = {
            "format": {"duration": "10.0"},
            "streams": [
                {"codec_type": "video", "codec_name": "h264", "width": 1280, "height": 720, "avg_frame_rate": "25/1"},
                {"codec_type": "audio", "codec_name": "aac"},
            ],
        }
        stderr = (
            "[blackdetect @ 0x1] black_start:0 black_end:0.64 black_duration:0.64\n"
            "[freezedetect @ 0x2] lavfi.freezedetect.freeze_start: 3.2\n"
            "[freezedetect @ 0x2] lavfi.freezedetect.freeze_duration: 1.4\n"
            "[freezedetect @ 0x2] lavfi.freezedetect.freeze_end: 4.6\n"
            "[Parsed_volumedetect_2 @ 0x3] mean_volume: -8.5 dB\n"
            "[Parsed_volumedetect_2 @ 0x3] max_volume: 0.0 dB\n"
        )
        qc = parse_video_qc_output(stderr, probe)
        self.assertFalse(qc["passed"])
        self.assertEqual(qc["warningCount"], 3)
        self.assertEqual(qc["blackFrames"], [{"startSec": 0.0, "endSec": 0.64, "durationSec": 0.64}])
        self.assertEqual(qc["freezeFrames"], [{"startSec": 3.2, "endSec": 4.6, "durationSec": 1.4}])
        self.assertTrue(qc["audio"]["clippingRisk"])
        self.assertEqual(qc["audio"]["maxVolumeDb"], 0.0)
        self.assertTrue(any("近黑帧" in w for w in qc["warnings"]))
        self.assertTrue(any("冻结" in w for w in qc["warnings"]))
        self.assertTrue(any("削波" in w for w in qc["warnings"]))

    def test_video_without_audio_handles_empty_volume(self) -> None:
        probe = {
            "format": {"duration": "5.0"},
            "streams": [
                {"codec_type": "video", "codec_name": "h264", "width": 720, "height": 1280, "avg_frame_rate": "30/1"},
            ],
        }
        qc = parse_video_qc_output("", probe)
        self.assertFalse(qc["passed"])
        self.assertFalse(qc["probe"]["hasAudio"])
        self.assertFalse(qc["audio"]["hasAudio"])
        self.assertTrue(any("未检测到音轨" in w for w in qc["warnings"]))
        self.assertIsNone(qc["audio"]["maxVolumeDb"])
        self.assertFalse(qc["audio"]["clippingRisk"])

    def test_silencedetect_parses_silence_gaps(self) -> None:
        probe = {
            "format": {"duration": "6.0"},
            "streams": [
                {"codec_type": "video", "codec_name": "h264", "width": 720, "height": 1280, "avg_frame_rate": "24/1"},
                {"codec_type": "audio", "codec_name": "aac"},
            ],
        }
        stderr = (
            "[Parsed_volumedetect_2 @ 0x1] mean_volume: -20.0 dB\n"
            "[Parsed_volumedetect_2 @ 0x1] max_volume: -3.0 dB\n"
            "[silencedetect @ 0x2] silence_start: 1.0\n"
            "[silencedetect @ 0x2] silence_end: 3.2 | silence_duration: 2.2\n"
        )
        qc = parse_video_qc_output(stderr, probe)
        self.assertFalse(qc["passed"])
        self.assertTrue(qc["audio"]["hasAudio"])
        self.assertEqual(qc["silenceGaps"], [{"startSec": 1.0, "endSec": 3.2, "durationSec": 2.2}])
        self.assertTrue(any("长静音断层" in w for w in qc["warnings"]))


if __name__ == "__main__":
    unittest.main()
