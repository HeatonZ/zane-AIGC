from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from backend.domains.packages.editing_plan_otio import (
    OTIO_FILENAME,
    OTIO_SCHEMA,
    canonical_otio_bytes,
    editing_plan_to_otio,
    otio_sha256,
    write_otio_atomic,
)


def _sample_plan(*, speed: float = 1.0, with_overlap_audio: bool = False, with_captions: bool = False) -> dict:
    audio_entries = [
        {"id": "bgm-01", "media": "audio-bgm", "start": 0.0, "volume": 0.2, "role": "bgm"},
        {"id": "narr-01", "media": "audio-narr", "start": 0.5, "volume": 1.0, "role": "narration"},
        {"id": "amb-01", "media": "audio-amb-1", "start": 0.25, "volume": 0.8, "role": "ambience"},
    ]
    media_entries = [
        {
            "id": "media-01",
            "kind": "video",
            "path": "/exports/editing_media/media-01-a.mp4",
            "sha256": "a" * 64,
            "duration": 6.0,
            "hasAudio": True,
            "audioStream": 1,
        },
        {
            "id": "media-02",
            "kind": "video",
            "path": r"C:\exports\editing_media\media-02-b.mp4",
            "sha256": "b" * 64,
            "duration": 5.0,
            "hasAudio": False,
        },
        {
            "id": "audio-bgm",
            "kind": "audio",
            "path": "/exports/editing_media/bgm.wav",
            "sha256": "c" * 64,
            "duration": 4.0,
        },
        {
            "id": "audio-narr",
            "kind": "audio",
            "path": "/exports/editing_media/narr.wav",
            "sha256": "d" * 64,
            "duration": 2.0,
        },
        {
            "id": "audio-amb-1",
            "kind": "audio",
            "path": "/exports/editing_media/amb1.wav",
            "sha256": "e" * 64,
            "duration": 3.0,
        },
    ]
    if with_overlap_audio:
        media_entries.append(
            {
                "id": "audio-amb-2",
                "kind": "audio",
                "path": "/exports/editing_media/amb2.wav",
                "sha256": "f" * 64,
                "duration": 2.0,
            }
        )
        audio_entries.append(
            {"id": "amb-02", "media": "audio-amb-2", "start": 1.0, "volume": 0.6, "role": "ambience"}
        )

    plan: dict = {
        "schema": "zane.editing_plan/v1",
        "planId": "otio-unit-test",
        "origin": {"package": "drama_studio", "runId": "run-otio-1"},
        "project": {
            "name": "OTIO 导出测试",
            "dir": "/exports",
            "canvas": {"width": 720, "height": 1280, "rateNum": 24, "rateDen": 1, "colorSpace": "sdr"},
        },
        "media": media_entries,
        "clips": [
            {
                "media": "media-01",
                "start": 0.0,
                "sourceIn": 0.5,
                "sourceOut": 2.5,
                "speed": 1.0,
                "audio": "keep",
                "volume": 0.9,
                "allowSpeedWithAudio": False,
            },
            {
                "media": "media-02",
                "start": 2.5,  # 0.5s gap after first clip
                "sourceIn": 0.0,
                "sourceOut": 3.0,
                "speed": speed,
                "audio": "mute",
                "volume": 1.0,
                "allowSpeedWithAudio": False,
            },
        ],
        "audio": audio_entries,
        "export": {"output": "episode.mp4", "codec": "h264", "crf": 20, "preset": "medium"},
    }
    if with_captions:
        plan["captions"] = {
            "burn": True,
            "style": {
                "fontFamily": "Microsoft YaHei",
                "fontPath": "C:/Windows/Fonts/msyh.ttc",
                "fontSize": 0.032,
                "maxWidth": 0.9,
                "color": "#ffffff",
                "background": "#000000aa",
                "offsetY": 0.34,
            },
            "cues": [
                {"start": 0.25, "end": 1.5, "text": "第一句"},
                {"start": 2.5, "end": 3.75, "text": "第二句"},
            ],
        }
    return plan


