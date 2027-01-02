"""Host operation for `core.code` video_postprocess v2: RIFE interpolation, Tela
RelayVSR x2 upscale, double validation, and archiving of both videos.

The sandbox never chooses a program, path, model or URL. It returns a plan from a
closed vocabulary; this module owns every process it starts and reads all
locations from the administrator-owned settings documents.
"""
from __future__ import annotations

import asyncio
import contextlib
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Awaitable, Callable

from backend.core.errors import ApiError
from backend.core.video_postproc import (
    MAX_VIDEO_POSTPROC_INPUT_BYTES,
    MAX_VIDEO_POSTPROC_OUTPUT_BYTES,
    RELAY_VSR_SELECTOR,
    VIDEO_POSTPROC_DECLARATION_TYPE,
    VIDEO_POSTPROC_DEFAULT_SHORT_SIDE,
    VIDEO_POSTPROC_SETTING_KEY,
    VersionProber,
    inspect_video_postproc,
    project_video_postproc_settings,
    relay_vsr_weights,
    upscaler_spec,
)
from backend.engine.tela_serve import TelaServeUnavailable
from backend.engine.contracts import ProviderContext
from backend.engine.archived_media import media_collection

MAX_RUNNER_REQUEST_BYTES = 16 * 1024
MAX_RUNNER_STDOUT_BYTES = 256 * 1024
MAX_STDERR_BYTES = 16 * 1024
INTERPOLATED_NAME = "interpolated.mp4"
UPSCALED_NAME = "upscaled.mp4"
RELAY_VSR_CHUNK_THRESHOLD_SECONDS = 45.0
RELAY_VSR_CHUNK_SECONDS = 30.0
# GPU-intensive computation guardrails for RelayVSR x2 upscaling.
DEFAULT_UPSCALE_MAX_SOURCE_PIXELS = 2_100_000   # ~1080p (1920x1080 = 2,073,600)
DEFAULT_UPSCALE_MAX_TARGET_PIXELS = 8_300_000   # ~4K (3840x2160 = 8,294,400)
DEFAULT_UPSCALE_MAX_DURATION_SECONDS = 180.0    # 3 minutes
DEFAULT_UPSCALE_MAX_FRAMES = 5400               # 180s @ 30fps / 90s @ 60fps
_STANDARD_DELIVERY_SIZES: frozenset[tuple[int, int]] = frozenset(
    {
        (1920, 1080), (1080, 1920),
        (2560, 1440), (1440, 2560),
        (3840, 2160), (2160, 3840),
        (1440, 1080), (1080, 1440),
        (1620, 1080), (1080, 1620),
        (1080, 1080),
    }
)
_STANDARD_GRID_ASPECT_TOLERANCE = 0.04
_TELA_KEY = "tela"
_PLAN_MODES = frozenset({"both", "interpolate", "upscale"})
_PLAN_FIELDS = frozenset({"schemaVersion", "operation", "source", "mode", "trimStartFrames", "targetFps", "output"})
_OUTPUT_FIELDS = frozenset({"width", "height", "keepAudio"})
_RIFE_SETTING_FIELDS: tuple[str, ...] = ("pythonPath", "runnerPath", "rifeRoot", "rifeModelPath", "ffprobePath")
_RIFE_CHECK_CODES = frozenset(
    {
        "VIDEO_POSTPROC_PYTHON_MISSING",
        "VIDEO_POSTPROC_RUNNER_MISSING",
        "VIDEO_POSTPROC_FFPROBE_MISSING",
        "VIDEO_POSTPROC_RIFE_MISSING",
    }
)
_UPSCALE_CHECK_CODES = frozenset(
    {
        "VIDEO_POSTPROC_FFPROBE_MISSING",
        "VIDEO_POSTPROC_RELAYVSR_MODELS_MISSING",
        "VIDEO_POSTPROC_TELA_EXECUTABLE_MISSING",
        "VIDEO_POSTPROC_RELAYVSR_DIT_MISSING",
        "VIDEO_POSTPROC_RELAYVSR_VAE_MISSING",
        "VIDEO_POSTPROC_TELA_VERSION_CHECK_FAILED",
        "VIDEO_POSTPROC_TELA_VERSION_UNSUPPORTED",
    }
)
# The sandbox owes `plan`; `interpolated`/`upscaled` are filled by the host.
REQUIRED_OUTPUT_PORTS: tuple[tuple[str, str], ...] = (
    ("plan", "json"),
    ("interpolated", "video_list"),
    ("upscaled", "video_list"),
)
HOST_FILLED_PORTS = frozenset({"interpolated", "upscaled"})
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_.-]")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

# The runner needs the CUDA runtime discovery variables; the Node implementation
# added exactly these four on top of the base Windows/Python environment.
_RIFE_ENV_ALLOW = frozenset(
    {
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
        "USERPROFILE", "HOME", "LANG", "LC_ALL", "CUDA_VISIBLE_DEVICES",
        "CUDA_PATH", "CUDA_HOME", "NVIDIA_VISIBLE_DEVICES", "LD_LIBRARY_PATH",
    }
)


def parse_video_postproc_declaration(value: Any) -> dict[str, Any] | None:
    """Accept the closed `{type:'video_postprocess', version:1|2}` declaration.

    v1 stays parseable so already-published snapshots fail with the documented
    blocker instead of silently becoming valid.
    """
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"type", "version"}:
        raise ApiError(
            400,
            "INVALID_CODE_CONFIG",
            "video_postprocess 声明必须是 {type:'video_postprocess',version:2}（旧 version:1 仅保留兼容）",
        )
    if value.get("type") != VIDEO_POSTPROC_DECLARATION_TYPE:
        raise ApiError(
            400,
            "INVALID_CODE_CONFIG",
            "video_postprocess 声明必须是 {type:'video_postprocess',version:2}（旧 version:1 仅保留兼容）",
        )
    version = value.get("version")
    if isinstance(version, bool) or version not in (1, 2):
        raise ApiError(
            400,
            "INVALID_CODE_CONFIG",
            "video_postprocess 声明必须是 {type:'video_postprocess',version:2}（旧 version:1 仅保留兼容）",
        )
    return {"type": VIDEO_POSTPROC_DECLARATION_TYPE, "version": int(version)}


