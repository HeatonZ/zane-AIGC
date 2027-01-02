"""Tela 常驻 serve 回归：懒启动/换签名先 free/空闲释放，以及 provider 的回退与回执语义。"""
from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
import tempfile
from typing import Any
import unittest
from uuid import uuid4
from unittest.mock import patch

from backend.runtime.build import build_generation

import httpx
from PIL import Image
from pydantic import ValidationError

from backend.domains.settings.repo import MemorySettingsRepo
from backend.domains.settings.system_service import SystemSettingsService, TelaUpdateRequest
from backend.engine.contracts import TELA_SERVE_YIELDERS, ProviderContext
from backend.engine.http_client import SafeHttpClient
from backend.engine.providers.core import TelaProvider
from backend.engine.providers.video_postproc import VideoPostprocessHost
from backend.engine.tela_serve import TelaServeManager, TelaServeUnavailable


def _png_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (2, 2), (12, 34, 56)).save(buffer, format="PNG")
    return buffer.getvalue()


PNG = _png_bytes()
MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"


def _windows_process_alive(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k.OpenProcess(0x00100000, False, pid)
    if not handle:
        return False
    try:
        return k.WaitForSingleObject(handle, 0) == 0x102
    finally:
        k.CloseHandle(handle)


def _wait_windows_process_exit(pid: int, timeout_ms: int = 5000) -> bool:
    """Bounded wait on a fresh SYNCHRONIZE handle; no process/unopenable process means exited."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return True
    try:
        return k.WaitForSingleObject(handle, timeout_ms) == 0x00000000  # WAIT_OBJECT_0
    finally:
        k.CloseHandle(handle)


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
    video_polls = {"n": 0}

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
        if path == "/v1/videos" and request.method == "POST":
            payloads.append(json.loads(request.content))
            order.append("video-submit")
            return httpx.Response(200, json={"id": "vid_00000004_b253f95d", "object": "video", "status": "queued"})
        if path == "/v1/videos/vid_00000004_b253f95d/content":
            order.append("video-content")
            return httpx.Response(200, content=MP4)
        if path == "/v1/videos/vid_00000004_b253f95d":
            order.append("video-delete" if request.method == "DELETE" else "video-poll")
            video_polls["n"] += 1
            status = "queued" if video_polls["n"] == 1 else "completed"
            return httpx.Response(200, json={"id": "vid_00000004_b253f95d", "status": status})
        if path in ("/v1/images/generations", "/v1/images/edits"):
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


class TelaLeaseNamingTests(unittest.TestCase):
    def test_posix_lease_name_maps_to_distinct_lock_paths(self) -> None:
        from backend.engine.tela_serve import _posix_lock_path
        first = _posix_lock_path("ZaneAIGC-Tela-A")
        second = _posix_lock_path("ZaneAIGC-Tela-B")
        self.assertNotEqual(first, second)
        self.assertEqual(first, _posix_lock_path("ZaneAIGC-Tela-A"))
        self.assertTrue(first.endswith(".lock"))

    def test_default_lease_name_override_isolates_from_singleton(self) -> None:
        from backend.engine.tela_serve import DEFAULT_LEASE_NAME, _TelaProcessLease
        custom = f"Local\\ZaneAIGC-TelaServe-Test-{uuid4().hex}"
        with patch("backend.engine.tela_serve.DEFAULT_LEASE_NAME", custom):
            lease = _TelaProcessLease()
            self.assertEqual(lease._name, custom)
            self.assertNotEqual(lease._name, DEFAULT_LEASE_NAME)
            self.assertTrue(lease.acquire())
            try:
                peer = _TelaProcessLease()
                self.assertFalse(peer.acquire())
            finally:
                lease.release()


class TelaServeManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="zane-tela-serve-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.checkpoint = self.root / "models" / "diffusion_models" / "image.safetensors"
        lease_patch = patch("backend.engine.tela_serve.DEFAULT_LEASE_NAME", f"Local\\ZaneAIGC-TelaServe-Test-{uuid4().hex}")
        lease_patch.start()
        self.addCleanup(lease_patch.stop)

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

    async def test_yield_gpu_stops_other_idle_generation_serve(self) -> None:
        # 热更新换代：每个 generation 的 manager 是不同类对象（独立命名空间加载），
        # 但注册表在共享的 contracts 模块里，新 generation 让渡时必须停掉旧 generation
        # 仍驻留的空闲 serve，避免双模型驻留/OOM。用两个动态子类模拟不同 generation 的类。
        old_cls = type("OldGenManager", (TelaServeManager,), {})
        fresh_cls = type("FreshGenManager", (TelaServeManager,), {})
        self.assertIsNot(old_cls, fresh_cls)

        def manager_of(cls: type) -> tuple[Any, list[str], list[dict[str, object]], list[list[str]]]:
            order: list[str] = []
            payloads: list[dict[str, object]] = []
            spawned: list[list[str]] = []
            client = SafeHttpClient(
                transport=_transport(order, payloads),
                allow_loopback_hosts=True,
            )
            def spawn(command: list[str], **_kwargs: object) -> _FakeProcess:
                spawned.append(command); order.append("spawn")
                return _FakeProcess(command)
            mgr = cls(client=client, process_factory=spawn, port_allocator=lambda: 43128,
                      health_poll_interval=0.01)
            self.addAsyncCleanup(mgr.stop)
            return mgr, order, payloads, spawned

        old, _order_a, _p_a, old_spawned = manager_of(old_cls)
        await self._started(old)
        self.assertEqual(len(old_spawned), 1)
        self.assertIn(old, TELA_SERVE_YIELDERS)
        fresh, _order_b, _p_b, _spawned_b = manager_of(fresh_cls)
        self.assertIn(fresh, TELA_SERVE_YIELDERS)
        await fresh.yield_gpu()
        self.assertIsNone(old._process)
        self.assertIsNone(fresh._process)

    async def test_yield_gpu_does_not_interrupt_busy_generation(self) -> None:
        # 旧 generation 正在渲染（_pending>0）时不能被打断，否则丢在途结果。
        old, _old_order, _old_payloads, _old_spawned = self._manager()
        await self._started(old)
        old._pending = 1
        fresh, _fresh_order, _fresh_payloads, _fresh_spawned = self._manager()
        await fresh.yield_gpu()
        self.assertIsNotNone(old._process)
        old._pending = 0

    async def test_unknown_existing_tela_process_fails_closed_without_killing(self) -> None:
        from unittest.mock import Mock
        unknown = Mock()
        detector = Mock(return_value=[13572])
        manager, _order, _payloads, spawned = self._manager(
            existing_process_detector=detector,
        )
        factory = Mock(return_value=unknown)
        manager._process_factory = factory
        with self.assertRaises(TelaServeUnavailable) as raised:
            await self._started(manager)
        factory.assert_not_called()
        self.assertEqual(raised.exception.code, "TELA_SERVE_UNOWNED_PROCESS")
        self.assertEqual(spawned, [])
        # 租约在失败后释放，但未知进程本身保持原样（从未尝试终止）。
        detector.assert_called_once_with()
        unknown.kill.assert_not_called()
        unknown.terminate.assert_not_called()
        other, _o, _p, spawned_other = self._manager()
        await self._started(other)
        self.assertEqual(len(spawned_other), 1)

    async def test_parked_old_generation_still_owns_process_lease(self) -> None:
        old, _order, _payloads, _old_spawned = self._manager()
        await self._started(old)
        self.assertTrue(await old.free_if_idle())
        self.assertIsNotNone(old._process)
        fresh, _fresh_order, _fresh_payloads, fresh_spawned = self._manager()
        with self.assertRaises(TelaServeUnavailable) as raised:
            await self._started(fresh)
        self.assertEqual(raised.exception.code, "TELA_SERVE_BUSY")
        self.assertEqual(fresh_spawned, [])
        await old.stop()
        await self._started(fresh)
        self.assertEqual(len(fresh_spawned), 1)

    async def test_unconfirmed_stop_keeps_lease_and_blocks_second(self) -> None:
        order: list[str] = []
        payloads: list[dict[str, object]] = []
        client = SafeHttpClient(transport=_transport(order, payloads), allow_loopback_hosts=True)
        class StuckProcess(_FakeProcess):
            def terminate(self) -> None:
                self.terminated = True
            def kill(self) -> None:
                self.terminated = True
            def wait(self, timeout: float | None = None) -> int | None:
                return None
        spawned: list[list[str]] = []
        manager = TelaServeManager(client=client,
                                   process_factory=lambda command, **_k: (spawned.append(command), StuckProcess(command))[1],
                                   port_allocator=lambda: 43129, health_poll_interval=0.01)
        try:
            await self._started(manager)
            with self.assertRaises(TelaServeUnavailable) as raised:
                await manager.stop()
            self.assertEqual(raised.exception.code, "TELA_SERVE_STOP_FAILED")
            self.assertIsNotNone(manager._process)
            fresh, _o, _p, fresh_spawned = self._manager()
            with self.assertRaises(TelaServeUnavailable) as busy:
                await self._started(fresh)
            self.assertEqual(busy.exception.code, "TELA_SERVE_BUSY")
            self.assertEqual(fresh_spawned, [])
        finally:
            if manager._process is not None:
                manager._process.returncode = 0
            await manager.stop()
            await client.aclose()

    async def test_sent_stop_failure_preserves_unknown_for_image_video_and_upscale(self) -> None:
        for kind in ("image", "video", "upscale"):
            for cancelled in (False, True):
                with self.subTest(kind=kind, cancelled=cancelled):
                    manager, _order, _payloads, _spawned = self._manager()
                    await self._started(manager)
                    event = asyncio.Event()
                    async def fail_request(*args: Any, **kwargs: Any) -> Any:
                        if cancelled:
                            event.set()
                            raise asyncio.CancelledError()
                        raise OSError("connection lost after send")
                    async def fail_stop() -> None:
                        raise TelaServeUnavailable("TELA_SERVE_STOP_FAILED", "still alive")
                    try:
                        with patch.object(manager, "_request", fail_request), patch.object(manager, "_stop_process_locked", fail_stop):
                            with self.assertRaises(TelaServeUnavailable) as raised:
                                if kind == "image":
                                    await manager.render_image("cat", cancel_event=event, idle_seconds=0)
                                elif kind == "video":
                                    await manager.render_video("cat", fields={"frames": 49}, cancel_event=event, idle_seconds=0)
                                else:
                                    source = self.root / "input.mp4"
                                    source.write_bytes(MP4)
                                    await manager.render_video(fields={"upscaler": "x2"}, upload_field="ref", upload_path=source,
                                                               cancel_event=event, idle_seconds=0)
                            self.assertTrue(raised.exception.sent)
                            self.assertTrue(raised.exception.outcome_unknown)
                    finally:
                        await manager.stop()

    async def test_spawn_cleanup_failure_keeps_process_job_and_lease(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows atomic Job regression")
        from unittest.mock import patch
        class StuckProcess:
            stdout = stderr = None
            pid = 424242
            returncode = None
            def poll(self): return self.returncode
            def kill(self): raise OSError("kill denied")
            def wait(self, timeout=None): raise subprocess.TimeoutExpired("tela", timeout)
            def terminate(self): raise OSError("terminate denied")
        stuck = StuckProcess()
        manager, _order, _payloads, _spawned = self._manager()
        manager._process_factory = None
        manager._existing_process_detector = lambda: []
        def failed_spawn(*_args, **kwargs):
            kwargs["owner"]._process = stuck
            raise OSError("post-create failure")
        try:
            with patch("backend.engine.tela_windows.JobPopen", failed_spawn):
                with self.assertRaises(TelaServeUnavailable) as raised:
                    await manager.ensure_started(
                        executable=self.root / "tela.exe", models=self.root / "models",
                        checkpoint=self.checkpoint, startup_options=self._options(),
                    )
            self.assertEqual(raised.exception.code, "TELA_SERVE_STOP_FAILED")
            self.assertIs(manager._process, stuck)
            self.assertIsNotNone(manager._job)
            from backend.engine.contracts import TELA_PROCESS_LEASE
            self.assertIs(TELA_PROCESS_LEASE.get("holder"), manager._lease)
            fresh, _o, _p, fresh_spawned = self._manager()
            with self.assertRaises(TelaServeUnavailable) as busy:
                await self._started(fresh)
            self.assertEqual(busy.exception.code, "TELA_SERVE_BUSY")
            self.assertEqual(fresh_spawned, [])
        finally:
            stuck.returncode = 0
            await manager.stop()

    async def test_handle_wrapper_failure_keeps_created_child_and_lease(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows atomic Job regression")
        import sys
        import _winapi
        from backend.engine import tela_windows
        from backend.engine.contracts import TELA_PROCESS_LEASE
        manager, _o, _p, _s = self._manager()
        manager._process_factory = None
        manager._existing_process_detector = lambda: []
        manager._command_for = lambda identity: [sys.executable, "-B", "-c", "import time; time.sleep(60)"]
        (self.root / "models").mkdir(exist_ok=True)
        created = []
        original_create = tela_windows._create_job_process
        original_handle = subprocess.Handle
        def create(*args, **kwargs):
            info = original_create(*args, **kwargs)
            created.append(info)
            return info
        class FailingHandle(original_handle):
            def __new__(cls, value):
                if created and value == created[0].hProcess:
                    raise OSError("injected process Handle failure")
                return super().__new__(cls, value)
        try:
            with patch.object(tela_windows, "_create_job_process", create), \
                 patch.object(subprocess, "Handle", FailingHandle), \
                 patch.object(tela_windows.JobPopen, "kill", side_effect=OSError("kill denied")):
                with self.assertRaises(TelaServeUnavailable) as raised:
                    await self._started(manager)
            self.assertEqual(raised.exception.code, "TELA_SERVE_STOP_FAILED")
            self.assertIsNotNone(manager._process)
            self.assertIsNone(manager._process.poll())
            self.assertIsNotNone(manager._job)
            self.assertIs(TELA_PROCESS_LEASE.get("holder"), manager._lease)
            fresh, _o, _p, spawned = self._manager()
            with self.assertRaises(TelaServeUnavailable) as busy:
                await self._started(fresh)
            self.assertEqual(busy.exception.code, "TELA_SERVE_BUSY")
            self.assertEqual(spawned, [])
            await manager.stop()
            self.assertIsNone(TELA_PROCESS_LEASE.get("holder"))
            # 未追踪窗口关闭：子进程被杀且确认死亡后，租约才被放掉。
            # Windows TerminateProcess 是异步信号；Popen.poll() 与按 PID 重新 OpenProcess
            # 的零等待探测存在竞态。这里等待创建时捕获的子进程句柄最多 5s，
            # 再复核 PID 存活，避免用重复重试掩盖真实未退出。
            self.assertTrue(
                _wait_windows_process_exit(created[0].dwProcessId),
                "Tela 子进程在 stop() 后 5s 内未确认退出",
            )
            self.assertFalse(_windows_process_alive(created[0].dwProcessId))
        finally:
            await manager.stop()
            # Also clean up on the unfixed implementation's failing path.
            for info in created:
                try:
                    _winapi.TerminateProcess(info.hProcess, 1)
                    _winapi.WaitForSingleObject(info.hProcess, 5000)
                except OSError:
                    pass

    async def test_shared_lease_rejects_second_manager_and_nonowner_release(self) -> None:
        from backend.engine.tela_serve import _TelaProcessLease
        from backend.engine.contracts import TELA_PROCESS_LEASE
        lease = _TelaProcessLease(f"ZaneSharedLease-{uuid4()}")
        first, _o, _p, first_spawned = self._manager(lease=lease)
        second, _o, _p, second_spawned = self._manager(lease=lease)
        await self._started(first)
        try:
            with self.assertRaises(TelaServeUnavailable) as busy:
                await self._started(second)
            self.assertEqual(busy.exception.code, "TELA_SERVE_BUSY")
            self.assertEqual(second_spawned, [])
            self.assertEqual(len(first_spawned), 1)
            await second.stop()
            self.assertIs(TELA_PROCESS_LEASE.get("holder"), lease)
            self.assertIsNone(first._process.poll())
            contender, _o, _p, spawned = self._manager()
            with self.assertRaises(TelaServeUnavailable):
                await self._started(contender)
            self.assertEqual(spawned, [])
        finally:
            await first.stop()
        self.assertIsNone(TELA_PROCESS_LEASE.get("holder"))
        await self._started(second)
        self.assertEqual(len(second_spawned), 1)

    async def test_peer_stop_failure_blocks_executor_gpu_step(self) -> None:
        from backend.engine.contracts import ProviderRegistry, ProviderOutcome
        from backend.engine.executor import WorkflowExecutor
        from backend.engine.queue import MemoryRunStore
        from backend.engine.scheduler import ResourceScheduler
        old, _o, _p, _s = self._manager()
        fresh, _o, _p, _s = self._manager()
        await self._started(old)
        process = old._process
        process.terminate = lambda: None
        process.kill = lambda: None
        starts = []
        class GpuProvider:
            capability_id = "core.code"
            gpu_mode = "exclusive"
            external_receipt_required = False
            async def validate_config(self, config): pass
            async def execute(self, ctx):
                starts.append(ctx.step_id)
                return ProviderOutcome(status="completed")
        store = MemoryRunStore()
        registry = ProviderRegistry()
        registry.register(GpuProvider())
        executor = WorkflowExecutor(store, registry, ResourceScheduler(), tela_serve_manager=fresh)
        await store.submit_run(
            run_id=uuid4(), project_key="tela-yield", scene_id="test", scene_version=None,
            owner_user_id=None, package_run_id=None, resumed_from_run_id=None,
            rerun_from_run_id=None, step_count=2, max_reserved_credits=0,
            submission={}, snapshot={"workflow": {"steps": [
                {"id": sid, "capabilityId": "core.code"} for sid in ("gpu", "next-gpu")
            ]}},
        )
        claimed = await store.claim_next("tela-yield", uuid4(), 30)
        try:
            with self.assertRaises(TelaServeUnavailable) as raised:
                await fresh.yield_gpu()
            self.assertEqual(raised.exception.code, "TELA_SERVE_STOP_FAILED")
            finished = await executor.execute_claimed(claimed)
            self.assertEqual(finished.status, "failed")
            self.assertEqual(starts, [])
            self.assertIs(old._process, process)
            self.assertIsNone(process.poll())
            self.assertFalse(executor._scheduler._exclusive_active)
        finally:
            process.returncode = 0
            await old.stop()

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

    async def test_video_job_download_and_cleanup(self) -> None:
        manager, order, payloads, _spawned = self._manager()
        await self._started(manager)
        fields = {"refs": ["C:/ref.png:1.0mp"], "prompt_neg": "blur", "seed": 7, "frames": 5}
        data = await manager.render_video("cat", fields=fields, idle_seconds=0)
        self.assertEqual(data, MP4)
        self.assertEqual(payloads[-1], {"prompt": "cat", **fields})
        self.assertEqual(order[-5:], ["video-submit", "video-poll", "video-poll", "video-content", "video-delete"])

    async def test_upscale_job_omits_prompt(self) -> None:
        manager, order, payloads, _spawned = self._manager()
        await self._started(manager)
        fields = {"input": "C:/input.mp4", "upscaler": "relayvsr_x2_lightx2v_int8_convrot.safetensors"}
        self.assertEqual(await manager.render_video(fields=fields, idle_seconds=0), MP4)
        self.assertEqual(payloads[-1], fields)
        self.assertEqual(order[-1], "video-delete")

    async def test_video_submission_status_completed_skips_poll(self) -> None:
        manager, order, _payloads, _spawned = self._manager()
        await self._started(manager)
        original = manager._request

        async def completed(method: str, path: str, **kwargs: object) -> httpx.Response:
            response = await original(method, path, **kwargs)
            if method == "POST" and path == "/v1/videos":
                return httpx.Response(200, json={"id": "vid_00000004_b253f95d", "status": "completed"})
            return response

        manager._request = completed
        self.assertEqual(await manager.render_video("cat", fields={"frames": 49}, idle_seconds=0), MP4)
        self.assertNotIn("video-poll", order)
        self.assertEqual(order[-2:], ["video-content", "video-delete"])

    async def test_video_cancel_and_timeout_after_submit_clean_up(self) -> None:
        for cancelled in (True, False):
            manager, order, _payloads, _spawned = self._manager()
            await self._started(manager)
            original = manager._request
            cancel = asyncio.Event()

            async def interrupt(method: str, path: str, **kwargs: object) -> httpx.Response:
                response = await original(method, path, **kwargs)
                if method == "POST" and path == "/v1/videos":
                    if cancelled:
                        cancel.set()
                    else:
                        await asyncio.sleep(0.02)
                return response

            manager._request = interrupt
            with self.assertRaises(TelaServeUnavailable) as raised:
                await manager.render_video("cat", fields={"frames": 49}, idle_seconds=0,
                                           cancel_event=cancel, timeout_seconds=0.01 if not cancelled else 10)
            self.assertEqual(raised.exception.code, "RUN_CANCELLED" if cancelled else "TELA_SERVE_TIMEOUT")
            self.assertTrue(raised.exception.outcome_unknown)
            self.assertEqual(order[-1], "video-delete")
            self.assertIsNone(manager._process)

    async def test_video_202_is_accepted_like_200(self) -> None:
        # 实测 v0.5.19：application/json 提交返回 202，form 返回 200；两者都要接受。
        manager, order, _payloads, _spawned = self._manager()
        await self._started(manager)
        original = manager._request

        async def accepted(method: str, path: str, **kwargs: object) -> httpx.Response:
            response = await original(method, path, **kwargs)
            if method == "POST" and path == "/v1/videos":
                # 原假实现返回 200，这里改成 202 走同一套 poll/content/delete。
                return httpx.Response(202, json=response.json() if hasattr(response, "json") else {"id": "vid_00000004_b253f95d", "status": "queued"})
            return response

        manager._request = accepted
        data = await manager.render_video("cat", fields={"frames": 49}, idle_seconds=0)
        self.assertEqual(data, MP4)
        self.assertEqual(order[-1], "video-delete")

    async def test_video_submit_not_200_or_202_is_unknown(self) -> None:
        manager, _order, _payloads, _spawned = self._manager()
        await self._started(manager)
        original = manager._request

        async def rejected(method: str, path: str, **kwargs: object) -> httpx.Response:
            if method == "POST" and path == "/v1/videos":
                return httpx.Response(400, json={"error": {"message": "bad"}})
            return await original(method, path, **kwargs)

        manager._request = rejected
        with self.assertRaises(TelaServeUnavailable) as raised:
            await manager.render_video("cat", fields={"frames": 49}, idle_seconds=0)
        self.assertTrue(raised.exception.outcome_unknown)
        self.assertIn("bad", raised.exception.message)
        self.assertIsNotNone(manager._process)
        await manager.stop()

    async def test_video_submit_500_is_unknown_and_stops_process(self) -> None:
        manager, _order, _payloads, _spawned = self._manager()
        await self._started(manager)
        original = manager._request

        async def rejected(method: str, path: str, **kwargs: object) -> httpx.Response:
            if method == "POST" and path == "/v1/videos":
                return httpx.Response(500, json={"error": {"message": "engine overloaded"}})
            return await original(method, path, **kwargs)

        manager._request = rejected
        with self.assertRaises(TelaServeUnavailable) as raised:
            await manager.render_video("cat", fields={"frames": 49}, idle_seconds=0)
        self.assertTrue(raised.exception.outcome_unknown)
        self.assertIn("engine overloaded", raised.exception.message)
        self.assertIsNone(manager._process)

    async def test_video_post_send_poll_failure_is_unknown_and_cleans_job(self) -> None:
        manager, order, _payloads, _spawned = self._manager()
        await self._started(manager)
        original = manager._request

        async def failed(method: str, path: str, **kwargs: object) -> httpx.Response:
            if method == "GET" and path == "/v1/videos/vid_00000004_b253f95d":
                raise httpx.ReadError("connection lost")
            return await original(method, path, **kwargs)

        manager._request = failed
        with self.assertRaises(TelaServeUnavailable) as raised:
            await manager.render_video("cat", fields={"frames": 49}, idle_seconds=0)
        self.assertTrue(raised.exception.sent)
        self.assertTrue(raised.exception.outcome_unknown)
        self.assertIn("video-delete", order)
        self.assertIsNone(manager._process)

    async def test_video_failed_status_surfaces_error_and_keeps_process(self) -> None:
        manager, order, _payloads, _spawned = self._manager()
        await self._started(manager)
        original = manager._request

        async def failed_job(method: str, path: str, **kwargs: object) -> httpx.Response:
            if method == "GET" and path == "/v1/videos/vid_00000004_b253f95d":
                order.append("video-poll")
                return httpx.Response(
                    200,
                    json={
                        "id": "vid_00000004_b253f95d",
                        "status": "failed",
                        "error": {"message": "latent-upscaler: split mode cannot run with context windowing"},
                    },
                )
            return await original(method, path, **kwargs)

        manager._request = failed_job
        with self.assertRaises(TelaServeUnavailable) as raised:
            await manager.render_video("cat", fields={"frames": 277}, idle_seconds=0)
        self.assertEqual(raised.exception.code, "TELA_SERVE_RENDER_FAILED")
        self.assertIn("latent-upscaler: split mode cannot run with context windowing", raised.exception.message)
        self.assertIn("video-delete", order)
        self.assertIsNotNone(manager._process)
        await manager.stop()

    async def test_local_path_rejection_is_unknown_without_replay(self) -> None:
        manager, _order, _payloads, spawned = self._manager()
        await self._started(manager)
        self.assertNotIn("--allow-local-paths", spawned[0])
        original = manager._request

        async def rejected(method: str, path: str, **kwargs: object) -> httpx.Response:
            if method == "POST" and path == "/v1/videos":
                return httpx.Response(400, json={"error": "local paths forbidden"})
            return await original(method, path, **kwargs)

        manager._request = rejected
        with self.assertRaises(TelaServeUnavailable) as raised:
            await manager.render_video(fields={"input": "C:/input.mp4", "upscaler": "relayvsr:x2"}, idle_seconds=0)
        self.assertTrue(raised.exception.outcome_unknown)

    async def test_idle_free_retries_after_http_failure(self) -> None:
        manager, order, _payloads, _spawned = self._manager()
        await self._started(manager)
        original = manager._request
        attempts = 0

        async def flaky(method: str, path: str, **kwargs: object) -> httpx.Response:
            nonlocal attempts
            if path == "/free":
                attempts += 1
                if attempts == 1:
                    return httpx.Response(503)
            return await original(method, path, **kwargs)

        manager._request = flaky
        manager.arm_idle_timer(0.01)
        await asyncio.wait_for(manager._idle_task, timeout=1)
        self.assertEqual(attempts, 2)
        self.assertEqual(order.count("free"), 1)

    async def test_yield_gpu_frees_without_startup_parameters(self) -> None:
        manager, order, _payloads, _spawned = self._manager()
        await self._started(manager)
        original = manager._request

        async def checked(method: str, path: str, **kwargs: object) -> httpx.Response:
            if path == "/free":
                self.assertEqual(kwargs.get("json_body"), {})
            return await original(method, path, **kwargs)

        manager._request = checked
        await manager.yield_gpu()
        self.assertEqual(order.count("free"), 1)
        self.assertTrue(manager._parked)

    async def test_free_refuses_queued_jobs_and_retries(self) -> None:
        manager, order, _payloads, _spawned = self._manager()
        await self._started(manager)
        health = {"ready": True, "status": "ok", "jobs_queued": 1, "jobs_in_progress": 0}

        async def check(**_kwargs: object) -> dict[str, object]:
            return health

        manager._health = check
        self.assertFalse(await manager.free_if_idle())
        self.assertNotIn("free", order)
        manager.arm_idle_timer(0.01)
        await asyncio.sleep(0.03)
        health["jobs_queued"] = 0
        await asyncio.wait_for(manager._idle_task, timeout=1)
        self.assertEqual(order.count("free"), 1)

    async def test_active_render_cancels_old_idle_timer(self) -> None:
        manager, order, _payloads, _spawned = self._manager()
        await self._started(manager)
        original = manager._request
        entered, finish = asyncio.Event(), asyncio.Event()

        async def delayed(method: str, path: str, **kwargs: object) -> httpx.Response:
            if path == "/v1/images/generations":
                entered.set()
                await finish.wait()
            return await original(method, path, **kwargs)

        manager._request = delayed
        manager.arm_idle_timer(0.02)
        task = asyncio.create_task(manager.render_image("cat", idle_seconds=0))
        await entered.wait()
        await asyncio.sleep(0.05)
        self.assertNotIn("free", order)
        self.assertFalse(await manager.free_if_idle())
        finish.set()
        await task

    async def test_free_parks_and_next_ensure_restarts(self) -> None:
        manager, _order, _payloads, spawned = self._manager()
        await self._started(manager)
        self.assertTrue(await manager.free_if_idle())
        await self._started(manager)
        self.assertEqual(len(spawned), 2)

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

    async def test_host_owned_tela_manager_survives_generation_close_and_stops_on_host_close(self) -> None:
        from types import SimpleNamespace
        from backend.engine.cancel import CancelRegistry
        from backend.hotupdate.host import RuntimeHost
        from backend.engine.queue import MemoryRunStore
        from backend.engine.scheduler import ResourceScheduler

        manager, _order, _payloads, _spawned = self._manager()
        await self._started(manager)
        process = manager._process

        # Generation close must NOT stop a host-owned TelaServeManager.
        context = SimpleNamespace(tela_serve_manager=manager)
        services = {"run_executor": object(), "tela_serve_manager": manager}
        with patch("backend.runtime.build.build_services", return_value=services), \
             patch("backend.runtime.build.build_apps", return_value=(object(), None)):
            generation = build_generation(context)
        generation["close"]()
        await asyncio.sleep(0)
        self.assertFalse(process.terminated)
        self.assertIsNotNone(manager._process)

        # RuntimeHost retains the host-owned manager and exposes it on the host.
        from backend.core.config import BackendSettings
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            host = RuntimeHost(
                settings=BackendSettings(source_root=root / "src", data_dir=root / "data", release_id="v-test"),
                db=None,
                run_store=MemoryRunStore(),
                tela_serve_manager=manager,
            )
            self.assertIs(host.tela_serve_manager, manager)
            await host.close()
        self.assertFalse(process.terminated)
        self.assertIsNotNone(manager._process)
        await manager.stop()
        self.assertTrue(process.terminated)
        self.assertIsNone(manager._process)

    async def test_free_failure_is_only_logged(self) -> None:
        manager, _order, _payloads, _spawned = self._manager(free_status=502)
        await self._started(manager)
        self.assertFalse(await manager.free_if_idle())

    async def test_free_if_idle_and_free_locked_retry_once_on_timeout(self) -> None:
        from unittest.mock import patch
        from backend.core.log_buffer import LogFilter
        from backend.core.logging import configure_logging, reset_logging_for_tests
        from backend.engine import tela_serve as tela_mod

        manager, order, _payloads, _spawned = self._manager()
        await self._started(manager)
        original = manager._request
        idle_attempts = 0

        async def flaky_idle(method: str, path: str, **kwargs: object) -> httpx.Response:
            nonlocal idle_attempts
            if path == "/free":
                idle_attempts += 1
                if idle_attempts == 1:
                    raise httpx.ReadTimeout("free timed out")
            return await original(method, path, **kwargs)

        manager._request = flaky_idle
        with patch.object(tela_mod, "_FREE_RETRY_DELAY_SECONDS", 0.01):
            self.assertTrue(await manager.free_if_idle())
        self.assertEqual(idle_attempts, 2)
        self.assertTrue(manager._parked)

        # Reset parked and verify _free_locked retries once on ReadTimeout and succeeds.
        manager._parked = False
        locked_attempts = 0

        async def flaky_locked(method: str, path: str, **kwargs: object) -> httpx.Response:
            nonlocal locked_attempts
            if path == "/free":
                locked_attempts += 1
                if locked_attempts == 1:
                    raise httpx.ReadTimeout("locked free timed out")
            return await original(method, path, **kwargs)

        manager._request = flaky_locked
        with patch.object(tela_mod, "_FREE_RETRY_DELAY_SECONDS", 0.01):
            await manager._free_locked()
        self.assertEqual(locked_attempts, 2)
        self.assertTrue(manager._parked)

        # Persistent timeout logs errorCategory="timeout" without raising.
        manager._parked = False

        async def always_timeout(method: str, path: str, **kwargs: object) -> httpx.Response:
            if path == "/free":
                raise httpx.ReadTimeout("persistent timeout")
            return await original(method, path, **kwargs)

        manager._request = always_timeout
        runtime = configure_logging(db_enabled=False, stderr=False)
        try:
            with patch.object(tela_mod, "_FREE_RETRY_DELAY_SECONDS", 0.01):
                self.assertFalse(await manager.free_if_idle())
                await manager._free_locked()
            entries = runtime.buffer.query(LogFilter(event="tela.serve.free_failed"), limit=10).entries
            self.assertEqual(len(entries), 2)
            self.assertTrue(all(e.fields.get("errorCategory") == "timeout" for e in entries))
        finally:
            reset_logging_for_tests()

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

    async def test_default_startup_deadline_allows_slow_ready_and_fails_at_300_seconds(self) -> None:
        from types import SimpleNamespace

        for ready_after, expected_time in ((7, 210), (10000, 300)):
            with self.subTest(ready_after=ready_after):
                manager, order, _payloads, _spawned = self._manager(ready_after=ready_after)
                elapsed = 0

                async def advance_clock(_interval: float) -> None:
                    nonlocal elapsed
                    elapsed += 30

                # Only the manager uses virtual time; mock HTTP keeps its real loop.
                class VirtualAsyncio:
                    sleep = staticmethod(advance_clock)

                    def get_running_loop(self) -> SimpleNamespace:
                        return SimpleNamespace(
                            time=lambda: elapsed,
                            run_in_executor=asyncio.get_running_loop().run_in_executor,
                        )

                    def __getattr__(self, name: str) -> Any:
                        return getattr(asyncio, name)

                with patch("backend.engine.tela_serve.asyncio", VirtualAsyncio()):
                    if ready_after == 7:
                        await self._started(manager)
                    else:
                        with self.assertRaises(TelaServeUnavailable) as raised:
                            await self._started(manager)
                        self.assertEqual(raised.exception.code, "TELA_SERVE_HEALTH_TIMEOUT")
                        self.assertFalse(raised.exception.sent)
                        self.assertFalse(raised.exception.outcome_unknown)
                        self.assertIsNone(manager._process)
                self.assertEqual(elapsed, expected_time)
                self.assertNotIn("render", order)
                await manager.stop()

    async def test_startup_health_timeout_is_pre_send_failure(self) -> None:
        manager, _order, _payloads, _spawned = self._manager(ready_after=10000)
        manager._startup_timeout_seconds = 0.05
        with self.assertRaises(TelaServeUnavailable) as raised:
            await self._started(manager)
        self.assertEqual(raised.exception.code, "TELA_SERVE_HEALTH_TIMEOUT")
        self.assertFalse(raised.exception.sent)
        self.assertFalse(raised.exception.outcome_unknown)

    async def test_startup_health_timeout_reports_last_state_and_stderr_tail(self) -> None:
        class _Stream:
            def __init__(self, data: bytes) -> None:
                self._data = data

            def read(self, _size: int = -1) -> bytes:
                data, self._data = self._data, b""
                return data

            def close(self) -> None:
                pass

        class _NoisyProcess(_FakeProcess):
            def __init__(self, command: list[str]) -> None:
                super().__init__(command)
                self.stderr = _Stream(b"dit_load 36/50 stalled")

        order: list[str] = []
        payloads: list[dict[str, object]] = []
        client = SafeHttpClient(transport=_transport(order, payloads, ready_after=10000),
                                allow_loopback_hosts=True)
        manager = TelaServeManager(
            client=client, process_factory=lambda command, **_kwargs: _NoisyProcess(command),
            port_allocator=lambda: 43127, health_poll_interval=0.01,
        )
        self.addAsyncCleanup(manager.stop)
        manager._startup_timeout_seconds = 0.2
        events: list[tuple[str, str, dict[str, object]]] = []
        with patch("backend.engine.tela_serve.log",
                   side_effect=lambda level, event, **fields: events.append((level, event, fields))):
            with self.assertRaises(TelaServeUnavailable) as raised:
                await self._started(manager)
        self.assertEqual(raised.exception.code, "TELA_SERVE_HEALTH_TIMEOUT")
        self.assertIn("loading", str(raised.exception))
        self.assertIn("ready=False", str(raised.exception))
        timeouts = [entry for entry in events if entry[1] == "tela.serve.health_timeout"]
        self.assertEqual(len(timeouts), 1)
        level, _event, fields = timeouts[0]
        self.assertEqual(level, "warn")
        self.assertIn("loading", str(fields.get("lastState")))
        self.assertIn("dit_load 36/50 stalled", str(fields.get("stderrTail")))
        self.assertGreater(int(fields.get("probes") or 0), 1)

    async def test_startup_diagnostics_redact_short_key_aliases_across_output_tails(self) -> None:
        manager, *_ = self._manager()
        manager._startup_timeout_seconds = 0
        manager._api_key = "k9"
        manager._stdout_tail = b"normal output k9 trailing\n"
        manager._stderr_tail = b"wrong api key k9\n"
        events: list[dict[str, Any]] = []
        with patch.object(manager, "_health", return_value={"status": "loading", "ready": False}), patch(
            "backend.engine.tela_serve.log", side_effect=lambda _level, _event, **fields: events.append(fields),
        ):
            with self.assertRaises(TelaServeUnavailable) as raised:
                await manager._wait_ready()
        self.assertIn("normal output", events[-1]["stdoutTail"])
        self.assertNotIn("k9", events[-1]["stderrTail"])
        self.assertNotIn("k9", str(raised.exception))

    async def test_drain_short_real_pipe_before_process_exit(self) -> None:
        manager, *_ = self._manager()
        process = subprocess.Popen(
            [sys.executable, "-B", "-u", "-c",
             "import sys; print('short stdout', flush=True); "
             "print('short stderr', file=sys.stderr, flush=True); sys.stdin.buffer.read(1)"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        executor = ThreadPoolExecutor(max_workers=2)
        manager._executor = executor
        tasks = [asyncio.create_task(manager._drain(process.stdout, 8192, "_stdout_tail")),
                 asyncio.create_task(manager._drain(process.stderr, 8192, "_stderr_tail"))]
        try:
            deadline = asyncio.get_running_loop().time() + 2.0
            while (not manager._stdout_tail or not manager._stderr_tail) and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.01)
            self.assertIsNone(process.poll())
            self.assertIn(b"short stdout", manager._stdout_tail)
            self.assertIn(b"short stderr", manager._stderr_tail)
        finally:
            process.communicate(b"x", timeout=5)
            await asyncio.gather(*tasks)
            executor.shutdown(wait=True)
            manager._executor = None

    async def test_startup_diagnostics_redact_credentials_before_tail_clipping(self) -> None:
        manager, *_ = self._manager()
        manager._api_key = "dynamic-managed-test-key"
        manager._startup_timeout_seconds = 0
        secret_text = (
            "prefix " + "x" * 900 + "\n"
            "dynamic-managed-test-key\nAuthorization: Basic basic-secret\n"
            "Bearer bearer-secret\napi_key=json-secret\npassword=multi word secret\n"
            "--api-key cli-secret\nhttps://user:url-secret@example.test/path\n"
            "dit_load 36/50 stalled\n"
        )
        manager._stdout_tail = secret_text.encode()
        manager._stderr_tail = secret_text.encode()
        events: list[tuple[str, str, dict[str, Any]]] = []
        with patch.object(manager, "_health", return_value={"status": "loading", "ready": False}), patch(
            "backend.engine.tela_serve.log", side_effect=lambda level, event, **fields: events.append((level, event, fields)),
        ):
            with self.assertRaises(TelaServeUnavailable) as raised:
                await manager._wait_ready()
        fields = next(fields for _, event, fields in events if event == "tela.serve.health_timeout")
        self.assertIn("dit_load 36/50 stalled", fields["stdoutTail"])
        self.assertIn("dit_load 36/50 stalled", fields["stderrTail"])
        for tail in (fields["stdoutTail"], fields["stderrTail"]):
            self.assertLessEqual(len(tail.encode()), 800)
            self.assertIn("[REDACTED]", tail)
        output = str(events) + str(raised.exception)
        for secret in (manager._api_key, "basic-secret", "bearer-secret", "json-secret", "multi word secret", "cli-secret", "url-secret"):
            self.assertNotIn(secret, output)

    async def test_startup_diagnostics_redact_extended_credential_forms(self) -> None:
        manager, *_ = self._manager()
        manager._startup_timeout_seconds = 0
        manager._api_key = "dyn-key-42"
        secret_text = (
            "Authorization: Digest digest-secret\n"
            "Authorization: raw-token-value\n"
            "{\"password\":\"json-password\",\"api_key\":\"json-key\"}\n"
            "https://token-only@host.example/path\n"
            "dyn-key-42\nload progressed\n"
        )
        manager._stderr_tail = secret_text.encode()
        events: list[tuple[str, str, dict[str, Any]]] = []
        with patch.object(manager, "_health", return_value={"status": "loading", "ready": False}), patch(
            "backend.engine.tela_serve.log", side_effect=lambda level, event, **fields: events.append((level, event, fields)),
        ):
            with self.assertRaises(TelaServeUnavailable) as raised:
                await manager._wait_ready()
        fields = next(fields for _, event, fields in events if event == "tela.serve.health_timeout")
        self.assertIn("load progressed", fields["stderrTail"])
        output = str(events) + str(raised.exception)
        for secret in ("digest-secret", "raw-token-value", "json-password", "json-key", "token-only", "dyn-key-42"):
            self.assertNotIn(secret, output)

    async def test_drain_redacts_before_unbounded_line_clipping(self) -> None:
        manager, *_ = self._manager()
        manager._startup_timeout_seconds = 0
        manager._api_key = "split-key-12345"
        manager._executor = ThreadPoolExecutor(max_workers=1)
        try:
            # No newline at all and a key split across read chunks: the cached tail
            # must never keep a plaintext credential suffix after clipping.
            data = b"password=" + b"S" * 9000 + b" split-key-" + b"12345\n"
            await manager._drain(BytesIO(data), 8192, "_stderr_tail")
            self.assertLessEqual(len(manager._stderr_tail), 8192)
            self.assertNotIn(b"SSSS", manager._stderr_tail)
            self.assertNotIn(b"split-key", manager._stderr_tail)
        finally:
            manager._executor.shutdown(wait=True)
            manager._executor = None

    async def test_startup_health_state_rejects_untrusted_fields(self) -> None:
        manager, *_ = self._manager()
        manager._startup_timeout_seconds = 0
        manager._api_key = "health-test-secret"
        events: list[dict[str, Any]] = []
        for health in ({"status": "health-test-secret\nforged", "ready": "health-test-secret"},
                       {"status": {"password": "health-test-secret"}, "ready": ["health-test-secret"]}):
            with patch.object(manager, "_health", return_value=health), patch(
                "backend.engine.tela_serve.log", side_effect=lambda _level, _event, **fields: events.append(fields),
            ):
                with self.assertRaises(TelaServeUnavailable) as raised:
                    await manager._wait_ready()
            self.assertIn("status=unknown ready=unknown", str(raised.exception))
            self.assertEqual(events[-1]["lastState"], "status=unknown ready=unknown")
            self.assertNotIn(manager._api_key, str(events) + str(raised.exception))

    async def test_startup_ready_records_elapsed_and_exact_probe_count(self) -> None:
        manager, *_ = self._manager()
        events: list[tuple[str, str, dict[str, Any]]] = []
        with patch.object(manager, "_health", side_effect=[{"status": "loading", "ready": False},
                                                         {"status": "ok", "ready": True}]), patch(
            "backend.engine.tela_serve.log", side_effect=lambda level, event, **fields: events.append((level, event, fields)),
        ):
            await manager._wait_ready()
        level, _, fields = next(entry for entry in events if entry[1] == "tela.serve.ready")
        self.assertEqual(level, "info")
        self.assertEqual(fields["probes"], 2)
        self.assertGreaterEqual(fields["elapsedSeconds"], 0)
        self.assertEqual(manager._startup_timeout_seconds, 300)

    async def test_startup_timeout_records_safe_error_type_and_elapsed(self) -> None:
        manager, *_ = self._manager()
        manager._startup_timeout_seconds = 0
        events: list[tuple[str, str, dict[str, Any]]] = []
        for error in (httpx.ConnectError("password=exception-secret"),
                      type("exception-secret", (Exception,), {})("private message")):
            with patch.object(manager, "_health", side_effect=error), patch(
                "backend.engine.tela_serve.log", side_effect=lambda level, event, **fields: events.append((level, event, fields)),
            ):
                with self.assertRaises(TelaServeUnavailable) as raised:
                    await manager._wait_ready()
            self.assertFalse(raised.exception.sent)
            self.assertFalse(raised.exception.outcome_unknown)
        timeouts = [fields for _, event, fields in events if event == "tela.serve.health_timeout"]
        self.assertEqual([fields["lastState"] for fields in timeouts], ["error=ConnectError", "error=Exception"])
        self.assertTrue(all(fields["probes"] == 1 and fields["elapsedSeconds"] >= 0 for fields in timeouts))
        self.assertNotIn("exception-secret", str(events))

    async def test_startup_exit_diagnostics_redact_dynamic_key(self) -> None:
        manager, *_ = self._manager()
        manager._api_key = "exit-test-secret"
        manager._stderr_tail = b"exit-test-secret\npassword=exit-password\nload failed"
        manager._process = _FakeProcess([])
        manager._process.returncode = 7
        events: list[tuple[str, str, dict[str, Any]]] = []
        with patch("backend.engine.tela_serve.log",
                   side_effect=lambda level, event, **fields: events.append((level, event, fields))):
            with self.assertRaises(TelaServeUnavailable) as raised:
                await manager._wait_ready()
        self.assertEqual(raised.exception.code, "TELA_SERVE_START_FAILED")
        self.assertIn("load failed", str(raised.exception))
        fields = next(fields for _, event, fields in events if event == "tela.serve.start_failed")
        self.assertEqual(fields["returnCode"], 7)
        self.assertEqual(fields["probes"], 0)
        self.assertGreaterEqual(fields["elapsedSeconds"], 0)
        self.assertNotIn("exit-test-secret", str(events) + str(raised.exception))
        self.assertNotIn("exit-password", str(events) + str(raised.exception))

    async def test_drain_bounded_tail_drops_partial_leading_credentials(self) -> None:
        manager, *_ = self._manager()
        manager._startup_timeout_seconds = 0
        manager._api_key = "split-test-secret"
        manager._executor = ThreadPoolExecutor(max_workers=1)
        try:
            await manager._drain(BytesIO(b"password=" + b"s" * 9000 + b"\nload progress\n"), 8192, "_stderr_tail")
            self.assertLessEqual(len(manager._stderr_tail), 8192)
            # A clipped credential line cannot lose its label and become plaintext.
            self.assertNotIn(b"sss", manager._stderr_tail)
            self.assertIn(b"load progress", manager._stderr_tail)
        finally:
            manager._executor.shutdown(wait=True)
            manager._executor = None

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
    def __init__(self, *, start_error: Exception | None = None, render_error: Exception | None = None,
                 video_bytes: bytes = MP4) -> None:
        self.calls: list[tuple[object, ...]] = []
        self.start_error = start_error
        self.render_error = render_error
        self.video_bytes = video_bytes

    async def ensure_started(self, **kwargs: object) -> None:
        self.calls.append(("ensure", kwargs))
        if self.start_error is not None:
            raise self.start_error

    async def yield_gpu(self) -> None:
        self.calls.append(("yield",))

    async def render_image(self, prompt: str, **kwargs: object) -> bytes:
        self.calls.append(("render", prompt, kwargs))
        if self.render_error is not None:
            raise self.render_error
        return PNG


    async def render_video(self, prompt: str | None = None, **kwargs: object) -> bytes:
        self.calls.append(("video", prompt, kwargs))
        if self.render_error is not None:
            raise self.render_error
        return self.video_bytes


class TelaProviderServeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="zane-tela-provider-serve-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.run_id = uuid4()
        self.runner_calls: list[list[str]] = []
        self.slot = sha256(json.dumps(["gen", "single"], ensure_ascii=False).encode("utf-8")).hexdigest()[:32]
        lease_patch = patch("backend.engine.tela_serve.DEFAULT_LEASE_NAME", f"Local\\ZaneAIGC-TelaServe-Test-{uuid4().hex}")
        lease_patch.start()
        self.addCleanup(lease_patch.stop)

    async def _provider(self, *, serve_enabled: bool = True, manager: object | None = None,
                        vram_budget: str = "auto") -> TelaProvider:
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
            "vramBudget": vram_budget,
            "timeoutMinutes": 1,
            "serveEnabled": serve_enabled,
            "serveIdleFreeSeconds": 1800,
        })

        return TelaProvider(settings_repo=repo, artifacts_root=self.root / "runs",
                            serve_manager=manager)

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

    def _serve_command(self, startup: dict[str, object]) -> list[str]:
        """把 provider 拼出的 startup 选项绑进真实 serve 的结构化节点与命令行。"""
        manager = TelaServeManager()
        identity = manager._identity_for(
            executable=self.root / "tela.exe",
            models=self.root / "models",
            checkpoint=self.root / "models" / "diffusion_models" / "image.safetensors",
            preset=None,
            startup_options=startup,
        )
        return manager._command_for(identity)

    async def test_startup_clamps_vram_budget_to_physical_and_pins_qkv_chunk(self) -> None:
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager, vram_budget="16gb")
        events: list[tuple[str, str, dict[str, Any]]] = []
        with patch("backend.engine.providers.tela.async_query_total_vram_mb", return_value=16303) as probe, \
                patch("backend.engine.providers.tela.log",
                      side_effect=lambda level, event, **kw: events.append((level, event, kw))):
            result = await provider.execute(self._ctx("image"))
        self.assertEqual(result.status, "completed", result.error_message)
        probe.assert_awaited_once_with(0)

        startup = manager.calls[0][1]["startup_options"]
        self.assertEqual(startup["vram-budget"], "14gb")
        self.assertEqual(startup["qkv-chunk"], "auto")

        # 真实 _identity_for / _command_for 输出里两个参数都实际落到命令行
        command = self._serve_command(startup)
        self.assertEqual(command[command.index("--vram-budget") + 1], "14gb")
        self.assertEqual(command[command.index("--qkv-chunk") + 1], "auto")

        clamp_events = [entry for entry in events if entry[1] == "tela.vram_budget.clamped"]
        self.assertEqual(len(clamp_events), 1)
        self.assertEqual(clamp_events[0][0], "info")
        self.assertEqual(clamp_events[0][2]["configured"], "16gb")
        self.assertEqual(clamp_events[0][2]["effective"], "14gb")
        self.assertEqual(clamp_events[0][2]["totalMb"], 16303)

    async def test_vram_budget_probe_failure_keeps_configured_value(self) -> None:
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager, vram_budget="16gb")
        events: list[tuple[str, str, dict[str, Any]]] = []
        with patch("backend.engine.providers.tela.async_query_total_vram_mb", return_value=None), \
                patch("backend.engine.providers.tela.log",
                      side_effect=lambda level, event, **kw: events.append((level, event, kw))):
            result = await provider.execute(self._ctx("image"))
        self.assertEqual(result.status, "completed", result.error_message)

        startup = manager.calls[0][1]["startup_options"]
        # 探测失败绝不改功能：保持配置原值，只留一条可 grep 的结构化日志
        self.assertEqual(startup["vram-budget"], "16gb")
        self.assertEqual(startup["qkv-chunk"], "auto")
        probe_events = [entry for entry in events if entry[1] == "tela.vram_budget.probe_failed"]
        self.assertEqual(len(probe_events), 1)
        self.assertEqual(probe_events[0][0], "warn")
        self.assertEqual(probe_events[0][2]["configured"], "16gb")

    async def test_auto_vram_budget_skips_probe_and_keeps_auto(self) -> None:
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager)
        with patch("backend.engine.providers.tela.async_query_total_vram_mb", return_value=16303) as probe:
            result = await provider.execute(self._ctx("image"))
        self.assertEqual(result.status, "completed", result.error_message)
        probe.assert_not_awaited()
        startup = manager.calls[0][1]["startup_options"]
        self.assertEqual(startup["vram-budget"], "auto")
        self.assertEqual(startup["qkv-chunk"], "auto")

    async def test_lower_configured_vram_budget_is_not_raised(self) -> None:
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager, vram_budget="6gb")
        with patch("backend.engine.providers.tela.async_query_total_vram_mb", return_value=24576):
            result = await provider.execute(self._ctx("image"))
        self.assertEqual(result.status, "completed", result.error_message)
        startup = manager.calls[0][1]["startup_options"]
        self.assertEqual(startup["vram-budget"], "6gb")
        self.assertEqual(startup["qkv-chunk"], "auto")

    async def test_missing_manager_fails_without_cli(self) -> None:
        provider = await self._provider()
        result = await provider.execute(self._ctx("image"))
        self.assertEqual(result.status, "failed")
        self.assertFalse(result.outcome_unknown)
        self.assertEqual(self.runner_calls, [])

    async def test_shots_rejected_before_start(self) -> None:
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager)
        result = await provider.execute(self._ctx("fl2va", inputs={"prompt": "", "shots": [{"prompt": "cat", "seconds": 2}]}))
        self.assertEqual(result.status, "failed")
        self.assertEqual(manager.calls, [])
        self.assertEqual(self.runner_calls, [])

    async def test_pre_send_failure_fails_without_one_shot(self) -> None:
        manager = _FakeServeManager(start_error=TelaServeUnavailable(
            "TELA_SERVE_HEALTH_TIMEOUT", "serve 启动超时", sent=False,
        ))
        provider = await self._provider(manager=manager)
        result = await provider.execute(self._ctx("image"))
        self.assertEqual(result.status, "failed", result.error_message)
        self.assertFalse(result.outcome_unknown)
        self.assertEqual(self.runner_calls, [])
        self.assertEqual([call[0] for call in manager.calls], ["ensure"])
        self.assertIsNone(self._marker())

    async def test_real_manager_stop_failure_keeps_marker_and_blocks_replay(self) -> None:
        for role in ("image", "ref2va"):
            with self.subTest(role=role):
                client = SafeHttpClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"ready": True, "status": "ok"})),
                                        allow_loopback_hosts=True)
                class Stuck(_FakeProcess):
                    def terminate(self): raise OSError("denied")
                    def kill(self): raise OSError("denied")
                    def wait(self, timeout=None): return None
                manager = TelaServeManager(client=client, process_factory=lambda command, **kwargs: Stuck(command),
                                           port_allocator=lambda: 43129, health_poll_interval=0.01)
                provider = await self._provider(manager=manager)
                original = manager._request
                attempts = []
                async def fail_after_health(method, path, *args, **kwargs):
                    if method == "GET" and path == "/health":
                        return await original(method, path, *args, **kwargs)
                    attempts.append((method, path))
                    raise OSError("sent then disconnected")
                try:
                    with patch.object(manager, "_request", fail_after_health):
                        first = await provider.execute(self._ctx(role, inputs={"frames": 124} if role != "image" else {}))
                        self.assertTrue(first.outcome_unknown, first.error_message)
                        self.assertEqual(self._marker()["state"], "submitting")
                        second = await provider.execute(self._ctx(role, inputs={"frames": 124} if role != "image" else {}))
                        self.assertTrue(second.outcome_unknown)
                        self.assertEqual(len(attempts), 1)
                        self.assertEqual(self.runner_calls, [])
                finally:
                    if manager._process is not None:
                        manager._process.returncode = 0
                    await manager.stop()
                    await client.aclose()
                    marker = self.root / "runs" / str(self.run_id) / "tela" / self.slot / "receipt.json"
                    marker.unlink(missing_ok=True)

    async def test_unverified_media_rejected_before_start(self) -> None:
        # Mock 成功不能确认真实 HTTP 媒体能力；未实测的 fl2va 首尾帧不得启动、发送或丢弃输入。
        first = self.root / "runs" / str(self.run_id) / "inputs" / "files" / "first.png"
        last = self.root / "runs" / str(self.run_id) / "inputs" / "files" / "last.png"
        first.parent.mkdir(parents=True, exist_ok=True)
        first.write_bytes(PNG)
        last.write_bytes(PNG)
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager)
        ctx = self._ctx("fl2va", inputs={
            "frames": 49,
            "first_frame": {"items": [{"type": "path", "value": str(first)}]},
            "last_frame": {"items": [{"type": "path", "value": str(last)}]},
        })
        result = await provider.execute(ctx)
        self.assertEqual(result.status, "failed", result.error_message)
        self.assertEqual(result.error_code, "TELA_MEDIA_UNVERIFIED")
        self.assertFalse(result.outcome_unknown)
        self.assertEqual(manager.calls, [])
        self.assertIsNone(self._marker())
        self.assertEqual(self.runner_calls, [])
        self.assertFalse(self._media_path("mp4").exists())

    async def test_image_reference_media_maps_to_serve_refs(self) -> None:
        # 验证实测通过的 image references 映射到 tela serve /v1/images/edits JSON refs[]。
        ref = self.root / "runs" / str(self.run_id) / "inputs" / "files" / "ref.png"
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_bytes(PNG)
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager)
        ctx = self._ctx("image", inputs={"references": {"items": [{"type": "path", "value": str(ref)}]}})
        result = await provider.execute(ctx)
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual([call[0] for call in manager.calls], ["ensure", "render"])
        fields = manager.calls[1][2]["fields"]
        self.assertEqual(len(fields["refs"]), 1)
        self.assertTrue(fields["refs"][0].startswith("data:image/png;base64,"))
        decoded_ref = base64.b64decode(fields["refs"][0].split(",", 1)[1], validate=True)
        self.assertEqual(decoded_ref, ref.read_bytes())
        self.assertEqual(sha256(decoded_ref).hexdigest(), sha256(ref.read_bytes()).hexdigest())
        self.assertEqual(self._media_path("png").read_bytes(), PNG)
        marker = self._marker()
        self.assertEqual(marker["state"], "completed")
        self.assertEqual(marker["sha256"], sha256(PNG).hexdigest())
        self.assertEqual(self.runner_calls, [])
    async def test_ref2va_reference_media_maps_to_serve_refs(self) -> None:
        # 只证明字段绑定符合当前 tela serve /v1/videos JSON refs[] 契约，不冒充真实生成验收。
        ref = self.root / "runs" / str(self.run_id) / "inputs" / "files" / "ref.png"
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_bytes(PNG)
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager)
        ctx = self._ctx("ref2va", inputs={
            "frames": 49,
            "references": {"items": [{"type": "path", "value": str(ref)}]},
        })
        result = await provider.execute(ctx)
        self.assertEqual(result.status, "completed", result.error_message)
        self.assertEqual([call[0] for call in manager.calls], ["ensure", "video"])
        fields = manager.calls[1][2]["fields"]
        self.assertEqual(len(fields["refs"]), 1)
        self.assertTrue(fields["refs"][0].startswith("data:image/png;base64,"))
        decoded_ref = base64.b64decode(fields["refs"][0].split(",", 1)[1], validate=True)
        self.assertEqual(decoded_ref, ref.read_bytes())
        self.assertEqual(sha256(decoded_ref).hexdigest(), sha256(ref.read_bytes()).hexdigest())
        self.assertEqual(fields["frames"], 49)
        self.assertNotIn("first_frame", fields)
        self.assertNotIn("last_frame", fields)
        self.assertNotIn("audio", fields)
        self.assertEqual(self._media_path("mp4").read_bytes(), MP4)
        marker = self._marker()
        self.assertEqual(marker["state"], "completed")
        self.assertEqual(marker["sha256"], sha256(MP4).hexdigest())
        self.assertEqual(self.runner_calls, [])

    async def test_ref2va_reference_reaches_manager_http_body_with_exact_sha(self) -> None:
        # Provider -> TelaServeManager -> MockTransport 记录的实际 POST /v1/videos JSON body。
        # 证明解码后的 ref 字节与源参考图逐字节相同；不冒充真实 Tela 生成能力。
        ref = self.root / "runs" / str(self.run_id) / "inputs" / "files" / "ref.png"
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_bytes(PNG)
        order: list[str] = []
        payloads: list[dict[str, object]] = []
        client = SafeHttpClient(transport=_transport(order, payloads), allow_loopback_hosts=True)
        manager = TelaServeManager(
            client=client,
            process_factory=lambda command, **kwargs: _FakeProcess(command),
            port_allocator=lambda: 43130,
            health_poll_interval=0.01,
        )
        provider = await self._provider(manager=manager)
        ctx = self._ctx("ref2va", inputs={
            "frames": 49,
            "references": {"items": [{"type": "path", "value": str(ref)}]},
        })
        try:
            result = await provider.execute(ctx)
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual(order.count("video-submit"), 1)
            self.assertEqual(len(payloads), 1)
            body = payloads[0]
            refs = body.get("refs")
            self.assertIsInstance(refs, list)
            self.assertEqual(len(refs), 1)
            header, encoded = refs[0].split(",", 1)
            self.assertEqual(header, "data:image/png;base64")
            decoded = base64.b64decode(encoded, validate=True)
            self.assertEqual(decoded, ref.read_bytes())
            self.assertEqual(sha256(decoded).hexdigest(), sha256(ref.read_bytes()).hexdigest())
            self.assertEqual(refs[0], "data:image/png;base64," + base64.b64encode(decoded).decode("ascii"))
            self.assertEqual(body.get("frames"), 49)
            for forbidden in ("first_frame", "last_frame", "audio"):
                self.assertNotIn(forbidden, body)
            self.assertEqual(self._media_path("mp4").read_bytes(), MP4)
            marker = self._marker()
            self.assertEqual(marker["state"], "completed")
            self.assertEqual(marker["sha256"], sha256(MP4).hexdigest())
        finally:
            await manager.stop()


    async def test_ref2va_multiple_audio_references_pass_through_to_serve(self) -> None:
        self.run_id = uuid4()
        files_dir = self.root / "runs" / str(self.run_id) / "inputs" / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        a1 = files_dir / "voice1.wav"
        a2 = files_dir / "voice2.wav"
        a1.write_bytes(b"RIFF1111WAVEfmt ")
        a2.write_bytes(b"RIFF2222WAVEfmt ")
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager)
        result = await provider.execute(
            self._ctx(
                "ref2va",
                inputs={
                    "frames": 49,
                    "audio_reference": {
                        "items": [
                            {"type": "path", "value": str(a1)},
                            {"type": "path", "value": str(a2)},
                        ]
                    },
                },
            )
        )
        self.assertEqual(result.status, "completed", result.error_message)
        render_calls = [c for c in manager.calls if c[0] == "video"]
        self.assertEqual(len(render_calls), 1)
        call_fields = render_calls[0][2]["fields"]
        self.assertIsNone(call_fields.get("audio"))
        refs = call_fields.get("refs") or []
        self.assertEqual(len(refs), 2)
        self.assertTrue(all(str(r).startswith("data:audio/wav;base64,") for r in refs))
    async def test_ref2va_guide_video_submits_data_uri_ref(self) -> None:
        self.run_id = uuid4()
        guide = self.root / "runs" / str(self.run_id) / "inputs" / "files" / "previs.mp4"
        guide.parent.mkdir(parents=True, exist_ok=True)
        guide.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")
        # Explicit none now verifies render bytes with real ffprobe. Keep the
        # original guide/data-URI assertions, but supply an actual silent MP4.
        rendered = self.root / "silent-render.mp4"
        subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=c=blue:s=64x64:r=24:d=3", "-frames:v", "49", "-an", "-c:v", "libx264",
                        str(rendered)], check=True, capture_output=True)
        manager = _FakeServeManager(video_bytes=rendered.read_bytes())
        provider = await self._provider(manager=manager)
        result = await provider.execute(
            self._ctx(
                "ref2va",
                inputs={
                    "frames": 49,
                    "audio": "none",
                    "guide": {"items": [{"type": "path", "value": str(guide)}]},
                },
            )
        )
        self.assertEqual(result.status, "completed", result.error_message)
        render_calls = [c for c in manager.calls if c[0] == "video"]
        self.assertEqual(len(render_calls), 1)
        refs = render_calls[0][2]["fields"].get("refs") or []
        self.assertEqual(len(refs), 1)
        self.assertTrue(str(refs[0]).startswith("data:video/mp4;base64,"))

    async def test_ref2va_first_frame_with_refs_and_audio_submits_both_fields(self) -> None:
        self.run_id = uuid4()
        files_dir = self.root / "runs" / str(self.run_id) / "inputs" / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        first = files_dir / "first.png"
        char_ref = files_dir / "char.png"
        voice_ref = files_dir / "voice.wav"
        first.write_bytes(PNG)
        char_ref.write_bytes(PNG)
        voice_ref.write_bytes(b"RIFF1111WAVEfmt ")
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager)
        result = await provider.execute(
            self._ctx(
                "ref2va",
                inputs={
                    "frames": 49,
                    "first_frame": {"items": [{"type": "path", "value": str(first)}]},
                    "references": {"items": [{"type": "path", "value": str(char_ref)}]},
                    "audio_reference": {"items": [{"type": "path", "value": str(voice_ref)}]},
                },
            )
        )
        self.assertEqual(result.status, "completed", result.error_message)
        render_calls = [c for c in manager.calls if c[0] == "video"]
        self.assertEqual(len(render_calls), 1)
        fields = render_calls[0][2]["fields"]
        self.assertTrue(str(fields.get("first_frame") or "").startswith("data:image/png;base64,"))
        self.assertNotIn("last_frame", fields)
        refs = fields.get("refs") or []
        self.assertEqual(len(refs), 2)
        self.assertTrue(str(refs[0]).startswith("data:image/png;base64,"))
        self.assertTrue(str(refs[1]).startswith("data:audio/wav;base64,"))

    async def test_ref2va_first_and_last_frame_with_refs_submits_all_fields(self) -> None:
        self.run_id = uuid4()
        files_dir = self.root / "runs" / str(self.run_id) / "inputs" / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        first = files_dir / "first.png"
        last = files_dir / "last.png"
        char_ref = files_dir / "char.png"
        voice_ref = files_dir / "voice.wav"
        first.write_bytes(PNG)
        last.write_bytes(PNG)
        char_ref.write_bytes(PNG)
        voice_ref.write_bytes(b"RIFF1111WAVEfmt ")
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager)
        result = await provider.execute(
            self._ctx(
                "ref2va",
                inputs={
                    "frames": 49,
                    "first_frame": {"items": [{"type": "path", "value": str(first)}]},
                    "last_frame": {"items": [{"type": "path", "value": str(last)}]},
                    "references": {"items": [{"type": "path", "value": str(char_ref)}]},
                    "audio_reference": {"items": [{"type": "path", "value": str(voice_ref)}]},
                },
            )
        )
        self.assertEqual(result.status, "completed", result.error_message)
        render_calls = [c for c in manager.calls if c[0] == "video"]
        self.assertEqual(len(render_calls), 1)
        fields = render_calls[0][2]["fields"]
        self.assertTrue(str(fields.get("first_frame") or "").startswith("data:image/png;base64,"))
        self.assertTrue(str(fields.get("last_frame") or "").startswith("data:image/png;base64,"))
        refs = fields.get("refs") or []
        self.assertEqual(len(refs), 2)
        self.assertTrue(str(refs[0]).startswith("data:image/png;base64,"))
        self.assertTrue(str(refs[1]).startswith("data:audio/wav;base64,"))

    async def test_ref2va_last_frame_without_first_frame_rejected(self) -> None:
        self.run_id = uuid4()
        last = self.root / "runs" / str(self.run_id) / "inputs" / "files" / "last.png"
        last.parent.mkdir(parents=True, exist_ok=True)
        last.write_bytes(PNG)
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager)
        result = await provider.execute(
            self._ctx("ref2va", inputs={"frames": 49, "last_frame": {"items": [{"type": "path", "value": str(last)}]}})
        )
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error_code, "TELA_INVALID_INPUT")
        self.assertEqual(manager.calls, [])

    async def test_unverified_generation_media_still_rejected_before_start(self) -> None:
        cases = (
            ("fl2va", "audio_input", "forced.wav", b"audio", {"audio": "forced"}),
            ("fl2va", "first_frame", "first.png", PNG, {}),
            ("fl2va", "last_frame", "last.png", PNG, {}),
        )
        for role, key, filename, payload, extra in cases:
            with self.subTest(role=role, key=key, extra=extra):
                self.run_id = uuid4()
                path = self.root / "runs" / str(self.run_id) / "inputs" / "files" / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(payload)
                manager = _FakeServeManager()
                provider = await self._provider(manager=manager)
                inputs: dict[str, object] = {"frames": 49, **extra}
                if key == "references":
                    inputs[key] = {"items": [{"type": "path", "value": str(path)}]}
                else:
                    inputs[key] = {"items": [{"type": "path", "value": str(path)}]}
                result = await provider.execute(self._ctx(role, inputs=inputs))
                self.assertEqual(result.status, "failed", result.error_message)
                self.assertEqual(result.error_code, "TELA_MEDIA_UNVERIFIED")
                self.assertFalse(result.outcome_unknown)
                self.assertEqual(manager.calls, [])
                self.assertIsNone(self._marker())
                self.assertEqual(self.runner_calls, [])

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

    async def test_video_missing_frames_rejected_without_cli(self) -> None:
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager)
        result = await provider.execute(self._ctx("fl2va"))
        self.assertEqual(result.status, "failed", result.error_message)
        self.assertEqual(manager.calls, [])
        self.assertEqual(self.runner_calls, [])

    async def test_video_failure_does_not_replay_and_marker_blocks_retry(self) -> None:
        manager = _FakeServeManager(render_error=TelaServeUnavailable(
            "TELA_SERVE_RENDER_FAILED", "poll failed", sent=True, outcome_unknown=True,
        ))
        provider = await self._provider(manager=manager)
        ctx = self._ctx("ref2va", inputs={"frames": 49})
        first = await provider.execute(ctx)
        again = await provider.execute(ctx)
        self.assertTrue(first.outcome_unknown)
        self.assertTrue(again.outcome_unknown)
        self.assertEqual([call[0] for call in manager.calls], ["ensure", "video"])
        self.assertEqual(self.runner_calls, [])
        self.assertEqual(self._marker()["state"], "submitting")

    async def test_video_roles_use_managed_serve(self) -> None:
        for role in ("fl2va", "ref2va"):
            self.run_id = uuid4()
            manager = _FakeServeManager()
            provider = await self._provider(manager=manager)
            result = await provider.execute(self._ctx(role, inputs={"frames": 49}))
            self.assertEqual(result.status, "completed", result.error_message)
            self.assertEqual([call[0] for call in manager.calls], ["ensure", "video"])
            self.assertEqual(self.runner_calls, [])
            self.assertEqual(self._media_path("mp4").read_bytes(), MP4)

    async def test_image_preserves_negative_seed_size_and_sampling_on_serve(self) -> None:
        # 生成媒体参考未验证时 fail closed；本条覆盖无媒体 prompt 的采样参数直传 serve。
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager)
        result = await provider.execute(self._ctx("image", inputs={
            "prompt_neg": "blur", "seed": 42, "size": "0.92mp",
        }, config={"steps": 4, "sampler": "lcm", "attnQuant": "fp4"}))
        self.assertEqual(result.status, "completed", result.error_message)
        fields = manager.calls[1][2]["fields"]
        self.assertEqual(fields["prompt_neg"], "blur")
        self.assertEqual(fields["seed"], 42)
        self.assertEqual(fields["size"], "0.92mp")
        self.assertIn("sampler=lcm", fields["options"])
        self.assertEqual(manager.calls[0][1]["startup_options"]["quant"], "attn=fp4")
        self.assertIn("text-encoder", manager.calls[0][1]["startup_options"])
        again = await provider.execute(self._ctx("image", inputs={
            "prompt_neg": "blur", "seed": 42, "size": "0.92mp",
        }, config={"steps": 4, "sampler": "lcm", "attnQuant": "fp4"}))
        self.assertEqual(again.status, "completed")
        self.assertEqual(len(manager.calls), 2)

    async def test_speed_and_residency_options_forward_and_validate(self) -> None:
        manager = _FakeServeManager()
        provider = await self._provider(manager=manager)
        result = await provider.execute(self._ctx("fl2va", inputs={"frames": 49}, config={
            "spark": True,
            "sparkReblockReuse": True,
            "spectral": "fixed:0.65@0,1.0@2",
            "swigluQuant": True,
            "cudaGraph": "auto",
            "refinerResidency": "host",
            "crf": 12,
        }))
        self.assertEqual(result.status, "completed", result.error_message)
        startup = manager.calls[0][1]["startup_options"]
        fields = manager.calls[1][2]["fields"]
        options = fields["options"]
        self.assertEqual(fields["crf"], 12)
        self.assertEqual(startup["refiner-residency"], "host")
        self.assertEqual(startup["cuda-graph"], "auto")
        self.assertNotIn("refiner-residency=host", options)
        self.assertNotIn("cuda-graph=auto", options)
        for expected in (
            "spark=on",
            "spark-reblock-reuse=on",
            "spectral=fixed:0.65@0,1.0@2",
            "swiglu-quant=on",
        ):
            self.assertIn(expected, options)
        for bad_cfg in (
            {"spectral": "on;rm -rf /"},
            {"sparkReblockReuse": "yes"},
            {"swigluQuant": 1},
            {"cudaGraph": "fast"},
            {"refinerResidency": "disk"},
            {"crf": 52},
            {"crf": -1},
            {"crf": True},
            {"latentUpscaler": "../evil.safetensors"},
            {"latentUpscaler": "lms.safetensors;rm -rf /"},
            {"latentUpscaler": "h3_upscaler_lms_v0.1_fp32.safetensors:4+2:x2", "spectral": "on"},
        ):
            self.run_id = uuid4()
            bad_res = await provider.execute(self._ctx("fl2va", inputs={"frames": 49}, config=bad_cfg))
            self.assertEqual(bad_res.status, "failed")
            self.assertEqual(bad_res.error_code, "TELA_INVALID_CONFIG")

        self.run_id = uuid4()
        lu_res = await provider.execute(self._ctx("fl2va", inputs={"frames": 49}, config={
            "latentUpscaler": "h3_upscaler_lms_v0.1_fp32.safetensors:4+2:x2",
            "spectral": "off",
        }))
        self.assertEqual(lu_res.status, "completed", lu_res.error_message)
        self.assertIn("latent-upscaler=h3_upscaler_lms_v0.1_fp32.safetensors:4+2:x2", manager.calls[-1][2]["fields"]["options"])

    async def test_disabled_switch_fails_without_cli(self) -> None:
        manager = _FakeServeManager()
        provider = await self._provider(serve_enabled=False, manager=manager)
        result = await provider.execute(self._ctx("image"))
        self.assertEqual(result.status, "failed", result.error_message)
        self.assertEqual(manager.calls, [])
        self.assertEqual(self.runner_calls, [])


class TelaUpscaleServeTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_serve_setting_defaults_true(self) -> None:
        repo = MemorySettingsRepo()
        await repo.put_checked("tela", 0, {"enabled": True})
        host = VideoPostprocessHost(settings_repo=repo)
        _settings, tela = await host._load_settings()
        self.assertTrue(tela["serveEnabled"])

    async def test_upscale_failure_preserves_unknown_without_cli_replay(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            weight = root / "diffusion_models" / "relayvsr_x2_lightx2v_int8_convrot.safetensors"
            weight.parent.mkdir()
            weight.write_bytes(b"model")
            manager = _FakeServeManager(render_error=TelaServeUnavailable(
                "TELA_SERVE_RENDER_FAILED", "content unavailable", sent=True, outcome_unknown=True,
            ))
            host = VideoPostprocessHost(serve_manager=manager)
            with self.assertRaises(TelaServeUnavailable) as raised:
                await host._upscale(tela={"modelsPath": str(root), "executablePath": "tela.exe", "serveEnabled": True,
                                          "checkpoints": {"ref2va": "base_video.safetensors"}},
                                    interpolated=root / "input.mp4", raw=root / "raw.mp4",
                                    timeout_seconds=10, cancel_event=None)
            self.assertTrue(raised.exception.outcome_unknown)
            self.assertTrue(raised.exception.sent)
            self.assertEqual([call[0] for call in manager.calls], ["ensure", "video"])
            self.assertFalse((root / "raw.mp4").exists())

    async def test_upscale_sent_error_with_stop_failure_keeps_unknown_and_no_file(self) -> None:
        # Host upscale path: send succeeded, cleanup/stop also fails. Must retain
        # unknown and not overwrite with a replayable pre-send failure.
        host = VideoPostprocessHost(serve_manager=_FakeServeManager(
            render_error=TelaServeUnavailable("TELA_SERVE_STOP_FAILED", "alive", sent=True, outcome_unknown=True),
        ))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            weight = root / "diffusion_models" / "relayvsr_x2_lightx2v_int8_convrot.safetensors"
            weight.parent.mkdir()
            weight.write_bytes(b"model")
            raw = root / "raw.mp4"
            with self.assertRaises(TelaServeUnavailable) as raised:
                await host._upscale(tela={"modelsPath": str(root), "executablePath": "tela.exe", "serveEnabled": True,
                                          "checkpoints": {"ref2va": "base.safetensors"}},
                                    interpolated=root / "input.mp4", raw=raw,
                                    timeout_seconds=10, cancel_event=None)
            self.assertTrue(raised.exception.sent)
            self.assertTrue(raised.exception.outcome_unknown)
            self.assertFalse(raw.exists())

    async def test_standalone_upscale_uses_same_manager_without_prompt_or_model(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            weight = root / "diffusion_models" / "relayvsr_x2_lightx2v_int8_convrot.safetensors"
            weight.parent.mkdir()
            weight.write_bytes(b"model")
            manager = _FakeServeManager()
            host = VideoPostprocessHost(serve_manager=manager)
            raw = root / "raw.mp4"
            await host._upscale(tela={"modelsPath": str(root), "executablePath": "tela.exe",
                                      "serveEnabled": True, "serveIdleFreeSeconds": 1800,
                                      "checkpoints": {"ref2va": "base_video.safetensors"}},
                                interpolated=root / "input.mp4", raw=raw, timeout_seconds=10, cancel_event=None)
            self.assertEqual(raw.read_bytes(), MP4)
            self.assertEqual([call[0] for call in manager.calls], ["ensure", "video"])
            self.assertIsNone(manager.calls[1][1])
            # 超分：multipart 上传输入视频到 ref 字段 + upscaler 表单字段（实测契约）。
            self.assertEqual(manager.calls[1][2]["upload_field"], "ref")
            self.assertEqual(manager.calls[1][2]["upload_path"], str(root / "input.mp4"))
            self.assertEqual(manager.calls[1][2]["fields"], {"upscaler": weight.name})


class TelaServeSettingsTests(unittest.TestCase):
    def test_serve_settings_defaults_and_bounds(self) -> None:
        req = TelaUpdateRequest(revision=0)
        self.assertTrue(req.serveEnabled)
        self.assertEqual(req.serveIdleFreeSeconds, 1800)
        with self.assertRaises(ValidationError):
            TelaUpdateRequest(revision=0, serveIdleFreeSeconds=3601)
        with self.assertRaises(ValidationError):
            TelaUpdateRequest(revision=0, serveIdleFreeSeconds=-1)
        service = SystemSettingsService(MemorySettingsRepo())
        self.assertEqual(service._project_tela(None, 0)["serveIdleFreeSeconds"], 1800)

    def test_nvfp4_checkpoint_uses_branch_lora_mode(self) -> None:
        provider = TelaProvider()
        with tempfile.TemporaryDirectory() as directory:
            models = Path(directory)
            for rel in (
                "diffusion_models/minimax-h3-fl2va-nvfp4.safetensors",
                "diffusion_models/minimax_h3_hybrid-int8.safetensors",
                "text_encoders/qwen.safetensors",
                "vae/video.safetensors",
                "vae/audio.safetensors",
                "loras/h3/pika.safetensors",
            ):
                target = models / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"ok")
            base = {
                "textEncoder": "qwen.safetensors",
                "videoVae": "video.safetensors",
                "audioVae": "audio.safetensors",
                "loras": {"fl2va": {"file": "h3/pika.safetensors", "strength": 1.0}},
            }
            nvfp4_flags = provider._model_arguments({**base, "checkpoints": {"fl2va": "minimax-h3-fl2va-nvfp4.safetensors"}}, "fl2va", models)
            int8_flags = provider._model_arguments({**base, "checkpoints": {"fl2va": "minimax_h3_hybrid-int8.safetensors"}}, "fl2va", models)
            explicit_flags = provider._model_arguments(
                {**base, "checkpoints": {"fl2va": "minimax_h3_hybrid-int8.safetensors"}, "loras": {"fl2va": {"file": "h3/pika.safetensors", "strength": 0.8, "mode": "branch"}}},
                "fl2va",
                models,
            )
            self.assertTrue(nvfp4_flags[nvfp4_flags.index("--lora") + 1].endswith(":1.0:branch"))
            self.assertTrue(int8_flags[int8_flags.index("--lora") + 1].endswith(":1.0"))
            self.assertTrue(explicit_flags[explicit_flags.index("--lora") + 1].endswith(":0.8:branch"))


if __name__ == "__main__":
    unittest.main()
