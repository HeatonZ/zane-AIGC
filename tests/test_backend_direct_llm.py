"""core.llm regression tests: providerId resolution, real protocol calls, text output, bounded retries."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from PIL import Image

import httpx

from backend.domains.settings.repo import MemorySettingsRepo
from backend.engine.contracts import ProviderContext
from backend.engine.http_client import SafeHttpClient
from backend.engine.providers.core import DirectLlmProvider, build_default_provider_registry

PID = "109422c3-c27f-4a92-acb3-93ee315b863c"


def context(config=None, inputs=None, output_ports=(), run_id=None):
    return ProviderContext(run_id or uuid4(), "local_prompt", "single", inputs or {}, config or {}, asyncio.Event(),
                           output_ports=tuple(output_ports))


async def settings(base_url="https://llm.example/v1", protocol="openai-chat", api_key="sk-test-key", allow_loopback=False):
    repo = MemorySettingsRepo()
    await repo.put_checked(
        f"direct-llm-provider:{PID}", 0,
        {"name": "本机", "protocol": protocol, "baseUrl": base_url,
         "allowLoopback": allow_loopback,
         "apiKey": api_key, "apiKeyEnv": "", "models": ["group/my-chat"], "enabled": True},
    )
    return repo


class DirectLlmTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_client_no_config_must_not_fake_success(self):
        # No settings repo + no endpoint -> must fail explicitly, never return llm:<prompt>.
        result = await DirectLlmProvider().execute(context({}, {"prompt": "一只猫"}))
        self.assertEqual(result.status, "failed")
        self.assertNotIn("llm:", json.dumps(result.outputs, ensure_ascii=False))
        self.assertTrue(result.error_code)

    async def test_missing_provider_id_fails_explicitly(self):
        client = SafeHttpClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=MemorySettingsRepo())
        try:
            result = await provider.execute(context({}, {"prompt": "一只猫"}))
            self.assertEqual(result.status, "failed")
            self.assertIn("PROVIDER", str(result.error_code))
        finally:
            await client.aclose()

    async def test_openai_chat_text_output_to_declared_port(self):
        requests = []

        def handle(request):
            requests.append(request)
            return httpx.Response(200, json={"choices": [{"message": {"content": "改写后的提示词"}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        try:
            result = await provider.execute(
                context(
                    {"providerId": PID, "model": "group/my-chat", "outputMode": "text"},
                    {"prompt": "一只橘猫"},
                    output_ports=({"key": "prompt", "type": "text"},),
                )
            )
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(result.outputs.get("prompt"), "改写后的提示词")
            self.assertEqual(requests[0].url.path, "/v1/chat/completions")
            body = json.loads(requests[0].content)
            self.assertEqual(body["model"], "group/my-chat")
            self.assertEqual(requests[0].headers["Authorization"], "Bearer sk-test-key")
            self.assertNotIn("sk-test-key", json.dumps(result.outputs, ensure_ascii=False))
        finally:
            await client.aclose()

    async def test_anthropic_messages_protocol(self):
        requests = []

        def handle(request):
            requests.append(request)
            return httpx.Response(200, json={"content": [{"type": "text", "text": "anthropic 改写"}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings(protocol="anthropic"))
        try:
            result = await provider.execute(
                context({"providerId": PID, "outputMode": "text"}, {"prompt": "猫"},
                        output_ports=({"key": "prompt", "type": "text"},))
            )
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(result.outputs.get("prompt"), "anthropic 改写")
            self.assertEqual(requests[0].url.path, "/v1/messages")
            self.assertEqual(requests[0].headers["x-api-key"], "sk-test-key")
            self.assertEqual(requests[0].headers["anthropic-version"], "2023-06-01")
        finally:
            await client.aclose()

    async def test_text_blank_reply_fails(self):
        def handle(request):
            return httpx.Response(200, json={"choices": [{"message": {"content": "   "}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        try:
            result = await provider.execute(
                context({"providerId": PID, "outputMode": "text"}, {"prompt": "猫"},
                        output_ports=({"key": "prompt", "type": "text"},))
            )
            self.assertEqual(result.status, "failed")
        finally:
            await client.aclose()

    async def test_401_is_not_retried(self):
        calls = {"n": 0}

        def handle(request):
            calls["n"] += 1
            return httpx.Response(401, json={"error": {"message": "bad key"}})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        try:
            result = await provider.execute(
                context({"providerId": PID, "outputMode": "text", "retries": 2}, {"prompt": "猫"},
                        output_ports=({"key": "prompt", "type": "text"},))
            )
            self.assertEqual(result.status, "failed")
            self.assertEqual(calls["n"], 1)
            self.assertNotIn("bad key", json.dumps(result.outputs, ensure_ascii=False))
        finally:
            await client.aclose()

    async def test_503_twice_then_success_with_retries(self):
        calls = {"n": 0}

        def handle(request):
            calls["n"] += 1
            if calls["n"] <= 2:
                return httpx.Response(503, json={"error": {"message": "busy"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        try:
            result = await provider.execute(
                context({"providerId": PID, "outputMode": "text", "retries": 2}, {"prompt": "猫"},
                        output_ports=({"key": "prompt", "type": "text"},))
            )
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(result.outputs.get("prompt"), "OK")
            self.assertEqual(calls["n"], 3)
        finally:
            await client.aclose()


if __name__ == "__main__":
    unittest.main()


class SkillRefIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_executor_resolves_skill_ref_and_forwards_prompt_template(self):
        """The local H3 chain: load skill -> core.llm with skillRef + step-level promptTemplate."""
        from backend.domains.runs.models import SubmitRunRequest
        from backend.domains.runs.service import RunService
        from backend.engine.executor import WorkflowExecutor
        from backend.engine.queue import MemoryRunStore
        from backend.engine.scheduler import ResourceScheduler

        captured = {}

        def handle(request):
            captured["body"] = json.loads(request.content)
            return httpx.Response(200, json={"choices": [{"message": {"content": "H3 提示词"}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        repo = await settings()
        store = MemoryRunStore()
        registry = __import__("backend.engine.contracts", fromlist=["ProviderRegistry"]).ProviderRegistry()
        registry.register(DirectLlmProvider(http_client=client, settings_repo=repo))
        # register a fake core.code provider to emit the skill text
        from backend.engine.contracts import ExternalReceiptState, ProviderOutcome

        class SkillProvider:
            capability_id = "core.code"
            gpu_mode = "none"
            external_receipt_required = False

            async def validate_config(self, config):
                return None

            async def execute(self, ctx):
                return ProviderOutcome(status="completed", outputs={"text": "---\nSKILL BODY\n---"}, receipt_state=ExternalReceiptState.COMPLETED)

        registry.register(SkillProvider())
        executor = WorkflowExecutor(store, registry, ResourceScheduler())
        run_svc = RunService(store, executor=executor)
        try:
            await run_svc.submit_run(
                SubmitRunRequest(
                    projectKey="llm-test", sceneId="image_generation",
                    workflow={"steps": [
                        {"id": "load_skill", "kind": "capability", "capabilityId": "core.code",
                         "capabilityConfig": {}, "inputs": [], "outputs": [{"key": "text", "type": "text"}]},
                        {"id": "local_prompt", "kind": "capability", "capabilityId": "core.llm",
                         "capabilityConfig": {"providerId": PID, "outputMode": "text",
                                              "skillRef": "step.load_skill.outputs.text"},
                         "promptTemplate": "用户想画: {{input.prompt}}",
                         "inputs": [{"key": "prompt", "sourceRef": "input.prompt"}],
                         "outputs": [{"key": "prompt", "type": "text"}]},
                    ]},
                    inputValues={"prompt": "一只猫"},
                ),
                owner_user_id=None, enforce_user_cap=False,
            )
            claimed = await store.claim_next("llm-test", uuid4(), 30)
            assert claimed is not None
            finished = await executor.execute_claimed(claimed)
            self.assertEqual(finished.status, "completed", finished.snapshot.get("error"))
            messages = captured["body"]["messages"]
            system = next(m["content"] for m in messages if m["role"] == "system")
            self.assertIn("SKILL BODY", system)
            user = next(m["content"] for m in messages if m["role"] == "user")
            self.assertEqual(user, "用户想画: 一只猫")
        finally:
            await client.aclose()


class FactoryWiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_registry_factory_wiring_creates_client(self):
        """Production passes only http_client_factory (no client); core.llm must still call the model."""
        calls = {"n": 0}

        def handle(request):
            calls["n"] += 1
            return httpx.Response(200, json={"choices": [{"message": {"content": "from factory"}}]})

        repo = await settings()
        # build via registry with factory only, mirroring backend/runtime/build.py
        registry = build_default_provider_registry(
            js_worker=None, settings_repo=repo,
            http_client_factory=lambda: SafeHttpClient(
                transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"]
            ),
        )
        provider = registry.get("core.llm")
        try:
            result = await provider.execute(
                context({"providerId": PID, "outputMode": "text"}, {"prompt": "猫"},
                        output_ports=({"key": "prompt", "type": "text"},))
            )
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(result.outputs.get("prompt"), "from factory")
            self.assertEqual(calls["n"], 1)
        finally:
            pass


class RetryPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_blank_text_response_retries(self):
        calls = {"n": 0}

        def handle(request):
            calls["n"] += 1
            content = "" if calls["n"] == 1 else "filled"
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        try:
            result = await provider.execute(context(
                {"providerId": PID, "outputMode": "text", "retries": 1}, {"prompt": "猫"},
                output_ports=({"key": "prompt", "type": "text"},),
            ))
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(result.outputs["prompt"], "filled")
            self.assertEqual(calls["n"], 2)
        finally:
            await client.aclose()


class MultimodalLlmTests(unittest.IsolatedAsyncioTestCase):
    async def test_image_list_is_compressed_and_attached(self):
        captured = {}

        def handle(request):
            captured["body"] = json.loads(request.content)
            return httpx.Response(200, json={"choices": [{"message": {"content": "看到了猫"}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        repo = await settings()
        run_id = uuid4()
        with tempfile.TemporaryDirectory() as tmp:
            media_dir = Path(tmp) / str(run_id) / "outputs" / "media"
            media_dir.mkdir(parents=True)
            image_path = media_dir / "ref.png"
            Image.new("RGB", (32, 24), (230, 120, 40)).save(image_path)
            provider = DirectLlmProvider(http_client=client, settings_repo=repo, artifacts_root=Path(tmp))
            media = {"kind": "media", "__zaneRuntime": "media", "mediaKind": "image", "items": [
                {"kind": "image", "filename": "ref.png", "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/ref.png"}}
            ]}
            try:
                result = await provider.execute(context(
                    {"providerId": PID, "outputMode": "text"},
                    {"prompt": "这是什么？", "images": media},
                    output_ports=({"key": "prompt", "type": "text"},), run_id=run_id,
                ))
                self.assertEqual(result.status, "completed", result.error_message)
                content = captured["body"]["messages"][0]["content"]
                self.assertIsInstance(content, list)
                self.assertEqual(content[0]["text"], "这是什么？")
                self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
            finally:
                await client.aclose()

    async def test_video_list_extracts_bounded_frames(self):
        import io
        from unittest.mock import patch

        frame = io.BytesIO()
        Image.new("RGB", (32, 24), (10, 90, 200)).save(frame, format="JPEG")
        captured = {}

        def handle(request):
            captured["body"] = json.loads(request.content)
            return httpx.Response(200, json={"choices": [{"message": {"content": "video ok"}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        repo = await settings()
        run_id = uuid4()
        with tempfile.TemporaryDirectory() as tmp:
            media_dir = Path(tmp) / str(run_id) / "outputs" / "media"
            media_dir.mkdir(parents=True)
            (media_dir / "clip.mp4").write_bytes(b"fixture")
            provider = DirectLlmProvider(http_client=client, settings_repo=repo, artifacts_root=Path(tmp))
            media = {"kind": "media", "__zaneRuntime": "media", "mediaKind": "video", "items": [
                {"kind": "video", "filename": "clip.mp4", "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/clip.mp4"}}
            ]}
            try:
                with patch.object(DirectLlmProvider, "_extract_video_frames", return_value=[frame.getvalue()] * 4):
                    result = await provider.execute(context(
                        {"providerId": PID, "outputMode": "text"},
                        {"prompt": "总结视频", "clip": media},
                        output_ports=({"key": "prompt", "type": "text"},), run_id=run_id,
                    ))
                self.assertEqual(result.status, "completed", result.error_message)
                content = captured["body"]["messages"][0]["content"]
                self.assertEqual(len(content), 5)
                self.assertTrue(all(item["type"] == "image_url" for item in content[1:]))
            finally:
                await client.aclose()

    async def test_materialized_plain_image_list_is_attached(self):
        captured = {}

        def handle(request):
            captured["body"] = json.loads(request.content)
            return httpx.Response(200, json={"choices": [{"message": {"content": "看到了 3 张图"}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        repo = await settings()
        run_id = uuid4()
        with tempfile.TemporaryDirectory() as tmp:
            media_dir = Path(tmp) / str(run_id) / "outputs" / "media"
            media_dir.mkdir(parents=True)
            for name, color in (("a.png", (255, 0, 0)), ("b.png", (0, 255, 0)), ("c.png", (0, 0, 255))):
                Image.new("RGB", (32, 24), color).save(media_dir / name)
            provider = DirectLlmProvider(http_client=client, settings_repo=repo, artifacts_root=Path(tmp))
            plain_sheet = [
                {"id": "a.png", "kind": "image", "filename": "a.png", "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/a.png"}},
                {"id": "b.png", "kind": "image", "filename": "b.png", "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/b.png"}},
            ]
            single_item = {
                "id": "c.png", "kind": "image", "filename": "c.png",
                "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/c.png"},
            }
            try:
                result = await provider.execute(context(
                    {"providerId": PID, "outputMode": "text"},
                    {
                        "prompt": "按顺序看图",
                        "opening_sheet": plain_sheet,
                        "single_frame": single_item,
                        "metadata_list": [{"shot": 1}],
                    },
                    output_ports=({"key": "prompt", "type": "text"},), run_id=run_id,
                ))
                self.assertEqual(result.status, "completed", result.error_message)
                content = captured["body"]["messages"][0]["content"]
                self.assertIsInstance(content, list)
                self.assertEqual(len(content), 4)
                self.assertEqual(content[0]["text"], "按顺序看图")
                self.assertTrue(all(
                    part["type"] == "image_url" and part["image_url"]["url"].startswith("data:image/jpeg;base64,")
                    for part in content[1:]
                ))
            finally:
                await client.aclose()

    def _make_video(self, path: Path, *, with_audio: bool) -> None:
        import shutil, subprocess

        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not installed")
        cmd = [
            ffmpeg, "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=black:s=64x64:d=6:r=10",
        ]
        if with_audio:
            cmd.extend(["-f", "lavfi", "-i", "sine=frequency=440:duration=6", "-c:a", "aac", "-shortest"])
        cmd.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)])
        subprocess.run(cmd, check=True)

    async def test_video_media_audio_and_both_and_default(self):
        captured = []

        def handle(request):
            captured.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": "audio ok"}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        repo = await settings()
        run_id = uuid4()
        with tempfile.TemporaryDirectory() as tmp:
            media_dir = Path(tmp) / str(run_id) / "outputs" / "media"
            media_dir.mkdir(parents=True)
            self._make_video(media_dir / "clip.mp4", with_audio=True)
            provider = DirectLlmProvider(http_client=client, settings_repo=repo, artifacts_root=Path(tmp))
            media = {"kind": "media", "__zaneRuntime": "media", "mediaKind": "video", "items": [
                {"kind": "video", "filename": "clip.mp4", "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/clip.mp4"}}
            ]}
            try:
                # (a) audio only
                r_audio = await provider.execute(context(
                    {"providerId": PID, "outputMode": "text", "videoMedia": "audio"},
                    {"prompt": "审听", "video": media},
                    output_ports=({"key": "prompt", "type": "text"},), run_id=run_id,
                ))
                self.assertEqual(r_audio.status, "completed", r_audio.error_message)
                parts_a = captured[-1]["messages"][0]["content"][1:]
                self.assertEqual(sum(1 for p in parts_a if p["type"] == "input_audio"), 1)
                self.assertEqual(sum(1 for p in parts_a if p["type"] == "image_url"), 0)
                audio_part = next(p for p in parts_a if p["type"] == "input_audio")
                self.assertEqual(audio_part["input_audio"]["format"], "wav")
                self.assertTrue(len(audio_part["input_audio"]["data"]) > 100)

                # (b) both frames and audio
                r_both = await provider.execute(context(
                    {"providerId": PID, "outputMode": "text", "videoMedia": "both"},
                    {"prompt": "审视听", "video": media},
                    output_ports=({"key": "prompt", "type": "text"},), run_id=run_id,
                ))
                self.assertEqual(r_both.status, "completed", r_both.error_message)
                parts_b = captured[-1]["messages"][0]["content"][1:]
                self.assertEqual(sum(1 for p in parts_b if p["type"] == "input_audio"), 1)
                self.assertGreaterEqual(sum(1 for p in parts_b if p["type"] == "image_url"), 1)

                # (c) default (unset) stays frames only
                r_default = await provider.execute(context(
                    {"providerId": PID, "outputMode": "text"},
                    {"prompt": "只看图", "video": media},
                    output_ports=({"key": "prompt", "type": "text"},), run_id=run_id,
                ))
                self.assertEqual(r_default.status, "completed", r_default.error_message)
                parts_d = captured[-1]["messages"][0]["content"][1:]
                self.assertEqual(sum(1 for p in parts_d if p["type"] == "input_audio"), 0)
                self.assertGreaterEqual(sum(1 for p in parts_d if p["type"] == "image_url"), 1)
            finally:
                await client.aclose()

    async def test_video_media_audio_missing_track_fails(self):
        client = SafeHttpClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"choices": [{"message": {"content": "x"}}]})),
            resolver=lambda *_: ["8.8.8.8"],
        )
        repo = await settings()
        run_id = uuid4()
        with tempfile.TemporaryDirectory() as tmp:
            media_dir = Path(tmp) / str(run_id) / "outputs" / "media"
            media_dir.mkdir(parents=True)
            self._make_video(media_dir / "silent.mp4", with_audio=False)
            provider = DirectLlmProvider(http_client=client, settings_repo=repo, artifacts_root=Path(tmp))
            media = {"kind": "media", "__zaneRuntime": "media", "mediaKind": "video", "items": [
                {"kind": "video", "filename": "silent.mp4", "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/silent.mp4"}}
            ]}
            try:
                result = await provider.execute(context(
                    {"providerId": PID, "outputMode": "text", "videoMedia": "audio"},
                    {"prompt": "审听", "video": media},
                    output_ports=({"key": "prompt", "type": "text"},), run_id=run_id,
                ))
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.error_code, "LLM_AUDIO_TRACK_MISSING")
            finally:
                await client.aclose()

    async def test_anthropic_rejects_audio_attachment(self):
        client = SafeHttpClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"content": [{"text": "x"}]})),
            resolver=lambda *_: ["8.8.8.8"],
        )
        repo = await settings(protocol="anthropic")
        run_id = uuid4()
        with tempfile.TemporaryDirectory() as tmp:
            media_dir = Path(tmp) / str(run_id) / "outputs" / "media"
            media_dir.mkdir(parents=True)
            self._make_video(media_dir / "clip.mp4", with_audio=True)
            provider = DirectLlmProvider(http_client=client, settings_repo=repo, artifacts_root=Path(tmp))
            media = {"kind": "media", "__zaneRuntime": "media", "mediaKind": "video", "items": [
                {"kind": "video", "filename": "clip.mp4", "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/clip.mp4"}}
            ]}
            try:
                with patch.object(
                    DirectLlmProvider,
                    "_extract_audio_track",
                    side_effect=AssertionError("should not extract audio for anthropic"),
                ):
                    result = await provider.execute(context(
                        {"providerId": PID, "outputMode": "text", "videoMedia": "audio"},
                        {"prompt": "审听", "video": media},
                        output_ports=({"key": "prompt", "type": "text"},), run_id=run_id,
                    ))
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.error_code, "LLM_AUDIO_UNSUPPORTED")
            finally:
                await client.aclose()

    async def test_validate_config_rejects_invalid_video_media(self):
        provider = DirectLlmProvider()
        await provider.validate_config({"videoMedia": "frames"})
        await provider.validate_config({"videoMedia": "audio"})
        await provider.validate_config({"videoMedia": "both"})
        for bad in ("x", [], {}, 123, True):
            with self.assertRaises(Exception) as ctx:
                await provider.validate_config({"videoMedia": bad})
            self.assertEqual(getattr(ctx.exception, "code", None), "INVALID_LLM_CONFIG", f"bad={bad!r}")


class DirectLlmLoopbackTests(unittest.IsolatedAsyncioTestCase):
    """A provider may be explicitly allowed to target a local http endpoint.

    Loopback stays opt-in via the provider record's ``allowLoopback`` flag; a
    shared client must never be able to reach loopback for a provider that did
    not opt in.
    """

    def _start_server(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                calls.append((self.path, body))
                payload = json.dumps({"choices": [{"message": {"content": "本地改写"}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, calls

    async def test_loopback_allowed_when_opted_in(self):
        server, calls = self._start_server()
        base = f"http://127.0.0.1:{server.server_port}/v1"
        client = SafeHttpClient()  # shared transport: loopback blocked by default
        try:
            provider = DirectLlmProvider(
                http_client=client,
                settings_repo=await settings(base_url=base, allow_loopback=True),
            )
            result = await provider.execute(context(
                {"providerId": PID, "model": "group/my-chat", "outputMode": "text"},
                {"prompt": "一只橘猫"},
                output_ports=({"key": "prompt", "type": "text"},),
            ))
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(result.outputs.get("prompt"), "本地改写")
            self.assertTrue(calls)
            self.assertEqual(calls[0][0], "/v1/chat/completions")
        finally:
            await client.aclose()
            server.shutdown()
            server.server_close()

    async def test_loopback_blocked_without_opt_in(self):
        server, calls = self._start_server()
        base = f"http://127.0.0.1:{server.server_port}/v1"
        client = SafeHttpClient()
        try:
            provider = DirectLlmProvider(
                http_client=client,
                settings_repo=await settings(base_url=base, allow_loopback=False),
            )
            result = await provider.execute(context(
                {"providerId": PID, "model": "group/my-chat", "outputMode": "text"},
                {"prompt": "一只橘猫"},
                output_ports=({"key": "prompt", "type": "text"},),
            ))
            self.assertEqual(result.status, "failed")
            self.assertFalse(calls, "request must be blocked before reaching loopback")
            # SSRF guard is surfaced as a provider failure, never a fake success.
            self.assertNotEqual(result.outputs.get("prompt"), "本地改写")
        finally:
            await client.aclose()
            server.shutdown()
            server.server_close()

    async def test_loopback_local_no_key_allowed(self):
        server, calls = self._start_server()
        base = f"http://127.0.0.1:{server.server_port}/v1"
        client = SafeHttpClient()
        try:
            provider = DirectLlmProvider(
                http_client=client,
                settings_repo=await settings(base_url=base, api_key="", allow_loopback=True),
            )
            result = await provider.execute(context(
                {"providerId": PID, "model": "group/my-chat", "outputMode": "text"},
                {"prompt": "一只橘猫"},
                output_ports=({"key": "prompt", "type": "text"},),
            ))
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(result.outputs.get("prompt"), "本地改写")
            self.assertTrue(calls)
        finally:
            await client.aclose()
            server.shutdown()
            server.server_close()


class JsonOutputConstraintTests(unittest.IsolatedAsyncioTestCase):
    async def test_openai_json_mode_sends_response_format_and_injects_hint(self):
        captured = {}

        def handle(request):
            captured["body"] = json.loads(request.content)
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"title": "hello"}'}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        try:
            result = await provider.execute(context(
                {"providerId": PID, "outputMode": "json", "maxTokens": 8192},
                {"prompt": "起个标题"},
                output_ports=({"key": "title", "type": "text"},),
            ))
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(result.outputs, {"title": "hello"})
            self.assertEqual(captured["body"]["response_format"], {"type": "json_object"})
            self.assertEqual(captured["body"]["max_tokens"], 8192)
            system = next(m["content"] for m in captured["body"]["messages"] if m["role"] == "system")
            self.assertIn("JSON", system)
            self.assertIn("title", system)
        finally:
            await client.aclose()

    async def test_json_schema_downgrades_gracefully_on_400(self):
        seen_formats = []

        def handle(request):
            body = json.loads(request.content)
            seen_formats.append(body.get("response_format"))
            if "response_format" in body:
                return httpx.Response(400, json={"error": {"message": "response_format unsupported"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"a": 1}'}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        try:
            schema = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"], "additionalProperties": False}
            result = await provider.execute(context(
                {"providerId": PID, "outputMode": "json", "jsonSchema": schema},
                {"prompt": "返回 JSON"},
                output_ports=({"key": "a", "type": "json"},),
            ))
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(result.outputs, {"a": 1})
            self.assertEqual(len(seen_formats), 3)
            self.assertEqual(seen_formats[0]["type"], "json_schema")
            self.assertEqual(seen_formats[1], {"type": "json_object"})
            self.assertIsNone(seen_formats[2])
        finally:
            await client.aclose()

    async def test_fenced_and_prose_wrapped_json_extracted(self):
        replies = [
            '当然可以，下面是结果：\n```json\n{"storyboard": "脚本", "boards": [1]}\n```\n祝好！',
            '说明文字：{"storyboard": "脚本2", "boards": [2]} 以上完毕。',
        ]
        idx = {"i": 0}

        def handle(request):
            content = replies[idx["i"]]
            idx["i"] += 1
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        ports = ({"key": "storyboard", "type": "text"}, {"key": "boards", "type": "json"})
        try:
            r1 = await provider.execute(context({"providerId": PID, "outputMode": "json"}, {"prompt": "json"}, output_ports=ports))
            r2 = await provider.execute(context({"providerId": PID, "outputMode": "json"}, {"prompt": "json"}, output_ports=ports))
            self.assertEqual(r1.status, "completed", r1.error_message)
            self.assertEqual(r1.outputs, {"storyboard": "脚本", "boards": [1]})
            self.assertEqual(r2.status, "completed", r2.error_message)
            self.assertEqual(r2.outputs, {"storyboard": "脚本2", "boards": [2]})
        finally:
            await client.aclose()

    async def test_json_parse_failure_and_schema_mismatch_retry_with_repair_message(self):
        calls = []

        def handle(request):
            body = json.loads(request.content)
            calls.append(body)
            if len(calls) == 1:
                return httpx.Response(200, json={"choices": [{"message": {"content": "这里完全不是JSON"}}]})
            if len(calls) == 2:
                return httpx.Response(200, json={"choices": [{"message": {"content": '{"storyboard": "缺字段"}'}}]})
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"storyboard": "完整", "boards": []}'}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        ports = ({"key": "storyboard", "type": "text"}, {"key": "boards", "type": "json"})
        try:
            result = await provider.execute(context(
                {"providerId": PID, "outputMode": "json", "retries": 2},
                {"prompt": "输出 JSON"},
                output_ports=ports,
            ))
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(result.outputs, {"storyboard": "完整", "boards": []})
            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[1]["messages"][-1]["role"], "user")
            self.assertIn("上一次输出未通过校验", calls[1]["messages"][-1]["content"])
            self.assertIn("缺少：boards", calls[2]["messages"][-1]["content"])
        finally:
            await client.aclose()

    async def test_truncated_length_reports_clear_error_without_retry(self):
        calls = {"n": 0}

        def handle(request):
            calls["n"] += 1
            return httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": '{"storyboard": "截断了...'}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        try:
            result = await provider.execute(context(
                {"providerId": PID, "outputMode": "json", "retries": 2},
                {"prompt": "输出 JSON"},
                output_ports=({"key": "storyboard", "type": "text"},),
            ))
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.error_code, "LLM_OUTPUT_PARSE_FAILED")
            self.assertIn("max_tokens", str(result.error_message))
            self.assertEqual(calls["n"], 1)
        finally:
            await client.aclose()

    async def test_invalid_config_rejects_bad_max_tokens_and_json_schema(self):
        provider = DirectLlmProvider()
        with self.assertRaises(Exception):
            await provider.validate_config({"maxTokens": 0})
        with self.assertRaises(Exception):
            await provider.validate_config({"jsonSchema": "not-json"})
        with self.assertRaises(Exception):
            await provider.validate_config({"jsonSchema": []})

    async def test_broken_outer_json_does_not_misreport_nested_item_as_schema_mismatch(self):
        broken_outer = (
            '{"storyboard": "未转义"引号导致外层破损", '
            '"boards": [{"sheet_index": 1, "duration_sec": 8, "summary": "嵌套子对象"}]}'
        )
        client = SafeHttpClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json={"choices": [{"message": {"content": broken_outer}}]})
            ),
            resolver=lambda *_: ["8.8.8.8"],
        )
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        ports = ({"key": "storyboard", "type": "text"}, {"key": "boards", "type": "json"})
        try:
            result = await provider.execute(context(
                {"providerId": PID, "outputMode": "json", "retries": 0},
                {"prompt": "输出分镜 JSON"},
                output_ports=ports,
            ))
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.error_code, "LLM_OUTPUT_PARSE_FAILED")
            self.assertIn("外层 JSON 解析失败", str(result.error_message))
            self.assertIn("storyboard, boards", str(result.error_message))
        finally:
            await client.aclose()

    async def test_repeated_identical_schema_mismatch_stops_retrying_early(self):
        calls = {"n": 0}

        def handle(_):
            calls["n"] += 1
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"wrong": 1}'}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        ports = ({"key": "storyboard", "type": "text"}, {"key": "boards", "type": "json"})
        try:
            result = await provider.execute(context(
                {"providerId": PID, "outputMode": "json", "retries": 2},
                {"prompt": "输出 JSON"},
                output_ports=ports,
            ))
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.error_code, "LLM_OUTPUT_SCHEMA_MISMATCH")
            self.assertEqual(calls["n"], 2)
            self.assertIn("连续两次出现相同字段错配", str(result.error_message))
        finally:
            await client.aclose()

    async def test_openai_sse_streaming_text_and_json_plus_400_fallback(self):
        requests_seen: list[dict] = []

        def handle_sse(request):
            body = json.loads(request.content)
            requests_seen.append(body)
            sse = (
                'data: {"id":"chatcmpl-1","choices":[{"delta":{"content":"{\\"prompt\\": "}}]}\n\n'
                'data: {"id":"chatcmpl-1","choices":[{"delta":{"content":"\\"你好\\"}"}}]}\n\n'
                'data: {"id":"chatcmpl-1","choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
                'data: [DONE]\n\n'
            )
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

        client = SafeHttpClient(transport=httpx.MockTransport(handle_sse), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        try:
            res_json = await provider.execute(context(
                {"providerId": PID, "outputMode": "json"},
                {"prompt": "hi"},
                output_ports=({"key": "prompt", "type": "text"},),
            ))
            self.assertEqual(res_json.status, "completed", res_json.error_message)
            self.assertEqual(res_json.outputs, {"prompt": "你好"})
            self.assertEqual(res_json.external_id, "chatcmpl-1")
            self.assertTrue(requests_seen[0].get("stream"))
        finally:
            await client.aclose()

        # Provider rejecting stream=true with 400 downgrades cleanly to non-stream.
        downgrade_calls: list[dict] = []

        def handle_downgrade(request):
            body = json.loads(request.content)
            downgrade_calls.append(body)
            if body.get("stream"):
                return httpx.Response(400, json={"error": {"message": "stream not supported"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": "非流式成功"}}]})

        client2 = SafeHttpClient(transport=httpx.MockTransport(handle_downgrade), resolver=lambda *_: ["8.8.8.8"])
        provider2 = DirectLlmProvider(http_client=client2, settings_repo=await settings())
        try:
            res_text = await provider2.execute(context(
                {"providerId": PID, "outputMode": "text"},
                {"prompt": "hi"},
                output_ports=({"key": "prompt", "type": "text"},),
            ))
            self.assertEqual(res_text.status, "completed", res_text.error_message)
            self.assertEqual(res_text.outputs, {"prompt": "非流式成功"})
            self.assertEqual(len(downgrade_calls), 2)
            self.assertTrue(downgrade_calls[0].get("stream"))
            self.assertNotIn("stream", downgrade_calls[1])
        finally:
            await client2.aclose()

    async def test_429_retry_after_and_exponential_backoff(self):
        from backend.engine.providers import direct_llm as mod

        sleeps: list[float] = []
        calls = {"n": 0}

        def handle(_):
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "1.5"}, json={"error": {"message": "rate limited"}})
            if calls["n"] == 2:
                return httpx.Response(429, json={"error": {"message": "rate limited"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        try:
            with patch.object(mod, "_RATE_LIMIT_BASE_DELAY_SECONDS", 0.01), patch.object(
                mod.asyncio, "sleep", side_effect=fake_sleep
            ):
                result = await provider.execute(context(
                    {"providerId": PID, "outputMode": "text", "retries": 2},
                    {"prompt": "hi"},
                    output_ports=({"key": "prompt", "type": "text"},),
                ))
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(calls["n"], 3)
            self.assertEqual(sleeps, [1.5, 0.02])
        finally:
            await client.aclose()

    async def test_json_auto_continue_on_length_stitches_and_bounds(self):
        calls: list[dict] = []

        def handle_ok(request):
            calls.append(json.loads(request.content))
            if len(calls) == 1:
                return httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": '{"storyboard": "第一段'}}]})
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": '第二段"}'}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle_ok), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=await settings())
        try:
            result = await provider.execute(context(
                {"providerId": PID, "outputMode": "json", "autoContinueOnLength": True, "retries": 0},
                {"prompt": "输出 JSON"},
                output_ports=({"key": "storyboard", "type": "text"},),
            ))
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(result.outputs, {"storyboard": "第一段第二段"})
            self.assertEqual(len(calls), 2)
        finally:
            await client.aclose()

        bad_calls = {"n": 0}

        def handle_bad(_):
            bad_calls["n"] += 1
            return httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": '{"storyboard": "断'}}]})

        client2 = SafeHttpClient(transport=httpx.MockTransport(handle_bad), resolver=lambda *_: ["8.8.8.8"])
        provider2 = DirectLlmProvider(http_client=client2, settings_repo=await settings())
        try:
            result2 = await provider2.execute(context(
                {"providerId": PID, "outputMode": "json", "autoContinueOnLength": True, "retries": 2},
                {"prompt": "输出 JSON"},
                output_ports=({"key": "storyboard", "type": "text"},),
            ))
            self.assertEqual(result2.status, "failed")
            self.assertEqual(result2.error_code, "LLM_OUTPUT_PARSE_FAILED")
            self.assertEqual(bad_calls["n"], 2)
        finally:
            await client2.aclose()

    async def test_fallback_provider_and_model_on_429(self):
        backup_pid = "209422c3-c27f-4a92-acb3-93ee315b863d"
        repo = await settings(base_url="https://primary.example/v1")
        await repo.put_checked(
            f"direct-llm-provider:{backup_pid}", 0,
            {"name": "备用", "protocol": "openai-chat", "baseUrl": "https://backup.example/v1",
             "allowLoopback": False, "apiKey": "sk-backup", "apiKeyEnv": "", "models": ["backup-model"], "enabled": True},
        )
        seen_hosts: list[tuple[str, str]] = []

        def handle(request):
            body = json.loads(request.content)
            seen_hosts.append((request.url.host, body["model"]))
            if request.url.host == "primary.example":
                return httpx.Response(429, json={"error": {"message": "primary limited"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": "备用成功"}}]})

        client = SafeHttpClient(transport=httpx.MockTransport(handle), resolver=lambda *_: ["8.8.8.8"])
        provider = DirectLlmProvider(http_client=client, settings_repo=repo)
        try:
            result = await provider.execute(context(
                {
                    "providerId": PID,
                    "fallbackProviderId": backup_pid,
                    "fallbackModel": "backup-fast",
                    "outputMode": "text",
                    "retries": 0,
                },
                {"prompt": "hi"},
                output_ports=({"key": "prompt", "type": "text"},),
            ))
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(result.outputs, {"prompt": "备用成功"})
            self.assertEqual(seen_hosts, [("primary.example", "group/my-chat"), ("backup.example", "backup-fast")])
        finally:
            await client.aclose()
