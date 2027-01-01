"""Short-drama episode-video export handler."""
from __future__ import annotations

import asyncio
from dataclasses import replace as dataclass_replace
import json
import math
from fractions import Fraction
import hashlib
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import struct
from typing import Any, Awaitable, Callable
from urllib.parse import urlencode
from uuid import uuid4
import wave

from backend.core.errors import ApiError
from backend.engine.providers.video_postproc import run_process

from . import concat_backend
from .episode_compose import (
    EpisodeClipSpec,
    EpisodeDubSpec,
    EpisodeFxSpec,
    EpisodeOverlaySpec,
    EpisodeSfxSpec,
    build_episode_ffmpeg_args,
    effective_episode_audio_cuts,
    needs_nle_pipeline,
    resolve_cjk_font_path,
)
from .media.qc_and_storyboard import parse_video_qc_output
from .editing_plan import (
    canonical_json_bytes,
    editing_plan_sha256,
    validate_editing_plan,
    write_editing_plan_atomic,
)
from .editing_plan_otio import OTIO_FILENAME, OTIO_SCHEMA, write_otio_atomic
from .segment_audio import (
    align_subtitle_slots,
    audio_source_info,
    detect_clip_volume,
    detect_speech_end,
    detect_speech_intervals,
    execution_cancel,
    verify_mixed_clip,
)
from .service import PackageExecution

_ASSET_MEDIA_URL = re.compile(r"^/api/v1/(?:self/)?assets/([^/?#]+)/versions/(\d+)/media(?:\?.*)?$")
_EPISODE_FILENAME = "episode.mp4"
_COMPOSE_TIMEOUT_SECONDS = 1200
_COMPOSE_SEGMENT_LIMIT = 400
_COMPOSE_OVERLAY_LIMIT = 400
_COMPOSE_SFX_LIMIT = 100
_COMPOSE_FX_LIMIT = 150
_COMPOSE_DUB_LIMIT = 100
_EDITING_PLAN_SCHEMA = "zane.editing_plan/v1"
_EDITING_PLAN_FILENAME = "editing_plan_v1.json"
_EDITING_MEDIA_DIR = "editing_media"
_AUDIO_TAIL_TOLERANCE_SECONDS = 0.002
_AUDIO_TAIL_MAX_REPAIR_SECONDS = 0.5
_AUDIO_TAIL_SILENCE_DBFS = -45.0


def _finite_duration(value: Any) -> float | None:
    try:
        duration = float(value)
    except (TypeError, ValueError):
        return None
    return duration if math.isfinite(duration) and duration > 0 else None


def _probe_stream_duration(probe: dict[str, Any], codec_type: str) -> float | None:
    streams = probe.get("streams") if isinstance(probe, dict) else None
    stream = next((item for item in streams or [] if isinstance(item, dict) and item.get("codec_type") == codec_type), None)
    if stream is None:
        return None
    duration = _finite_duration(stream.get("duration"))
    if duration is not None:
        return duration
    return _finite_duration((probe.get("format") or {}).get("duration")) if isinstance(probe, dict) else None


def _planned_video_span(plan: dict[str, Any]) -> float:
    span = 0.0
    for clip in plan.get("clips", []) if isinstance(plan.get("clips"), list) else []:
        if not isinstance(clip, dict):
            continue
        try:
            start = float(clip["start"])
            source_in = float(clip.get("sourceIn", 0))
            source_out = float(clip["sourceOut"])
        except (KeyError, TypeError, ValueError):
            continue
        if all(math.isfinite(value) for value in (start, source_in, source_out)):
            span = max(span, start + source_out - source_in)
    return span


def _wav_mono_samples(path: Path) -> list[float]:
    with wave.open(str(path), "rb") as stream:
        if stream.getsampwidth() != 2 or stream.getcomptype() != "NONE":
            raise ValueError("audio tail must be 16-bit PCM")
        channels = stream.getnchannels()
        frames = stream.getnframes()
        raw = stream.readframes(frames)
    if frames <= 0 or channels <= 0:
        return []
    samples = struct.unpack("<" + "h" * (frames * channels), raw[:frames * channels * 2])
    if channels == 1:
        return [float(value) for value in samples]
    return [sum(samples[index:index + channels]) / channels for index in range(0, len(samples), channels)]


def _rms_dbfs(samples: list[float]) -> float:
    if not samples:
        return float("-inf")
    rms = math.sqrt(sum(value * value for value in samples) / len(samples))
    return 20 * math.log10(rms / 32768.0) if rms > 0 else float("-inf")


