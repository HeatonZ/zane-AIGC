"""CPU-only provider final payload and replay gate; never starts Tela/GPU."""
from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import unittest
from uuid import uuid4
from unittest.mock import patch

from tests.test_backend_tela_serve import TelaProviderServeTests, _FakeServeManager
from backend.engine.tela_foundation import merge_reproduce_from_meta


class H3NoneTests(unittest.IsolatedAsyncioTestCase):
    NON_H3_CHECKPOINT = "10Eros_Max_8stepTurbo_v1.0_hybrid_nvfp4.safetensors"

    setUp = TelaProviderServeTests.setUp
    _provider = TelaProviderServeTests._provider
    _ctx = TelaProviderServeTests._ctx
    _media_path = TelaProviderServeTests._media_path
    _marker = TelaProviderServeTests._marker

    def video(self, *, audio=False):
        target = self.root / ("sound.mp4" if audio else "silent.mp4")
        cmd = [shutil.which("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=24:d=3"]
        if audio:
            cmd += ["-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:a", "aac"]
        else:
            cmd += ["-an"]
        subprocess.run([*cmd, "-c:v", "libx264", "-pix_fmt", "yuv420p", str(target)], check=True, capture_output=True)
        return target.read_bytes()

    async def h3(self, data, checkpoint="minimax-h3-ref2va-nvfp4.safetensors"):
        manager = _FakeServeManager()
        async def render(prompt, **kwargs):
            manager.calls.append(("video", prompt, kwargs))
            return data
        manager.render_video = render
        provider = await self._provider(manager=manager)
        settings = await provider._settings_snapshot()
        models = Path(settings["modelsPath"])
        (models / "diffusion_models" / checkpoint).write_bytes(b"model")
        settings["checkpoints"].update(ref2va=checkpoint, fl2va=checkpoint)
        async def snapshot():
            return settings
        provider._settings_snapshot = snapshot
        return provider, manager

    async def non_h3(self, data):
        return await self.h3(data, checkpoint=self.NON_H3_CHECKPOINT)

    async def test_default_final_serialized_payload_none_and_replay(self):
        provider, manager = await self.h3(self.video())
        ctx = self._ctx("ref2va", inputs={"frames": 73})
        result = await provider.execute(ctx)
        self.assertEqual(result.status, "completed", result.error_message)
        payload = json.loads(json.dumps(manager.calls[-1][2]["fields"]))
        self.assertEqual(payload.get("audio"), "none")
        self.assertEqual(result.outputs["meta"]["audio"], "none")
        self.assertEqual(result.outputs["meta"]["audioStreamCount"], 0)
        replay = await provider.execute(ctx)
        self.assertEqual(replay.status, "completed", replay.error_message)
        self.assertEqual(len(manager.calls), 2)

    async def test_invalid_audio_modes_rejected_before_start_or_receipt(self):
        for audio in ("forced", "GENERATE", "Native", "", True):
            provider, manager = await self.h3(self.video())
            result = await provider.execute(self._ctx("ref2va", inputs={"frames": 73, "audio": audio}))
            self.assertEqual(result.error_code, "H3_NATIVE_AUDIO_FORBIDDEN", str(audio))
            self.assertFalse(result.outcome_unknown)
            self.assertEqual(manager.calls, [])
            self.assertIsNone(self._marker())

    async def test_h3_native_and_legacy_generate_serialize_as_generate_and_record_native(self):
        for mode in ("native", "generate"):
            with self.subTest(mode=mode):
                self.run_id = uuid4()
                provider, manager = await self.h3(self.video(audio=True))
                ctx = self._ctx("ref2va", inputs={"frames": 73, "audio": mode})
                result = await provider.execute(ctx)
                self.assertEqual(result.status, "completed", result.error_message)
                self.assertEqual(manager.calls[-1][2]["fields"].get("audio"), "generate")
                self.assertEqual(result.outputs["meta"]["audio"], "native")
                self.assertEqual(result.outputs["meta"]["audioStreamCount"], 1)
                replay = await provider.execute(ctx)
                self.assertEqual(replay.status, "completed", replay.error_message)
                self.assertEqual(replay.outputs["meta"]["audio"], "native")
                self.assertEqual(replay.outputs["meta"]["audioStreamCount"], 1)
                self.assertEqual(len(manager.calls), 2)

    async def test_h3_native_silent_output_is_not_delivered(self):
        provider, manager = await self.h3(self.video())
        result = await provider.execute(self._ctx("ref2va", inputs={"frames": 73, "audio": "native"}))
        self.assertEqual(result.error_code, "H3_NATIVE_AUDIO_MISSING")
        self.assertEqual(result.status, "failed")
        self.assertFalse(self._media_path("mp4").exists())
        marker = self._marker()
        self.assertEqual(marker.get("state"), "submitting")
        self.assertNotIn("meta", marker)

    async def test_h3_native_replay_rejects_tampered_mode_meta(self):
        provider, manager = await self.h3(self.video(audio=True))
        ctx = self._ctx("ref2va", inputs={"frames": 73, "audio": "native"})
        self.assertEqual((await provider.execute(ctx)).status, "completed")
        media = self._media_path("mp4")
        meta_path = media.with_name(f"{media.name}.meta.json")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.update(audio="none", audioStreamCount=0)
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        marker = self._marker()
        marker["meta"] = meta
        (self.root / "runs" / str(self.run_id) / "tela" / self.slot / "receipt.json").write_text(
            json.dumps(marker), encoding="utf-8",
        )
        calls_before = len(manager.calls)
        replay = await provider.execute(ctx)
        self.assertEqual(replay.status, "failed")
        self.assertEqual(replay.error_code, "H3_NATIVE_AUDIO_FORBIDDEN")
        self.assertEqual(len(manager.calls), calls_before)

    async def test_h3_audio_references_rejected_for_none_and_allowed_for_native(self):
        self.run_id = uuid4()
        files_dir = self.root / "runs" / str(self.run_id) / "inputs" / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        voice = files_dir / "voice.wav"
        voice.write_bytes(b"RIFF1111WAVEfmt ")
        provider, manager = await self.h3(self.video())
        rejected = await provider.execute(self._ctx("ref2va", inputs={
            "frames": 73,
            "audio": "none",
            "audio_reference": {"items": [{"type": "path", "value": str(voice)}]},
        }))
        self.assertEqual(rejected.error_code, "H3_NATIVE_AUDIO_FORBIDDEN")
        self.assertEqual(manager.calls, [])
        self.assertIsNone(self._marker())

        self.run_id = uuid4()
        files_dir = self.root / "runs" / str(self.run_id) / "inputs" / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        voice2 = files_dir / "voice.wav"
        voice2.write_bytes(b"RIFF1111WAVEfmt ")
        provider2, manager2 = await self.h3(self.video(audio=True))
        allowed = await provider2.execute(self._ctx("ref2va", inputs={
            "frames": 73,
            "audio": "native",
            "audio_reference": {"items": [{"type": "path", "value": str(voice2)}]},
        }))
        self.assertEqual(allowed.status, "completed", allowed.error_message)
        fields = manager2.calls[-1][2]["fields"]
        self.assertEqual(fields.get("audio"), "generate")
        self.assertEqual(len(fields.get("refs") or []), 1)
        self.assertEqual(allowed.outputs["meta"]["audio"], "native")
        self.assertEqual(allowed.outputs["meta"]["audioStreamCount"], 1)

    async def test_reproduction_merged_invalid_audio_cannot_bypass(self):
        provider, manager = await self.h3(self.video())
        # Exercise execute after reproduction parameter resolution, not manifest.
        with patch("backend.engine.providers.tela.merge_reproduce_from_meta", return_value=(
            {"role": "ref2va"}, {"prompt": "cat", "frames": 73, "audio": "forced"}
        )):
            result = await provider.execute(self._ctx("ref2va", config={"reproduceFrom": {"filename": "old-pub"}}))
        self.assertEqual(result.error_code, "H3_NATIVE_AUDIO_FORBIDDEN")
        self.assertEqual(manager.calls, [])

    async def test_raw_with_audio_rejected_and_cannot_replay(self):
        provider, manager = await self.h3(self.video(audio=True))
        ctx = self._ctx("ref2va", inputs={"frames": 73, "audio": "none"})
        result = await provider.execute(ctx)
        self.assertEqual(result.error_code, "H3_RAW_AUDIO_PRESENT")
        self.assertEqual((await provider.execute(ctx)).status, "failed")
        self.assertEqual(len(manager.calls), 2)

    async def test_tampered_completed_receipt_with_audio_rejected(self):
        provider, manager = await self.h3(self.video())
        ctx = self._ctx("ref2va", inputs={"frames": 73})
        result = await provider.execute(ctx)
        self.assertEqual(result.status, "completed", result.error_message)
        data = self.video(audio=True)
        self._media_path("mp4").write_bytes(data)
        marker = self._marker()
        marker.update(sha256=sha256(data).hexdigest(), size=len(data))
        path = self.root / "runs" / str(self.run_id) / "tela" / self.slot / "receipt.json"
        path.write_text(json.dumps(marker))
        self.assertEqual((await provider.execute(ctx)).error_code, "H3_RAW_AUDIO_PRESENT")
        self.assertEqual(len(manager.calls), 2)

    def test_reproduce_meta_audio_is_inherited_only_for_video(self):
        base = {"kind": "video", "audio": "native", "effectiveConfig": {"role": "ref2va"}, "frames": 73}
        _config, inputs = merge_reproduce_from_meta({"role": "ref2va"}, {"prompt": "cat"}, base)
        self.assertEqual(inputs["audio"], "native")
        _config, inputs = merge_reproduce_from_meta(
            {"role": "ref2va"}, {"prompt": "cat", "audio": "none"}, base,
        )
        self.assertEqual(inputs["audio"], "none")
        _config, inputs = merge_reproduce_from_meta(
            {"role": "ref2va"}, {"prompt": "cat"}, {**base, "kind": "image"},
        )
        self.assertNotIn("audio", inputs)

    async def test_non_h3_explicit_none_probes_real_silent_video_and_writes_receipt(self):
        data = self.video()
        provider, manager = await self.non_h3(data)
        ctx = self._ctx("ref2va", inputs={"frames": 73, "audio": "none"})
        result = await provider.execute(ctx)
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(manager.calls[-1][2]["fields"].get("audio"), "none")
        self.assertEqual(result.outputs["meta"]["checkpoint"], self.NON_H3_CHECKPOINT)
        self.assertEqual(result.outputs["meta"]["audio"], "none")
        self.assertEqual(result.outputs["meta"]["audioStreamCount"], 0)
        self.assertEqual(self._media_path("mp4").read_bytes(), data)
        replay = await provider.execute(ctx)
        self.assertEqual(replay.status, "completed", replay.error_message)
        self.assertEqual(replay.outputs["meta"]["audio"], "none")
        self.assertEqual(replay.outputs["meta"]["audioStreamCount"], 0)
        self.assertEqual(len(manager.calls), 2)

    async def test_non_h3_explicit_none_with_native_audio_fails_without_none_receipt(self):
        provider, manager = await self.non_h3(self.video(audio=True))
        result = await provider.execute(self._ctx("ref2va", inputs={"frames": 73, "audio": "none"}))
        self.assertEqual(result.error_code, "TELA_NATIVE_AUDIO_PRESENT")
        self.assertEqual(result.status, "failed")
        self.assertFalse(self._media_path("mp4").exists())
        self.assertIsNone((self._marker() or {}).get("meta"))

    async def test_non_h3_reproduced_none_uses_final_serialized_fields(self):
        provider, manager = await self.non_h3(self.video())
        with patch("backend.engine.providers.tela.merge_reproduce_from_meta", return_value=(
            {"role": "ref2va"}, {"prompt": "cat", "frames": 73, "audio": "none"}
        )):
            result = await provider.execute(self._ctx("ref2va", config={"reproduceFrom": {"filename": "old-pub"}}))
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(manager.calls[-1][2]["fields"].get("audio"), "none")
        self.assertEqual(result.outputs["meta"]["audio"], "none")
        self.assertEqual(result.outputs["meta"]["audioStreamCount"], 0)

    async def test_non_h3_native_completes_with_generate_payload_and_native_meta(self):
        provider, manager = await self.non_h3(self.video(audio=True))
        ctx = self._ctx("ref2va", inputs={"frames": 73, "audio": "native"})
        result = await provider.execute(ctx)
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(manager.calls[-1][2]["fields"].get("audio"), "generate")
        self.assertEqual(result.outputs["meta"]["audio"], "native")
        self.assertEqual(result.outputs["meta"]["audioStreamCount"], 1)
        replay = await provider.execute(ctx)
        self.assertEqual(replay.status, "completed", replay.error_message)
        self.assertEqual(replay.outputs["meta"]["audio"], "native")
        self.assertEqual(replay.outputs["meta"]["audioStreamCount"], 1)
        self.assertEqual(len(manager.calls), 2)

    async def test_non_h3_native_silent_output_is_not_delivered(self):
        provider, manager = await self.non_h3(self.video())
        result = await provider.execute(self._ctx("ref2va", inputs={"frames": 73, "audio": "native"}))
        self.assertEqual(result.error_code, "H3_NATIVE_AUDIO_MISSING")
        self.assertEqual(result.status, "failed")
        self.assertFalse(self._media_path("mp4").exists())
        marker = self._marker()
        self.assertEqual(marker.get("state"), "submitting")
        self.assertNotIn("meta", marker)

    async def test_non_h3_native_replay_rejects_tampered_mode_meta(self):
        provider, manager = await self.non_h3(self.video(audio=True))
        ctx = self._ctx("ref2va", inputs={"frames": 73, "audio": "native"})
        self.assertEqual((await provider.execute(ctx)).status, "completed")
        media = self._media_path("mp4")
        meta_path = media.with_name(f"{media.name}.meta.json")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.update(audio="none", audioStreamCount=0)
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        marker = self._marker()
        marker["meta"] = meta
        (self.root / "runs" / str(self.run_id) / "tela" / self.slot / "receipt.json").write_text(
            json.dumps(marker), encoding="utf-8",
        )
        calls_before = len(manager.calls)
        replay = await provider.execute(ctx)
        self.assertEqual(replay.status, "failed")
        self.assertEqual(replay.error_code, "H3_NATIVE_AUDIO_FORBIDDEN")
        self.assertEqual(len(manager.calls), calls_before)

    async def test_non_h3_native_audio_reference_passes_through_as_generate(self):
        files_dir = self.root / "runs" / str(self.run_id) / "inputs" / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        voice = files_dir / "voice.wav"
        voice.write_bytes(b"RIFF1111WAVEfmt ")
        provider, manager = await self.non_h3(self.video(audio=True))
        result = await provider.execute(self._ctx("ref2va", inputs={
            "frames": 73,
            "audio": "native",
            "audio_reference": {"items": [{"type": "path", "value": str(voice)}]},
        }))
        self.assertEqual(result.status, "completed", result.error_message)
        fields = manager.calls[-1][2]["fields"]
        self.assertEqual(fields.get("audio"), "generate")
        self.assertEqual(len(fields.get("refs") or []), 1)
        self.assertEqual(result.outputs["meta"]["audio"], "native")
        self.assertEqual(result.outputs["meta"]["audioStreamCount"], 1)

    async def test_non_h3_generate_with_audio_reference_keeps_legacy_semantics(self):
        files_dir = self.root / "runs" / str(self.run_id) / "inputs" / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        voice = files_dir / "voice.wav"
        voice.write_bytes(b"RIFF1111WAVEfmt ")
        provider, manager = await self.non_h3(self.video())
        ctx = self._ctx("ref2va", inputs={
            "frames": 73,
            "audio": "generate",
            "audio_reference": {"items": [{"type": "path", "value": str(voice)}]},
        })
        result = await provider.execute(ctx)
        self.assertEqual(result.status, "completed", result.error_message)
        fields = manager.calls[-1][2]["fields"]
        self.assertEqual(fields.get("audio"), "generate")
        self.assertEqual(len(fields.get("refs") or []), 1)
        self.assertNotIn("audio", result.outputs["meta"])
        replay = await provider.execute(ctx)
        self.assertEqual(replay.status, "completed", replay.error_message)
        self.assertEqual(len(manager.calls), 2)

    async def test_non_h3_default_audio_does_not_claim_none(self):
        provider, manager = await self.non_h3(self.video())
        result = await provider.execute(self._ctx("ref2va", inputs={"frames": 73}))
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertNotIn("audio", manager.calls[-1][2]["fields"])
        self.assertNotIn("audio", result.outputs["meta"])
        self.assertNotIn("audioStreamCount", result.outputs["meta"])

    async def test_non_h3_explicit_none_unprobeable_video_has_no_none_receipt(self):
        provider, _ = await self.non_h3(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")
        result = await provider.execute(self._ctx("ref2va", inputs={"frames": 73, "audio": "none"}))
        self.assertEqual(result.error_code, "TELA_RAW_PROBE_FAILED")
        self.assertFalse(self._media_path("mp4").exists())
        self.assertIsNone((self._marker() or {}).get("meta"))

    async def test_non_h3_explicit_none_without_ffprobe_has_no_none_receipt(self):
        provider, _ = await self.non_h3(self.video())
        with patch.dict("os.environ", {"FFPROBE_PATH": ""}), patch("backend.engine.providers.tela.shutil.which", return_value=None):
            result = await provider.execute(self._ctx("ref2va", inputs={"frames": 73, "audio": "none"}))
        self.assertEqual(result.error_code, "TELA_RAW_PROBE_UNAVAILABLE")
        self.assertFalse(self._media_path("mp4").exists())
        self.assertIsNone((self._marker() or {}).get("meta"))

    async def test_image_and_unidentified_video_are_unchanged(self):
        for role, inputs, expected in (("image", {}, "none"), ("ref2va", {"frames": 73}, None)):
            self.run_id = uuid4()
            manager = _FakeServeManager()
            provider = await self._provider(manager=manager)
            result = await provider.execute(self._ctx(role, inputs=inputs))
            self.assertEqual(result.status, "completed", result.error_message)
            fields = manager.calls[-1][2]["fields"]
            self.assertEqual(fields.get("audio"), expected)

    async def test_forced_audio_ref2va_serializes_wav_records_sha_and_replays(self):
        for is_h3 in (True, False):
            with self.subTest(is_h3=is_h3):
                self.run_id = uuid4()
                files_dir = self.root / "runs" / str(self.run_id) / "inputs" / "files"
                files_dir.mkdir(parents=True, exist_ok=True)
                drive_wav = files_dir / "drive.wav"
                drive_bytes = b"RIFF0000WAVEfmt forced-drive-pcm"
                drive_wav.write_bytes(drive_bytes)
                expected_sha = sha256(drive_bytes).hexdigest()
                provider, manager = await (self.h3(self.video(audio=True)) if is_h3 else self.non_h3(self.video(audio=True)))
                ctx = self._ctx("ref2va", inputs={
                    "frames": 73,
                    "audio": "forced",
                    "audio_input": {"items": [{"type": "path", "value": str(drive_wav)}]},
                })
                result = await provider.execute(ctx)
                self.assertEqual(result.status, "completed", result.error_message)
                fields = manager.calls[-1][2]["fields"]
                self.assertEqual(fields.get("audio"), "forced")
                refs = fields.get("refs") or []
                self.assertEqual(len(refs), 1)
                self.assertTrue(str(refs[0]).startswith("data:audio/wav;base64,"))
                self.assertEqual(result.outputs["meta"]["audio"], "forced")
                self.assertEqual(result.outputs["meta"]["audioStreamCount"], 1)
                self.assertEqual(result.outputs["meta"]["forcedAudioInputSha256"], expected_sha)
                replay = await provider.execute(ctx)
                self.assertEqual(replay.status, "completed", replay.error_message)
                self.assertEqual(replay.outputs["meta"]["forcedAudioInputSha256"], expected_sha)
                self.assertEqual(len(manager.calls), 2)

    async def test_forced_audio_rejects_silent_output_and_tampered_drive_sha(self):
        self.run_id = uuid4()
        files_dir = self.root / "runs" / str(self.run_id) / "inputs" / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        drive_wav = files_dir / "drive.wav"
        drive_wav.write_bytes(b"RIFF0000WAVEfmt forced-drive-pcm")
        provider, manager = await self.h3(self.video(audio=False))
        res_silent = await provider.execute(self._ctx("ref2va", inputs={
            "frames": 73,
            "audio": "forced",
            "audio_input": {"items": [{"type": "path", "value": str(drive_wav)}]},
        }))
        self.assertEqual(res_silent.error_code, "H3_FORCED_AUDIO_MISSING")
        self.assertFalse(self._media_path("mp4").exists())

        self.run_id = uuid4()
        files_dir = self.root / "runs" / str(self.run_id) / "inputs" / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        drive_wav = files_dir / "drive.wav"
        drive_wav.write_bytes(b"RIFF0000WAVEfmt forced-drive-pcm")
        provider2, manager2 = await self.h3(self.video(audio=True))
        ctx = self._ctx("ref2va", inputs={
            "frames": 73,
            "audio": "forced",
            "audio_input": {"items": [{"type": "path", "value": str(drive_wav)}]},
        })
        self.assertEqual((await provider2.execute(ctx)).status, "completed")
        media = self._media_path("mp4")
        meta_path = media.with_name(f"{media.name}.meta.json")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["forcedAudioInputSha256"] = "0" * 64
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        marker = self._marker()
        marker["meta"] = meta
        (self.root / "runs" / str(self.run_id) / "tela" / self.slot / "receipt.json").write_text(
            json.dumps(marker), encoding="utf-8",
        )
        replay = await provider2.execute(ctx)
        self.assertEqual(replay.status, "failed")
        self.assertEqual(replay.error_code, "H3_NATIVE_AUDIO_FORBIDDEN")

    async def test_forced_audio_rejects_audio_reference(self):
        files_dir = self.root / "runs" / str(self.run_id) / "inputs" / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        drive_wav = files_dir / "drive.wav"
        drive_wav.write_bytes(b"RIFF0000WAVEfmt drive")
        ref_wav = files_dir / "voice_ref.wav"
        ref_wav.write_bytes(b"RIFF0000WAVEfmt ref")
        for is_h3 in (True, False):
            with self.subTest(is_h3=is_h3):
                provider, manager = await (self.h3(self.video(audio=True)) if is_h3 else self.non_h3(self.video(audio=True)))
                res = await provider.execute(self._ctx("ref2va", inputs={
                    "frames": 73,
                    "audio": "forced",
                    "audio_input": {"items": [{"type": "path", "value": str(drive_wav)}]},
                    "audio_reference": {"items": [{"type": "path", "value": str(ref_wav)}]},
                }))
                self.assertEqual(res.error_code, "H3_NATIVE_AUDIO_FORBIDDEN")
                self.assertEqual(manager.calls, [])


if __name__ == "__main__":
    unittest.main()
