"""Tests for the restored video post-processing surface (settings, readiness, host operation).

No test here starts RIFE, ffmpeg or Tela: the two media stages are exercised
through injected fakes so the suite stays GPU-free and machine-independent.
"""
from __future__ import annotations

import ast
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import tempfile
import unittest
from typing import Any
from unittest import mock
from uuid import UUID, uuid4

from fastapi import FastAPI
import httpx
from pydantic import ValidationError

from backend.contracts.registry import OperationRegistry
from backend.core.errors import ApiError
from backend.core.security import Principal, RequestContext
from backend.core.video_postproc import (
    MIN_RELAY_VSR_VERSION,
    inspect_video_postproc,
    relay_vsr_weights,
    tela_version_supported,
    upscaler_spec,
)
from backend.domains.runs.models import SubmitRunRequest
from backend.domains.runs.service import RunService
from backend.domains.settings.models import VideoPostprocUpdateRequest
from backend.domains.settings.repo import MemorySettingsRepo
from backend.domains.settings.system_routes import register_system_settings_routes
from backend.domains.settings.system_service import SystemSettingsService
from backend.domains.settings.video_postproc_service import VideoPostprocSettingsService
from backend.engine.contracts import ProviderContext, ProviderRegistry, resolve_gpu_mode
from backend.engine.executor import WorkflowExecutor
from backend.engine.providers.core import CodeWorkerProvider
from backend.engine.providers.video_postproc import (
    VideoPostprocessHost,
    parse_video_postproc_declaration,
    parse_video_postproc_plan,
    relay_vsr_target_dimensions,
    resolve_video_postproc_target,
)
from backend.engine.queue import MemoryRunStore

MP4_HEADER = b"\x00\x00\x00\x18ftypisom"
DIT_NAME = "relayvsr_x2_lightx2v_int8_convrot.safetensors"
VAE_NAME = "relayvsr_flash_vae_x2_fp32.safetensors"
OUTPUT_PORTS = (
    {"key": "plan", "type": "json"},
    {"key": "interpolated", "type": "video_list"},
    {"key": "upscaled", "type": "video_list"},
)