def _best_audio_correlation(reference: list[float], candidate: list[float], max_lag: int = 4096) -> float:
    if not reference or not candidate:
        return 0.0
    best = 0.0
    for lag in range(-max_lag, max_lag + 1):
        reference_start = max(0, lag)
        candidate_start = max(0, -lag)
        overlap = min(len(reference) - reference_start, len(candidate) - candidate_start)
        if overlap < max(1, min(len(reference), len(candidate)) // 2):
            continue
        left = reference[reference_start:reference_start + overlap]
        right = candidate[candidate_start:candidate_start + overlap]
        left_mean = sum(left) / overlap
        right_mean = sum(right) / overlap
        numerator = sum((a - left_mean) * (b - right_mean) for a, b in zip(left, right))
        denominator = math.sqrt(sum((a - left_mean) ** 2 for a in left) * sum((b - right_mean) ** 2 for b in right))
        if denominator:
            best = max(best, numerator / denominator)
    return best


async def _finalize_concat_audio_tail(
    runtime,
    output: Path,
    plan: dict[str, Any],
    work_dir: Path,
    probe: dict[str, Any],
) -> dict[str, Any]:
    """Fill a short native Concat audio tail from the last clip's real source samples."""
    planned = _planned_video_span(plan)
    audio_span = _probe_stream_duration(probe, "audio")
    if planned <= 0 or audio_span is None:
        return {"probe": probe}
    missing = planned - audio_span
    if missing <= _AUDIO_TAIL_TOLERANCE_SECONDS:
        return {"probe": probe}
    pad_ms = max(1, round(missing * 1000))

    def blocked(reason: str) -> dict[str, Any]:
        return {
            "probe": probe,
            "audioTailTruncatedMs": pad_ms,
            "releaseBlocked": True,
            "releaseBlockingReason": "concat_failed:audio_tail_truncated",
            "blockingWarning": (
                f"音轨尾部比计划视频短 {pad_ms}ms；无法从最后片段源音频恢复真实尾样（{reason}），"
                "已阻断发布"
            ),
        }

    if missing > _AUDIO_TAIL_MAX_REPAIR_SECONDS:
        return blocked("gap_too_large")
    clips = [clip for clip in plan.get("clips", []) if isinstance(clip, dict)] if isinstance(plan.get("clips"), list) else []
    media_by_id = {
        media.get("id"): media
        for media in plan.get("media", [])
        if isinstance(media, dict) and isinstance(media.get("id"), str)
    } if isinstance(plan.get("media"), list) else {}
    if not clips:
        return blocked("missing_timeline")
    try:
        last_clip_index, last_clip = max(
            enumerate(clips), key=lambda item: float(item[1].get("start", 0)),
        )
        media = media_by_id.get(last_clip.get("media"))
        if media is None:
            return blocked("missing_last_media")
        source = Path(str(media.get("path") or ""))
        source_in = float(last_clip.get("sourceIn", 0))
        source_out = float(last_clip["sourceOut"])
    except (KeyError, TypeError, ValueError):
        return blocked("invalid_timeline")
    if not source.is_file():
        return blocked("missing_source")
    if source_out - missing < source_in - _AUDIO_TAIL_TOLERANCE_SECONDS:
        return blocked("tail_outside_clip")

    try:
        source_probe = await runtime._probe_media_info(source)
        source_audio_span = _probe_stream_duration(source_probe, "audio")
        if source_audio_span is None or source_audio_span + _AUDIO_TAIL_TOLERANCE_SECONDS < source_out:
            return blocked("source_audio_too_short")
        if source_audio_span - (source_out - missing) + _AUDIO_TAIL_TOLERANCE_SECONDS < missing:
            return blocked("source_tail_too_short")
        output_streams = probe.get("streams") if isinstance(probe.get("streams"), list) else []
        output_audio = next(
            (stream for stream in output_streams if isinstance(stream, dict) and stream.get("codec_type") == "audio"),
            None,
        )
        source_streams = source_probe.get("streams") if isinstance(source_probe.get("streams"), list) else []
        source_audio = next(
            (stream for stream in source_streams if isinstance(stream, dict) and stream.get("codec_type") == "audio"),
            None,
        )
        if output_audio is None or source_audio is None:
            return blocked("missing_source_audio")
        sample_rate = int(output_audio.get("sample_rate") or source_audio.get("sample_rate") or 48000)
        channels = int(output_audio.get("channels") or source_audio.get("channels") or 2)
        ffmpeg = await runtime._ffmpeg_path()
        if not ffmpeg:
            return blocked("ffmpeg_unavailable")
    except Exception:
        return blocked("source_probe_failed")

    token = uuid4().hex
    tail_wav = work_dir / f".audio-tail-{token}.wav"
    repaired = work_dir / f".audio-tail-{token}.mp4"
    verify_wav = work_dir / f".audio-tail-{token}-verify.wav"
    tail_start = source_out - missing
    try:
        code, _stdout, _stderr = await run_process(
            [
                ffmpeg, "-nostdin", "-v", "error", "-y",
                "-i", str(source), "-vn", "-ar", str(sample_rate), "-ac", str(channels),
                "-af", f"atrim=start={tail_start:.9f}:end={source_out:.9f},asetpts=PTS-STARTPTS",
                "-c:a", "pcm_s16le", str(tail_wav),
            ],
            cwd=work_dir,
            timeout_seconds=60,
        )
        if code != 0 or not tail_wav.is_file() or tail_wav.stat().st_size <= 44:
            return blocked("source_tail_extract_failed")
        source_samples = _wav_mono_samples(tail_wav)
        source_rms = _rms_dbfs(source_samples)
        if len(source_samples) < max(1, int(missing * sample_rate * 0.9)):
            return blocked("source_tail_too_short")
        if source_rms <= _AUDIO_TAIL_SILENCE_DBFS:
            return blocked("source_tail_silent")

        filter_graph = (
            f"[0:a:0]aresample={sample_rate}:async=1:first_pts=0,asetpts=PTS-STARTPTS[a0];"
            f"[1:a:0]aresample={sample_rate}:async=1:first_pts=0,"
            f"atrim=start=0:end={missing:.9f},asetpts=PTS-STARTPTS[a1];"
            "[a0][a1]concat=n=2:v=0:a=1[a]"
        )
        code, _stdout, _stderr = await run_process(
            [
                ffmpeg, "-nostdin", "-v", "error", "-y",
                "-i", str(output), "-i", str(tail_wav),
                "-filter_complex", filter_graph,
                "-map", "0:v:0", "-map", "[a]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                "-ar", str(sample_rate), "-ac", str(channels), "-movflags", "+faststart",
                str(repaired),
            ],
            cwd=work_dir,
            timeout_seconds=120,
        )
        if code != 0 or not repaired.is_file() or repaired.stat().st_size <= 0:
            return blocked("audio_tail_mux_failed")
        repaired_probe = await runtime._probe_media_info(repaired)
        repaired_audio_span = _probe_stream_duration(repaired_probe, "audio")
        if repaired_audio_span is None or repaired_audio_span + _AUDIO_TAIL_TOLERANCE_SECONDS < planned:
            return blocked("audio_tail_still_short")

        verify_start = planned - missing
        code, _stdout, _stderr = await run_process(
            [
                ffmpeg, "-nostdin", "-v", "error", "-y",
                "-i", str(repaired), "-vn", "-ar", str(sample_rate), "-ac", str(channels),
                "-af", f"atrim=start={verify_start:.9f}:end={planned:.9f},asetpts=PTS-STARTPTS",
                "-c:a", "pcm_s16le", str(verify_wav),
            ],
            cwd=work_dir,
            timeout_seconds=60,
        )
        if code != 0 or not verify_wav.is_file() or verify_wav.stat().st_size <= 44:
            return blocked("audio_tail_verify_failed")
        output_samples = _wav_mono_samples(verify_wav)
        output_rms = _rms_dbfs(output_samples)
        correlation = _best_audio_correlation(source_samples, output_samples)
        if output_rms <= _AUDIO_TAIL_SILENCE_DBFS:
            return blocked("output_tail_silent")
        if correlation < 0.5:
            return blocked("output_tail_mismatch")
        os.replace(repaired, output)
        return {
            "probe": repaired_probe,
            "audioTailPadMs": pad_ms,
            "audioTailPadSource": {
                "method": "last-clip-source-audio",
                "clipIndex": last_clip_index,
                "mediaId": media.get("id"),
                "mediaSha256": media.get("sha256"),
                "sourceStartSec": round(tail_start, 6),
                "sourceEndSec": round(source_out, 6),
                "sourceRmsDbfs": round(source_rms, 2),
                "outputRmsDbfs": round(output_rms, 2),
                "correlation": round(correlation, 4),
                "sampleRate": sample_rate,
                "channels": channels,
            },
            "releaseBlocked": False,
        }
    except Exception:
        return blocked("audio_tail_finalize_failed")
    finally:
        for path in (tail_wav, repaired, verify_wav):
            path.unlink(missing_ok=True)
_EDITING_MEDIA_DIR = "editing_media"

def _editing_plan_roots_warning(runtime, export_dir: Path, allowed_root: Path | None = None) -> str | None:
    if allowed_root is not None:
        if not export_dir.resolve().is_relative_to(allowed_root.resolve()):
            raise ValueError("project.dir must be inside CONCAT_MCP_ROOTS")
        return None
    configured = os.environ.get("CONCAT_MCP_ROOTS", "").strip()
    message = (
        "Concat 直接导入前，需要将整个 run export directory 复制到 CONCAT_MCP_ROOTS "
        "已允许的根目录并重算 planSha256；当前 CONCAT_MCP_ROOTS {reason}。"
    )
    if not configured:
        return message.format(reason="未配置")
    separator = ";" if ";" in configured or PureWindowsPath(configured).is_absolute() else os.pathsep
    roots = [root.strip() for root in configured.split(separator) if root.strip()]
    resolved_export = export_dir.resolve()
    for root in roots:
        try:
            resolved_export.relative_to(Path(root).resolve())
            return None
        except (ValueError, OSError):
            continue
    raise ValueError("project.dir must be inside CONCAT_MCP_ROOTS")

async def _preflight_editing_plan_media(runtime, clip_entries: list[tuple[Path, dict[str, Any]]]) -> None:
    canvas: tuple[int, int] | None = None
    for source, _meta in clip_entries:
        try:
            info = await runtime._probe_editing_media(source, kind="video")
        except ValueError as error:
            raise ApiError(400, "INVALID_EDITING_PLAN", str(error)) from error
        current = (info["width"], info["height"])
        if canvas is None:
            canvas = current
        elif current != canvas:
            raise ApiError(400, "INVALID_EDITING_PLAN", "all video media must match the canvas resolution")

def _editing_media_name(kind: str, index: int, source: Path, bundle: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", source.stem).strip("-")[:60] or "media"
    suffix = source.suffix.lower()
    if re.fullmatch(r"\.[A-Za-z0-9]{1,10}", suffix) is None:
        suffix = ".bin"
    prefix = "media" if kind == "video" else "audio"
    return f"{prefix}-{index:02d}-{stem}-{bundle}{suffix}"

async def _probe_editing_media(runtime, path: Path, *, kind: str) -> dict[str, Any]:
    probe = await runtime._probe_media_info(path)
    if not isinstance(probe, dict) or not probe:
        raise ValueError(f"{path.name}: cannot probe media")
    fmt = probe.get("format") if isinstance(probe.get("format"), dict) else {}
    streams = probe.get("streams") if isinstance(probe.get("streams"), list) else []
    video = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), None)
    duration_raw = fmt.get("duration") or (video.get("duration") if video else None) or (audio.get("duration") if audio else None)
    try:
        duration = float(duration_raw)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{path.name}: invalid duration") from error
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError(f"{path.name}: invalid duration")
    if kind == "video":
        if video is None:
            raise ValueError(f"{path.name}: missing video stream")
        try:
            width, height = int(video["width"]), int(video["height"])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"{path.name}: invalid video dimensions") from error
        if width <= 0 or height <= 0:
            raise ValueError(f"{path.name}: invalid video dimensions")
        raw_rate = video.get("avg_frame_rate") or video.get("r_frame_rate")
        try:
            rate = Fraction(str(raw_rate))
        except (ValueError, ZeroDivisionError) as error:
            raise ValueError(f"{path.name}: invalid frame rate") from error
        if rate <= 0:
            raise ValueError(f"{path.name}: invalid frame rate")
        audio_index = audio.get("index") if audio is not None else None
        if audio is not None and (isinstance(audio_index, bool) or not isinstance(audio_index, int) or audio_index < 0):
            raise ValueError(f"{path.name}: invalid audio stream index")
        return {
            "duration": duration,
            "width": width,
            "height": height,
            "rateNum": rate.numerator,
            "rateDen": rate.denominator,
            "hasAudio": audio is not None,
            "audioStream": audio_index,
        }
    if audio is None:
        raise ValueError(f"{path.name}: missing audio stream")
    return {"duration": duration}

def _copy_editing_media(source: Path, destination: Path) -> str:
    digest = hashlib.sha256()
    with source.open("rb") as reader, destination.open("wb") as writer:
        while chunk := reader.read(1024 * 1024):
            digest.update(chunk)
            writer.write(chunk)
    return digest.hexdigest()

