"""audio.cpp TTS contract tests: validation, process lifecycle, media and HTTP/MCP settings."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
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
        self.exe.write_bytes(b"fake")
        self.model.write_bytes(b"fake")
        self.voxcpm2_model.write_bytes(b"fake")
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

if __name__ == "__main__":
    unittest.main()
