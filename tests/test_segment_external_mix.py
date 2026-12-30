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
from backend.engine.tela_foundation import write_tela_artifact_meta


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
            run = self.runs.get(run_id)
            if run is None or run.ownerUserId != owner_scope:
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
        async def discard(asset_id, *, package_run_id, owner_user_id, project, expected_sha256, attempt):
            current = self.assets[asset_id]
            context = current.get("package_attempt") or {}
            if (current["owner_user_id"] != owner_user_id or current["project"] != project
                    or context.get("packageRunId") != package_run_id or context.get("token") != attempt
                    or sha256(current["raw_bytes"]).hexdigest() != expected_sha256):
                raise ApiError(409, "ASSET_SOURCE_UNVERIFIED", "not this attempt")
            del self.assets[asset_id]
        self.runtime = PackageRuntime(None, SimpleNamespace(get_run=get_run),
            SimpleNamespace(upload_asset=upload, read_version_media_bytes=read_asset, discard_package_upload=discard),
            SimpleNamespace(get_package_run=AsyncMock(return_value=self.parent)), data_dir=self.root)
        self.execution = PackageExecution("drama_studio", "parent", SimpleNamespace(user_id="owner"), "owner")

    def source(self, run_id, kind, seconds=1, audio=False, authenticated=True, checkpoint="minimax-h3-cpu-fixture.safetensors"):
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
        if kind == "video":
            write_tela_artifact_meta(path, {"provider": "core.tela", "audio": "none", "checkpoint": checkpoint,
                "filename": path.name, "sha256": sha256(path.read_bytes()).hexdigest()})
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

    async def test_non_h3_silent_receipt_is_accepted_by_external_mix(self):
        prepared, _ = await self.prepare()
        url, _ = self.source("video", "video", 3, checkpoint="10Eros_v1.safetensors")
        result = await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
            "clips": [{"runId": "video", "files": [url]}]}, self.execution)
        self.assertEqual(result["audioReceipt"]["h3Children"][0]["model"], "10Eros_v1.safetensors")
        self.assertEqual(result["audioReceipt"]["rawAudioStreamCount"], 0)

    async def test_non_h3_provider_receipt_flows_into_real_external_mix(self):
        from tests.test_h3_external_audio import H3NoneTests
        case = H3NoneTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.tmp.cleanup()
        case.root = self.root
        prepared, _ = await self.prepare()
        provider, _ = await case.non_h3(case.video())
        ctx = case._ctx("ref2va", inputs={"frames": 73, "audio": "none"})
        outcome = await provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        run_id = str(case.run_id)
        self.runs[run_id] = SimpleNamespace(runId=run_id, status="completed", packageRunId="parent", ownerUserId="owner",
            workflow={"steps": [{"id": "gen", "capabilityId": "core.tela", "outputs": [{"key": "result", "type": "video_list"}]}]},
            outputs=[{"key": "gen", "value": outcome.outputs}])
        video = outcome.outputs["result"]["items"][0]["locator"]["value"]
        result = await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
            "clips": [{"runId": run_id, "files": [video]}]}, self.execution)
        receipt = result["audioReceipt"]
        self.assertEqual(receipt["rawAudioStreamCount"], 0)
        self.assertEqual(receipt["mixedAudioStreamCount"], 1)
        self.assertEqual(receipt["h3Children"][0]["model"], case.NON_H3_CHECKPOINT)
        self.assertEqual(receipt["h3Children"][0]["rawSha256"], outcome.outputs["meta"]["sha256"])

    async def test_non_h3_generate_without_none_receipt_cannot_enter_external_mix(self):
        prepared, _ = await self.prepare()
        url, path = self.source("video", "video", 3, checkpoint="10Eros_v1.safetensors")
        meta = json.loads(path.with_name(path.name + ".meta.json").read_text())
        meta.pop("audio")
        write_tela_artifact_meta(path, meta)
        with self.assertRaises(ApiError) as error:
            await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
                "clips": [{"runId": "video", "files": [url]}]}, self.execution)
        self.assertEqual(error.exception.code, "H3_RAW_SOURCE_UNVERIFIED")

    async def test_lossless_mix_sample_equality_and_aac_correlation(self):
        prepared, original = await self.prepare()
        url, _ = self.source("video", "video", 3)
        result = await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
            "clips": [{"runId": "video", "files": [url]}]}, self.execution)
        receipt = result["audioReceipt"]
        actual = self.assets[receipt["losslessMixRef"]["assetId"]]["raw_bytes"]
        reference = self.root / "reference.wav"
        # Independently recreate the specified 48k/stereo PCM16 preparation then
        # unity gain, no delay, whole-duration pad, latency compensated limiter.
        stage = self.root / "stage.wav"
        subprocess.run([self.ffmpeg, "-v", "error", "-y", "-i", str(original), "-af",
            "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asetpts=PTS-STARTPTS", "-c:a", "pcm_s16le", str(stage)], check=True)
        subprocess.run([self.ffmpeg, "-v", "error", "-y", "-i", str(stage), "-af",
            "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,apad=whole_dur=3,alimiter=limit=0.794:attack=1:release=50:level=false:latency=true",
            "-c:a", "pcm_s16le", str(reference)], check=True)
        expected_pcm = self.pcm(reference.read_bytes(), ".wav")
        actual_pcm = self.pcm(actual, ".wav")
        self.assertEqual(actual_pcm, expected_pcm)
        mixed = self.assets[result["ref"]["assetId"]]["raw_bytes"]
        decoded = self.pcm(mixed)
        ref = struct.unpack("<" + "h" * (len(expected_pcm) // 2), expected_pcm)[::2]
        out = struct.unpack("<" + "h" * (len(decoded) // 2), decoded)[::2]
        # AAC is lossy: compare aligned PCM correlation and residual, never sha.
        best = None
        for delay in range(-64, 65):
            start = max(0, -delay)
            x = ref[start:45000]
            y = out[start + delay:45000 + delay]
            if len(x) != len(y):
                continue
            error = sum((a-b)**2 for a, b in zip(x, y)) / len(x)
            if best is None or error < best[0]:
                best = error, x, y, delay
        error, x, y, delay = best
        corr = sum(a*b for a, b in zip(x, y)) / (sum(a*a for a in x) * sum(b*b for b in y)) ** .5
        normalized_residual = error / (sum(a*a for a in x) / len(x))
        self.assertGreater(corr, .995)
        self.assertLess(normalized_residual, .01)
        self.assertLessEqual(abs(delay), 64)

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

    async def test_postprocessed_scene_keeps_original_h3_provenance(self):
        prepared, _ = await self.prepare()
        url, path = self.source("video", "video", 3)
        meta = json.loads(path.with_name("clip.mp4.meta.json").read_text())
        meta["filename"] = "clip.mp4"
        write_tela_artifact_meta(path, meta)
        postprocessed = path.with_name("processed.mp4")
        shutil.copyfile(path, postprocessed)
        result_url = url.replace("clip.mp4", "processed.mp4")
        self.runs["video"].outputs[0]["value"].update(meta=meta, video=[result_url])
        result = await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
            "clips": [{"runId": "video", "files": [result_url]}]}, self.execution)
        self.assertEqual(result["audioReceipt"]["h3Children"][0]["model"], "minimax-h3-cpu-fixture.safetensors")

    async def test_unknown_h3_provider_cannot_claim_source_via_plan(self):
        prepared, _ = await self.prepare()
        url, _ = self.source("video", "video", 3)
        self.runs["video"].workflow["steps"][0]["capabilityId"] = "core.code"
        with self.assertRaises(ApiError) as caught:
            await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
                "source": "core.tela", "clips": [{"runId": "video", "files": [url]}]}, self.execution)
        self.assertEqual(caught.exception.code, "H3_RAW_SOURCE_UNVERIFIED")

    async def test_cancel_export_is_local_and_leaves_original(self):
        url, path = self.source("voice", "audio")
        execution = PackageExecution("drama_studio", "parent", self.execution.principal, "owner", is_cancel_requested=lambda: True)
        with self.assertRaises(ApiError) as caught:
            await self.runtime.write_export({"kind": "segment-audio", "phase": "prepare", "targetDurationSec": 3,
                "tracks": [{"audio": url, "runId": "voice", "line": "完整台词"}]}, execution)
        self.assertEqual(caught.exception.code, "RUN_CANCELLED")
        self.assertTrue(path.exists())

    async def test_episode_ffmpeg_receives_this_execution_cancel_signal(self):
        from unittest.mock import patch
        video_url, original = self.source("video", "video", 3)
        flag = {"cancel": False}
        execution = PackageExecution("drama_studio", "parent", self.execution.principal, "owner", is_cancel_requested=lambda: flag["cancel"])
        from backend.domains.packages import episode_video_export as module
        native = module.run_process
        async def process(args, **kwargs):
            if str(args[0]).lower().endswith(("ffmpeg", "ffmpeg.exe")):
                event = kwargs.get("cancel_event")
                self.assertIsNotNone(event)
                flag["cancel"] = True
                await asyncio.wait_for(event.wait(), 1)
                raise ApiError(409, "RUN_CANCELLED", "cancelled this execution")
            return await native(args, **kwargs)
        with patch.object(module, "run_process", side_effect=process):
            with self.assertRaises(ApiError) as caught:
                await self.runtime.write_export({"kind": "episode-video", "segments": [{"runId": "video", "files": [video_url]}],
                    "keepOriginalAudio": False}, execution)
        self.assertEqual(caught.exception.code, "RUN_CANCELLED")
        self.assertTrue(original.exists())
        self.assertFalse(list((self.root / "package-exports" / "parent").glob(".nle-*")))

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

    async def test_user_sfx_is_mixed_and_source_claim_cannot_forge_audio_cpp_bgm(self):
        video_url, _ = self.source("video", "video", 3)
        _, audio = self.source("supplied", "audio", 1, authenticated=False)
        self.assets["supplied"] = {"raw_bytes": audio.read_bytes(), "raw_filename_header": "sfx.wav", "kind": "audio"}
        ref = {"assetId": "supplied", "assetVersion": 1}
        result = await self.runtime.write_export({"kind": "episode-video", "segments": [{"runId": "video", "files": [video_url]}],
            "sfxTracks": [{"audio": ref, "startSec": .5}]}, self.execution)
        self.assertEqual(result["sfxSources"][0]["source"], "user_supplied")
        data = (self.root / "package-exports" / "parent" / "episode.mp4").read_bytes()
        pcm = struct.unpack("<" + "h" * (len(self.pcm(data)) // 2), self.pcm(data))
        self.assertGreater(max(abs(s) for s in pcm[60000:100000]), 100)
        with self.assertRaises(ApiError) as caught:
            await self.runtime.write_export({"kind": "episode-video", "segments": [{"runId": "video", "files": [video_url]}],
                "bgmAudio": {**ref, "source": "audio.cpp"}}, self.execution)
        self.assertEqual(caught.exception.code, "AUDIO_SOURCE_UNVERIFIED")

    async def test_auto_sfx_request_is_not_silently_ignored_by_host(self):
        video_url, _ = self.source("video", "video", 3)
        with self.assertRaises(ApiError) as caught:
            await self.runtime.write_export({"kind": "episode-video", "segments": [{"runId": "video", "files": [video_url]}],
                "sfxTracks": [{"generate": True, "prompt": "slap"}]}, self.execution)
        self.assertEqual(caught.exception.code, "AUTO_SFX_UNSUPPORTED")

    async def test_dub_true_duration_cannot_be_lied_about_or_cut(self):
        video_url, _ = self.source("video", "video", 3)
        dub_url, _ = self.source("voice", "audio", 4)
        with self.assertRaises(ApiError) as caught:
            await self.runtime.write_export({"kind": "episode-video", "segments": [{"runId": "video", "files": [video_url]}],
                "dubTracks": [{"audio": dub_url, "startSec": 0, "durationSec": 1}]}, self.execution)
        self.assertEqual(caught.exception.code, "DIALOGUE_AUDIO_TOO_LONG")

    async def test_forced_audio_prepare_and_mix_strips_raw_and_preserves_lossless_audio(self):
        prepared, original = await self.prepare(seconds=1, target=3)
        receipt = prepared["audioReceipt"]
        self.assertIsNotNone(prepared.get("forcedAudioRef"))
        forced_bytes = self.assets[prepared["forcedAudioRef"]["assetId"]]["raw_bytes"]
        forced_sha = sha256(forced_bytes).hexdigest()
        self.assertEqual(receipt["forcedAudioSha256"], forced_sha)
        # Padded drive WAV must match target duration exactly (3.0s @ 48kHz stereo)
        forced_pcm = self.pcm(forced_bytes, ".wav")
        self.assertEqual(len(forced_pcm), 3 * 48000 * 2 * 2)

        url, raw_path = self.source("forced-vid", "video", 3, audio=True, checkpoint="10Eros_v1.safetensors")
        write_tela_artifact_meta(raw_path, {
            "provider": "core.tela",
            "audio": "forced",
            "forcedAudioInputSha256": forced_sha,
            "checkpoint": "10Eros_v1.safetensors",
            "filename": raw_path.name,
            "sha256": sha256(raw_path.read_bytes()).hexdigest(),
        })
        result = await self.runtime.write_export({
            "kind": "segment-audio",
            "phase": "mix",
            "ticket": prepared["ticket"],
            "clips": [{"runId": "forced-vid", "files": [url]}],
        }, self.execution)
        mixed_receipt = result["audioReceipt"]
        self.assertEqual(mixed_receipt["h3AudioMode"], "forced")
        self.assertEqual(mixed_receipt["rawAudioStreamCount"], 0)
        self.assertEqual(mixed_receipt["mixedAudioStreamCount"], 1)
        self.assertEqual(mixed_receipt["h3Children"][0]["audioMode"], "forced")
        self.assertEqual(mixed_receipt["h3Children"][0]["forcedAudioInputSha256"], forced_sha)
        self.assertEqual(mixed_receipt["h3Children"][0]["rawAudioStreamCount"], 1)
        # rawRef must be video-only (0 audio streams)
        raw_ref_bytes = self.assets[mixed_receipt["rawRef"]["assetId"]]["raw_bytes"]
        raw_ref_path = self.root / "check_raw_ref.mp4"
        raw_ref_path.write_bytes(raw_ref_bytes)
        probe_raw = json.loads(subprocess.check_output(
            [shutil.which("ffprobe"), "-v", "error", "-show_streams", "-of", "json", str(raw_ref_path)]
        ))
        self.assertEqual(sum(s.get("codec_type") == "audio" for s in probe_raw["streams"]), 0)
        # Lossless mix retains original audio.cpp energy in first 1s and silence after
        lossless_bytes = self.assets[mixed_receipt["losslessMixRef"]["assetId"]]["raw_bytes"]
        pcm = struct.unpack("<" + "h" * (len(self.pcm(lossless_bytes, ".wav")) // 2), self.pcm(lossless_bytes, ".wav"))
        self.assertGreater(max(abs(s) for s in pcm[:48000]), 100)
        self.assertLess(max(abs(s) for s in pcm[3 * 48000:]), 5)
        self.assertTrue(original.exists())

    async def test_forced_audio_mix_rejects_mismatched_sha(self):
        prepared, _ = await self.prepare(seconds=1, target=3)
        bad_sha_url, bad_sha_path = self.source("bad-sha", "video", 3, audio=True, checkpoint="10Eros_v1.safetensors")
        write_tela_artifact_meta(bad_sha_path, {
            "provider": "core.tela",
            "audio": "forced",
            "forcedAudioInputSha256": "f" * 64,
            "checkpoint": "10Eros_v1.safetensors",
            "filename": bad_sha_path.name,
            "sha256": sha256(bad_sha_path.read_bytes()).hexdigest(),
        })
        with self.assertRaises(ApiError) as err_sha:
            await self.runtime.write_export({
                "kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
                "clips": [{"runId": "bad-sha", "files": [bad_sha_url]}],
            }, self.execution)
        self.assertEqual(err_sha.exception.code, "H3_RAW_SOURCE_UNVERIFIED")

    async def test_forced_audio_mix_rejects_silent_raw(self):
        prepared, _ = await self.prepare(seconds=1, target=3)
        silent_url, silent_path = self.source("silent-forced", "video", 3, audio=False, checkpoint="10Eros_v1.safetensors")
        write_tela_artifact_meta(silent_path, {
            "provider": "core.tela",
            "audio": "forced",
            "forcedAudioInputSha256": prepared["audioReceipt"]["forcedAudioSha256"],
            "checkpoint": "10Eros_v1.safetensors",
            "filename": silent_path.name,
            "sha256": sha256(silent_path.read_bytes()).hexdigest(),
        })
        with self.assertRaises(ApiError) as err_silent:
            await self.runtime.write_export({
                "kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
                "clips": [{"runId": "silent-forced", "files": [silent_url]}],
            }, self.execution)
        self.assertEqual(err_silent.exception.code, "H3_FORCED_AUDIO_MISSING")

    async def test_prepare_accepts_1s_frame_grid_target_and_rejects_under_1s(self):
        prepared_1s, _ = await self.prepare(seconds=0.8, target=1.0)
        self.assertTrue(prepared_1s.get("ticket"))
        self.assertAlmostEqual(prepared_1s["audioReceipt"]["targetDurationSec"], 1.0, places=3)
        self.runs.clear()
        shutil.rmtree(self.root / "runs")
        prepared, _ = await self.prepare(seconds=1.0, target=1.625)
        self.assertTrue(prepared.get("ticket"))
        self.assertAlmostEqual(prepared["audioReceipt"]["targetDurationSec"], 1.625, places=3)
        self.runs.clear()
        shutil.rmtree(self.root / "runs")
        with self.assertRaises(ApiError) as err:
            await self.prepare(seconds=0.5, target=0.9)
        self.assertEqual(err.exception.code, "INVALID_EXPORT_PLAN")

    async def test_mix_accepts_1s_clip_and_rejects_sub_second_clip(self):
        prepared, _ = await self.prepare(seconds=0.8, target=1.0)
        url_ok, _ = self.source("video-1s", "video", 1.0)
        result = await self.runtime.write_export(
            {"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
             "clips": [{"runId": "video-1s", "files": [url_ok]}]},
            self.execution,
        )
        self.assertAlmostEqual(result["audioReceipt"]["durationSec"], 1.0, places=1)
        self.runs.clear()
        shutil.rmtree(self.root / "runs")
        prepared_short, _ = await self.prepare(seconds=0.8, target=1.0)
        url_bad, _ = self.source("video-half", "video", 0.5)
        with self.assertRaises(ApiError) as err:
            await self.runtime.write_export(
                {"kind": "segment-audio", "phase": "mix", "ticket": prepared_short["ticket"],
                 "clips": [{"runId": "video-half", "files": [url_bad]}]},
                self.execution,
            )
        self.assertEqual(err.exception.code, "INVALID_EXPORT_SOURCE")


if __name__ == "__main__":
    unittest.main()