async def _write_editing_plan_receipt(
    runtime,
    compose_plan: dict[str, Any],
    execution: PackageExecution,
    clip_entries: list[tuple[Path, dict[str, Any]]],
    target: Path,
    base_url: str,
    *,
    bgm_path: Path | None,
    sfx_specs: list[EpisodeSfxSpec],
    dub_specs: list[EpisodeDubSpec],
    keep_original_audio: bool,
    original_volume: float,
    bgm_volume: float,
    audio_limiter: bool,
    allowed_root: Path | None = None,
    concat_captions: bool = False,
    emit_otio: bool = False,
    media_copy: Callable[[Path, Path], Awaitable[str]] | None = None,
) -> dict[str, Any]:
    export_dir = target.parent
    plan_path = export_dir / _EDITING_PLAN_FILENAME
    otio_path = export_dir / OTIO_FILENAME
    media_dir = export_dir / _EDITING_MEDIA_DIR
    staging = export_dir / f".editing-media-{uuid4().hex[:8]}"
    staging.mkdir(parents=True, exist_ok=False)
    created_final: list[Path] = []
    plan_existed = plan_path.exists()
    otio_existed = otio_path.exists()
    plan_written = False
    bundle = uuid4().hex[:8]
    try:
        warnings: list[str] = []
        root_warning = runtime._editing_plan_roots_warning(export_dir, allowed_root)
        if root_warning is not None:
            warnings.append(root_warning)

        probe_cache: dict[Path, dict[str, Any]] = {}
        media_entries: list[dict[str, Any]] = []
        media_by_source: dict[tuple[str, Path], str] = {}
        staged_files: list[tuple[Path, str]] = []
        media_index = 0
        canvas: dict[str, Any] | None = None
        clips: list[dict[str, Any]] = []
        cursor = 0.0
        for source, meta in clip_entries:
            resolved = source.resolve()
            cache_key = ("video", resolved)
            info = probe_cache.get(resolved)
            if info is None:
                info = await runtime._probe_editing_media(source, kind="video")
                probe_cache[resolved] = info
            if meta.get("audioMode") == "native" and not info["hasAudio"]:
                raise ApiError(400, "H3_NATIVE_AUDIO_MISSING", "native 段必须是 ffprobe 实测含音轨的资产")
            if canvas is None:
                canvas = {
                    "width": info["width"], "height": info["height"],
                    "rateNum": info["rateNum"], "rateDen": info["rateDen"], "colorSpace": "sdr",
                }
            elif (info["width"], info["height"]) != (canvas["width"], canvas["height"]):
                raise ValueError("all video media must match the canvas resolution")
            source_in = float(meta["trimStart"]) if isinstance(meta.get("trimStart"), (int, float)) else 0.0
            if source_in < 0:
                raise ValueError("clip sourceIn cannot be negative")
            raw_out = float(meta["trimEnd"]) if isinstance(meta.get("trimEnd"), (int, float)) else None
            if raw_out is None and isinstance(meta.get("durationSec"), (int, float)) and float(meta["durationSec"]) > 0:
                raw_out = source_in + float(meta["durationSec"])
            if raw_out is None:
                raw_out = info["duration"]
            raw_out = min(raw_out, info["duration"])
            if raw_out - source_in < 0.1:
                warnings.append("至少一个片段短于 0.1s，计划按实际 NLE 最短裁剪 0.1s 取齐。")
            source_out = max(source_in + 0.1, raw_out)
            if source_out > info["duration"] + 1e-6:
                raise ValueError("clip trim is shorter than the NLE 0.1s minimum")
            source_out = min(source_out, info["duration"])
            if source_out <= source_in:
                raise ValueError("clip sourceOut must be greater than sourceIn")
            media_id = media_by_source.get(cache_key)
            if media_id is None:
                media_index += 1
                media_id = f"media-{media_index:02d}"
                media_by_source[cache_key] = media_id
                name = runtime._editing_media_name("video", media_index, source, bundle)
                staged = staging / name
                digest = await media_copy(source, staged) if media_copy is not None else runtime._copy_editing_media(source, staged)
                staged_files.append((staged, name))
                media_entries.append({
                    "id": media_id,
                    "kind": "video",
                    "path": str((media_dir / name).resolve()),
                    "sha256": digest,
                    "duration": info["duration"],
                    **({"hasAudio": True} if info["hasAudio"] else {}),
                    **({"audioStream": info["audioStream"]} if info["hasAudio"] else {}),
                })
            audio_mode = "keep" if keep_original_audio and info["hasAudio"] else "mute"
            clip_duration = source_out - source_in
            clips.append({
                "media": media_id,
                "start": round(cursor, 6),
                "sourceIn": source_in,
                "sourceOut": source_out,
                "speed": 1.0,
                "audio": audio_mode,
                "volume": original_volume if audio_mode == "keep" else 1.0,
                "allowSpeedWithAudio": False,
            })
            cursor = round(cursor + clip_duration, 6)
        if canvas is None:
            raise ValueError("editing plan requires at least one video clip")

        audio_entries: list[dict[str, Any]] = []
        audio_index = 0

        async def add_audio(source: Path, start: float, volume: float, role: str) -> None:
            nonlocal audio_index
            resolved = source.resolve()
            info = probe_cache.get(resolved)
            if info is None:
                audio_info = await runtime._probe_editing_media(source, kind="audio")
                probe_cache[resolved] = {"duration": audio_info["duration"], "hasAudio": True}
                info = probe_cache[resolved]
            if start < 0 or start > cursor:
                raise ValueError("audio start is outside the video timeline")
            key = ("audio", resolved)
            media_id = media_by_source.get(key)
            if media_id is None:
                audio_index += 1
                media_id = f"audio-{audio_index:02d}"
                media_by_source[key] = media_id
                name = runtime._editing_media_name("audio", audio_index, source, bundle)
                staged = staging / name
                digest = await media_copy(source, staged) if media_copy is not None else runtime._copy_editing_media(source, staged)
                staged_files.append((staged, name))
                media_entries.append({
                    "id": media_id, "kind": "audio",
                    "path": str((media_dir / name).resolve()),
                    "sha256": digest, "duration": info["duration"],
                })
            audio_entries.append({
                "id": f"{role}-{len(audio_entries) + 1:02d}",
                "media": media_id,
                "start": round(start, 6),
                "volume": volume,
                "role": role,
            })

        if bgm_path is not None:
            await add_audio(bgm_path, 0.0, bgm_volume, "bgm")
            warnings.append("BGM 的循环/裁剪/淡出/音量归一未在 v1 表达，需在 Concat 后处理复核。")
        for spec in sfx_specs:
            await add_audio(spec.path, spec.start_sec, spec.volume, "ambience")
        for spec in dub_specs:
            await add_audio(spec.path, spec.start_sec, spec.volume, "narration")

        raw_overlays = compose_plan.get("overlays") if isinstance(compose_plan.get("overlays"), list) else []
        if raw_overlays and not concat_captions:
            warnings.append(
                f"{len(raw_overlays)} 条 overlay 的逐条位置/字号/颜色等样式差异未在 v1 等价表达，需人工核对。"
            )
        if isinstance(compose_plan.get("fxEvents"), list) and compose_plan["fxEvents"]:
            warnings.append("FX 事件（shake/flash/punch_zoom）未在 v1 表达。")
        if isinstance(compose_plan.get("sfxTracks"), list) and compose_plan["sfxTracks"]:
            warnings.append("SFX 已按 ambience 音轨近似表达，逐条音效语义与空间处理细节未在 v1 表达。")
        if isinstance(compose_plan.get("dubTracks"), list) and compose_plan["dubTracks"]:
            warnings.append("dub 已按 narration 音轨近似表达，replaceMode、逐轨 duration 等细节未在 v1 表达。")
        if audio_limiter:
            warnings.append("音频 limiter 未在 v1 表达，需在 Concat 后处理中保留。")
        if any(
            isinstance(meta.get(field), (int, float)) and float(meta[field]) > 0
            for _path, meta in clip_entries for field in ("jCutSec", "lCutSec")
        ):
            warnings.append("J/L cut 未在 v1 表达，需要人工按实际剪辑复核。")
        if not audio_entries and not any(clip["audio"] == "keep" for clip in clips):
            warnings.append("成品没有可听音轨；v1 无法表达额外静音底轨。")

        caption_cues: list[dict[str, Any]] = []
        if raw_overlays:
            if len(raw_overlays) > _COMPOSE_OVERLAY_LIMIT:
                warnings.append(
                    f"overlay 超过实际合片上限 {_COMPOSE_OVERLAY_LIMIT} 条，计划只按前 {_COMPOSE_OVERLAY_LIMIT} 条生成字幕。"
                )
            overlays = raw_overlays[:_COMPOSE_OVERLAY_LIMIT]
            clamped = 0
            shortened = 0
            non_text = 0
            for overlay in overlays:
                if not isinstance(overlay, dict):
                    continue
                kind = str(overlay.get("type") or "text").strip().lower()
                text = str(overlay.get("text") or "").strip()
                if not text:
                    continue
                if kind != "text":
                    non_text += 1
                start = max(0.0, float(overlay.get("startSec") or 0.0))
                end = float(overlay.get("endSec") or (start + 2.5))
                if end <= start:
                    end = start + 0.05
                    shortened += 1
                if start >= cursor:
                    continue
                if end > cursor:
                    end = cursor
                    clamped += 1
                if end <= start:
                    continue
                caption_cues.append({
                    "start": round(start, 3),
                    "end": round(end, 3),
                    "text": text.replace("\r\n", "\n").replace("\r", "\n"),
                })
            if clamped:
                warnings.append(f"{clamped} 条 overlay 结束时间超出片长，已收紧到时间线末端。")
            if shortened:
                warnings.append(f"{shortened} 条 overlay 时长不足，计划按实际渲染最短 0.05s 取齐。")
            if non_text:
                warnings.append(f"{non_text} 条非 text overlay 会按 captions 近似，原始样式需人工核对。")
            if len(caption_cues) > 150:
                raise ValueError("captions exceed the v1 limit of 150 cues")

        captions: dict[str, Any] | None = None
        if caption_cues:
            font_path = resolve_cjk_font_path()
            style: dict[str, Any] = {
                "fontFamily": "Microsoft YaHei",
                "fontSize": 0.032,
                "maxWidth": 0.9,
                "color": "#ffffff",
                "background": "#000000aa",
                "offsetY": 0.34,
            }
            if font_path:
                style["fontPath"] = Path(font_path).resolve().as_posix()
            if concat_captions:
                style.update(concat_backend.shared_caption_style(raw_overlays, canvas))
            captions = {"burn": True, "style": style, "cues": caption_cues}

        plan = {
            "schema": _EDITING_PLAN_SCHEMA,
            "planId": re.sub(r"[^A-Za-z0-9_-]+", "-", str(execution.package_run_id or "run")).strip("-") or "run",
            "origin": {"package": execution.package_id, "runId": str(execution.package_run_id or "")},
            "project": {
                "name": str(compose_plan.get("title") or execution.package_run_id or "episode"),
                "dir": str(export_dir.resolve()),
                "canvas": canvas,
            },
            "media": media_entries,
            "clips": clips,
            "audio": audio_entries,
            **({"captions": captions} if captions is not None else {}),
            "export": {"output": target.name, "codec": "h264", "crf": 20, "preset": "medium"},
        }
        try:
            validate_editing_plan(plan)
        except ValueError as error:
            raise ApiError(400, "INVALID_EDITING_PLAN", str(error)) from error

        media_dir.mkdir(parents=True, exist_ok=True)
        for staged, name in staged_files:
            destination = media_dir / name
            existed = destination.exists()
            os.replace(staged, destination)
            if not existed:
                created_final.append(destination)
        receipt = {
            "url": f"{base_url}?{urlencode({'file': _EDITING_PLAN_FILENAME})}",
            "schema": _EDITING_PLAN_SCHEMA,
            "sha256": editing_plan_sha256(plan),
            "warnings": warnings,
        }
        write_editing_plan_atomic(plan, plan_path)
        if emit_otio:
            _otio_dest, otio_sha = write_otio_atomic(plan, otio_path)
            receipt["otio"] = {
                "url": f"{base_url}?{urlencode({'file': OTIO_FILENAME})}",
                "schema": OTIO_SCHEMA,
                "sha256": otio_sha,
            }
        plan_written = True
        return receipt
    except ApiError:
        raise
    except ValueError as error:
        raise ApiError(400, "INVALID_EDITING_PLAN", str(error)) from error
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        if not plan_written:
            for destination in created_final:
                destination.unlink(missing_ok=True)
            if not plan_existed:
                plan_path.unlink(missing_ok=True)
            if not otio_existed:
                otio_path.unlink(missing_ok=True)


