"""Dedicated GPU-exclusive RIFE video frame interpolation provider (core.video_interpolate)."""
from __future__ import annotations

import math
import subprocess
from typing import Any

from backend.core.errors import ApiError
from backend.engine.contracts import GpuMode, ProviderContext, ProviderOutcome
from backend.engine.tela_serve import TelaServeUnavailable

from .common import _provider_failure, _safe_provider_message
from .video_postproc import VideoPostprocessHost

_INTERPOLATE_DECLARATION: dict[str, Any] = {"type": "video_postprocess", "version": 2}
_DEFAULT_TARGET_FPS = 30
_DEFAULT_TRIM_START_FRAMES = 0
_MAX_TARGET_FPS = 120
_MAX_TRIM_START_FRAMES = 10_000_000


def _coerce_int(value: Any, *, field: str, minimum: int, maximum: int, error_code: str) -> int:
    if isinstance(value, bool):
        raise ApiError(400, error_code, f"{field} 必须是 {minimum}–{maximum} 的整数")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ApiError(400, error_code, f"{field} 必须是 {minimum}–{maximum} 的整数")
        parsed = int(value)
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ApiError(400, error_code, f"{field} 必须是 {minimum}–{maximum} 的整数")
        try:
            num = float(raw)
        except ValueError as exc:
            raise ApiError(400, error_code, f"{field} 必须是 {minimum}–{maximum} 的整数") from exc
        if not math.isfinite(num) or not num.is_integer():
            raise ApiError(400, error_code, f"{field} 必须是 {minimum}–{maximum} 的整数")
        parsed = int(num)
    else:
        raise ApiError(400, error_code, f"{field} 必须是 {minimum}–{maximum} 的整数")
    if not minimum <= parsed <= maximum:
        raise ApiError(400, error_code, f"{field} 必须是 {minimum}–{maximum} 的整数")
    return parsed


def _coerce_bool(value: Any, *, field: str, error_code: str) -> bool:
    if isinstance(value, bool):
        return value
    raise ApiError(400, error_code, f"{field} 必须是布尔值")


class VideoInterpolateProvider:
    """First-class GPU-exclusive RIFE video frame interpolation capability.

    Runs natively under ``gpu_mode = "exclusive"`` (heavy GPU step: acquires the
    fleet-wide GPU step pool, drains shared GPU work, and unconditionally yields
    Tela/ComfyUI VRAM before invoking the host-managed RIFE runner).
    """

    capability_id = "core.video_interpolate"
    gpu_mode: GpuMode = "exclusive"
    external_receipt_required = False

    def __init__(self, *, video_postprocess: VideoPostprocessHost | None = None) -> None:
        self._video_postprocess = video_postprocess

    async def validate_config(self, config: dict[str, Any]) -> None:
        if config.get("targetFps") is not None and config.get("targetFps") != "":
            _coerce_int(
                config.get("targetFps"),
                field="targetFps",
                minimum=1,
                maximum=_MAX_TARGET_FPS,
                error_code="INVALID_VIDEO_INTERPOLATE_CONFIG",
            )
        if config.get("trimStartFrames") is not None and config.get("trimStartFrames") != "":
            _coerce_int(
                config.get("trimStartFrames"),
                field="trimStartFrames",
                minimum=0,
                maximum=_MAX_TRIM_START_FRAMES,
                error_code="INVALID_VIDEO_INTERPOLATE_CONFIG",
            )
        if config.get("keepAudio") is not None:
            _coerce_bool(
                config.get("keepAudio"),
                field="keepAudio",
                error_code="INVALID_VIDEO_INTERPOLATE_CONFIG",
            )

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        ports = {
            str(port.get("key")): str(port.get("type"))
            for port in ctx.output_ports
            if isinstance(port, dict) and port.get("key")
        }
        if ports:
            if ports.get("interpolated") != "video_list":
                return _provider_failure(
                    "INVALID_VIDEO_INTERPOLATE_CONFIG",
                    "core.video_interpolate 需要声明 interpolated（video_list）输出端口",
                )
            if "plan" in ports and ports["plan"] != "json":
                return _provider_failure(
                    "INVALID_VIDEO_INTERPOLATE_CONFIG",
                    "core.video_interpolate 的 plan 输出端口必须是 json 类型",
                )
        if self._video_postprocess is None:
            return _provider_failure("VIDEO_POSTPROC_NOT_CONFIGURED", "视频后处理宿主未装配")

        try:
            raw_fps = ctx.inputs.get("target_fps")
            if raw_fps is None or raw_fps == "":
                raw_fps = ctx.config.get("targetFps", _DEFAULT_TARGET_FPS)
            target_fps = _coerce_int(
                raw_fps,
                field="target_fps",
                minimum=1,
                maximum=_MAX_TARGET_FPS,
                error_code="VIDEO_POSTPROC_INPUT_INVALID",
            )

            raw_trim = ctx.inputs.get("trim_frames")
            if raw_trim is None or raw_trim == "":
                raw_trim = ctx.config.get("trimStartFrames", _DEFAULT_TRIM_START_FRAMES)
            trim_frames = _coerce_int(
                raw_trim,
                field="trim_frames",
                minimum=0,
                maximum=_MAX_TRIM_START_FRAMES,
                error_code="VIDEO_POSTPROC_INPUT_INVALID",
            )

            raw_keep_audio = ctx.inputs.get("keep_audio")
            if raw_keep_audio is None:
                raw_keep_audio = ctx.config.get("keepAudio", True)
            keep_audio = _coerce_bool(
                raw_keep_audio,
                field="keep_audio",
                error_code="VIDEO_POSTPROC_INPUT_INVALID",
            )

            plan: dict[str, Any] = {
                "schemaVersion": 2,
                "operation": "video_postprocess",
                "mode": "interpolate",
                "source": "video",
                "trimStartFrames": trim_frames,
                "targetFps": target_fps,
                "output": {"keepAudio": keep_audio},
            }
            interpolated, _ = await self._video_postprocess.execute(ctx, _INTERPOLATE_DECLARATION, plan)
        except TelaServeUnavailable as err:
            return _provider_failure(err.code, err.message, outcome_unknown=err.outcome_unknown)
        except ApiError as err:
            return _provider_failure(str(err.code), str(err.message))
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as err:
            return _provider_failure("VIDEO_POSTPROC_PROCESS_FAILED", _safe_provider_message(err))

        if interpolated is None:
            return _provider_failure("VIDEO_POSTPROC_OUTPUT_INVALID", "视频补帧未产出有效视频")

        outputs: dict[str, Any] = {"interpolated": interpolated}
        if not ports or "plan" in ports:
            outputs["plan"] = plan
        return ProviderOutcome(status="completed", outputs=outputs)
