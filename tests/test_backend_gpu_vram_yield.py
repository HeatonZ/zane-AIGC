"""Unit and integration tests for VRAM-aware conditional GPU yield and OOM fallback."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.core.errors import ApiError
from backend.engine.contracts import (
    ExternalReceiptState,
    GpuMode,
    ProviderContext,
    ProviderOutcome,
    ProviderRegistry,
    TELA_SERVE_YIELDERS,
)
from backend.engine.executor import WorkflowExecutor
from backend.engine.gpu_vram import (
    DEFAULT_VRAM_HEADROOM_MB,
    SKIP_YIELD_ENV,
    VRAM_HEADROOM_ENV,
    GpuVramRequirement,
    estimate_model_vram_mb,
    format_process_stderr_detail,
    is_gpu_oom_outcome,
    is_gpu_oom_text,
    is_skip_yield_enabled,
    query_free_vram_mb,
    query_total_vram_mb,
    async_query_total_vram_mb,
    resolve_gpu_vram_requirement,
    resolve_physical_gpu_index,
    resolve_vram_headroom_mb,
)
from backend.engine.providers.audiocpp_asr import AudioCppAsrProvider
from backend.engine.providers.audiocpp_tts import AudioCppTtsProvider
from backend.engine.providers.comfyui import ComfyUiProvider
from backend.engine.providers.common import _safe_provider_message
from backend.engine.providers.music import MusicProvider
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler
from backend.engine.tela_serve import TelaServeManager


@dataclass
class _Row:
    value: dict
    revision: int = 1


class _FakeSettingsRepo:
    def __init__(self, key: str, value: dict | None) -> None:
        self._store: dict[str, _Row] = {}
        if value is not None:
            self._store[key] = _Row(dict(value), 1)

    async def get(self, key: str) -> _Row | None:
        return self._store.get(key)


class _FakeTelaManager:
    def __init__(
        self,
        *,
        resident: bool = True,
        devices: set[int] | None = None,
        stale_peers: bool = False,
    ) -> None:
        self._resident = resident
        self._devices = {0} if devices is None else devices
        self._stale_peers = stale_peers
        self.yield_calls = 0

    def has_resident_vram(self) -> bool:
        return self._resident or self._stale_peers

    def has_stale_peers(self) -> bool:
        return self._stale_peers

    def resident_devices(self) -> set[int] | None:
        if self._stale_peers:
            return None
        if not self._resident:
            return set()
        return set(self._devices)

    async def yield_gpu(self) -> None:
        self.yield_calls += 1
        self._resident = False

    def task_finished(self) -> None:
        return None


class _FakeComfyProvider:
    capability_id = "core.comfyui"
    gpu_mode: GpuMode = "shared"
    external_receipt_required = True

    def __init__(self, *, resident: bool = True) -> None:
        self._resident = resident
        self.yield_calls = 0

    def has_resident_vram(self) -> bool:
        return self._resident

    async def yield_gpu(self) -> None:
        self.yield_calls += 1
        self._resident = False

    async def validate_config(self, config: dict) -> None:
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        return ProviderOutcome(status="completed")


class _FakeAudioProvider:
    capability_id = "core.audiocpp_tts"
    gpu_mode: GpuMode = "exclusive"
    external_receipt_required = False

    def __init__(
        self,
        req: GpuVramRequirement | None,
        outcomes: list[ProviderOutcome],
    ) -> None:
        self._req = req
        self._outcomes = list(outcomes)
        self.exec_calls = 0

    async def gpu_vram_requirement(self, config: dict, inputs: dict) -> GpuVramRequirement | None:
        return self._req

    async def validate_config(self, config: dict) -> None:
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        self.exec_calls += 1
        if self._outcomes:
            return self._outcomes.pop(0)
        return ProviderOutcome(status="completed", outputs={"audio": "ok"})


class _FakeHeavyGpuProvider:
    capability_id = "core.code"
    gpu_mode: GpuMode = "exclusive"
    external_receipt_required = False

    def __init__(self) -> None:
        self.exec_calls = 0

    async def validate_config(self, config: dict) -> None:
        return None

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        self.exec_calls += 1
        return ProviderOutcome(status="completed")


class _FakeProcess:
    def __init__(self, returncode: int | None = None) -> None:
        self._returncode = returncode

    def poll(self) -> int | None:
        return self._returncode


async def _run_single_step(
    executor: WorkflowExecutor,
    store: MemoryRunStore,
    step: dict,
) -> object:
    await store.submit_run(
        run_id=uuid4(),
        project_key="vram-test",
        scene_id="scene-vram",
        scene_version=None,
        owner_user_id=None,
        package_run_id=None,
        resumed_from_run_id=None,
        rerun_from_run_id=None,
        step_count=1,
        max_reserved_credits=0,
        submission={},
        snapshot={"workflow": {"steps": [step]}},
    )
    claimed = await store.claim_next("vram-test", uuid4(), 30)
    assert claimed is not None
    return await executor.execute_claimed(claimed)


class GpuVramHelpersTest(unittest.IsolatedAsyncioTestCase):
    def test_env_toggle_and_headroom(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(SKIP_YIELD_ENV, None)
            os.environ.pop(VRAM_HEADROOM_ENV, None)
            self.assertTrue(is_skip_yield_enabled())
            self.assertEqual(resolve_vram_headroom_mb(), DEFAULT_VRAM_HEADROOM_MB)

        for val in ("0", "false", "OFF", " no "):
            with patch.dict(os.environ, {SKIP_YIELD_ENV: val}, clear=False):
                self.assertFalse(is_skip_yield_enabled())

        with patch.dict(os.environ, {SKIP_YIELD_ENV: "1"}, clear=False):
            self.assertTrue(is_skip_yield_enabled())

        with patch.dict(os.environ, {VRAM_HEADROOM_ENV: "3072"}, clear=False):
            self.assertEqual(resolve_vram_headroom_mb(), 3072)
        for bad in ("abc", "100", "99999", ""):
            with patch.dict(os.environ, {VRAM_HEADROOM_ENV: bad}, clear=False):
                self.assertEqual(resolve_vram_headroom_mb(), DEFAULT_VRAM_HEADROOM_MB)

    def test_resolve_physical_gpu_index(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CUDA_VISIBLE_DEVICES", None)
            self.assertEqual(resolve_physical_gpu_index(0), 0)
            self.assertEqual(resolve_physical_gpu_index(2), 2)
            self.assertIsNone(resolve_physical_gpu_index(-1))

        with patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "2, 0"}, clear=False):
            self.assertEqual(resolve_physical_gpu_index(0), 2)
            self.assertEqual(resolve_physical_gpu_index(1), 0)
            self.assertIsNone(resolve_physical_gpu_index(2))

        with patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "GPU-1234-5678"}, clear=False):
            self.assertIsNone(resolve_physical_gpu_index(0))

        with patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "-1"}, clear=False):
            self.assertIsNone(resolve_physical_gpu_index(0))

    def test_query_free_vram_mb_parsing_and_failures(self) -> None:
        ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="0, 10911\n1, 24000\n", stderr="")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CUDA_VISIBLE_DEVICES", None)
            with patch("backend.engine.gpu_vram.subprocess.run", return_value=ok):
                self.assertEqual(query_free_vram_mb(0), 10911)
                self.assertEqual(query_free_vram_mb(1), 24000)
                self.assertIsNone(query_free_vram_mb(2))

        with patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "1"}, clear=False):
            with patch("backend.engine.gpu_vram.subprocess.run", return_value=ok):
                self.assertEqual(query_free_vram_mb(0), 24000)

        na = subprocess.CompletedProcess(args=[], returncode=0, stdout="0, [N/A]\n", stderr="")
        with patch("backend.engine.gpu_vram.subprocess.run", return_value=na):
            self.assertIsNone(query_free_vram_mb(0))

        nonzero = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="err")
        with patch("backend.engine.gpu_vram.subprocess.run", return_value=nonzero):
            self.assertIsNone(query_free_vram_mb(0))

        with patch("backend.engine.gpu_vram.subprocess.run", side_effect=FileNotFoundError()):
            self.assertIsNone(query_free_vram_mb(0))

        with patch("backend.engine.gpu_vram.subprocess.run", side_effect=subprocess.TimeoutExpired("nvidia-smi", 2.0)):
            self.assertIsNone(query_free_vram_mb(0))

    def test_query_total_vram_mb_parsing_and_failures(self) -> None:
        ok = subprocess.CompletedProcess(args=[], returncode=0, stdout="0, 16303\n1, 24564\n", stderr="")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CUDA_VISIBLE_DEVICES", None)
            with patch("backend.engine.gpu_vram.subprocess.run", return_value=ok) as run:
                self.assertEqual(query_total_vram_mb(0), 16303)
                self.assertEqual(query_total_vram_mb(1), 24564)
                # 越界 index 不在输出里：fail-closed 返回 None，绝不猜别的卡
                self.assertIsNone(query_total_vram_mb(2))
                argv = run.call_args.args[0]
                self.assertEqual(argv[:1], ["nvidia-smi"])
                self.assertEqual(argv[1], "--query-gpu=index,memory.total")
                self.assertEqual(argv[2], "--format=csv,noheader,nounits")

        with patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "1"}, clear=False):
            with patch("backend.engine.gpu_vram.subprocess.run", return_value=ok):
                self.assertEqual(query_total_vram_mb(0), 24564)

        with patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "GPU-1234-5678"}, clear=False):
            with patch("backend.engine.gpu_vram.subprocess.run", return_value=ok) as run:
                self.assertIsNone(query_total_vram_mb(0))
                self.assertFalse(run.called)

        na = subprocess.CompletedProcess(args=[], returncode=0, stdout="0, [N/A]\n", stderr="")
        with patch("backend.engine.gpu_vram.subprocess.run", return_value=na):
            self.assertIsNone(query_total_vram_mb(0))

        nonzero = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="err")
        with patch("backend.engine.gpu_vram.subprocess.run", return_value=nonzero):
            self.assertIsNone(query_total_vram_mb(0))

        with patch("backend.engine.gpu_vram.subprocess.run", side_effect=OSError("no nvidia-smi")):
            self.assertIsNone(query_total_vram_mb(0))

        with patch("backend.engine.gpu_vram.subprocess.run", side_effect=subprocess.TimeoutExpired("nvidia-smi", 2.0)):
            self.assertIsNone(query_total_vram_mb(0))

        with patch("backend.engine.gpu_vram.query_total_vram_mb", return_value=24564) as probe:
            self.assertEqual(asyncio.run(async_query_total_vram_mb(0)), 24564)
            probe.assert_called_once_with(0, timeout_seconds=2.0)

    def test_estimate_model_vram_mb_file_dir_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(estimate_model_vram_mb(None))
            self.assertIsNone(estimate_model_vram_mb(root / "missing.gguf"))

            empty = root / "empty.gguf"
            empty.write_bytes(b"")
            self.assertIsNone(estimate_model_vram_mb(empty))

            f = root / "model.gguf"
            with f.open("wb") as fp:
                fp.truncate(1024 * 1024 * 1024)  # 1024 MiB
            self.assertEqual(
                estimate_model_vram_mb(f, multiplier=1.4, overhead_mb=512, min_mb=1024),
                1946,  # ceil(1024 * 1.4) + 512
            )

            d = root / "model_dir"
            d.mkdir()
            for name, mb in (("a.bin", 300), ("b.bin", 700)):
                p = d / name
                with p.open("wb") as fp:
                    fp.truncate(mb * 1024 * 1024)
            self.assertEqual(
                estimate_model_vram_mb(d, multiplier=1.5, overhead_mb=100, min_mb=1000),
                1600,
            )

            small = root / "small.bin"
            small.write_bytes(b"x" * 1024)
            self.assertEqual(estimate_model_vram_mb(small, multiplier=1.4, overhead_mb=100, min_mb=1280), 1280)

    def test_oom_detection_and_stderr_tail_preservation(self) -> None:
        for sample in (
            "CUDA error: out of memory",
            "ggml_cuda_compute_forward: alloc failed",
            "CUBLAS_STATUS_ALLOC_FAILED",
            "Failed to allocate CUDA buffer",
            "vk::ErrorOutOfDeviceMemory VK_ERROR_OUT_OF_DEVICE_MEMORY",
            "显存不足",
        ):
            self.assertTrue(is_gpu_oom_text(sample), sample)
        self.assertFalse(is_gpu_oom_text("invalid wav file"))
        self.assertFalse(is_gpu_oom_text(""))

        outcome = ProviderOutcome(status="failed", error_message="CUDA_ERROR_OUT_OF_MEMORY")
        self.assertTrue(is_gpu_oom_outcome(outcome))
        self.assertFalse(is_gpu_oom_outcome(ProviderOutcome(status="completed", error_message="out of memory")))

        long_stderr = ("INFO loading weights...\n" * 40) + "FATAL: CUDA out of memory trying to allocate 2.00 GiB"
        self.assertNotIn("out of memory", _safe_provider_message(long_stderr))
        preserved = format_process_stderr_detail(long_stderr, _safe_provider_message)
        self.assertTrue(is_gpu_oom_text(preserved), preserved)

        short_stderr = "bad input argument"
        self.assertEqual(format_process_stderr_detail(short_stderr, _safe_provider_message), _safe_provider_message(short_stderr))

    async def test_resolve_gpu_vram_requirement_fail_closed(self) -> None:
        class _RaisingProvider:
            async def gpu_vram_requirement(self, config, inputs):
                raise RuntimeError("boom")

        class _NoHookProvider:
            pass

        self.assertIsNone(await resolve_gpu_vram_requirement(_RaisingProvider(), {}, {}))
        self.assertIsNone(await resolve_gpu_vram_requirement(_NoHookProvider(), {}, {}))


class ProviderVramRequirementTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.exe = self.root / "audiocpp_cli.exe"
        self.exe.write_bytes(b"exe")
        self.model = self.root / "model.gguf"
        with self.model.open("wb") as fp:
            fp.truncate(500 * 1024 * 1024)  # 500 MiB

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_tts_requirements(self) -> None:
        for backend, expected_cpu, expected_skip in (
            ("cuda", False, True),
            ("best", False, True),
            ("cpu", True, True),
            ("vulkan", False, False),
        ):
            repo = _FakeSettingsRepo(
                "audiocpp-tts",
                {
                    "enabled": True,
                    "executablePath": str(self.exe),
                    "ming3TtsModelPath": str(self.model),
                    "voxcpm2ModelPath": str(self.model),
                    "defaultFamily": "voxcpm2",
                    "backend": backend,
                    "device": 1,
                    "timeoutSeconds": 300,
                },
            )
            p = AudioCppTtsProvider(settings_repo=repo, artifacts_root=self.root / "runs")
            req = await p.gpu_vram_requirement({"family": "auto"}, {})
            assert req is not None
            self.assertEqual(req.cpu_only, expected_cpu, backend)
            self.assertEqual(req.allow_skip_yield, expected_skip, backend)
            if backend == "cuda":
                self.assertEqual(req.device, 1)
                self.assertTrue(req.retry_on_oom)
                self.assertEqual(req.required_mb, 1340)  # max(1280, ceil(500*1.4)+640)

        disabled = AudioCppTtsProvider(
            settings_repo=_FakeSettingsRepo("audiocpp-tts", {"enabled": False}),
            artifacts_root=self.root / "runs",
        )
        self.assertIsNone(await disabled.gpu_vram_requirement({"family": "auto"}, {}))

    async def test_asr_requirements(self) -> None:
        for backend, expected_cpu, expected_skip in (
            ("cuda", False, True),
            ("cpu", True, True),
            ("hip", False, False),
        ):
            repo = _FakeSettingsRepo(
                "audiocpp-asr",
                {
                    "enabled": True,
                    "executablePath": str(self.exe),
                    "modelPath": str(self.model),
                    "defaultFamily": "ming3_audio",
                    "backend": backend,
                    "device": 0,
                    "timeoutSeconds": 300,
                },
            )
            p = AudioCppAsrProvider(settings_repo=repo, artifacts_root=self.root / "runs")
            req = await p.gpu_vram_requirement({}, {})
            assert req is not None
            self.assertEqual(req.cpu_only, expected_cpu)
            self.assertEqual(req.allow_skip_yield, expected_skip)
            if backend == "cuda":
                self.assertEqual(req.required_mb, 1212)  # max(1024, ceil(500*1.4)+512)

        unconfigured = AudioCppAsrProvider(
            settings_repo=_FakeSettingsRepo("audiocpp-asr", None),
            artifacts_root=self.root / "runs",
        )
        self.assertIsNone(await unconfigured.gpu_vram_requirement({}, {}))

    async def test_music_requirements_scale_with_duration(self) -> None:
        repo = _FakeSettingsRepo(
            "music",
            {
                "enabled": True,
                "executablePath": str(self.exe),
                "modelPath": str(self.model),
                "backend": "cuda",
                "device": 0,
                "defaultDurationSeconds": 30,
            },
        )
        p = MusicProvider(settings_repo=repo, artifacts_root=self.root / "runs")
        short_req = await p.gpu_vram_requirement({}, {"duration_seconds": 10})
        long_req = await p.gpu_vram_requirement({}, {"duration_seconds": 120})
        assert short_req is not None and long_req is not None
        self.assertTrue(short_req.allow_skip_yield)
        self.assertTrue(short_req.retry_on_oom)
        self.assertGreater(long_req.required_mb or 0, short_req.required_mb or 0)

        cpu_repo = _FakeSettingsRepo(
            "music",
            {"enabled": True, "executablePath": str(self.exe), "modelPath": str(self.model), "backend": "cpu"},
        )
        cpu_req = await MusicProvider(settings_repo=cpu_repo).gpu_vram_requirement({}, {})
        assert cpu_req is not None
        self.assertTrue(cpu_req.cpu_only)


class ResidentIntrospectionTest(unittest.TestCase):
    def test_tela_serve_resident_and_stale_peers(self) -> None:
        mgr = TelaServeManager()
        self.assertFalse(mgr.has_resident_vram())
        self.assertEqual(mgr.resident_devices(), set())
        self.assertFalse(mgr.has_stale_peers())

        mgr._process = _FakeProcess(returncode=None)
        mgr._parked = False
        mgr._identity = {"startup_options": [("device", "0"), ("vram-budget", "auto")]}
        self.assertTrue(mgr.has_resident_vram())
        self.assertEqual(mgr.resident_devices(), {0})

        mgr._parked = True
        self.assertFalse(mgr.has_resident_vram())
        self.assertEqual(mgr.resident_devices(), set())

        peer = TelaServeManager()
        peer._process = _FakeProcess(returncode=None)
        peer._parked = False
        try:
            self.assertTrue(mgr.has_stale_peers())
            self.assertTrue(mgr.has_resident_vram())
            self.assertIsNone(mgr.resident_devices())
        finally:
            peer._process = None
            TELA_SERVE_YIELDERS.discard(peer)
            mgr._process = None
            TELA_SERVE_YIELDERS.discard(mgr)

    def test_comfy_has_resident_vram(self) -> None:
        p = ComfyUiProvider()
        self.assertFalse(p.has_resident_vram())
        p._dirty_base_urls["http://127.0.0.1:8188"] = True
        self.assertTrue(p.has_resident_vram())


class ExecutorConditionalYieldTest(unittest.IsolatedAsyncioTestCase):
    async def test_skips_yield_when_enough_vram(self) -> None:
        tela = _FakeTelaManager(resident=True, devices={0})
        comfy = _FakeComfyProvider(resident=True)
        audio = _FakeAudioProvider(
            GpuVramRequirement(device=0, required_mb=2000, allow_skip_yield=True, retry_on_oom=True, label="tts"),
            [ProviderOutcome(status="completed", outputs={"audio": "ok"})],
        )
        store = MemoryRunStore()
        reg = ProviderRegistry()
        reg.register(comfy)
        reg.register(audio)
        executor = WorkflowExecutor(store, reg, ResourceScheduler(), tela_serve_manager=tela)

        with patch("backend.engine.executor_step.async_query_free_vram_mb", return_value=8000):
            finished = await _run_single_step(executor, store, {"id": "tts_1", "capabilityId": "core.audiocpp_tts"})

        self.assertEqual(finished.status, "completed")
        self.assertEqual(tela.yield_calls, 0)
        self.assertEqual(comfy.yield_calls, 0)
        self.assertEqual(audio.exec_calls, 1)

    async def test_yields_when_insufficient_vram_or_probe_unavailable(self) -> None:
        for probed in (3500, None):  # threshold = 2000 + 2048 = 4048
            tela = _FakeTelaManager(resident=True, devices={0})
            comfy = _FakeComfyProvider(resident=True)
            audio = _FakeAudioProvider(
                GpuVramRequirement(device=0, required_mb=2000, allow_skip_yield=True, retry_on_oom=True),
                [ProviderOutcome(status="completed", outputs={"audio": "ok"})],
            )
            store = MemoryRunStore()
            reg = ProviderRegistry()
            reg.register(comfy)
            reg.register(audio)
            executor = WorkflowExecutor(store, reg, ResourceScheduler(), tela_serve_manager=tela)

            with patch("backend.engine.executor_step.async_query_free_vram_mb", return_value=probed):
                finished = await _run_single_step(executor, store, {"id": "tts_1", "capabilityId": "core.audiocpp_tts"})

            self.assertEqual(finished.status, "completed")
            self.assertEqual(tela.yield_calls, 1, str(probed))
            self.assertEqual(comfy.yield_calls, 1, str(probed))

    async def test_env_disable_forces_yield(self) -> None:
        tela = _FakeTelaManager(resident=True, devices={0})
        comfy = _FakeComfyProvider(resident=True)
        audio = _FakeAudioProvider(
            GpuVramRequirement(device=0, required_mb=1000, allow_skip_yield=True, retry_on_oom=True),
            [ProviderOutcome(status="completed", outputs={"audio": "ok"})],
        )
        store = MemoryRunStore()
        reg = ProviderRegistry()
        reg.register(comfy)
        reg.register(audio)
        executor = WorkflowExecutor(store, reg, ResourceScheduler(), tela_serve_manager=tela)

        with patch.dict(os.environ, {SKIP_YIELD_ENV: "0"}, clear=False):
            with patch("backend.engine.executor_step.async_query_free_vram_mb", return_value=32000) as probe:
                finished = await _run_single_step(executor, store, {"id": "tts_1", "capabilityId": "core.audiocpp_tts"})

        self.assertEqual(finished.status, "completed")
        self.assertEqual(tela.yield_calls, 1)
        self.assertEqual(comfy.yield_calls, 1)
        probe.assert_not_called()

    async def test_different_gpu_device_skips_tela_yield_only(self) -> None:
        tela = _FakeTelaManager(resident=True, devices={0})
        comfy = _FakeComfyProvider(resident=False)
        audio = _FakeAudioProvider(
            GpuVramRequirement(device=1, required_mb=1000, allow_skip_yield=True, retry_on_oom=True),
            [ProviderOutcome(status="completed", outputs={"audio": "ok"})],
        )
        store = MemoryRunStore()
        reg = ProviderRegistry()
        reg.register(comfy)
        reg.register(audio)
        executor = WorkflowExecutor(store, reg, ResourceScheduler(), tela_serve_manager=tela)

        with patch("backend.engine.executor_step.async_query_free_vram_mb", return_value=16000) as probe:
            finished = await _run_single_step(executor, store, {"id": "tts_1", "capabilityId": "core.audiocpp_tts"})

        self.assertEqual(finished.status, "completed")
        self.assertEqual(tela.yield_calls, 0)
        probe.assert_not_called()

    async def test_stale_peer_prevents_skip(self) -> None:
        tela = _FakeTelaManager(resident=False, stale_peers=True)
        comfy = _FakeComfyProvider(resident=False)
        audio = _FakeAudioProvider(
            GpuVramRequirement(device=0, required_mb=1000, allow_skip_yield=True, retry_on_oom=True),
            [ProviderOutcome(status="completed", outputs={"audio": "ok"})],
        )
        store = MemoryRunStore()
        reg = ProviderRegistry()
        reg.register(comfy)
        reg.register(audio)
        executor = WorkflowExecutor(store, reg, ResourceScheduler(), tela_serve_manager=tela)

        with patch("backend.engine.executor_step.async_query_free_vram_mb", return_value=32000):
            finished = await _run_single_step(executor, store, {"id": "tts_1", "capabilityId": "core.audiocpp_tts"})

        self.assertEqual(finished.status, "completed")
        self.assertEqual(tela.yield_calls, 1)

    async def test_cpu_only_bypasses_gpu_lock_and_yield(self) -> None:
        tela = _FakeTelaManager(resident=True, devices={0})
        comfy = _FakeComfyProvider(resident=True)
        audio = _FakeAudioProvider(
            GpuVramRequirement(device=None, required_mb=0, allow_skip_yield=True, cpu_only=True),
            [ProviderOutcome(status="completed", outputs={"audio": "ok"})],
        )
        store = MemoryRunStore()
        reg = ProviderRegistry()
        reg.register(comfy)
        reg.register(audio)
        scheduler = ResourceScheduler(general_limit=2, gpu_limit=1)
        executor = WorkflowExecutor(store, reg, scheduler, tela_serve_manager=tela)

        async with scheduler.acquire_gpu("exclusive"):
            finished = await _run_single_step(executor, store, {"id": "tts_cpu", "capabilityId": "core.audiocpp_tts"})

        self.assertEqual(finished.status, "completed")
        self.assertEqual(tela.yield_calls, 0)
        self.assertEqual(comfy.yield_calls, 0)
        self.assertEqual(audio.exec_calls, 1)

    async def test_oom_fallback_yields_and_retries_once(self) -> None:
        tela = _FakeTelaManager(resident=True, devices={0})
        comfy = _FakeComfyProvider(resident=True)
        long_stderr = ("loading tensor\n" * 40) + "CUDA out of memory allocating KV cache"
        oom_detail = format_process_stderr_detail(long_stderr, _safe_provider_message)
        audio = _FakeAudioProvider(
            GpuVramRequirement(device=0, required_mb=2000, allow_skip_yield=True, retry_on_oom=True),
            [
                ProviderOutcome(
                    status="failed",
                    error_code="AUDIOCPP_TTS_PROCESS_FAILED",
                    error_message=f"audio.cpp TTS 失败（exit 1）：{oom_detail}",
                    receipt_state=ExternalReceiptState.FAILED,
                ),
                ProviderOutcome(status="completed", outputs={"audio": "recovered"}),
            ],
        )
        store = MemoryRunStore()
        reg = ProviderRegistry()
        reg.register(comfy)
        reg.register(audio)
        executor = WorkflowExecutor(store, reg, ResourceScheduler(), tela_serve_manager=tela)
        on_running_calls = 0

        async def _on_running() -> None:
            nonlocal on_running_calls
            on_running_calls += 1

        with patch("backend.engine.executor_step.async_query_free_vram_mb", return_value=10000):
            run_id = uuid4()
            await store.submit_run(
                run_id=run_id,
                project_key="vram-oom",
                scene_id="scene-oom",
                scene_version=None,
                owner_user_id=None,
                package_run_id=None,
                resumed_from_run_id=None,
                rerun_from_run_id=None,
                step_count=1,
                max_reserved_credits=0,
                submission={},
                snapshot={"workflow": {"steps": [{"id": "tts_1", "capabilityId": "core.audiocpp_tts"}]}},
            )
            claimed = await store.claim_next("vram-oom", uuid4(), 30)
            assert claimed is not None
            outcome = await executor._invoke_step_item(
                run=claimed,
                step={"id": "tts_1", "capabilityId": "core.audiocpp_tts"},
                item_key="single",
                resolved_inputs={},
                cancel_event=asyncio.Event(),
                on_running=_on_running,
            )

        self.assertEqual(outcome.status, "completed")
        self.assertEqual(outcome.outputs, {"audio": "recovered"})
        self.assertEqual(audio.exec_calls, 2)
        self.assertEqual(tela.yield_calls, 1)
        self.assertEqual(comfy.yield_calls, 1)
        self.assertEqual(on_running_calls, 1)

    async def test_non_oom_failure_does_not_yield_or_retry(self) -> None:
        tela = _FakeTelaManager(resident=True, devices={0})
        comfy = _FakeComfyProvider(resident=True)
        audio = _FakeAudioProvider(
            GpuVramRequirement(device=0, required_mb=2000, allow_skip_yield=True, retry_on_oom=True),
            [
                ProviderOutcome(
                    status="failed",
                    error_code="AUDIOCPP_TTS_INVALID_INPUT",
                    error_message="bad text",
                    receipt_state=ExternalReceiptState.FAILED,
                )
            ],
        )
        store = MemoryRunStore()
        reg = ProviderRegistry()
        reg.register(comfy)
        reg.register(audio)
        executor = WorkflowExecutor(store, reg, ResourceScheduler(), tela_serve_manager=tela)

        with patch("backend.engine.executor_step.async_query_free_vram_mb", return_value=10000):
            finished = await _run_single_step(executor, store, {"id": "tts_1", "capabilityId": "core.audiocpp_tts"})

        self.assertEqual(finished.status, "failed")
        self.assertEqual(audio.exec_calls, 1)
        self.assertEqual(tela.yield_calls, 0)
        self.assertEqual(comfy.yield_calls, 0)

    async def test_heavy_gpu_step_always_yields_unconditionally(self) -> None:
        tela = _FakeTelaManager(resident=True, devices={0})
        comfy = _FakeComfyProvider(resident=True)
        heavy = _FakeHeavyGpuProvider()
        store = MemoryRunStore()
        reg = ProviderRegistry()
        reg.register(comfy)
        reg.register(heavy)
        executor = WorkflowExecutor(store, reg, ResourceScheduler(), tela_serve_manager=tela)

        with patch("backend.engine.executor_step.async_query_free_vram_mb", return_value=64000) as probe:
            finished = await _run_single_step(executor, store, {"id": "vsr_1", "capabilityId": "core.code"})

        self.assertEqual(finished.status, "completed")
        self.assertEqual(tela.yield_calls, 1)
        self.assertEqual(comfy.yield_calls, 1)
        probe.assert_not_called()


if __name__ == "__main__":
    unittest.main()
