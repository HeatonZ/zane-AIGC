"""Tela 常驻 serve 回归：懒启动/换签名先 free/空闲释放，以及 provider 的回退与回执语义。"""
from __future__ import annotations

import asyncio
import base64
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4
from unittest.mock import patch

from backend.runtime.build import build_generation

import httpx
from PIL import Image
from pydantic import ValidationError

from backend.domains.settings.repo import MemorySettingsRepo
from backend.domains.settings.system_service import SystemSettingsService, TelaUpdateRequest
from backend.engine.contracts import ProviderContext
from backend.engine.http_client import SafeHttpClient
from backend.engine.providers.core import TelaProvider
from backend.engine.tela_serve import TelaServeManager, TelaServeUnavailable


def _png_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (2, 2), (12, 34, 56)).save(buffer, format="PNG")
    return buffer.getvalue()


PNG = _png_bytes()
MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"


class _FakeProcess:
    """替代真实 tela 子进程：只实现 serve manager 需要的进程接口。"""

    def __init__(self, command: list[str], **_kwargs: object) -> None:
        self.command = command
        self.returncode: int | None = None
        self.stdin = None
        self.stdout = None
        self.stderr = None
        self.terminated = False

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def kill(self) -> None:
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int | None:
        return self.returncode


def _transport(order: list[str], payloads: list[dict[str, object]], *, ready_after: int = 0,
               jobs_in_progress: int = 0, free_status: int = 200) -> httpx.MockTransport:
    health_calls = {"n": 0}

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if not request.headers.get("Authorization", "").startswith("Bearer "):
            order.append("unauthorized")
            return httpx.Response(401, json={"error": "invalid_api_key"})
        if path == "/health":
            health_calls["n"] += 1
            ready = health_calls["n"] > ready_after
            return httpx.Response(200, json={
                "ready": ready,
                "status": "ok" if ready else "loading",
                "jobs_in_progress": jobs_in_progress,
                "jobs_queued": 0,
            })
        if path == "/free":
            order.append("free")
            return httpx.Response(free_status, json={"ok": free_status < 400})
        if path == "/v1/images/generations":
            body = json.loads(request.content)
            payloads.append(body)
            order.append("render")
            return httpx.Response(200, json={
                "created": 1,
                "data": [{"b64_json": base64.b64encode(PNG).decode("ascii")}],
                "output_format": "png",
                "size": body.get("size", "256x256"),
            })
        return httpx.Response(404, json={"error": "not_found"})

    return httpx.MockTransport(handle)


class TelaServeManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="zane-tela-serve-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.checkpoint = self.root / "models" / "diffusion_models" / "image.safetensors"

    def _manager(self, *, ready_after: int = 0, jobs_in_progress: int = 0,
                 free_status: int = 200, **manager_options: object) -> tuple[TelaServeManager, list[str], list[dict[str, object]], list[list[str]]]:
        order: list[str] = []
        payloads: list[dict[str, object]] = []
        spawned: list[list[str]] = []
        client = SafeHttpClient(
            transport=_transport(order, payloads, ready_after=ready_after,
                                 jobs_in_progress=jobs_in_progress, free_status=free_status),
            allow_loopback_hosts=True,
        )

        def spawn(command: list[str], **_kwargs: object) -> _FakeProcess:
            spawned.append(command)
            order.append("spawn")
            return _FakeProcess(command)

        manager = TelaServeManager(
            client=client, process_factory=spawn, port_allocator=lambda: 43127,
            health_poll_interval=0.01, **manager_options,
        )
        self.addAsyncCleanup(manager.stop)
        return manager, order, payloads, spawned

    def _options(self) -> dict[str, object]:
        return {"vram-budget": "auto", "device": 0}

    async def _started(self, manager: TelaServeManager, checkpoint: Path | None = None) -> None:
        await manager.ensure_started(
            executable=self.root / "tela.exe",
            models=self.root / "models",
            checkpoint=checkpoint or self.checkpoint,
            startup_options=self._options(),
        )

    async def test_same_signature_reuses_running_serve(self) -> None:
        manager, order, _payloads, spawned = self._manager()
        await self._started(manager)
        await self._started(manager)
        self.assertEqual(len(spawned), 1)
        self.assertNotIn("free", order)
        self.assertNotIn("unauthorized", order)

    async def test_signature_change_frees_before_restart(self) -> None:
        manager, order, _payloads, spawned = self._manager()
        await self._started(manager)
        await self._started(manager, self.root / "models" / "diffusion_models" / "other.safetensors")
        self.assertEqual(len(spawned), 2)
        self.assertEqual(order.count("free"), 1)
        self.assertLess(order.index("free"), order.index("spawn", order.index("spawn") + 1))

    async def test_idle_timer_releases_after_delay(self) -> None:
        elapsed = asyncio.Event()
        waiting = asyncio.Event()

        async def sleep(seconds: float) -> None:
            self.assertEqual(seconds, 1800)
            waiting.set()
            await elapsed.wait()

        manager, order, _payloads, _spawned = self._manager(sleep=sleep)
        await self._started(manager)
        manager.arm_idle_timer(1800)
        await asyncio.wait_for(waiting.wait(), timeout=1)
        self.assertNotIn("free", order)
        elapsed.set()
        await asyncio.wait_for(manager._idle_task, timeout=1)
        self.assertEqual(order.count("free"), 1)

    async def test_idle_free_skips_when_gpu_busy(self) -> None:
        manager, order, _payloads, _spawned = self._manager(jobs_in_progress=1)
        await self._started(manager)
        manager.arm_idle_timer(0.02)
        await asyncio.sleep(0.15)
        self.assertNotIn("free", order)

    async def test_stop_is_idempotent_and_terminates_process(self) -> None:
        manager, _order, _payloads, _spawned = self._manager()
        await self._started(manager)
        process = manager._process
        manager.arm_idle_timer(1800)
        await manager.stop()
        await manager.stop()
        self.assertTrue(process.terminated)
        self.assertIsNone(manager._process)
        self.assertIsNone(manager._idle_task)
        self.assertIsNone(manager._executor)

    async def _assert_generation_close_stops_serve(self, *, worker_build: bool) -> None:
        manager, _order, _payloads, _spawned = self._manager()
        await self._started(manager)
        process = manager._process
        terminated = asyncio.Event()
        terminate = process.terminate

        def record_terminate() -> None:
            terminate()
            terminated.set()

        process.terminate = record_terminate
        services = {"run_executor": object(), "tela_serve_manager": manager}
        with patch("backend.runtime.build.build_services", return_value=services), \
             patch("backend.runtime.build.build_apps", return_value=(object(), None)):
            if worker_build:
                generation = await asyncio.to_thread(build_generation, None)
            else:
                generation = build_generation(None)
        generation["close"]()
        generation["close"]()
        await asyncio.wait_for(terminated.wait(), timeout=1)
        await manager.stop()
        self.assertTrue(process.terminated)
        self.assertIsNone(manager._process)

    async def test_generation_close_stops_serve(self) -> None:
        await self._assert_generation_close_stops_serve(worker_build=False)

    async def test_generation_built_in_worker_closes_serve_on_host_loop(self) -> None:
        await self._assert_generation_close_stops_serve(worker_build=True)

    async def test_free_failure_is_only_logged(self) -> None:
        manager, _order, _payloads, _spawned = self._manager(free_status=502)
        await self._started(manager)
        self.assertFalse(await manager.free_if_idle())

    async def test_render_image_returns_png_and_sends_only_verified_fields(self) -> None:
        manager, order, payloads, _spawned = self._manager()
        await self._started(manager)
        data = await manager.render_image("一只猫", size="256x256", steps=4, idle_seconds=0)
        self.assertEqual(data, PNG)
        self.assertEqual(payloads[-1], {
            "prompt": "一只猫", "size": "256x256", "steps": 4, "response_format": "b64_json",
        })
        self.assertEqual(order.count("render"), 1)
        self.assertNotIn("unauthorized", order)

    async def test_startup_health_timeout_is_pre_send_failure(self) -> None:
        manager, _order, _payloads, _spawned = self._manager(ready_after=10000)
        manager._startup_timeout_seconds = 0.05
        with self.assertRaises(TelaServeUnavailable) as raised:
            await self._started(manager)
        self.assertFalse(raised.exception.sent)
        self.assertFalse(raised.exception.outcome_unknown)

    async def test_cancel_during_startup_is_pre_send_failure(self) -> None:
        manager, _order, _payloads, _spawned = self._manager()
        cancel = asyncio.Event()
        cancel.set()

        async def cancelled(*_args: object, **_kwargs: object) -> None:
            raise asyncio.CancelledError()

        manager._wait_ready = cancelled  # type: ignore[method-assign]
        with self.assertRaises(TelaServeUnavailable) as raised:
            await manager.ensure_started(
                executable=self.root / "tela.exe", models=self.root / "models",
                checkpoint=self.checkpoint, cancel_event=cancel,
            )
        self.assertEqual(raised.exception.code, "RUN_CANCELLED")
        self.assertFalse(raised.exception.sent)

    async def test_cancel_during_render_is_outcome_unknown(self) -> None:
        manager, _order, _payloads, _spawned = self._manager()
        await self._started(manager)
        cancel = asyncio.Event()

        async def cancelled(*_args: object, **_kwargs: object) -> object:
            cancel.set()  # 请求发出后收到取消，结果不可知
            raise asyncio.CancelledError()

        manager._request = cancelled  # type: ignore[method-assign]
        with self.assertRaises(TelaServeUnavailable) as raised:
            await manager.render_image("一只猫", cancel_event=cancel, idle_seconds=0)
        self.assertEqual(raised.exception.code, "RUN_CANCELLED")
        self.assertTrue(raised.exception.sent)
        self.assertTrue(raised.exception.outcome_unknown)


