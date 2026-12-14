"""Tests for backend v2 real generation providers and their media contracts."""
from __future__ import annotations

import asyncio
import base64
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import httpx
from uuid import uuid4

from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.credits.repo import MemoryCreditRepo
from backend.domains.runs.service import RunService
from backend.domains.settings.repo import MemorySettingsRepo
from backend.engine.contracts import ProviderContext
from backend.engine.providers.core import McpToolProvider, TelaProvider
from backend.engine.queue import MemoryRunStore


PNG = b"\x89PNG\r\n\x1a\n" + b"fake-image-payload"


class _MemoryTransport:
    def __init__(self, handler):
        self._handler = handler
        self.requests: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def handle_async_request(self, request):
        body = request.content
        if isinstance(body, (bytes, bytearray)) and body:
            payload = json.loads(bytes(body).decode("utf-8"))
        else:
            payload = {}
        self.requests.append(
            {
                "method": request.method,
                "url": str(request.url),
                "headers": dict(request.headers),
                "json": payload,
            }
        )
        return await self._handler(request, payload)


class _FakeMcpSettingsRepo:
    def __init__(self, url: str, *, tools: list | None = None) -> None:
        self._row = type(
            "Row",
            (),
            {
                "key": "mcp-server:magpie-image",
                "revision": 3,
                "value": {
                    "name": "Magpie Image",
                    "url": url,
                "tokenEnv": "",
                    "enabled": True,
                    "tools": tools if tools is not None else [
                        {
                            "name": "generate_image",
                            "description": "Generate one image",
                            "inputSchema": {"type": "object", "properties": {"prompt": {"type": "string"}}},
                        },
                        {
                            "name": "generation_result",
                            "description": "Read an image task result",
                            "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}},
                        },
                    ],
                },
            },
        )()

    async def get(self, key: str):
        return self._row if key == self._row.key else None

    async def list_prefix(self, prefix: str):
        return [self._row]

    async def put_checked(self, key: str, expected_revision: int, value: dict):
        raise AssertionError("provider must not mutate settings")

    async def delete_checked(self, key: str, expected_revision: int) -> bool:
        raise AssertionError("provider must not mutate settings")


class _FakeTelaSettingsRepo:
    def __init__(self, exe: Path, models: Path, checkpoint: str) -> None:
        self._row = type(
            "Row",
            (),
            {
                "key": "tela",
                "revision": 7,
                "value": {
                    "enabled": True,
                    "executablePath": str(exe),
                    "modelsPath": str(models),
                    "checkpoints": {"fl2va": checkpoint, "image": checkpoint, "ref2va": checkpoint},
                    "loras": {},
                    "textEncoder": "text_encoder.safetensors",
                    "videoVae": "video_vae.safetensors",
                    "videoVaeDecoder": "",
                    "audioVae": "audio_vae.safetensors",
                    "imageVae": "image_vae.safetensors",
                    "device": 0,
                    "vramBudget": "auto",
                    "timeoutMinutes": 1,
                },
            },
        )()

    async def get(self, key: str):
        return self._row if key == "tela" else None

    async def list_prefix(self, prefix: str):
        return []

    async def put_checked(self, key: str, expected_revision: int, value: dict):
        raise AssertionError("provider must not mutate settings")

    async def delete_checked(self, key: str, expected_revision: int) -> bool:
        raise AssertionError("provider must not mutate settings")


def _rpc_result(request_id, result):
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


