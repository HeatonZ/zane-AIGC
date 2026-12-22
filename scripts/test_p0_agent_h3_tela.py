"""Unit tests for P0 Agent-first Tela v0.5.25 features & engineering guardrails."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from backend.core.errors import ApiError
from backend.domains.packages.episode_compose import EpisodeClipSpec, build_episode_ffmpeg_args
from backend.domains.packages.story_video_compose import build_story_ffmpeg_args
from backend.engine.providers.core import TelaProvider
from backend.engine.providers.video_postproc import (
    INTERPOLATED_NAME,
    RELAY_VSR_CHUNK_THRESHOLD_SECONDS,
    VideoPostprocessHost,
)


class P0AgentTelaGuardrailsTest(unittest.TestCase):
    def test_episode_and_story_compose_filter_complex_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "s01.mp4"
            clip.write_bytes(b"\x00\x00\x00\x18ftypmp42")
            script_path = root / "ep.ffscript"
            cmd, _dur = build_episode_ffmpeg_args(
                ffmpeg="ffmpeg",
                clips=[EpisodeClipSpec(path=clip, duration_sec=5.0, has_audio=True)],
                output_path=root / "out.mp4",
                width=720,
                height=1280,
                filter_script_path=script_path,
            )
            self.assertIn("-filter_complex_script", cmd)
            self.assertNotIn("-filter_complex", cmd)
            self.assertTrue(script_path.is_file())
            self.assertIn("alimiter", script_path.read_text(encoding="utf-8"))

            img = root / "img1.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\n")
            aud = root / "nar.mp3"
            aud.write_bytes(b"ID3")
            story_script = root / "story.ffscript"
            story_cmd = build_story_ffmpeg_args(
                ffmpeg="ffmpeg",
                image_paths=[img],
                image_durations=[4.0],
                narration_paths=[aud],
                bgm_path=None,
                bgm_volume=0.2,
                total_duration=4.0,
                width=720,
                height=1280,
                fps=24,
                motion="zoom_in",
                transition="cut",
                ass_filename=None,
                output_path=root / "story.mp4",
                filter_script_path=story_script,
            )
            self.assertIn("-filter_complex_script", story_cmd)
            self.assertNotIn("-filter_complex", story_cmd)
            self.assertTrue(story_script.is_file())

    def test_tela_v0525_options_and_quality_profiles(self) -> None:
        provider = TelaProvider()
        # anti_greasy profile -> spark=off + vae-video-dec=fp16
        cfg_anti = {"role": "ref2va", "qualityProfile": "anti_greasy", "attnQuant": "fp8"}
        asyncio.run(provider.validate_config(cfg_anti))
        args_anti = provider._step_option_arguments(cfg_anti)
        self.assertIn("--spark", args_anti)
        self.assertEqual(args_anti[args_anti.index("--spark") + 1], "off")
        self.assertIn("--quant", args_anti)
        self.assertEqual(args_anti[args_anti.index("--quant") + 1], "attn=fp8,vae-video-dec=fp16")

        # fast profile -> step-cache=liteca + spectral=speed
        cfg_fast = {"role": "ref2va", "qualityProfile": "fast", "steps": 12, "videoCodec": "h264_nvenc", "videoPreset": "p4", "dub": True}
        asyncio.run(provider.validate_config(cfg_fast))
        args_fast = provider._step_option_arguments(cfg_fast)
        self.assertEqual(args_fast[args_fast.index("--step-cache") + 1], "liteca")
        self.assertEqual(args_fast[args_fast.index("--spectral") + 1], "speed")
        self.assertEqual(args_fast[args_fast.index("--video-codec") + 1], "h264_nvenc")
        self.assertEqual(args_fast[args_fast.index("--video-preset") + 1], "p4")
        self.assertEqual(args_fast[args_fast.index("--dub") + 1], "on")

        # Windows WinError 206 guard: long prompt switches metadata embed -> sidecar
        cfg_meta = {"role": "ref2va", "metadata": "embed"}
        asyncio.run(provider.validate_config(cfg_meta))
        with patch("backend.engine.providers.core.os.name", "nt"):
            args_long = provider._step_option_arguments(cfg_meta, prompt_len=4000)
            self.assertEqual(args_long[args_long.index("--metadata") + 1], "sidecar")

    def test_relayvsr_long_video_triggers_chunked_upscale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            models = root / "models"
            (models / "diffusion_models").mkdir(parents=True)
            (models / "vae").mkdir(parents=True)
            (models / "diffusion_models" / "relayvsr_x2.safetensors").write_bytes(b"ok")
            (models / "vae" / "flash_vae.safetensors").write_bytes(b"ok")

            serve = AsyncMock()
            provider = VideoPostprocessHost(serve_manager=serve)
            chunked_mock = AsyncMock()
            provider._upscale_chunked = chunked_mock  # type: ignore[method-assign]

            tela = {
                "serveEnabled": True,
                "modelsPath": str(models),
                "executablePath": "tela.exe",
                "checkpoints": {"ref2va": "h3.safetensors"},
                "device": 0,
            }
            with patch("backend.engine.providers.video_postproc.relay_vsr_weights", return_value=(models / "diffusion_models" / "relayvsr_x2.safetensors", models / "vae" / "flash_vae.safetensors")):
                asyncio.run(
                    provider._upscale(
                        tela=tela,
                        interpolated=root / INTERPOLATED_NAME,
                        raw=root / "raw.mp4",
                        timeout_seconds=120.0,
                        cancel_event=None,
                        ffmpeg="ffmpeg",
                        duration_seconds=RELAY_VSR_CHUNK_THRESHOLD_SECONDS + 20.0,
                        has_audio=True,
                    )
                )
            chunked_mock.assert_awaited_once()
            serve.render_video.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
