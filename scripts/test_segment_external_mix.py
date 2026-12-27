"""Public host export tests with real local CPU media. No GPU/model invocation."""
from __future__ import annotations

import asyncio
from hashlib import sha256
import json
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
import wave

from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import PackageExecution
from backend.core.errors import ApiError


class ExternalMixTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="zane-cpu-mix-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ffmpeg = shutil.which("ffmpeg")
        self.runs = {}
        self.assets = {}
        self.parent = SimpleNamespace(package_id="drama_studio", owner_user_id="owner")
        async def get_run(run_id, *, owner_scope):
            run = self.runs[run_id]
            if run.ownerUserId != owner_scope:
                raise ApiError(404, "OBJECT_NOT_FOUND", "not found")
            return run
        async def read_asset(asset_id, version, *, expected_kind, principal):
            asset = self.assets[asset_id]
            if asset["kind"] != expected_kind or principal.user_id != "owner":
                raise ApiError(404, "OBJECT_NOT_FOUND", "not found")
            return SimpleNamespace(content=asset["raw_bytes"], filename=asset["raw_filename_header"])
        async def upload(**kwargs):
            aid = f"asset-{len(self.assets)}"
            self.assets[aid] = kwargs
            return SimpleNamespace(reference={"assetId": aid, "assetVersion": 1, "previewUrl": f"/api/v1/self/assets/{aid}/versions/1/media"})
        self.runtime = PackageRuntime(None, SimpleNamespace(get_run=get_run),
            SimpleNamespace(upload_asset=upload, read_version_media_bytes=read_asset),
            SimpleNamespace(get_package_run=AsyncMock(return_value=self.parent)), data_dir=self.root)
        self.execution = PackageExecution("drama_studio", "parent", SimpleNamespace(user_id="owner"), "owner")

    def source(self, run_id, kind, seconds=1, audio=False, authenticated=True):
        suffix = ".wav" if kind == "audio" else ".mp4"
        path = self.root / "runs" / run_id / "outputs" / "media" / ("clip" + suffix)
        path.parent.mkdir(parents=True)
        cmd = [self.ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i"]
        if kind == "audio":
            cmd += [f"sine=frequency=631:sample_rate=48000:duration={seconds}", "-c:a", "pcm_s16le"]
        else:
            cmd += [f"color=c=blue:s=64x64:r=24:d={seconds}"]
            if audio:
                cmd += ["-f", "lavfi", "-i", f"sine=frequency=443:duration={seconds}", "-c:a", "aac"]
            else:
                cmd += ["-an"]
            cmd += ["-c:v", "libx264"]
        subprocess.run([*cmd, str(path)], check=True, capture_output=True)
        url = f"/api/v1/self/runs/{run_id}/media/{path.name}"
        self.runs[run_id] = SimpleNamespace(runId=run_id, status="completed", packageRunId="parent", ownerUserId="owner",
            workflow={"steps": [{"id": "gen", "capabilityId": "core.audiocpp_tts" if kind == "audio" else "core.tela",
                "outputs": [{"key": kind, "type": f"{kind}_list"}]}]},
            outputs=[{"key": "gen", "value": {kind: [url]}}])
        if kind == "audio" and authenticated:
            path.with_suffix(path.suffix + ".audio-source.json").write_text(json.dumps({
                "provider": "core.audiocpp_tts", "model": "cpu-fixture-model", "family": "ming3_tts",
                "runId": run_id, "stepId": "gen", "sha256": sha256(path.read_bytes()).hexdigest(), "durationSec": seconds,
                "textSha256": sha256("完整台词".encode()).hexdigest(),
            }))
        return url, path

    async def prepare(self, seconds=1, target=3, policy="reject", authenticated=True):
        url, path = self.source("voice", "audio", seconds, authenticated=authenticated)
        plan = {"kind": "segment-audio", "phase": "prepare", "targetDurationSec": target, "longAudioPolicy": policy,
            "tracks": [{"audio": url, "speaker": "A", "line": "完整台词", "runId": "voice"}]}
        return await self.runtime.write_export(plan, self.execution), path

    def pcm(self, data, suffix=".mp4"):
        path = self.root / ("decoded" + suffix)
        path.write_bytes(data)
        return subprocess.check_output([self.ffmpeg, "-v", "error", "-i", str(path), "-f", "s16le", "-ar", "48000", "-ac", "2", "-"])

    async def test_full_track_pad_mix_asset_and_no_original_audio(self):
        prepared, original = await self.prepare()
        url, raw = self.source("video", "video", 3)
        result = await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
            "clips": [{"runId": "video", "files": [url]}]}, self.execution)
        self.assertEqual(result["audioReceipt"]["rawAudioStreamCount"], 0)
        self.assertEqual(result["audioReceipt"]["sources"][0]["runId"], "voice")
        self.assertEqual(result["audioReceipt"]["sources"][0]["provider"], "core.audiocpp_tts")
        self.assertAlmostEqual(result["audioReceipt"]["durationSec"], 3, places=2)
        mixed = self.assets[result["ref"]["assetId"]]["raw_bytes"]
        pcm = struct.unpack("<" + "h" * (len(self.pcm(mixed)) // 2), self.pcm(mixed))
        self.assertGreater(max(abs(s) for s in pcm[:48000]), 100)
        self.assertLess(max(abs(s) for s in pcm[3 * 48000:]), 5)
        self.assertTrue(original.exists() and raw.exists())
        self.assertFalse(list((self.root / "package-exports" / "parent").glob(".segment-*")))

    async def test_long_before_h3_rejected_and_atempo_explicit(self):
        with self.assertRaises(ApiError) as caught:
            await self.prepare(seconds=4, target=3)
        self.assertEqual(caught.exception.code, "DIALOGUE_AUDIO_TOO_LONG")
        # No H3 run was submitted; test fixture only contains voice.
        self.assertEqual(set(self.runs), {"voice"})
        self.runs.clear()
        shutil.rmtree(self.root / "runs")
        prepared, _ = await self.prepare(seconds=4, target=3, policy="atempo")
        self.assertGreater(prepared["audioReceipt"]["atempoFactor"], 1)
        self.assertGreater(prepared["audioReceipt"]["beforeDurationSec"], 3)
        self.assertLessEqual(prepared["audioReceipt"]["afterDurationSec"], 3)

    async def test_client_source_is_not_authentication(self):
        with self.assertRaises(ApiError) as caught:
            await self.prepare(authenticated=False)
        self.assertEqual(caught.exception.code, "AUDIO_SOURCE_UNVERIFIED")

    async def test_sounding_raw_rejected_even_after_preparation(self):
        prepared, _ = await self.prepare()
        url, _ = self.source("video", "video", 3, audio=True)
        with self.assertRaises(ApiError) as caught:
            await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
                "clips": [{"runId": "video", "files": [url]}]}, self.execution)
        self.assertEqual(caught.exception.code, "H3_RAW_AUDIO_PRESENT")

    async def test_cancel_export_is_local_and_leaves_original(self):
        url, path = self.source("voice", "audio")
        execution = PackageExecution("drama_studio", "parent", self.execution.principal, "owner", is_cancel_requested=lambda: True)
        with self.assertRaises(ApiError) as caught:
            await self.runtime.write_export({"kind": "segment-audio", "phase": "prepare", "targetDurationSec": 3,
                "tracks": [{"audio": url, "runId": "voice", "line": "完整台词"}]}, execution)
        self.assertEqual(caught.exception.code, "RUN_CANCELLED")
        self.assertTrue(path.exists())

    async def test_real_dub_tracks_non_silent_onset_and_tail(self):
        video_url, _ = self.source("video", "video", 3)
        dub_url, _ = self.source("voice", "audio", 1)
        result = await self.runtime.write_export({"kind": "episode-video", "segments": [{"runId": "video", "files": [video_url]}],
            "keepOriginalAudio": False, "audioLimiter": False, "dubTracks": [{"audio": dub_url, "startSec": 0.5}]}, self.execution)
        data = (self.root / "package-exports" / "parent" / "episode.mp4").read_bytes()
        pcm = struct.unpack("<" + "h" * (len(self.pcm(data)) // 2), self.pcm(data))
        self.assertLess(max(abs(s) for s in pcm[:38000]), 5)
        self.assertGreater(max(abs(s) for s in pcm[60000:100000]), 100)
        self.assertLess(max(abs(s) for s in pcm[170000:]), 5)
        self.assertEqual(result["dubCount"], 1)

    async def test_dub_true_duration_cannot_be_lied_about_or_cut(self):
        video_url, _ = self.source("video", "video", 3)
        dub_url, _ = self.source("voice", "audio", 4)
        with self.assertRaises(ApiError) as caught:
            await self.runtime.write_export({"kind": "episode-video", "segments": [{"runId": "video", "files": [video_url]}],
                "dubTracks": [{"audio": dub_url, "startSec": 0, "durationSec": 1}]}, self.execution)
        self.assertEqual(caught.exception.code, "DIALOGUE_AUDIO_TOO_LONG")


if __name__ == "__main__":
    unittest.main()