def _plan_integer(value: Any, field: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ApiError(
            400,
            "INVALID_CODE_OUTPUT",
            f"video_postprocess 处理计划无效：{field} 必须是 {minimum}–{maximum} 的整数",
        )
    return int(value)


def parse_video_postproc_plan(value: Any) -> dict[str, Any]:
    """Validate the sandbox-returned plan against a closed, path-free vocabulary."""
    if not isinstance(value, dict):
        raise ApiError(400, "INVALID_CODE_OUTPUT", "video_postprocess 处理计划无效：plan 必须是 JSON 对象")
    extra = sorted(set(value) - _PLAN_FIELDS)
    if extra:
        raise ApiError(
            400,
            "INVALID_CODE_OUTPUT",
            "video_postprocess 处理计划无效：不允许的字段 " + "、".join(extra),
        )
    schema_version = value.get("schemaVersion")
    if isinstance(schema_version, bool) or schema_version not in (1, 2):
        raise ApiError(400, "INVALID_CODE_OUTPUT", "video_postprocess 处理计划无效：schemaVersion 必须是 1 或 2")
    if value.get("operation") != VIDEO_POSTPROC_DECLARATION_TYPE:
        raise ApiError(400, "INVALID_CODE_OUTPUT", "video_postprocess 处理计划无效：operation 必须是 video_postprocess")
    if value.get("source") != "video":
        raise ApiError(400, "INVALID_CODE_OUTPUT", "video_postprocess 处理计划无效：source 必须是 video")
    mode = value.get("mode", "both")
    if not isinstance(mode, str) or mode not in _PLAN_MODES:
        raise ApiError(
            400,
            "INVALID_CODE_OUTPUT",
            "video_postprocess 处理计划无效：mode 必须是 both、interpolate 或 upscale",
        )
    trim_start_frames = _plan_integer(value.get("trimStartFrames", 0), "trimStartFrames", 0, 10_000_000)
    if mode == "upscale":
        if trim_start_frames > 0:
            raise ApiError(400, "INVALID_CODE_OUTPUT", "video_postprocess 处理计划无效：upscale 模式不支持 trimStartFrames")
        if value.get("targetFps") is not None:
            raise ApiError(400, "INVALID_CODE_OUTPUT", "video_postprocess 处理计划无效：upscale 模式不支持 targetFps")
        target_fps: int | None = None
    else:
        target_fps = _plan_integer(value.get("targetFps"), "targetFps", 1, 120)
    output = value.get("output")
    parsed_output: dict[str, Any] | None = None
    if output is not None:
        if not isinstance(output, dict) or not set(output) <= _OUTPUT_FIELDS:
            raise ApiError(400, "INVALID_CODE_OUTPUT", "video_postprocess 处理计划无效：output 只能包含 width/height/keepAudio")
        has_width = output.get("width") is not None
        has_height = output.get("height") is not None
        if has_width != has_height:
            raise ApiError(
                400,
                "INVALID_CODE_OUTPUT",
                "video_postprocess 处理计划无效：output.width 与 output.height 必须同时提供或同时省略",
            )
        if has_width:
            if mode == "interpolate":
                raise ApiError(
                    400,
                    "INVALID_CODE_OUTPUT",
                    "video_postprocess 处理计划无效：interpolate 模式不支持指定 output.width/height",
                )
            width = _plan_integer(output.get("width"), "output.width", 64, 7680)
            height = _plan_integer(output.get("height"), "output.height", 64, 7680)
            if width % 2 or height % 2:
                raise ApiError(400, "INVALID_CODE_OUTPUT", "video_postprocess 处理计划无效：output 宽高必须是偶数")
        keep_audio = output.get("keepAudio", True)
        if not isinstance(keep_audio, bool):
            raise ApiError(400, "INVALID_CODE_OUTPUT", "video_postprocess 处理计划无效：output.keepAudio 必须是布尔值")
        if has_width:
            parsed_output = {"width": width, "height": height, "keepAudio": keep_audio}
        else:
            parsed_output = {"keepAudio": keep_audio}
    return {
        "schemaVersion": int(schema_version),
        "mode": mode,
        "trimStartFrames": trim_start_frames,
        "targetFps": target_fps,
        "output": parsed_output,
    }

def _positive_dimension(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", name + " 必须是正整数")
    return int(value)


def _even_dimension(value: Any, name: str) -> int:
    resolved = _positive_dimension(value, name)
    if resolved % 2:
        raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", name + " 必须是偶数")
    return resolved


def relay_vsr_target_dimensions(source_width: int, source_height: int, short_side: int) -> dict[str, int]:
    """RelayVSR geometry: the requested value is the short edge, the long edge is
    truncated by integer resize and rounded down to an even codec dimension."""
    width = _positive_dimension(source_width, "源视频宽度")
    height = _positive_dimension(source_height, "源视频高度")
    short = _positive_dimension(short_side, "目标短边")
    if short % 2:
        raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "目标短边必须是偶数")
    source_short = min(width, height)
    source_long = max(width, height)
    scaled_long = (short * source_long) // source_short
    even_long = scaled_long - (scaled_long % 2)
    if even_long < 2:
        raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "目标长边计算结果无效")
    if short < 64 or even_long < 64 or short > 7680 or even_long > 7680:
        raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "目标宽高必须在 64–7680 范围内")
    if width <= height:
        return {"width": short, "height": even_long}
    return {"width": even_long, "height": short}


def resolve_video_postproc_target(
    source_width: int, source_height: int, requested: dict[str, Any] | None
) -> dict[str, int]:
    """Default to a 1080 short side; an explicit size must keep the source aspect ratio."""
    source_short = min(_positive_dimension(source_width, "源视频宽度"), _positive_dimension(source_height, "源视频高度"))
    if requested is None or (requested.get("width") is None and requested.get("height") is None):
        target_short = max(VIDEO_POSTPROC_DEFAULT_SHORT_SIDE, source_short + (source_short % 2))
        return relay_vsr_target_dimensions(source_width, source_height, target_short)
    width = _even_dimension(requested.get("width"), "目标宽度")
    height = _even_dimension(requested.get("height"), "目标高度")
    if width < 64 or height < 64 or width > 7680 or height > 7680:
        raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "目标宽高必须在 64–7680 范围内")
    target_short = min(width, height)
    if target_short < source_short:
        raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "RelayVSR 目标短边不能小于源视频短边")
    expected = relay_vsr_target_dimensions(source_width, source_height, target_short)
    if expected["width"] != width or expected["height"] != height:
        same_orientation = (
            (width == height and source_width == source_height)
            or (width > height and source_width > source_height)
            or (width < height and source_width < source_height)
        )
        source_ratio = source_width / source_height
        target_ratio = width / height
        ratio_delta = abs(target_ratio - source_ratio) / source_ratio
        if (width, height) in _STANDARD_DELIVERY_SIZES and same_orientation and ratio_delta <= _STANDARD_GRID_ASPECT_TOLERANCE:
            return {"width": width, "height": height}
        raise ApiError(
            400,
            "VIDEO_POSTPROC_INPUT_INVALID",
            f"目标宽高必须保持源视频宽高比；期望 {expected['width']}×{expected['height']}",
        )
    return expected


def enforce_upscale_gpu_limits(
    source_probe: dict[str, Any],
    target: dict[str, int],
    *,
    limits: dict[str, Any] | None = None,
) -> None:
    """Enforce GPU-intensive computation guardrails before invoking RelayVSR x2."""
    cfg = limits if isinstance(limits, dict) else {}
    max_source_pixels = int(cfg.get("maxSourcePixels") or DEFAULT_UPSCALE_MAX_SOURCE_PIXELS)
    max_target_pixels = int(cfg.get("maxTargetPixels") or DEFAULT_UPSCALE_MAX_TARGET_PIXELS)
    max_duration_seconds = float(cfg.get("maxDurationSeconds") or DEFAULT_UPSCALE_MAX_DURATION_SECONDS)
    max_frames = int(cfg.get("maxFrames") or DEFAULT_UPSCALE_MAX_FRAMES)

    src_w, src_h = int(source_probe["width"]), int(source_probe["height"])
    src_pixels = src_w * src_h
    if src_pixels > max_source_pixels:
        raise ApiError(
            400,
            "GPU_COMPUTE_LIMIT_EXCEEDED",
            f"源视频分辨率 {src_w}×{src_h}（{src_pixels / 1_000_000:.2f} MP）超过 GPU 密集超分上限（{max_source_pixels / 1_000_000:.2f} MP），为防止显存溢出已拒绝执行",
        )

    tgt_w, tgt_h = int(target["width"]), int(target["height"])
    tgt_pixels = tgt_w * tgt_h
    if tgt_pixels > max_target_pixels:
        raise ApiError(
            400,
            "GPU_COMPUTE_LIMIT_EXCEEDED",
            f"目标超分分辨率 {tgt_w}×{tgt_h}（{tgt_pixels / 1_000_000:.2f} MP）超过 GPU 密集超分上限（{max_target_pixels / 1_000_000:.2f} MP），为防止显存溢出已拒绝执行",
        )

    duration = float(source_probe["durationSeconds"])
    if duration > max_duration_seconds:
        raise ApiError(
            400,
            "GPU_COMPUTE_LIMIT_EXCEEDED",
            f"源视频时长 {duration:.1f}s 超过 GPU 密集超分上限（{max_duration_seconds:.0f}s），请先分段后再超分",
        )

    frame_count = int(source_probe["frameCount"])
    if frame_count > max_frames:
        raise ApiError(
            400,
            "GPU_COMPUTE_LIMIT_EXCEEDED",
            f"源视频总帧数 {frame_count} 超过 GPU 密集超分上限（{max_frames} 帧），请先分段或降低帧率后再超分",
        )


