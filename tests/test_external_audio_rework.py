"""PR357 rework: public host contracts, measured CPU audio, no GPU."""
from __future__ import annotations

import asyncio
from hashlib import sha256
import json
from pathlib import Path
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from backend.core.errors import ApiError
from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import PackageExecution

import tests.test_segment_external_mix as fixtures


class HostTicketTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.ExternalMixTests.setUp
    source = fixtures.ExternalMixTests.source
    prepare = fixtures.ExternalMixTests.prepare
    pcm = fixtures.ExternalMixTests.pcm

    async def test_cancel_racing_completed_child_poll_never_delivers_stale_success(self):
        flag = {"cancel": False}
        cancelled = []
        async def submit(request, **kwargs):
            return SimpleNamespace(runId=request.runId, sceneId=request.sceneId, status="running")
        async def poll(run_id, **kwargs):
            flag["cancel"] = True
            return SimpleNamespace(runId=run_id, sceneId="video", status="completed", error=None,
                snapshot={}, workflow={"steps": [], "outputs": []}, outputs=[])
        async def cancel(run_id, request, **kwargs):
            cancelled.append((run_id, kwargs["owner_scope"]))
        runtime = PackageRuntime(None, SimpleNamespace(submit_run=submit, get_run=poll, cancel_run=cancel),
            SimpleNamespace(), SimpleNamespace(), data_dir=self.root)
        runtime._workflow = AsyncMock(return_value=(1, "legacy", {"inputs": [], "steps": []}))
        execution = PackageExecution("drama_studio", "parent", None, "owner", is_cancel_requested=lambda: flag["cancel"])
        with self.assertRaises(ApiError) as error:
            await runtime.run_scene({"sceneId": "video", "versionId": "latest"}, {"inputValues": {}}, execution)
        self.assertEqual(error.exception.code, "RUN_CANCELLED")
        self.assertEqual(len(cancelled), 1)
        self.assertEqual(cancelled[0][1], "owner")

    async def test_run_scene_cancels_running_voice_or_h3_child(self):
        cancelled, flag = [], {"value": False}
        run = SimpleNamespace(runId="child", sceneId="voice_audiocpp_tts", status="running",
            error=None, snapshot={}, ownerUserId="owner", packageRunId="parent")
        async def submit(request, **_kwargs):
            run.runId = request.runId
            return run
        async def get_run(run_id, *, owner_scope):
            flag["value"] = True
            return SimpleNamespace(**{**run.__dict__, "status": "running"})
        async def cancel_run(run_id, request, *, owner_scope):
            cancelled.append((run_id, owner_scope))
        runtime = PackageRuntime(None, SimpleNamespace(submit_run=submit, get_run=get_run, cancel_run=cancel_run),
            SimpleNamespace(), SimpleNamespace(get_package_run=AsyncMock()), data_dir=self.root)
        async def workflow(_entry):
            return 1, "pub", {"inputs": [], "steps": []}
        runtime._workflow = workflow
        execution = PackageExecution("drama_studio", "parent", SimpleNamespace(user_id="owner"), "owner",
            is_cancel_requested=lambda: flag["value"])
        with self.assertRaises(ApiError) as error:
            await runtime.run_scene({"sceneId": "voice_audiocpp_tts", "versionId": "latest"}, {"inputValues": {}}, execution)
        self.assertEqual(error.exception.code, "RUN_CANCELLED")
        self.assertEqual([owner for _run_id, owner in cancelled], ["owner"])
        self.assertEqual(cancelled[0][0], run.runId)
        self.assertTrue(flag["value"])

    async def mixed(self):
        prepared, _ = await self.prepare()
        raw_url, _ = self.source("video", "video", 3)
        result = await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
            "clips": [{"runId": "video", "files": [raw_url]}]}, self.execution)
        segment = {"runId": "video", "files": [result["file"]], "audioMode": "external",
            "audioTicket": {"packageRunId": "parent", "ticket": prepared["ticket"], "dialogueFingerprint": result["audioReceipt"]["dialogueFingerprint"]}}
        return prepared, result, segment

    async def test_host_verified_mixed_survives_assembly_global_mute_and_no_redub(self):
        _, mixed, segment = await self.mixed()
        execution = PackageExecution("drama_studio", "assembly", self.execution.principal, "owner")
        result = await self.runtime.write_export({"kind": "episode-video", "keepOriginalAudio": False,
            "segments": [segment]}, execution)
        pcm = self.pcm((self.root / "package-exports" / "assembly" / "episode.mp4").read_bytes())
        samples = struct.unpack("<" + "h" * (len(pcm) // 2), pcm)
        self.assertGreater(max(abs(v) for v in samples[1000:48000]), 100)
        self.assertEqual(result["clipAudio"][0]["mode"], "mixed")
        self.assertEqual(result["clipAudio"][0]["fingerprint"], mixed["audioReceipt"]["dialogueFingerprint"])
        dub_url, _ = self.source("dub", "audio", .8)
        with self.assertRaises(ApiError) as error:
            await self.runtime.write_export({"kind": "episode-video", "segments": [segment],
                "dubTracks": [{"audio": dub_url, "startSec": .5}]}, execution)
        self.assertEqual(error.exception.code, "DUPLICATE_DIALOGUE")

    async def test_ticket_fingerprint_bytes_owner_and_client_flag_are_not_trusted(self):
        _, mixed, segment = await self.mixed()
        execution = PackageExecution("drama_studio", "assembly", self.execution.principal, "owner")
        for mutation in ("fingerprint", "ticket", "bytes", "flag", "package"):
            forged = json.loads(json.dumps(segment))
            if mutation == "fingerprint":
                forged["audioTicket"]["dialogueFingerprint"] = "wrong"
            elif mutation == "ticket":
                forged["audioTicket"]["ticket"] = "f" * 32
            elif mutation == "bytes":
                raw_url = "/api/v1/self/runs/video/media/clip.mp4"
                forged["files"] = [raw_url]
            elif mutation == "flag":
                del forged["audioTicket"]
                forged["mixedAudioVerified"] = True
            else:
                forged["audioTicket"]["packageRunId"] = "other-package"
            with self.subTest(mutation=mutation), self.assertRaises(ApiError):
                await self.runtime.write_export({"kind": "episode-video", "segments": [forged]}, execution)
        foreign = PackageExecution("drama_studio", "assembly", self.execution.principal, "other-owner")
        with self.assertRaises(ApiError):
            await self.runtime.write_export({"kind": "episode-video", "segments": [segment]}, foreign)
        self.assertTrue(self.assets[mixed["ref"]["assetId"]]["raw_bytes"])

    async def test_ticket_cleanup_is_owner_scoped_and_never_deletes_committed_history(self):
        prepared, original = await self.prepare()
        receipt_path = self.root / "package-exports" / "parent" / f"audio-{prepared['ticket']}.json"
        track_path = self.root / "package-exports" / "parent" / f"audio-{prepared['ticket']}.wav"
        self.assertTrue(receipt_path.is_file() and track_path.is_file())
        foreign = PackageExecution("drama_studio", "parent", self.execution.principal, "other-owner")
        with self.assertRaises(ApiError):
            await self.runtime.write_export({"kind": "segment-audio", "phase": "cleanup",
                "ticket": prepared["ticket"]}, foreign)
        self.assertTrue(receipt_path.is_file())
        result = await self.runtime.write_export({"kind": "segment-audio", "phase": "cleanup",
            "ticket": prepared["ticket"]}, self.execution)
        self.assertTrue(result["cleaned"])
        self.assertFalse(receipt_path.exists() or track_path.exists())
        self.assertTrue(original.exists())
        prepared2 = await self.runtime.write_export({"kind": "segment-audio", "phase": "prepare", "targetDurationSec": 3,
            "tracks": [{"audio": "/api/v1/self/runs/voice/media/clip.wav", "runId": "voice", "speaker": "A", "line": "完整台词"}]}, self.execution)
        raw_url, _ = self.source("video", "video", 3)
        await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared2["ticket"],
            "clips": [{"runId": "video", "files": [raw_url]}]}, self.execution)
        with self.assertRaises(ApiError) as error:
            await self.runtime.write_export({"kind": "segment-audio", "phase": "cleanup",
                "ticket": prepared2["ticket"]}, self.execution)
        self.assertEqual(error.exception.code, "AUDIO_TICKET_COMMITTED")

    async def test_cancelled_prepare_discards_this_attempt_but_keeps_committed_mixed(self):
        # Break caught: a cancellation after the upload's DB write used to leave
        # a new WAV, ticket and asset although the caller received RUN_CANCELLED.
        from backend.domains.assets.repo import MemoryAssetRepo
        from backend.domains.assets.service import AssetService
        repo = MemoryAssetRepo()
        blob_root = self.root / "assets"
        assets = AssetService(repo, blob_root=blob_root)
        self.runtime._assets = assets
        committed, _ = await self.prepare()
        raw_url, _ = self.source("video", "video", 3)
        mixed = await self.runtime.write_export({"kind": "segment-audio", "phase": "mix",
            "ticket": committed["ticket"], "clips": [{"runId": "video", "files": [raw_url]}]}, self.execution)
        before_files = {path: sha256(path.read_bytes()).hexdigest() for path in blob_root.rglob("*") if path.is_file()}
        before_count = await repo.count_assets()
        attempted = []
        flag = {"cancel": False}
        execution = PackageExecution("drama_studio", "parent", self.execution.principal, "owner",
            is_cancel_requested=lambda: flag["cancel"])
        persist = repo.upsert_uploaded_asset
        async def cancel_after_persist(**kwargs):
            saved = await persist(**kwargs)
            attempted.append((saved.asset_id, kwargs["version_record"]["filename"]))
            flag["cancel"] = True
            return saved
        repo.upsert_uploaded_asset = cancel_after_persist
        with self.assertRaises(ApiError) as error:
            await self.runtime.write_export({"kind": "segment-audio", "phase": "prepare", "targetDurationSec": 3,
                "tracks": [{"audio": "/api/v1/self/runs/voice/media/clip.wav", "runId": "voice", "line": "完整台词"}]}, execution)
        self.assertEqual(error.exception.code, "RUN_CANCELLED")
        self.assertEqual(len(attempted), 1)
        asset_id, filename = attempted[0]
        ticket = filename.removeprefix("audio-").removesuffix(".wav")
        self.assertEqual(len(ticket), 32)
        self.assertFalse((self.root / "package-exports" / "parent" / f"audio-{ticket}.json").exists())
        self.assertFalse((self.root / "package-exports" / "parent" / f"audio-{ticket}.wav").exists())
        self.assertIsNone(await repo.get_asset(asset_id))
        self.assertEqual(before_count, await repo.count_assets())
        after_files = {path: sha256(path.read_bytes()).hexdigest() for path in blob_root.rglob("*") if path.is_file()}
        self.assertEqual(before_files, after_files)
        self.assertIsNotNone(await repo.get_asset(mixed["ref"]["assetId"]))
        self.assertTrue((self.root / "package-exports" / "parent" / f"audio-{committed['ticket']}.json").is_file())
        self.assertFalse(list((self.root / "package-exports" / "parent").glob(".segment-*")))

    async def test_task_cancel_while_asset_upload_is_pending_learns_and_rolls_back_receipt(self):
        from backend.domains.assets.repo import MemoryAssetRepo
        from backend.domains.assets.service import AssetService
        repo = MemoryAssetRepo()
        blobs = self.root / "assets"
        self.runtime._assets = AssetService(repo, blob_root=blobs)
        audio, original = self.source("voice", "audio")
        persisted, release = asyncio.Event(), asyncio.Event()
        native = repo.upsert_uploaded_asset
        async def pending_commit(**kwargs):
            result = await native(**kwargs)
            persisted.set()
            await release.wait()
            return result
        repo.upsert_uploaded_asset = pending_commit
        task = asyncio.create_task(self.runtime.write_export({"kind": "segment-audio", "phase": "prepare",
            "targetDurationSec": 3, "tracks": [{"audio": audio, "runId": "voice", "line": "完整台词"}]}, self.execution))
        try:
            await asyncio.wait_for(persisted.wait(), 2)
            task.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(await repo.count_assets(), 0)
        self.assertFalse([p for p in blobs.rglob("*") if p.is_file()])
        self.assertFalse(list((self.root / "package-exports" / "parent").glob("audio-*")))
        self.assertFalse(list((self.root / "package-exports" / "parent").glob(".segment-*")))
        self.assertTrue(original.is_file())

    async def test_cancelled_mix_discards_new_assets_and_ticket_not_committed_history(self):
        from backend.domains.assets.repo import MemoryAssetRepo
        from backend.domains.assets.service import AssetService
        repo = MemoryAssetRepo()
        blob_root = self.root / "assets"
        self.runtime._assets = AssetService(repo, blob_root=blob_root)
        old, _ = await self.prepare()
        raw_url, raw = self.source("video", "video", 3)
        await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": old["ticket"],
            "clips": [{"runId": "video", "files": [raw_url]}]}, self.execution)
        old_count = await repo.count_assets()
        old_files = {path: sha256(path.read_bytes()).hexdigest() for path in blob_root.rglob("*") if path.is_file()}
        prepared = await self.runtime.write_export({"kind": "segment-audio", "phase": "prepare", "targetDurationSec": 3,
            "tracks": [{"audio": "/api/v1/self/runs/voice/media/clip.wav", "runId": "voice", "line": "完整台词"}]}, self.execution)
        flag = {"cancel": False}
        execution = PackageExecution("drama_studio", "parent", self.execution.principal, "owner",
            is_cancel_requested=lambda: flag["cancel"])
        persist = repo.upsert_uploaded_asset
        async def cancel_after_mixed_persist(**kwargs):
            saved = await persist(**kwargs)
            if kwargs["name"] == "audio.cpp外轨成片":
                flag["cancel"] = True
            return saved
        repo.upsert_uploaded_asset = cancel_after_mixed_persist
        with self.assertRaises(ApiError) as error:
            await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
                "clips": [{"runId": "video", "files": [raw_url]}]}, execution)
        self.assertEqual(error.exception.code, "RUN_CANCELLED")
        self.assertEqual(await repo.count_assets(), old_count)
        self.assertEqual(old_files, {path: sha256(path.read_bytes()).hexdigest() for path in blob_root.rglob("*") if path.is_file()})
        self.assertFalse((self.root / "package-exports" / "parent" / f"audio-{prepared['ticket']}.json").exists())
        self.assertTrue((self.root / "package-exports" / "parent" / f"audio-{old['ticket']}.json").exists())
        self.assertTrue(raw.is_file())
        self.assertTrue((self.root / "runs" / "voice" / "outputs" / "media" / "clip.wav").is_file())
        self.assertFalse(list((self.root / "package-exports" / "parent").glob(".segment-*")))

    async def test_cancel_during_keyframe_upload_discards_all_new_assets(self):
        # Break caught: cancelling derived QC used to leave its image uploads
        # and a committed-looking receipt despite failing the segment export.
        from backend.domains.assets.repo import MemoryAssetRepo
        from backend.domains.assets.service import AssetService
        repo = MemoryAssetRepo()
        blobs = self.root / "assets"
        self.runtime._assets = AssetService(repo, blob_root=blobs)
        prepared, original = await self.prepare()
        raw_url, raw = self.source("video", "video", 3)
        flag = {"cancel": False}
        execution = PackageExecution("drama_studio", "parent", self.execution.principal, "owner",
            is_cancel_requested=lambda: flag["cancel"])
        persist = repo.upsert_uploaded_asset
        async def cancel_after_image(**kwargs):
            saved = await persist(**kwargs)
            if kwargs["kind"] == "image":
                flag["cancel"] = True
            return saved
        repo.upsert_uploaded_asset = cancel_after_image
        with self.assertRaises(ApiError) as error:
            await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
                "clips": [{"runId": "video", "files": [raw_url]}]}, execution)
        self.assertEqual(error.exception.code, "RUN_CANCELLED")
        self.assertTrue(flag["cancel"])
        self.assertEqual(await repo.count_assets(), 0)
        self.assertFalse([p for p in blobs.rglob("*") if p.is_file()])
        self.assertFalse((self.root / "package-exports" / "parent" / f"audio-{prepared['ticket']}.json").exists())
        self.assertFalse(list((self.root / "package-exports" / "parent").glob(".keyframes-*")))
        self.assertTrue(original.is_file() and raw.is_file())

    async def test_reusing_committed_ticket_cannot_create_a_second_mix(self):
        prepared, mixed, _ = await self.mixed()
        before = {key: value["raw_bytes"] for key, value in self.assets.items()}
        with self.assertRaises(ApiError) as error:
            await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
                "clips": [{"runId": "video", "files": ["/api/v1/self/runs/video/media/clip.mp4"]}]}, self.execution)
        self.assertEqual(error.exception.code, "AUDIO_TICKET_COMMITTED")
        self.assertEqual(before, {key: value["raw_bytes"] for key, value in self.assets.items()})
        self.assertTrue(self.assets[mixed["ref"]["assetId"]]["raw_bytes"])

    async def test_concurrent_mix_of_one_ticket_has_only_one_committed_result(self):
        prepared, _ = await self.prepare()
        raw_url, _ = self.source("video", "video", 3)
        plan = {"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
            "clips": [{"runId": "video", "files": [raw_url]}]}
        results = await asyncio.gather(self.runtime.write_export(plan, self.execution),
            self.runtime.write_export(plan, self.execution), return_exceptions=True)
        self.assertEqual(sum(isinstance(result, dict) for result in results), 1)
        errors = [result for result in results if isinstance(result, ApiError)]
        self.assertEqual([error.code for error in errors], ["AUDIO_TICKET_COMMITTED"])
        receipt = json.loads((self.root / "package-exports" / "parent" / f"audio-{prepared['ticket']}.json").read_text())
        mixed_id = receipt["mixedRef"]["assetId"]
        self.assertTrue(self.assets[mixed_id]["raw_bytes"])
        self.assertEqual(sum(value["name"] == "audio.cpp外轨成片" for value in self.assets.values()), 1)

    async def test_multi_speaker_gap_gain_duration_and_tail_are_measured(self):
        first, _ = self.source("speaker-a", "audio", 1)
        second, _ = self.source("speaker-b", "audio", 1)
        plan = {"kind": "segment-audio", "phase": "prepare", "targetDurationSec": 3,
            "trackGapSec": .25, "trackGainDb": -6, "longAudioPolicy": "reject", "tracks": [
                {"audio": first, "runId": "speaker-a", "speaker": "A", "line": "完整台词"},
                {"audio": second, "runId": "speaker-b", "speaker": "B", "line": "完整台词"},
            ]}
        result = await self.runtime.write_export(plan, self.execution)
        receipt = result["audioReceipt"]
        self.assertAlmostEqual(receipt["beforeDurationSec"], 2.25, places=3)
        self.assertAlmostEqual(receipt["afterDurationSec"], 2.25, places=3)
        self.assertEqual([round(s["startSec"], 3) for s in receipt["sources"]], [0.0, 1.25])
        self.assertEqual(receipt["gainDb"], -6)
        self.assertEqual(receipt["trackGapSec"], .25)
        self.assertEqual(receipt["sampleRate"], 48000)
        self.assertIn("apad", receipt["pad"])
        self.assertIn("alimiter", receipt["limiter"])
        self.assertEqual(len(receipt["sources"]), 2)
        track = self.assets[receipt["trackRef"]["assetId"]]["raw_bytes"]
        samples = struct.unpack("<" + "h" * (len(self.pcm(track, ".wav")) // 2), self.pcm(track, ".wav"))
        self.assertGreater(max(abs(v) for v in samples[3000:40000]), 100)
        self.assertGreater(max(abs(v) for v in samples[120000:135000]), 100)

    async def test_detect_speech_end_and_probe_prepare_and_voice_polish(self):
        import shutil
        import subprocess
        from backend.domains.packages.segment_audio import detect_speech_end

        ffmpeg = shutil.which("ffmpeg")
        self.assertIsNotNone(ffmpeg)
        wav = self.root / "tail_silence.wav"
        # 1.0s active tone + 1.5s trailing silence = 2.5s total
        subprocess.run(
            [
                ffmpeg, "-nostdin", "-v", "error", "-y",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1.0",
                "-af", "apad=whole_dur=2.5",
                "-c:a", "pcm_s16le", str(wav),
            ],
            check=True,
            capture_output=True,
        )
        speech_end = await detect_speech_end(ffmpeg, wav, 2.5)
        self.assertGreaterEqual(speech_end, 0.85)
        self.assertLessEqual(speech_end, 1.15)

        # Verify _mix applies broadcast voice polish (highpass + acompressor + alimiter)
        first, _ = self.source("polished-a", "audio", 1)
        prepared = await self.runtime.write_export(
            {
                "kind": "segment-audio",
                "phase": "prepare",
                "targetDurationSec": 3,
                "tracks": [{"audio": first, "runId": "polished-a", "speaker": "A", "line": "完整台词"}],
            },
            self.execution,
        )
        self.assertIn("speechEndSec", prepared["audioReceipt"])
        self.assertGreater(prepared["audioReceipt"]["speechEndSec"], 0)
        url, _raw = self.source("polished-v", "video", 3)
        mixed = await self.runtime.write_export(
            {
                "kind": "segment-audio",
                "phase": "mix",
                "ticket": prepared["ticket"],
                "clips": [{"runId": "polished-v", "files": [url]}],
            },
            self.execution,
        )
        # Verify losslessMixRef stays bit-exact (voice polish lives in episode_compose master stage)
        mix_filter = mixed["audioReceipt"]["mixFilter"]
        self.assertIn("alimiter=", mix_filter)
        self.assertNotIn("acompressor=", mix_filter)

    async def test_lead_in_preroll_shifts_start_and_clamps_tight_target(self):
        first, _ = self.source("leadin-a", "audio", 1)
        prepared = await self.runtime.write_export(
            {
                "kind": "segment-audio",
                "phase": "prepare",
                "targetDurationSec": 3,
                "leadInSec": 0.25,
                "tracks": [{"audio": first, "runId": "leadin-a", "speaker": "A", "line": "完整台词"}],
            },
            self.execution,
        )
        rc = prepared["audioReceipt"]
        self.assertAlmostEqual(rc["leadInSec"], 0.25, places=3)
        self.assertAlmostEqual(rc["sources"][0]["startSec"], 0.25, places=3)
        self.assertAlmostEqual(rc["beforeDurationSec"], 1.25, places=3)
        self.assertGreaterEqual(rc["speechEndSec"], 0.25)

        # Tight target (1.05s for a 1.0s clip) clamps leadInSec cleanly without rejecting
        clamped = await self.runtime.write_export(
            {
                "kind": "segment-audio",
                "phase": "prepare",
                "targetDurationSec": 3.0,
                "leadInSec": 1.2,
                "trackGapSec": 1.0,
                "tracks": [
                    {"audio": first, "runId": "leadin-a", "speaker": "A", "line": "完整台词"},
                    {"audio": first, "runId": "leadin-a", "speaker": "A", "line": "完整台词"},
                ],
            },
            self.execution,
        )
        self.assertEqual(clamped["audioReceipt"]["leadInSec"], 0.0)
        self.assertAlmostEqual(clamped["audioReceipt"]["beforeDurationSec"], 3.0, places=3)

    async def test_postprocessed_scene_uses_server_side_h3_sidecar_not_delivery_path(self):
        prepared, _ = await self.prepare()
        url, raw = self.source("video", "video", 3)
        raw_meta = json.loads(raw.with_name("clip.mp4.meta.json").read_text(encoding="utf-8"))
        processed = raw.with_name("processed.mp4")
        processed.write_bytes(raw.read_bytes())
        delivered = url.replace("clip.mp4", "processed.mp4")
        self.runs["video"].outputs[0]["value"] = {"video": [delivered], "meta": raw_meta}
        result = await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
            "clips": [{"runId": "video", "files": [delivered]}]}, self.execution)
        child = result["audioReceipt"]["h3Children"][0]
        self.assertEqual(child["provider"], "core.tela")
        self.assertEqual(child["model"], "minimax-h3-cpu-fixture.safetensors")
        self.assertEqual(child["sha256"], sha256(processed.read_bytes()).hexdigest())
        forged = {**self.runs["video"].outputs[0]["value"], "source": "core.tela", "model": "forged"}
        self.assertNotEqual(forged["model"], child["model"])
        self.assertEqual(result["audioReceipt"]["rawAudioStreamCount"], 0)

    async def test_nested_postprocess_link_requires_exact_run_step_source_and_output_bytes(self):
        raw_url, raw = self.source("nested", "video", 3)
        meta_path = raw.with_name("clip.mp4.meta.json")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.update(runId="nested", stepId="render__single__h3")
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        delivered = raw.with_name("processed.mp4")
        delivered.write_bytes(raw.read_bytes())
        delivered_url = raw_url.replace("clip.mp4", "processed.mp4")
        run = self.runs["nested"]
        run.workflow["steps"][0].update(id="render", capabilityId="core.scene")
        run.outputs[0] = {"key": "render", "value": {"video": [delivered_url]}}
        link = {"operation": "video_postprocess", "runId": "nested", "stepId": "render__single__post",
            "filename": delivered.name, "sha256": sha256(delivered.read_bytes()).hexdigest(),
            "sourceFilename": raw.name, "sourceSha256": sha256(raw.read_bytes()).hexdigest()}
        link_path = delivered.with_suffix(".mp4.postproc-source.json")
        for field, wrong in (("sha256", "f" * 64), ("runId", "foreign"),
                             ("stepId", "foreign__single__post"), ("sourceSha256", "f" * 64),
                             ("sourceFilename", "../outside.mp4")):
            prepared = await self.runtime.write_export({"kind": "segment-audio", "phase": "prepare",
                "targetDurationSec": 3, "tracks": []}, self.execution)
            link_path.write_text(json.dumps({**link, field: wrong}), encoding="utf-8")
            with self.subTest(field=field), self.assertRaises(ApiError) as error:
                await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
                    "clips": [{"runId": "nested", "files": [delivered_url]}]}, self.execution)
            self.assertEqual(error.exception.code, "H3_RAW_SOURCE_UNVERIFIED")
        link_path.write_text(json.dumps(link), encoding="utf-8")
        prepared = await self.runtime.write_export({"kind": "segment-audio", "phase": "prepare",
            "targetDurationSec": 3, "tracks": []}, self.execution)
        mixed = await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
            "clips": [{"runId": "nested", "files": [delivered_url]}]}, self.execution)
        self.assertEqual(mixed["audioReceipt"]["h3Children"][0]["stepIds"], ["render__single__h3"])
        self.assertEqual(mixed["audioReceipt"]["rawAudioStreamCount"], 0)

    async def test_quality_export_cannot_replace_primary_mixed_asset_or_receipt(self):
        prepared, _ = await self.prepare()
        raw_url, _ = self.source("video", "video", 3)
        original = self.runtime._extract_keyframes_from_path
        async def quality(path, **kwargs):
            result = await original(path, **kwargs)
            return {**result, "file": raw_url, "ref": {"assetId": "raw"}, "audioReceipt": {"rawAudioStreamCount": 99}}
        self.runtime._extract_keyframes_from_path = quality
        mixed = await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
            "clips": [{"runId": "video", "files": [raw_url]}]}, self.execution)
        self.assertNotEqual(mixed["file"], raw_url)
        self.assertEqual(mixed["audioReceipt"]["rawAudioStreamCount"], 0)
        self.assertEqual(mixed["ref"], mixed["audioReceipt"]["mixedRef"])

    async def test_empty_mixed_receipt_has_no_dialogue_to_duplicate(self):
        prepared = await self.runtime.write_export({"kind": "segment-audio", "phase": "prepare",
            "targetDurationSec": 3, "tracks": []}, self.execution)
        raw_url, _ = self.source("empty-video", "video", 3)
        mixed = await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
            "clips": [{"runId": "empty-video", "files": [raw_url]}]}, self.execution)
        self.assertIsNone(mixed["audioReceipt"]["dialogueFingerprint"])
        self.assertEqual(mixed["audioReceipt"]["mixedAudioStreamCount"], 0)
        dub, _ = self.source("new-dub", "audio", 1)
        segment = {"runId": "empty-video", "files": [mixed["file"]], "audioMode": "external",
            "audioTicket": {"packageRunId": "parent", "ticket": prepared["ticket"], "dialogueFingerprint": None}}
        result = await self.runtime.write_export({"kind": "episode-video", "segments": [segment],
            "dubTracks": [{"audio": dub, "startSec": .5}]}, self.execution)
        pcm = self.pcm((self.root / "package-exports" / "parent" / "episode.mp4").read_bytes())
        samples = struct.unpack("<" + "h" * (len(pcm) // 2), pcm)
        self.assertGreater(max(abs(v) for v in samples[60000:100000]), 100)
        self.assertEqual(result["dubCount"], 1)

    async def test_prepare_rejects_external_paths_foreign_archives_and_asset_claims(self):
        for source in ("C:/tmp/dialogue.wav", "https://example.invalid/dialogue.wav",
                       "/api/v1/self/assets/a/versions/1/media",
                       "/api/v1/self/runs/foreign-run/media/dialogue.wav"):
            with self.subTest(source=source), self.assertRaises(ApiError):
                await self.runtime.write_export({"kind": "segment-audio", "phase": "prepare",
                    "targetDurationSec": 3, "tracks": [{"audio": source, "runId": "voice", "line": "完整台词"}]},
                    self.execution)

    async def test_dialogue_and_supplied_sfx_are_both_mixed_without_changing_fingerprint(self):
        voice, _ = self.source("voice-mix", "audio", 1)
        _, sfx = self.source("supplied-mix", "audio", .6, authenticated=False)
        self.assets["supplied-mix"] = {"raw_bytes": sfx.read_bytes(), "raw_filename_header": "supplied.wav", "kind": "audio"}
        prepared = await self.runtime.write_export({"kind": "segment-audio", "phase": "prepare", "targetDurationSec": 3,
            "tracks": [{"audio": voice, "runId": "voice-mix", "speaker": "A", "line": "完整台词"}],
            "sfxTracks": [{"audio": {"assetId": "supplied-mix", "assetVersion": 1}, "startSec": 1.5, "volume": .4}]},
            self.execution)
        self.assertEqual(len(prepared["audioReceipt"]["sources"]), 1)
        self.assertEqual(prepared["audioReceipt"]["sfxSources"][0]["source"], "user_supplied")
        raw_url, _ = self.source("mix-video", "video", 3)
        mixed = await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
            "clips": [{"runId": "mix-video", "files": [raw_url]}]}, self.execution)
        pcm = self.pcm(self.assets[mixed["ref"]["assetId"]]["raw_bytes"])
        samples = struct.unpack("<" + "h" * (len(pcm) // 2), pcm)
        self.assertGreater(max(abs(v) for v in samples[1000:40000]), 100)
        self.assertGreater(max(abs(v) for v in samples[150000:180000]), 100)
        self.assertEqual(mixed["audioReceipt"]["mixedAudioStreamCount"], 1)
        self.assertEqual(len(prepared["audioReceipt"]["dialogueFingerprint"]), 64)

    async def test_user_supplied_segment_sfx_is_mixed_and_source_cannot_be_forged(self):
        _, sfx = self.source("supplied-sfx", "audio", .75, authenticated=False)
        self.assets["supplied-sfx"] = {"raw_bytes": sfx.read_bytes(), "raw_filename_header": "supplied.wav", "kind": "audio"}
        ref = {"assetId": "supplied-sfx", "assetVersion": 1}
        for track in ({"audio": {**ref, "source": "audio.cpp"}}, {"audio": ref, "source": "audio.cpp"},
                      {"generate": True, "prompt": "impact"}):
            with self.subTest(track=track):
                with self.assertRaises(ApiError) as error:
                    await self.runtime.write_export({"kind": "segment-audio", "phase": "prepare", "targetDurationSec": 3,
                        "tracks": [], "sfxTracks": [track]}, self.execution)
                self.assertIn(error.exception.code, ("AUDIO_SOURCE_UNVERIFIED", "AUTO_SFX_UNSUPPORTED"))
        prepared = await self.runtime.write_export({"kind": "segment-audio", "phase": "prepare", "targetDurationSec": 3,
            "tracks": [], "sfxTracks": [{"audio": ref, "startSec": .5, "volume": .5}]}, self.execution)
        raw_url, _ = self.source("sfx-video", "video", 3)
        mixed = await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
            "clips": [{"runId": "sfx-video", "files": [raw_url]}]}, self.execution)
        receipt = mixed["audioReceipt"]
        self.assertIn("sfxSources", receipt, "host must record the supplied SFX, not silently drop it")
        self.assertEqual(receipt["sfxSources"][0]["source"], "user_supplied")
        self.assertEqual(receipt["sfxSources"][0]["sha256"], sha256(sfx.read_bytes()).hexdigest())
        self.assertEqual(receipt["sfxSources"][0]["startSec"], .5)
        self.assertIsNone(receipt["dialogueFingerprint"])
        self.assertEqual(receipt["rawAudioStreamCount"], 0)
        self.assertEqual(receipt["mixedAudioStreamCount"], 1)
        pcm = self.pcm(self.assets[mixed["ref"]["assetId"]]["raw_bytes"])
        samples = struct.unpack("<" + "h" * (len(pcm) // 2), pcm)
        self.assertLess(max(abs(v) for v in samples[:35000]), 5)
        self.assertGreater(max(abs(v) for v in samples[60000:100000]), 100)
        self.assertLess(max(abs(v) for v in samples[160000:]), 5)
        self.assertTrue(sfx.is_file())

    async def test_raw_clip_is_muted_per_clip_and_complete_dub_is_required(self):
        url, _ = self.source("raw", "video", 3, audio=True)
        dub, _ = self.source("dub", "audio", 1)
        segment = {"runId": "raw", "files": [url], "audioMode": "raw", "requiresDialogue": True}
        with self.assertRaises(ApiError) as error:
            await self.runtime.write_export({"kind": "episode-video", "segments": [segment]}, self.execution)
        self.assertEqual(error.exception.code, "DIALOGUE_AUDIO_MISSING")
        # Preserve the original 1s-at-0.5s counterexample as a rejection, not
        # a weakened complete-dialogue assertion. Partial dub is still legal
        # when this raw clip has no dialogue requirement.
        with self.assertRaises(ApiError) as error:
            await self.runtime.write_export({"kind": "episode-video", "segments": [segment],
                "dubTracks": [{"audio": dub, "startSec": .5}]}, self.execution)
        self.assertEqual(error.exception.code, "DIALOGUE_AUDIO_INCOMPLETE")
        result = await self.runtime.write_export({"kind": "episode-video",
            "segments": [{**segment, "requiresDialogue": False}],
            "dubTracks": [{"audio": dub, "startSec": .5}]}, self.execution)
        pcm = self.pcm((self.root / "package-exports" / "parent" / "episode.mp4").read_bytes())
        samples = struct.unpack("<" + "h" * (len(pcm) // 2), pcm)
        self.assertLess(max(abs(v) for v in samples[:35000]), 5)
        self.assertGreater(max(abs(v) for v in samples[60000:100000]), 100)
        self.assertEqual(result["clipAudio"][0]["mode"], "raw")
        self.assertTrue(result["clipAudio"][0]["mutedOriginal"])


class FullDubCoverageTests(unittest.IsolatedAsyncioTestCase):
    """R2: measured positive-gain dub spans must cover a raw clip, not merely touch it."""
    setUp = fixtures.ExternalMixTests.setUp
    source = fixtures.ExternalMixTests.source
    pcm = fixtures.ExternalMixTests.pcm

    def raw(self, requires=True):
        url, _ = self.source("coverage-raw", "video", 3, audio=True)
        return {"runId": "coverage-raw", "files": [url], "audioMode": "raw", "requiresDialogue": requires}

    async def test_0_1s_and_short_dubs_do_not_satisfy_complete_dialogue(self):
        segment = self.raw()
        for idx, seconds in enumerate((.1, 1, 2.9)):
            audio, _ = self.source(f"short-{idx}", "audio", seconds)
            with self.subTest(seconds=seconds):
                with self.assertRaises(ApiError) as error:
                    await self.runtime.write_export({"kind": "episode-video", "segments": [segment],
                        "dubTracks": [{"audio": audio, "startSec": 0}]}, self.execution)
                self.assertEqual(error.exception.code, "DIALOGUE_AUDIO_INCOMPLETE")

    async def test_full_dub_and_one_frame_tolerance_cover_dialogue(self):
        segment = self.raw()
        for idx, (seconds, start) in enumerate(((3, 0), (2.97, .03))):
            audio, _ = self.source(f"full-{idx}", "audio", seconds)
            with self.subTest(seconds=seconds, start=start):
                result = await self.runtime.write_export({"kind": "episode-video", "segments": [segment],
                    "dubTracks": [{"audio": audio, "startSec": start}]}, self.execution)
                self.assertEqual(result["dubCount"], 1)
                self.assertTrue(result["clipAudio"][0]["mutedOriginal"])
                decoded = self.pcm((self.root / "package-exports" / "parent" / "episode.mp4").read_bytes())
                samples = struct.unpack("<" + "h" * (len(decoded) // 2), decoded)
                self.assertGreater(max(abs(v) for v in samples[5000:90000]), 100)

    async def test_gapped_or_zero_gain_dubs_do_not_cover_dialogue(self):
        segment = self.raw()
        first, _ = self.source("gap-first", "audio", 1.45)
        second, _ = self.source("gap-second", "audio", 1.45)
        muted, _ = self.source("muted-dub", "audio", 3)
        for tracks in ([{"audio": first, "startSec": 0}, {"audio": second, "startSec": 1.55}],
                       [{"audio": muted, "startSec": 0, "volume": 0}]):
            with self.subTest(tracks=tracks):
                with self.assertRaises(ApiError) as error:
                    await self.runtime.write_export({"kind": "episode-video", "segments": [segment], "dubTracks": tracks}, self.execution)
                self.assertEqual(error.exception.code, "DIALOGUE_AUDIO_INCOMPLETE")

    async def test_adjacent_dub_tracks_collectively_cover_dialogue(self):
        segment = self.raw()
        first, _ = self.source("adjacent-first", "audio", 1.5)
        second, _ = self.source("adjacent-second", "audio", 1.5)
        result = await self.runtime.write_export({"kind": "episode-video", "segments": [segment],
            "dubTracks": [{"audio": first, "startSec": 0}, {"audio": second, "startSec": 1.5}]}, self.execution)
        self.assertEqual(result["dubCount"], 2)

    async def test_short_dub_is_still_legal_without_requires_dialogue(self):
        segment = self.raw(requires=False)
        audio, _ = self.source("effect-dub", "audio", .1)
        result = await self.runtime.write_export({"kind": "episode-video", "segments": [segment],
            "dubTracks": [{"audio": audio, "startSec": .5}]}, self.execution)
        self.assertEqual(result["dubCount"], 1)


class LiveProcessTests(unittest.IsolatedAsyncioTestCase):
    """The export's cancel/timeout must reap a real CPU ffmpeg, not just satisfy a spy."""
    setUp = fixtures.ExternalMixTests.setUp
    source = fixtures.ExternalMixTests.source

    async def exercise(self, stop):
        from backend.domains.packages import segment_audio as module
        url, original = self.source("voice", "audio")
        original_sha = sha256(original.read_bytes()).hexdigest()
        started = asyncio.Event()
        processes = []
        flag = {"cancel": False}
        execution = PackageExecution("drama_studio", "parent", self.execution.principal, "owner",
            is_cancel_requested=lambda: flag["cancel"])
        native_process, native_spawn = module.run_process, asyncio.create_subprocess_exec
        async def capture_spawn(*args, **kwargs):
            process = await native_spawn(*args, **kwargs)
            if str(args[0]).lower().endswith(("ffmpeg", "ffmpeg.exe")):
                processes.append(process)
                started.set()
            return process
        async def slow_ffmpeg(args, **kwargs):
            if str(args[0]).lower().endswith(("ffmpeg", "ffmpeg.exe")):
                args = [args[0], "-nostdin", "-v", "error", "-y", "-re", "-f", "lavfi", "-i",
                    "sine=frequency=631:duration=600", "-c:a", "pcm_s16le", str(kwargs["cwd"] / "partial.wav")]
                kwargs["timeout_seconds"] = .2 if stop == "timeout" else 5
            return await native_process(args, **kwargs)
        with patch.object(module, "run_process", side_effect=slow_ffmpeg), \
             patch.object(asyncio, "create_subprocess_exec", side_effect=capture_spawn):
            task = asyncio.create_task(self.runtime.write_export({"kind": "segment-audio", "phase": "prepare",
                "targetDurationSec": 3, "tracks": [{"audio": url, "runId": "voice", "line": "完整台词"}]}, execution))
            try:
                await asyncio.wait_for(started.wait(), 2)
                if stop == "task":
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(task, 2)
                else:
                    if stop == "request":
                        flag["cancel"] = True
                    with self.assertRaises(ApiError) as error:
                        await asyncio.wait_for(task, 2)
                    self.assertEqual(error.exception.code, "VIDEO_POSTPROC_PROCESS_TIMEOUT" if stop == "timeout" else "RUN_CANCELLED")
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(len(processes), 1)
        self.assertIsNotNone(processes[0].returncode, "this attempt's ffmpeg must be reaped")
        self.assertEqual(sha256(original.read_bytes()).hexdigest(), original_sha)
        self.assertFalse(list((self.root / "package-exports" / "parent").glob(".segment-*")))
        self.assertFalse(self.assets)

    async def test_cancel_running_ffmpeg_reaps_only_this_attempt(self):
        await self.exercise("request")

    async def test_timeout_running_ffmpeg_reaps_only_this_attempt(self):
        await self.exercise("timeout")

    async def test_task_cancel_running_ffmpeg_reaps_only_this_attempt(self):
        await self.exercise("task")


class RunningChildTests(unittest.IsolatedAsyncioTestCase):
    """Real executor/store cancel propagation; only external GPU work is replaced."""
    setUp = fixtures.ExternalMixTests.setUp

    async def exercise(self, capability, stop):
        from backend.domains.runs.models import SubmitRunRequest
        from backend.domains.runs.service import RunService
        from backend.engine.contracts import ProviderOutcome, ProviderRegistry
        from backend.engine.executor import WorkflowExecutor
        from backend.engine.queue import MemoryRunStore
        from backend.engine.scheduler import ResourceScheduler
        from backend.domains.packages import runtime as module
        started, stopped, submitted = asyncio.Event(), asyncio.Event(), asyncio.Event()
        class BlockingProvider:
            capability_id = capability
            gpu_mode = "none"
            external_receipt_required = False
            async def validate_config(self, config):
                pass
            async def execute(self, ctx):
                started.set()
                await ctx.cancel_event.wait()
                stopped.set()
                return ProviderOutcome(status="failed", error_code="RUN_CANCELLED", error_message="this child stopped")
        store, registry = MemoryRunStore(), ProviderRegistry()
        registry.register(BlockingProvider())
        executor = WorkflowExecutor(store, registry, ResourceScheduler(general_limit=2))
        service = RunService(store, executor=executor)
        workflow = {"inputs": [], "steps": [{"id": "gen", "kind": "capability", "capabilityId": capability,
            "inputs": [], "outputs": []}]}
        foreign = await service.submit_run(SubmitRunRequest(projectKey="unrelated", sceneId="unrelated", workflow=workflow,
            inputValues={}), owner_user_id="different-owner", enforce_user_cap=False)
        native_submit = service.submit_run
        own = []
        async def notify(request, **kwargs):
            result = await native_submit(request, **kwargs)
            own.append(result.runId)
            submitted.set()
            return result
        service.submit_run = notify
        runtime = PackageRuntime(None, service, SimpleNamespace(), SimpleNamespace(), data_dir=self.root)
        runtime._workflow = AsyncMock(return_value=(1, "binding", workflow))
        flag = {"cancel": False}
        execution = PackageExecution("drama_studio", "parent", None, "owner", is_cancel_requested=lambda: flag["cancel"])
        async def execute_child():
            await submitted.wait()
            claimed = await store.claim_next("default", uuid4(), 30)
            self.assertIsNotNone(claimed)
            return await executor.execute_claimed(claimed)
        with patch.object(module, "_SCENE_TIMEOUT_SECONDS", .4 if stop == "timeout" else 3):
            bridge = asyncio.create_task(runtime.run_scene({"sceneId": capability, "versionId": "latest"},
                {"inputValues": {}}, execution))
            worker = asyncio.create_task(execute_child())
            try:
                await asyncio.wait_for(started.wait(), 2)
                if stop == "task":
                    bridge.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(bridge, 2)
                else:
                    if stop == "request":
                        flag["cancel"] = True
                    with self.assertRaises(ApiError) as error:
                        await asyncio.wait_for(bridge, 2)
                    self.assertEqual(error.exception.code, "PACKAGE_SCENE_TIMEOUT" if stop == "timeout" else "RUN_CANCELLED")
                finished = await asyncio.wait_for(worker, 2)
                self.assertEqual(finished.status, "cancelled")
                self.assertTrue(stopped.is_set())
                self.assertEqual((await service.get_run(own[0], owner_scope="owner")).status, "cancelled")
                self.assertEqual((await service.get_run(foreign.runId, owner_scope="different-owner")).status, "queued")
            finally:
                bridge.cancel()
                worker.cancel()
                await asyncio.gather(bridge, worker, return_exceptions=True)

    async def test_running_tts_and_h3_cancel_only_their_child(self):
        for capability in ("core.audiocpp_tts", "core.tela"):
            with self.subTest(capability=capability):
                await self.exercise(capability, "request")

    async def test_running_tts_and_h3_timeout_only_their_child(self):
        for capability in ("core.audiocpp_tts", "core.tela"):
            with self.subTest(capability=capability):
                await self.exercise(capability, "timeout")

    async def test_task_cancel_stops_running_tts_and_h3_child(self):
        for capability in ("core.audiocpp_tts", "core.tela"):
            with self.subTest(capability=capability):
                await self.exercise(capability, "task")


class AttemptAssetTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.ExternalMixTests.setUp

    async def test_client_visible_asset_labels_cannot_authorize_attempt_deletion(self):
        from backend.domains.assets.repo import MemoryAssetRepo
        from backend.domains.assets.service import AssetService
        repo = MemoryAssetRepo()
        blobs = self.root / "assets"
        service = AssetService(repo, blob_root=blobs)
        saved = await service.upload_asset(raw_bytes=b"history", raw_filename_header="history.wav", asset_id=None,
            name="history", kind="audio", project="drama_studio", owner_user_id="owner", expected_revision=None,
            enforce_quota=False, category="package-attempt", group="parent", description="a" * 32)
        with self.assertRaises(ApiError):
            await service.discard_package_upload(saved.assetId, package_run_id="parent", owner_user_id="owner",
                project="drama_studio", expected_sha256=sha256(b"history").hexdigest(), attempt="a" * 32)
        self.assertIsNotNone(await repo.get_asset(saved.assetId))

    async def test_discard_requires_exact_new_attempt_owner_package_bytes_and_revision(self):
        from backend.domains.assets.repo import MemoryAssetRepo
        from backend.domains.assets.service import AssetService
        repo = MemoryAssetRepo()
        blobs = self.root / "assets"
        service = AssetService(repo, blob_root=blobs)
        saved = await service.upload_asset(raw_bytes=b"attempt", raw_filename_header="audio.wav", asset_id=None,
            name="attempt", kind="audio", project="drama_studio", owner_user_id="owner", expected_revision=None,
            enforce_quota=False, package_attempt={"packageRunId": "parent", "token": "a" * 32})
        kwargs = {"package_run_id": "parent", "owner_user_id": "owner", "project": "drama_studio",
            "expected_sha256": sha256(b"attempt").hexdigest(), "attempt": "a" * 32}
        for key, wrong in (("package_run_id", "foreign"), ("owner_user_id", "foreign"),
                           ("project", "drama_episode"), ("expected_sha256", "f" * 64)):
            with self.subTest(key=key), self.assertRaises(ApiError):
                await service.discard_package_upload(saved.assetId, **{**kwargs, key: wrong})
            row = await repo.get_asset(saved.assetId)
            self.assertIsNotNone(row)
            self.assertEqual((blobs / row.blob_relpath).read_bytes(), b"attempt")
        await service.upload_asset(raw_bytes=b"new version", raw_filename_header="audio.wav", asset_id=saved.assetId,
            name="attempt", kind="audio", project="drama_studio", owner_user_id="owner", expected_revision=1,
            enforce_quota=False)
        with self.assertRaises(ApiError):
            await service.discard_package_upload(saved.assetId, **kwargs)
        self.assertEqual((await repo.get_asset(saved.assetId)).revision, 2)
        self.assertEqual(len([p for p in blobs.rglob("*") if p.is_file()]), 2)
        fresh = await service.upload_asset(raw_bytes=b"fresh", raw_filename_header="audio.wav", asset_id=None,
            name="fresh", kind="audio", project="drama_studio", owner_user_id="owner", expected_revision=None,
            enforce_quota=False, package_attempt={"packageRunId": "parent", "token": "a" * 32})
        fresh_row = await repo.get_asset(fresh.assetId)
        await service.discard_package_upload(fresh.assetId, **{**kwargs, "expected_sha256": sha256(b"fresh").hexdigest()})
        self.assertIsNone(await repo.get_asset(fresh.assetId))
        self.assertFalse((blobs / fresh_row.blob_relpath).exists())
        self.assertEqual(len([p for p in blobs.rglob("*") if p.is_file()]), 2)

    async def test_locked_blob_never_loses_the_db_row_first(self):
        from backend.domains.assets.repo import MemoryAssetRepo
        from backend.domains.assets.service import AssetService
        repo = MemoryAssetRepo()
        blobs = self.root / "assets"
        service = AssetService(repo, blob_root=blobs)
        saved = await service.upload_asset(raw_bytes=b"locked", raw_filename_header="audio.wav", asset_id=None,
            name="locked", kind="audio", project="drama_studio", owner_user_id="owner", expected_revision=None,
            enforce_quota=False, package_attempt={"packageRunId": "parent", "token": "a" * 32})
        row = await repo.get_asset(saved.assetId)
        with patch("backend.domains.assets.service.os.replace", side_effect=PermissionError("sharing violation")):
            with self.assertRaises(ApiError) as error:
                await service.discard_package_upload(saved.assetId, package_run_id="parent", owner_user_id="owner",
                    project="drama_studio", expected_sha256=sha256(b"locked").hexdigest(), attempt="a" * 32)
        self.assertEqual(error.exception.code, "ASSET_CLEANUP_BLOCKED")
        self.assertIsNotNone(await repo.get_asset(saved.assetId))
        self.assertEqual((blobs / row.blob_relpath).read_bytes(), b"locked")

    async def test_unlink_failure_keeps_the_attempt_queryable_and_recoverable(self):
        from backend.domains.assets.repo import MemoryAssetRepo
        from backend.domains.assets.service import AssetService
        repo = MemoryAssetRepo()
        blobs = self.root / "assets"
        service = AssetService(repo, blob_root=blobs)
        saved = await service.upload_asset(raw_bytes=b"unlink-locked", raw_filename_header="audio.wav", asset_id=None,
            name="unlink-locked", kind="audio", project="drama_studio", owner_user_id="owner", expected_revision=None,
            enforce_quota=False, package_attempt={"packageRunId": "parent", "token": "a" * 32})
        row = await repo.get_asset(saved.assetId)
        with patch("backend.domains.assets.service.Path.unlink", side_effect=PermissionError("sharing violation")):
            with self.assertRaises(ApiError) as error:
                await service.discard_package_upload(saved.assetId, package_run_id="parent", owner_user_id="owner",
                    project="drama_studio", expected_sha256=sha256(b"unlink-locked").hexdigest(), attempt="a" * 32)
        self.assertEqual(error.exception.code, "ASSET_CLEANUP_BLOCKED")
        self.assertIsNotNone(await repo.get_asset(saved.assetId))
        self.assertEqual((await service.get_asset(saved.assetId, owner_scope="owner")).assetId, saved.assetId)
        self.assertEqual((blobs / row.blob_relpath).read_bytes(), b"unlink-locked")

    async def test_db_refusal_after_quarantine_restores_the_attempt_bytes(self):
        from backend.domains.assets.repo import MemoryAssetRepo
        from backend.domains.assets.service import AssetService
        repo = MemoryAssetRepo()
        blobs = self.root / "assets"
        service = AssetService(repo, blob_root=blobs)
        for mode in ("false", "raise"):
            with self.subTest(mode=mode):
                saved = await service.upload_asset(raw_bytes=b"restore-me", raw_filename_header="audio.wav", asset_id=None,
                    name="restore", kind="audio", project="drama_studio", owner_user_id="owner", expected_revision=None,
                    enforce_quota=False, package_attempt={"packageRunId": "parent", "token": "a" * 32})
                row = await repo.get_asset(saved.assetId)
                failure = AsyncMock(return_value=False) if mode == "false" else AsyncMock(side_effect=RuntimeError("db down"))
                with patch.object(repo, "delete_package_upload", failure):
                    with self.assertRaises(Exception) as error:
                        await service.discard_package_upload(saved.assetId, package_run_id="parent", owner_user_id="owner",
                            project="drama_studio", expected_sha256=sha256(b"restore-me").hexdigest(), attempt="a" * 32)
                self.assertIsInstance(error.exception, ApiError if mode == "false" else RuntimeError)
                self.assertIsNotNone(await repo.get_asset(saved.assetId))
                self.assertEqual((blobs / row.blob_relpath).read_bytes(), b"restore-me")
                self.assertEqual([p for p in blobs.rglob("*") if p.is_file() and p.name == Path(row.blob_relpath).name],
                    [blobs / row.blob_relpath])

    async def test_restore_never_overwrites_a_new_file_at_the_attempt_path(self):
        from backend.domains.assets.repo import MemoryAssetRepo
        from backend.domains.assets.service import AssetService
        repo = MemoryAssetRepo()
        blobs = self.root / "assets"
        service = AssetService(repo, blob_root=blobs)
        saved = await service.upload_asset(raw_bytes=b"original", raw_filename_header="audio.wav", asset_id=None,
            name="occupied", kind="audio", project="drama_studio", owner_user_id="owner", expected_revision=None,
            enforce_quota=False, package_attempt={"packageRunId": "parent", "token": "a" * 32})
        row = await repo.get_asset(saved.assetId)
        target = blobs / row.blob_relpath
        async def refuse(_asset_id, **_kwargs):
            target.write_bytes(b"new-owner")
            return False
        with patch.object(repo, "delete_package_upload", refuse):
            with self.assertRaises(ApiError):
                await service.discard_package_upload(saved.assetId, package_run_id="parent", owner_user_id="owner",
                    project="drama_studio", expected_sha256=sha256(b"original").hexdigest(), attempt="a" * 32)
        self.assertIsNotNone(await repo.get_asset(saved.assetId))
        self.assertEqual(target.read_bytes(), b"new-owner")
        quarantined = list(blobs.rglob(".discard-*"))
        self.assertEqual(len(quarantined), 1)
        self.assertEqual(quarantined[0].read_bytes(), b"original")


if __name__ == "__main__":
    unittest.main()
