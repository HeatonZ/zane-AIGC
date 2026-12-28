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

from scripts.test_backend_tela_serve import TelaProviderServeTests, _FakeServeManager


class H3NoneTests(unittest.IsolatedAsyncioTestCase):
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

    async def h3(self, data):
        manager = _FakeServeManager()
        async def render(prompt, **kwargs):
            manager.calls.append(("video", prompt, kwargs))
            return data
        manager.render_video = render
        provider = await self._provider(manager=manager)
        settings = await provider._settings_snapshot()
        models = Path(settings["modelsPath"])
        checkpoint = "minimax-h3-ref2va-nvfp4.safetensors"
        (models / "diffusion_models" / checkpoint).write_bytes(b"model")
        settings["checkpoints"].update(ref2va=checkpoint, fl2va=checkpoint)
        async def snapshot():
            return settings
        provider._settings_snapshot = snapshot
        return provider, manager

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

    async def test_explicit_generate_forced_rejected_before_start_or_receipt(self):
        for audio in ("generate", "forced", "GENERATE", "", True):
            provider, manager = await self.h3(self.video())
            result = await provider.execute(self._ctx("ref2va", inputs={"frames": 73, "audio": audio}))
            self.assertEqual(result.error_code, "H3_NATIVE_AUDIO_FORBIDDEN", str(audio))
            self.assertFalse(result.outcome_unknown)
            self.assertEqual(manager.calls, [])
            self.assertIsNone(self._marker())

    async def test_reproduction_merged_audio_cannot_bypass(self):
        provider, manager = await self.h3(self.video())
        # Exercise execute after reproduction parameter resolution, not manifest.
        with patch("backend.engine.providers.core.merge_reproduce_from_meta", return_value=(
            {"role": "ref2va"}, {"prompt": "cat", "frames": 73, "audio": "generate"}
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

    async def test_image_and_unidentified_video_are_unchanged(self):
        for role, inputs in (("image", {}), ("ref2va", {"frames": 73, "audio": "generate"})):
            self.run_id = uuid4()
            manager = _FakeServeManager()
            provider = await self._provider(manager=manager)
            result = await provider.execute(self._ctx(role, inputs=inputs))
            self.assertEqual(result.status, "completed", result.error_message)
            fields = manager.calls[-1][2]["fields"]
            self.assertEqual(fields.get("audio"), "none" if role == "image" else "generate")


if __name__ == "__main__":
    unittest.main()
