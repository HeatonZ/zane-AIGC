"""Episode composition and editing-plan receipt methods for PackageRuntime."""
from __future__ import annotations
from collections.abc import Awaitable
from collections.abc import Callable
from fractions import Fraction
import math
import re
from urllib.parse import urlencode

import asyncio
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import sys
import time
from typing import Any
from urllib.parse import quote, unquote
from uuid import uuid4

from backend.core.errors import ApiError
from backend.core.security import resolve_contained_path

from ..editing_plan import canonical_json_bytes, editing_plan_sha256, validate_editing_plan
from ..episode_compose import (
    EpisodeClipSpec,
    EpisodeDubSpec,
    EpisodeFxSpec,
    EpisodeOverlaySpec,
    EpisodeSfxSpec,
    effective_episode_audio_cuts,
    needs_nle_pipeline,
)
from ..segment_audio import audio_source_info, check_execution_cancel, execution_cancel
from ..service import PackageExecution
from .qc_and_storyboard import _flag_enabled, parse_video_qc_output


def _rt() -> Any:
    return sys.modules["backend.domains.packages.runtime"]


_ASSET_MEDIA_URL = re.compile(r"^/api/v1/(?:self/)?assets/([^/?#]+)/versions/(\d+)/media(?:\?.*)?$")

_COMPOSE_SEGMENT_LIMIT = 400
_COMPOSE_OVERLAY_LIMIT = 400
_COMPOSE_SFX_LIMIT = 100
_COMPOSE_FX_LIMIT = 150
_COMPOSE_DUB_LIMIT = 100
_EPISODE_FILENAME = "episode.mp4"
_EDITING_PLAN_SCHEMA = "zane.editing_plan/v1"
_EDITING_PLAN_FILENAME = "editing_plan_v1.json"
_EDITING_MEDIA_DIR = "editing_media"


