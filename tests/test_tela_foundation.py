"""Unit tests for Tela foundation layer: runtime/doctor probe, L0-L3 preflight, sidecar ledger & reproduction."""
from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from backend.domains.settings.system_service import SystemSettingsService
from backend.engine.contracts import ProviderContext
from backend.engine.providers.core import TelaProvider
from backend.engine.tela_foundation import (
    artifact_meta_path,
    clamp_tela_vram_budget,
    clear_probe_cache,
    derive_tela_capabilities,
    is_tela_split_latent_upscaler,
    parse_tela_version,
    preflight_tela_config,
    probe_tela_runtime,
    read_tela_artifact_meta,
)

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


class _FakeSettingsRepo:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    async def get(self, key: str):
        if key == "tela":
            return SimpleNamespace(value=self._payload, revision=3)
        return None


class TelaFoundationTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_probe_cache()

    def test_version_and_capability_derivation(self) -> None:
        self.assertEqual(parse_tela_version("tela 0.5.25 (cu128)"), (0, 5, 25))
        self.assertEqual(parse_tela_version("v0.5.20-beta"), (0, 5, 20))
        self.assertIsNone(parse_tela_version("no version here"))

        caps_new = derive_tela_capabilities((0, 5, 25), "CUDA: ok\nFFmpeg: ok\ncodec_gazer: ok")
        self.assertTrue(caps_new["liteca"])
        self.assertTrue(caps_new["spectralSpeed"])
        self.assertTrue(caps_new["videoCodec"])
        self.assertTrue(caps_new["codecGazer"])
        self.assertTrue(caps_new["cudaOk"])
        self.assertTrue(caps_new["ffmpegOk"])

        caps_old = derive_tela_capabilities((0, 5, 20), "codec_gazer: missing")
        self.assertFalse(caps_old["liteca"])
        self.assertFalse(caps_old["spectralSpeed"])
        self.assertFalse(caps_old["codecGazer"])

    def test_check_tela_runs_real_probe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "tela.exe"
            exe.write_bytes(b"exe")
            models = root / "models"
            models.mkdir()
            repo = _FakeSettingsRepo(
                {
                    "enabled": True,
                    "executablePath": str(exe),
                    "modelsPath": str(models),
                    "device": 0,
                }
            )
            svc = SystemSettingsService(repo)  # type: ignore[arg-type]

            def fake_cli(args: list[str], *, timeout_seconds: float):
                if "--version" in args:
                    return 0, "tela v0.5.25"
                return 0, "CUDA: ok\nFFmpeg: ok\ncodec_gazer: ok"
            with patch("backend.engine.tela_foundation._run_cli_text", side_effect=fake_cli):
                result = asyncio.run(svc.check_tela())
            self.assertTrue(result["ready"])
            self.assertEqual(result["version"], "0.5.25")
            self.assertTrue(result["doctorOk"])
            self.assertTrue(result["capabilities"]["liteca"])
            self.assertNotIn("hardware", result)

    def test_l0_to_l3_preflight_single_source_of_truth(self) -> None:
        old_probe = {
            "version": "0.5.20",
            "capabilities": derive_tela_capabilities((0, 5, 20), "codec_gazer: missing"),
        }
        report_old = preflight_tela_config(
            {"role": "ref2va", "stepCache": "liteca", "spectral": "speed", "refTokens": "codec", "steps": 12},
            runtime_probe=old_probe,
        )
        self.assertFalse(report_old["ok"])
        err_codes = {(e["level"], e["code"]) for e in report_old["errors"]}
        self.assertIn(("L0", "TELA_VERSION_UNSUPPORTED"), err_codes)
        self.assertIn(("L0", "TELA_CAPABILITY_UNAVAILABLE"), err_codes)

        # L2 mutual exclusions
        rep_liteca_low = preflight_tela_config({"role": "ref2va", "stepCache": "liteca", "steps": 6})
        self.assertFalse(rep_liteca_low["ok"])
        self.assertEqual(rep_liteca_low["errors"][0]["level"], "L2")

        rep_dub_img = preflight_tela_config({"role": "image", "dub": True})
        self.assertFalse(rep_dub_img["ok"])
        self.assertEqual(rep_dub_img["errors"][0]["level"], "L2")

        # L2 distilled checkpoint high-steps warning + startupRestartFlags classification
        rep_distilled = preflight_tela_config(
            {"role": "ref2va", "qualityProfile": "anti_greasy", "steps": 25},
            checkpoint_name="ref2v_turbo_8step.safetensors",
        )
        self.assertTrue(rep_distilled["ok"])
        self.assertIn("quant", rep_distilled["startupRestartFlags"])
        self.assertTrue(any(w["code"] == "TELA_DISTILLED_HIGH_STEPS" for w in rep_distilled["warnings"]))

    def test_sidecar_artifact_ledger_and_reproduce_from(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "tela.exe"
            exe.write_bytes(b"exe")
            models = root / "models"
            for d in ("diffusion_models", "text_encoders", "vae", "loras"):
                (models / d).mkdir(parents=True)
            (models / "diffusion_models" / "h3_ref2va.safetensors").write_bytes(b"ckpt")
            (models / "text_encoders" / "qwen.safetensors").write_bytes(b"te")
            (models / "vae" / "video_vae.safetensors").write_bytes(b"vae")
            (models / "vae" / "audio_vae.safetensors").write_bytes(b"avae")

            settings_repo = _FakeSettingsRepo(
                {
                    "enabled": True,
                    "executablePath": str(exe),
                    "modelsPath": str(models),
                    "checkpoints": {"ref2va": "h3_ref2va.safetensors"},
                    "textEncoder": "qwen.safetensors",
                    "videoVae": "video_vae.safetensors",
                    "audioVae": "audio_vae.safetensors",
                    "serveEnabled": True,
                    "device": 0,
                }
            )
            serve = AsyncMock()
            serve.ensure_started = AsyncMock()
            serve.render_video = AsyncMock(return_value=MP4_BYTES)

            provider = TelaProvider(settings_repo=settings_repo, artifacts_root=root, serve_manager=serve)
            run_id = uuid4()
            ctx1 = ProviderContext(
                run_id=run_id,
                step_id="seg1",
                item_key="0",
                inputs={"prompt": "A cinematic shot", "seed": 7777, "size": "0.5mp", "frames": 49},
                config={"role": "ref2va", "qualityProfile": "fast", "steps": 14},
                cancel_event=asyncio.Event(),
            )
            out1 = asyncio.run(provider.execute(ctx1))
            self.assertEqual(out1.status, "completed")
            meta1 = out1.outputs["meta"]
            self.assertEqual(meta1["seed"], 7777)
            self.assertEqual(meta1["checkpoint"], "h3_ref2va.safetensors")
            self.assertEqual(meta1["effectiveConfig"]["stepCache"], "liteca")
            self.assertEqual(meta1["effectiveConfig"]["spectral"], "speed")
            self.assertIsInstance(meta1["elapsedMs"], int)

            first_file = root / str(run_id) / "outputs" / "media" / meta1["filename"]
            self.assertTrue(artifact_meta_path(first_file).is_file())
            disk_meta = read_tela_artifact_meta(first_file)
            self.assertIsNotNone(disk_meta)
            assert disk_meta is not None
            self.assertEqual(disk_meta["seed"], 7777)

            # Second run reproduces from first artifact, overriding only qualityProfile -> anti_greasy
            ctx2 = ProviderContext(
                run_id=run_id,
                step_id="seg1_refine",
                item_key="0",
                inputs={"prompt": "A cinematic shot"},
                config={"reproduceFrom": meta1["filename"], "qualityProfile": "anti_greasy", "stepCache": "off", "spectral": "off"},
                cancel_event=asyncio.Event(),
            )
            out2 = asyncio.run(provider.execute(ctx2))
            self.assertEqual(out2.status, "completed")
            meta2 = out2.outputs["meta"]
            self.assertEqual(meta2["seed"], 7777)
            self.assertEqual(meta2["size"], "0.5mp")
            self.assertEqual(meta2["frames"], 49)
            self.assertEqual(meta2["reproducedFrom"], meta1["filename"])
            self.assertEqual(meta2["effectiveConfig"]["videoVaeDecodeQuant"], "fp16")
            self.assertEqual(meta2["effectiveConfig"]["spark"], False)
    def test_preflight_rejects_split_latent_upscaler_with_context_windowing(self) -> None:
        split_cfg = {
            "role": "ref2va",
            "windowFrames": 245,
            "latentUpscaler": "h3_upscaler_lms_v0.1_fp32.safetensors:8+3:size=768x1344",
        }
        bad = preflight_tela_config(split_cfg, frames=277)
        self.assertFalse(bad["ok"])
        self.assertTrue(any(e["code"] == "TELA_INVALID_CONFIG" and "split" in e["message"] for e in bad["errors"]))

        ok_within_window = preflight_tela_config({**split_cfg, "windowFrames": 365}, frames=362)
        self.assertTrue(ok_within_window["ok"], ok_within_window["errors"])

        ok_denoise_window = preflight_tela_config(
            {"role": "ref2va", "windowFrames": 245, "latentUpscaler": "h3_upscaler_lms_v0.1_fp32.safetensors:denoise=0.3"},
            frames=277,
        )
        self.assertTrue(ok_denoise_window["ok"], ok_denoise_window["errors"])

        ok_image_role = preflight_tela_config(
            {"role": "image", "windowFrames": 245, "latentUpscaler": "x:8+3"},
            frames=277,
        )
        self.assertTrue(ok_image_role["ok"], ok_image_role["errors"])

    def test_is_tela_split_latent_upscaler_boundaries(self) -> None:
        for value in (None, "", "  ", "off", "OFF", "none", "h3_upscaler.safetensors", "h3:denoise=0.3",
                      "h3:split=0.5", "h3:1+2.5", "h3:0+3", "h3:8+0", "h3:8+3.5"):
            self.assertFalse(is_tela_split_latent_upscaler(value), value)
        for value in ("h3_upscaler.safetensors:8+3:size=768x1344", "model:8+3", "model:16+9:size=1024x1024"):
            self.assertTrue(is_tela_split_latent_upscaler(value), value)

    def test_provider_rejects_split_latent_upscaler_above_window_frames_before_submit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "tela.exe"
            exe.write_bytes(b"fake")
            models = root / "models"
            (models / "diffusion_models").mkdir(parents=True)
            (models / "diffusion_models" / "h3_ref2va.safetensors").write_bytes(b"ckpt")
            (models / "text_encoders").mkdir()
            (models / "text_encoders" / "qwen.safetensors").write_bytes(b"te")
            (models / "vae").mkdir()
            (models / "vae" / "vvae.safetensors").write_bytes(b"vv")
            (models / "vae" / "avae.safetensors").write_bytes(b"av")

            settings = {
                "enabled": True,
                "executablePath": str(exe),
                "modelsPath": str(models),
                "checkpoints": {"ref2va": "h3_ref2va.safetensors"},
                "textEncoder": "qwen.safetensors",
                "videoVae": "vvae.safetensors",
                "audioVae": "avae.safetensors",
                "serveEnabled": True,
            }
            settings_repo = AsyncMock()
            settings_repo = _FakeSettingsRepo(settings)
            serve = AsyncMock()
            serve.ensure_started = AsyncMock()
            serve.render_video = AsyncMock(return_value=MP4_BYTES)

            provider = TelaProvider(settings_repo=settings_repo, artifacts_root=root, serve_manager=serve)
            ctx = ProviderContext(
                run_id=uuid4(),
                step_id="seg_long",
                item_key="0",
                inputs={
                    "prompt": "A long cinematic shot",
                    "frames": 277,
                    "size": "576x1056",
                    "latent_upscaler": "h3_upscaler_lms_v0.1_fp32.safetensors:8+3:size=768x1344",
                },
                config={"role": "ref2va", "windowFrames": 245},
                cancel_event=asyncio.Event(),
            )
            out = asyncio.run(provider.execute(ctx))
            self.assertEqual(out.status, "failed")
            self.assertEqual(out.error_code, "TELA_INVALID_INPUT")
            self.assertFalse(out.outcome_unknown)
            serve.ensure_started.assert_not_awaited()
            serve.render_video.assert_not_awaited()



class TelaVramBudgetClampTests(unittest.TestCase):
    """预算档不得高于物理显存减 1024 MiB 的硬上限（只下修、不上调）。"""

    def test_clamps_to_nearest_lower_tier_below_physical_headroom(self) -> None:
        # RTX 5070 Ti 实测 16303 MiB；上限 15279 MiB -> 14gb（14336 MiB）
        self.assertEqual(clamp_tela_vram_budget("16gb", 16303), "14gb")
        # 恰好 16384 MiB：上限 15360 MiB，仍然低于 16gb 档 -> 14gb
        self.assertEqual(clamp_tela_vram_budget("16gb", 16384), "14gb")
        # 大显存不下调：上限 23552 MiB 容得下 16gb
        self.assertEqual(clamp_tela_vram_budget("16gb", 24576), "16gb")
        # 12gb 档在 16303 MiB 卡上安全，保持原值
        self.assertEqual(clamp_tela_vram_budget("12gb", 16303), "12gb")

    def test_tiny_gpu_falls_back_to_smallest_tier(self) -> None:
        # 6000 MiB 卡：上限 4976 MiB，比最小枚举档 6gb 还低。
        # 选择写死为最小可用档 "6gb"：枚举里没有更低档，不能返回不存在的值，
        # 也不能谎报探测失败（探测本身成功）。
        self.assertEqual(clamp_tela_vram_budget("16gb", 6000), "6gb")
        self.assertEqual(clamp_tela_vram_budget("8gb", 6000), "6gb")

    def test_never_raises_configured_budget(self) -> None:
        # 6gb 配置在 16GB 卡上仍是 6gb（只下修不上调）
        self.assertEqual(clamp_tela_vram_budget("6gb", 16303), "6gb")
        # 8gb 档在 8 GiB 卡上并不安全（上限 7168 MiB），必须下修
        self.assertEqual(clamp_tela_vram_budget("8gb", 8192), "6gb")

    def test_auto_unknown_and_probe_failure_keep_configured_value(self) -> None:
        self.assertEqual(clamp_tela_vram_budget("auto", 16303), "auto")
        self.assertEqual(clamp_tela_vram_budget("16gb", None), "16gb")
        self.assertEqual(clamp_tela_vram_budget("auto", None), "auto")
        self.assertEqual(clamp_tela_vram_budget("weird", 16303), "weird")


if __name__ == "__main__":
    unittest.main()