def _parse_rate(value: Any) -> float:
    if not isinstance(value, str):
        return 0.0
    numerator, _, denominator = value.partition("/")
    try:
        top = float(numerator)
        bottom = float(denominator) if denominator else 1.0
    except ValueError:
        return 0.0
    if bottom:
        return top / bottom
    try:
        return float(value)
    except ValueError:
        return 0.0


def parse_video_probe_json(payload: Any) -> dict[str, Any]:
    """Normalize one ffprobe JSON payload into the fields the validation needs."""
    streams = payload.get("streams") if isinstance(payload, dict) else None
    if not isinstance(streams, list):
        raise ApiError(502, "VIDEO_POSTPROC_PROBE_FAILED", "ffprobe 返回了无法解析的 JSON")
    streams = [stream for stream in streams if isinstance(stream, dict)]
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    if video is None:
        raise ApiError(422, "VIDEO_POSTPROC_PROBE_FAILED", "视频没有视频流")
    fps = _parse_rate(video.get("avg_frame_rate"))
    try:
        duration = float(video.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    try:
        raw_frames = int(video.get("nb_frames") or 0)
    except (TypeError, ValueError):
        raw_frames = 0
    frames = raw_frames if raw_frames > 0 else (round(duration * fps) if duration > 0 and fps > 0 else 0)
    try:
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
    except (TypeError, ValueError):
        width = height = 0
    if width <= 0 or height <= 0 or fps <= 0 or frames <= 0:
        raise ApiError(422, "VIDEO_POSTPROC_PROBE_FAILED", "视频流缺少宽高、帧率或帧数")
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    audio_duration = 0.0
    if audio is not None:
        try:
            audio_duration = float(audio.get("duration") or 0)
        except (TypeError, ValueError):
            audio_duration = 0.0
    return {
        "width": width,
        "height": height,
        "fps": fps,
        "frameCount": frames,
        "durationSeconds": duration if duration > 0 else frames / fps,
        "hasAudio": audio is not None,
        "audioDurationSeconds": audio_duration if audio_duration > 0 else None,
    }


def _rife_env() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key.upper() in _RIFE_ENV_ALLOW}
    # Force one UTF-8 spelling; inherited legacy encodings break Chinese JSON on Windows.
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


async def _run_process_sync_fallback(
    args: list[str],
    *,
    cwd: Path,
    timeout_seconds: float,
    cancel_event: asyncio.Event | None = None,
    stdin_bytes: bytes | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, bytes, bytes]:
    """Thread-backed Popen fallback for Windows SelectorEventLoop where asyncio subprocesses are unsupported."""
    proc = subprocess.Popen(
        args,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_CREATE_NO_WINDOW,
    )
    communicate = asyncio.ensure_future(asyncio.to_thread(proc.communicate, stdin_bytes))
    cancelled = asyncio.ensure_future(cancel_event.wait()) if cancel_event is not None else None
    waiters = {communicate, cancelled} - {None}
    try:
        done, _pending = await asyncio.wait(
            waiters,
            timeout=max(0.001, float(timeout_seconds)),
            return_when=asyncio.FIRST_COMPLETED,
        )
        if communicate not in done:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()
            if cancelled is not None and cancelled in done:
                raise ApiError(409, "RUN_CANCELLED", "视频后处理已取消")
            raise ApiError(504, "VIDEO_POSTPROC_PROCESS_TIMEOUT", "视频后处理执行超时")
        stdout, stderr = communicate.result()
        return proc.returncode or 0, stdout or b"", (stderr or b"")[-MAX_STDERR_BYTES:]
    finally:
        for task in waiters:
            if not task.done():
                task.cancel()
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()
        await asyncio.gather(*waiters, return_exceptions=True)


async def run_process(
    args: list[str],
    *,
    cwd: Path,
    timeout_seconds: float,
    cancel_event: asyncio.Event | None = None,
    stdin_bytes: bytes | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, bytes, bytes]:
    """Run one child process with a timeout and a cancellation branch, never leaking it."""
    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            cwd=str(cwd),
            env=env,
            stdin=asyncio.subprocess.PIPE if stdin_bytes is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=_CREATE_NO_WINDOW,
        )
    except NotImplementedError:
        return await _run_process_sync_fallback(
            args,
            cwd=cwd,
            timeout_seconds=timeout_seconds,
            cancel_event=cancel_event,
            stdin_bytes=stdin_bytes,
            env=env,
        )
    communicate = asyncio.ensure_future(process.communicate(stdin_bytes))
    cancelled = asyncio.ensure_future(cancel_event.wait()) if cancel_event is not None else None
    waiters = {communicate, cancelled} - {None}
    try:
        done, _pending = await asyncio.wait(waiters, timeout=max(0.001, float(timeout_seconds)), return_when=asyncio.FIRST_COMPLETED)
        if communicate not in done:
            if cancelled is not None and cancelled in done:
                raise ApiError(409, "RUN_CANCELLED", "视频后处理已取消")
            raise ApiError(504, "VIDEO_POSTPROC_PROCESS_TIMEOUT", "视频后处理执行超时")
        stdout, stderr = communicate.result()
        return process.returncode or 0, stdout or b"", (stderr or b"")[-MAX_STDERR_BYTES:]
    finally:
        for task in waiters:
            if not task.done():
                task.cancel()
        await asyncio.gather(*waiters, return_exceptions=True)
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                process.kill()
            with contextlib.suppress(Exception):
                await process.wait()


def _safe_name(value: str) -> str:
    return _SAFE_NAME_RE.sub("_", value)[:80] or "step"


def _inside(root: Path, candidate: Path) -> bool:
    try:
        return candidate.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


def _video_media_value(filename: str, run_id: Any) -> dict[str, Any]:
    return media_collection("video", [filename], run_id)


def _is_mp4(payload: bytes) -> bool:
    return len(payload) >= 12 and payload[4:8] == b"ftyp"


