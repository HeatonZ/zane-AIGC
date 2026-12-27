"""PR357 rework: public host contracts, measured CPU audio, no GPU."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from backend.core.errors import ApiError
from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import PackageExecution

import scripts.test_segment_external_mix as fixtures


class HostTicketTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.ExternalMixTests.setUp
    source = fixtures.ExternalMixTests.source
    prepare = fixtures.ExternalMixTests.prepare
    pcm = fixtures.ExternalMixTests.pcm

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

    async def test_reusing_committed_ticket_cannot_create_a_second_mix(self):
        prepared, mixed, _ = await self.mixed()
        before = {key: value["raw_bytes"] for key, value in self.assets.items()}
        with self.assertRaises(ApiError) as error:
            await self.runtime.write_export({"kind": "segment-audio", "phase": "mix", "ticket": prepared["ticket"],
                "clips": [{"runId": "video", "files": ["/api/v1/self/runs/video/media/clip.mp4"]}]}, self.execution)
        self.assertEqual(error.exception.code, "AUDIO_TICKET_COMMITTED")
        self.assertEqual(before, {key: value["raw_bytes"] for key, value in self.assets.items()})
        self.assertTrue(self.assets[mixed["ref"]["assetId"]]["raw_bytes"])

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

    async def test_raw_clip_is_muted_per_clip_and_complete_dub_is_required(self):
        url, _ = self.source("raw", "video", 3, audio=True)
        dub, _ = self.source("dub", "audio", 1)
        segment = {"runId": "raw", "files": [url], "audioMode": "raw", "requiresDialogue": True}
        with self.assertRaises(ApiError) as error:
            await self.runtime.write_export({"kind": "episode-video", "segments": [segment]}, self.execution)
        self.assertEqual(error.exception.code, "DIALOGUE_AUDIO_MISSING")
        result = await self.runtime.write_export({"kind": "episode-video", "segments": [segment],
            "dubTracks": [{"audio": dub, "startSec": .5}]}, self.execution)
        pcm = self.pcm((self.root / "package-exports" / "parent" / "episode.mp4").read_bytes())
        samples = struct.unpack("<" + "h" * (len(pcm) // 2), pcm)
        self.assertLess(max(abs(v) for v in samples[:35000]), 5)
        self.assertGreater(max(abs(v) for v in samples[60000:100000]), 100)
        self.assertEqual(result["clipAudio"][0]["mode"], "raw")
        self.assertTrue(result["clipAudio"][0]["mutedOriginal"])


class AttemptAssetTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.ExternalMixTests.setUp

    async def test_discard_requires_exact_new_attempt_owner_package_bytes_and_revision(self):
        from backend.domains.assets.repo import MemoryAssetRepo
        from backend.domains.assets.service import AssetService
        repo = MemoryAssetRepo()
        blobs = self.root / "assets"
        service = AssetService(repo, blob_root=blobs)
        saved = await service.upload_asset(raw_bytes=b"attempt", raw_filename_header="audio.wav", asset_id=None,
            name="attempt", kind="audio", project="drama_studio", owner_user_id="owner", expected_revision=None,
            enforce_quota=False, category="package-attempt", group="parent", description="a" * 32)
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
            enforce_quota=False, category="package-attempt", group="parent", description="a" * 32)
        fresh_row = await repo.get_asset(fresh.assetId)
        await service.discard_package_upload(fresh.assetId, **{**kwargs, "expected_sha256": sha256(b"fresh").hexdigest()})
        self.assertIsNone(await repo.get_asset(fresh.assetId))
        self.assertFalse((blobs / fresh_row.blob_relpath).exists())
        self.assertEqual(len([p for p in blobs.rglob("*") if p.is_file()]), 2)


if __name__ == "__main__":
    unittest.main()