async def _export_editing_plan_only(
    runtime, plan: dict[str, Any], execution: PackageExecution,
) -> dict[str, Any]:
    segments = await runtime._episode_segments(plan, execution)
    target = runtime._export_path(execution.package_run_id, _EPISODE_FILENAME)
    target.parent.mkdir(parents=True, exist_ok=True)
    work_dir = target.parent / f".plan-only-{uuid4().hex[:8]}"
    work_dir.mkdir(parents=True, exist_ok=True)
    url = f"/api/v1/self/packages/{execution.package_id}/runs/{execution.package_run_id}/export"
    try:
        clip_entries = await runtime._resolve_episode_clips(segments, execution, work_dir)
        bgm_path: Path | None = None
        if plan.get("bgmAudio"):
            bgm_path = await runtime._materialize_story_media(plan["bgmAudio"], "audio", execution, work_dir, "bgm")
        sfx_specs: list[EpisodeSfxSpec] = []
        raw_sfx = plan.get("sfxTracks") if isinstance(plan.get("sfxTracks"), list) else []
        for idx, item in enumerate(raw_sfx[:_COMPOSE_SFX_LIMIT]):
            if not isinstance(item, dict) or not item.get("audio"):
                continue
            sfx_file = await runtime._materialize_story_media(item["audio"], "audio", execution, work_dir, f"sfx-{idx}")
            sfx_specs.append(
                EpisodeSfxSpec(
                    path=sfx_file,
                    start_sec=max(0.0, float(item.get("startSec") or 0.0)),
                    volume=float(item.get("volume")) if isinstance(item.get("volume"), (int, float)) else 0.85,
                )
            )
        dub_specs: list[EpisodeDubSpec] = []
        raw_dub = plan.get("dubTracks") if isinstance(plan.get("dubTracks"), list) else []
        for idx, item in enumerate(raw_dub[:_COMPOSE_DUB_LIMIT]):
            if not isinstance(item, dict) or not item.get("audio"):
                continue
            dub_file = await runtime._materialize_story_media(item["audio"], "audio", execution, work_dir, f"dub-{idx}")
            dub_dur = await runtime._probe_audio_duration(dub_file)
            dub_specs.append(
                EpisodeDubSpec(
                    path=dub_file,
                    start_sec=max(0.0, float(item.get("startSec") or 0.0)),
                    duration_sec=dub_dur,
                    volume=float(item.get("volume")) if isinstance(item.get("volume"), (int, float)) else 1.0,
                    replace_mode=str(item.get("replaceMode") or "mute_original").strip().lower(),
                )
            )
        keep_orig = plan.get("keepOriginalAudio") is not False
        orig_vol = float(plan.get("originalVolume")) if isinstance(plan.get("originalVolume"), (int, float)) else 1.0
        bgm_vol = float(plan.get("bgmVolume")) if isinstance(plan.get("bgmVolume"), (int, float)) else 0.22
        audio_limiter = bool(plan.get("audioLimiter"))
        editing_receipt = await runtime._write_editing_plan_receipt(
            plan,
            execution,
            clip_entries,
            target,
            url,
            bgm_path=bgm_path,
            sfx_specs=sfx_specs,
            dub_specs=dub_specs,
            keep_original_audio=keep_orig,
            original_volume=orig_vol,
            bgm_volume=bgm_vol,
            audio_limiter=audio_limiter,
            emit_otio=(plan.get("emitOtio") is not False),
        )
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    return {
        "url": editing_receipt["url"],
        "segments": len(clip_entries),
        "mode": "editing_plan_only",
        "editingPlan": editing_receipt,
        **({"otio": editing_receipt["otio"]} if "otio" in editing_receipt else {}),
    }


async def _compose_episode(runtime, plan: dict[str, Any], execution: PackageExecution) -> dict[str, Any]:
    if plan.get("planOnly") is True:
        return await _export_editing_plan_only(runtime, plan, execution)
    backend = plan.get("exportBackend", "concat")
    if not isinstance(backend, str) or backend not in ("ffmpeg", "concat"):
        raise ApiError(400, "INVALID_EXPORT_PLAN", "exportBackend 只接受 ffmpeg 或 concat")
    if backend == "concat":
        return await runtime._compose_episode_active(plan, execution, None)
    async with execution_cancel(execution) as cancel:
        return await runtime._compose_episode_active(plan, execution, cancel)

