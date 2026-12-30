"""audio.cpp ASR contract tests: configurable family, audio/video inputs, lifecycle, and HTTP/MCP settings."""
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
from backend.domains.ops.routes import _CAPABILITY_METADATA
from backend.domains.settings.system_routes import register_system_settings_routes
from backend.domains.settings.system_service import SystemSettingsService
from backend.engine.contracts import CORE_CAPABILITY_IDS, ProviderContext
from backend.engine.providers import audiocpp_asr, core


def wav() -> bytes:
    pcm = b"\x00\x00" * 32
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + len(pcm), b"WAVE", b"fmt ", 16, 1, 1, 16000, 32000, 2, 16, b"data", len(pcm),
    ) + pcm


@dataclass
class Row:
    value: dict
    revision: int = 1


class Repo:
    def __init__(self, value=None):
        self.row = Row(value) if value is not None else None

    async def get(self, key):
        return self.row if key == "audiocpp-asr" else None

    async def put_checked(self, key, revision, value):
        assert key == "audiocpp-asr"
        if revision != (self.row.revision if self.row else 0):
            raise ApiError(409, "REVISION_CONFLICT", "revision conflict")
        self.row = Row(value, revision + 1)
        return self.row


class AudioCppAsrTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.exe = self.root / "audiocpp_cli.exe"
        self.model = self.root / "asr.gguf"
        self.exe.write_bytes(b"fake")
        self.model.write_bytes(b"fake")
        self.settings = dict(
            enabled=True,
            executablePath=str(self.exe),
            modelPath=str(self.model),
            defaultFamily="qwen3_asr",
            backend="cpu",
            device=0,
            timeoutSeconds=600,
        )
        self.repo = Repo(self.settings)
        self.run_id = uuid4()
        self.run_dir = self.root / "runs" / str(self.run_id)
        audio_path = self.run_dir / "inputs" / "files" / "line.wav"
        video_path = self.run_dir / "inputs" / "files" / "clip.mp4"
        audio_path.parent.mkdir(parents=True)
        audio_path.write_bytes(wav())
        video_path.write_bytes(b"fake-mp4")
        self.audio_path = audio_path
        self.video_path = video_path
        self.audio_input = {"kind": "media", "mediaKind": "audio", "items": [{"kind": "audio", "locator": {"type": "path", "value": str(audio_path)}}]}
        self.video_input = {"kind": "media", "mediaKind": "video", "items": [{"kind": "video", "locator": {"type": "path", "value": str(video_path)}}]}

    def provider(self, repo=None):
        return audiocpp_asr.AudioCppAsrProvider(settings_repo=repo or self.repo, artifacts_root=self.root / "runs")

    def ctx(self, inputs=None, config=None):
        return ProviderContext(
            run_id=self.run_id,
            step_id="asr",
            item_key="0",
            inputs={"audio": self.audio_input} if inputs is None else inputs,
            config={} if config is None else config,
            cancel_event=asyncio.Event(),
            output_ports=({"key": "text", "type": "text"}, {"key": "transcript", "type": "json"}),
        )

    def test_registry_and_catalog(self):
        self.assertIn("core.audiocpp_asr", CORE_CAPABILITY_IDS)
        self.assertIn("core.audiocpp_asr", _CAPABILITY_METADATA)
        p = core.build_default_provider_registry(settings_repo=self.repo, artifacts_root=self.root / "runs").get("core.audiocpp_asr")
        self.assertIsInstance(p, audiocpp_asr.AudioCppAsrProvider)
        self.assertEqual(p.gpu_mode, "exclusive")
        self.assertFalse(p.external_receipt_required)

    async def test_config_family_is_optional_and_validated(self):
        provider = self.provider()
        await provider.validate_config({})
        await provider.validate_config({"family": ""})
        await provider.validate_config({"family": "ming3_asr", "language": "zh"})
        await provider.validate_config({"family": "cohere_transcribe.v2"})
        for bad in ({"family": "bad family!"}, {"family": 123}, {"language": ""}, {"language": 1}):
            with self.subTest(bad=bad), self.assertRaises(ApiError) as err:
                await provider.validate_config(bad)
            self.assertEqual(err.exception.code, "AUDIOCPP_ASR_INVALID_CONFIG")

    async def test_uses_settings_default_family_and_allows_step_override(self):
        for cfg, expected_family in (({}, "qwen3_asr"), ({"family": "cohere_transcribe"}, "cohere_transcribe")):
            captured = []

            async def spawn(argv, **_kw):
                captured.extend(argv)
                Path(argv[argv.index("--text-out") + 1]).write_text("你好世界\n", encoding="utf-8")
                return 0, b"", b""

            with patch.object(audiocpp_asr, "run_process", side_effect=spawn):
                res = await self.provider().execute(self.ctx(config=cfg))
            self.assertEqual(res.status, "completed", res.error_message)
            self.assertEqual(captured[captured.index("--task") + 1], "asr")
            self.assertEqual(captured[captured.index("--family") + 1], expected_family)
            self.assertEqual(captured[captured.index("--model") + 1], str(self.model.resolve()))
            self.assertEqual(captured[captured.index("--audio") + 1], str(self.audio_path.resolve()))
            self.assertEqual(res.outputs["text"], "你好世界")
            self.assertEqual(res.outputs["family"], expected_family)
            self.assertEqual(res.outputs["transcript"], [{"text": "你好世界"}])

    async def test_video_input_extracts_audio_track(self):
        captured = []

        async def spawn(argv, **_kw):
            captured.extend(argv)
            audio_file = Path(argv[argv.index("--audio") + 1])
            self.assertEqual(audio_file.read_bytes(), wav())
            Path(argv[argv.index("--text-out") + 1]).write_text("台词一", encoding="utf-8")
            return 0, b"", b""

        with (
            patch.object(audiocpp_asr.DirectLlmProvider, "_extract_audio_track", return_value=wav()) as extract,
            patch.object(audiocpp_asr, "run_process", side_effect=spawn),
        ):
            res = await self.provider().execute(self.ctx(inputs={"video": self.video_input}))
        extract.assert_called_once_with(self.video_path.resolve())
        self.assertEqual(res.status, "completed", res.error_message)
        self.assertEqual(res.outputs["text"], "台词一")
    async def test_ming3_audio_strips_language_tab_and_supports_prompt(self):
        captured = []

        async def spawn_asr(argv, **_kw):
            captured.extend(argv)
            Path(argv[argv.index("--text-out") + 1]).write_text("zh\t第一句台词。\n", encoding="utf-8")
            return 0, b"", b""

        with patch.object(audiocpp_asr, "run_process", side_effect=spawn_asr):
            res = await self.provider().execute(self.ctx(config={"family": "ming3_audio"}))
        self.assertEqual(res.status, "completed", res.error_message)
        self.assertEqual(res.outputs["text"], "第一句台词。")
        self.assertEqual(res.outputs["detectedLanguage"], "zh")
        self.assertEqual(res.outputs["language"], "zh")
        self.assertNotIn("--language", captured)
        self.assertNotIn("--request-option", captured)

        captured_prompt = []

        async def spawn_understand(argv, **_kw):
            captured_prompt.extend(argv)
            Path(argv[argv.index("--text-out") + 1]).write_text("人声清晰，无明显背景音乐。", encoding="utf-8")
            return 0, b"", b""

        with patch.object(audiocpp_asr, "run_process", side_effect=spawn_understand):
            res2 = await self.provider().execute(
                self.ctx(inputs={"audio": self.audio_input, "prompt": "判断是否有BGM和情绪"}, config={"family": "ming3_audio"})
            )
        self.assertEqual(res2.status, "completed", res2.error_message)
        self.assertEqual(captured_prompt[captured_prompt.index("--request-option") + 1], "prompt=判断是否有BGM和情绪")
        self.assertEqual(res2.outputs["text"], "人声清晰，无明显背景音乐。")
        self.assertNotIn("detectedLanguage", res2.outputs)
    async def test_optional_empty_sibling_media_and_empty_language_allowed(self):
        async def spawn(argv, **_kw):
            Path(argv[argv.index("--text-out") + 1]).write_text("zh\t纯转写文本\n", encoding="utf-8")
            return 0, b"", b""

        with (
            patch.object(audiocpp_asr.DirectLlmProvider, "_extract_audio_track", return_value=wav()),
            patch.object(audiocpp_asr, "run_process", side_effect=spawn),
        ):
            res_video = await self.provider().execute(
                self.ctx(inputs={"video": self.video_input, "audio": [], "language": ""}, config={"family": "ming3_audio"})
            )
            res_audio = await self.provider().execute(
                self.ctx(inputs={"audio": self.audio_input, "video": [], "language": ""}, config={"family": "ming3_audio"})
            )
        self.assertEqual(res_video.status, "completed", res_video.error_message)
        self.assertEqual(res_video.outputs["text"], "纯转写文本")
        self.assertEqual(res_audio.status, "completed", res_audio.error_message)
        self.assertEqual(res_audio.outputs["text"], "纯转写文本")

    async def test_missing_family_and_bad_inputs_never_spawn(self):
        no_family_repo = Repo({**self.settings, "defaultFamily": ""})
        with patch.object(audiocpp_asr, "run_process", new=AsyncMock()) as spawn:
            res = await self.provider(no_family_repo).execute(self.ctx(config={}))
            self.assertEqual(res.error_code, "AUDIOCPP_ASR_INVALID_CONFIG")
            for bad_inputs in ({}, {"audio": self.audio_input, "video": self.video_input}, {"audio": self.audio_input, "language": " "}):
                res = await self.provider().execute(self.ctx(inputs=bad_inputs))
                self.assertEqual(res.error_code, "AUDIOCPP_ASR_INVALID_INPUT")
            spawn.assert_not_awaited()

    async def test_settings_http_mcp_cas_and_check(self):
        registry = OperationRegistry()
        register_system_settings_routes(registry, SystemSettingsService(Repo()))
        self.assertIsNotNone(registry.get_by_mcp("update_audiocpp_asr_settings"))
        app = FastAPI()

        @app.exception_handler(ApiError)
        async def error_handler(_request, err):
            return JSONResponse(status_code=err.status_code, content={"code": err.code})

        async def context(_request):
            return RequestContext(request_id="test", principal=Principal(user_id="test", username="test", role="admin", enabled=True))

        registry.mount_fastapi(app, context)
        route = "/api/v1/settings/audiocpp-asr"
        with patch("backend.domains.settings.system_service.subprocess.run", return_value=subprocess.CompletedProcess([], 0, b"audio.cpp 0.9.8 cpu cuda", b"")):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                initial = await client.get(route)
                self.assertEqual(initial.status_code, 200)
                self.assertEqual(initial.json()["revision"], 0)
                payload = {**self.settings, "revision": 0}
                saved = await client.patch(route, json=payload)
                self.assertEqual(saved.status_code, 200, saved.text)
                self.assertEqual(saved.json()["revision"], 1)
                self.assertEqual((await client.patch(route, json=payload)).status_code, 409)
                bad_family = await client.patch(route, json={**payload, "revision": 1, "defaultFamily": "bad family!"})
                self.assertEqual(bad_family.status_code, 400)
                checked = await client.post(route + "/check", json={})
                self.assertEqual(checked.status_code, 200)
                self.assertTrue(checked.json()["ready"])
                self.assertIn("0.9.8", checked.json()["version"])
    async def test_direct_data_url_and_http_url_inputs_without_prior_archiving(self):
        import base64

        data_url = "data:audio/wav;base64," + base64.b64encode(wav()).decode("ascii")

        async def spawn(argv, **_kw):
            audio_file = Path(argv[argv.index("--audio") + 1])
            self.assertTrue(audio_file.is_file())
            self.assertEqual(audio_file.read_bytes(), wav())
            Path(argv[argv.index("--text-out") + 1]).write_text("zh\t直接输入成功\n", encoding="utf-8")
            return 0, b"", b""

        with patch.object(audiocpp_asr, "run_process", side_effect=spawn):
            res_data = await self.provider().execute(
                self.ctx(inputs={"audio": [data_url]}, config={"family": "ming3_audio"})
            )
        self.assertEqual(res_data.status, "completed", res_data.error_message)
        self.assertEqual(res_data.outputs["text"], "直接输入成功")

        class _FakeResp:
            status_code = 200
            headers = {"content-type": "video/mp4"}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def aiter_bytes(self, _size=65536):
                yield b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"

        class _FakeClient:
            def __init__(self, **_kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            def stream(self, _method, _url):
                return _FakeResp()

        with (
            patch("backend.engine.archived_media.httpx.AsyncClient", _FakeClient),
            patch.object(audiocpp_asr.DirectLlmProvider, "_extract_audio_track", return_value=wav()),
            patch.object(audiocpp_asr, "run_process", side_effect=spawn),
        ):
            res_http = await self.provider().execute(
                self.ctx(inputs={"video": ["http://127.0.0.1:8799/clip.mp4"]}, config={"family": "ming3_audio"})
            )
        self.assertEqual(res_http.status, "completed", res_http.error_message)
        self.assertEqual(res_http.outputs["text"], "直接输入成功")

    async def test_invalid_media_error_does_not_leak_tela_message(self):
        outside = self.root / "outside.mp4"
        outside.write_bytes(b"fake")
        res = await self.provider().execute(
            self.ctx(inputs={"video": [{"kind": "video", "locator": {"type": "path", "value": str(outside)}}]})
        )
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.error_code, "AUDIOCPP_ASR_INVALID_INPUT")
        self.assertNotIn("Tela", res.error_message or "")



if __name__ == "__main__":
    unittest.main()