class VideoPostprocessHost:
    """Owns the RIFE runner, the Tela serve RelayVSR pass, the resize pass and the archive."""

    def __init__(
        self,
        *,
        settings_repo: Any | None = None,
        artifacts_root: Path | None = None,
        version_prober: VersionProber | None = None,
        serve_manager: Any | None = None,
    ) -> None:
        self._settings = settings_repo
        self._artifacts_root = artifacts_root
        self._version_prober = version_prober
        self._serve_manager = serve_manager

    async def _load_settings(self) -> tuple[dict[str, Any], dict[str, Any]]:
        if self._settings is None:
            raise ApiError(503, "VIDEO_POSTPROC_NOT_CONFIGURED", "视频后处理设置仓库未装配")
        row = await self._settings.get(VIDEO_POSTPROC_SETTING_KEY)
        saved = row.value if row is not None and isinstance(row.value, dict) else {}
        revision = row.revision if row is not None else 0
        tela_row = await self._settings.get(_TELA_KEY)
        tela_value = tela_row.value if tela_row is not None and isinstance(tela_row.value, dict) else {}
        tela = {
            "enabled": bool(tela_value.get("enabled", False)),
            "executablePath": str(tela_value.get("executablePath") or ""),
            "modelsPath": str(tela_value.get("modelsPath") or ""),
            "device": int(tela_value.get("device") or 0),
            "serveEnabled": bool(tela_value.get("serveEnabled", True)),
            "serveIdleFreeSeconds": tela_value.get("serveIdleFreeSeconds", 1800),
            # 超分走 serve 时需要基础视频 checkpoint 才能起 serve（超分权重本身不能当 checkpoint）。
            "checkpoints": dict(tela_value.get("checkpoints") or {}),
        }
        return project_video_postproc_settings(saved, revision, tela), tela

    def _resolve_source(self, ctx: ProviderContext, run_dir: Path) -> Path:
        """Accept exactly one archived video of this run; nothing else is readable."""
        value = ctx.inputs.get("video")
        if isinstance(value, list):
            items = value
        elif isinstance(value, dict) and isinstance(value.get("items"), list):
            items = value.get("items")
        else:
            items = []
        if len(items) != 1:
            raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "视频后处理输入必须是单个归档视频")
        item = items[0]
        candidate: Path | None = None
        if isinstance(item, dict):
            item_kind = str(item.get("kind") or item.get("mediaKind") or "video")
            if item_kind != "video":
                raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "视频后处理输入必须是视频")
            locator = item.get("locator") if isinstance(item.get("locator"), dict) else {}
            locator_type = locator.get("type")
            if locator_type == "url" and isinstance(locator.get("value"), str):
                match = re.fullmatch(r"/api/(?:v1(?:/self)?|workflows)/runs/([^/]+)/media/([A-Za-z0-9_.%-]+)", locator["value"])
                if match is None or match.group(1) != str(ctx.run_id):
                    raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "视频后处理只接受本次运行归档的视频")
                candidate = run_dir / "outputs" / "media" / match.group(2)
            elif isinstance(locator.get("value"), str):
                candidate = Path(locator["value"])
            elif isinstance(item.get("path"), str):
                candidate = Path(item["path"])
        if candidate is None:
            raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "视频后处理只接受本次运行归档的视频")
        if not candidate.is_absolute():
            raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "视频后处理输入必须是绝对路径")
        if candidate.is_symlink():
            raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "视频后处理输入不是可读归档文件")
        allowed_roots = ((run_dir / "inputs" / "files"), (run_dir / "outputs" / "media"))
        if not any(_inside(root, candidate) for root in allowed_roots):
            raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "视频后处理输入越出授权归档目录")
        if not candidate.is_file():
            raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "视频后处理输入不是可读归档文件")
        size = candidate.stat().st_size
        if size <= 0 or size > MAX_VIDEO_POSTPROC_INPUT_BYTES:
            raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "视频后处理输入为空或超过 4 GB 上限")
        return candidate

    async def _probe(self, ffprobe: str, path: Path, *, timeout_seconds: float, cancel_event: asyncio.Event | None) -> dict[str, Any]:
        code, stdout, stderr = await run_process(
            [
                ffprobe,
                "-v", "error",
                "-protocol_whitelist", "file",
                "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpegts,mpeg,flv",
                "-show_entries", "stream=index,codec_type,codec_name,width,height,avg_frame_rate,nb_frames,duration",
                "-of", "json",
                str(path),
            ],
            cwd=path.parent,
            timeout_seconds=timeout_seconds,
            cancel_event=cancel_event,
        )
        if code != 0:
            raise ApiError(502, "VIDEO_POSTPROC_PROBE_FAILED", "ffprobe 无法读取视频：" + stderr.decode("utf-8", "replace")[-500:])
        try:
            payload = json.loads(stdout.decode("utf-8", "replace"))
        except json.JSONDecodeError as exc:
            raise ApiError(502, "VIDEO_POSTPROC_PROBE_FAILED", "ffprobe 返回了无法解析的 JSON") from exc
        return parse_video_probe_json(payload)

    async def _run_rife(
        self,
        settings: dict[str, Any],
        payload: dict[str, Any],
        *,
        work_directory: Path,
        timeout_seconds: float,
        cancel_event: asyncio.Event | None,
    ) -> None:
        request = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(request) > MAX_RUNNER_REQUEST_BYTES:
            raise ApiError(400, "VIDEO_POSTPROC_INVALID_REQUEST", "视频后处理 runner 请求超过 16 KiB")
        try:
            code, stdout, stderr = await run_process(
                [str(settings["pythonPath"]), str(settings["runnerPath"])],
                cwd=work_directory,
                timeout_seconds=timeout_seconds,
                cancel_event=cancel_event,
                stdin_bytes=request,
                env=_rife_env(),
            )
        except OSError as exc:
            raise ApiError(503, "VIDEO_POSTPROC_PROCESS_FAILED", "无法启动视频后处理 runner") from exc
        if code != 0:
            raise ApiError(
                502,
                "VIDEO_POSTPROC_PROCESS_FAILED",
                f"视频后处理 runner 失败（退出码 {code}）：{stderr.decode('utf-8', 'replace')[-500:]}",
            )
        if len(stdout) > MAX_RUNNER_STDOUT_BYTES:
            raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "视频后处理 runner 回执过大")
        try:
            receipt = json.loads(stdout.decode("utf-8", "replace"))
        except json.JSONDecodeError as exc:
            raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "视频后处理 runner 未返回可识别的 JSON") from exc
        if not isinstance(receipt, dict) or receipt.get("ok") is not True or receipt.get("interpolated") != INTERPOLATED_NAME:
            raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "视频后处理 RIFE runner 回执无效")

    def _ffmpeg_for(self, ffprobe: str) -> str:
        probe = Path(ffprobe)
        for name in ("ffmpeg.exe", "ffmpeg"):
            candidate = probe.with_name(name)
            if candidate.is_file():
                return str(candidate)
        raise ApiError(409, "VIDEO_POSTPROC_NOT_CONFIGURED", "ffprobe 同目录缺少 ffmpeg")
    async def _upscale_chunked(
        self,
        *,
        ffmpeg: str,
        upscaler_name: str,
        interpolated: Path,
        raw: Path,
        has_audio: bool,
        timeout_seconds: float,
        cancel_event: asyncio.Event | None,
        idle_seconds: int,
        upscale_interval: int | None = None,
        upscale_detail: float | None = None,
    ) -> None:
        chunk_dir = interpolated.parent / "relayvsr-chunks"
        chunk_dir.mkdir(parents=True, exist_ok=True)
        pattern = chunk_dir / "chunk_%04d.mp4"
        split_cmd = [
            ffmpeg, "-nostdin", "-v", "error", "-i", str(interpolated),
            "-an", "-f", "segment", "-segment_time", str(int(RELAY_VSR_CHUNK_SECONDS)),
            "-reset_timestamps", "1", "-c:v", "libx264", "-crf", "14", "-preset", "fast",
            str(pattern),
        ]
        code, _stdout, stderr = await run_process(
            split_cmd, cwd=chunk_dir, timeout_seconds=timeout_seconds, cancel_event=cancel_event,
        )
        if code != 0:
            raise ApiError(
                502,
                "VIDEO_POSTPROC_PROCESS_FAILED",
                f"RelayVSR 长视频分段切分失败（退出码 {code}）：{stderr.decode('utf-8', 'replace')[-400:]}",
            )
        chunks = sorted(chunk_dir.glob("chunk_*.mp4"))
        if not chunks:
            raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "RelayVSR 长视频分段切分未生成切片")

        upscaled_chunks: list[Path] = []
        for idx, chunk_path in enumerate(chunks):
            data = await self._serve_manager.render_video(
                fields={"upscaler": upscaler_spec(upscaler_name, upscale_interval, upscale_detail)},
                upload_field="ref",
                upload_path=str(chunk_path),
                timeout_seconds=timeout_seconds,
                cancel_event=cancel_event,
                idle_seconds=idle_seconds,
                max_video_bytes=MAX_VIDEO_POSTPROC_OUTPUT_BYTES,
            )
            if not _is_mp4(data):
                raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", f"Tela serve 第 {idx + 1} 段超分未返回 MP4")
            up_path = chunk_dir / f"up_{idx:04d}.mp4"
            up_path.write_bytes(data)
            upscaled_chunks.append(up_path)

        concat_list = chunk_dir / "concat.txt"
        concat_lines = [f"file '{p.as_posix()}'" for p in upscaled_chunks]
        concat_list.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")

        merge_cmd = [
            ffmpeg, "-nostdin", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(concat_list),
        ]
        if has_audio:
            merge_cmd.extend(["-i", str(interpolated), "-map", "0:v:0", "-map", "1:a:0?", "-c:v", "copy", "-c:a", "copy", "-shortest"])
        else:
            merge_cmd.extend(["-map", "0:v:0", "-c:v", "copy", "-an"])
        merge_cmd.append(str(raw))
        m_code, _m_out, m_err = await run_process(
            merge_cmd, cwd=chunk_dir, timeout_seconds=timeout_seconds, cancel_event=cancel_event,
        )
        if m_code != 0 or not raw.is_file():
            raise ApiError(
                502,
                "VIDEO_POSTPROC_PROCESS_FAILED",
                f"RelayVSR 长视频超分无损拼接失败（退出码 {m_code}）：{m_err.decode('utf-8', 'replace')[-400:]}",
            )

    async def _upscale(
        self,
        *,
        tela: dict[str, Any],
        interpolated: Path,
        raw: Path,
        timeout_seconds: float,
        cancel_event: asyncio.Event | None,
        ffmpeg: str | None = None,
        duration_seconds: float | None = None,
        has_audio: bool = False,
        upscale_interval: int | None = None,
        upscale_detail: float | None = None,
    ) -> None:
        models_path = str(tela.get("modelsPath") or "")
        executable = str(tela.get("executablePath") or "")
        if not tela.get("serveEnabled", True):
            raise ApiError(409, "VIDEO_POSTPROC_NOT_CONFIGURED", "Tela serve 已关闭，超分仅支持 serve")
        if self._serve_manager is None:
            raise ApiError(503, "VIDEO_POSTPROC_NOT_CONFIGURED", "Tela serve 管理器未装配")
        upscaler, _vae = relay_vsr_weights(models_path)
        if upscaler is None:
            raise ApiError(409, "VIDEO_POSTPROC_NOT_CONFIGURED", "RelayVSR x2 权重缺失")
        base_checkpoint = (tela.get("checkpoints") or {}).get("ref2va") or (tela.get("checkpoints") or {}).get("fl2va")
        if not base_checkpoint:
            raise ApiError(409, "VIDEO_POSTPROC_NOT_CONFIGURED", "Tela 尚未配置用于超分的基础视频权重")
        await self._serve_manager.ensure_started(
            executable=executable, models=models_path,
            checkpoint=str(Path(models_path) / "diffusion_models" / base_checkpoint),
            startup_options={"device": int(tela.get("device") or 0), "vram-budget": "auto", "lora": "none"},
            cancel_event=cancel_event,
        )
        idle_seconds = int(tela.get("serveIdleFreeSeconds") if tela.get("serveIdleFreeSeconds") is not None else 1800)
        if ffmpeg and duration_seconds is not None and duration_seconds > RELAY_VSR_CHUNK_THRESHOLD_SECONDS:
            await self._upscale_chunked(
                ffmpeg=ffmpeg,
                upscaler_name=upscaler.name,
                interpolated=interpolated,
                raw=raw,
                has_audio=has_audio,
                timeout_seconds=timeout_seconds,
                cancel_event=cancel_event,
                idle_seconds=idle_seconds,
                upscale_interval=upscale_interval,
                upscale_detail=upscale_detail,
            )
            return
        data = await self._serve_manager.render_video(
            fields={"upscaler": upscaler_spec(upscaler.name, upscale_interval, upscale_detail)},
            upload_field="ref", upload_path=str(interpolated),
            timeout_seconds=timeout_seconds, cancel_event=cancel_event,
            idle_seconds=idle_seconds,
            max_video_bytes=MAX_VIDEO_POSTPROC_OUTPUT_BYTES,
        )
        if not _is_mp4(data):
            raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "Tela serve 超分未返回 MP4")
        raw.write_bytes(data)
    async def _resize(
        self,
        *,
        ffmpeg: str,
        source: Path,
        destination: Path,
        width: int,
        height: int,
        has_audio: bool,
        timeout_seconds: float,
        cancel_event: asyncio.Event | None,
    ) -> None:
        args = [
            ffmpeg, "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-f", "mov", "-i", str(source),
            "-map", "0:v:0", *(["-map", "0:a:0?"] if has_audio else ["-an"]),
            "-vf", f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={width}:{height},setsar=1",
            "-c:v", "libx264", "-crf", "14", "-preset", "fast",
        ]
        if has_audio:
            args.extend(["-c:a", "copy"])
        code, _stdout, stderr = await run_process(
            [*args, str(destination)],
            cwd=destination.parent,
            timeout_seconds=timeout_seconds,
            cancel_event=cancel_event,
        )
        if code != 0:
            raise ApiError(
                502,
                "VIDEO_POSTPROC_PROCESS_FAILED",
                f"ffmpeg 缩放失败（退出码 {code}）：{stderr.decode('utf-8', 'replace')[-500:]}",
            )

    async def _strip_audio(
        self,
        *,
        ffmpeg: str,
        source: Path,
        destination: Path,
        timeout_seconds: float,
        cancel_event: asyncio.Event | None,
    ) -> None:
        args = [
            ffmpeg, "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-f", "mov", "-i", str(source),
            "-map", "0:v:0", "-an", "-c:v", "copy", str(destination),
        ]
        code, _stdout, stderr = await run_process(
            args,
            cwd=destination.parent,
            timeout_seconds=timeout_seconds,
            cancel_event=cancel_event,
        )
        if code != 0:
            raise ApiError(
                502,
                "VIDEO_POSTPROC_PROCESS_FAILED",
                f"ffmpeg 剥离音轨失败（退出码 {code}）：{stderr.decode('utf-8', 'replace')[-500:]}",
            )

    def _assert_output_file(self, path: Path, work_directory: Path) -> None:
        if path.is_symlink() or not path.is_file():
            raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "视频后处理输出不存在或大小越界")
        size = path.stat().st_size
        if size <= 0 or size > MAX_VIDEO_POSTPROC_OUTPUT_BYTES:
            raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "视频后处理输出不存在或大小越界")
        if not _inside(work_directory, path):
            raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "视频后处理输出越出工作目录")
        with path.open("rb") as handle:
            if not _is_mp4(handle.read(12)):
                raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "视频后处理输出不是有效的 MP4")

    async def _validate_output(
        self,
        *,
        ffprobe: str,
        path: Path,
        work_directory: Path,
        width: int,
        height: int,
        fps: float,
        expected_frames: int,
        expected_duration: float,
        source_has_audio: bool,
        keep_audio: bool,
        timeout_seconds: float,
        cancel_event: asyncio.Event | None,
        max_frame_delta: int = 1,
    ) -> None:
        self._assert_output_file(path, work_directory)
        probe = await self._probe(ffprobe, path, timeout_seconds=timeout_seconds, cancel_event=cancel_event)
        if probe["width"] != width or probe["height"] != height:
            raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "视频后处理输出宽高不符")
        if abs(probe["fps"] - fps) > 0.05:
            raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "视频后处理输出帧率不符")
        if abs(probe["frameCount"] - expected_frames) > max_frame_delta:
            raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "视频后处理输出帧数不符")
        if abs(probe["durationSeconds"] - expected_duration) > max(0.15 if max_frame_delta > 1 else 0.1, (max_frame_delta + 1) / fps):
            raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "视频后处理输出时长不符")
        if keep_audio and source_has_audio and not probe["hasAudio"]:
            raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "视频后处理输出缺少原音轨")
        if not keep_audio and probe["hasAudio"]:
            raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "视频后处理被要求移除音轨但输出仍有音轨")
        audio_duration = probe.get("audioDurationSeconds")
        if keep_audio and source_has_audio and audio_duration is not None:
            if abs(audio_duration - expected_duration) > max(0.25, 2 / fps):
                raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "视频后处理输出音轨时长不符")

    @staticmethod
    def _assert_stage_ready(
        mode: str,
        settings: dict[str, Any],
        tela: dict[str, Any],
        readiness: dict[str, Any],
    ) -> None:
        if mode == "both":
            if not settings["configured"]:
                raise ApiError(409, "VIDEO_POSTPROC_NOT_CONFIGURED", "视频后处理尚未配置")
            blocker = next((check for check in readiness["checks"] if check["status"] == "fail"), None)
        elif mode == "interpolate":
            if not all(bool(settings.get(field)) for field in _RIFE_SETTING_FIELDS):
                raise ApiError(409, "VIDEO_POSTPROC_NOT_CONFIGURED", "视频补帧所需的 RIFE/ffprobe 尚未配置")
            blocker = next(
                (check for check in readiness["checks"] if check["status"] == "fail" and check["code"] in _RIFE_CHECK_CODES),
                None,
            )
        else:
            if not (settings.get("ffprobePath") and tela.get("executablePath") and tela.get("modelsPath")):
                raise ApiError(409, "VIDEO_POSTPROC_NOT_CONFIGURED", "视频超分所需的 Tela/ffprobe 尚未配置")
            blocker = next(
                (check for check in readiness["checks"] if check["status"] == "fail" and check["code"] in _UPSCALE_CHECK_CODES),
                None,
            )
        if blocker is not None:
            raise ApiError(409, str(blocker["code"]), str(blocker["message"]))

    async def execute(
        self, ctx: ProviderContext, declaration: dict[str, Any], plan_value: Any
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Run the requested post-processing stage(s) and return archived `video_list` values."""
        if declaration.get("version") != 2:
            raise ApiError(
                409,
                "VIDEO_POSTPROC_VALIDATION_BLOCKED",
                "旧 v1 RelayVSR 计划因本机蓝屏事件永久停用；请显式迁移到 v2 RelayVSR",
            )
        plan = parse_video_postproc_plan(plan_value)
        if plan["schemaVersion"] != 2:
            raise ApiError(
                409,
                "VIDEO_POSTPROC_VALIDATION_BLOCKED",
                "旧 v1 RelayVSR 计划因本机蓝屏事件永久停用；请显式迁移到 v2 RelayVSR",
            )
        mode = str(plan["mode"])
        settings, tela = await self._load_settings()
        if not settings["enabled"]:
            raise ApiError(409, "VIDEO_POSTPROC_DISABLED", "视频后处理未启用")
        if self._artifacts_root is None:
            raise ApiError(503, "ARTIFACTS_UNAVAILABLE", "运行归档目录未配置")
        artifacts_root = self._artifacts_root.resolve()
        run_dir = (artifacts_root / str(ctx.run_id)).resolve()
        if not run_dir.is_relative_to(artifacts_root):
            raise ApiError(500, "ARTIFACTS_UNAVAILABLE", "运行归档目录越界")
        source = self._resolve_source(ctx, run_dir)

        readiness = await inspect_video_postproc(settings, tela, version_prober=self._version_prober)
        self._assert_stage_ready(mode, settings, tela, readiness)

        ffprobe = str(settings["ffprobePath"])
        ffmpeg = self._ffmpeg_for(ffprobe)
        timeout_seconds = float(settings["timeoutSeconds"])
        keep_audio = True if plan["output"] is None else bool(plan["output"]["keepAudio"])
        slot = sha256(json.dumps([ctx.step_id, ctx.item_key], ensure_ascii=False).encode("utf-8")).hexdigest()[:24]
        work_root = run_dir / "video-postproc"
        work_root.mkdir(parents=True, exist_ok=True)
        work_directory = Path(tempfile.mkdtemp(prefix=f"{slot}-", dir=str(work_root)))
        try:
            input_path = work_directory / "input.mp4"
            shutil.copyfile(source, input_path)
            source_probe = await self._probe(ffprobe, input_path, timeout_seconds=timeout_seconds, cancel_event=ctx.cancel_event)
            base = f"video-postproc-{_safe_name(ctx.step_id)}-{slot}"
            media_dir = run_dir / "outputs" / "media"
            media_dir.mkdir(parents=True, exist_ok=True)

            interpolated_path = work_directory / INTERPOLATED_NAME
            upscaled_path = work_directory / UPSCALED_NAME

            if mode == "upscale":
                target = resolve_video_postproc_target(source_probe["width"], source_probe["height"], plan["output"])
                enforce_upscale_gpu_limits(source_probe, target)
                stage2_input = input_path
                if not keep_audio and source_probe["hasAudio"]:
                    stage2_input = work_directory / "stripped.mp4"
                    await self._strip_audio(
                        ffmpeg=ffmpeg,
                        source=input_path,
                        destination=stage2_input,
                        timeout_seconds=timeout_seconds,
                        cancel_event=ctx.cancel_event,
                    )
                raw_path = work_directory / "relayvsr-x2.mp4"
                await self._upscale(
                    tela=tela,
                    interpolated=stage2_input,
                    raw=raw_path,
                    timeout_seconds=timeout_seconds,
                    cancel_event=ctx.cancel_event,
                    ffmpeg=ffmpeg,
                    duration_seconds=source_probe["durationSeconds"],
                    has_audio=bool(keep_audio and source_probe["hasAudio"]),
                    upscale_interval=settings.get("upscaleInterval"),
                    upscale_detail=settings.get("upscaleDetail"),
                )
                self._assert_output_file(raw_path, work_directory)
                raw_probe = await self._probe(ffprobe, raw_path, timeout_seconds=timeout_seconds, cancel_event=ctx.cancel_event)
                if raw_probe["width"] == target["width"] and raw_probe["height"] == target["height"]:
                    raw_path.replace(upscaled_path)
                else:
                    await self._resize(
                        ffmpeg=ffmpeg,
                        source=raw_path,
                        destination=upscaled_path,
                        width=target["width"],
                        height=target["height"],
                        has_audio=bool(raw_probe["hasAudio"]),
                        timeout_seconds=timeout_seconds,
                        cancel_event=ctx.cancel_event,
                    )
                await self._validate_output(
                    ffprobe=ffprobe,
                    path=upscaled_path,
                    work_directory=work_directory,
                    width=target["width"],
                    height=target["height"],
                    fps=source_probe["fps"],
                    expected_frames=source_probe["frameCount"],
                    expected_duration=source_probe["durationSeconds"],
                    source_has_audio=source_probe["hasAudio"],
                    keep_audio=keep_audio,
                    timeout_seconds=timeout_seconds,
                    cancel_event=ctx.cancel_event,
                    max_frame_delta=4,
                )
                archived: list[Path] = []
                try:
                    name = f"{base}-upscaled.mp4"
                    destination = media_dir / name
                    self._publish(upscaled_path, destination)
                    archived.append(destination)
                    provenance = self._write_provenance(ctx, source, destination)
                    archived.append(provenance)
                except OSError as exc:
                    for path in archived:
                        with contextlib.suppress(OSError):
                            path.unlink()
                    raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "无法发布视频后处理输出") from exc
                return None, _video_media_value(name, ctx.run_id)

            if plan["trimStartFrames"] >= source_probe["frameCount"] - 1:
                raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "裁头帧数超过输入可用范围")
            if plan["targetFps"] + 0.01 < source_probe["fps"]:
                raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "目标帧率不能低于输入帧率")
            if mode == "both":
                target = resolve_video_postproc_target(source_probe["width"], source_probe["height"], plan["output"])
                rife_output_width, rife_output_height = target["width"], target["height"]
            else:
                rife_output_width = max(64, source_probe["width"] - (source_probe["width"] % 2))
                rife_output_height = max(64, source_probe["height"] - (source_probe["height"] % 2))
            kept_frames = source_probe["frameCount"] - plan["trimStartFrames"]
            expected_frames = round(kept_frames * plan["targetFps"] / source_probe["fps"])
            expected_duration = kept_frames / source_probe["fps"]

            needs_rife = plan["trimStartFrames"] > 0 or abs(plan["targetFps"] - source_probe["fps"]) > 0.01
            if needs_rife:
                if self._serve_manager is not None:
                    await self._serve_manager.yield_gpu()
                await self._run_rife(
                    settings,
                    {
                        "schemaVersion": 2,
                        "inputPath": str(input_path),
                        "workDirectory": str(work_directory),
                        "rifeRoot": str(settings["rifeRoot"]),
                        "rifeModelPath": str(settings["rifeModelPath"]),
                        "ffprobePath": ffprobe,
                        "trimStartFrames": plan["trimStartFrames"],
                        "targetFps": plan["targetFps"],
                        "output": {"width": rife_output_width, "height": rife_output_height, "keepAudio": keep_audio},
                    },
                    work_directory=work_directory,
                    timeout_seconds=timeout_seconds,
                    cancel_event=ctx.cancel_event,
                )
            elif keep_audio or not source_probe["hasAudio"]:
                shutil.copyfile(input_path, interpolated_path)
            else:
                await self._strip_audio(
                    ffmpeg=ffmpeg,
                    source=input_path,
                    destination=interpolated_path,
                    timeout_seconds=timeout_seconds,
                    cancel_event=ctx.cancel_event,
                )
            await self._validate_output(
                ffprobe=ffprobe,
                path=interpolated_path,
                work_directory=work_directory,
                width=source_probe["width"],
                height=source_probe["height"],
                fps=plan["targetFps"],
                expected_frames=expected_frames,
                expected_duration=expected_duration,
                source_has_audio=source_probe["hasAudio"],
                keep_audio=keep_audio,
                timeout_seconds=timeout_seconds,
                cancel_event=ctx.cancel_event,
            )

            if mode == "interpolate":
                archived = []
                try:
                    name = f"{base}-interpolated.mp4"
                    destination = media_dir / name
                    self._publish(interpolated_path, destination)
                    archived.append(destination)
                    provenance = self._write_provenance(ctx, source, destination)
                    archived.append(provenance)
                except OSError as exc:
                    for path in archived:
                        with contextlib.suppress(OSError):
                            path.unlink()
                    raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "无法发布视频后处理输出") from exc
                return _video_media_value(name, ctx.run_id), None

            raw_path = work_directory / "relayvsr-x2.mp4"
            try:
                enforce_upscale_gpu_limits(
                    {
                        "width": source_probe["width"],
                        "height": source_probe["height"],
                        "durationSeconds": expected_duration,
                        "frameCount": expected_frames,
                    },
                    target,
                )
                await self._upscale(
                    tela=tela,
                    interpolated=interpolated_path,
                    raw=raw_path,
                    timeout_seconds=timeout_seconds,
                    cancel_event=ctx.cancel_event,
                    ffmpeg=ffmpeg,
                    duration_seconds=expected_duration,
                    has_audio=bool(keep_audio and source_probe["hasAudio"]),
                    upscale_interval=settings.get("upscaleInterval"),
                    upscale_detail=settings.get("upscaleDetail"),
                )
                self._assert_output_file(raw_path, work_directory)
                raw_probe = await self._probe(ffprobe, raw_path, timeout_seconds=timeout_seconds, cancel_event=ctx.cancel_event)
                if raw_probe["width"] == target["width"] and raw_probe["height"] == target["height"]:
                    raw_path.replace(upscaled_path)
                else:
                    await self._resize(
                        ffmpeg=ffmpeg,
                        source=raw_path,
                        destination=upscaled_path,
                        width=target["width"],
                        height=target["height"],
                        has_audio=bool(raw_probe["hasAudio"]),
                        timeout_seconds=timeout_seconds,
                        cancel_event=ctx.cancel_event,
                    )
                await self._validate_output(
                    ffprobe=ffprobe,
                    path=upscaled_path,
                    work_directory=work_directory,
                    width=target["width"],
                    height=target["height"],
                    fps=plan["targetFps"],
                    expected_frames=expected_frames,
                    expected_duration=expected_duration,
                    source_has_audio=source_probe["hasAudio"],
                    keep_audio=keep_audio,
                    timeout_seconds=timeout_seconds,
                    cancel_event=ctx.cancel_event,
                    max_frame_delta=4,
                )
            except Exception as stage2_exc:
                saved_name = f"{base}_stage1_saved.mp4"
                saved_dest = media_dir / saved_name
                saved_ok = False
                with contextlib.suppress(OSError):
                    self._publish(interpolated_path, saved_dest)
                    saved_ok = saved_dest.is_file()
                if saved_ok and isinstance(stage2_exc, ApiError):
                    raise ApiError(
                        stage2_exc.status_code,
                        stage2_exc.code,
                        f"{stage2_exc.message}（阶段 1 补帧成片已自动保留：{saved_name}，可直接复用重试超分，无需重跑阶段 1）",
                    ) from stage2_exc
                raise

            archived = []
            names: list[str] = []
            try:
                for path, suffix in ((interpolated_path, "interpolated"), (upscaled_path, "upscaled")):
                    name = f"{base}-{suffix}.mp4"
                    destination = media_dir / name
                    self._publish(path, destination)
                    archived.append(destination)
                    provenance = self._write_provenance(ctx, source, destination)
                    archived.append(provenance)
                    names.append(name)
            except OSError as exc:
                for path in archived:
                    with contextlib.suppress(OSError):
                        path.unlink()
                raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "无法发布视频后处理输出") from exc
            return _video_media_value(names[0], ctx.run_id), _video_media_value(names[1], ctx.run_id)
        finally:
            shutil.rmtree(work_directory, ignore_errors=True)

    async def execute_upscale(
        self,
        ctx: ProviderContext,
        *,
        target_width: int | None = None,
        target_height: int | None = None,
        keep_audio: bool = True,
        gpu_limits: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Direct RelayVSR x2 upscale entrypoint for `core.tela` (`role='upscale'`) without `core.code`."""
        settings, tela = await self._load_settings()
        if not settings.get("ffprobePath"):
            fallback_ffprobe = os.environ.get("FFPROBE_PATH") or shutil.which("ffprobe") or ""
            if fallback_ffprobe:
                settings = {**settings, "ffprobePath": fallback_ffprobe}
        if self._artifacts_root is None:
            raise ApiError(503, "ARTIFACTS_UNAVAILABLE", "运行归档目录未配置")
        artifacts_root = self._artifacts_root.resolve()
        run_dir = (artifacts_root / str(ctx.run_id)).resolve()
        if not run_dir.is_relative_to(artifacts_root):
            raise ApiError(500, "ARTIFACTS_UNAVAILABLE", "运行归档目录越界")
        source = self._resolve_source(ctx, run_dir)

        readiness = await inspect_video_postproc(settings, tela, version_prober=self._version_prober)
        self._assert_stage_ready("upscale", settings, tela, readiness)

        ffprobe = str(settings["ffprobePath"])
        ffmpeg = self._ffmpeg_for(ffprobe)
        timeout_seconds = float(settings.get("timeoutSeconds") or 3600)
        output_spec: dict[str, Any] = {"keepAudio": keep_audio}
        if target_width is not None or target_height is not None:
            output_spec["width"] = target_width
            output_spec["height"] = target_height

        slot = sha256(json.dumps([ctx.step_id, ctx.item_key], ensure_ascii=False).encode("utf-8")).hexdigest()[:24]
        work_root = run_dir / "video-postproc"
        work_root.mkdir(parents=True, exist_ok=True)
        work_directory = Path(tempfile.mkdtemp(prefix=f"{slot}-", dir=str(work_root)))
        try:
            input_path = work_directory / "input.mp4"
            shutil.copyfile(source, input_path)
            source_probe = await self._probe(ffprobe, input_path, timeout_seconds=timeout_seconds, cancel_event=ctx.cancel_event)
            target = resolve_video_postproc_target(source_probe["width"], source_probe["height"], output_spec)
            enforce_upscale_gpu_limits(source_probe, target, limits=gpu_limits)

            stage2_input = input_path
            if not keep_audio and source_probe["hasAudio"]:
                stage2_input = work_directory / "stripped.mp4"
                await self._strip_audio(
                    ffmpeg=ffmpeg,
                    source=input_path,
                    destination=stage2_input,
                    timeout_seconds=timeout_seconds,
                    cancel_event=ctx.cancel_event,
                )
            raw_path = work_directory / "relayvsr-x2.mp4"
            await self._upscale(
                tela=tela,
                interpolated=stage2_input,
                raw=raw_path,
                timeout_seconds=timeout_seconds,
                cancel_event=ctx.cancel_event,
                ffmpeg=ffmpeg,
                duration_seconds=source_probe["durationSeconds"],
                has_audio=bool(keep_audio and source_probe["hasAudio"]),
                upscale_interval=settings.get("upscaleInterval"),
                upscale_detail=settings.get("upscaleDetail"),
            )
            self._assert_output_file(raw_path, work_directory)
            raw_probe = await self._probe(ffprobe, raw_path, timeout_seconds=timeout_seconds, cancel_event=ctx.cancel_event)
            upscaled_path = work_directory / UPSCALED_NAME
            if raw_probe["width"] == target["width"] and raw_probe["height"] == target["height"]:
                raw_path.replace(upscaled_path)
            else:
                await self._resize(
                    ffmpeg=ffmpeg,
                    source=raw_path,
                    destination=upscaled_path,
                    width=target["width"],
                    height=target["height"],
                    has_audio=bool(raw_probe["hasAudio"]),
                    timeout_seconds=timeout_seconds,
                    cancel_event=ctx.cancel_event,
                )
            await self._validate_output(
                ffprobe=ffprobe,
                path=upscaled_path,
                work_directory=work_directory,
                width=target["width"],
                height=target["height"],
                fps=source_probe["fps"],
                expected_frames=source_probe["frameCount"],
                expected_duration=source_probe["durationSeconds"],
                source_has_audio=source_probe["hasAudio"],
                keep_audio=keep_audio,
                timeout_seconds=timeout_seconds,
                cancel_event=ctx.cancel_event,
                max_frame_delta=4,
            )
            base = f"tela-upscale-{_safe_name(ctx.step_id)}-{slot}"
            media_dir = run_dir / "outputs" / "media"
            media_dir.mkdir(parents=True, exist_ok=True)
            archived: list[Path] = []
            try:
                name = f"{base}-upscaled.mp4"
                destination = media_dir / name
                self._publish(upscaled_path, destination)
                archived.append(destination)
                provenance = self._write_provenance(ctx, source, destination)
                archived.append(provenance)
            except OSError as exc:
                for path in archived:
                    with contextlib.suppress(OSError):
                        path.unlink()
                raise ApiError(502, "VIDEO_POSTPROC_OUTPUT_INVALID", "无法发布视频超分输出") from exc
            return _video_media_value(name, ctx.run_id)
        finally:
            shutil.rmtree(work_directory, ignore_errors=True)

    @staticmethod
    def _write_provenance(ctx: ProviderContext, source: Path, destination: Path) -> Path:
        """Host-owned backchain, never a client assertion or a rewritten H3 raw receipt."""
        path = destination.with_suffix(destination.suffix + ".postproc-source.json")
        path.write_text(json.dumps({"operation": "video_postprocess", "runId": str(ctx.run_id),
            "stepId": ctx.step_id, "filename": destination.name, "sha256": sha256(destination.read_bytes()).hexdigest(),
            "sourceFilename": source.name, "sourceSha256": sha256(source.read_bytes()).hexdigest()}, ensure_ascii=False), encoding="utf-8")
        return path

    @staticmethod
    def _publish(source: Path, destination: Path) -> None:
        """Hard-link into the run media directory, falling back to a copy off-volume."""
        destination.unlink(missing_ok=True)
        try:
            os.link(source, destination)
        except OSError:
            shutil.copyfile(source, destination)