class TestV2RealGenerationProviders(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="zane-v2-real-provider-test-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.run_id = uuid4()
        principal = Principal(user_id="u1", username="admin", role="admin", enabled=True)
        self._principal = principal

    def _ctx(self, *, inputs: dict, config: dict, step_id: str = "gen", item_key: str = "single", existing_receipt=None) -> ProviderContext:
        return ProviderContext(
            run_id=self.run_id,
            step_id=step_id,
            item_key=item_key,
            inputs=inputs,
            config=config,
            cancel_event=asyncio.Event(),
            existing_receipt=existing_receipt,
        )

    @unittest.skipUnless(os.name == "nt", "Windows selector event loop regression")
    def test_tela_default_runner_supports_windows_selector_event_loop(self) -> None:
        async def scenario():
            return await TelaProvider._default_runner(
                [sys.executable, "-I", "-c", "import sys; sys.stdout.write('tela-runner-ok')"],
                timeout_seconds=5,
                cancel_event=asyncio.Event(),
                cwd=self.root,
            )

        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            try:
                code, stdout, stderr = runner.run(scenario())
            except NotImplementedError:
                self.fail("Tela runner must spawn child processes with the PostgreSQL-compatible Windows event loop")
        self.assertEqual((code, stdout, stderr), (0, b"tela-runner-ok", b""))

    @unittest.skipUnless(os.name == "nt", "Windows selector event loop regression")
    def test_tela_default_runner_timeout_terminates_child_on_selector_event_loop(self) -> None:
        async def scenario():
            return await TelaProvider._default_runner(
                [sys.executable, "-I", "-c", "import time; time.sleep(30)"],
                timeout_seconds=0.2,
                cancel_event=asyncio.Event(),
                cwd=self.root,
            )

        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            with self.assertRaises(ApiError) as raised:
                runner.run(scenario())
        self.assertEqual(raised.exception.code, "TELA_PROCESS_TIMEOUT")

    @unittest.skipUnless(os.name == "nt", "Windows selector event loop regression")
    def test_tela_default_runner_cancel_returns_runcancelled_with_busy_default_executor(self) -> None:
        async def scenario():
            cancel = asyncio.Event()
            cancel.set()
            release = threading.Event()
            executor = ThreadPoolExecutor(max_workers=1)
            executor.submit(release.wait, 30)
            try:
                with mock.patch("asyncio.to_thread", side_effect=AssertionError("runner must not use the shared default executor")):
                    return await TelaProvider._default_runner(
                        [sys.executable, "-I", "-c", "import time; time.sleep(30)"],
                        timeout_seconds=5,
                        cancel_event=cancel,
                        cwd=self.root,
                    )
            finally:
                release.set()
                executor.shutdown(wait=True)

        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            with self.assertRaises(ApiError) as raised:
                runner.run(scenario())
        self.assertEqual(raised.exception.code, "RUN_CANCELLED")

    def test_mcp_connection_accepts_discovered_tool_objects_and_rejects_unknown_names(self) -> None:
        settings = _FakeMcpSettingsRepo(
            "http://127.0.0.1:3425/mcp/magpie/image",
            tools=[{"name": "generate_image", "inputSchema": {"type": "object"}}],
        )
        provider = McpToolProvider(settings_repo=settings)

        async def scenario() -> None:
            connection = await provider._connection({"connectionId": "magpie-image", "toolName": "generate_image"})
            self.assertEqual(connection["tools"][0]["name"], "generate_image")
            with self.assertRaises(ApiError) as raised:
                await provider._connection({"connectionId": "magpie-image", "toolName": "unlisted_tool"})
            self.assertEqual(raised.exception.code, "MCP_TOOL_NOT_DISCOVERED")

        asyncio.run(scenario())

    def test_mcp_connection_keeps_legacy_string_tool_allowlist(self) -> None:
        provider = McpToolProvider(
            settings_repo=_FakeMcpSettingsRepo(
                "http://127.0.0.1:3425/mcp/magpie/image",
                tools=["generate_image"],
            )
        )

        async def scenario() -> None:
            connection = await provider._connection({"connectionId": "magpie-image", "toolName": "generate_image"})
            self.assertEqual(connection["tools"], ["generate_image"])

        asyncio.run(scenario())

    def test_mcp_generate_image_archives_inline_image_and_polls_task_result(self) -> None:
        from httpx import Response

        calls: deque[dict] = deque(
            [
                {
                    "tool": "generate_image",
                    "content": [{"type": "text", "text": "call generation_result with id 'task-42'"}],
                    "structuredContent": {"taskId": "task-42"},
                },
                {
                    "tool": "generation_result",
                    "content": [{"type": "text", "text": "running"}],
                    "structuredContent": {"status": "running"},
                },
                {
                    "tool": "generation_result",
                    "content": [
                        {
                            "type": "image",
                            "data": base64.b64encode(PNG).decode("ascii"),
                            "mimeType": "image/png",
                        }
                    ],
                    "structuredContent": {"status": "completed"},
                },
            ]
        )
        seen: list[tuple[str, dict]] = []

        async def handler(request, payload):
            method = payload.get("method")
            if method == "tools/call":
                name = payload["params"]["name"]
                seen.append((name, payload["params"]["arguments"]))
                nxt = calls.popleft()
                return Response(200, json=_rpc_result(payload["id"], nxt))
            if method in ("initialize", "notifications/initialized"):
                result = {"protocolVersion": "2025-03-26", "capabilities": {}} if method == "initialize" else {}
                return Response(200 if method == "initialize" else 202, json=_rpc_result(payload["id"], result) if method == "initialize" else None)
            raise AssertionError(f"unexpected MCP method: {method}")

        transport = _MemoryTransport(handler)
        with mock.patch.dict("os.environ", {"MCP_TEST_TOKEN": ""}, clear=False):
            provider = McpToolProvider(
                settings_repo=_FakeMcpSettingsRepo("http://127.0.0.1:3425/mcp/magpie/image"),
                artifacts_root=self.root,
                http_client_factory=lambda: _HttpClientStub(transport),
                image_downloader=None,
                poll_interval_seconds=1,
            )

            async def scenario() -> None:
                orig_wait_for = asyncio.wait_for

                async def fast_wait_for(awaitable, timeout=None):
                    return await orig_wait_for(awaitable, timeout=0.001 if timeout else timeout)

                with mock.patch("backend.engine.providers.core.asyncio.wait_for", side_effect=fast_wait_for):
                    outcome = await provider.execute(
                        self._ctx(
                            inputs={"prompt": "a red panda"},
                            config={
                                "connectionId": "magpie-image",
                                "toolName": "generate_image",
                                "arguments": {"prompt": "{{prompt}}"},
                                "connectionRevision": 3,
                                "pollIntervalSeconds": 1,
                            },
                        )
                    )
                self.assertEqual(outcome.status, "completed", outcome.error_message)
                self.assertEqual(outcome.external_id, "task-42")
                self.assertEqual([name for name, _ in seen], ["generate_image", "generation_result", "generation_result"])
                self.assertEqual(seen[0][1], {"prompt": "a red panda"})
                self.assertEqual(seen[1][1], {"id": "task-42"})
                images = outcome.outputs["images"]
                self.assertEqual(images["kind"], "media")
                self.assertEqual(images["mediaKind"], "image")
                filename = images["items"][0]["filename"]
                self.assertTrue(filename.endswith(".png"))
                self.assertEqual((self.root / str(self.run_id) / "outputs" / "media" / filename).read_bytes(), PNG)
                markers = list((self.root / str(self.run_id) / "mcp").glob("gen-*.json"))
                self.assertEqual(len(markers), 1)
                self.assertEqual(json.loads(markers[0].read_text(encoding="utf-8"))["status"], "completed")

            asyncio.run(scenario())

    def test_mcp_existing_receipt_polls_only_and_never_resubmits(self) -> None:
        from httpx import Response

        seen: list[str] = []

        async def handler(request, payload):
            method = payload.get("method")
            if method == "tools/call":
                name = payload["params"]["name"]
                seen.append(name)
                return Response(
                    200,
                    json=_rpc_result(
                        payload["id"],
                        {
                            "content": [
                                {
                                    "type": "image",
                                    "data": base64.b64encode(PNG).decode("ascii"),
                                    "mimeType": "image/png",
                                }
                            ]
                        },
                    ),
                )
            if method == "initialize":
                return Response(200, json=_rpc_result(payload["id"], {"protocolVersion": "2025-03-26"}))
            return Response(202)

        transport = _MemoryTransport(handler)
        with mock.patch.dict("os.environ", {"MCP_TEST_TOKEN": ""}, clear=False):
            provider = McpToolProvider(
                settings_repo=_FakeMcpSettingsRepo("http://127.0.0.1:3425/mcp/magpie/image"),
                artifacts_root=self.root,
                http_client_factory=lambda: _HttpClientStub(transport),
                image_downloader=None,
                poll_interval_seconds=1,
            )
        from backend.engine.contracts import ExternalReceiptRecord, ExternalReceiptState

        receipt = ExternalReceiptRecord(
            run_id=self.run_id,
            step_id="gen",
            item_key="single",
            provider="core.mcp_tool",
            external_id="task-99",
            state=ExternalReceiptState.SUBMITTED,
            payload={},
        )

        async def scenario() -> None:
            orig_wait_for = asyncio.wait_for

            async def fast_wait_for(awaitable, timeout=None):
                return await orig_wait_for(awaitable, timeout=0.001 if timeout else timeout)

            with mock.patch("backend.engine.providers.core.asyncio.wait_for", side_effect=fast_wait_for):
                outcome = await provider.execute(
                    self._ctx(
                        inputs={"prompt": "should not submit"},
                        config={"connectionId": "magpie-image", "toolName": "generate_image", "taskResultTool": "generation_result", "pollIntervalSeconds": 1},
                        existing_receipt=receipt,
                    )
                )
            self.assertEqual(outcome.status, "completed")
            self.assertEqual(seen, ["generation_result"])

        asyncio.run(scenario())

    def test_tela_render_archives_video_and_returns_media_url(self) -> None:
        models = self.root / "models"
        (models / "diffusion_models").mkdir(parents=True)
        checkpoint = "video_model.safetensors"
        (models / "diffusion_models" / checkpoint).write_bytes(b"weights")
        for name in ("text_encoders", "vae"):
            (models / name).mkdir()
        for name in ("text_encoder.safetensors", "video_vae.safetensors", "audio_vae.safetensors"):
            (models / "vae" / name).write_bytes(b"weights") if name != "text_encoder.safetensors" else (models / "text_encoders" / name).write_bytes(b"weights")
        exe = self.root / "tela.exe"
        exe.write_bytes(b"exe")
        calls: list[tuple[list[str], str]] = []

        async def fake_run(command: list[str], *, timeout_seconds: float, cancel_event, cwd: Path) -> tuple[int, bytes, bytes]:
            output = Path(command[command.index("-o") + 1])
            output.parent.mkdir(parents=True, exist_ok=True)
            prompt = Path(command[command.index("--prompt") + 1][1:]).read_text(encoding="utf-8")
            calls.append((command, prompt))
            output.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"fake-video")
            return 0, b"", b""

        provider = TelaProvider(
            settings_repo=_FakeTelaSettingsRepo(exe, models, checkpoint),
            artifacts_root=self.root,
            command_runner=fake_run,
        )

        async def scenario() -> None:
            outcome = await provider.execute(
                self._ctx(
                    inputs={"prompt": "a cat running"},
                    config={"role": "fl2va", "vramBudget": "auto", "timeoutMinutes": 1},
                )
            )
            self.assertEqual(outcome.status, "completed", outcome.error_message)
            result = outcome.outputs["result"]
            self.assertEqual(result["kind"], "media")
            self.assertEqual(result["mediaKind"], "video")
            filename = result["items"][0]["filename"]
            self.assertTrue(filename.startswith("tela-"))
            self.assertTrue(filename.endswith(".mp4"))
            target = self.root / str(self.run_id) / "outputs" / "media" / filename
            self.assertTrue(target.is_file())
            command, prompt = calls[0]
            self.assertIn("--models", command)
            self.assertIn(Path(command[command.index("--checkpoint") + 1]).name, checkpoint)
            self.assertEqual(prompt, "a cat running")

        asyncio.run(scenario())

    def test_tela_ref2va_uses_archived_reference_without_inventing_frame_count(self) -> None:
        models = self.root / "models"
        (models / "diffusion_models").mkdir(parents=True)
        checkpoint = "video_model.safetensors"
        (models / "diffusion_models" / checkpoint).write_bytes(b"weights")
        for name in ("text_encoders", "vae"):
            (models / name).mkdir()
        for name in ("text_encoder.safetensors", "video_vae.safetensors", "audio_vae.safetensors"):
            target = models / ("text_encoders" if name.startswith("text_") else "vae") / name
            target.write_bytes(b"weights")
        exe = self.root / "tela.exe"
        exe.write_bytes(b"exe")
        reference_file = self.root / str(self.run_id) / "outputs" / "media" / "reference.png"
        reference_file.parent.mkdir(parents=True)
        reference_file.write_bytes(PNG)
        captured: list[list[str]] = []

        async def fake_run(command: list[str], *, timeout_seconds: float, cancel_event, cwd: Path) -> tuple[int, bytes, bytes]:
            captured.append(command)
            output = Path(command[command.index("-o") + 1])
            output.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"video")
            return 0, b"", b""

        provider = TelaProvider(
            settings_repo=_FakeTelaSettingsRepo(exe, models, checkpoint),
            artifacts_root=self.root,
            command_runner=fake_run,
        )

        async def scenario() -> None:
            media = {
                "kind": "media",
                "__zaneRuntime": "media",
                "mediaKind": "image",
                "items": [{
                    "id": "reference.png",
                    "kind": "image",
                    "locator": {"type": "url", "value": f"/api/v1/runs/{self.run_id}/media/reference.png"},
                    "filename": "reference.png",
                }],
            }
            outcome = await provider.execute(
                self._ctx(inputs={"prompt": "preserve the character", "references": media}, config={"role": "ref2va"})
            )
            self.assertEqual(outcome.status, "completed", outcome.error_message)
            command = captured[0]
            ref_arg = command[command.index("--ref") + 1]
            self.assertTrue(ref_arg.endswith(":1.0mp"))
            ref_path = Path(ref_arg[: -len(":1.0mp")])
            self.assertEqual(ref_path, reference_file)
            self.assertEqual(ref_path.read_bytes(), PNG)
            self.assertNotIn("--frames", command)
            result = outcome.outputs["result"]
            self.assertEqual(result["mediaKind"], "video")

        asyncio.run(scenario())

    def test_tela_uncertain_render_marker_prevents_duplicate_cli_submission(self) -> None:
        models = self.root / "models"
        (models / "diffusion_models").mkdir(parents=True)
        checkpoint = "video_model.safetensors"
        (models / "diffusion_models" / checkpoint).write_bytes(b"weights")
        for name in ("text_encoders", "vae"):
            (models / name).mkdir()
        for name in ("text_encoder.safetensors", "video_vae.safetensors", "audio_vae.safetensors"):
            target = models / ("text_encoders" if name.startswith("text_") else "vae") / name
            target.write_bytes(b"weights")
        exe = self.root / "tela.exe"
        exe.write_bytes(b"exe")
        calls = 0

        async def failing_run(command: list[str], *, timeout_seconds: float, cancel_event, cwd: Path):
            nonlocal calls
            calls += 1
            raise OSError("process result became unavailable")

        provider = TelaProvider(
            settings_repo=_FakeTelaSettingsRepo(exe, models, checkpoint),
            artifacts_root=self.root,
            command_runner=failing_run,
        )

        async def scenario() -> None:
            first = await provider.execute(self._ctx(inputs={"prompt": "a cat"}, config={"role": "fl2va"}))
            self.assertEqual(first.status, "failed")
            self.assertTrue(first.outcome_unknown)
            from backend.engine.contracts import ExternalReceiptRecord, ExternalReceiptState
            receipt = ExternalReceiptRecord(
                run_id=self.run_id,
                step_id="gen",
                item_key="single",
                provider="core.tela",
                external_id=first.external_id,
                state=ExternalReceiptState.UNKNOWN,
                payload={},
            )
            second = await provider.execute(
                self._ctx(inputs={"prompt": "a cat"}, config={"role": "fl2va"}, existing_receipt=receipt)
            )
            self.assertEqual(second.status, "failed")
            self.assertTrue(second.outcome_unknown)
            self.assertEqual(calls, 1)

        asyncio.run(scenario())

    def test_run_service_reads_provider_media_from_data_dir_root(self) -> None:
        data_dir = self.root / "data"
        run_dir = data_dir / "runs" / str(self.run_id) / "outputs" / "media"
        run_dir.mkdir(parents=True)
        (run_dir / "shot.png").write_bytes(PNG)
        store = MemoryRunStore(credit_repo=MemoryCreditRepo())
        service = RunService(
            store,
            settings_repo=MemorySettingsRepo(),
            data_dir=data_dir,
        )

        async def scenario() -> None:
            await store.submit_run(
                run_id=self.run_id,
                project_key="default",
                scene_id="scene",
                scene_version=None,
                owner_user_id=self._principal.user_id,
                package_run_id=None,
                resumed_from_run_id=None,
                rerun_from_run_id=None,
                step_count=1,
                max_reserved_credits=0,
                submission={"inputValues": {}},
                snapshot={
                    "stepStates": {"gen": {"status": "completed", "outputs": {"image": {"url": "/api/v1/runs/" + str(self.run_id) + "/media/shot.png"}}}},
                    "outputs": [{"key": "gen", "value": {"image": {"url": "/api/v1/runs/" + str(self.run_id) + "/media/shot.png"}}}],
                },
            )
            response = await service.read_run_output_media(
                str(self.run_id),
                output_key="image",
                step_id="gen",
                owner_scope=self._principal.user_id,
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(bytes(response.raw_body), PNG)

        asyncio.run(scenario())

    def test_mcp_sse_response_skips_unrelated_events(self) -> None:
        from backend.engine.providers.core import _McpStreamableHttpClient

        response = _McpStreamableHttpClient._parse_sse_response(
            'event: message\ndata: {"jsonrpc":"2.0","method":"notifications/progress","params":{"progress":1}}\n\n'
            'event: message\ndata: {"jsonrpc":"2.0","id":7,"result":{"ok":true}}\n\n',
            request_id=7,
        )

        self.assertEqual(response["result"], {"ok": True})

    def test_mcp_download_rejects_fragment_url(self) -> None:
        from backend.core.errors import ApiError

        provider = McpToolProvider(settings_repo=None, artifacts_root=self.root)

        async def scenario() -> None:
            with self.assertRaises(ApiError) as caught:
                await provider._download_image(
                    "http://127.0.0.1:3425/img.png#frag",
                    connection={"url": "http://127.0.0.1:3425/mcp/magpie/image"},
                    cancel_event=asyncio.Event(),
                    allowed_hosts=[],
                )
            self.assertEqual(caught.exception.code, "MCP_IMAGE_INVALID")

        asyncio.run(scenario())


class _HttpClientStub:
    def __init__(self, transport):
        self._transport = transport

    async def request(self, method, url, *, json_body=None, headers=None, cancel_event=None, allow_loopback=False, idempotent_retries=0):
        async with httpx.AsyncClient(transport=self._transport, follow_redirects=False) as client:
            request = client.build_request(method.upper(), url, json=json_body, headers=headers)
            return await client.send(request)


if __name__ == "__main__":
    unittest.main()