class _FakeServeManager:
    def __init__(self, *, start_error: Exception | None = None, render_error: Exception | None = None) -> None:
        self.calls: list[tuple[object, ...]] = []
        self.start_error = start_error
        self.render_error = render_error

    async def ensure_started(self, **kwargs: object) -> None:
        self.calls.append(("ensure", kwargs))
        if self.start_error is not None:
            raise self.start_error

    async def render_image(self, prompt: str, **kwargs: object) -> bytes:
        self.calls.append(("render", prompt, kwargs))
        if self.render_error is not None:
            raise self.render_error
        return PNG


class TelaProviderServeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="zane-tela-provider-serve-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.run_id = uuid4()
        self.runner_calls: list[list[str]] = []
        self.slot = sha256(json.dumps(["gen", "single"], ensure_ascii=False).encode("utf-8")).hexdigest()[:32]

    async def _provider(self, *, serve_enabled: bool = True, manager: object | None = None) -> TelaProvider:
        models = self.root / "models"
        for folder, name in (
            ("diffusion_models", "image.safetensors"), ("diffusion_models", "video.safetensors"),
            ("text_encoders", "text.safetensors"), ("vae", "video.safetensors"),
            ("vae", "image.safetensors"), ("vae", "audio.safetensors"),
        ):
            path = models / folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"model")
        exe = self.root / "tela.exe"
        exe.write_bytes(b"exe")
        repo = MemorySettingsRepo()
        await repo.put_checked("tela", 0, {
            "enabled": True,
            "executablePath": str(exe),
            "modelsPath": str(models),
            "checkpoints": {"image": "image.safetensors", "fl2va": "video.safetensors", "ref2va": "video.safetensors"},
            "textEncoder": "text.safetensors",
            "videoVae": "video.safetensors",
            "audioVae": "audio.safetensors",
            "imageVae": "image.safetensors",
            "device": 0,
            "vramBudget": "auto",
            "timeoutMinutes": 1,
            "serveEnabled": serve_enabled,
            "serveIdleFreeSeconds": 1800,
        })

        async def runner(args: list[str], *, timeout_seconds: float, cancel_event: asyncio.Event, cwd: Path) -> tuple[int, bytes, bytes]:
            self.runner_calls.append(args)
            output = Path(args[args.index("-o") + 1])
            output.write_bytes(MP4 if output.suffix == ".mp4" else PNG)
            return 0, b"", b""

        return TelaProvider(settings_repo=repo, artifacts_root=self.root / "runs",
                            serve_manager=manager, command_runner=runner)

    def _ctx(self, role: str, *, inputs: dict[str, object] | None = None,
             config: dict[str, object] | None = None) -> ProviderContext:
        return ProviderContext(
            run_id=self.run_id, step_id="gen", item_key="single",
            inputs={"prompt": "一只猫", **(inputs or {})},
            config={"role": role, **(config or {})},
            cancel_event=asyncio.Event(),
        )

    def _media_path(self, suffix: str) -> Path:
        return self.root / "runs" / str(self.run_id) / "outputs" / "media" / f"tela-{self.slot}.{suffix}"

    def _marker(self) -> dict[str, object] | None:
        path = self.root / "runs" / str(self.run_id) / "tela" / self.slot / "receipt.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    async def test_serve_image_writes_png_and_completed_marker(self) -> None:
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager)
        result = await provider.execute(self._ctx("image"))
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual([call[0] for call in manager.calls], ["ensure", "render"])
        self.assertEqual(manager.calls[1][2].get("idle_seconds"), 1800)
        self.assertEqual(self._media_path("png").read_bytes(), PNG)
        marker = self._marker()
        self.assertEqual(marker["state"], "completed")
        self.assertEqual(marker["sha256"], sha256(PNG).hexdigest())
        self.assertEqual(marker["size"], len(PNG))
        self.assertEqual(self.runner_calls, [])

    async def test_pre_send_failure_falls_back_to_one_shot(self) -> None:
        manager = _FakeServeManager(start_error=TelaServeUnavailable(
            "TELA_SERVE_HEALTH_TIMEOUT", "serve 启动超时", sent=False,
        ))
        provider = await self._provider(manager=manager)
        result = await provider.execute(self._ctx("image"))
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(len(self.runner_calls), 1)
        self.assertEqual([call[0] for call in manager.calls], ["ensure"])
        self.assertEqual(self._media_path("png").read_bytes(), PNG)
        self.assertEqual(self._marker()["state"], "completed")

    async def test_post_send_failure_marks_outcome_unknown_without_replay(self) -> None:
        manager = _FakeServeManager(render_error=TelaServeUnavailable(
            "TELA_SERVE_RENDER_FAILED", "serve 渲染中断", sent=True, outcome_unknown=True,
        ))
        provider = await self._provider(manager=manager)
        result = await provider.execute(self._ctx("image"))
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.outcome_unknown)
        self.assertEqual(result.external_id, f"tela:{self.slot}")
        self.assertEqual(self.runner_calls, [])
        self.assertEqual(self._marker()["state"], "submitting")

    async def test_video_role_always_uses_one_shot(self) -> None:
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager)
        result = await provider.execute(self._ctx("fl2va"))
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(manager.calls, [])
        self.assertEqual(len(self.runner_calls), 1)
        self.assertTrue(self._media_path("mp4").read_bytes().startswith(b"\x00\x00\x00\x18ftyp"))

    async def test_disabled_switch_keeps_one_shot_path(self) -> None:
        manager = _FakeServeManager()
        provider = await self._provider(serve_enabled=False, manager=manager)
        result = await provider.execute(self._ctx("image"))
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual(manager.calls, [])
        self.assertEqual(len(self.runner_calls), 1)


class TelaServeSettingsTests(unittest.TestCase):
    def test_serve_settings_defaults_and_bounds(self) -> None:
        req = TelaUpdateRequest(revision=0)
        self.assertFalse(req.serveEnabled)
        self.assertEqual(req.serveIdleFreeSeconds, 1800)
        with self.assertRaises(ValidationError):
            TelaUpdateRequest(revision=0, serveIdleFreeSeconds=3601)
        with self.assertRaises(ValidationError):
            TelaUpdateRequest(revision=0, serveIdleFreeSeconds=-1)
        service = SystemSettingsService(MemorySettingsRepo())
        self.assertEqual(service._project_tela(None, 0)["serveIdleFreeSeconds"], 1800)


if __name__ == "__main__":
    unittest.main()
