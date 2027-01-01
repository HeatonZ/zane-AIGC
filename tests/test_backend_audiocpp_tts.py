"""audio.cpp TTS contract tests: validation, process lifecycle, media and HTTP/MCP settings."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from unittest.mock import AsyncMock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import FastAPI
from fastapi.responses import JSONResponse
import httpx
from backend.contracts.registry import OperationRegistry
from backend.core.errors import ApiError
from backend.core.security import Principal, RequestContext
from backend.domains.settings.system_routes import register_system_settings_routes
from backend.domains.settings.system_service import SystemSettingsService
from backend.engine.contracts import CORE_CAPABILITY_IDS, ProviderContext
from backend.engine.providers import audiocpp_tts, core
from backend.domains.ops.routes import _CAPABILITY_METADATA
import json
from backend.domains.runs.models import SubmitRunRequest
from backend.domains.runs.service import RunService
from backend.domains.scenes.models import UpdateSceneRequest
from backend.domains.scenes.service import validate_and_normalize_workflow
from backend.engine.contracts import ProviderRegistry
from backend.engine.executor import WorkflowExecutor
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler


def wav() -> bytes:
    pcm = b"\x00\x00" * 32
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(pcm), b"WAVE", b"fmt ", 16, 1, 1, 24000, 48000, 2, 16, b"data", len(pcm)) + pcm


def pcm_wav(frames: int, rate: int = 48000, channels: int = 1) -> bytes:
    pcm = b"\x00\x00" * (frames * channels)
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + len(pcm), b"WAVE", b"fmt ", 16, 1, channels,
        rate, rate * channels * 2, channels * 2, 16, b"data", len(pcm),
    ) + pcm


def pcm_wav_with_silence(lead: int, tone: int, tail: int, *, amplitude: int = 8000, rate: int = 48000) -> bytes:
    """PCM16 wav shaped like a voxcpm2 segment: silent head/tail around a loud body."""
    pcm = b"\x00\x00" * lead
    pcm += b"".join(struct.pack("<h", amplitude if index % 2 == 0 else -amplitude) for index in range(tone))
    pcm += b"\x00\x00" * tail
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + len(pcm), b"WAVE", b"fmt ", 16, 1, 1,
        rate, rate * 2, 2, 16, b"data", len(pcm),
    ) + pcm


def signal_runs(path: Path, threshold: int, rate: int) -> list[tuple[float, float]]:
    """Start/end seconds of every run of samples louder than ``threshold``."""
    import array
    with wave.open(str(path), "rb") as audio:
        data = audio.readframes(audio.getnframes())
    samples = array.array("h")
    samples.frombytes(data)
    runs: list[tuple[float, float]] = []
    start = None
    for index, value in enumerate(samples):
        loud = abs(value) > threshold
        if loud and start is None:
            start = index
        elif not loud and start is not None:
            runs.append((start / rate, index / rate))
            start = None
    if start is not None:
        runs.append((start / rate, len(samples) / rate))
    return runs


def wav_info(path: Path) -> tuple[int, int, int, int]:
    with wave.open(str(path), "rb") as audio:
        return audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getnframes()


@dataclass
class Row:
    value: dict
    revision: int = 1


class Repo:
    def __init__(self, value=None):
        self.row = Row(value) if value is not None else None

    async def get(self, key):
        return self.row if key == "audiocpp-tts" else None

    async def put_checked(self, key, revision, value):
        assert key == "audiocpp-tts"
        if revision != (self.row.revision if self.row else 0):
            raise ApiError(409, "REVISION_CONFLICT", "revision conflict")
        self.row = Row(value, revision + 1)
        return self.row


class AudioCppTtsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.exe = self.root / "audiocpp_cli.exe"
        self.model = self.root / "ming3.gguf"
        self.voxcpm2_model = self.root / "voxcpm2.gguf"
        self.qwen3_model = self.root / "qwen3-tts-voicedesign.gguf"
        self.exe.write_bytes(b"fake")
        self.model.write_bytes(b"fake")
        self.voxcpm2_model.write_bytes(b"fake")
        self.qwen3_model.write_bytes(b"fake")
        self.settings = dict(enabled=True, executablePath=str(self.exe), ming3TtsModelPath=str(self.model), backend="cpu", device=0, timeoutSeconds=900)
        self.repo = Repo(self.settings)
        self.run_id = uuid4()
        self.run_dir = self.root / "runs" / str(self.run_id)
        ref = self.run_dir / "inputs" / "files" / "ref.wav"
        ref.parent.mkdir(parents=True)
        ref.write_bytes(wav())
        self.ref = ref
        self.inputs = {"text": "整段台词。第二句话。", "reference_audio": {"kind": "media", "mediaKind": "audio", "items": [{"kind": "audio", "locator": {"type": "path", "value": str(ref)}}]}}

    def provider(self, repo=None):
        cls = getattr(core, "AudioCppTtsProvider", None)
        self.assertIsNotNone(cls, "AudioCppTtsProvider must exist")
        return cls(settings_repo=repo or self.repo, artifacts_root=self.root / "runs")

    def ctx(self, inputs=None, config=None):
        return ProviderContext(run_id=self.run_id, step_id="voice", item_key="0", inputs=self.inputs if inputs is None else inputs, config={"family": "ming3_tts"} if config is None else config, cancel_event=asyncio.Event(), output_ports=({"key": "voice_track", "type": "audio_list"},))

    def test_registry_and_catalog(self):
        self.assertIn("core.audiocpp_tts", CORE_CAPABILITY_IDS)
        self.assertEqual(set(CORE_CAPABILITY_IDS), set(_CAPABILITY_METADATA))
        p = core.build_default_provider_registry(settings_repo=self.repo, artifacts_root=self.root / "runs").get("core.audiocpp_tts")
        self.assertIsInstance(p, type(self.provider()))
        self.assertEqual(p.gpu_mode, "exclusive")
        self.assertFalse(p.external_receipt_required)

    async def test_config_family_and_language_validation(self):
        provider = self.provider()
        for bad in ({}, {"family": "ace_step"}, {"family": "index_tts2"}, {"family": "MING3_TTS"}, {"family": "VOXCPM2"}, {"family": True}, {"family": []}, {"family": "ming3_tts", "language": 1}, {"family": "ming3_tts", "language": " "}, {"family": "voxcpm2", "language": " "}):
            with self.subTest(bad=bad), self.assertRaises(ApiError) as err:
                await provider.validate_config(bad)
            self.assertEqual(err.exception.code, "AUDIOCPP_TTS_INVALID_CONFIG")
            self.assertEqual(err.exception.status_code, 400)
        for valid in ({"family": "auto"}, {"family": "voxcpm2"}, {"family": "ming3_tts"}):
            await self.provider().validate_config(valid)

    async def test_invalid_inputs_never_spawn(self):
        variants = [{**self.inputs, "text": v} for v in (None, "", " ", 123, True)]
        variants += [{**self.inputs, "seed": v} for v in (True, -1, 0x100000000, 1.5, "1")]
        variants += [{**self.inputs, "reference_audio": v} for v in ({"items": self.inputs["reference_audio"]["items"] * 2}, {"items": [{"kind": "image", "path": str(self.ref)}]}, {"items": [{"path": str(self.model)}]})]
        variants += [{**self.inputs, "reference_text": 42}]
        with patch.object(audiocpp_tts, "run_process", new=AsyncMock()) as spawn:
            for inputs in variants:
                with self.subTest(inputs=inputs):
                    result = await self.provider().execute(self.ctx(inputs=inputs))
                    self.assertEqual(result.error_code, "AUDIOCPP_TTS_INVALID_INPUT")
            spawn.assert_not_awaited()

    async def test_missing_disabled_settings_and_model_never_spawn(self):
        with patch.object(audiocpp_tts, "run_process", new=AsyncMock()) as spawn:
            for repo, code in ((Repo(), "AUDIOCPP_TTS_NOT_CONFIGURED"), (Repo({"enabled": False}), "AUDIOCPP_TTS_DISABLED"), (Repo({**self.settings, "ming3TtsModelPath": str(self.root)}), "AUDIOCPP_TTS_NOT_CONFIGURED"), (Repo({**self.settings, "ming3TtsModelPath": "missing.gguf"}), "AUDIOCPP_TTS_NOT_CONFIGURED"), (Repo({**self.settings, "backend": "bogus"}), "AUDIOCPP_TTS_INVALID_CONFIG")):
                result = await self.provider(repo).execute(self.ctx())
                self.assertEqual(result.error_code, code)
            spawn.assert_not_awaited()

    async def test_malformed_settings_rows_fail_closed_before_spawn(self):
        malformed = (
            {**self.settings, "device": "gpu"},
            {**self.settings, "timeoutSeconds": 1},
            {**self.settings, "backend": 1},
            {**self.settings, "ming3TtsModelPath": 7},
            {**self.settings, "voxcpm2ModelPath": 7},
            {**self.settings, "defaultFamily": "index_tts2"},
            {**self.settings, "enabled": "true"},
        )
        with patch.object(audiocpp_tts, "run_process", new=AsyncMock()) as spawn:
            for value in malformed:
                with self.subTest(value=value):
                    result = await self.provider(Repo(value)).execute(self.ctx())
                    self.assertEqual(result.error_code, "AUDIOCPP_TTS_INVALID_CONFIG")
            spawn.assert_not_awaited()

    async def test_cli_arguments_one_track_and_archival(self):
        for seed in (0, 0xFFFFFFFF):
            captured = []
            kwargs = {}
            async def spawn(argv, **kw):
                captured.extend(argv)
                kwargs.update(kw)
                Path(argv[argv.index("--out") + 1]).write_bytes(wav())
                return 0, b"metrics", b""
            ctx = self.ctx(inputs={**self.inputs, "reference_text": "参考台词", "seed": seed}, config={"family": "ming3_tts"})
            with patch.object(audiocpp_tts, "run_process", side_effect=spawn) as proc:
                result = await self.provider().execute(ctx)
            self.assertEqual(result.status, "completed", result.error_message)
            proc.assert_awaited_once()
            args = {captured[i]: captured[i + 1] for i in range(1, len(captured) - 1) if captured[i].startswith("--") and captured[i] != "--metrics"}
            self.assertEqual(args["--task"], "clon")
            self.assertEqual(args["--family"], "ming3_tts")
            self.assertEqual(args["--model"], str(self.model.resolve()))
            self.assertEqual(args["--backend"], "cpu")
            self.assertEqual(args["--device"], "0")
            self.assertEqual(args["--language"], "zh")
            self.assertEqual(args["--text"], self.inputs["text"])
            self.assertEqual(args["--voice-ref"], str(self.ref.resolve()))
            self.assertEqual(args["--seed"], str(seed))
            self.assertEqual(args["--out-format"], "pcm16")
            self.assertIn("--metrics", captured)
            self.assertEqual(args["--reference-text"], "参考台词")
            self.assertEqual(kwargs["timeout_seconds"], 900)
            self.assertIs(kwargs["cancel_event"], ctx.cancel_event)
            self.assertEqual(kwargs["cwd"], self.exe.parent)
            items = result.outputs["voice_track"]["items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["kind"], "audio")
            self.assertEqual((self.run_dir / "outputs" / "media" / items[0]["filename"]).read_bytes(), wav())
            self.assertIn(str(self.run_id), items[0]["locator"]["value"])
            self.assertFalse(Path(args["--out"]).exists())

    async def test_server_side_audio_source_receipt_records_actual_model_and_bytes(self):
        from hashlib import sha256
        async def spawn(argv, **kw):
            Path(argv[argv.index("--out") + 1]).write_bytes(wav())
            return 0, b"", b""
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider().execute(self.ctx())
        self.assertEqual(result.status, "completed", result.error_message)
        filename = result.outputs["voice_track"]["items"][0]["filename"]
        path = self.run_dir / "outputs" / "media" / filename
        self.assertTrue(path.with_suffix(path.suffix + ".audio-source.json").is_file())
        receipt = json.loads(path.with_suffix(path.suffix + ".audio-source.json").read_text())
        self.assertEqual(receipt["provider"], "core.audiocpp_tts")
        self.assertEqual(receipt["model"], "ming3.gguf")
        self.assertEqual(receipt["sha256"], sha256(wav()).hexdigest())
        self.assertEqual(receipt["runId"], str(self.run_id))
        self.assertEqual(receipt["stepId"], "voice")

    async def test_auto_routes_reference_to_clone_and_design_prompt_to_vdes(self):
        for inputs, expected_task in (
            ({"text": "你好", "reference_audio": self.inputs["reference_audio"], "instruct": "暖一点"}, "clon"),
            ({"text": "你好", "voice_description": "温暖、清晰", "instruct": "不要用这条"}, "vdes"),
        ):
            captured = []
            async def spawn(argv, **_kw):
                captured.extend(argv)
                Path(argv[argv.index("--out") + 1]).write_bytes(wav())
                return 0, b"", b""
            with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
                result = await self.provider().execute(self.ctx(inputs=inputs, config={"family": "ming3_tts"}))
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(captured[captured.index("--task") + 1], expected_task)
            self.assertEqual("--voice-ref" in captured, expected_task == "clon")

    async def test_voice_design_uses_request_option_and_prefers_description(self):
        captured = []
        async def spawn(argv, **_kw):
            captured.extend(argv)
            Path(argv[argv.index("--out") + 1]).write_bytes(wav())
            return 0, b"", b""
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider().execute(self.ctx(inputs={"text": "你好", "mode": "voice_design", "voice_description": "温暖、清晰", "instruct": "备用"}, config={"family": "ming3_tts"}))
        self.assertEqual(result.status, "completed", result.error_message)
        option = captured[captured.index("--request-option") + 1]
        self.assertEqual(option, "instruct=温暖、清晰")

    async def test_custom_voice_defaults_to_tts_and_maps_whitelisted_voice(self):
        for voice_id, expected_options in ((None, []), ("US_Emma", ["template_name=ip", "voice_id=US_Emma"])):
            captured = []
            async def spawn(argv, **_kw):
                captured.extend(argv)
                Path(argv[argv.index("--out") + 1]).write_bytes(wav())
                return 0, b"", b""
            inputs = {"text": "你好", "voice_id": voice_id} if voice_id else {"text": "你好"}
            with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
                result = await self.provider().execute(self.ctx(inputs=inputs, config={"family": "ming3_tts", "language": "zh"}))
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(captured[captured.index("--task") + 1], "tts")
            options = [captured[i + 1] for i, item in enumerate(captured) if item == "--request-option"]
            self.assertEqual(options, expected_options)

    async def test_custom_voice_rejects_unknown_voice_id(self):
        result = await self.provider().execute(self.ctx(inputs={"text": "你好", "mode": "custom_voice", "voice_id": "dylan"}, config={"family": "ming3_tts"}))
        self.assertEqual(result.error_code, "AUDIOCPP_TTS_UNKNOWN_VOICE_ID")
        self.assertEqual(result.status, "failed")

    async def test_rejects_retired_index_tts2_family(self):
        result = await self.provider().execute(self.ctx(inputs={"text": "你好"}, config={"family": "index_tts2"}))
        self.assertEqual(result.error_code, "AUDIOCPP_TTS_INVALID_CONFIG")
        self.assertEqual(result.status, "failed")

    async def test_published_scene_payload_defaults_omitted_mode_through_real_executor(self):
        payload = json.loads((ROOT / "tests/fixtures/audiocpp-voice-scene.json").read_text(encoding="utf-8"))
        request = UpdateSceneRequest.model_validate(payload)
        workflow = validate_and_normalize_workflow("voice_audiocpp_tts", request.workflow)
        for inputs, task in (({"text": "你好"}, "tts"), ({"text": "你好", "instruct": "沉稳低声"}, "vdes")):
            with self.subTest(task=task):
                store = MemoryRunStore()
                registry = ProviderRegistry()
                registry.register(self.provider())
                executor = WorkflowExecutor(store, registry, ResourceScheduler())
                service = RunService(store, executor=executor, data_dir=self.root)
                captured = []
                async def spawn(argv, **_kw):
                    captured.extend(argv)
                    Path(argv[argv.index("--out") + 1]).write_bytes(wav())
                    return 0, b"", b""
                await service.submit_run(SubmitRunRequest(projectKey="audio-default", sceneId="voice_audiocpp_tts", workflow=workflow, inputValues=inputs), owner_user_id=None, enforce_user_cap=False)
                claimed = await store.claim_next("audio-default", uuid4(), 30)
                self.assertIsNotNone(claimed)
                with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
                    finished = await executor.execute_claimed(claimed)
                self.assertEqual(finished.status, "completed", finished.snapshot)
                self.assertEqual(finished.submission["inputValues"]["mode"], "auto")
                self.assertEqual(captured[captured.index("--task") + 1], task)
                output = finished.snapshot["stepStates"]["generate"]["outputs"]["audio"]
                self.assertEqual(output["mediaKind"], "audio")
                self.assertEqual(len(output["items"]), 1)
                self.assertEqual((self.root / "runs" / str(finished.run_id) / "outputs/media" / output["items"][0]["filename"]).read_bytes(), wav())

    async def test_voice_clone_rejects_missing_or_empty_reference_without_spawn(self):
        variants = [{"text": "你好", "mode": "voice_clone"}]
        variants += [{"text": "你好", "mode": "voice_clone", "reference_audio": empty} for empty in (None, [], "", {"kind": "media", "mediaKind": "audio", "items": []})]
        with patch.object(audiocpp_tts, "run_process", new=AsyncMock()) as spawn:
            for inputs in variants:
                with self.subTest(inputs=inputs):
                    result = await self.provider().execute(self.ctx(inputs=inputs))
                    self.assertEqual(result.status, "failed")
                    self.assertEqual(result.error_code, "AUDIOCPP_TTS_INVALID_INPUT")
            spawn.assert_not_awaited()

    async def test_failure_timeout_and_cancel(self):
        for side_effect, code in ((ApiError(504, "VIDEO_POSTPROC_PROCESS_TIMEOUT", "timeout"), "AUDIOCPP_TTS_TIMEOUT"), (ApiError(409, "RUN_CANCELLED", "cancel"), "RUN_CANCELLED"), (OSError("spawn failed"), "AUDIOCPP_TTS_PROCESS_FAILED")):
            with patch.object(audiocpp_tts, "run_process", new=AsyncMock(side_effect=side_effect)):
                result = await self.provider().execute(self.ctx())
            self.assertEqual(result.error_code, code)
        with patch.object(audiocpp_tts, "run_process", new=AsyncMock(return_value=(1, b"", b"bad"))):
            self.assertEqual((await self.provider().execute(self.ctx())).error_code, "AUDIOCPP_TTS_PROCESS_FAILED")

    async def test_missing_and_corrupt_wav_not_archived(self):
        for data in (None, b"garbage", b"RIFF" + b"\0" * 4 + b"WAVE" + b"\0" * 64, wav()[:-4]):
            async def spawn(argv, **kw):
                if data is not None:
                    Path(argv[argv.index("--out") + 1]).write_bytes(data)
                return 0, b"", b""
            with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
                result = await self.provider().execute(self.ctx())
            self.assertEqual(result.error_code, "AUDIOCPP_TTS_INVALID_OUTPUT")
            self.assertEqual(list((self.run_dir / "outputs" / "media").glob("*.wav")), [])
            self.assertEqual(list((self.run_dir / "outputs" / "media").glob("*.wav")), [])

    async def test_settings_http_mcp_cas_backend_and_version(self):
        registry = OperationRegistry()
        register_system_settings_routes(registry, SystemSettingsService(Repo()))
        self.assertIsNotNone(registry.get_by_mcp("update_audiocpp_tts_settings"))
        app = FastAPI()
        @app.exception_handler(ApiError)
        async def error_handler(_request, err):
            return JSONResponse(status_code=err.status_code, content={"code": err.code})
        async def context(_request):
            return RequestContext(request_id="test", principal=Principal(user_id="test", username="test", role="admin", enabled=True))
        registry.mount_fastapi(app, context)
        route = "/api/v1/settings/audiocpp-tts"
        with patch("backend.domains.settings.system_service.subprocess.run", return_value=subprocess.CompletedProcess([], 0, b"audio.cpp 0.9.8 cpu cuda", b"")):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                initial = await client.get(route)
                self.assertEqual(initial.status_code, 200)
                self.assertEqual(initial.json()["revision"], 0)
                self.assertGreaterEqual(initial.json()["timeoutSeconds"], 900)
                payload = {**self.settings, "revision": 0}
                saved = await client.patch(route, json=payload)
                self.assertEqual(saved.status_code, 200, saved.text)
                self.assertEqual(saved.json()["revision"], 1)
                self.assertEqual((await client.patch(route, json=payload)).status_code, 409)
                bad = await client.patch(route, json={**payload, "revision": 1, "backend": "bogus"})
                self.assertEqual(bad.status_code, 400)
                self.assertEqual((await client.patch(route, json={**payload, "revision": 1, "unexpected": 1})).status_code, 422)
                checked = await client.post(route + "/check", json={})
                self.assertEqual(checked.status_code, 200)
                self.assertTrue(checked.json()["ready"])
                self.assertIn("0.9.8", checked.json()["version"])
                got = await client.get(route)
                self.assertIn("0.9.8", got.json()["version"])
                self.assertEqual(got.json()["activeFamily"], "ming3_tts")
                self.assertTrue(got.json()["ming3TtsModelExists"])
                self.assertFalse(got.json()["voxcpm2ModelExists"])

                # Invalid defaultFamily rejected with 400
                bad_fam = await client.patch(route, json={**payload, "revision": 1, "defaultFamily": "index_tts2"})
                self.assertEqual(bad_fam.status_code, 400)

                # VoxCPM2-only config becomes activeFamily=voxcpm2 and ready=True
                vox_payload = {
                    **self.settings,
                    "revision": 1,
                    "ming3TtsModelPath": "",
                    "voxcpm2ModelPath": str(self.voxcpm2_model),
                    "defaultFamily": "",
                }
                vox_saved = await client.patch(route, json=vox_payload)
                self.assertEqual(vox_saved.status_code, 200, vox_saved.text)
                self.assertEqual(vox_saved.json()["activeFamily"], "voxcpm2")
                self.assertTrue(vox_saved.json()["configured"])
                vox_checked = await client.post(route + "/check", json={})
                self.assertEqual(vox_checked.status_code, 200)
                self.assertTrue(vox_checked.json()["ready"])
                self.assertTrue(vox_checked.json()["voxcpm2ModelExists"])
                self.assertEqual(vox_checked.json()["activeFamily"], "voxcpm2")

                # Missing active VoxCPM2 model file fails readiness even if Ming3 exists
                missing_vox = {
                    **vox_payload,
                    "revision": 2,
                    "ming3TtsModelPath": str(self.model),
                    "voxcpm2ModelPath": str(self.root / "missing-voxcpm2.gguf"),
                    "defaultFamily": "voxcpm2",
                }
                self.assertEqual((await client.patch(route, json=missing_vox)).status_code, 200)
                missing_checked = await client.post(route + "/check", json={})
                self.assertEqual(missing_checked.status_code, 200)
                self.assertFalse(missing_checked.json()["ready"])
                self.assertEqual(missing_checked.json()["activeFamily"], "voxcpm2")
                self.assertTrue(missing_checked.json()["ming3TtsModelExists"])
                self.assertFalse(missing_checked.json()["voxcpm2ModelExists"])

                # The design-only Qwen3-TTS path is a first-class setting: it
                # round-trips, can be the default family, and its missing file
                # fails readiness without disturbing the voxcpm2 clone model.
                qwen_payload = {
                    **vox_payload,
                    "revision": 3,
                    "qwen3TtsModelPath": str(self.qwen3_model),
                    "defaultFamily": "qwen3_tts",
                }
                qwen_saved = await client.patch(route, json=qwen_payload)
                self.assertEqual(qwen_saved.status_code, 200, qwen_saved.text)
                self.assertEqual(qwen_saved.json()["qwen3TtsModelPath"], str(self.qwen3_model))
                self.assertEqual(qwen_saved.json()["activeFamily"], "qwen3_tts")
                qwen_checked = await client.post(route + "/check", json={})
                self.assertEqual(qwen_checked.status_code, 200)
                self.assertTrue(qwen_checked.json()["ready"])
                self.assertTrue(qwen_checked.json()["qwen3TtsModelExists"])
                self.assertTrue(qwen_checked.json()["voxcpm2ModelExists"])
                self.assertEqual(qwen_checked.json()["activeFamily"], "qwen3_tts")
                missing_qwen = {
                    **qwen_payload,
                    "revision": 4,
                    "qwen3TtsModelPath": str(self.root / "missing-qwen3.gguf"),
                }
                self.assertEqual((await client.patch(route, json=missing_qwen)).status_code, 200)
                missing_qwen_checked = await client.post(route + "/check", json={})
                self.assertFalse(missing_qwen_checked.json()["ready"])
                self.assertEqual(missing_qwen_checked.json()["activeFamily"], "qwen3_tts")
                self.assertFalse(missing_qwen_checked.json()["qwen3TtsModelExists"])
                self.assertTrue(missing_qwen_checked.json()["voxcpm2ModelExists"])


    async def test_voice_clone_rejects_overlong_reference_audio_and_text_before_spawn(self):
        long_ref = self.run_dir / "inputs" / "files" / "long_ref.wav"
        # 25 seconds at 1000 Hz mono 16-bit PCM = 25000 frames
        pcm = b"\x00\x00" * 25000
        long_ref.write_bytes(
            struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(pcm), b"WAVE", b"fmt ", 16, 1, 1, 1000, 2000, 2, 16, b"data", len(pcm)) + pcm
        )
        long_ref_input = {"kind": "media", "mediaKind": "audio", "items": [{"kind": "audio", "locator": {"type": "path", "value": str(long_ref)}}]}
        with patch.object(audiocpp_tts, "run_process", new=AsyncMock()) as spawn:
            res_audio = await self.provider().execute(self.ctx(inputs={"text": "短台词", "mode": "voice_clone", "reference_audio": long_ref_input}))
            self.assertEqual(res_audio.error_code, "AUDIOCPP_TTS_INVALID_INPUT")
            self.assertIn("参考音频过长", res_audio.error_message)
            res_text = await self.provider().execute(self.ctx(inputs={**self.inputs, "mode": "voice_clone", "reference_text": "字" * 121}))
            self.assertEqual(res_text.error_code, "AUDIOCPP_TTS_INVALID_INPUT")
            self.assertIn("参考文本过长", res_text.error_message)
            spawn.assert_not_awaited()

    async def test_long_text_enables_endline_text_chunking(self):
        captured = []
        async def spawn(argv, **_kw):
            captured.extend(argv)
            Path(argv[argv.index("--out") + 1]).write_bytes(wav())
            return 0, b"", b""
        long_text = "这是一段很长的旁白句子。\n" * 10
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider().execute(self.ctx(inputs={**self.inputs, "text": long_text}))
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(captured[captured.index("--text-chunk-size") + 1], "80")
        self.assertEqual(captured[captured.index("--text-chunk-mode") + 1], "endline")

    async def test_voice_clone_forwards_emotion_and_freeform_instruct(self):
        captured_emo = []
        async def spawn_emo(argv, **_kw):
            captured_emo.extend(argv)
            Path(argv[argv.index("--out") + 1]).write_bytes(wav())
            return 0, b"", b""
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn_emo):
            res_emo = await self.provider().execute(
                self.ctx(inputs={**self.inputs, "mode": "voice_clone", "reference_text": "参考句子", "emotion": "冷笑"})
            )
        self.assertEqual(res_emo.status, "completed", res_emo.error_message)
        self.assertIn("template_name=emotion", captured_emo)
        self.assertIn("emotion=冷笑", captured_emo)

        captured_ins = []
        async def spawn_ins(argv, **_kw):
            captured_ins.extend(argv)
            Path(argv[argv.index("--out") + 1]).write_bytes(wav())
            return 0, b"", b""
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn_ins):
            res_ins = await self.provider().execute(
                self.ctx(inputs={**self.inputs, "mode": "voice_clone", "reference_text": "参考句子", "instruct": "压低声音、语尾微颤"})
            )
        self.assertEqual(res_ins.status, "completed", res_ins.error_message)
        self.assertIn("template_name=freeform", captured_ins)
        self.assertIn("instruct=压低声音、语尾微颤", captured_ins)

    async def test_voxcpm2_voice_design_inlines_sanitized_parentheses_and_omits_language(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        captured = []
        async def spawn(argv, **_kw):
            captured.extend(argv)
            Path(argv[argv.index("--out") + 1]).write_bytes(wav())
            return 0, b"", b""
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider(repo).execute(
                self.ctx(
                    inputs={"text": "你好", "mode": "voice_design", "voice_description": "温暖\n(略低沉)  清晰"},
                    config={"family": "voxcpm2", "language": "zh"},
                )
            )
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(captured[captured.index("--task") + 1], "vdes")
        self.assertEqual(captured[captured.index("--family") + 1], "voxcpm2")
        self.assertEqual(captured[captured.index("--model") + 1], str(self.voxcpm2_model.resolve()))
        self.assertEqual(captured[captured.index("--text") + 1], "(温暖 （略低沉） 清晰)你好")
        self.assertNotIn("--language", captured)
        self.assertNotIn("--request-option", captured)
        filename = result.outputs["voice_track"]["items"][0]["filename"]
        receipt = json.loads((self.run_dir / "outputs" / "media" / filename).with_suffix(".wav.audio-source.json").read_text())
        self.assertEqual(receipt["family"], "voxcpm2")
        self.assertEqual(receipt["model"], "voxcpm2.gguf")

    async def test_voxcpm2_voice_clone_modes_controllable_ultimate_and_standard(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        # 1. Controllable cloning with emotion (even if reference_text is also present)
        captured_emo = []
        async def spawn_emo(argv, **_kw):
            captured_emo.extend(argv)
            Path(argv[argv.index("--out") + 1]).write_bytes(wav())
            return 0, b"", b""
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn_emo):
            res = await self.provider(repo).execute(
                self.ctx(
                    inputs={**self.inputs, "mode": "voice_clone", "text": "你好", "reference_text": "参考句子", "emotion": "冷笑"},
                    config={"family": "voxcpm2"},
                )
            )
        self.assertEqual(res.status, "completed", res.error_message)
        self.assertEqual(captured_emo[captured_emo.index("--text") + 1], "(冷笑)你好")
        self.assertNotIn("--reference-text", captured_emo)
        self.assertNotIn("ultimate_clone=true", captured_emo)
        self.assertNotIn("--language", captured_emo)

        # 2. Controllable cloning with instruct
        captured_ins = []
        async def spawn_ins(argv, **_kw):
            captured_ins.extend(argv)
            Path(argv[argv.index("--out") + 1]).write_bytes(wav())
            return 0, b"", b""
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn_ins):
            res = await self.provider(repo).execute(
                self.ctx(
                    inputs={**self.inputs, "mode": "voice_clone", "text": "你好", "instruct": "压低声音(微颤)"},
                    config={"family": "voxcpm2"},
                )
            )
        self.assertEqual(res.status, "completed", res.error_message)
        self.assertEqual(captured_ins[captured_ins.index("--text") + 1], "(压低声音（微颤）)你好")
        self.assertNotIn("ultimate_clone=true", captured_ins)

        # 3. Ultimate cloning when no emotion/instruct and reference_text is provided
        captured_ult = []
        async def spawn_ult(argv, **_kw):
            captured_ult.extend(argv)
            Path(argv[argv.index("--out") + 1]).write_bytes(wav())
            return 0, b"", b""
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn_ult):
            res = await self.provider(repo).execute(
                self.ctx(
                    inputs={**self.inputs, "mode": "voice_clone", "text": "你好", "reference_text": "参考句子"},
                    config={"family": "voxcpm2"},
                )
            )
        self.assertEqual(res.status, "completed", res.error_message)
        self.assertEqual(captured_ult[captured_ult.index("--reference-text") + 1], "参考句子")
        self.assertIn("ultimate_clone=true", captured_ult)
        self.assertEqual(captured_ult[captured_ult.index("--text") + 1], "你好")

        # 4. Standard cloning without style or reference_text
        captured_std = []
        async def spawn_std(argv, **_kw):
            captured_std.extend(argv)
            Path(argv[argv.index("--out") + 1]).write_bytes(wav())
            return 0, b"", b""
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn_std):
            res = await self.provider(repo).execute(
                self.ctx(inputs={**self.inputs, "mode": "voice_clone", "text": "你好"}, config={"family": "voxcpm2"})
            )
        self.assertEqual(res.status, "completed", res.error_message)
        self.assertIn("--voice-ref", captured_std)
        self.assertNotIn("--reference-text", captured_std)
        self.assertNotIn("ultimate_clone=true", captured_std)

    async def test_voxcpm2_clone_trims_reference_beyond_encoder_capacity(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        rate = 48000
        ref = self.run_dir / "inputs" / "files" / "long_clone_ref.wav"
        ref.write_bytes(pcm_wav(15 * rate))
        captured: dict = {}

        async def spawn(argv, **_kw):
            captured["ref"] = argv[argv.index("--voice-ref") + 1]
            captured["info"] = wav_info(Path(captured["ref"]))
            Path(argv[argv.index("--out") + 1]).write_bytes(pcm_wav(100))
            return 0, b"", b""

        inputs = {
            "text": "你好。", "mode": "voice_clone",
            "reference_audio": {"kind": "media", "mediaKind": "audio", "items": [{"kind": "audio", "locator": {"type": "path", "value": str(ref)}}]},
        }
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider(repo).execute(self.ctx(inputs=inputs, config={"family": "voxcpm2"}))
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(Path(captured["ref"]).name, "clone_ref_trimmed.wav")
        self.assertEqual(captured["info"], (1, 2, rate, 12 * rate))
        filename = result.outputs["voice_track"]["items"][0]["filename"]
        receipt = json.loads((self.run_dir / "outputs" / "media" / filename).with_suffix(".wav.audio-source.json").read_text())
        self.assertEqual(receipt["referenceTrimmedFromSec"], 15.0)

    async def test_voxcpm2_clone_keeps_reference_within_encoder_capacity(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        rate = 48000
        ref = self.run_dir / "inputs" / "files" / "short_clone_ref.wav"
        ref.write_bytes(pcm_wav(8 * rate))
        captured: dict = {}

        async def spawn(argv, **_kw):
            captured["ref"] = argv[argv.index("--voice-ref") + 1]
            Path(argv[argv.index("--out") + 1]).write_bytes(pcm_wav(100))
            return 0, b"", b""

        inputs = {
            "text": "你好。", "mode": "voice_clone",
            "reference_audio": {"kind": "media", "mediaKind": "audio", "items": [{"kind": "audio", "locator": {"type": "path", "value": str(ref)}}]},
        }
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider(repo).execute(self.ctx(inputs=inputs, config={"family": "voxcpm2"}))
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(captured["ref"], str(ref.resolve()))
        filename = result.outputs["voice_track"]["items"][0]["filename"]
        receipt = json.loads((self.run_dir / "outputs" / "media" / filename).with_suffix(".wav.audio-source.json").read_text())
        self.assertNotIn("referenceTrimmedFromSec", receipt)

    async def test_voxcpm2_bypasses_ming3_length_guards_and_chunking(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        long_ref = self.run_dir / "inputs" / "files" / "long_ref_vox.wav"
        pcm = b"\x00\x00" * 25000
        long_ref.write_bytes(
            struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(pcm), b"WAVE", b"fmt ", 16, 1, 1, 1000, 2000, 2, 16, b"data", len(pcm)) + pcm
        )
        long_ref_input = {"kind": "media", "mediaKind": "audio", "items": [{"kind": "audio", "locator": {"type": "path", "value": str(long_ref)}}]}
        captured = []
        async def spawn(argv, **_kw):
            captured.extend(argv)
            Path(argv[argv.index("--out") + 1]).write_bytes(wav())
            return 0, b"", b""
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            res = await self.provider(repo).execute(
                self.ctx(
                    inputs={"text": "长台词" * 50, "mode": "voice_clone", "reference_audio": long_ref_input, "reference_text": "字" * 150},
                    config={"family": "voxcpm2"},
                )
            )
        self.assertEqual(res.status, "completed", res.error_message)
        self.assertNotIn("--text-chunk-mode", captured)
        self.assertNotIn("--text-chunk-size", captured)

    async def test_voxcpm2_custom_voice_and_voice_id_rejection(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        captured = []
        async def spawn(argv, **_kw):
            captured.extend(argv)
            Path(argv[argv.index("--out") + 1]).write_bytes(wav())
            return 0, b"", b""
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            ok = await self.provider(repo).execute(self.ctx(inputs={"text": "你好"}, config={"family": "voxcpm2"}))
        self.assertEqual(ok.status, "completed", ok.error_message)
        self.assertEqual(captured[captured.index("--task") + 1], "tts")
        bad = await self.provider(repo).execute(self.ctx(inputs={"text": "你好", "voice_id": "US_Emma"}, config={"family": "voxcpm2"}))
        self.assertEqual(bad.status, "failed")
        self.assertEqual(bad.error_code, "AUDIOCPP_TTS_UNKNOWN_VOICE_ID")

    async def test_auto_family_resolution_and_missing_explicit_model_fails_closed(self):
        cases = (
            ({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model), "defaultFamily": "ming3_tts"}, "ming3_tts"),
            ({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model), "defaultFamily": ""}, "voxcpm2"),
            ({**self.settings, "voxcpm2ModelPath": "", "defaultFamily": ""}, "ming3_tts"),
        )
        for cfg_row, expected in cases:
            with self.subTest(expected=expected, defaultFamily=cfg_row["defaultFamily"]):
                captured = []
                async def spawn(argv, **_kw):
                    captured.extend(argv)
                    Path(argv[argv.index("--out") + 1]).write_bytes(wav())
                    return 0, b"", b""
                with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
                    res = await self.provider(Repo(cfg_row)).execute(self.ctx(inputs={"text": "你好"}, config={"family": "auto"}))
                self.assertEqual(res.status, "completed", res.error_message)
                self.assertEqual(captured[captured.index("--family") + 1], expected)

        # Explicit voxcpm2 with only ming3 configured fails closed
        with patch.object(audiocpp_tts, "run_process", new=AsyncMock()) as spawn:
            res = await self.provider(Repo(self.settings)).execute(self.ctx(inputs={"text": "你好"}, config={"family": "voxcpm2"}))
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "AUDIOCPP_TTS_NOT_CONFIGURED")
            spawn.assert_not_awaited()

    # --- qwen3_tts voice_design (voice_clone remains voxcpm2) ---

    def qwen3_repo(self, **overrides):
        return Repo({
            **self.settings,
            "voxcpm2ModelPath": str(self.voxcpm2_model),
            "qwen3TtsModelPath": str(self.qwen3_model),
            "defaultFamily": "qwen3_tts",
            **overrides,
        })

    async def test_voice_design_routes_to_qwen3_while_clone_stays_voxcpm2(self):
        provider = self.provider(self.qwen3_repo())
        settings = await provider._settings_snapshot()
        self.assertEqual(provider._resolve_family_for_mode("auto", "voice_design", settings), "qwen3_tts")
        self.assertEqual(provider._resolve_family_for_mode("auto", "voice_clone", settings), "voxcpm2")
        self.assertEqual(provider._resolve_family_for_mode("auto", "custom_voice", settings), "voxcpm2")

    async def test_qwen3_voice_design_uses_first_class_instruct_and_pinned_seed(self):
        captured = []

        async def spawn(argv, **_kw):
            captured.extend(argv)
            Path(argv[argv.index("--out") + 1]).write_bytes(pcm_wav(240, rate=24000))
            return 0, b"", b""

        with patch.object(audiocpp_tts, "run_process", side_effect=spawn) as proc:
            result = await self.provider(self.qwen3_repo()).execute(
                self.ctx(
                    inputs={"text": "你好。", "mode": "voice_design", "voice_description": "温暖、清晰"},
                    config={"family": "auto"},
                )
            )
        self.assertEqual(result.status, "completed", result.error_message)
        proc.assert_awaited_once()
        args = {captured[i]: captured[i + 1] for i in range(1, len(captured) - 1) if captured[i].startswith("--") and captured[i] != "--metrics"}
        self.assertEqual(args["--task"], "vdes")
        self.assertEqual(args["--family"], "qwen3_tts")
        self.assertEqual(args["--model"], str(self.qwen3_model.resolve()))
        self.assertEqual(args["--instruct"], "温暖、清晰")
        # No caller seed: the provider must pin 12345 instead of the factory's random default.
        self.assertEqual(args["--seed"], "12345")
        self.assertEqual(args["--text"], "你好。")
        self.assertNotIn("--request-option", captured)
        self.assertNotIn("--request-sequence", captured)
        filename = result.outputs["voice_track"]["items"][0]["filename"]
        receipt = json.loads((self.run_dir / "outputs" / "media" / filename).with_suffix(".wav.audio-source.json").read_text())
        self.assertEqual(receipt["family"], "qwen3_tts")
        self.assertEqual(receipt["mode"], "voice_design")
        self.assertEqual(receipt["seed"], 12345)
        self.assertEqual(receipt["sampleRate"], 24000)

    async def test_qwen3_voice_design_is_single_call_and_clone_argv_stays_voxcpm2(self):
        long_text = ("旁" * 100 + "。") * 3
        calls = []

        async def spawn(argv, **_kw):
            calls.append(list(argv))
            output = Path(argv[argv.index("--out") + 1])
            output.write_bytes(pcm_wav(120, rate=24000 if "qwen3_tts" in argv else 48000))
            return 0, b"", b""

        repo = self.qwen3_repo()
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn) as proc:
            designed = await self.provider(repo).execute(self.ctx(inputs={"text": long_text, "mode": "voice_design", "voice_description": "温暖"}, config={"family": "auto"}))
            self.assertEqual(designed.status, "completed", designed.error_message)
            proc.assert_awaited_once()
        self.assertEqual(calls[0][calls[0].index("--text") + 1], long_text)
        self.assertNotIn("--request-sequence", calls[0])

        calls.clear()
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            cloned = await self.provider(repo).execute(self.ctx(inputs={**self.inputs, "mode": "voice_clone", "seed": 7}, config={"family": "auto"}))
        self.assertEqual(cloned.status, "completed", cloned.error_message)
        clone_args = calls[0]
        self.assertEqual(clone_args[clone_args.index("--family") + 1], "voxcpm2")
        self.assertEqual(clone_args[clone_args.index("--model") + 1], str(self.voxcpm2_model.resolve()))
        self.assertEqual(clone_args[clone_args.index("--seed") + 1], "7")
        self.assertIn("--voice-ref", clone_args)
        self.assertNotIn("--instruct", clone_args)

    async def test_qwen3_missing_model_fails_closed_before_spawn(self):
        provider = self.provider()
        for row in (
            {**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model), "defaultFamily": "qwen3_tts", "qwen3TtsModelPath": ""},
            {**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model), "defaultFamily": "qwen3_tts", "qwen3TtsModelPath": str(self.root / "missing-qwen3.gguf")},
        ):
            with patch.object(audiocpp_tts, "run_process", new=AsyncMock()) as spawn:
                result = await self.provider(Repo(row)).execute(self.ctx(inputs={"text": "你好。", "mode": "voice_design", "voice_description": "温和"}, config={"family": "qwen3_tts"}))
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.error_code, "AUDIOCPP_TTS_NOT_CONFIGURED")
                spawn.assert_not_awaited()

    async def test_qwen3_model_setting_is_read_with_legacy_empty_default(self):
        settings = await self.provider()._settings_snapshot()
        self.assertEqual(settings["qwen3TtsModelPath"], "")
        self.assertIn("qwen3_tts", self.provider()._SUPPORTED_CONFIG_FAMILIES)

    # --- voxcpm2 long-text segmentation ---

    def sequence_spawn(self, calls, batches, frame_for):
        """Fake spawn for `--request-sequence` runs: writes segment wavs plus a manifest."""
        async def spawn(argv, **_kw):
            calls.append(list(argv))
            request_file = Path(argv[argv.index("--request-sequence") + 1])
            requests = json.loads(request_file.read_text(encoding="utf-8"))
            self.assertIsInstance(requests, list)
            batches.append(requests)
            out_dir = Path(argv[argv.index("--out-dir") + 1])
            entries = []
            for index in range(len(requests)):
                frames = frame_for(index)
                (out_dir / f"request_{index}.wav").write_bytes(pcm_wav(frames))
                entries.append({"id": f"request_{index}", "sample_rate": 48000, "channels": 1, "samples": frames})
            Path(argv[argv.index("--batch-manifest-out") + 1]).write_text(
                json.dumps({"requests": entries, "chapters": []}), encoding="utf-8"
            )
            return 0, b"", b""
        return spawn

    def test_split_text_into_segments_packs_sentences_within_limit(self):
        split = audiocpp_tts.AudioCppTtsProvider._split_text_into_segments
        self.assertEqual(split("第一句。第二句！第三句？", 10), ["第一句。第二句！", "第三句？"])
        self.assertEqual(split("Hello world! Again?", 40), ["Hello world! Again?"])
        self.assertEqual(split("Hello. World. End", 14), ["Hello. World.", "End"])
        self.assertEqual(split("第一行\n第二行\n", 5), ["第一行", "第二行"])
        self.assertEqual(split("一二三四五", 5), ["一二三四五"])
        self.assertEqual(split("一二三四五六", 5), ["一二三四五", "六"])
        self.assertEqual(split("甲" * 400, 160), ["甲" * 160, "甲" * 160, "甲" * 80])

    def test_split_text_into_segments_falls_back_to_clauses_then_hard_cut(self):
        split = audiocpp_tts.AudioCppTtsProvider._split_text_into_segments
        self.assertEqual(split("一二三四，五六七八，九十十一", 6), ["一二三四，", "五六七八，", "九十十一"])
        self.assertEqual(split("abcdefgh", 3), ["abc", "def", "gh"])
        self.assertEqual(split("  第一句。\u3000第二句。  ", 160), ["第一句。\u3000第二句。"])
        self.assertEqual(split(" \u3000 \n ", 160), [])
        for text in ("台词。", " 台词 ", "没有标点的长句" * 5, "a"):
            self.assertTrue(split(text, 160))

    def test_segment_pause_follows_trailing_punctuation(self):
        pause = audiocpp_tts.AudioCppTtsProvider._segment_pause_seconds
        for sentence_end in ("你好。", "你好！", "hello?", "hello!", "你好…"):
            self.assertEqual(pause(sentence_end), 0.32)
        for clause_end in ("你好，", "hello,", "你好、", "你好；", "你好：", "hello:"):
            self.assertEqual(pause(clause_end), 0.16)
        for other in ("你好", "你好\n", "hello"):
            self.assertEqual(pause(other), 0.22)

    def test_concat_segment_wavs_preserves_frames_and_metadata(self):
        provider = self.provider()
        parts = [self.root / f"seg_{index}.wav" for index in range(3)]
        for path, frames in zip(parts, (100, 200, 300)):
            path.write_bytes(pcm_wav(frames))
        out = self.root / "joined.wav"
        pauses = [0.32, 0.16]
        details = provider._concat_segment_wavs(parts, pauses, out)
        expected = 600 + round(0.32 * 48000) + round(0.16 * 48000) + 2 * round(0.06 * 48000)
        self.assertEqual(wav_info(out), (1, 2, 48000, expected))
        self.assertEqual([entry["index"] for entry in details], [0, 1, 2])
        self.assertEqual([entry["chars"] for entry in details], [0, 0, 0])
        # Pure-silence segments are kept whole instead of being trimmed to nothing.
        self.assertEqual([(entry["trimLeadSec"], entry["trimTailSec"], entry["silent"]) for entry in details],
                         [(0.0, 0.0, True)] * 3)
        self.assertEqual(
            [entry["sha256"] for entry in details], [sha256(path.read_bytes()).hexdigest() for path in parts]
        )
        self.assertAlmostEqual(details[1]["durationSec"], 200 / 48000)

    def test_concat_segment_wavs_trims_model_silence_and_pads_edges(self):
        provider = self.provider()
        rate = 48000
        lead, tone, tail = 12000, 24000, 13248  # 0.25 s / 0.5 s / 0.276 s
        parts = []
        for index in range(2):
            path = self.root / f"trim_{index}.wav"
            path.write_bytes(pcm_wav_with_silence(lead, tone, tail))
            parts.append(path)
        out = self.root / "trim_joined.wav"
        details = provider._concat_segment_wavs(parts, [0.32], out)
        margin = round(0.02 * rate)
        kept = tone + margin * 2
        expected = kept * 2 + round(0.32 * rate) + 2 * round(0.06 * rate)
        self.assertEqual(wav_info(out), (1, 2, rate, expected))
        for entry in details:
            self.assertIs(entry["silent"], False)
            self.assertEqual(entry["trimLeadSec"], round((lead - margin) / rate, 3))
            self.assertEqual(entry["trimTailSec"], round((tail - margin) / rate, 3))
        runs = signal_runs(out, 800, rate)
        self.assertEqual(len(runs), 2)
        # 20 ms guard on both sides + the configured pause.
        self.assertAlmostEqual(runs[1][0] - runs[0][1], 0.32 + 0.04, delta=0.02)

    def test_concat_segment_wavs_never_collapses_silent_or_quiet_segments(self):
        provider = self.provider()
        rate = 48000
        silent = self.root / "silent.wav"
        silent.write_bytes(pcm_wav(4800))
        quiet = self.root / "quiet.wav"
        quiet.write_bytes(pcm_wav_with_silence(0, 4800, 0, amplitude=100))
        out = self.root / "silent_joined.wav"
        details = provider._concat_segment_wavs([silent, quiet], [0.2], out)
        self.assertEqual([entry["silent"] for entry in details], [True, True])
        self.assertEqual([(entry["trimLeadSec"], entry["trimTailSec"]) for entry in details], [(0.0, 0.0)] * 2)
        expected = 4800 + 4800 + round(0.2 * rate) + 2 * round(0.06 * rate)
        self.assertEqual(wav_info(out), (1, 2, rate, expected))

    def test_concat_segment_wavs_fails_closed_on_incompatible_segments(self):
        provider = self.provider()
        mono = self.root / "mono.wav"
        mono.write_bytes(pcm_wav(100))
        other_rate = self.root / "rate.wav"
        other_rate.write_bytes(pcm_wav(100, rate=24000))
        stereo = self.root / "stereo.wav"
        stereo.write_bytes(pcm_wav(100, channels=2))
        for paths, pauses, fragment in (
            ([], [], "为空"),
            ([mono], [0.2], "不匹配"),
            ([mono, other_rate], [0.2], "不一致"),
            ([mono, stereo], [0.2], "不一致"),
        ):
            with self.subTest(fragment=fragment), self.assertRaises(ApiError) as err:
                provider._concat_segment_wavs(paths, pauses, self.root / "bad.wav")
            self.assertEqual(err.exception.code, "AUDIOCPP_TTS_INVALID_OUTPUT")
            self.assertIn(fragment, err.exception.message)

    async def test_voxcpm2_long_text_voice_clone_segments_and_concatenates(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        unit = "这是一段较长的中文旁白内容，用于验证长文本分段合成时的音色稳定性和拼接结果是可靠的。"
        text = unit * 10
        segments = self.provider()._split_text_into_segments(text)
        self.assertGreater(len(segments), 1)
        self.assertLessEqual(len(segments), 12)
        calls, batches = [], []
        with patch.object(audiocpp_tts, "run_process", side_effect=self.sequence_spawn(calls, batches, lambda i: 240 + i)):
            result = await self.provider(repo).execute(
                self.ctx(
                    inputs={**self.inputs, "mode": "voice_clone", "text": text, "seed": 7},
                    config={"family": "voxcpm2"},
                )
            )
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(len(calls), 1)
        argv = calls[0]
        for flag in ("--request-sequence", "--out-dir", "--batch-manifest-out"):
            self.assertIn(flag, argv)
        for flag in ("--text", "--out", "--seed", "--voice-ref", "--request-option"):
            self.assertNotIn(flag, argv)
        sent = [request for batch in batches for request in batch]
        self.assertEqual([request["text"] for request in sent], segments)
        self.assertTrue(all(request["voice_ref"] == str(self.ref.resolve()) for request in sent))
        self.assertTrue(all(request["seed"] == 7 for request in sent))
        frames = sum(240 + index for index in range(len(sent)))
        pauses = [self.provider()._segment_pause_seconds(segment) for segment in segments[:-1]]
        expected = frames + sum(round(pause * 48000) for pause in pauses) + 2 * round(0.06 * 48000)
        filename = result.outputs["voice_track"]["items"][0]["filename"]
        media = self.run_dir / "outputs" / "media" / filename
        self.assertEqual(wav_info(media), (1, 2, 48000, expected))
        receipt = json.loads(media.with_suffix(".wav.audio-source.json").read_text())
        self.assertEqual(receipt["segmented"], True)
        self.assertEqual(receipt["provider"], "core.audiocpp_tts")
        self.assertEqual(receipt["family"], "voxcpm2")
        self.assertEqual(receipt["model"], "voxcpm2.gguf")
        self.assertEqual(receipt["stepId"], "voice")
        self.assertEqual(receipt["mode"], "voice_clone")
        self.assertEqual(len(receipt["segments"]), len(segments))
        self.assertEqual([entry["chars"] for entry in receipt["segments"]], [len(segment) for segment in segments])
        self.assertEqual([entry["index"] for entry in receipt["segments"]], list(range(len(segments))))
        self.assertEqual(receipt["segmentPauseSec"], pauses)
        self.assertEqual(receipt["textSha256"], sha256(text.encode("utf-8")).hexdigest())
        self.assertAlmostEqual(receipt["durationSec"], expected / 48000)

    async def test_voxcpm2_segmented_receipt_reports_trimmed_silence(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        rate = 48000
        lead, tone, tail = 12000, 24000, 13248  # 0.25 s / 0.5 s / 0.276 s
        text = ("旁" * 100 + "。") * 2
        segments = self.provider()._split_text_into_segments(text)
        self.assertEqual(len(segments), 2)
        messages = []

        async def spawn(argv, **_kw):
            requests = json.loads(Path(argv[argv.index("--request-sequence") + 1]).read_text(encoding="utf-8"))
            messages.append(requests)
            out_dir = Path(argv[argv.index("--out-dir") + 1])
            entries = []
            for index in range(len(requests)):
                (out_dir / f"request_{index}.wav").write_bytes(pcm_wav_with_silence(lead, tone, tail))
                entries.append({"id": f"request_{index}", "sample_rate": rate, "channels": 1, "samples": lead + tone + tail})
            Path(argv[argv.index("--batch-manifest-out") + 1]).write_text(
                json.dumps({"requests": entries}), encoding="utf-8"
            )
            return 0, b"", b""

        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider(repo).execute(
                self.ctx(inputs={**self.inputs, "mode": "voice_clone", "text": text}, config={"family": "voxcpm2"})
            )
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(len(messages[0]), 2)
        filename = result.outputs["voice_track"]["items"][0]["filename"]
        media = self.run_dir / "outputs" / "media" / filename
        margin = round(0.02 * rate)
        expected = (tone + margin * 2) * 2 + round(0.32 * rate) + 2 * round(0.06 * rate)
        self.assertEqual(wav_info(media), (1, 2, rate, expected))
        runs = signal_runs(media, 800, rate)
        self.assertEqual(len(runs), 2)
        self.assertAlmostEqual(runs[1][0] - runs[0][1], 0.36, delta=0.02)
        receipt = json.loads(media.with_suffix(".wav.audio-source.json").read_text())
        self.assertEqual(receipt["segmentPauseSec"], [0.32])
        self.assertEqual(
            [(entry["trimLeadSec"], entry["trimTailSec"]) for entry in receipt["segments"]],
            [(round((lead - margin) / rate, 3), round((tail - margin) / rate, 3))] * 2,
        )

    async def test_voxcpm2_segments_apply_style_prefix_and_ultimate_clone_semantics(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        text = ("旁" * 100 + "。") * 2
        for extra, key, expected_text in (
            ({"emotion": "冷笑", "reference_text": "参考句子"}, "style", "(冷笑)"),
            ({"reference_text": "参考句子"}, "ultimate", None),
        ):
            segments = self.provider()._split_text_into_segments(text)
            calls, batches = [], []
            with patch.object(
                audiocpp_tts, "run_process", side_effect=self.sequence_spawn(calls, batches, lambda i: 100)
            ):
                result = await self.provider(repo).execute(
                    self.ctx(inputs={**self.inputs, "mode": "voice_clone", "text": text, **extra}, config={"family": "voxcpm2"})
                )
            self.assertEqual(result.status, "completed", result.error_message)
            sent = [request for batch in batches for request in batch]
            if key == "style":
                self.assertEqual([request["text"] for request in sent], [f"{expected_text}{segment}" for segment in segments])
                self.assertTrue(all("reference_text" not in request for request in sent))
                self.assertTrue(all("ultimate_clone" not in request for request in sent))
            else:
                self.assertEqual([request["text"] for request in sent], segments)
                self.assertTrue(all(request["reference_text"] == "参考句子" for request in sent))
                self.assertTrue(all(request["ultimate_clone"] is True for request in sent))

    async def test_voxcpm2_voice_design_anchors_first_segment_then_sequences_rest(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        text = ("旁" * 100 + "。") * 3
        segments = self.provider()._split_text_into_segments(text)
        self.assertEqual(len(segments), 3)
        calls, batches, anchors = [], [], []

        async def spawn(argv, **_kw):
            calls.append(list(argv))
            if "--out" in argv:
                anchors.append(argv[argv.index("--out") + 1])
                Path(argv[argv.index("--out") + 1]).write_bytes(pcm_wav(500))
                return 0, b"", b""
            return await self.sequence_spawn([], batches, lambda i: 300 + i)(argv)

        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider(repo).execute(
                self.ctx(
                    inputs={"text": text, "mode": "voice_design", "voice_description": "温暖、清晰"},
                    config={"family": "voxcpm2"},
                )
            )
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(anchors), 1)
        anchor_argv = calls[0]
        self.assertEqual(anchor_argv[anchor_argv.index("--task") + 1], "vdes")
        self.assertIn("--out", anchor_argv)
        self.assertNotIn("--request-sequence", anchor_argv)
        self.assertEqual(anchor_argv[anchor_argv.index("--text") + 1], "(温暖、清晰)" + segments[0])
        anchor = str(Path(anchors[0]).resolve())
        sent = [request for batch in batches for request in batch]
        self.assertEqual([request["text"] for request in sent], segments[1:])
        self.assertTrue(all(request["voice_ref"] == anchor for request in sent))
        self.assertEqual(calls[1][calls[1].index("--task") + 1], "vdes")
        frames = 500 + sum(300 + index for index in range(len(sent)))
        pauses = [self.provider()._segment_pause_seconds(segment) for segment in segments[:-1]]
        expected = frames + sum(round(pause * 48000) for pause in pauses) + 2 * round(0.06 * 48000)
        filename = result.outputs["voice_track"]["items"][0]["filename"]
        media = self.run_dir / "outputs" / "media" / filename
        self.assertEqual(wav_info(media), (1, 2, 48000, expected))
        receipt = json.loads(media.with_suffix(".wav.audio-source.json").read_text())
        self.assertEqual(receipt["segmented"], True)
        self.assertEqual(len(receipt["segments"]), 3)
        self.assertEqual(receipt["segments"][0]["chars"], len(segments[0]))
        self.assertAlmostEqual(receipt["segments"][0]["durationSec"], 500 / 48000)
        self.assertEqual(receipt["textSha256"], sha256(text.encode("utf-8")).hexdigest())

    async def test_voxcpm2_voice_design_trims_long_anchor_before_using_it_as_reference(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        text = ("旁" * 100 + "。") * 2
        self.assertEqual(len(self.provider()._split_text_into_segments(text)), 2)
        captured: dict = {}

        async def spawn(argv, **_kw):
            if "--out" in argv:
                Path(argv[argv.index("--out") + 1]).write_bytes(pcm_wav(960000))  # 20 s anchor
                return 0, b"", b""
            requests = json.loads(Path(argv[argv.index("--request-sequence") + 1]).read_text(encoding="utf-8"))
            reference = Path(requests[0]["voice_ref"])
            captured["name"] = reference.name
            captured["info"] = wav_info(reference)
            out_dir = Path(argv[argv.index("--out-dir") + 1])
            entries = []
            for index in range(len(requests)):
                (out_dir / f"request_{index}.wav").write_bytes(pcm_wav(100))
                entries.append({"id": f"request_{index}", "sample_rate": 48000, "channels": 1, "samples": 100})
            Path(argv[argv.index("--batch-manifest-out") + 1]).write_text(
                json.dumps({"requests": entries}), encoding="utf-8"
            )
            return 0, b"", b""

        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider(repo).execute(
                self.ctx(
                    inputs={"text": text, "mode": "voice_design", "voice_description": "温暖、清晰"},
                    config={"family": "voxcpm2"},
                )
            )
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(captured["name"], "design_anchor_ref.wav")
        self.assertEqual(captured["info"], (1, 2, 48000, 480000))
        filename = result.outputs["voice_track"]["items"][0]["filename"]
        media = self.run_dir / "outputs" / "media" / filename
        expected = 960000 + 100 + round(0.32 * 48000) + 2 * round(0.06 * 48000)
        self.assertEqual(wav_info(media), (1, 2, 48000, expected))
        receipt = json.loads(media.with_suffix(".wav.audio-source.json").read_text())
        self.assertEqual(len(receipt["segments"]), 2)
        self.assertAlmostEqual(receipt["segments"][0]["durationSec"], 20.0)

    async def test_voxcpm2_large_text_is_batched_at_twelve_requests(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        text = ("旁" * 100 + "。") * 13
        self.assertEqual(len(self.provider()._split_text_into_segments(text)), 13)
        calls, batches = [], []
        with patch.object(audiocpp_tts, "run_process", side_effect=self.sequence_spawn(calls, batches, lambda i: 100)):
            result = await self.provider(repo).execute(
                self.ctx(inputs={**self.inputs, "mode": "voice_clone", "text": text}, config={"family": "voxcpm2"})
            )
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(len(calls), 2)
        self.assertEqual([len(batch) for batch in batches], [12, 1])
        self.assertEqual(sum(len(batch) for batch in batches), 13)

    async def test_voxcpm2_short_text_keeps_single_request_argv(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        captured = []

        async def spawn(argv, **_kw):
            captured.extend(argv)
            Path(argv[argv.index("--out") + 1]).write_bytes(pcm_wav(100))
            return 0, b"", b""

        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider(repo).execute(
                self.ctx(inputs={**self.inputs, "mode": "voice_clone", "text": "你好。"}, config={"family": "voxcpm2"})
            )
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(captured[captured.index("--text") + 1], "你好。")
        self.assertIn("--out", captured)
        self.assertNotIn("--request-sequence", captured)
        filename = result.outputs["voice_track"]["items"][0]["filename"]
        receipt = json.loads((self.run_dir / "outputs" / "media" / filename).with_suffix(".wav.audio-source.json").read_text())
        self.assertEqual(receipt["segmented"], False)
        self.assertEqual(receipt["segments"], [])
        self.assertEqual(receipt["segmentPauseSec"], [])

    async def test_ming3_and_voxcpm2_custom_voice_never_segment(self):
        long_text = "这是一段较长的中文旁白内容，用于验证长文本分段合成时的音色稳定性和拼接结果是可靠的。" * 10
        for repo, inputs, config in (
            (self.repo, {"text": long_text, "mode": "custom_voice"}, {"family": "ming3_tts"}),
            (Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)}), {"text": long_text}, {"family": "voxcpm2"}),
        ):
            captured = []

            async def spawn(argv, **_kw):
                captured.extend(argv)
                Path(argv[argv.index("--out") + 1]).write_bytes(pcm_wav(100))
                return 0, b"", b""

            with self.subTest(config=config), patch.object(audiocpp_tts, "run_process", side_effect=spawn) as proc:
                result = await self.provider(repo).execute(self.ctx(inputs=inputs, config=config))
            self.assertEqual(result.status, "completed", result.error_message)
            proc.assert_awaited_once()
            self.assertEqual(captured[captured.index("--text") + 1], long_text)
            self.assertNotIn("--request-sequence", captured)

    async def test_voxcpm2_rejects_text_beyond_resource_guard(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        with patch.object(audiocpp_tts, "run_process", new=AsyncMock()) as spawn:
            result = await self.provider(repo).execute(
                self.ctx(
                    inputs={**self.inputs, "mode": "voice_clone", "text": "字" * 20001},
                    config={"family": "voxcpm2"},
                )
            )
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error_code, "AUDIOCPP_TTS_INVALID_INPUT")
        self.assertIn("20000", result.error_message)
        spawn.assert_not_awaited()

    async def test_voxcpm2_sequence_output_failures_never_write_receipt(self):
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        text = ("旁" * 100 + "。") * 2
        for variant in ("missing_manifest", "corrupt_segment"):
            async def spawn(argv, **_kw):
                requests = json.loads(Path(argv[argv.index("--request-sequence") + 1]).read_text(encoding="utf-8"))
                out_dir = Path(argv[argv.index("--out-dir") + 1])
                entries = []
                for index in range(len(requests)):
                    path = out_dir / f"request_{index}.wav"
                    path.write_bytes(b"garbage" if variant == "corrupt_segment" and index == 1 else pcm_wav(100))
                    entries.append({"id": f"request_{index}", "sample_rate": 48000, "channels": 1, "samples": 100})
                if variant != "missing_manifest":
                    Path(argv[argv.index("--batch-manifest-out") + 1]).write_text(
                        json.dumps({"requests": entries}), encoding="utf-8"
                    )
                return 0, b"", b""

            with self.subTest(variant=variant), patch.object(audiocpp_tts, "run_process", side_effect=spawn):
                result = await self.provider(repo).execute(
                    self.ctx(inputs={**self.inputs, "mode": "voice_clone", "text": text}, config={"family": "voxcpm2"})
                )
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.error_code, "AUDIOCPP_TTS_INVALID_OUTPUT")
            media = self.run_dir / "outputs" / "media"
            self.assertEqual(list(media.glob("*.wav")), [])
            self.assertEqual(list(media.glob("*.audio-source.json")), [])

    # --- reference audio conditioning & segment edge fade ---

    @staticmethod
    def _synth_wav_bytes(samples, rate: int = 48000, channels: int = 1) -> bytes:
        import numpy as np
        arr = np.asarray(samples, dtype=np.float64)
        if channels > 1 and arr.ndim == 1:
            arr = np.repeat(arr[:, None], channels, axis=1).reshape(-1)
        pcm = np.clip(np.rint(arr * 32767.0), -32768, 32767).astype("<i2").tobytes()
        return struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF", 36 + len(pcm), b"WAVE", b"fmt ", 16, 1, channels,
            rate, rate * channels * 2, channels * 2, 16, b"data", len(pcm),
        ) + pcm

    async def test_voxcpm2_conditions_underdriven_noisy_reference_audio(self):
        import numpy as np
        rate = 48000
        lead = np.zeros(int(0.3 * rate))
        tail = np.zeros(int(0.3 * rate))
        t = np.arange(int(3.0 * rate)) / float(rate)
        # 220 Hz voice tone (-28 dBFS active RMS) + DC offset + 40 Hz rumble
        voice = 0.056 * np.sin(2.0 * np.pi * 220.0 * t) + 0.02 + 0.03 * np.sin(2.0 * np.pi * 40.0 * t)
        signal = np.concatenate([lead, voice, tail])
        ref = self.run_dir / "inputs" / "files" / "underdriven_ref.wav"
        ref.write_bytes(self._synth_wav_bytes(signal, rate=rate))
        captured: dict = {}

        async def spawn(argv, **_kw):
            ref_used = Path(argv[argv.index("--voice-ref") + 1])
            captured["name"] = ref_used.name
            with wave.open(str(ref_used), "rb") as wf:
                captured["info"] = (wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes())
                captured["data"] = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2").astype(np.float64) / 32768.0
            Path(argv[argv.index("--out") + 1]).write_bytes(pcm_wav(100))
            return 0, b"", b""

        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        inputs = {
            "text": "你好。", "mode": "voice_clone",
            "reference_audio": {"kind": "media", "mediaKind": "audio", "items": [{"kind": "audio", "locator": {"type": "path", "value": str(ref)}}]},
        }
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider(repo).execute(self.ctx(inputs=inputs, config={"family": "voxcpm2"}))
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(captured["name"], "clone_ref_conditioned.wav")
        ch, sw, sr, frames = captured["info"]
        self.assertEqual((ch, sw, sr), (1, 2, rate))
        out = captured["data"]
        dur = frames / float(rate)
        # Leading/trailing 300ms dead silence trimmed to ~50ms guards (~3.10s vs 3.60s)
        self.assertLess(dur, 3.25)
        self.assertGreater(dur, 3.00)
        # DC removed
        self.assertLess(abs(float(np.mean(out))), 0.002)
        # 40 Hz rumble attenuated strongly relative to 220 Hz tone
        spec = np.abs(np.fft.rfft(out))
        freqs = np.fft.rfftfreq(out.size, 1.0 / rate)
        amp_40 = float(np.max(spec[(freqs >= 35) & (freqs <= 45)]))
        amp_220 = float(np.max(spec[(freqs >= 215) & (freqs <= 225)]))
        self.assertLess(amp_40 / amp_220, 0.05)
        # Active RMS normalized near -20 dBFS and peak <= -2.0 dBFS
        rms_db = 20.0 * np.log10(float(np.sqrt(np.mean(out[int(0.1 * rate):-int(0.1 * rate)] ** 2))))
        peak_db = 20.0 * np.log10(float(np.max(np.abs(out))))
        self.assertAlmostEqual(rms_db, -20.0, delta=1.5)
        self.assertLessEqual(peak_db, -1.9)
        filename = result.outputs["voice_track"]["items"][0]["filename"]
        receipt = json.loads((self.run_dir / "outputs" / "media" / filename).with_suffix(".wav.audio-source.json").read_text())
        self.assertTrue(receipt["referenceConditioning"]["applied"])
        self.assertGreater(receipt["referenceConditioning"]["gainDb"], 0.0)

    async def test_voxcpm2_attenuates_hot_reference_below_peak_ceiling(self):
        import numpy as np
        rate = 48000
        t = np.arange(int(2.0 * rate)) / float(rate)
        # Very hot signal (-0.1 dBFS peak)
        signal = 0.988 * np.sin(2.0 * np.pi * 240.0 * t)
        ref = self.run_dir / "inputs" / "files" / "hot_ref.wav"
        ref.write_bytes(self._synth_wav_bytes(signal, rate=rate))
        captured: dict = {}

        async def spawn(argv, **_kw):
            ref_used = Path(argv[argv.index("--voice-ref") + 1])
            with wave.open(str(ref_used), "rb") as wf:
                captured["data"] = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2").astype(np.float64) / 32768.0
            Path(argv[argv.index("--out") + 1]).write_bytes(pcm_wav(100))
            return 0, b"", b""

        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        inputs = {
            "text": "你好。", "mode": "voice_clone",
            "reference_audio": {"kind": "media", "mediaKind": "audio", "items": [{"kind": "audio", "locator": {"type": "path", "value": str(ref)}}]},
        }
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider(repo).execute(self.ctx(inputs=inputs, config={"family": "voxcpm2"}))
        self.assertEqual(result.status, "completed", result.error_message)
        peak_db = 20.0 * np.log10(float(np.max(np.abs(captured["data"]))))
        self.assertLessEqual(peak_db, -1.9)

    async def test_voxcpm2_pause_aware_cut_drops_mismatched_reference_text(self):
        import numpy as np
        rate = 48000
        # 10.6s speech + 0.4s clear pause (10.6..11.0s) + 3.0s speech (total 14.0s)
        t1 = np.arange(int(10.6 * rate)) / float(rate)
        t2 = np.arange(int(3.0 * rate)) / float(rate)
        signal = np.concatenate([
            0.2 * np.sin(2.0 * np.pi * 220.0 * t1),
            np.zeros(int(0.4 * rate)),
            0.2 * np.sin(2.0 * np.pi * 260.0 * t2),
        ])
        ref = self.run_dir / "inputs" / "files" / "pause_long_ref.wav"
        ref.write_bytes(self._synth_wav_bytes(signal, rate=rate))
        captured_argv: list[str] = []
        captured_dur = 0.0

        async def spawn(argv, **_kw):
            nonlocal captured_dur
            captured_argv.extend(argv)
            ref_used = Path(argv[argv.index("--voice-ref") + 1])
            with wave.open(str(ref_used), "rb") as wf:
                captured_dur = wf.getnframes() / float(wf.getframerate())
            Path(argv[argv.index("--out") + 1]).write_bytes(pcm_wav(100))
            return 0, b"", b""

        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        inputs = {
            "text": "你好。", "mode": "voice_clone", "reference_text": "全长十四秒的参考文本",
            "reference_audio": {"kind": "media", "mediaKind": "audio", "items": [{"kind": "audio", "locator": {"type": "path", "value": str(ref)}}]},
        }
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider(repo).execute(self.ctx(inputs=inputs, config={"family": "voxcpm2"}))
        self.assertEqual(result.status, "completed", result.error_message)
        # Cut landed inside the natural pause (~10.6..11.0s), not mid-syllable at 12.0s
        self.assertGreaterEqual(captured_dur, 10.5)
        self.assertLessEqual(captured_dur, 11.1)
        self.assertNotIn("--reference-text", captured_argv)
        self.assertNotIn("ultimate_clone=true", captured_argv)
        filename = result.outputs["voice_track"]["items"][0]["filename"]
        receipt = json.loads((self.run_dir / "outputs" / "media" / filename).with_suffix(".wav.audio-source.json").read_text())
        self.assertTrue(receipt["referenceConditioning"]["cutAtPause"])
        self.assertTrue(receipt["referenceConditioning"]["referenceTextDroppedDueToTrim"])
        self.assertEqual(receipt["referenceTrimmedFromSec"], 14.0)

    async def test_voxcpm2_downmixes_stereo_reference_to_mono(self):
        import numpy as np
        rate = 48000
        t = np.arange(int(1.5 * rate)) / float(rate)
        tone = 0.2 * np.sin(2.0 * np.pi * 220.0 * t)
        ref = self.run_dir / "inputs" / "files" / "stereo_ref.wav"
        ref.write_bytes(self._synth_wav_bytes(tone, rate=rate, channels=2))
        captured: dict = {}

        async def spawn(argv, **_kw):
            ref_used = Path(argv[argv.index("--voice-ref") + 1])
            with wave.open(str(ref_used), "rb") as wf:
                captured["channels"] = wf.getnchannels()
            Path(argv[argv.index("--out") + 1]).write_bytes(pcm_wav(100))
            return 0, b"", b""

        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        inputs = {
            "text": "你好。", "mode": "voice_clone",
            "reference_audio": {"kind": "media", "mediaKind": "audio", "items": [{"kind": "audio", "locator": {"type": "path", "value": str(ref)}}]},
        }
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider(repo).execute(self.ctx(inputs=inputs, config={"family": "voxcpm2"}))
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(captured["channels"], 1)
        filename = result.outputs["voice_track"]["items"][0]["filename"]
        receipt = json.loads((self.run_dir / "outputs" / "media" / filename).with_suffix(".wav.audio-source.json").read_text())
        self.assertTrue(receipt["referenceConditioning"]["downmixedMono"])

    async def test_non_pcm_reference_decodes_via_ffmpeg_and_ming3_rejects_overlong(self):
        import numpy as np
        rate = 48000
        t = np.arange(int(21.0 * rate)) / float(rate)
        decoded_wav_bytes = self._synth_wav_bytes(0.15 * np.sin(2.0 * np.pi * 220.0 * t), rate=rate)
        fake_mp3 = self.run_dir / "inputs" / "files" / "ref.mp3"
        fake_mp3.write_bytes(b"ID3-fake-mp3")

        async def mock_ffmpeg(argv, **_kw):
            self.assertIn("-c:a", argv)
            self.assertIn("pcm_s16le", argv)
            Path(argv[-1]).write_bytes(decoded_wav_bytes)
            return 0, b"", b""

        inputs = {
            "text": "短台词", "mode": "voice_clone",
            "reference_audio": {"kind": "media", "mediaKind": "audio", "items": [{"kind": "audio", "locator": {"type": "path", "value": str(fake_mp3)}}]},
        }
        with patch.object(audiocpp_tts.shutil, "which", return_value="ffmpeg"), \
                patch.object(audiocpp_tts, "run_process", side_effect=mock_ffmpeg) as proc:
            result = await self.provider().execute(self.ctx(inputs=inputs, config={"family": "ming3_tts"}))
        proc.assert_awaited_once()
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error_code, "AUDIOCPP_TTS_INVALID_INPUT")
        self.assertIn("参考音频过长", result.error_message)

    def test_concat_segment_wavs_applies_micro_fade_without_changing_frame_count(self):
        provider = self.provider()
        rate = 48000
        # Full-body constant loud tone with no zero padding
        part = self.root / "loud_seg.wav"
        part.write_bytes(pcm_wav_with_silence(0, 4800, 0, amplitude=10000, rate=rate))
        out = self.root / "faded_joined.wav"
        provider._concat_segment_wavs([part, part], [0.2], out)
        expected = 4800 * 2 + round(0.2 * rate) + 2 * round(0.06 * rate)
        self.assertEqual(wav_info(out), (1, 2, rate, expected))
        import numpy as np
        with wave.open(str(out), "rb") as wf:
            samples = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2")
        pad = round(0.06 * rate)
        # Very first active sample is faded down to ~0, mid-body stays near 10000
        self.assertLess(abs(int(samples[pad])), 50)
        self.assertGreater(abs(int(samples[pad + 2400])), 9000)

    async def test_voxcpm2_anti_alias_lpf_removes_hf_hiss_and_preserves_speech(self):
        import numpy as np
        rate = 48000
        t = np.arange(int(2.0 * rate)) / float(rate)
        # Voice (220 Hz + 3000 Hz) + neural-vocoder-triggering 9000 Hz hiss
        signal = (
            0.2 * np.sin(2.0 * np.pi * 220.0 * t)
            + 0.08 * np.sin(2.0 * np.pi * 3000.0 * t)
            + 0.08 * np.sin(2.0 * np.pi * 9000.0 * t)
        )
        ref = self.run_dir / "inputs" / "files" / "hissy_ref.wav"
        ref.write_bytes(self._synth_wav_bytes(signal, rate=rate))
        captured: dict = {}

        async def spawn(argv, **_kw):
            ref_used = Path(argv[argv.index("--voice-ref") + 1])
            with wave.open(str(ref_used), "rb") as wf:
                captured["data"] = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2").astype(np.float64) / 32768.0
            Path(argv[argv.index("--out") + 1]).write_bytes(pcm_wav(100))
            return 0, b"", b""

        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})
        inputs = {
            "text": "你好。", "mode": "voice_clone",
            "reference_audio": {"kind": "media", "mediaKind": "audio", "items": [{"kind": "audio", "locator": {"type": "path", "value": str(ref)}}]},
        }
        with patch.object(audiocpp_tts, "run_process", side_effect=spawn):
            result = await self.provider(repo).execute(self.ctx(inputs=inputs, config={"family": "voxcpm2"}))
        self.assertEqual(result.status, "completed", result.error_message)
        out = captured["data"]
        spec = np.abs(np.fft.rfft(out))
        freqs = np.fft.rfftfreq(out.size, 1.0 / rate)
        amp_220 = float(np.max(spec[(freqs >= 215) & (freqs <= 225)]))
        amp_3k = float(np.max(spec[(freqs >= 2990) & (freqs <= 3010)]))
        amp_9k = float(np.max(spec[(freqs >= 8990) & (freqs <= 9010)]))
        self.assertGreater(amp_3k / amp_220, 0.25)
        self.assertLess(amp_9k / amp_220, 0.01)
        filename = result.outputs["voice_track"]["items"][0]["filename"]
        receipt = json.loads((self.run_dir / "outputs" / "media" / filename).with_suffix(".wav.audio-source.json").read_text())
        self.assertEqual(receipt["referenceConditioning"]["lpfCutoffHz"], 6200.0)

    async def test_voxcpm2_output_headroom_scales_hot_output_and_keeps_quiet_unchanged(self):
        import numpy as np
        rate = 48000
        t = np.arange(int(0.5 * rate)) / float(rate)
        hot_wav = self._synth_wav_bytes(0.995 * np.sin(2.0 * np.pi * 220.0 * t), rate=rate)
        quiet_wav = self._synth_wav_bytes(0.1 * np.sin(2.0 * np.pi * 220.0 * t), rate=rate)
        repo = Repo({**self.settings, "voxcpm2ModelPath": str(self.voxcpm2_model)})

        for label, payload, expect_scaled in (("hot", hot_wav, True), ("quiet", quiet_wav, False)):
            async def spawn(argv, _payload=payload, **_kw):
                Path(argv[argv.index("--out") + 1]).write_bytes(_payload)
                return 0, b"", b""

            with self.subTest(label=label), patch.object(audiocpp_tts, "run_process", side_effect=spawn):
                res = await self.provider(repo).execute(
                    self.ctx(inputs={"text": "你好。", "mode": "voice_design", "voice_description": "温和"}, config={"family": "voxcpm2"})
                )
            self.assertEqual(res.status, "completed", res.error_message)
            filename = res.outputs["voice_track"]["items"][0]["filename"]
            media = self.run_dir / "outputs" / "media" / filename
            if expect_scaled:
                with wave.open(str(media), "rb") as wf:
                    out = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2").astype(np.float64) / 32768.0
                peak_db = 20.0 * np.log10(float(np.max(np.abs(out))))
                self.assertLessEqual(peak_db, -1.4)
                self.assertGreaterEqual(peak_db, -1.6)
            else:
                self.assertEqual(media.read_bytes(), quiet_wav)


if __name__ == "__main__":
    unittest.main()