class EditingPlanOtioTests(unittest.TestCase):
    def test_video_track_clips_gap_speed_and_relative_refs(self) -> None:
        timeline = editing_plan_to_otio(_sample_plan(speed=1.5, with_captions=True))
        self.assertEqual(OTIO_SCHEMA, "OTIO.Timeline.1")
        self.assertEqual(OTIO_FILENAME, "episode.otio")
        self.assertEqual(timeline["OTIO_SCHEMA"], "Timeline.1")
        self.assertEqual(timeline["global_start_time"], {"OTIO_SCHEMA": "RationalTime.1", "rate": 24.0, "value": 0.0})
        self.assertEqual(timeline["metadata"]["zane"]["planId"], "otio-unit-test")

        v1 = timeline["tracks"]["children"][0]
        self.assertEqual((v1["OTIO_SCHEMA"], v1["name"], v1["kind"]), ("Track.1", "V1", "Video"))
        self.assertEqual([item["OTIO_SCHEMA"] for item in v1["children"]], ["Clip.2", "Gap.1", "Clip.2"])

        clip1, gap, clip2 = v1["children"]
        self.assertEqual(clip1["source_range"]["start_time"], {"OTIO_SCHEMA": "RationalTime.1", "rate": 24.0, "value": 12.0})
        self.assertEqual(clip1["source_range"]["duration"], {"OTIO_SCHEMA": "RationalTime.1", "rate": 24.0, "value": 48.0})
        self.assertEqual(
            clip1["media_references"]["DEFAULT_MEDIA"]["target_url"],
            "editing_media/media-01-a.mp4",
        )
        self.assertEqual(clip1["effects"], [])
        self.assertEqual(clip1["metadata"]["zane"]["audio"], "keep")
        self.assertEqual(clip1["metadata"]["zane"]["volume"], 0.9)

        self.assertEqual(gap["source_range"]["duration"], {"OTIO_SCHEMA": "RationalTime.1", "rate": 24.0, "value": 12.0})

        self.assertEqual(
            clip2["media_references"]["DEFAULT_MEDIA"]["target_url"],
            "editing_media/media-02-b.mp4",
        )
        self.assertEqual(clip2["effects"], [
            {
                "OTIO_SCHEMA": "LinearTimeWarp.1",
                "name": "",
                "metadata": {},
                "effect_name": "LinearTimeWarp",
                "time_scalar": 1.5,
            }
        ])

        self.assertEqual(len(v1["markers"]), 2)
        self.assertEqual(v1["markers"][0]["OTIO_SCHEMA"], "Marker.2")
        self.assertEqual(v1["markers"][0]["name"], "第一句")
        self.assertEqual(v1["markers"][0]["color"], "CYAN")
        self.assertEqual(v1["markers"][0]["marked_range"]["duration"]["value"], 30.0)
        self.assertEqual(v1["markers"][0]["metadata"], {"zane": {"type": "caption"}})

    def test_audio_tracks_grouped_by_role_with_non_overlapping_lanes(self) -> None:
        timeline = editing_plan_to_otio(_sample_plan(with_overlap_audio=True))
        audio_tracks = timeline["tracks"]["children"][1:]
        self.assertEqual(
            [track["name"] for track in audio_tracks],
            ["A-narration", "A-ambience", "A-ambience-2", "A-bgm"],
        )
        for track in audio_tracks:
            self.assertEqual(track["kind"], "Audio")
        self.assertEqual(
            [item["OTIO_SCHEMA"] for item in audio_tracks[0]["children"]],
            ["Gap.1", "Clip.2"],
        )
        self.assertEqual(audio_tracks[1]["children"][1]["name"], "amb-01")
        self.assertEqual(audio_tracks[2]["children"][1]["name"], "amb-02")
        self.assertEqual(
            [item["OTIO_SCHEMA"] for item in audio_tracks[3]["children"]],
            ["Clip.2"],
        )

    def test_canonical_bytes_deterministic_and_atomic_write(self) -> None:
        plan = _sample_plan(with_captions=True)
        raw_a = canonical_otio_bytes(plan)
        raw_b = canonical_otio_bytes(plan)
        self.assertEqual(raw_a, raw_b)
        self.assertTrue(raw_a.endswith(b"\n"))
        self.assertEqual(otio_sha256(plan), hashlib.sha256(raw_a).hexdigest())

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / OTIO_FILENAME
            written_path, digest = write_otio_atomic(plan, dest)
            self.assertEqual(Path(written_path), dest.resolve())
            self.assertEqual(digest, otio_sha256(plan))
            self.assertEqual(dest.read_bytes(), raw_a)
            parsed = json.loads(dest.read_text(encoding="utf-8"))
            self.assertEqual(parsed["OTIO_SCHEMA"], "Timeline.1")
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_invalid_plan_rejected(self) -> None:
        bad = _sample_plan()
        bad["schema"] = "zane.editing_plan/v2"
        with self.assertRaises(ValueError):
            editing_plan_to_otio(bad)


if __name__ == "__main__":
    unittest.main()