def _write(path: Path, payload: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def _plan(**overrides: Any) -> dict[str, Any]:
    return {
        "schemaVersion": 2,
        "operation": "video_postprocess",
        "source": "video",
        "targetFps": 20,
        **overrides,
    }


def _stream(width: int, height: int, fps: int, frames: int, duration: float, *, audio: bool) -> dict[str, Any]:
    streams: list[dict[str, Any]] = [
        {
            "codec_type": "video",
            "codec_name": "h264",
            "width": width,
            "height": height,
            "avg_frame_rate": f"{fps}/1",
            "nb_frames": str(frames),
            "duration": str(duration),
        }
    ]
    if audio:
        streams.append({"codec_type": "audio", "codec_name": "aac", "duration": str(duration)})
    return {"streams": streams}


async def _never_version(_executable: str, *, timeout_seconds: float = 10.0) -> str:
    return "tela 0.5.19"


class _FakeJsWorker:
    """Minimal stand-in for the Bun sandbox; returns a canned plan."""

    def __init__(self, plan: Any) -> None:
        self.plan = plan
        self.calls: list[dict[str, Any]] = []

    async def invoke(self, method: str, payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        self.calls.append({"method": method, "payload": payload})
        return {"outputs": {"plan": self.plan}}


class _SpyScheduler:
    """Records which pool the executor picked without blocking on real locks."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    @asynccontextmanager
    async def acquire_general(self, *, cancel_event: Any | None = None):
        self.calls.append("general")
        yield

    @asynccontextmanager
    async def acquire_gpu(
        self, mode: str, *, base_url: str | None = None, cancel_event: Any | None = None
    ):
        self.calls.append(f"gpu:{mode}")
        yield

    def configure(self, **_kwargs: Any) -> None:
        return None


class TelaVersionTests(unittest.TestCase):
    def test_version_floor_matches_relay_vsr_requirement(self) -> None:
        self.assertEqual(MIN_RELAY_VSR_VERSION, (0, 5, 19))
        self.assertTrue(tela_version_supported("tela 0.5.19"))
        self.assertTrue(tela_version_supported("sfumato tela v0.6.0 (build 3)"))
        self.assertFalse(tela_version_supported("tela 0.5.18"))
        self.assertFalse(tela_version_supported("not a tela banner"))
        self.assertFalse(tela_version_supported(""))

    def test_probe_runs_in_worker_thread_event_loop(self) -> None:
        """Readiness checks execute on per-request loops in worker threads on Windows.

        asyncio.create_subprocess_exec raises NotImplementedError in that context;
        the probe must use a thread-offloaded synchronous runner instead.
        """
        import concurrent.futures
        import subprocess

        from backend.core import video_postproc as vp

        completed = subprocess.CompletedProcess(
            args=["tela", "--version"], returncode=0, stdout=b"sfumato tela 0.5.19 (abi v5)\r\n", stderr=b""
        )

        def run_in_worker_loop() -> str | None:
            with mock.patch.object(vp.subprocess, "run", return_value=completed):
                return asyncio.run(vp.probe_tela_version("C:/fake/tela.exe", timeout_seconds=5))

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(run_in_worker_loop).result(timeout=10)

        self.assertEqual(result, "sfumato tela 0.5.19 (abi v5)\r\n")
        self.assertTrue(tela_version_supported(result or ""))


class UpscalerSpecTests(unittest.TestCase):
    def test_name_only_spec_is_byte_equivalent_to_the_legacy_payload(self) -> None:
        self.assertEqual(upscaler_spec(DIT_NAME), DIT_NAME)

    def test_default_interval_is_rendered_when_given(self) -> None:
        self.assertEqual(upscaler_spec(DIT_NAME, 15), f"{DIT_NAME}:interval=15")
        self.assertEqual(upscaler_spec(DIT_NAME, interval=15), f"{DIT_NAME}:interval=15")

    def test_detail_zero_and_one_boundaries_are_kept(self) -> None:
        self.assertEqual(upscaler_spec(DIT_NAME, 15, 0), f"{DIT_NAME}:interval=15:detail=0")
        self.assertEqual(upscaler_spec(DIT_NAME, 15, 1), f"{DIT_NAME}:interval=15:detail=1")
        self.assertEqual(upscaler_spec(DIT_NAME, 15, 0.0), f"{DIT_NAME}:interval=15:detail=0")
        self.assertEqual(upscaler_spec(DIT_NAME, 15, 1.0), f"{DIT_NAME}:interval=15:detail=1")

    def test_detail_fraction_keeps_fixed_order(self) -> None:
        self.assertEqual(upscaler_spec(DIT_NAME, 15, 0.35), f"{DIT_NAME}:interval=15:detail=0.35")

    def test_invalid_values_never_reach_the_spec(self) -> None:
        for interval in (0, 121, -1, True, 15.0, "15"):
            with self.subTest(interval=interval), self.assertRaises(ValueError):
                upscaler_spec(DIT_NAME, interval, None)
        for detail in (-0.1, 1.1, float("nan"), float("inf"), float("-inf"), True):
            with self.subTest(detail=detail), self.assertRaises(ValueError):
                upscaler_spec(DIT_NAME, 15, detail)


class VideoPostprocSettingsTests(unittest.TestCase):
    def _service(self, repo: MemorySettingsRepo | None = None) -> VideoPostprocSettingsService:
        return VideoPostprocSettingsService(
            repo or MemorySettingsRepo(), version_prober=_never_version
        )

    def test_read_returns_node_wire_shape_without_saved_row(self) -> None:
        view = asyncio.run(self._service().read())
        self.assertEqual(view["id"], "video-postproc")
        self.assertEqual(view["format"], "zane-studio.video-postproc/v2")
        self.assertEqual(view["nextAction"], "check_video_postproc_readiness")
        self.assertEqual(view["revision"], 0)
        self.assertFalse(view["enabled"])
        self.assertFalse(view["configured"])
        self.assertEqual(view["timeoutSeconds"], 3600)
        self.assertEqual(view["upscaleInterval"], 15)
        self.assertIsNone(view["upscaleDetail"])
        self.assertEqual(
            list(view),
            [
                "id", "format", "revision", "enabled", "pythonPath", "runnerPath", "rifeRoot",
                "rifeModelPath", "ffprobePath", "timeoutSeconds", "upscaleInterval", "upscaleDetail",
                "configured", "nextAction",
            ],
        )

    def test_update_round_trips_and_rejects_stale_revision(self) -> None:
        async def go() -> tuple[dict[str, Any], ApiError]:
            service = self._service()
            body = VideoPostprocUpdateRequest(
                revision=0,
                enabled=True,
                pythonPath="/opt/py/python",
                runnerPath="/opt/py/runner.py",
                rifeRoot="/opt/rife",
                rifeModelPath="/opt/rife/rife.pth",
                ffprobePath="/opt/ff/ffprobe",
                timeoutSeconds=1800,
            )
            saved = await service.update(body)
            with self.assertRaises(ApiError) as raised:
                await service.update(body)
            return saved, raised.exception

        saved, error = asyncio.run(go())
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(saved["timeoutSeconds"], 1800)
        self.assertEqual(error.status_code, 409)
        self.assertEqual(error.code, "RESOURCE_REVISION_CONFLICT")

    def test_update_rejects_non_absolute_path(self) -> None:
        body = VideoPostprocUpdateRequest(revision=0, enabled=True, pythonPath="relative/python")
        with self.assertRaises(ApiError) as raised:
            asyncio.run(self._service().update(body))
        self.assertEqual(raised.exception.code, "VIDEO_POSTPROC_INVALID_CONFIG")

    def test_extra_field_is_forbidden_by_the_request_model(self) -> None:
        with self.assertRaises(Exception):
            VideoPostprocUpdateRequest(revision=0, enabled=True, executablePath="/soft/tela/tela.exe")

    def test_legacy_saved_row_reads_with_upscale_defaults_and_invalid_stored_values_fall_back(self) -> None:
        async def go() -> tuple[dict[str, Any], dict[str, Any]]:
            repo = MemorySettingsRepo()
            await repo.put_checked(
                "video-postproc",
                0,
                {
                    "enabled": True,
                    "pythonPath": "/opt/python",
                    "runnerPath": "/opt/runner.py",
                    "rifeRoot": "/opt/rife",
                    "rifeModelPath": "/opt/rife/rife.pth",
                    "ffprobePath": "/opt/ffprobe",
                    "timeoutSeconds": 1800,
                },
            )
            legacy = await self._service(repo).read()
            await repo.put_checked(
                "video-postproc",
                1,
                {"enabled": True, "upscaleInterval": 999, "upscaleDetail": 2.5, "timeoutSeconds": 1800},
            )
            corrupted = await self._service(repo).read()
            return legacy, corrupted

        legacy, corrupted = asyncio.run(go())
        self.assertEqual((legacy["upscaleInterval"], legacy["upscaleDetail"]), (15, None))
        self.assertEqual((corrupted["upscaleInterval"], corrupted["upscaleDetail"]), (15, None))

    def test_update_round_trips_upscale_knobs_and_defaults(self) -> None:
        base = dict(
            enabled=True,
            pythonPath="/opt/python",
            runnerPath="/opt/runner.py",
            rifeRoot="/opt/rife",
            rifeModelPath="/opt/rife/rife.pth",
            ffprobePath="/opt/ffprobe",
        )

        async def go() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
            repo = MemorySettingsRepo()
            service = self._service(repo)
            first = await service.update(VideoPostprocUpdateRequest(revision=0, **base))
            second = await service.update(
                VideoPostprocUpdateRequest(
                    revision=first["revision"], **base, upscaleInterval=30, upscaleDetail=0.35
                )
            )
            third = await service.update(
                VideoPostprocUpdateRequest(
                    revision=second["revision"],
                    enabled=False,
                    upscaleInterval=120,
                    upscaleDetail=None,
                )
            )
            stored = await repo.get("video-postproc")
            assert stored is not None
            return first, second, stored.value, await service.read()

        first, second, stored, view = asyncio.run(go())
        self.assertEqual((first["upscaleInterval"], first["upscaleDetail"]), (15, None))
        self.assertEqual((second["upscaleInterval"], second["upscaleDetail"]), (30, 0.35))
        self.assertEqual(stored["upscaleInterval"], 120)
        self.assertIsNone(stored["upscaleDetail"])
        self.assertEqual((view["upscaleInterval"], view["upscaleDetail"]), (120, None))

    def test_schema_accepts_upscale_boundaries_and_rejects_invalid_values(self) -> None:
        base = dict(
            revision=0,
            enabled=True,
            pythonPath="/opt/python",
            runnerPath="/opt/runner.py",
            rifeRoot="/opt/rife",
            rifeModelPath="/opt/rife/rife.pth",
            ffprobePath="/opt/ffprobe",
        )
        default = VideoPostprocUpdateRequest(**base)
        self.assertEqual((default.upscaleInterval, default.upscaleDetail), (15, None))
        for interval, detail in ((1, 0), (120, 1), (15, 0.35), (15, 0.0), (15, 1.0), (15, None)):
            with self.subTest(interval=interval, detail=detail):
                parsed = VideoPostprocUpdateRequest(**base, upscaleInterval=interval, upscaleDetail=detail)
                self.assertEqual(parsed.upscaleInterval, interval)
                self.assertEqual(parsed.upscaleDetail, None if detail is None else float(detail))
        for bad in (
            {"upscaleInterval": 0},
            {"upscaleInterval": 121},
            {"upscaleInterval": -1},
            {"upscaleInterval": True},
            {"upscaleInterval": 15.0},
            {"upscaleInterval": "15"},
            {"upscaleDetail": -0.1},
            {"upscaleDetail": 1.1},
            {"upscaleDetail": float("nan")},
            {"upscaleDetail": float("inf")},
            {"upscaleDetail": float("-inf")},
            {"upscaleDetail": "nan"},
            {"upscaleDetail": True},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                VideoPostprocUpdateRequest(**base, **bad)

    def test_patch_route_rejects_out_of_range_upscale_knobs_with_422(self) -> None:
        repo = MemorySettingsRepo()
        registry = OperationRegistry()
        register_system_settings_routes(registry, SystemSettingsService(repo))
        app = FastAPI()

        async def context(_request: Any) -> RequestContext:
            return RequestContext(
                request_id="test",
                principal=Principal(user_id="test", username="test", role="admin", enabled=True),
            )

        registry.mount_fastapi(app, context)
        payload = {
            "revision": 0,
            "enabled": True,
            "pythonPath": "/opt/python",
            "runnerPath": "/opt/runner.py",
            "rifeRoot": "/opt/rife",
            "rifeModelPath": "/opt/rife/rife.pth",
            "ffprobePath": "/opt/ffprobe",
        }

        async def go() -> list[int]:
            statuses: list[int] = []
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                for bad in (
                    {"upscaleInterval": 0},
                    {"upscaleInterval": 121},
                    {"upscaleDetail": -0.1},
                    {"upscaleDetail": 1.1},
                    {"upscaleDetail": "nan"},
                    {"upscaleDetail": "inf"},
                ):
                    body = json.dumps({**payload, **bad})
                    response = await client.patch(
                        "/api/v1/settings/video-postproc",
                        content=body,
                        headers={"content-type": "application/json"},
                    )
                    statuses.append(response.status_code)
            return statuses

        self.assertEqual(asyncio.run(go()), [422] * 6)

    def test_readiness_fails_when_dependencies_are_missing(self) -> None:
        report = asyncio.run(self._service().check())
        self.assertFalse(report["ready"])
        codes = [check["code"] for check in report["checks"]]
        self.assertIn("VIDEO_POSTPROC_NOT_CONFIGURED", codes)
        self.assertIn("VIDEO_POSTPROC_PYTHON_MISSING", codes)
        self.assertIn("VIDEO_POSTPROC_RELAYVSR_MODELS_MISSING", codes)
        self.assertEqual(
            report["relayVsr"],
            {"ditFound": False, "vaeFound": False, "executableExists": False, "versionSupported": False},
        )

    def test_readiness_fails_when_relay_vsr_weights_are_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            models = root / "models"
            (models / "vae").mkdir(parents=True)

            async def go() -> dict[str, Any]:
                repo = MemorySettingsRepo()
                service = VideoPostprocSettingsService(repo, version_prober=_never_version)
                await service.update(
                    VideoPostprocUpdateRequest(
                        revision=0,
                        enabled=True,
                        pythonPath=str(_write(root / "python.exe")),
                        runnerPath=str(_write(root / "runner.py")),
                        rifeRoot=str(root),
                        rifeModelPath=str(_write(root / "rife.pth")),
                        ffprobePath=str(_write(root / "ffprobe.exe")),
                    )
                )
                await repo.put_checked(
                    "tela",
                    0,
                    {"enabled": True, "executablePath": str(_write(root / "tela.exe")), "modelsPath": str(models)},
                )
                return await service.check()

            report = asyncio.run(go())
        self.assertFalse(report["ready"])
        self.assertFalse(report["relayVsr"]["ditFound"])
        self.assertFalse(report["relayVsr"]["vaeFound"])
        codes = [check["code"] for check in report["checks"]]
        self.assertIn("VIDEO_POSTPROC_RELAYVSR_DIT_MISSING", codes)
        self.assertIn("VIDEO_POSTPROC_RELAYVSR_VAE_MISSING", codes)

    def test_readiness_passes_with_weights_executable_and_supported_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            models = root / "models"
            _write(models / "diffusion_models" / DIT_NAME, b"dit")
            _write(models / "vae" / VAE_NAME, b"vae")
            self.assertEqual(
                relay_vsr_weights(str(models)),
                (models / "diffusion_models" / DIT_NAME, models / "vae" / VAE_NAME),
            )

            async def go() -> dict[str, Any]:
                repo = MemorySettingsRepo()
                service = VideoPostprocSettingsService(repo, version_prober=_never_version)
                await service.update(
                    VideoPostprocUpdateRequest(
                        revision=0,
                        enabled=True,
                        pythonPath=str(_write(root / "python.exe")),
                        runnerPath=str(_write(root / "runner.py")),
                        rifeRoot=str(root),
                        rifeModelPath=str(_write(root / "rife.pth")),
                        ffprobePath=str(_write(root / "ffprobe.exe")),
                    )
                )
                await repo.put_checked(
                    "tela",
                    0,
                    {"enabled": True, "executablePath": str(_write(root / "tela.exe")), "modelsPath": str(models)},
                )
                return await service.check()

            report = asyncio.run(go())
        self.assertTrue(report["ready"], report["checks"])
        self.assertEqual(
            report["relayVsr"],
            {"ditFound": True, "vaeFound": True, "executableExists": True, "versionSupported": True},
        )

    def test_readiness_reports_unsupported_tela_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            models = root / "models"
            _write(models / "upscale_models" / DIT_NAME, b"dit")
            _write(models / VAE_NAME, b"vae")

            async def old_version(_executable: str, *, timeout_seconds: float = 10.0) -> str:
                return "tela 0.5.18"

            settings = {
                "revision": 1,
                "enabled": True,
                "configured": True,
                "pythonPath": str(_write(root / "python.exe")),
                "runnerPath": str(_write(root / "runner.py")),
                "rifeRoot": str(root),
                "rifeModelPath": str(_write(root / "rife.pth")),
                "ffprobePath": str(_write(root / "ffprobe.exe")),
                "timeoutSeconds": 60,
            }
            tela = {"executablePath": str(_write(root / "tela.exe")), "modelsPath": str(models)}
            report = asyncio.run(inspect_video_postproc(settings, tela, version_prober=old_version))
        self.assertFalse(report["ready"])
        self.assertFalse(report["relayVsr"]["versionSupported"])
        self.assertIn("VIDEO_POSTPROC_TELA_VERSION_UNSUPPORTED", [check["code"] for check in report["checks"]])

    def test_system_service_delegates_and_reads_the_tela_document(self) -> None:
        async def go() -> tuple[dict[str, Any], dict[str, Any]]:
            repo = MemorySettingsRepo()
            holder: dict[str, SystemSettingsService] = {}
            service = SystemSettingsService(
                repo,
                video_postproc_service=VideoPostprocSettingsService(
                    repo, tela_reader=lambda: holder["svc"].get_tela()
                ),
            )
            holder["svc"] = service
            await repo.put_checked(
                "tela", 0, {"enabled": True, "executablePath": "/soft/tela/tela.exe", "modelsPath": "/models"}
            )
            await service.update_video_postproc(
                VideoPostprocUpdateRequest(
                    revision=0,
                    enabled=True,
                    pythonPath="/opt/python",
                    runnerPath="/opt/runner.py",
                    rifeRoot="/opt/rife",
                    rifeModelPath="/opt/rife/rife.pth",
                    ffprobePath="/opt/ffprobe",
                )
            )
            return await service.get_video_postproc(), await service.check_video_postproc()

        settings, report = asyncio.run(go())
        self.assertTrue(settings["configured"])
        self.assertEqual(settings["revision"], 1)
        self.assertFalse(report["ready"])


class VideoPostprocPlanTests(unittest.TestCase):
    def test_declaration_accepts_only_the_closed_vocabulary(self) -> None:
        self.assertIsNone(parse_video_postproc_declaration(None))
        self.assertEqual(
            parse_video_postproc_declaration({"type": "video_postprocess", "version": 2}),
            {"type": "video_postprocess", "version": 2},
        )
        # v1 stays parseable so published snapshots hit the documented blocker.
        self.assertEqual(
            parse_video_postproc_declaration({"type": "video_postprocess", "version": 1}),
            {"type": "video_postprocess", "version": 1},
        )
        for bad in (
            {"type": "video_postprocess", "version": 3},
            {"type": "video_postprocess", "version": 2, "path": "C:/evil.exe"},
            {"type": "upscale", "version": 2},
            "video_postprocess",
        ):
            with self.assertRaises(ApiError) as raised:
                parse_video_postproc_declaration(bad)
            self.assertEqual(raised.exception.code, "INVALID_CODE_CONFIG")

    def test_plan_rejects_paths_urls_executables_and_models(self) -> None:
        base = {"schemaVersion": 2, "operation": "video_postprocess", "source": "video", "targetFps": 30}
        for injected in (
            {"inputPath": "/tmp/in.mp4"},
            {"url": "http://127.0.0.1:8188/prompt"},
            {"executable": "C:/Windows/System32/cmd.exe"},
            {"model": "relayvsr_x4"},
            {"pythonPath": "/usr/bin/python3"},
            {"upscaler": "relayvsr:x4"},
        ):
            with self.assertRaises(ApiError) as raised:
                parse_video_postproc_plan({**base, **injected})
            self.assertEqual(raised.exception.code, "INVALID_CODE_OUTPUT")
            self.assertIn("不允许的字段", raised.exception.message)

    def test_plan_enforces_ranges_and_even_dimensions(self) -> None:
        base = {"schemaVersion": 2, "operation": "video_postprocess", "source": "video"}
        with self.assertRaises(ApiError):
            parse_video_postproc_plan({**base, "targetFps": 0})
        with self.assertRaises(ApiError):
            parse_video_postproc_plan({**base, "targetFps": 121})
        with self.assertRaises(ApiError):
            parse_video_postproc_plan({**base, "targetFps": True})
        with self.assertRaises(ApiError):
            parse_video_postproc_plan({**base, "targetFps": 30, "output": {"width": 1921, "height": 1080}})
        with self.assertRaises(ApiError):
            parse_video_postproc_plan({**base, "targetFps": 30, "output": {"width": 32, "height": 32}})
        with self.assertRaises(ApiError):
            parse_video_postproc_plan({**base, "targetFps": 30, "output": {"width": 1920, "height": 1080, "path": "/x"}})
        parsed = parse_video_postproc_plan({**base, "targetFps": 30, "output": {"width": 1920, "height": 1080}})
        self.assertEqual(parsed["output"], {"width": 1920, "height": 1080, "keepAudio": True})
        self.assertEqual(parsed["trimStartFrames"], 0)
        self.assertEqual(parsed["mode"], "both")

    def test_plan_supports_interpolate_and_upscale_modes(self) -> None:
        base = {"schemaVersion": 2, "operation": "video_postprocess", "source": "video"}
        interp = parse_video_postproc_plan({**base, "mode": "interpolate", "targetFps": 30, "output": {"keepAudio": False}})
        self.assertEqual(interp["mode"], "interpolate")
        self.assertEqual(interp["targetFps"], 30)
        self.assertEqual(interp["output"], {"keepAudio": False})

        up_default = parse_video_postproc_plan({**base, "mode": "upscale"})
        self.assertEqual(up_default["mode"], "upscale")
        self.assertIsNone(up_default["targetFps"])
        self.assertIsNone(up_default["output"])

        up_audio_only = parse_video_postproc_plan({**base, "mode": "upscale", "output": {"keepAudio": False}})
        self.assertEqual(up_audio_only["output"], {"keepAudio": False})
        self.assertEqual(resolve_video_postproc_target(720, 1280, up_audio_only["output"]), {"width": 1080, "height": 1920})

        for bad in (
            {**base, "mode": "unknown", "targetFps": 30},
            {**base, "mode": "upscale", "targetFps": 30},
            {**base, "mode": "upscale", "trimStartFrames": 2},
            {**base, "mode": "interpolate", "targetFps": 30, "output": {"width": 1920, "height": 1080}},
            {**base, "mode": "upscale", "output": {"width": 1920}},
        ):
            with self.assertRaises(ApiError) as raised:
                parse_video_postproc_plan(bad)
            self.assertEqual(raised.exception.code, "INVALID_CODE_OUTPUT")

    def test_target_geometry_defaults_to_1080_short_side(self) -> None:
        self.assertEqual(relay_vsr_target_dimensions(320, 240, 1080), {"width": 1440, "height": 1080})
        self.assertEqual(resolve_video_postproc_target(720, 1280, None), {"width": 1080, "height": 1920})
        self.assertEqual(resolve_video_postproc_target(320, 240, {"width": 640, "height": 480}), {"width": 640, "height": 480})
        # Standard delivery sizes tolerate small 32px-grid aspect rounding (<= 4%) with matching orientation.
        self.assertEqual(resolve_video_postproc_target(1344, 768, {"width": 1920, "height": 1080}), {"width": 1920, "height": 1080})
        self.assertEqual(resolve_video_postproc_target(768, 1344, {"width": 1080, "height": 1920}), {"width": 1080, "height": 1920})
        self.assertEqual(resolve_video_postproc_target(1152, 896, {"width": 1440, "height": 1080}), {"width": 1440, "height": 1080})
        # Opposite orientation or non-standard aspect mismatch must still be rejected.
        with self.assertRaises(ApiError):
            resolve_video_postproc_target(1344, 768, {"width": 1080, "height": 1920})
        with self.assertRaises(ApiError):
            resolve_video_postproc_target(320, 240, {"width": 640, "height": 470})
        with self.assertRaises(ApiError):
            resolve_video_postproc_target(1280, 720, {"width": 640, "height": 360})

    def test_resize_uses_lanczos_cover_crop_and_square_sar(self) -> None:
        from pathlib import Path
        from unittest.mock import AsyncMock, patch
        import asyncio
        from backend.engine.providers.video_postproc import VideoPostprocessHost

        host = VideoPostprocessHost()
        fake_run = AsyncMock(return_value=(0, b"", b""))
        with patch("backend.engine.providers.video_postproc.run_process", fake_run):
            asyncio.run(
                host._resize(
                    ffmpeg="ffmpeg",
                    source=Path("in.mp4"),
                    destination=Path("out.mp4"),
                    width=1920,
                    height=1080,
                    has_audio=True,
                    timeout_seconds=30,
                    cancel_event=None,
                )
            )
        argv = fake_run.await_args.args[0]
        vf_index = argv.index("-vf") + 1
        self.assertEqual(
            argv[vf_index],
            "scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos,crop=1920:1080,setsar=1",
        )


class GpuPoolTests(unittest.TestCase):
    def test_declared_host_operation_escalates_to_the_exclusive_pool(self) -> None:
        provider = CodeWorkerProvider()
        self.assertEqual(provider.gpu_mode, "none")
        self.assertEqual(resolve_gpu_mode(provider, {}), "none")
        self.assertEqual(resolve_gpu_mode(provider, {"code": "return {}"}), "none")
        declaration = {"type": "video_postprocess", "version": 2}
        self.assertEqual(resolve_gpu_mode(provider, {"videoPostprocess": declaration}), "exclusive")
        self.assertEqual(provider.gpu_mode_for({"videoPostprocess": declaration}), "exclusive")
        # A malformed declaration must not reserve the GPU before validation fails.
        self.assertEqual(provider.gpu_mode_for({"videoPostprocess": {"type": "video_postprocess", "version": 9}}), "none")

    def _run_step(self, provider: Any, capability_config: dict[str, Any]) -> _SpyScheduler:
        store = MemoryRunStore()
        registry = ProviderRegistry()
        registry.register(provider)
        scheduler = _SpyScheduler()
        executor = WorkflowExecutor(store, registry, scheduler)
        run_service = RunService(store, executor=executor)

        async def go() -> None:
            submitted = await run_service.submit_run(
                SubmitRunRequest(
                    projectKey="video-postproc-pool",
                    sceneId="image_generation",
                    workflow={
                        "steps": [
                            {
                                "id": "postproc",
                                "kind": "capability",
                                "capabilityId": "core.code",
                                "capabilityConfig": capability_config,
                                "inputs": [],
                                "outputs": [dict(port) for port in OUTPUT_PORTS],
                            }
                        ]
                    },
                    inputValues={},
                ),
                owner_user_id=None,
                enforce_user_cap=False,
            )
            claimed = await store.claim_next("video-postproc-pool", uuid4(), 30)
            assert claimed is not None
            await executor.execute_claimed(claimed)
            await run_service.get_run(str(submitted.runId))

        asyncio.run(go())
        return scheduler

    def test_executor_uses_exclusive_gpu_for_declaring_core_code_step(self) -> None:
        scheduler = self._run_step(
            CodeWorkerProvider(), {"videoPostprocess": {"type": "video_postprocess", "version": 2}}
        )
        self.assertEqual(scheduler.calls, ["gpu:exclusive"])

    def test_executor_keeps_plain_core_code_on_the_general_pool(self) -> None:
        scheduler = self._run_step(CodeWorkerProvider(), {"code": "return {}"})
        self.assertEqual(scheduler.calls, ["general"])


class _FakeServeManager:
    def __init__(self, calls: list[dict[str, str]]) -> None:
        self.calls = calls

    async def ensure_started(self, **_kwargs: object) -> None:
        pass

    async def yield_gpu(self) -> None:
        pass

    async def render_video(self, fields: dict[str, str], *, upload_field: str, upload_path: str, **_kwargs: object) -> bytes:
        self.calls.append({"upload_field": upload_field, "upload_path": upload_path, **fields})
        return MP4_HEADER + b"raw"


class HostOperationTests(unittest.TestCase):
    """End-to-end host orchestration with faked child processes (no GPU, no ffmpeg)."""

    def _fixture(self) -> tuple[tempfile.TemporaryDirectory, Path, Path, dict[str, Any], dict[str, Any]]:
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        models = root / "models"
        _write(models / "diffusion_models" / DIT_NAME, b"dit")
        _write(models / "vae" / VAE_NAME, b"vae")
        settings = {
            "enabled": True,
            "pythonPath": str(_write(root / "python.exe")),
            "runnerPath": str(_write(root / "runner.py")),
            "rifeRoot": str(root),
            "rifeModelPath": str(_write(root / "rife.pth")),
            "ffprobePath": str(_write(root / "ffprobe.exe")),
            "ffmpegPath": str(_write(root / "ffmpeg.exe")),
            "timeoutSeconds": 120,
        }
        tela = {"executablePath": str(_write(root / "tela.exe")), "modelsPath": str(models), "device": 0,
                "serveEnabled": True, "checkpoints": {"ref2va": DIT_NAME}}
        return tmp, root, models, settings, tela

    def _context(self, run_dir: Path, *, plan: dict[str, Any]) -> tuple[ProviderContext, Path]:
        source = _write(run_dir / "outputs" / "media" / "source.mp4", MP4_HEADER + b"src")
        ctx = ProviderContext(
            run_id=UUID(run_dir.name),
            step_id="postproc",
            item_key="single",
            inputs={
                "video": {
                    "kind": "media",
                    "__zaneRuntime": "media",
                    "mediaKind": "video",
                    "items": [
                        {
                            "id": "source.mp4",
                            "kind": "video",
                            "filename": "source.mp4",
                            "locator": {"type": "path", "value": str(source)},
                        }
                    ],
                },
                "plan": plan,
            },
            config={"code": "return {plan: {}}", "videoPostprocess": {"type": "video_postprocess", "version": 2}},
            cancel_event=asyncio.Event(),
            output_ports=tuple(dict(port) for port in OUTPUT_PORTS),
        )
        return ctx, source

    def _host(
        self,
        root: Path,
        *,
        settings: dict[str, Any],
        tela: dict[str, Any],
        probes: dict[str, dict[str, Any]],
        serve_calls: list[dict[str, str]],
        receipt: dict[str, Any] | None = None,
    ) -> VideoPostprocessHost:
        repo = MemorySettingsRepo()

        async def seed() -> None:
            await repo.put_checked("video-postproc", 0, {k: v for k, v in settings.items() if k != "ffmpegPath"})
            await repo.put_checked("tela", 0, tela)

        asyncio.run(seed())

        async def fake_run_process(args, *, cwd, timeout_seconds, cancel_event=None, stdin_bytes=None, env=None):
            name = Path(args[0]).name.lower()
            if name.startswith("ffprobe"):
                target = Path(args[-1])
                probe = probes.get(target.name)
                if probe is None:
                    return 1, b"", b"no such stream"
                return 0, json.dumps(probe).encode("utf-8"), b""
            if name.startswith("ffmpeg"):
                destination = Path(args[-1])
                destination.write_bytes(MP4_HEADER + b"resized")
                probes[destination.name] = probes["resized.mp4"]
                return 0, b"", b""
            work = Path(cwd)
            (work / "interpolated.mp4").write_bytes(MP4_HEADER + b"interpolated")
            payload = receipt if receipt is not None else {"ok": True, "interpolated": "interpolated.mp4"}
            return 0, json.dumps(payload).encode("utf-8"), b""

        patcher = mock.patch(
            "backend.engine.providers.video_postproc.run_process", fake_run_process
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        return VideoPostprocessHost(
            settings_repo=repo,
            artifacts_root=root / "runs",
            version_prober=_never_version,
            serve_manager=_FakeServeManager(serve_calls),
        )

    def _probes(
        self, *, raw_width: int = 640, raw_height: int = 480, upscaled: tuple[int, int] = (1440, 1080)
    ) -> dict[str, dict[str, Any]]:
        return {
            "input.mp4": _stream(320, 240, 10, 20, 2.0, audio=True),
            "interpolated.mp4": _stream(320, 240, 20, 40, 2.0, audio=True),
            "raw.mp4": _stream(raw_width, raw_height, 20, 40, 2.0, audio=True),
            "relayvsr-x2.mp4": _stream(raw_width, raw_height, 20, 40, 2.0, audio=True),
            "resized.mp4": _stream(upscaled[0], upscaled[1], 20, 40, 2.0, audio=True),
            "upscaled.mp4": _stream(upscaled[0], upscaled[1], 20, 40, 2.0, audio=True),
        }

    def test_host_archives_both_videos_and_uses_the_fixed_upscaler(self) -> None:
        tmp, root, models, settings, tela = self._fixture()
        self.addCleanup(tmp.cleanup)
        run_dir = root / "runs" / str(uuid4())
        ctx, _source = self._context(run_dir, plan=_plan())
        serve_calls: list[list[str]] = []
        host = self._host(root, settings=settings, tela=tela, probes=self._probes(), serve_calls=serve_calls)

        interpolated, upscaled = asyncio.run(host.execute(ctx, {"type": "video_postprocess", "version": 2}, ctx.inputs["plan"]))

        media_dir = run_dir / "outputs" / "media"
        self.assertEqual(len(serve_calls), 1)
        call = serve_calls[0]
        self.assertEqual(call["upload_field"], "ref")
        self.assertEqual(call["upscaler"], f"{DIT_NAME}:interval=15")
        self.assertTrue(call["upload_path"].endswith("interpolated.mp4"))
        self.assertEqual(interpolated["items"][0]["filename"], upscaled["items"][0]["filename"].replace("upscaled", "interpolated"))
        for value in (interpolated, upscaled):
            self.assertEqual(value["mediaKind"], "video")
            self.assertTrue((media_dir / value["items"][0]["filename"]).is_file())
        self.assertTrue(interpolated["items"][0]["filename"].endswith("-interpolated.mp4"))
        self.assertTrue(upscaled["items"][0]["filename"].endswith("-upscaled.mp4"))
        self.assertTrue((media_dir / upscaled["items"][0]["filename"]).read_bytes().startswith(MP4_HEADER))

    def test_host_skips_resize_when_raw_output_already_matches(self) -> None:
        tmp, root, _models, settings, tela = self._fixture()
        self.addCleanup(tmp.cleanup)
        run_dir = root / "runs" / str(uuid4())
        plan = _plan(output={"width": 640, "height": 480})
        ctx, _source = self._context(run_dir, plan=plan)
        serve_calls: list[list[str]] = []
        host = self._host(
            root,
            settings=settings,
            tela=tela,
            probes=self._probes(upscaled=(640, 480)),
            serve_calls=serve_calls,
        )

        _interpolated, upscaled = asyncio.run(
            host.execute(ctx, {"type": "video_postprocess", "version": 2}, plan)
        )
        media_dir = run_dir / "outputs" / "media"
        self.assertTrue((media_dir / upscaled["items"][0]["filename"]).is_file())

    def test_host_rejects_an_invalid_runner_receipt(self) -> None:
        tmp, root, _models, settings, tela = self._fixture()
        self.addCleanup(tmp.cleanup)
        run_dir = root / "runs" / str(uuid4())
        ctx, _source = self._context(run_dir, plan=_plan())
        host = self._host(
            root,
            settings=settings,
            tela=tela,
            probes=self._probes(),
            serve_calls=[],
            receipt={"ok": True, "interpolated": "/etc/passwd"},
        )
        with self.assertRaises(ApiError) as raised:
            asyncio.run(host.execute(ctx, {"type": "video_postprocess", "version": 2}, ctx.inputs["plan"]))
        self.assertEqual(raised.exception.code, "VIDEO_POSTPROC_OUTPUT_INVALID")

    def test_host_blocks_v1_plans(self) -> None:
        tmp, root, _models, settings, tela = self._fixture()
        self.addCleanup(tmp.cleanup)
        run_dir = root / "runs" / str(uuid4())
        ctx, _source = self._context(run_dir, plan=_plan(schemaVersion=1))
        host = self._host(root, settings=settings, tela=tela, probes=self._probes(), serve_calls=[])
        with self.assertRaises(ApiError) as raised:
            asyncio.run(host.execute(ctx, {"type": "video_postprocess", "version": 2}, ctx.inputs["plan"]))
        self.assertEqual(raised.exception.code, "VIDEO_POSTPROC_VALIDATION_BLOCKED")
        self.assertEqual(raised.exception.status_code, 409)

    def test_host_rejects_inputs_outside_the_run_archive(self) -> None:
        tmp, root, _models, settings, tela = self._fixture()
        self.addCleanup(tmp.cleanup)
        run_dir = root / "runs" / str(uuid4())
        ctx, _source = self._context(run_dir, plan=_plan())
        outside = _write(root / "elsewhere" / "clip.mp4", MP4_HEADER + b"src")
        ctx.inputs["video"]["items"][0]["locator"] = {"type": "path", "value": str(outside)}
        host = self._host(root, settings=settings, tela=tela, probes=self._probes(), serve_calls=[])
        with self.assertRaises(ApiError) as raised:
            asyncio.run(host.execute(ctx, {"type": "video_postprocess", "version": 2}, ctx.inputs["plan"]))
        self.assertEqual(raised.exception.code, "VIDEO_POSTPROC_INPUT_INVALID")

    def test_host_interpolate_only_skips_upscale_and_does_not_require_tela(self) -> None:
        tmp, root, _models, settings, _tela = self._fixture()
        self.addCleanup(tmp.cleanup)
        run_dir = root / "runs" / str(uuid4())
        plan = {
            "schemaVersion": 2,
            "operation": "video_postprocess",
            "mode": "interpolate",
            "source": "video",
            "trimStartFrames": 0,
            "targetFps": 20,
            "output": {"keepAudio": True},
        }
        ctx, _source = self._context(run_dir, plan=plan)
        serve_calls: list[dict[str, Any]] = []
        empty_tela = {"enabled": False, "executablePath": "", "modelsPath": "", "device": 0, "serveEnabled": False}
        host = self._host(root, settings=settings, tela=empty_tela, probes=self._probes(), serve_calls=serve_calls)

        interpolated, upscaled = asyncio.run(host.execute(ctx, {"type": "video_postprocess", "version": 2}, plan))

        self.assertEqual(serve_calls, [])
        self.assertIsNone(upscaled)
        self.assertIsNotNone(interpolated)
        media_dir = run_dir / "outputs" / "media"
        filename = interpolated["items"][0]["filename"]
        self.assertTrue(filename.endswith("-interpolated.mp4"))
        self.assertTrue((media_dir / filename).is_file())

    def test_host_upscale_only_skips_rife_and_does_not_require_rife(self) -> None:
        tmp, root, _models, settings, tela = self._fixture()
        self.addCleanup(tmp.cleanup)
        run_dir = root / "runs" / str(uuid4())
        plan = {
            "schemaVersion": 2,
            "operation": "video_postprocess",
            "mode": "upscale",
            "source": "video",
            "output": {"keepAudio": True},
        }
        ctx, _source = self._context(run_dir, plan=plan)
        serve_calls: list[dict[str, Any]] = []
        no_rife_settings = {
            **settings,
            "pythonPath": "",
            "runnerPath": "",
            "rifeRoot": "",
            "rifeModelPath": "",
        }
        probes = {
            "input.mp4": _stream(320, 240, 10, 20, 2.0, audio=True),
            "relayvsr-x2.mp4": _stream(640, 480, 10, 20, 2.0, audio=True),
            "resized.mp4": _stream(1440, 1080, 10, 20, 2.0, audio=True),
            "upscaled.mp4": _stream(1440, 1080, 10, 20, 2.0, audio=True),
        }
        host = self._host(root, settings=no_rife_settings, tela=tela, probes=probes, serve_calls=serve_calls)

        interpolated, upscaled = asyncio.run(host.execute(ctx, {"type": "video_postprocess", "version": 2}, plan))

        self.assertIsNone(interpolated)
        self.assertIsNotNone(upscaled)
        self.assertEqual(len(serve_calls), 1)
        self.assertTrue(serve_calls[0]["upload_path"].endswith("input.mp4"))
        media_dir = run_dir / "outputs" / "media"
        filename = upscaled["items"][0]["filename"]
        self.assertTrue(filename.endswith("-upscaled.mp4"))
        self.assertTrue((media_dir / filename).is_file())

    def test_host_sends_configured_upscale_interval_and_zero_detail_on_single_pass(self) -> None:
        tmp, root, _models, settings, tela = self._fixture()
        self.addCleanup(tmp.cleanup)
        run_dir = root / "runs" / str(uuid4())
        plan = {
            "schemaVersion": 2,
            "operation": "video_postprocess",
            "mode": "upscale",
            "source": "video",
            "output": {"keepAudio": True},
        }
        ctx, _source = self._context(run_dir, plan=plan)
        serve_calls: list[dict[str, str]] = []
        probes = {
            "input.mp4": _stream(320, 240, 10, 20, 2.0, audio=True),
            "relayvsr-x2.mp4": _stream(640, 480, 10, 20, 2.0, audio=True),
            "resized.mp4": _stream(1440, 1080, 10, 20, 2.0, audio=True),
            "upscaled.mp4": _stream(1440, 1080, 10, 20, 2.0, audio=True),
        }
        host = self._host(
            root,
            settings={**settings, "upscaleInterval": 20, "upscaleDetail": 0},
            tela=tela,
            probes=probes,
            serve_calls=serve_calls,
        )

        asyncio.run(host.execute(ctx, {"type": "video_postprocess", "version": 2}, plan))

        self.assertEqual(len(serve_calls), 1)
        self.assertEqual(serve_calls[0]["upscaler"], f"{DIT_NAME}:interval=20:detail=0")

    def test_host_sends_configured_upscale_knobs_on_chunked_path(self) -> None:
        tmp, root, _models, settings, tela = self._fixture()
        self.addCleanup(tmp.cleanup)
        run_dir = root / "runs" / str(uuid4())
        plan = {
            "schemaVersion": 2,
            "operation": "video_postprocess",
            "mode": "upscale",
            "source": "video",
            "output": {"keepAudio": True},
        }
        ctx, _source = self._context(run_dir, plan=plan)
        serve_calls: list[dict[str, str]] = []
        long_source = _stream(320, 240, 10, 500, 50.0, audio=True)
        long_upscaled = _stream(1440, 1080, 10, 500, 50.0, audio=True)
        probes = {
            "input.mp4": long_source,
            "resized.mp4": long_upscaled,
            "relayvsr-x2.mp4": long_upscaled,
            "upscaled.mp4": long_upscaled,
        }
        host = self._host(
            root,
            settings={**settings, "upscaleInterval": 30, "upscaleDetail": 0.35},
            tela=tela,
            probes=probes,
            serve_calls=serve_calls,
        )

        _interpolated, upscaled = asyncio.run(
            host.execute(ctx, {"type": "video_postprocess", "version": 2}, plan)
        )

        self.assertIsNotNone(upscaled)
        self.assertEqual(len(serve_calls), 1)
        self.assertTrue(serve_calls[0]["upload_path"].endswith("chunk_%04d.mp4"))
        self.assertEqual(serve_calls[0]["upscaler"], f"{DIT_NAME}:interval=30:detail=0.35")


class UpscalerSpecWiringTests(unittest.TestCase):
    def test_single_pass_and_chunked_render_calls_both_use_upscaler_spec(self) -> None:
        source = (
            Path(__file__).resolve().parents[1]
            / "backend" / "engine" / "providers" / "video_postproc.py"
        ).read_text(encoding="utf-8")
        tree = ast.parse(source)
        functions = {
            node.name: node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in {"_upscale", "_upscale_chunked"}
        }
        self.assertEqual(set(functions), {"_upscale", "_upscale_chunked"})
        total_render_calls = 0
        for name, func in functions.items():
            upscaler_spec_calls = 0
            render_calls = 0
            for node in ast.walk(func):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "render_video"):
                    continue
                render_calls += 1
                fields = next((kw.value for kw in node.keywords if kw.arg == "fields"), None)
                self.assertIsInstance(fields, ast.Dict, name)
                values = [
                    value for key, value in zip(fields.keys, fields.values)
                    if isinstance(key, ast.Constant) and key.value == "upscaler"
                ]
                self.assertEqual(len(values), 1, name)
                value = values[0]
                self.assertTrue(
                    isinstance(value, ast.Call)
                    and isinstance(value.func, ast.Name)
                    and value.func.id == "upscaler_spec",
                    f"{name} 必须用共享的 upscaler_spec 生成 upscaler 字段",
                )
                upscaler_spec_calls += 1
            self.assertEqual(render_calls, 1, name)
            self.assertEqual(upscaler_spec_calls, 1, name)
            total_render_calls += render_calls
        self.assertEqual(total_render_calls, 2)

class ProviderBranchTests(unittest.TestCase):
    def _ctx(self, *, declaration: Any, ports: tuple[dict[str, Any], ...] = OUTPUT_PORTS) -> ProviderContext:
        return ProviderContext(
            run_id=uuid4(),
            step_id="postproc",
            item_key="single",
            inputs={},
            config={"code": "return {plan: {}}", "videoPostprocess": declaration},
            cancel_event=asyncio.Event(),
            output_ports=ports,
        )

    def test_v1_declaration_is_blocked_before_any_process_starts(self) -> None:
        provider = CodeWorkerProvider(js_worker=_FakeJsWorker({"schemaVersion": 1, "targetFps": 30}))
        outcome = asyncio.run(provider.execute(self._ctx(declaration={"type": "video_postprocess", "version": 1})))
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "VIDEO_POSTPROC_VALIDATION_BLOCKED")

    def test_missing_host_ports_are_rejected(self) -> None:
        provider = CodeWorkerProvider(js_worker=_FakeJsWorker({"schemaVersion": 2, "targetFps": 30}))
        outcome = asyncio.run(
            provider.execute(
                self._ctx(
                    declaration={"type": "video_postprocess", "version": 2},
                    ports=({"key": "plan", "type": "json"},),
                )
            )
        )
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "INVALID_CODE_CONFIG")

    def test_missing_plan_output_is_rejected(self) -> None:
        class _NoPlanWorker:
            async def invoke(self, _method: str, _payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
                return {"outputs": {}}

        provider = CodeWorkerProvider(js_worker=_NoPlanWorker(), video_postprocess=mock.Mock())
        outcome = asyncio.run(provider.execute(self._ctx(declaration={"type": "video_postprocess", "version": 2})))
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.error_code, "INVALID_CODE_OUTPUT")

    def test_malformed_declaration_fails_config_validation(self) -> None:
        provider = CodeWorkerProvider()
        with self.assertRaises(ApiError) as raised:
            asyncio.run(provider.validate_config({"code": "x", "videoPostprocess": {"type": "video_postprocess"}}))
        self.assertEqual(raised.exception.code, "INVALID_CODE_CONFIG")

    def test_single_stage_ports_match_plan_mode(self) -> None:
        interp_plan = {
            "schemaVersion": 2,
            "operation": "video_postprocess",
            "mode": "interpolate",
            "source": "video",
            "targetFps": 30,
        }
        up_plan = {
            "schemaVersion": 2,
            "operation": "video_postprocess",
            "mode": "upscale",
            "source": "video",
        }
        fake_host = mock.Mock()
        fake_host.execute = mock.AsyncMock(return_value=({"kind": "media", "items": [{"filename": "a.mp4"}]}, None))
        provider = CodeWorkerProvider(js_worker=_FakeJsWorker(interp_plan), video_postprocess=fake_host)
        ok_interp = asyncio.run(
            provider.execute(
                self._ctx(
                    declaration={"type": "video_postprocess", "version": 2},
                    ports=({"key": "plan", "type": "json"}, {"key": "interpolated", "type": "video_list"}),
                )
            )
        )
        self.assertEqual(ok_interp.status, "completed")
        self.assertIn("interpolated", ok_interp.outputs)
        self.assertNotIn("upscaled", ok_interp.outputs)

        mismatch = asyncio.run(
            provider.execute(
                self._ctx(
                    declaration={"type": "video_postprocess", "version": 2},
                    ports=({"key": "plan", "type": "json"}, {"key": "upscaled", "type": "video_list"}),
                )
            )
        )
        self.assertEqual(mismatch.status, "failed")
        self.assertEqual(mismatch.error_code, "INVALID_CODE_CONFIG")

        fake_host_up = mock.Mock()
        fake_host_up.execute = mock.AsyncMock(return_value=(None, {"kind": "media", "items": [{"filename": "b.mp4"}]}))
        provider_up = CodeWorkerProvider(js_worker=_FakeJsWorker(up_plan), video_postprocess=fake_host_up)
        ok_up = asyncio.run(
            provider_up.execute(
                self._ctx(
                    declaration={"type": "video_postprocess", "version": 2},
                    ports=({"key": "plan", "type": "json"}, {"key": "upscaled", "type": "video_list"}),
                )
            )
        )
        self.assertEqual(ok_up.status, "completed")
        self.assertIn("upscaled", ok_up.outputs)
        self.assertNotIn("interpolated", ok_up.outputs)

    def test_split_example_scene_templates_are_well_formed(self) -> None:
        root = Path(__file__).resolve().parents[1] / "examples" / "scenes"
        interp = json.loads((root / "video-interpolate-rife.json").read_text(encoding="utf-8"))
        upscale = json.loads((root / "video-upscale-relayvsr.json").read_text(encoding="utf-8"))
        self.assertEqual(interp["scene"]["id"], "video_interpolate")
        self.assertEqual(upscale["scene"]["id"], "video_upscale")
        interp_step = interp["workflow"]["steps"][0]
        self.assertEqual(interp_step["capabilityId"], "core.video_interpolate")
        self.assertNotIn("code", interp_step["capabilityConfig"])
        self.assertNotIn("videoPostprocess", interp_step["capabilityConfig"])
        self.assertEqual(interp_step["capabilityConfig"]["targetFps"], 30)
        self.assertEqual(interp_step["outputs"], [{"key": "interpolated", "label": "补帧视频", "type": "video_list"}])
        upscale_step = upscale["workflow"]["steps"][0]
        self.assertEqual(upscale_step["capabilityId"], "core.tela")
        self.assertEqual(upscale_step["capabilityConfig"]["role"], "upscale")
        self.assertNotIn("code", upscale_step["capabilityConfig"])
        self.assertNotIn("videoPostprocess", upscale_step["capabilityConfig"])
        self.assertEqual(upscale_step["capabilityConfig"]["maxSourcePixels"], 2100000)
        self.assertEqual(upscale_step["capabilityConfig"]["maxTargetPixels"], 8300000)
        self.assertEqual(upscale_step["capabilityConfig"]["maxDurationSeconds"], 180)
        self.assertEqual(upscale_step["capabilityConfig"]["maxFrames"], 5400)
        self.assertEqual(upscale["workflow"]["outputs"][0]["sourceRef"], "step.upscale.outputs.result")


class TelaUpscaleAndGpuGuardTests(unittest.TestCase):
    def test_tela_upscale_static_exclusive_gpu_lock_and_no_skip_yield(self) -> None:
        from backend.engine.contracts import resolve_gpu_mode
        from backend.engine.gpu_vram import resolve_gpu_vram_requirement
        from backend.engine.providers.tela import TelaProvider

        provider = TelaProvider()
        self.assertEqual(provider.gpu_mode, "exclusive")
        self.assertEqual(resolve_gpu_mode(provider, {"role": "upscale"}), "exclusive")
        vram_req = asyncio.run(resolve_gpu_vram_requirement(provider, {"role": "upscale"}, {}))
        self.assertIsNone(vram_req)

    def test_tela_preflight_validates_upscale_role_and_gpu_limit_config(self) -> None:
        from backend.engine.tela_foundation import preflight_tela_config

        ok = preflight_tela_config(
            {
                "role": "upscale",
                "maxSourcePixels": 2_100_000,
                "maxTargetPixels": 8_300_000,
                "maxDurationSeconds": 180,
                "maxFrames": 5400,
            }
        )
        self.assertTrue(ok["ok"])

        bad_source = preflight_tela_config({"role": "upscale", "maxSourcePixels": 100})
        self.assertFalse(bad_source["ok"])
        self.assertEqual(bad_source["errors"][0]["code"], "TELA_INVALID_CONFIG")

        bad_bool = preflight_tela_config({"role": "upscale", "maxFrames": True})
        self.assertFalse(bad_bool["ok"])

        bad_dub = preflight_tela_config({"role": "upscale", "dub": True})
        self.assertFalse(bad_dub["ok"])

    def test_enforce_upscale_gpu_limits_rejects_oversized_inputs(self) -> None:
        from backend.engine.providers.video_postproc import enforce_upscale_gpu_limits

        # Within default limits passes cleanly
        enforce_upscale_gpu_limits(
            {"width": 1280, "height": 720, "durationSeconds": 10.0, "frameCount": 240},
            {"width": 1920, "height": 1080},
        )
        # Source pixels exceed limit (4K source -> 8.29 MP > 2.10 MP)
        with self.assertRaises(ApiError) as src_ctx:
            enforce_upscale_gpu_limits(
                {"width": 3840, "height": 2160, "durationSeconds": 5.0, "frameCount": 120},
                {"width": 3840, "height": 2160},
            )
        self.assertEqual(src_ctx.exception.code, "GPU_COMPUTE_LIMIT_EXCEEDED")

        # Target pixels exceed limit (8K target > 8.30 MP)
        with self.assertRaises(ApiError) as tgt_ctx:
            enforce_upscale_gpu_limits(
                {"width": 1280, "height": 720, "durationSeconds": 5.0, "frameCount": 120},
                {"width": 7680, "height": 4320},
            )
        self.assertEqual(tgt_ctx.exception.code, "GPU_COMPUTE_LIMIT_EXCEEDED")

        # Duration exceeds limit (> 180s)
        with self.assertRaises(ApiError) as dur_ctx:
            enforce_upscale_gpu_limits(
                {"width": 640, "height": 360, "durationSeconds": 240.0, "frameCount": 1000},
                {"width": 1280, "height": 720},
            )
        self.assertEqual(dur_ctx.exception.code, "GPU_COMPUTE_LIMIT_EXCEEDED")

        # Frame count exceeds limit (> 5400 frames)
        with self.assertRaises(ApiError) as frm_ctx:
            enforce_upscale_gpu_limits(
                {"width": 640, "height": 360, "durationSeconds": 100.0, "frameCount": 6000},
                {"width": 1280, "height": 720},
            )
        self.assertEqual(frm_ctx.exception.code, "GPU_COMPUTE_LIMIT_EXCEEDED")

    def test_tela_upscale_role_executes_without_custom_code_and_enforces_limits(self) -> None:
        from unittest.mock import patch
        from backend.engine.providers.tela import TelaProvider

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            models = root / "models"
            _write(models / "diffusion_models" / DIT_NAME, b"dit")
            _write(models / "vae" / VAE_NAME, b"vae")
            ffprobe = _write(root / "ffprobe.exe")
            _write(root / "ffmpeg.exe")
            tela_exe = _write(root / "tela.exe")
            run_id = uuid4()
            source = _write(root / "artifacts" / str(run_id) / "outputs" / "media" / "clip.mp4", MP4_HEADER + b"src")
            repo = MemorySettingsRepo()

            async def seed() -> None:
                await repo.put_checked(
                    "video-postproc",
                    0,
                    {
                        "enabled": True,
                        "ffprobePath": str(ffprobe),
                        "timeoutSeconds": 120,
                        "upscaleInterval": 30,
                        "upscaleDetail": 0.6,
                    },
                )
                await repo.put_checked(
                    "tela",
                    0,
                    {
                        "enabled": True,
                        "executablePath": str(tela_exe),
                        "modelsPath": str(models),
                        "device": 0,
                        "serveEnabled": True,
                        "checkpoints": {"ref2va": DIT_NAME},
                    },
                )

            asyncio.run(seed())
            serve_calls: list[dict[str, str]] = []
            serve = _FakeServeManager(serve_calls)
            probes = {
                "input.mp4": _stream(320, 240, 24, 48, 2.0, audio=True),
                "relayvsr-x2.mp4": _stream(640, 480, 24, 48, 2.0, audio=True),
                "upscaled.mp4": _stream(1440, 1080, 24, 48, 2.0, audio=True),
            }

            async def fake_run(args, **_kwargs):
                exe = Path(args[0]).name.lower()
                if "ffprobe" in exe:
                    name = Path(args[-1]).name
                    return 0, json.dumps(probes[name]).encode("utf-8"), b""
                Path(args[-1]).write_bytes(MP4_HEADER + b"resized")
                return 0, b"", b""

            async def fake_version(*_a, **_kw):
                return "tela 0.5.25"

            host = VideoPostprocessHost(
                settings_repo=repo,
                artifacts_root=root / "artifacts",
                version_prober=fake_version,
                serve_manager=serve,
            )
            provider = TelaProvider(
                settings_repo=repo,
                artifacts_root=root / "artifacts",
                serve_manager=serve,
                video_postprocess=host,
            )
            video_input = {"items": [{"kind": "video", "locator": {"type": "path", "value": str(source)}}]}

            # 1) Tight GPU compute limit blocks BEFORE invoking Tela serve
            with patch("backend.engine.providers.video_postproc.run_process", side_effect=fake_run):
                blocked = asyncio.run(
                    provider.execute(
                        ProviderContext(
                            run_id=run_id,
                            step_id="upscale",
                            item_key="single",
                            inputs={"video": video_input, "keep_audio": True},
                            config={"role": "upscale", "maxDurationSeconds": 1},
                            cancel_event=asyncio.Event(),
                            output_ports=({"key": "result", "type": "video_list"},),
                        )
                    )
                )
            self.assertEqual(blocked.status, "failed")
            self.assertEqual(blocked.error_code, "GPU_COMPUTE_LIMIT_EXCEEDED")
            self.assertEqual(len(serve_calls), 0)

            # 2) Valid request completes natively via core.tela without prompt/frames/core.code
            with patch("backend.engine.providers.video_postproc.run_process", side_effect=fake_run):
                outcome = asyncio.run(
                    provider.execute(
                        ProviderContext(
                            run_id=run_id,
                            step_id="upscale",
                            item_key="single",
                            inputs={"video": video_input, "keep_audio": True},
                            config={"role": "upscale"},
                            cancel_event=asyncio.Event(),
                            output_ports=({"key": "result", "type": "video_list"},),
                        )
                    )
                )
            self.assertEqual(outcome.status, "completed", outcome.error_message)
            self.assertIn("result", outcome.outputs)
            self.assertEqual(len(serve_calls), 1)
            self.assertEqual(serve_calls[0]["upscaler"], f"{DIT_NAME}:interval=30:detail=0.6")


class VideoInterpolateProviderTests(unittest.TestCase):
    def test_registered_with_native_exclusive_gpu_mode_and_unconditional_vram_yield(self) -> None:
        from backend.engine.gpu_vram import resolve_gpu_vram_requirement
        from backend.engine.providers import core
        from backend.engine.providers.video_interpolate import VideoInterpolateProvider

        provider = core.build_default_provider_registry().get("core.video_interpolate")
        self.assertIsInstance(provider, VideoInterpolateProvider)
        self.assertEqual(provider.gpu_mode, "exclusive")
        self.assertEqual(resolve_gpu_mode(provider, {}), "exclusive")
        # Heavy GPU step: must NOT opt into skip-yield (returns None so executor yields Tela/ComfyUI unconditionally).
        self.assertIsNone(asyncio.run(resolve_gpu_vram_requirement(provider, {}, {})))

    def test_executor_schedules_core_video_interpolate_on_exclusive_gpu_and_yields_vram(self) -> None:
        from backend.engine.providers.video_interpolate import VideoInterpolateProvider

        fake_host = mock.Mock()
        fake_host.execute = mock.AsyncMock(
            return_value=({"kind": "media", "__zaneRuntime": "media", "mediaKind": "video", "items": [{"filename": "out.mp4"}]}, None)
        )
        provider = VideoInterpolateProvider(video_postprocess=fake_host)
        tela_yielded = False

        class _SpyTelaManager:
            def has_resident_vram(self) -> bool:
                return True

            async def yield_gpu(self) -> None:
                nonlocal tela_yielded
                tela_yielded = True

            def task_finished(self) -> None:
                pass

        store = MemoryRunStore()
        registry = ProviderRegistry()
        registry.register(provider)
        scheduler = _SpyScheduler()
        executor = WorkflowExecutor(store, registry, scheduler, tela_serve_manager=_SpyTelaManager())
        run_service = RunService(store, executor=executor)

        async def go() -> Any:
            submitted = await run_service.submit_run(
                SubmitRunRequest(
                    projectKey="video-interpolate-gpu",
                    sceneId="video_interpolate",
                    workflow={
                        "steps": [
                            {
                                "id": "interpolate",
                                "kind": "capability",
                                "capabilityId": "core.video_interpolate",
                                "capabilityConfig": {"targetFps": 60, "trimStartFrames": 2, "keepAudio": False},
                                "inputs": [],
                                "outputs": [{"key": "interpolated", "type": "video_list"}],
                            }
                        ]
                    },
                    inputValues={},
                ),
                owner_user_id=None,
                enforce_user_cap=False,
            )
            claimed = await store.claim_next("video-interpolate-gpu", uuid4(), 30)
            assert claimed is not None
            await executor.execute_claimed(claimed)
            return await run_service.get_run(str(submitted.runId))

        run = asyncio.run(go())
        self.assertEqual(run.status, "completed")
        self.assertEqual(scheduler.calls, ["gpu:exclusive"])
        self.assertTrue(tela_yielded)
        self.assertEqual(fake_host.execute.await_count, 1)
        _ctx, declaration, plan = fake_host.execute.await_args.args
        self.assertEqual(declaration, {"type": "video_postprocess", "version": 2})
        self.assertEqual(
            plan,
            {
                "schemaVersion": 2,
                "operation": "video_postprocess",
                "mode": "interpolate",
                "source": "video",
                "trimStartFrames": 2,
                "targetFps": 60,
                "output": {"keepAudio": False},
            },
        )

    def test_config_and_input_validation_rejects_invalid_values(self) -> None:
        from backend.engine.providers.video_interpolate import VideoInterpolateProvider

        fake_host = mock.Mock()
        fake_host.execute = mock.AsyncMock(return_value=({"kind": "media", "items": [{"filename": "out.mp4"}]}, None))
        provider = VideoInterpolateProvider(video_postprocess=fake_host)

        with self.assertRaises(ApiError) as cm:
            asyncio.run(provider.validate_config({"targetFps": 999}))
        self.assertEqual(cm.exception.code, "INVALID_VIDEO_INTERPOLATE_CONFIG")

        with self.assertRaises(ApiError) as cm2:
            asyncio.run(provider.validate_config({"keepAudio": "yes"}))
        self.assertEqual(cm2.exception.code, "INVALID_VIDEO_INTERPOLATE_CONFIG")

        bad_fps = asyncio.run(
            provider.execute(
                ProviderContext(
                    run_id=uuid4(),
                    step_id="interpolate",
                    item_key="item-0",
                    inputs={"target_fps": 0},
                    config={},
                    cancel_event=asyncio.Event(),
                    output_ports=({"key": "interpolated", "type": "video_list"},),
                )
            )
        )
        self.assertEqual(bad_fps.status, "failed")
        self.assertEqual(bad_fps.error_code, "VIDEO_POSTPROC_INPUT_INVALID")

        bad_port = asyncio.run(
            provider.execute(
                ProviderContext(
                    run_id=uuid4(),
                    step_id="interpolate",
                    item_key="item-0",
                    inputs={"target_fps": 60},
                    config={},
                    cancel_event=asyncio.Event(),
                    output_ports=({"key": "upscaled", "type": "video_list"},),
                )
            )
        )
        self.assertEqual(bad_port.status, "failed")
        self.assertEqual(bad_port.error_code, "INVALID_VIDEO_INTERPOLATE_CONFIG")


if __name__ == "__main__":
    unittest.main()
