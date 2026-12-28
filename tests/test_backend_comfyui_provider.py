"""core.comfyui executable-chain regression tests against a local mock ComfyUI server.

Run with: python -B -m pytest scripts/test_backend_comfyui_provider.py
"""
from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import tempfile
import threading
import unittest
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from pathlib import Path

from backend.engine.contracts import ExternalReceiptRecord, ExternalReceiptState, ProviderContext
from backend.engine.providers.comfyui import ComfyUiProvider

_PNG = b"\x89PNG\r\n\x1a\n" + b"mock-comfyui-image-bytes"


def _success_entry() -> dict:
    return {
        "status": {"status_str": "success", "completed": True},
        "outputs": {
            "3": {"images": [{"filename": "out.png", "subfolder": "", "type": "output"}]}
        },
    }


def _saved_media(run_id, *filenames: str) -> dict:
    """Shape of a media collection as persisted in a completed provider receipt."""
    return {
        "__zaneRuntime": "media", "mediaKind": "image",
        "items": [
            {"id": name, "kind": "image", "filename": name,
             "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/{name}"}}
            for name in filenames
        ],
    }


def _api_workflow() -> dict:
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": "author-sample.png"}},
        "2": {"class_type": "TextGenerate", "inputs": {"prompt": "author default"}},
        "3": {"class_type": "SaveImage", "inputs": {"images": ["2", 0]}},
    }


def _loopback_settings_repo(base_url: str):
    """Settings repo whose ``connections`` document holds the default loopback address."""

    class _Row:
        value = {"comfyuiBaseUrl": base_url, "workflowTimeoutMinutes": 5}

    class _Repo:
        async def get(self, key: str):
            return _Row() if key == "connections" else None

    return _Repo()


class _MockComfyUI(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state: dict = {}

    def log_message(self, *_args: object) -> None:
        return

    def _json(self, payload: object, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        path = parsed.path
        state = self.state
        state.setdefault("gets", []).append(self.path)
        if path.startswith("/api/userdata/") or path.startswith("/userdata/"):
            if state.get("workflow_status", 200) != 200:
                self._json({"error": "workflow missing"}, state["workflow_status"])
                return
            self._json(state["workflow"])
            return
        if path.startswith("/history/"):
            prompt_id = path.rsplit("/", 1)[-1]
            polls = state.setdefault("history_polls", 0)
            state["history_polls"] = polls + 1
            if state.get("pending_polls", 0) > polls:
                self._json({prompt_id: state.get("pending_entry") or {"status": {"status_str": "running"}}})
                return
            self._json({prompt_id: state.get("history_entry", _success_entry())})
            return
        if path == "/view":
            if state.get("view_status", 200) != 200:
                self._json({"error": "download failed"}, state["view_status"])
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(_PNG)))
            self.end_headers()
            self.wfile.write(_PNG)
            return
        self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        path = parsed.path
        state = self.state
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        state.setdefault("posts", []).append((path, body))
        if path == "/upload/image":
            if state.get("upload_status", 200) != 200:
                self._json({"error": "upload failed"}, state["upload_status"])
                return
            self._json({"name": "uploaded.png", "subfolder": "zane-studio", "type": "input"})
            return
        if path == "/free":
            payload = json.loads(body.decode("utf-8")) if body else {}
            state.setdefault("free_calls", []).append(payload)
            self._json({"ok": True}, state.get("free_status", 200))
            return
        if path == "/prompt":
            if state.get("prompt_status", 200) != 200:
                self._json({"error": "prompt rejected", "node_errors": {}}, state["prompt_status"])
                return
            try:
                state["submitted_graph"] = json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                state["submitted_graph"] = None
            self._json({"prompt_id": state.get("prompt_id", "prompt-1"), "number": 1})
            return
        if path == "/interrupt":
            self._json({})
            return
        self._json({"error": "not found"}, 404)