async def _compose_episode_active(
    runtime, plan: dict[str, Any], execution: PackageExecution, cancel: asyncio.Event | None,
) -> dict[str, Any]:
    if plan.get("planOnly") is True:
        return await _export_editing_plan_only(runtime, plan, execution)
    backend = plan.get("exportBackend", "concat")
    if not isinstance(backend, str) or backend not in ("ffmpeg", "concat"):
        raise ApiError(400, "INVALID_EXPORT_PLAN", "exportBackend 只接受 ffmpeg 或 concat")
    fallback_reason: str | None = None
    if backend == "concat":
        timeout_reason = "concat_timeout"
        commit = concat_backend.ExportCommit()

        async def export() -> dict[str, Any]:
            nonlocal timeout_reason
            segments = await runtime._episode_segments(plan, execution)
            feature = concat_backend.unsupported_feature(plan)
            if feature is not None:
                raise concat_backend.ConcatBackendError(f"unsupported_feature:{feature}")
            timeout_reason = "concat_busy"
            async with runtime._concat_lock:
                timeout_reason = "concat_timeout"
                return await runtime._concat_export(plan, execution, segments, commit=commit)

        try:
            if execution.is_cancel_requested is not None and execution.is_cancel_requested():
                raise asyncio.CancelledError()
            return await concat_backend.with_deadline(
                export(), _COMPOSE_TIMEOUT_SECONDS, execution.is_cancel_requested, commit=commit,
            )
        except TimeoutError:
            fallback_reason = timeout_reason
        except concat_backend.ConcatBackendError as error:
            fallback_reason = error.reason
        if execution.is_cancel_requested is not None and execution.is_cancel_requested():
            raise asyncio.CancelledError()
        if plan.get("exportBackendFallback") is False:
            status = (400 if fallback_reason.startswith("unsupported_feature:") else
                      504 if fallback_reason == "concat_timeout" else
                      503 if fallback_reason in ("concat_unavailable", "concat_busy") else 502)
            raise ApiError(status, "PACKAGE_COMPOSITION_FAILED", f"Concat 导出失败：{fallback_reason}")

    if cancel is None:
        async with execution_cancel(execution) as fallback_cancel:
            return await runtime._compose_episode_ffmpeg_result(plan, execution, fallback_cancel, fallback_reason)
    return await runtime._compose_episode_ffmpeg_result(plan, execution, cancel, fallback_reason)

async def _compose_episode_ffmpeg_result(
    runtime, plan: dict[str, Any], execution: PackageExecution, cancel: asyncio.Event, fallback_reason: str | None,
) -> dict[str, Any]:
    result = await runtime._compose_episode_ffmpeg(plan, execution, cancel)
    target = runtime._export_path(execution.package_run_id, _EPISODE_FILENAME)
    editing_receipt = result.get("editingPlan") or {}
    try:
        edit_result = concat_backend.write_edit_result(
            target, result["url"], backend="ffmpeg", plan_schema=editing_receipt.get("schema"),
            plan_sha256=editing_receipt.get("sha256"), probe=(result.get("qc") or {}).get("probe") or {},
            result_fields={key: result[key] for key in ("audioLimiter", "effectiveJCutSec", "effectiveLCutSec")
                           if key in result} | ({"fallbackReason": fallback_reason} if fallback_reason else {}),
        )
    except (OSError, ValueError) as error:
        raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", "无法写入成片编辑回执") from error
    return {**result, "exportBackend": "ffmpeg", "editResult": edit_result,
            **({"fallbackReason": fallback_reason} if fallback_reason is not None else {})}

async def _episode_segments(runtime, plan: dict[str, Any], execution: PackageExecution) -> list[dict[str, Any]]:
    parent = await runtime._packages.get_package_run(execution.package_run_id)
    if parent is None or parent.package_id != execution.package_id or parent.owner_user_id != execution.owner_user_id:
        raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行不存在")
    if plan.get("generateSfx") is True or any(isinstance(t, dict) and (t.get("generate") is True or (not t.get("audio") and t.get("prompt"))) for t in plan.get("sfxTracks", [])):
        raise ApiError(400, "AUTO_SFX_UNSUPPORTED", "没有独立SFX provider，仅支持用户提供音效")
    segments = plan.get("segments")
    if not isinstance(segments, list) or not 1 <= len(segments) <= _COMPOSE_SEGMENT_LIMIT:
        raise ApiError(400, "INVALID_EXPORT_PLAN", f"需要 1 至 {_COMPOSE_SEGMENT_LIMIT} 个已完成分段")
    return segments

async def _resolve_episode_clips(
    runtime, segments: list[dict[str, Any]], execution: PackageExecution, work_dir: Path,
) -> list[tuple[Path, dict[str, Any]]]:
    clip_entries: list[tuple[Path, dict[str, Any]]] = []
    for seg_idx, segment in enumerate(segments):
        run_id = segment.get("runId") if isinstance(segment, dict) else None
        if not isinstance(run_id, str) or not run_id:
            raise ApiError(400, "INVALID_EXPORT_PLAN", "分段缺少运行 ID")
        try:
            run = await runtime._runs.get_run(run_id, owner_scope=execution.owner_user_id)
        except ApiError as error:
            if error.status_code == 404:
                raise ApiError(404, "OBJECT_NOT_FOUND", "分段运行不存在") from error
            raise
        pkg_run = await runtime._packages.get_package_run(run.packageRunId) if run.packageRunId else None
        if (run.status != "completed" or run.ownerUserId != execution.owner_user_id or pkg_run is None
                or pkg_run.package_id != execution.package_id or pkg_run.owner_user_id != execution.owner_user_id):
            raise ApiError(404, "OBJECT_NOT_FOUND", "分段运行不存在")
        approved: list[Path] = []
        for output in runtime._outputs(run):
            if output["type"] != "video_list":
                continue
            for url in output["value"]:
                path = runtime._archive_file(url, run.runId, "video")
                if path is not None and path.suffix.lower() == ".mp4":
                    approved.append(path)
        listed = segment.get("files")
        chosen: list[Path] = []
        if isinstance(listed, list) and listed:
            for file_idx, url in enumerate(listed):
                asset_match = _ASSET_MEDIA_URL.fullmatch(url) if isinstance(url, str) else None
                if asset_match is not None:
                    asset_path = await runtime._materialize_story_media(
                        {"assetId": asset_match.group(1), "assetVersion": int(asset_match.group(2))},
                        "video", execution, work_dir, f"seg-asset-{seg_idx}-{file_idx}",
                    )
                    if asset_path not in chosen:
                        chosen.append(asset_path)
                    continue
                path = runtime._archive_file(url, run.runId, "video") if isinstance(url, str) else None
                if path is None or path not in approved:
                    raise ApiError(404, "OBJECT_NOT_FOUND", "分段视频不是已归档产物")
                if path not in chosen:
                    chosen.append(path)
        else:
            chosen = list(dict.fromkeys(approved))
        if not chosen:
            raise ApiError(404, "OBJECT_NOT_FOUND", "分段没有已归档的 MP4 视频")
        for path in chosen:
            clip_entries.append((path, segment))
    return clip_entries

