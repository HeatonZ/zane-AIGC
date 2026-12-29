"""Unit and optional FFmpeg smoke tests for story_video v3.10.0 motions and input compat."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from backend.core.errors import ApiError
from backend.domains.packages.extensions.story_video import CONTRACTS
from backend.domains.packages.input_validation import validate_package_inputs
from backend.domains.packages.story_video_compose import (
    VALID_STORY_MOTIONS,
    _build_zoompan_expr,
    _resolve_frame_motion,
    build_story_ffmpeg_args,
)


class StoryVideoComposeMotionsTest(unittest.TestCase):
    def test_cinematic_mode_cycles_varied_motions(self) -> None:
        resolved = [_resolve_frame_motion("cinematic", None, i) for i in range(6)]
        self.assertEqual(
            resolved,
            ["zoom_in", "pan_right", "dramatic_push", "pan_left", "zoom_out", "tilt_up"],
        )
        self.assertEqual(len(set(resolved)), 6)

    def test_per_frame_image_motions_mix_zoompan_and_static_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            imgs = [root / f"img{i}.png" for i in range(5)]
            aud = root / "voice.wav"
            script_path = root / "filter.ffscript"
            cmd = build_story_ffmpeg_args(
                ffmpeg="ffmpeg",
                image_paths=imgs,
                image_durations=[2.0] * 5,
                narration_paths=[aud],
                bgm_path=None,
                bgm_volume=0.18,
                total_duration=10.0,
                width=720,
                height=1280,
                fps=24,
                motion="cinematic",
                transition="cut",
                ass_filename=None,
                output_path=root / "out.mp4",
                filter_script_path=script_path,
                image_motions=["zoom_in", "pan_right", "static", "dramatic_push", "tilt_up"],
            )
            # Only the static image (index 2) uses -loop 1
            self.assertEqual(cmd.count("-loop"), 1)
            graph = script_path.read_text(encoding="utf-8")
            self.assertIn("1+0.12*(on/", graph)  # zoom_in
            self.assertIn("(iw-iw/zoom)*(on/", graph)  # pan_right
            self.assertIn("1+0.16*((on/", graph)  # dramatic_push
            self.assertIn("(ih-ih/zoom)*(1-(on/", graph)  # tilt_up
            self.assertEqual(graph.count("zoompan="), 4)
            # Ensure no bare commas break zoompan expressions
            for token in VALID_STORY_MOTIONS:
                if token in ("static", "none", "ken_burns", "cinematic"):
                    continue
                z, x, y = _build_zoompan_expr(token, 48)
                for expr in (z, x, y):
                    self.assertNotIn(",", expr)

    def test_story_video_compat_validates_json_text_fields(self) -> None:
        policy = CONTRACTS[0].input_compatibility
        self.assertIsNotNone(policy)
        manifest_inputs = [
            {
                "key": "storyboard_frames",
                "type": "json",
                "items": {
                    "type": "object",
                    "properties": {
                        "frame_id": {"type": "string"},
                        "duration_weight": {"type": "number", "minimum": 0.2, "maximum": 10},
                    },
                    "additionalProperties": False,
                },
            },
            {
                "key": "prop_names",
                "type": "json",
                "items": {"type": "string"},
            },
            {
                "key": "character_names",
                "type": "json",
                "items": {"type": "string"},
            },
        ]
        # Valid JSON text is accepted and preserved
        normalized = validate_package_inputs(
            "story_video",
            manifest_inputs,
            {
                "action": "create_story",
                "storyboard_frames": '[{"frame_id":"f01","duration_weight":1.5}]',
                "prop_names": '["黄铜怀表"]',
                "character_names": '["林深"]',
            },
            policy=policy,
        )
        self.assertIn("storyboard_frames", normalized)
        self.assertIsInstance(normalized["storyboard_frames"], str)

        # Invalid nested JSON fails closed
        with self.assertRaises(ApiError):
            validate_package_inputs(
                "story_video",
                manifest_inputs,
                {
                    "action": "create_story",
                    "storyboard_frames": '[{"frame_id":123}]',
                },
                policy=policy,
            )

    def test_ffmpeg_real_filtergraph_smoke_for_cinematic_motions(self) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not installed in PATH")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            imgs = []
            for idx, color in enumerate(("navy", "teal", "maroon", "olive", "purple")):
                img = root / f"f{idx}.png"
                subprocess.run(
                    [ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"color={color}:s=360x640:d=1", "-frames:v", "1", str(img)],
                    check=True,
                )
                imgs.append(img)
            aud = root / "voice.wav"
            subprocess.run(
                [ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", "2.5", str(aud)],
                check=True,
            )
            out = root / "smoke.mp4"
            cmd = build_story_ffmpeg_args(
                ffmpeg=ffmpeg,
                image_paths=imgs,
                image_durations=[0.5] * 5,
                narration_paths=[aud],
                bgm_path=None,
                bgm_volume=0.18,
                total_duration=2.5,
                width=360,
                height=640,
                fps=12,
                motion="cinematic",
                transition="crossfade",
                ass_filename=None,
                output_path=out,
                filter_script_path=root / "smoke.ffscript",
                image_motions=["zoom_in", "pan_right", "static", "dramatic_push", "tilt_up"],
            )
            res = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, msg=res.stderr[-400:])
            self.assertTrue(out.is_file() and out.stat().st_size > 1000)


if __name__ == "__main__":
    unittest.main()