class ComfyUiProviderTests(unittest.IsolatedAsyncioTestCase):
    _state: dict = {}
    _server: ThreadingHTTPServer
    _thread: threading.Thread
    _base_url: str

    @classmethod
    def setUpClass(cls) -> None:
        cls._state = {}
        handler = type("BoundHandler", (_MockComfyUI,), {"state": cls._state})
        cls._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls._server.daemon_threads = True
        cls._base_url = f"http://127.0.0.1:{cls._server.server_port}"
        cls._thread = threading.Thread(target=cls._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._server.shutdown()
        cls._server.server_close()
        cls._thread.join(timeout=2)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="comfyui-test-")
        self.artifacts = Path(self.tmp.name) / "runs"
        self.artifacts.mkdir(parents=True, exist_ok=True)
        self._state.clear()
        self._state.update({
            "workflow": _api_workflow(),
            "history_entry": _success_entry(),
            "gets": [],
            "posts": [],
            "history_polls": 0,
            "pending_polls": 0,
        })
        self.base_url = self._base_url
        self.state = self._state
        # No injected transport: the provider must build its own loopback-capable client.
        self.provider = ComfyUiProvider(
            artifacts_root=self.artifacts,
            poll_interval_seconds=0.05, poll_max_interval_seconds=0.1,
        )
        self.provider._poll_interval = 0.005
        self.provider._poll_max_interval = 0.01

    async def asyncTearDown(self) -> None:
        await self.provider.close()
        self.tmp.cleanup()

    def _ctx(
        self,
        *,
        inputs: dict | None = None,
        config: dict | None = None,
        receipt: ExternalReceiptRecord | None = None,
        cancel: asyncio.Event | None = None,
        output_ports: tuple = (),
        run_id: UUID | None = None,
    ) -> ProviderContext:
        cfg = {
            "baseUrl": self.base_url,
            "allowLoopback": True,
            "workflowFile": "Zane/i2i_UI.json",
            "timeoutSeconds": 5,
            **(config or {}),
        }
        return ProviderContext(
            run_id or uuid4(), "render", "single", inputs or {}, cfg, cancel or asyncio.Event(),
            existing_receipt=receipt, output_ports=tuple(output_ports),
        )

    def _prompt_posts(self) -> list[tuple[str, bytes]]:
        return [(path, body) for path, body in self.state["posts"] if path == "/prompt"]

    def _image_bindings(self) -> list[dict]:
        return [
            {"key": "prompt", "direction": "input", "nodeId": "2", "property": "prompt",
             "type": "text", "sourceRef": "input.prompt", "required": True},
            {"key": "images", "direction": "output", "nodeId": "3", "property": "images", "type": "image_list"},
        ]

    async def test_text_to_image_full_chain(self) -> None:
        ctx = self._ctx(
            inputs={"prompt": "一只猫"},
            config={"bindings": self._image_bindings()},
            output_ports=({"key": "images", "type": "image_list"},),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertEqual(outcome.external_id, "prompt-1")
        self.assertIn("images", outcome.outputs)
        media = outcome.outputs["images"]
        self.assertEqual(media["mediaKind"], "image")
        self.assertEqual(len(media["items"]), 1)
        archived = self.artifacts / str(ctx.run_id) / "outputs" / "media" / media["items"][0]["filename"]
        self.assertTrue(archived.is_file())
        self.assertEqual(archived.read_bytes(), _PNG)
        graph = self.state["submitted_graph"]["prompt"]
        self.assertEqual(graph["2"]["inputs"]["prompt"], "一只猫")
        self.assertEqual(graph["2"]["class_type"], "TextGenerate")
        self.assertEqual(len(self._prompt_posts()), 1)
        self.assertGreaterEqual(self.state["history_polls"], 1)

    async def test_image_upload_binding(self) -> None:
        run_id = uuid4()
        media_dir = self.artifacts / str(run_id) / "outputs" / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        (media_dir / "source.png").write_bytes(_PNG)
        media_value = {
            "__zaneRuntime": "media", "mediaKind": "image",
            "items": [{"id": "source.png", "kind": "image", "filename": "source.png",
                       "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/source.png"}}],
        }
        cfg = {
            "baseUrl": self.base_url, "allowLoopback": True,
            "workflowFile": "Zane/i2i_UI.json", "timeoutSeconds": 5,
            "bindings": [
                {"key": "image", "direction": "input", "nodeId": "1", "property": "image", "type": "image", "sourceRef": "input.image"},
                {"key": "images", "direction": "output", "nodeId": "3", "property": "images", "type": "image_list"},
            ],
        }
        ctx = ProviderContext(
            run_id, "render", "single", {"image": media_value}, cfg, asyncio.Event(),
            output_ports=({"key": "images", "type": "image_list"},),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        uploads = [body for path, body in self.state["posts"] if path == "/upload/image"]
        self.assertEqual(len(uploads), 1)
        self.assertIn(b"zane-studio", uploads[0])
        self.assertEqual(self.state["submitted_graph"]["prompt"]["1"]["inputs"]["image"], "zane-studio/uploaded.png")

    async def test_existing_receipt_really_polls_history(self) -> None:
        receipt = ExternalReceiptRecord(
            run_id=uuid4(), step_id="render", item_key="single", provider="core.comfyui",
            external_id="prompt-1", state=ExternalReceiptState.SUBMITTED,
        )
        ctx = self._ctx(receipt=receipt, output_ports=({"key": "images", "type": "image_list"},))
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertGreaterEqual(self.state["history_polls"], 1)
        self.assertEqual(self._prompt_posts(), [])
        self.assertNotIn("polled", outcome.outputs)

    async def test_completed_receipt_without_outputs_polls_history(self) -> None:
        receipt = ExternalReceiptRecord(
            run_id=uuid4(), step_id="render", item_key="single", provider="core.comfyui",
            external_id="prompt-1", state=ExternalReceiptState.COMPLETED, payload={"outputs": {}},
        )
        ctx = self._ctx(receipt=receipt, output_ports=({"key": "images", "type": "image_list"},))
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertGreaterEqual(self.state["history_polls"], 1)
        self.assertIn("images", outcome.outputs)

    async def test_receipt_without_external_id_blocks_resubmit(self) -> None:
        receipt = ExternalReceiptRecord(
            run_id=uuid4(), step_id="render", item_key="single", provider="core.comfyui",
            external_id=None, state=ExternalReceiptState.SUBMITTING,
        )
        ctx = self._ctx(receipt=receipt)
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "failed")
        self.assertTrue(outcome.outcome_unknown)
        self.assertEqual(outcome.error_code, "EXTERNAL_OUTCOME_UNKNOWN")
        self.assertEqual(self._prompt_posts(), [])

    async def test_cancel_during_poll_interrupts_remote_job(self) -> None:
        self.state["pending_polls"] = 100
        event = asyncio.Event()

        async def cancel_soon() -> None:
            for _ in range(100):
                if self.state["history_polls"] >= 1:
                    break
                await asyncio.sleep(0.02)
            event.set()

        asyncio.create_task(cancel_soon())
        with self.assertRaises(asyncio.CancelledError):
            await self.provider.execute(self._ctx(config={"bindings": []}, cancel=event))
        self.assertGreaterEqual(self.state["history_polls"], 1)
        self.assertIn("/interrupt", [path for path, _ in self.state["posts"]])

    async def test_prompt_error_response_fails_without_fake_success(self) -> None:
        self.state["prompt_status"] = 400
        outcome = await self.provider.execute(self._ctx(config={"bindings": []}))
        self.assertEqual(outcome.status, "failed")
        self.assertIn("HTTP 400", outcome.error_message or "")
        self.assertFalse(outcome.outcome_unknown)
        self.assertEqual(outcome.receipt_state, ExternalReceiptState.FAILED)

    async def test_poll_timeout_returns_submitted_with_external_id(self) -> None:
        self.state["pending_polls"] = 100
        outcome = await self.provider.execute(self._ctx(config={"bindings": [], "timeoutSeconds": 0.3}))
        self.assertEqual(outcome.status, "submitted")
        self.assertEqual(outcome.external_id, "prompt-1")
        self.assertEqual(outcome.receipt_state, ExternalReceiptState.SUBMITTED)

    async def test_workflow_uses_double_encoded_userdata_path(self) -> None:
        outcome = await self.provider.execute(self._ctx(config={"bindings": []}))
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        workflow_gets = [p for p in self.state["gets"] if "userdata" in p]
        self.assertTrue(any("workflows%252FZane%252Fi2i_UI.json" in p for p in workflow_gets), workflow_gets)

    async def test_settings_loopback_base_url_runs_without_step_opt_in(self) -> None:
        """Default scene has no allowLoopback: a settings-provided loopback base must work."""
        provider = ComfyUiProvider(
            settings_repo=_loopback_settings_repo(self.base_url), artifacts_root=self.artifacts,
            poll_interval_seconds=0.05, poll_max_interval_seconds=0.1,
        )
        config = {"workflowFile": "Zane/i2i_UI.json", "bindings": []}
        ctx = ProviderContext(uuid4(), "render", "single", {}, config, asyncio.Event())
        try:
            outcome = await provider.execute(ctx)
        finally:
            await provider.close()
        self.assertEqual(outcome.status, "completed", outcome.error_message)

    async def test_config_loopback_base_url_without_opt_in_is_blocked(self) -> None:
        ctx = self._ctx(config={"allowLoopback": False, "bindings": []})
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "SSRF_BLOCKED")

    async def test_scalar_output_binding(self) -> None:
        self.state["history_entry"] = {
            "status": {"status_str": "success"},
            "outputs": {"2": {"project_id": "abc123", "ui": {"count": 3}}},
        }
        ctx = self._ctx(config={"bindings": [
            {"key": "projectId", "direction": "output", "nodeId": "2", "property": "project_id", "type": "text"},
            {"key": "count", "direction": "output", "nodeId": "2", "property": "count", "type": "number"},
        ]})
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertEqual(outcome.outputs.get("projectId"), "abc123")
        self.assertEqual(outcome.outputs.get("count"), 3)

    async def test_execution_error_status_fails_with_prompt_id(self) -> None:
        self.state["history_entry"] = {
            "status": {
                "status_str": "error",
                "completed": False,
                "messages": [["execution_error", {"exception_message": "CUDA out of memory"}]],
            },
            "outputs": {},
        }
        outcome = await self.provider.execute(self._ctx(config={"bindings": []}))
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "COMFYUI_EXECUTION_FAILED")
        self.assertFalse(outcome.outcome_unknown)
        self.assertEqual(outcome.receipt_state, ExternalReceiptState.FAILED)
        self.assertEqual(outcome.external_id, "prompt-1")
        self.assertIn("CUDA out of memory", outcome.error_message or "")

    async def test_missing_declared_output_fails(self) -> None:
        self.state["history_entry"] = {"status": {"status_str": "success"}, "outputs": {}}
        ctx = self._ctx(
            inputs={"prompt": "test"},
            config={"bindings": self._image_bindings()},
            output_ports=({"key": "images", "type": "image_list"},),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "COMFYUI_OUTPUT_MISSING")
        self.assertEqual(outcome.receipt_state, ExternalReceiptState.FAILED)
        self.assertEqual(outcome.external_id, "prompt-1")

    async def test_missing_declared_scalar_output_fails(self) -> None:
        ctx = self._ctx(
            inputs={"prompt": "test"},
            config={"bindings": self._image_bindings() + [
                {"key": "projectId", "direction": "output", "nodeId": "2", "property": "project_id", "type": "text"},
            ]},
            output_ports=({"key": "images", "type": "image_list"}, {"key": "projectId", "type": "text"}),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "COMFYUI_OUTPUT_MISSING")
        self.assertEqual(outcome.external_id, "prompt-1")
        self.assertNotIn("projectId", outcome.outputs)

    async def test_missing_declared_scalar_without_bindings_fails(self) -> None:
        ctx = self._ctx(
            config={"bindings": []},
            output_ports=({"key": "images", "type": "image_list"}, {"key": "projectId", "type": "text"}),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "COMFYUI_OUTPUT_MISSING")

    async def test_optional_declared_scalar_port_can_be_missing(self) -> None:
        ctx = self._ctx(
            config={"bindings": []},
            output_ports=(
                {"key": "images", "type": "image_list"},
                {"key": "note", "type": "text", "required": False},
            ),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertNotIn("note", outcome.outputs)

    async def test_optional_media_binding_can_be_missing(self) -> None:
        self.state["history_entry"] = {"status": {"status_str": "success"}, "outputs": {}}
        ctx = self._ctx(
            inputs={"prompt": "test"},
            config={"bindings": [
                {"key": "prompt", "direction": "input", "nodeId": "2", "property": "prompt",
                 "type": "text", "sourceRef": "input.prompt", "required": True},
                {"key": "images", "direction": "output", "nodeId": "3", "property": "images",
                 "type": "image_list", "required": False},
            ]},
            output_ports=({"key": "images", "type": "image_list"},),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertNotIn("images", outcome.outputs)

    async def test_optional_media_port_without_bindings_can_be_missing(self) -> None:
        self.state["history_entry"] = {"status": {"status_str": "success"}, "outputs": {}}
        ctx = self._ctx(
            config={"bindings": []},
            output_ports=({"key": "images", "type": "image_list", "required": False},),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertNotIn("images", outcome.outputs)

    async def test_output_media_count_mismatch_fails(self) -> None:
        ctx = self._ctx(
            inputs={"prompt": "test"},
            config={"bindings": self._image_bindings(), "outputMediaCounts": {"images": 2}},
            output_ports=({"key": "images", "type": "image_list"},),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "COMFYUI_OUTPUT_COUNT_MISMATCH")

    async def test_output_media_count_match_completes(self) -> None:
        ctx = self._ctx(
            inputs={"prompt": "test"},
            config={"bindings": self._image_bindings(), "outputMediaCounts": {"images": 1}},
            output_ports=({"key": "images", "type": "image_list"},),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)

    async def test_required_binding_without_value_fails_before_submit(self) -> None:
        ctx = self._ctx(config={"bindings": self._image_bindings()})
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "COMFYUI_BINDING_MISSING_VALUE")
        self.assertEqual(self._prompt_posts(), [])

    async def test_running_status_with_outputs_keeps_polling(self) -> None:
        self.state["pending_polls"] = 2
        self.state["pending_entry"] = {
            "status": {"status_str": "running"},
            "outputs": {"3": {"images": [{"filename": "partial.png", "subfolder": "", "type": "output"}]}},
        }
        ctx = self._ctx(
            inputs={"prompt": "test"},
            config={"bindings": self._image_bindings()},
            output_ports=({"key": "images", "type": "image_list"},),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertGreaterEqual(self.state["history_polls"], 3)

    async def test_output_download_failure_is_definite_failure(self) -> None:
        self.state["view_status"] = 500
        ctx = self._ctx(
            inputs={"prompt": "test"},
            config={"bindings": self._image_bindings()},
            output_ports=({"key": "images", "type": "image_list"},),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "COMFYUI_OUTPUT_DOWNLOAD_FAILED")
        self.assertFalse(outcome.outcome_unknown)
        self.assertEqual(outcome.receipt_state, ExternalReceiptState.FAILED)
        self.assertEqual(outcome.external_id, "prompt-1")

    async def test_upload_failure_is_definite_failure(self) -> None:
        run_id = uuid4()
        media_dir = self.artifacts / str(run_id) / "outputs" / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        (media_dir / "source.png").write_bytes(_PNG)
        media_value = {
            "__zaneRuntime": "media", "mediaKind": "image",
            "items": [{"id": "source.png", "kind": "image", "filename": "source.png",
                       "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/source.png"}}],
        }
        self.state["upload_status"] = 500
        cfg = {
            "baseUrl": self.base_url, "allowLoopback": True,
            "workflowFile": "Zane/i2i_UI.json", "timeoutSeconds": 5,
            "bindings": [
                {"key": "image", "direction": "input", "nodeId": "1", "property": "image", "type": "image", "sourceRef": "input.image"},
                {"key": "images", "direction": "output", "nodeId": "3", "property": "images", "type": "image_list"},
            ],
        }
        ctx = ProviderContext(
            run_id, "render", "single", {"image": media_value}, cfg, asyncio.Event(),
            output_ports=({"key": "images", "type": "image_list"},),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "COMFYUI_UPLOAD_FAILED")
        self.assertFalse(outcome.outcome_unknown)
        self.assertEqual(self._prompt_posts(), [])

    async def test_missing_declared_port_without_bindings_fails(self) -> None:
        self.state["history_entry"] = {"status": {"status_str": "success"}, "outputs": {}}
        ctx = self._ctx(
            config={"bindings": []},
            output_ports=({"key": "images", "type": "image_list"},),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "COMFYUI_OUTPUT_MISSING")

    async def test_output_media_count_extra_media_fails(self) -> None:
        self.state["history_entry"] = {
            "status": {"status_str": "success"},
            "outputs": {"3": {"images": [
                {"filename": "a.png", "subfolder": "", "type": "output"},
                {"filename": "b.png", "subfolder": "", "type": "output"},
            ]}},
        }
        ctx = self._ctx(
            inputs={"prompt": "test"},
            config={"bindings": self._image_bindings(), "outputMediaCounts": {"images": 1}},
            output_ports=({"key": "images", "type": "image_list"},),
        )
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "COMFYUI_OUTPUT_COUNT_MISMATCH")

    async def test_optional_binding_preserves_graph_default(self) -> None:
        ctx = self._ctx(config={"bindings": [
            {"key": "prompt", "direction": "input", "nodeId": "2", "property": "prompt",
             "type": "text", "sourceRef": "input.prompt", "required": False},
            {"key": "images", "direction": "output", "nodeId": "3", "property": "images", "type": "image_list"},
        ]})
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertEqual(self.state["submitted_graph"]["prompt"]["2"]["inputs"]["prompt"], "author default")

    async def test_optional_media_binding_preserves_graph_default(self) -> None:
        ctx = self._ctx(config={"bindings": [
            {"key": "image", "direction": "input", "nodeId": "1", "property": "image",
             "type": "image", "sourceRef": "input.image", "required": False},
            {"key": "images", "direction": "output", "nodeId": "3", "property": "images", "type": "image_list"},
        ]})
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        graph = self.state["submitted_graph"]["prompt"]
        self.assertEqual(graph["1"]["inputs"]["image"], "author-sample.png")
        self.assertEqual([path for path, _ in self.state["posts"] if path == "/upload/image"], [])
        self.assertEqual(len(self._prompt_posts()), 1)

    async def test_nested_comfyui_block_is_flattened(self) -> None:
        """Executor forwards step.comfyui; the provider must read the nested block itself."""
        ctx = self._ctx(config={
            "workflowFile": "",
            "comfyui": {
                "workflowFile": "Zane/i2i_UI.json",
                "bindings": [{"key": "images", "direction": "output", "nodeId": "3",
                              "property": "images", "type": "image_list"}],
            },
        })
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertIn("images", outcome.outputs)
        self.assertTrue(self.state["gets"])

    async def test_registry_provider_runs_against_settings_loopback(self) -> None:
        from backend.engine.providers.core import build_default_provider_registry

        registry = build_default_provider_registry(
            settings_repo=_loopback_settings_repo(self.base_url), artifacts_root=self.artifacts,
        )
        provider = registry.get("core.comfyui")
        self.assertIsInstance(provider, ComfyUiProvider)
        config = {"workflowFile": "Zane/i2i_UI.json", "bindings": []}
        ctx = ProviderContext(uuid4(), "render", "single", {}, config, asyncio.Event())
        outcome = await provider.execute(ctx)
        self.assertEqual(outcome.status, "completed", outcome.error_message)

    async def test_required_literal_null_fails_before_submit(self) -> None:
        ctx = self._ctx(config={"bindings": [
            {"key": "prompt", "direction": "input", "nodeId": "2", "property": "prompt",
             "type": "text", "valueSource": "literal", "literalValue": None},
        ]})
        outcome = await self.provider.execute(ctx)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "COMFYUI_BINDING_MISSING_VALUE")
        self.assertEqual(self._prompt_posts(), [])

    async def test_executor_revalidates_incomplete_completed_receipt(self) -> None:
        from types import SimpleNamespace
        from backend.engine.executor import WorkflowExecutor
        from backend.engine.contracts import ProviderRegistry
        from backend.engine.queue import MemoryRunStore
        from backend.engine.scheduler import ResourceScheduler

        registry = ProviderRegistry()
        registry.register(self.provider)
        store = MemoryRunStore()
        run_id = uuid4()
        await store.begin_external_submit(run_id, "render", "single", provider="core.comfyui")
        await store.update_external_receipt(
            run_id, "render", "single", state=ExternalReceiptState.COMPLETED,
            external_id="prompt-1", payload={"outputs": {"promptId": "prompt-1"}},
        )
        step = {
            "id": "render", "capabilityId": "core.comfyui",
            "comfyui": {"workflowFile": "Zane/i2i_UI.json", "baseUrl": self.base_url, "allowLoopback": True},
            "outputs": [{"key": "images", "type": "image_list"}],
        }
        executor = WorkflowExecutor(store, registry, ResourceScheduler())
        outcome = await executor._invoke_step_item(
            run=SimpleNamespace(run_id=run_id), step=step, item_key="single",
            resolved_inputs={}, cancel_event=asyncio.Event(),
        )
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertIn("images", outcome.outputs)
        self.assertGreater(self.state["history_polls"], 0)
        self.assertEqual(self._prompt_posts(), [])

    async def test_executor_runs_scene_shaped_comfyui_step(self) -> None:
        """End to end: scene step shape (step.comfyui, no allowLoopback) through the executor."""
        from backend.domains.runs.models import SubmitRunRequest
        from backend.domains.runs.service import RunService
        from backend.engine.executor import WorkflowExecutor
        from backend.engine.providers.core import build_default_provider_registry
        from backend.engine.queue import MemoryRunStore
        from backend.engine.scheduler import ResourceScheduler

        registry = build_default_provider_registry(
            settings_repo=_loopback_settings_repo(self.base_url), artifacts_root=self.artifacts,
        )
        store = MemoryRunStore()
        executor = WorkflowExecutor(store, registry, ResourceScheduler())
        run_service = RunService(store, executor=executor)
        workflow = {
            "steps": [
                {
                    "id": "sample",
                    "kind": "comfyui",
                    "capabilityId": "core.comfyui",
                    "capabilityVersion": "1",
                    "inputs": [{"key": "prompt", "sourceRef": "input.prompt"}],
                    "outputs": [{"key": "images", "type": "image_list"}],
                    "comfyui": {
                        "workflowFile": "Zane/i2i_UI.json",
                        "bindings": [
                            {"key": "prompt", "direction": "input", "nodeId": "2", "property": "prompt",
                             "type": "text", "sourceRef": "input.prompt", "required": True},
                            {"key": "images", "direction": "output", "nodeId": "3",
                             "property": "images", "type": "image_list"},
                        ],
                    },
                    "capabilityConfig": {"outputMediaCounts": {"images": 1}},
                }
            ]
        }
        await run_service.submit_run(
            SubmitRunRequest(
                projectKey="comfy-test", sceneId="commerce_ai",
                workflow=workflow, inputValues={"prompt": "一只猫"},
            ),
            owner_user_id=None,
            enforce_user_cap=False,
        )
        claimed = await store.claim_next("comfy-test", uuid4(), 30)
        self.assertIsNotNone(claimed)
        finished = await executor.execute_claimed(claimed)
        self.assertEqual(finished.status, "completed", finished.snapshot.get("stepStates"))
        self.assertEqual(self.state["submitted_graph"]["prompt"]["2"]["inputs"]["prompt"], "一只猫")


    # ---- completed-receipt replay validation ---------------------------

    def _completed_receipt(self, run_id: UUID, outputs: dict, *, external_id: str | None = "prompt-1") -> ExternalReceiptRecord:
        return ExternalReceiptRecord(
            run_id=run_id, step_id="render", item_key="single", provider="core.comfyui",
            external_id=external_id, state=ExternalReceiptState.COMPLETED,
            payload={"outputs": outputs},
        )

    def _receipt_ctx(self, run_id: UUID, receipt: ExternalReceiptRecord, *, counts: dict | None = None) -> ProviderContext:
        config: dict = {"bindings": self._image_bindings()}
        if counts is not None:
            config["outputMediaCounts"] = counts
        return self._ctx(
            inputs={"prompt": "test"}, receipt=receipt, config=config,
            run_id=run_id, output_ports=({"key": "images", "type": "image_list"},),
        )

    async def test_completed_receipt_with_empty_media_items_polls_history(self) -> None:
        run_id = uuid4()
        media_dir = self.artifacts / str(run_id) / "outputs" / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        receipt = self._completed_receipt(run_id, {"promptId": "prompt-1", "images": _saved_media(run_id)})
        outcome = await self.provider.execute(self._receipt_ctx(run_id, receipt))
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertGreaterEqual(self.state["history_polls"], 1)
        items = outcome.outputs["images"]["items"]
        self.assertEqual(len(items), 1)
        self.assertTrue((media_dir / items[0]["filename"]).is_file())

    async def test_completed_receipt_with_missing_archived_media_polls_history(self) -> None:
        run_id = uuid4()
        media_dir = self.artifacts / str(run_id) / "outputs" / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        receipt = self._completed_receipt(run_id, {"promptId": "prompt-1", "images": _saved_media(run_id, "missing.png")})
        outcome = await self.provider.execute(self._receipt_ctx(run_id, receipt))
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertGreaterEqual(self.state["history_polls"], 1)
        items = outcome.outputs["images"]["items"]
        self.assertEqual(len(items), 1)
        self.assertNotEqual(items[0]["filename"], "missing.png")
        self.assertTrue((media_dir / items[0]["filename"]).is_file())

    async def test_completed_receipt_media_from_another_run_is_not_replayed(self) -> None:
        run_id = uuid4()
        other_run = uuid4()
        other_dir = self.artifacts / str(other_run) / "outputs" / "media"
        other_dir.mkdir(parents=True, exist_ok=True)
        (other_dir / "shared.png").write_bytes(_PNG)
        receipt = self._completed_receipt(run_id, {"promptId": "prompt-1", "images": _saved_media(run_id, "shared.png")})
        outcome = await self.provider.execute(self._receipt_ctx(run_id, receipt))
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertGreaterEqual(self.state["history_polls"], 1)
        items = outcome.outputs["images"]["items"]
        self.assertTrue((self.artifacts / str(run_id) / "outputs" / "media" / items[0]["filename"]).is_file())

    async def test_completed_receipt_locator_from_another_run_is_not_replayed(self) -> None:
        run_id = uuid4()
        other_run = uuid4()
        for target in (run_id, other_run):
            media_dir = self.artifacts / str(target) / "outputs" / "media"
            media_dir.mkdir(parents=True, exist_ok=True)
            (media_dir / "shared.png").write_bytes(_PNG)
        outputs = {
            "promptId": "prompt-1",
            "images": {
                "__zaneRuntime": "media", "mediaKind": "image",
                "items": [{"id": "shared.png", "kind": "image", "filename": "shared.png",
                           "locator": {"type": "url", "value": f"/api/v1/runs/{other_run}/media/shared.png"}}],
            },
        }
        receipt = self._completed_receipt(run_id, outputs)
        outcome = await self.provider.execute(self._receipt_ctx(run_id, receipt))
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertGreaterEqual(self.state["history_polls"], 1)
        items = outcome.outputs["images"]["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["locator"]["value"], f"/api/v1/runs/{run_id}/media/{items[0]['filename']}")

    async def test_completed_receipt_count_mismatch_polls_history(self) -> None:
        self.state["history_entry"] = {
            "status": {"status_str": "success"},
            "outputs": {"3": {"images": [
                {"filename": "a.png", "subfolder": "", "type": "output"},
                {"filename": "b.png", "subfolder": "", "type": "output"},
            ]}},
        }
        run_id = uuid4()
        media_dir = self.artifacts / str(run_id) / "outputs" / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        (media_dir / "one.png").write_bytes(_PNG)
        receipt = self._completed_receipt(run_id, {"promptId": "prompt-1", "images": _saved_media(run_id, "one.png")})
        outcome = await self.provider.execute(self._receipt_ctx(run_id, receipt, counts={"images": 2}))
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        self.assertGreaterEqual(self.state["history_polls"], 1)
        self.assertEqual(len(outcome.outputs["images"]["items"]), 2)

    async def test_invalid_completed_receipt_without_prompt_id_fails(self) -> None:
        run_id = uuid4()
        receipt = self._completed_receipt(
            run_id, {"images": _saved_media(run_id)}, external_id=None,
        )
        outcome = await self.provider.execute(self._receipt_ctx(run_id, receipt))
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "EXTERNAL_OUTCOME_UNKNOWN")
        self.assertTrue(outcome.outcome_unknown)
        self.assertEqual(self.state["history_polls"], 0)

    async def test_yield_gpu_noop_before_submit_and_frees_once_after_submit(self) -> None:
        # Never submitted yet -> yield_gpu is a no-op
        await self.provider.yield_gpu()
        self.assertEqual(self.state.get("free_calls", []), [])

        # Submit one prompt -> yield_gpu sends POST /free with unload_models + free_memory
        outcome = await self.provider.execute(self._ctx(inputs={"prompt": "test"}))
        self.assertEqual(outcome.status, "completed", outcome.error_message)
        await self.provider.yield_gpu()
        self.assertEqual(
            self.state.get("free_calls", []),
            [{"unload_models": True, "free_memory": True}],
        )

        # Second yield_gpu without another ComfyUI submit -> no-op
        await self.provider.yield_gpu()
        self.assertEqual(len(self.state.get("free_calls", [])), 1)

    async def test_executor_yields_comfyui_only_when_switching_to_another_gpu_capability(self) -> None:
        from backend.domains.runs.models import SubmitRunRequest
        from backend.domains.runs.service import RunService
        from backend.engine.contracts import ProviderOutcome, ProviderRegistry
        from backend.engine.executor import WorkflowExecutor
        from backend.engine.queue import MemoryRunStore
        from backend.engine.scheduler import ResourceScheduler

        class _DummyExclusiveGpu:
            capability_id = "core.music"
            gpu_mode = "exclusive"
            external_receipt_required = False

            async def validate_config(self, config: dict) -> None:
                return None

            async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
                return ProviderOutcome(status="completed", outputs={"audio": "ok"})

        comfy_provider = ComfyUiProvider(
            settings_repo=_loopback_settings_repo(self.base_url),
            artifacts_root=self.artifacts,
            poll_interval_seconds=0.05,
        )
        store = MemoryRunStore()
        registry = ProviderRegistry()
        registry.register(comfy_provider)
        registry.register(_DummyExclusiveGpu())
        executor = WorkflowExecutor(store, registry, ResourceScheduler())
        run_service = RunService(store, executor=executor)

        def _comfy_step(step_id: str) -> dict:
            return {
                "id": step_id,
                "kind": "comfyui",
                "capabilityId": "core.comfyui",
                "capabilityVersion": "1",
                "inputs": [{"key": "prompt", "sourceRef": "input.prompt"}],
                "outputs": [{"key": "images", "type": "image_list"}],
                "comfyui": {
                    "workflowFile": "Zane/i2i_UI.json",
                    "bindings": self._image_bindings(),
                },
            }

        music_step = {
            "id": "music_1",
            "capabilityId": "core.music",
            "outputs": [{"key": "audio", "type": "text"}],
        }
        workflow = {
            "inputs": [{"key": "prompt", "type": "text", "required": True}],
            "steps": [_comfy_step("comfy_1"), _comfy_step("comfy_2"), music_step],
        }
        await run_service.submit_run(
            SubmitRunRequest(
                projectKey="comfy-yield-test",
                sceneId="test_scene",
                workflow=workflow,
                inputValues={"prompt": "一只猫"},
            ),
            owner_user_id=None,
            enforce_user_cap=False,
        )
        claimed = await store.claim_next("comfy-yield-test", uuid4(), 30)
        self.assertIsNotNone(claimed)
        finished = await executor.execute_claimed(claimed)
        self.assertEqual(finished.status, "completed", finished.snapshot.get("stepStates"))
        # Consecutive ComfyUI steps (comfy_1 -> comfy_2) do NOT call /free;
        # switching to core.music (comfy_2 -> music_1) calls /free exactly once.
        self.assertEqual(
            self.state.get("free_calls", []),
            [{"unload_models": True, "free_memory": True}],
        )

if __name__ == "__main__":
    unittest.main()