async def _concat_export(
    runtime, plan: dict[str, Any], execution: PackageExecution, segments: list[dict[str, Any]],
    *, commit: concat_backend.ExportCommit | None = None,
) -> dict[str, Any]:
    target = runtime._export_path(execution.package_run_id, _EPISODE_FILENAME)
    target.parent.mkdir(parents=True, exist_ok=True)
    url = f"/api/v1/self/packages/{execution.package_id}/runs/{execution.package_run_id}/export"
    clip_entries: list[tuple[Path, dict[str, Any]]] = []

    async def prepare_plan(
        project_target: Path, root: Path, entries: list[tuple[Path, dict[str, Any]]] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        try:
            receipt = await runtime._write_editing_plan_receipt(
                plan, execution, entries if entries is not None else clip_entries, project_target, url,
                bgm_path=None, sfx_specs=[], dub_specs=[],
                keep_original_audio=True, original_volume=1.0, bgm_volume=0.22, audio_limiter=False,
                allowed_root=root, concat_captions=True, media_copy=concat_backend.copy_media,
            )
            return json.loads((project_target.parent / _EDITING_PLAN_FILENAME).read_bytes()), receipt
        except ApiError as error:
            if error.code != "INVALID_EDITING_PLAN":
                reason = "concat_timeout" if error.status_code == 504 else "concat_failed:editing_plan_probe_failed"
                raise concat_backend.ConcatBackendError(reason) from error
            feature = "canvas_mismatch" if "match the canvas" in error.message else "editing_plan_invalid"
            raise concat_backend.ConcatBackendError(f"unsupported_feature:{feature}") from error
        except (OSError, ValueError) as error:
            raise concat_backend.ConcatBackendError("unsupported_feature:editing_plan_invalid") from error

    async def build_plan(project_target: Path, root: Path) -> dict[str, Any]:
        nonlocal clip_entries
        clip_entries = await runtime._resolve_episode_clips(segments, execution, root)
        editing_plan, _receipt = await prepare_plan(project_target, root)
        return editing_plan

    async def prepare_publication(
        editing_plan: dict[str, Any], root: Path,
    ) -> tuple[list[tuple[Path, Path]], dict[str, Any]]:
        if plan.get("emitEditingPlan") is not True:
            return [], {}
        try:
            persistent_target = root / "persistent" / _EPISODE_FILENAME
            by_id = {media["id"]: media for media in editing_plan["media"]}
            frozen_entries = [(Path(by_id[clip["media"]]["path"]), {
                "trimStart": clip.get("sourceIn", 0), "trimEnd": clip["sourceOut"],
            }) for clip in editing_plan["clips"]]
            persistent_plan, receipt = await prepare_plan(persistent_target, root, frozen_entries)
            persistent_plan["project"]["dir"] = str(target.parent.resolve())
            artifacts: list[tuple[Path, Path]] = []
            for media in persistent_plan["media"]:
                staged = Path(media["path"])
                destination = target.parent / _EDITING_MEDIA_DIR / staged.name
                media["path"] = str(destination.resolve())
                artifacts.append((staged, destination))
            staged_plan = persistent_target.parent / _EDITING_PLAN_FILENAME
            staged_plan.write_bytes(canonical_json_bytes(persistent_plan))
            artifacts.append((staged_plan, target.parent / _EDITING_PLAN_FILENAME))
            plan_receipt = {
                **receipt, "sha256": editing_plan_sha256(persistent_plan),
                "warnings": receipt["warnings"],
            }
            if plan.get("emitOtio") is True:
                staged_otio = persistent_target.parent / OTIO_FILENAME
                _otio_dest, otio_sha = write_otio_atomic(persistent_plan, staged_otio)
                artifacts.append((staged_otio, target.parent / OTIO_FILENAME))
                plan_receipt["otio"] = {
                    "url": f"{url}?{urlencode({'file': OTIO_FILENAME})}",
                    "schema": OTIO_SCHEMA,
                    "sha256": otio_sha,
                }
            return artifacts, {"editingPlan": plan_receipt}
        except ApiError as error:
            reason = "concat_timeout" if error.status_code == 504 else "concat_failed:editing_plan_probe_failed"
            raise concat_backend.ConcatBackendError(reason) from error
        except (ValueError, KeyError, TypeError) as error:
            raise concat_backend.ConcatBackendError("unsupported_feature:editing_plan_invalid") from error
        except OSError as error:
            raise concat_backend.ConcatBackendError("concat_failed:editing_plan_io") from error

    async def finalize_output(
        output: Path, editing_plan: dict[str, Any], work_dir: Path, probe: dict[str, Any],
    ) -> dict[str, Any]:
        return await _finalize_concat_audio_tail(runtime, output, editing_plan, work_dir, probe)

    return await concat_backend.export_episode(
        target, url, build_plan, runtime._probe_media_info, timeout_seconds=_COMPOSE_TIMEOUT_SECONDS,
        is_cancel_requested=execution.is_cancel_requested, qc_output=runtime._run_video_qc,
        finalize_output=finalize_output,
        prepare_publication=prepare_publication, commit=commit,
    )

async def _compose_episode_ffmpeg(
    runtime, plan: dict[str, Any], execution: PackageExecution, cancel: asyncio.Event,
) -> dict[str, Any]:
    segments = await runtime._episode_segments(plan, execution)
    # Support owner-scoped video assets (e.g. stitched per-panel segment MP4s)
    target = runtime._export_path(execution.package_run_id, _EPISODE_FILENAME)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".part")
    work_dir = target.parent / f".nle-{uuid4().hex[:8]}"
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        clip_entries = await runtime._resolve_episode_clips(segments, execution, work_dir)

        if plan.get("emitEditingPlan") is True:
            await runtime._preflight_editing_plan_media(clip_entries)

        paths = [p for p, _ in clip_entries]
        ffmpeg = await runtime._ffmpeg_path()
        url = f"/api/v1/self/packages/{execution.package_id}/runs/{execution.package_run_id}/export"

        if not needs_nle_pipeline(plan) and not any(
            isinstance(seg, dict) and (seg.get("audioMode") or seg.get("audioTicket") or seg.get("requiresDialogue"))
            for seg in segments
        ):
            list_path = target.with_name("concat.txt")
            list_path.write_text(
                "".join(f"file '{path.as_posix().replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'\n" for path in paths),
                encoding="utf-8",
            )
            try:
                code, _stdout, stderr = await run_process(
                    [ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
                     "-c", "copy", "-movflags", "+faststart", "-f", "mp4", str(temp)],
                    cwd=target.parent, timeout_seconds=_COMPOSE_TIMEOUT_SECONDS, cancel_event=cancel,
                )
                if code != 0 or not temp.is_file() or temp.stat().st_size <= 0:
                    detail = stderr.decode("utf-8", "replace")[-300:]
                    raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", f"ffmpeg 合成失败：{detail or code}")
                with temp.open("rb") as handle:
                    head = handle.read(12)
                if b"ftyp" not in head:
                    raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", "ffmpeg 输出不是有效的 MP4")
                os.replace(temp, target)
            finally:
                temp.unlink(missing_ok=True)
                list_path.unlink(missing_ok=True)
            result = {"url": url, "segments": len(paths), "mode": "concat_copy", "audioLimiter": False,
                      "effectiveJCutSec": [0] * len(paths), "effectiveLCutSec": [0] * len(paths)}
            if plan.get("emitEditingPlan") is True:
                result["editingPlan"] = await runtime._write_editing_plan_receipt(
                    plan,
                    execution,
                    clip_entries,
                    target,
                    url,
                    bgm_path=None,
                    sfx_specs=[],
                    dub_specs=[],
                    keep_original_audio=plan.get("keepOriginalAudio") is not False,
                    original_volume=(
                        float(plan.get("originalVolume"))
                        if isinstance(plan.get("originalVolume"), (int, float))
                        else 1.0
                    ),
                    bgm_volume=0.22,
                    audio_limiter=False,
                    emit_otio=(plan.get("emitOtio") is True),
                )
            return result
        clip_specs: list[EpisodeClipSpec] = []
        effective_clip_entries: list[tuple[Path, dict[str, Any]]] = []
        resolved_clip_spans: dict[str, tuple[float, float]] = {}
        resolved_clip_media: dict[str, tuple[Path, bool, float, float, float, str | None]] = {}
        mixed_spans: list[tuple[float, float]] = []
        required_dub_spans: list[tuple[str, float, float]] = []
        clip_audio: list[dict[str, Any]] = []
        elapsed = 0.0
        canvas_w = 720
        canvas_h = 1280
        canvas_fps = 24.0
        first_probed = False
        for path, meta in clip_entries:
            probe = await runtime._probe_media_info(path)
            qc_probe = parse_video_qc_output("", probe).get("probe", {}) if probe else {}
            dur = float(qc_probe.get("durationSec") or 0.0)
            if dur <= 0:
                try:
                    dur = await runtime._probe_audio_duration(path)
                except Exception:
                    dur = 5.0
            if not first_probed and qc_probe.get("width") and qc_probe.get("height"):
                canvas_w = int(qc_probe["width"])
                canvas_h = int(qc_probe["height"])
                if qc_probe.get("fps"):
                    canvas_fps = float(qc_probe["fps"])
                first_probed = True
            trim_start = float(meta["trimStart"]) if isinstance(meta.get("trimStart"), (int, float)) else None
            trim_end = float(meta["trimEnd"]) if isinstance(meta.get("trimEnd"), (int, float)) else None
            if trim_end is None and isinstance(meta.get("durationSec"), (int, float)) and float(meta["durationSec"]) > 0:
                trim_end = (trim_start or 0.0) + float(meta["durationSec"])
            j_cut = float(meta["jCutSec"]) if isinstance(meta.get("jCutSec"), (int, float)) else 0.0
            l_cut = float(meta["lCutSec"]) if isinstance(meta.get("lCutSec"), (int, float)) else 0.0
            actual_has_audio = bool(qc_probe.get("hasAudio", False))
            audio_mode = meta.get("audioMode")
            ticket = meta.get("audioTicket")
            verified_mixed = False
            receipt = None
            if audio_mode == "native" and not actual_has_audio:
                raise ApiError(400, "H3_NATIVE_AUDIO_MISSING", "native 段必须是 ffprobe 实测含音轨的资产")
            if ticket:
                receipt = await verify_mixed_clip(runtime, execution, ticket, path, int(actual_has_audio))
                verified_mixed = True
            elif meta.get("mixedAudioVerified") is True:
                raise ApiError(400, "AUDIO_TICKET_MISSING", "客户端 mixedAudioVerified 不能代替后端票据")
            elif audio_mode == "external":
                raise ApiError(400, "AUDIO_TICKET_MISSING", "external 段缺少后端 mixed 票据")
            elif audio_mode == "silent" and actual_has_audio:
                raise ApiError(400, "H3_RAW_AUDIO_PRESENT", "silent 段必须是无声资产")
            effective_meta = dict(meta)
            if verified_mixed and meta.get("autoTrimSpeechTail") is True and meta.get("explicitTrim") is not True and actual_has_audio:
                speech_end = await detect_speech_end(ffmpeg, path, dur, cancel)
                tail_pad = max(0.05, min(1.5, float(meta.get("voiceTailPadSec") or 0.20)))
                speech_target = round(max(0.8, speech_end + tail_pad), 3)
                if dur > speech_target + 0.08 and speech_target < dur:
                    if trim_end is None or speech_target < trim_end:
                        trim_end = speech_target
                        effective_meta["trimStart"] = trim_start or 0.0
                        effective_meta["trimEnd"] = trim_end
                        effective_meta["durationSec"] = round(max(0.1, trim_end - (trim_start or 0.0)), 3)
            clip_start = elapsed
            clip_end = elapsed + max(0.1, min(trim_end if trim_end is not None else dur, dur) - (trim_start or 0.0))
            elapsed = clip_end
            seg_key = str(meta.get("segment") or "").strip()
            if seg_key and seg_key not in resolved_clip_spans:
                resolved_clip_spans[seg_key] = (clip_start, clip_end)
                resolved_clip_media[seg_key] = (
                    path,
                    actual_has_audio,
                    dur,
                    trim_start or 0.0,
                    min(trim_end, dur) if trim_end is not None else dur,
                    str(audio_mode) if audio_mode is not None else None,
                )
            effective_clip_entries.append((path, effective_meta))
            if verified_mixed and receipt.get("dialogueFingerprint"):
                mixed_spans.append((clip_start, clip_end))
            if not verified_mixed and meta.get("requiresDialogue") is True:
                required_dub_spans.append((str(meta.get("segment") or "raw"), clip_start, clip_end))
            clip_audio.append({
                "segment": meta.get("segment"),
                "mode": "mixed" if verified_mixed else ("native" if audio_mode == "native" else ("raw" if audio_mode == "raw" else "legacy")),
                "keepOriginalAudio": bool(actual_has_audio and (verified_mixed or audio_mode in (None, "native"))),
                "mutedOriginal": bool(actual_has_audio and audio_mode in {"raw", "silent"}),
                "fingerprint": receipt.get("dialogueFingerprint") if receipt else None,
                "dialogueAudio": int(actual_has_audio if verified_mixed else 0),
            })
            clip_specs.append(
                EpisodeClipSpec(
                    path=path,
                    duration_sec=dur,
                    has_audio=actual_has_audio if verified_mixed or audio_mode in (None, "native") else False,
                    trim_start=trim_start,
                    trim_end=trim_end,
                    j_cut_sec=max(0.0, j_cut),
                    l_cut_sec=max(0.0, l_cut),
                    keep_audio=True if verified_mixed or audio_mode == "native" else (False if audio_mode in {"raw", "silent"} else None),
                )
            )
        req_w = plan.get("targetWidth")
        req_h = plan.get("targetHeight")
        if (
            isinstance(req_w, (int, float))
            and isinstance(req_h, (int, float))
            and int(req_w) >= 64
            and int(req_h) >= 64
        ):
            canvas_w = max(64, min(4096, int(req_w) - (int(req_w) % 2)))
            canvas_h = max(64, min(4096, int(req_h) - (int(req_h) % 2)))
        raw_overlays = plan.get("overlays") if isinstance(plan.get("overlays"), list) else []
        capped_overlays = [
            item for item in raw_overlays[:_COMPOSE_OVERLAY_LIMIT]
            if isinstance(item, dict) and str(item.get("text") or "").strip()
        ]
        auto_groups: dict[str, list[tuple[int, dict[str, Any]]]] = {}
        for ov_idx, item in enumerate(capped_overlays):
            if item.get("autoSegmentSubtitle") is True:
                seg_id = str(item.get("segment") or "").strip()
                if seg_id and seg_id in resolved_clip_spans:
                    auto_groups.setdefault(seg_id, []).append((ov_idx, item))
        aligned_auto_spans: dict[int, tuple[float, float]] = {}
        for seg_id, group in auto_groups.items():
            c_start, c_end = resolved_clip_spans[seg_id]
            clip_info = resolved_clip_media.get(seg_id)
            lead_in = max(0.0, min(1.5, float(group[0][1].get("leadInSec") or 0.0)))
            has_hints = any(
                isinstance(it.get("hintStartSec"), (int, float)) and isinstance(it.get("hintEndSec"), (int, float))
                for _oi, it in group
            )
            should_probe_islands = (
                clip_info is not None
                and clip_info[1]
                and (len(group) > 1 or has_hints or clip_info[5] == "native")
            )
            if should_probe_islands and clip_info is not None:
                c_path, _has_a, raw_dur, t_s, t_e, _am = clip_info
                islands = await detect_speech_intervals(
                    ffmpeg, c_path, raw_dur, cancel, trim_start=t_s, trim_end=t_e,
                )
                slots = align_subtitle_slots(
                    c_start, c_end, [it for _oi, it in group], islands, lead_in_sec=lead_in,
                )
                for (ov_idx, _it), slot_pair in zip(group, slots, strict=True):
                    aligned_auto_spans[ov_idx] = slot_pair
            elif has_hints:
                slots = align_subtitle_slots(
                    c_start, c_end, [it for _oi, it in group], None, lead_in_sec=lead_in,
                )
                for (ov_idx, _it), slot_pair in zip(group, slots, strict=True):
                    aligned_auto_spans[ov_idx] = slot_pair
            else:
                eff_start = min(c_end - 0.1, c_start + lead_in) if lead_in > 0 else c_start
                count = max(1, len(group))
                span_dur = max(0.2, c_end - eff_start)
                slot = span_dur / count
                for pos, (ov_idx, _it) in enumerate(group):
                    if count == 1:
                        st = eff_start
                        en = max(eff_start + 0.1, c_end - 0.05)
                    else:
                        st = eff_start + pos * slot
                        en = max(st + 0.1, eff_start + (pos + 1) * slot - 0.05)
                    aligned_auto_spans[ov_idx] = (st, en)
        overlay_specs: list[EpisodeOverlaySpec] = []
        for ov_idx, item in enumerate(capped_overlays):
            txt = str(item.get("text") or "").strip()
            st = float(item.get("startSec") or 0.0)
            en = float(item.get("endSec") or (st + 2.5))
            if ov_idx in aligned_auto_spans:
                st, en = aligned_auto_spans[ov_idx]
            overlay_specs.append(
                EpisodeOverlaySpec(
                    kind=str(item.get("type") or "text"),
                    text=txt,
                    start_sec=max(0.0, st),
                    end_sec=max(st + 0.1, en),
                    position=str(item.get("position") or "bottom"),
                    font_size=int(item["fontSize"]) if isinstance(item.get("fontSize"), (int, float)) else None,
                    color=str(item.get("color")).strip() if isinstance(item.get("color"), str) and item.get("color").strip() else None,
                    bold=bool(item.get("bold")),
                    border_w=int(item["borderW"]) if isinstance(item.get("borderW"), (int, float)) else None,
                    box=bool(item.get("box")),
                    line_height_ratio=float(item["lineHeightRatio"]) if isinstance(item.get("lineHeightRatio"), (int, float)) else None,
                    y_percent=float(item["yPercent"]) if isinstance(item.get("yPercent"), (int, float)) else None,
                    x_align=str(item.get("xAlign")).strip() if isinstance(item.get("xAlign"), str) and item.get("xAlign").strip() else None,
                    max_lines=int(item["maxLines"]) if isinstance(item.get("maxLines"), (int, float)) else None,
                    border_color=str(item.get("borderColor")).strip() if isinstance(item.get("borderColor"), str) and item.get("borderColor").strip() else None,
                )
            )

        bgm_path: Path | None = None
        bgm_source = None
        if plan.get("bgmAudio"):
            bgm_path = await runtime._materialize_story_media(plan["bgmAudio"], "audio", execution, work_dir, "bgm")
            bgm_source = await audio_source_info(runtime, plan["bgmAudio"], bgm_path, execution, purpose="bgm")
        sfx_specs: list[EpisodeSfxSpec] = []
        sfx_sources = []
        raw_sfx = plan.get("sfxTracks") if isinstance(plan.get("sfxTracks"), list) else []
        for idx, item in enumerate(raw_sfx[:_COMPOSE_SFX_LIMIT]):
            if not isinstance(item, dict) or not item.get("audio"):
                continue
            sfx_file = await runtime._materialize_story_media(item["audio"], "audio", execution, work_dir, f"sfx-{idx}")
            sfx_sources.append(await audio_source_info(runtime, item["audio"], sfx_file, execution, purpose="sfx"))
            sfx_specs.append(
                EpisodeSfxSpec(
                    path=sfx_file,
                    start_sec=max(0.0, float(item.get("startSec") or 0.0)),
                    volume=float(item.get("volume")) if isinstance(item.get("volume"), (int, float)) else 0.85,
                )
            )

        fx_specs: list[EpisodeFxSpec] = []
        raw_fx = plan.get("fxEvents") if isinstance(plan.get("fxEvents"), list) else []
        for item in raw_fx[:_COMPOSE_FX_LIMIT]:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("type") or item.get("kind") or "").strip().lower()
            if kind not in ("shake", "flash_white", "flash_black", "punch_zoom"):
                continue
            fx_specs.append(
                EpisodeFxSpec(
                    kind=kind,
                    start_sec=max(0.0, float(item.get("startSec") or 0.0)),
                    duration_sec=max(0.06, float(item.get("durationSec") or 0.25)),
                    intensity=float(item.get("intensity")) if isinstance(item.get("intensity"), (int, float)) else 1.0,
                )
            )

        dub_specs: list[EpisodeDubSpec] = []
        dub_spans: list[tuple[float, float]] = []
        raw_dub = plan.get("dubTracks") if isinstance(plan.get("dubTracks"), list) else []
        for idx, item in enumerate(raw_dub[:_COMPOSE_DUB_LIMIT]):
            if not isinstance(item, dict) or not item.get("audio"):
                continue
            dub_file = await runtime._materialize_story_media(item["audio"], "audio", execution, work_dir, f"dub-{idx}")
            dub_dur = await runtime._probe_audio_duration(dub_file)
            start = float(item.get("startSec") or 0.0)
            total = sum(max(0.1, min(c.trim_end if c.trim_end is not None else c.duration_sec, c.duration_sec) - (c.trim_start or 0.0)) for c in clip_specs)
            if not math.isfinite(start) or start < 0 or start + dub_dur > total + 1 / 48000:
                raise ApiError(400, "DIALOGUE_AUDIO_TOO_LONG", "配音真实时长超出整集时间轴，禁止截断")
            declared = item.get("durationSec")
            if isinstance(declared, (int, float)) and declared + 1 / 48000 < dub_dur:
                raise ApiError(400, "DIALOGUE_AUDIO_TOO_LONG", "durationSec 不能截短完整配音")
            if any(start < end and start + dub_dur > begin for begin, end in mixed_spans):
                raise ApiError(400, "DUPLICATE_DIALOGUE", "配音与已混对白段时间重叠，禁止重复叠同段对白")
            volume = float(item.get("volume")) if isinstance(item.get("volume"), (int, float)) else 1.0
            if math.isfinite(volume) and volume > 0:
                dub_spans.append((start, start + dub_dur))
            dub_specs.append(
                EpisodeDubSpec(
                    path=dub_file,
                    start_sec=max(0.0, float(item.get("startSec") or 0.0)),
                    duration_sec=dub_dur,
                    volume=volume,
                    replace_mode=str(item.get("replaceMode") or "mute_original").strip().lower(),
                )
            )
        # requiresDialogue means the full trimmed clip needs dub coverage.
        # Measure the union of audible-gain file spans; allow at most one
        # output frame (capped at 50ms), not a brief overlap or repeated gaps.
        tolerance = min(0.05, 1 / max(1.0, canvas_fps))
        for label, begin, end in required_dub_spans:
            cursor, uncovered = begin, 0.0
            for dub_start, dub_end in sorted(dub_spans):
                if dub_end <= cursor or dub_start >= end:
                    continue
                uncovered += max(0.0, max(begin, dub_start) - cursor)
                cursor = max(cursor, min(end, dub_end))
            uncovered += max(0.0, end - cursor)
            if uncovered > tolerance + 1 / 48000:
                code = "DIALOGUE_AUDIO_INCOMPLETE" if dub_specs else "DIALOGUE_AUDIO_MISSING"
                raise ApiError(400, code, f"raw 段 {label} 完整 dub 未覆盖 {uncovered:.6f}s（容差 {tolerance:.6f}s）")

        keep_orig = plan.get("keepOriginalAudio") is not False
        orig_vol = float(plan.get("originalVolume")) if isinstance(plan.get("originalVolume"), (int, float)) else 1.0
        bgm_vol = float(plan.get("bgmVolume")) if isinstance(plan.get("bgmVolume"), (int, float)) else 0.22
        audio_limiter = plan.get("audioLimiter") is not False
        raw_room_tone = str(plan.get("roomTone") or "none").strip().lower()
        room_tone = raw_room_tone if raw_room_tone in {"quiet_room", "night_exterior", "tension_drone"} else "none"

        if audio_limiter and keep_orig and len(clip_specs) > 1:
            for c_idx, spec in enumerate(clip_specs):
                if not spec.has_audio or spec.keep_audio is False:
                    continue
                vol_stats = await detect_clip_volume(ffmpeg, spec.path, cancel)
                if not vol_stats or vol_stats["mean_db"] < -32.0:
                    continue
                desired = -20.5 - vol_stats["mean_db"]
                if desired > 0.0:
                    peak_headroom = -1.2 - vol_stats["max_db"]
                    gain_db = max(0.0, min(desired, peak_headroom))
                else:
                    gain_db = desired
                gain_db = round(max(-4.5, min(4.5, gain_db)), 2)
                if abs(gain_db) >= 0.05:
                    clip_specs[c_idx] = dataclass_replace(spec, gain_db=gain_db)
                    clip_audio[c_idx]["gainDb"] = gain_db

        use_audio_xfade = 0.04 if (len(clip_specs) > 1 and any(c.has_audio for c in clip_specs)) else 0.0
        cmd, est_dur = build_episode_ffmpeg_args(
            ffmpeg=ffmpeg,
            clips=clip_specs,
            output_path=temp,
            width=canvas_w,
            height=canvas_h,
            fps=canvas_fps,
            overlays=overlay_specs,
            fx_events=fx_specs,
            keep_original_audio=keep_orig,
            original_volume=orig_vol,
            bgm_path=bgm_path,
            bgm_volume=bgm_vol,
            sfx_tracks=sfx_specs,
            dub_tracks=dub_specs,
            audio_limiter=audio_limiter,
            room_tone=room_tone,
            audio_crossfade_sec=use_audio_xfade,
            font_path=resolve_cjk_font_path(),
            filter_script_path=work_dir / "episode_filter.ffscript",
            scale_mode="cover" if str(plan.get("scaleMode") or "").strip().lower() == "cover" else "contain",
        )
        code, _stdout, stderr = await run_process(
            cmd, cwd=work_dir, timeout_seconds=_COMPOSE_TIMEOUT_SECONDS, cancel_event=cancel,
        )
        if code != 0 or not temp.is_file() or temp.stat().st_size <= 0:
            detail = stderr.decode("utf-8", "replace")[-400:]
            raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", f"ffmpeg 精剪合成失败：{detail or code}")
        with temp.open("rb") as handle:
            head = handle.read(12)
        if b"ftyp" not in head:
            raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", "ffmpeg 输出不是有效的 MP4")
        os.replace(temp, target)
        qc = await runtime._run_video_qc(target, work_dir)
        editing_receipt = None
        if plan.get("emitEditingPlan") is True:
            receipt_plan = plan
            if aligned_auto_spans:
                receipt_overlays = []
                for ov_idx, item in enumerate(capped_overlays):
                    if ov_idx in aligned_auto_spans:
                        al_st, al_en = aligned_auto_spans[ov_idx]
                        receipt_overlays.append({
                            **item,
                            "startSec": round(al_st, 3),
                            "endSec": round(al_en, 3),
                        })
                    else:
                        receipt_overlays.append(item)
                receipt_plan = {**plan, "overlays": receipt_overlays}
            editing_receipt = await runtime._write_editing_plan_receipt(
                receipt_plan,
                execution,
                effective_clip_entries,
                target,
                url,
                bgm_path=bgm_path,
                sfx_specs=sfx_specs,
                dub_specs=dub_specs,
                keep_original_audio=keep_orig,
                original_volume=orig_vol,
                bgm_volume=bgm_vol,
                audio_limiter=audio_limiter,
                emit_otio=(plan.get("emitOtio") is True),
            )
    finally:
        temp.unlink(missing_ok=True)
        shutil.rmtree(work_dir, ignore_errors=True)

    return {
        "url": url,
        "segments": len(clip_specs),
        "mode": "nle_master",
        "durationSec": est_dur,
        "sfxCount": len(sfx_specs),
        "sfxSources": sfx_sources,
        "hasBgm": bgm_path is not None,
        **({"bgmSource": bgm_source} if bgm_source else {}),
        "fxCount": len(fx_specs),
        "dubCount": len(dub_specs),
        "clipAudio": clip_audio,
        "audioLimiter": audio_limiter,
        **({"roomTone": room_tone} if room_tone != "none" else {}),
        **effective_episode_audio_cuts(clip_specs, keep_original_audio=keep_orig, original_volume=orig_vol),
        **({"editingPlan": editing_receipt} if editing_receipt is not None else {}),
        **({"qc": qc} if qc is not None else {}),
    }


async def compose_episode_video_export(
    runtime: Any, plan: dict[str, Any], execution: PackageExecution,
) -> dict[str, Any]:
    return await _compose_episode(runtime, plan, execution)