class EpisodeComposeMixin:
    """Episode FFmpeg/concat assembly and editing-plan receipt support."""

    def _editing_plan_roots_warning(self, export_dir: Path, allowed_root: Path | None = None) -> str | None:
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

    async def _preflight_editing_plan_media(self, clip_entries: list[tuple[Path, dict[str, Any]]]) -> None:
        canvas: tuple[int, int] | None = None
        for source, _meta in clip_entries:
            try:
                info = await self._probe_editing_media(source, kind="video")
            except ValueError as error:
                raise ApiError(400, "INVALID_EDITING_PLAN", str(error)) from error
            current = (info["width"], info["height"])
            if canvas is None:
                canvas = current
            elif current != canvas:
                raise ApiError(400, "INVALID_EDITING_PLAN", "all video media must match the canvas resolution")

    @staticmethod
    def _editing_media_name(kind: str, index: int, source: Path, bundle: str) -> str:
        stem = re.sub(r"[^A-Za-z0-9_-]+", "-", source.stem).strip("-")[:60] or "media"
        suffix = source.suffix.lower()
        if re.fullmatch(r"\.[A-Za-z0-9]{1,10}", suffix) is None:
            suffix = ".bin"
        prefix = "media" if kind == "video" else "audio"
        return f"{prefix}-{index:02d}-{stem}-{bundle}{suffix}"

    async def _probe_editing_media(self, path: Path, *, kind: str) -> dict[str, Any]:
        probe = await self._probe_media_info(path)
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

    @staticmethod
    def _copy_editing_media(source: Path, destination: Path) -> str:
        digest = hashlib.sha256()
        with source.open("rb") as reader, destination.open("wb") as writer:
            while chunk := reader.read(1024 * 1024):
                digest.update(chunk)
                writer.write(chunk)
        return digest.hexdigest()

    async def _write_editing_plan_receipt(
        self,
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
        media_copy: Callable[[Path, Path], Awaitable[str]] | None = None,
    ) -> dict[str, Any]:
        export_dir = target.parent
        plan_path = export_dir / _EDITING_PLAN_FILENAME
        media_dir = export_dir / _EDITING_MEDIA_DIR
        staging = export_dir / f".editing-media-{uuid4().hex[:8]}"
        staging.mkdir(parents=True, exist_ok=False)
        created_final: list[Path] = []
        plan_existed = plan_path.exists()
        plan_written = False
        bundle = uuid4().hex[:8]
        try:
            warnings: list[str] = []
            root_warning = self._editing_plan_roots_warning(export_dir, allowed_root)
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
                    info = await self._probe_editing_media(source, kind="video")
                    probe_cache[resolved] = info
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
                    name = self._editing_media_name("video", media_index, source, bundle)
                    staged = staging / name
                    digest = await media_copy(source, staged) if media_copy is not None else self._copy_editing_media(source, staged)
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
                    audio_info = await self._probe_editing_media(source, kind="audio")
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
                    name = self._editing_media_name("audio", audio_index, source, bundle)
                    staged = staging / name
                    digest = await media_copy(source, staged) if media_copy is not None else self._copy_editing_media(source, staged)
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
                font_path = _rt().resolve_cjk_font_path()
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
                    style.update(_rt().concat_backend.shared_caption_style(raw_overlays, canvas))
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
            _rt().write_editing_plan_atomic(plan, plan_path)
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

    async def _compose_episode(self, plan: dict[str, Any], execution: PackageExecution) -> dict[str, Any]:
        backend = plan.get("exportBackend", "concat")
        if not isinstance(backend, str) or backend not in ("ffmpeg", "concat"):
            raise ApiError(400, "INVALID_EXPORT_PLAN", "exportBackend 只接受 ffmpeg 或 concat")
        if backend == "concat":
            return await self._compose_episode_active(plan, execution, None)
        async with execution_cancel(execution) as cancel:
            return await self._compose_episode_active(plan, execution, cancel)

    async def _compose_episode_active(
        self, plan: dict[str, Any], execution: PackageExecution, cancel: asyncio.Event | None,
    ) -> dict[str, Any]:
        backend = plan.get("exportBackend", "concat")
        if not isinstance(backend, str) or backend not in ("ffmpeg", "concat"):
            raise ApiError(400, "INVALID_EXPORT_PLAN", "exportBackend 只接受 ffmpeg 或 concat")
        fallback_reason: str | None = None
        if backend == "concat":
            timeout_reason = "concat_timeout"
            commit = _rt().concat_backend.ExportCommit()

            async def export() -> dict[str, Any]:
                nonlocal timeout_reason
                segments = await self._episode_segments(plan, execution)
                feature = _rt().concat_backend.unsupported_feature(plan)
                if feature is not None:
                    raise _rt().concat_backend.ConcatBackendError(f"unsupported_feature:{feature}")
                timeout_reason = "concat_busy"
                async with self._concat_lock:
                    timeout_reason = "concat_timeout"
                    return await self._concat_export(plan, execution, segments, commit=commit)

            try:
                if execution.is_cancel_requested is not None and execution.is_cancel_requested():
                    raise asyncio.CancelledError()
                return await _rt().concat_backend.with_deadline(
                    export(), _rt()._COMPOSE_TIMEOUT_SECONDS, execution.is_cancel_requested, commit=commit,
                )
            except TimeoutError:
                fallback_reason = timeout_reason
            except _rt().concat_backend.ConcatBackendError as error:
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
                return await self._compose_episode_ffmpeg_result(plan, execution, fallback_cancel, fallback_reason)
        return await self._compose_episode_ffmpeg_result(plan, execution, cancel, fallback_reason)

    async def _compose_episode_ffmpeg_result(
        self, plan: dict[str, Any], execution: PackageExecution, cancel: asyncio.Event, fallback_reason: str | None,
    ) -> dict[str, Any]:
        result = await self._compose_episode_ffmpeg(plan, execution, cancel)
        target = self._export_path(execution.package_run_id, _EPISODE_FILENAME)
        editing_receipt = result.get("editingPlan") or {}
        try:
            edit_result = _rt().concat_backend.write_edit_result(
                target, result["url"], backend="ffmpeg", plan_schema=editing_receipt.get("schema"),
                plan_sha256=editing_receipt.get("sha256"), probe=(result.get("qc") or {}).get("probe") or {},
                result_fields={key: result[key] for key in ("audioLimiter", "effectiveJCutSec", "effectiveLCutSec")
                               if key in result} | ({"fallbackReason": fallback_reason} if fallback_reason else {}),
            )
        except (OSError, ValueError) as error:
            raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", "无法写入成片编辑回执") from error
        return {**result, "exportBackend": "ffmpeg", "editResult": edit_result,
                **({"fallbackReason": fallback_reason} if fallback_reason is not None else {})}

    async def _episode_segments(self, plan: dict[str, Any], execution: PackageExecution) -> list[dict[str, Any]]:
        parent = await self._packages.get_package_run(execution.package_run_id)
        if parent is None or parent.package_id != execution.package_id or parent.owner_user_id != execution.owner_user_id:
            raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行不存在")
        if plan.get("generateSfx") is True or any(isinstance(t, dict) and (t.get("generate") is True or (not t.get("audio") and t.get("prompt"))) for t in plan.get("sfxTracks", [])):
            raise ApiError(400, "AUTO_SFX_UNSUPPORTED", "没有独立SFX provider，仅支持用户提供音效")
        segments = plan.get("segments")
        if not isinstance(segments, list) or not 1 <= len(segments) <= _COMPOSE_SEGMENT_LIMIT:
            raise ApiError(400, "INVALID_EXPORT_PLAN", f"需要 1 至 {_COMPOSE_SEGMENT_LIMIT} 个已完成分段")
        return segments

    async def _resolve_episode_clips(
        self, segments: list[dict[str, Any]], execution: PackageExecution, work_dir: Path,
    ) -> list[tuple[Path, dict[str, Any]]]:
        clip_entries: list[tuple[Path, dict[str, Any]]] = []
        for seg_idx, segment in enumerate(segments):
            run_id = segment.get("runId") if isinstance(segment, dict) else None
            if not isinstance(run_id, str) or not run_id:
                raise ApiError(400, "INVALID_EXPORT_PLAN", "分段缺少运行 ID")
            try:
                run = await self._runs.get_run(run_id, owner_scope=execution.owner_user_id)
            except ApiError as error:
                if error.status_code == 404:
                    raise ApiError(404, "OBJECT_NOT_FOUND", "分段运行不存在") from error
                raise
            pkg_run = await self._packages.get_package_run(run.packageRunId) if run.packageRunId else None
            if (run.status != "completed" or run.ownerUserId != execution.owner_user_id or pkg_run is None
                    or pkg_run.package_id != execution.package_id or pkg_run.owner_user_id != execution.owner_user_id):
                raise ApiError(404, "OBJECT_NOT_FOUND", "分段运行不存在")
            approved: list[Path] = []
            for output in self._outputs(run):
                if output["type"] != "video_list":
                    continue
                for url in output["value"]:
                    path = self._archive_file(url, run.runId, "video")
                    if path is not None and path.suffix.lower() == ".mp4":
                        approved.append(path)
            listed = segment.get("files")
            chosen: list[Path] = []
            if isinstance(listed, list) and listed:
                for file_idx, url in enumerate(listed):
                    asset_match = _ASSET_MEDIA_URL.fullmatch(url) if isinstance(url, str) else None
                    if asset_match is not None:
                        asset_path = await self._materialize_story_media(
                            {"assetId": asset_match.group(1), "assetVersion": int(asset_match.group(2))},
                            "video", execution, work_dir, f"seg-asset-{seg_idx}-{file_idx}",
                        )
                        if asset_path not in chosen:
                            chosen.append(asset_path)
                        continue
                    path = self._archive_file(url, run.runId, "video") if isinstance(url, str) else None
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
        self, plan: dict[str, Any], execution: PackageExecution, segments: list[dict[str, Any]],
        *, commit: _rt().concat_backend.ExportCommit | None = None,
    ) -> dict[str, Any]:
        target = self._export_path(execution.package_run_id, _EPISODE_FILENAME)
        target.parent.mkdir(parents=True, exist_ok=True)
        url = f"/api/v1/self/packages/{execution.package_id}/runs/{execution.package_run_id}/export"
        clip_entries: list[tuple[Path, dict[str, Any]]] = []

        async def prepare_plan(
            project_target: Path, root: Path, entries: list[tuple[Path, dict[str, Any]]] | None = None,
        ) -> tuple[dict[str, Any], dict[str, Any]]:
            try:
                receipt = await self._write_editing_plan_receipt(
                    plan, execution, entries if entries is not None else clip_entries, project_target, url,
                    bgm_path=None, sfx_specs=[], dub_specs=[],
                    keep_original_audio=True, original_volume=1.0, bgm_volume=0.22, audio_limiter=False,
                    allowed_root=root, concat_captions=True, media_copy=_rt().concat_backend.copy_media,
                )
                return json.loads((project_target.parent / _EDITING_PLAN_FILENAME).read_bytes()), receipt
            except ApiError as error:
                if error.code != "INVALID_EDITING_PLAN":
                    reason = "concat_timeout" if error.status_code == 504 else "concat_failed:editing_plan_probe_failed"
                    raise _rt().concat_backend.ConcatBackendError(reason) from error
                feature = "canvas_mismatch" if "match the canvas" in error.message else "editing_plan_invalid"
                raise _rt().concat_backend.ConcatBackendError(f"unsupported_feature:{feature}") from error
            except (OSError, ValueError) as error:
                raise _rt().concat_backend.ConcatBackendError("unsupported_feature:editing_plan_invalid") from error

        async def build_plan(project_target: Path, root: Path) -> dict[str, Any]:
            nonlocal clip_entries
            clip_entries = await self._resolve_episode_clips(segments, execution, root)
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
                return artifacts, {"editingPlan": {
                    **receipt, "sha256": editing_plan_sha256(persistent_plan),
                    "warnings": receipt["warnings"],
                }}
            except ApiError as error:
                reason = "concat_timeout" if error.status_code == 504 else "concat_failed:editing_plan_probe_failed"
                raise _rt().concat_backend.ConcatBackendError(reason) from error
            except (ValueError, KeyError, TypeError) as error:
                raise _rt().concat_backend.ConcatBackendError("unsupported_feature:editing_plan_invalid") from error
            except OSError as error:
                raise _rt().concat_backend.ConcatBackendError("concat_failed:editing_plan_io") from error

        return await _rt().concat_backend.export_episode(
            target, url, build_plan, self._probe_media_info, timeout_seconds=_rt()._COMPOSE_TIMEOUT_SECONDS,
            is_cancel_requested=execution.is_cancel_requested, qc_output=self._run_video_qc,
            prepare_publication=prepare_publication, commit=commit,
        )

    async def _compose_episode_ffmpeg(
        self, plan: dict[str, Any], execution: PackageExecution, cancel: asyncio.Event,
    ) -> dict[str, Any]:
        segments = await self._episode_segments(plan, execution)
        # Support owner-scoped video assets (e.g. stitched per-panel segment MP4s)
        target = self._export_path(execution.package_run_id, _EPISODE_FILENAME)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".part")
        work_dir = target.parent / f".nle-{uuid4().hex[:8]}"
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            clip_entries = await self._resolve_episode_clips(segments, execution, work_dir)

            if plan.get("emitEditingPlan") is True:
                await self._preflight_editing_plan_media(clip_entries)

            paths = [p for p, _ in clip_entries]
            ffmpeg = await self._ffmpeg_path()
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
                    code, _stdout, stderr = await _rt().run_process(
                        [ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
                         "-c", "copy", "-movflags", "+faststart", "-f", "mp4", str(temp)],
                        cwd=target.parent, timeout_seconds=_rt()._COMPOSE_TIMEOUT_SECONDS, cancel_event=cancel,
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
                    result["editingPlan"] = await self._write_editing_plan_receipt(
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
                    )
                return result
            clip_specs: list[EpisodeClipSpec] = []
            mixed_spans: list[tuple[float, float]] = []
            required_dub_spans: list[tuple[str, float, float]] = []
            clip_audio: list[dict[str, Any]] = []
            elapsed = 0.0
            canvas_w = 720
            canvas_h = 1280
            canvas_fps = 24.0
            first_probed = False
            for path, meta in clip_entries:
                probe = await self._probe_media_info(path)
                qc_probe = parse_video_qc_output("", probe).get("probe", {}) if probe else {}
                dur = float(qc_probe.get("durationSec") or 0.0)
                if dur <= 0:
                    try:
                        dur = await self._probe_audio_duration(path)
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
                if ticket:
                    receipt = await _rt().verify_mixed_clip(self, execution, ticket, path, int(actual_has_audio))
                    verified_mixed = True
                elif meta.get("mixedAudioVerified") is True:
                    raise ApiError(400, "AUDIO_TICKET_MISSING", "客户端 mixedAudioVerified 不能代替后端票据")
                elif audio_mode == "external":
                    raise ApiError(400, "AUDIO_TICKET_MISSING", "external 段缺少后端 mixed 票据")
                elif audio_mode == "silent" and actual_has_audio:
                    raise ApiError(400, "H3_RAW_AUDIO_PRESENT", "silent 段必须是无声资产")
                clip_start = elapsed
                clip_end = elapsed + max(0.1, min(trim_end if trim_end is not None else dur, dur) - (trim_start or 0.0))
                elapsed = clip_end
                if verified_mixed and receipt.get("dialogueFingerprint"):
                    mixed_spans.append((clip_start, clip_end))
                if not verified_mixed and meta.get("requiresDialogue") is True:
                    required_dub_spans.append((str(meta.get("segment") or "raw"), clip_start, clip_end))
                clip_audio.append({
                    "segment": meta.get("segment"), "mode": "mixed" if verified_mixed else ("raw" if audio_mode == "raw" else "legacy"),
                    "keepOriginalAudio": bool(actual_has_audio and (verified_mixed or audio_mode is None)),
                    "mutedOriginal": bool(actual_has_audio and audio_mode in {"raw", "silent"}),
                    "fingerprint": receipt.get("dialogueFingerprint") if receipt else None,
                    "dialogueAudio": int(actual_has_audio if verified_mixed else 0),
                })
                clip_specs.append(
                    EpisodeClipSpec(
                        path=path,
                        duration_sec=dur,
                        has_audio=actual_has_audio if verified_mixed or audio_mode is None else False,
                        trim_start=trim_start,
                        trim_end=trim_end,
                        j_cut_sec=max(0.0, j_cut),
                        l_cut_sec=max(0.0, l_cut),
                        keep_audio=True if verified_mixed else (False if audio_mode in {"raw", "silent"} else None),
                    )
                )
            raw_overlays = plan.get("overlays") if isinstance(plan.get("overlays"), list) else []
            overlay_specs: list[EpisodeOverlaySpec] = []
            for item in raw_overlays[:_COMPOSE_OVERLAY_LIMIT]:
                if not isinstance(item, dict):
                    continue
                txt = str(item.get("text") or "").strip()
                if not txt:
                    continue
                st = float(item.get("startSec") or 0.0)
                en = float(item.get("endSec") or (st + 2.5))
                overlay_specs.append(
                    EpisodeOverlaySpec(
                        kind=str(item.get("type") or "text"),
                        text=txt,
                        start_sec=max(0.0, st),
                        end_sec=max(st + 0.1, en),
                        position=str(item.get("position") or "bottom"),
                        font_size=int(item["fontSize"]) if isinstance(item.get("fontSize"), (int, float)) else None,
                        color=str(item["color"]).strip() if isinstance(item.get("color"), str) and item["color"].strip() else None,
                    )
                )

            bgm_path: Path | None = None
            bgm_source = None
            if plan.get("bgmAudio"):
                bgm_path = await self._materialize_story_media(plan["bgmAudio"], "audio", execution, work_dir, "bgm")
                bgm_source = await audio_source_info(self, plan["bgmAudio"], bgm_path, execution, purpose="bgm")
            sfx_specs: list[EpisodeSfxSpec] = []
            sfx_sources = []
            raw_sfx = plan.get("sfxTracks") if isinstance(plan.get("sfxTracks"), list) else []
            for idx, item in enumerate(raw_sfx[:_COMPOSE_SFX_LIMIT]):
                if not isinstance(item, dict) or not item.get("audio"):
                    continue
                sfx_file = await self._materialize_story_media(item["audio"], "audio", execution, work_dir, f"sfx-{idx}")
                sfx_sources.append(await audio_source_info(self, item["audio"], sfx_file, execution, purpose="sfx"))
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
                dub_file = await self._materialize_story_media(item["audio"], "audio", execution, work_dir, f"dub-{idx}")
                dub_dur = await self._probe_audio_duration(dub_file)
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

            cmd, est_dur = _rt().build_episode_ffmpeg_args(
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
                font_path=_rt().resolve_cjk_font_path(),
                filter_script_path=work_dir / "episode_filter.ffscript",
            )
            code, _stdout, stderr = await _rt().run_process(
                cmd, cwd=work_dir, timeout_seconds=_rt()._COMPOSE_TIMEOUT_SECONDS, cancel_event=cancel,
            )
            if code != 0 or not temp.is_file() or temp.stat().st_size <= 0:
                detail = stderr.decode("utf-8", "replace")[-400:]
                raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", f"ffmpeg 精剪合成失败：{detail or code}")
            with temp.open("rb") as handle:
                head = handle.read(12)
            if b"ftyp" not in head:
                raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", "ffmpeg 输出不是有效的 MP4")
            os.replace(temp, target)
            qc = await self._run_video_qc(target, work_dir)
            editing_receipt = None
            if plan.get("emitEditingPlan") is True:
                editing_receipt = await self._write_editing_plan_receipt(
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
            **effective_episode_audio_cuts(clip_specs, keep_original_audio=keep_orig, original_volume=orig_vol),
            **({"editingPlan": editing_receipt} if editing_receipt is not None else {}),
            **({"qc": qc} if qc is not None else {}),
        }
