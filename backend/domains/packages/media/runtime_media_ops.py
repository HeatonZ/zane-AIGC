"""Keyframe extraction, storyboard splitting, and clip concat methods for PackageRuntime."""
from __future__ import annotations
import math
from urllib.parse import unquote

import asyncio
from fractions import Fraction
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
from typing import Any
from uuid import uuid4

from backend.core.errors import ApiError
from backend.core.security import resolve_contained_path

from ..frame_extract import final_ref, frame_args
from ..segment_audio import check_execution_cancel
from ..service import PackageExecution
from ..story_video_compose import resolve_canvas_dimensions
from .qc_and_storyboard import (
    _crop_and_fit_canvas,
    _flag_enabled,
    detect_storyboard_panel_boxes,
    parse_video_qc_output,
)


def _rt() -> Any:
    return sys.modules["backend.domains.packages.runtime"]


_ASSET_MEDIA_URL = re.compile(r"^/api/v1/(?:self/)?assets/([^/?#]+)/versions/(\d+)/media(?:\?.*)?$")
_COMPOSE_SEGMENT_LIMIT = 400
_EXPORT_MEDIA_LIMIT = 200
_MEDIA_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".tif", ".tiff",
    ".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac", ".opus",
}


class MediaOpsMixin:
    """Audio probing, keyframe extraction, storyboard splitting, and segment clip concat."""

    async def _ffprobe_path(self) -> str:
        if self._video_postproc is not None:
            try:
                settings = await self._video_postproc.read()
            except Exception:
                settings = {}
            probe = str((settings or {}).get("ffprobePath") or "")
            if probe and Path(probe).is_file():
                return probe
        resolved = os.environ.get("FFPROBE_PATH") or shutil.which("ffprobe")
        if resolved:
            return resolved
        ffmpeg = await self._ffmpeg_path()
        for name in ("ffprobe.exe", "ffprobe"):
            candidate = Path(ffmpeg).with_name(name)
            if candidate.is_file():
                return str(candidate)
        raise ApiError(503, "PACKAGE_COMPOSITION_UNAVAILABLE", "未配置 ffprobe，无法读取配音时长")

    async def _probe_audio_duration(self, audio_path: Path, cancel_event: asyncio.Event | None = None) -> float:
        ffprobe = await self._ffprobe_path()
        code, stdout, stderr = await _rt().run_process(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(audio_path),
            ],
            cwd=audio_path.parent,
            timeout_seconds=30,
            cancel_event=cancel_event,
        )
        if code != 0:
            detail = stderr.decode("utf-8", "replace")[-200:]
            raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", f"读取配音时长失败：{detail or code}")
        raw = stdout.decode("utf-8", "replace").strip().splitlines()
        try:
            dur = float(raw[0].strip()) if raw else 0.0
        except ValueError as exc:
            raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", "无法解析配音时长") from exc
        if not (dur > 0 and dur < 36000):
            raise ApiError(400, "INVALID_EXPORT_SOURCE", "配音音频时长无效")
        return dur

    async def _materialize_story_media(
        self,
        source: Any,
        kind: str,
        execution: PackageExecution,
        work_dir: Path,
        stem: str,
    ) -> Path:
        if isinstance(source, str):
            asset_match = _ASSET_MEDIA_URL.fullmatch(source.strip())
            if asset_match is not None and int(asset_match.group(2)) > 0:
                source = {"assetId": unquote(asset_match.group(1)), "assetVersion": int(asset_match.group(2))}
        if isinstance(source, dict):
            asset_id, version = source.get("assetId"), source.get("assetVersion")
            if isinstance(asset_id, str) and asset_id and type(version) is int and version > 0:
                principal = execution.principal
                if principal is None:
                    raise ApiError(403, "ASSET_ACCESS_DENIED", "缺少用户身份，无法读取素材")
                loaded = await self._assets.read_version_media_bytes(
                    asset_id, version, expected_kind=kind, principal=principal
                )
                suffix = Path(loaded.filename).suffix.lower()
                allowed_suffixes = {".mp4", ".mov", ".webm", ".mkv"} if kind == "video" else _MEDIA_SUFFIXES
                if suffix not in allowed_suffixes:
                    suffix = ".mp4" if kind == "video" else (".png" if kind == "image" else ".wav")
                dest = resolve_contained_path(work_dir, f"{stem}{suffix}")
                dest.write_bytes(loaded.content)
                return dest
        content, suffix = await self._export_source(source, kind, execution)
        if suffix not in _MEDIA_SUFFIXES:
            raise ApiError(400, "INVALID_EXPORT_SOURCE", "导出媒体格式不支持")
        dest = resolve_contained_path(work_dir, f"{stem}{suffix}")
        dest.write_bytes(content)
        return dest

    async def _extract_video_keyframes(self, plan: dict[str, Any], execution: PackageExecution) -> dict[str, Any]:
        parent = await self._packages.get_package_run(execution.package_run_id) if execution.package_run_id else None
        if parent is None or parent.package_id != execution.package_id or parent.owner_user_id != execution.owner_user_id:
            raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行不存在")
        run_id = plan.get("runId")
        if not isinstance(run_id, str) or not run_id:
            raise ApiError(400, "INVALID_EXPORT_PLAN", "抽帧缺少运行 ID")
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
        listed = plan.get("files")
        chosen: list[Path] = []
        if isinstance(listed, list) and listed:
            for url in listed:
                path = self._archive_file(url, run.runId, "video") if isinstance(url, str) else None
                if path is None or path not in approved:
                    raise ApiError(404, "OBJECT_NOT_FOUND", "分段视频不是已归档产物")
                if path not in chosen:
                    chosen.append(path)
        else:
            chosen = list(dict.fromkeys(approved))
        if not chosen:
            raise ApiError(404, "OBJECT_NOT_FOUND", "分段没有已归档的 MP4 视频")
        video_path = chosen[0]
        title = str(plan.get("title") or run.runId[:8]).strip() or run.runId[:8]
        return await self._extract_keyframes_from_path(video_path, title=title, execution=execution)

    async def _extract_keyframes_from_path(
        self,
        video_path: Path,
        *,
        title: str,
        execution: PackageExecution,
        cancel_event: asyncio.Event | None = None,
        upload_asset=None,
    ) -> dict[str, Any]:
        cancel = cancel_event or asyncio.Event()
        upload = upload_asset or self._assets.upload_asset
        check_execution_cancel(execution, cancel)
        ffmpeg = await self._ffmpeg_path()
        probe_data: dict[str, Any] | None = None
        try:
            ffprobe = await self._ffprobe_path()
            p_code, p_out, _p_err = await _rt().run_process(
                [
                    ffprobe, "-v", "error", "-print_format", "json",
                    "-show_format", "-show_streams", str(video_path),
                ],
                cwd=video_path.parent,
                timeout_seconds=20,
                cancel_event=cancel,
            )
            if p_code == 0 and p_out:
                probe_data = json.loads(p_out.decode("utf-8", "replace"))
        except Exception:
            probe_data = None
        check_execution_cancel(execution, cancel)
        duration = 0.0
        try:
            duration = await self._probe_audio_duration(video_path, cancel_event=cancel)
        except Exception:
            duration = 0.0
        check_execution_cancel(execution, cancel)
        if duration > 0.4:
            specs = [
                ("start", 0.0),
                ("mid", round(duration * 0.5, 3)),
            ]
        else:
            specs = [("start", 0.0)]
        if duration > 0:
            specs.append(("end", None))
        work_dir = self._export_path(execution.package_run_id, f".keyframes-{uuid4().hex[:8]}")
        frames: list[dict[str, Any]] = []
        contact_sheet: dict[str, Any] | None = None
        qc_report: dict[str, Any] | None = None
        scratch_created = False
        try:
            try:
                work_dir.mkdir(parents=True, exist_ok=False)
            except OSError as exc:
                raise ApiError(503, "PACKAGE_COMPOSITION_UNAVAILABLE", "无法准备抽帧临时目录") from exc
            scratch_created = True
            for pos, ts in specs:
                out_file = work_dir / f"frame-{pos}.png"
                code, _stdout, _stderr = await _rt().run_process(
                    frame_args(ffmpeg, video_path, out_file, ts, probe_data),
                    cwd=work_dir,
                    timeout_seconds=30,
                    cancel_event=cancel,
                )
                check_execution_cancel(execution, cancel)
                if code != 0 or not out_file.is_file() or out_file.stat().st_size <= 0:
                    continue
                raw_bytes = out_file.read_bytes()
                saved = await upload(
                    raw_bytes=raw_bytes,
                    raw_filename_header=f"{pos}.png",
                    asset_id=None,
                    name=f"{title}-{pos}",
                    kind="image",
                    project=execution.package_id,
                    owner_user_id=execution.owner_user_id,
                    expected_revision=None,
                    enforce_quota=False,
                )
                ref = saved.reference
                frames.append({
                    "position": pos,
                    **({"timestampSec": ts} if ts is not None else {"exactEnd": True}),
                    "ref": ref,
                    "assetId": ref.get("assetId") if isinstance(ref, dict) else None,
                    "assetVersion": ref.get("assetVersion") if isinstance(ref, dict) else None,
                    "previewUrl": ref.get("previewUrl") if isinstance(ref, dict) else None,
                })

            # 前 3 秒 4fps 密集抽帧联系表（openingSheet），专门用于抓开场扭身、穿模与站位突变
            opening_sheet: dict[str, Any] | None = None
            try:
                open_dur = min(3.0, duration if duration > 0 else 3.0)
                open_frames = max(1, min(12, math.ceil(open_dur * 4)))
                open_cols = min(4, open_frames)
                open_rows = max(1, math.ceil(open_frames / open_cols))
                opening_file = work_dir / "opening-sheet.png"
                os_code, _os_out, _os_err = await _rt().run_process(
                    [
                        ffmpeg, "-nostdin", "-v", "error", "-y",
                        "-i", str(video_path),
                        "-t", "3",
                        "-vf", f"fps=4,scale=320:-2,tile={open_cols}x{open_rows}",
                        "-frames:v", "1",
                        str(opening_file),
                    ],
                    cwd=work_dir,
                    timeout_seconds=30,
                    cancel_event=cancel,
                )
                check_execution_cancel(execution, cancel)
                if os_code == 0 and opening_file.is_file() and opening_file.stat().st_size > 0:
                    os_saved = await upload(
                        raw_bytes=opening_file.read_bytes(),
                        raw_filename_header="opening-sheet.png",
                        asset_id=None,
                        name=f"{title}-opening-sheet",
                        kind="image",
                        project=execution.package_id,
                        owner_user_id=execution.owner_user_id,
                        expected_revision=None,
                        enforce_quota=False,
                    )
                    os_ref = os_saved.reference
                    opening_sheet = {
                        "ref": os_ref,
                        "assetId": os_ref.get("assetId") if isinstance(os_ref, dict) else None,
                        "assetVersion": os_ref.get("assetVersion") if isinstance(os_ref, dict) else None,
                        "previewUrl": os_ref.get("previewUrl") if isinstance(os_ref, dict) else None,
                        "fps": 4,
                        "windowSec": round(open_dur, 2),
                        "columns": open_cols,
                        "rows": open_rows,
                    }
            except Exception:
                opening_sheet = None
            check_execution_cancel(execution, cancel)

            # 1fps 逐秒联系表（contact sheet），最多取前 30 秒，5 列排布
            try:
                est_secs = max(1, min(30, math.ceil(duration) if duration > 0 else 1))
                cols = min(5, est_secs)
                rows = max(1, math.ceil(est_secs / cols))
                sheet_file = work_dir / "contact-sheet.png"
                cs_code, _cs_out, _cs_err = await _rt().run_process(
                    [
                        ffmpeg, "-nostdin", "-v", "error", "-y",
                        "-i", str(video_path),
                        "-t", "30",
                        "-vf", f"fps=1,scale=320:-2,tile={cols}x{rows}",
                        "-frames:v", "1",
                        str(sheet_file),
                    ],
                    cwd=work_dir,
                    timeout_seconds=45,
                    cancel_event=cancel,
                )
                check_execution_cancel(execution, cancel)
                if cs_code == 0 and sheet_file.is_file() and sheet_file.stat().st_size > 0:
                    cs_saved = await upload(
                        raw_bytes=sheet_file.read_bytes(),
                        raw_filename_header="contact-sheet.png",
                        asset_id=None,
                        name=f"{title}-contact-sheet",
                        kind="image",
                        project=execution.package_id,
                        owner_user_id=execution.owner_user_id,
                        expected_revision=None,
                        enforce_quota=False,
                    )
                    cs_ref = cs_saved.reference
                    contact_sheet = {
                        "ref": cs_ref,
                        "assetId": cs_ref.get("assetId") if isinstance(cs_ref, dict) else None,
                        "assetVersion": cs_ref.get("assetVersion") if isinstance(cs_ref, dict) else None,
                        "previewUrl": cs_ref.get("previewUrl") if isinstance(cs_ref, dict) else None,
                        "fps": 1,
                        "columns": cols,
                        "rows": rows,
                    }
            except Exception:
                contact_sheet = None
            check_execution_cancel(execution, cancel)

            # 零成本自动质检：ffprobe + blackdetect + freezedetect + volumedetect
            try:

                _q_code, _q_out, q_err = await _rt().run_process(
                    [
                        ffmpeg, "-nostdin", "-hide_banner", "-v", "info",
                        "-i", str(video_path),
                        "-vf", "blackdetect=d=0.25:pix_th=0.10,freezedetect=n=0.003:d=0.6",
                        "-af", "volumedetect,silencedetect=n=-40dB:d=1.5",
                        "-f", "null", "-",
                    ],
                    cwd=work_dir,
                    timeout_seconds=45,
                    cancel_event=cancel,
                )
                check_execution_cancel(execution, cancel)
                qc_report = parse_video_qc_output(q_err.decode("utf-8", "replace"), probe_data)
            except Exception:
                qc_report = None
            check_execution_cancel(execution, cancel)
        finally:
            if scratch_created:
                shutil.rmtree(work_dir, ignore_errors=True)
        end_frame = final_ref(frames)
        return {
            "frames": frames,
            "lastFrame": end_frame,
            "contactSheet": contact_sheet,
            "openingSheet": opening_sheet,
            "qc": qc_report,
            "durationSec": round(duration, 2),
        }

    async def _split_storyboard_panels(self, plan: dict[str, Any], execution: PackageExecution) -> dict[str, Any]:
        """Split a multi-panel storyboard image along white dividers and upload clean canvas-fitted panels."""
        parent = await self._packages.get_package_run(execution.package_run_id) if execution.package_run_id else None
        if parent is None or parent.package_id != execution.package_id or parent.owner_user_id != execution.owner_user_id:
            raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行不存在")
        image_ref = plan.get("image")
        if not image_ref:
            raise ApiError(400, "INVALID_EXPORT_PLAN", "拆格需要提供 storyboard image")
        expected_raw = plan.get("expectedCount")
        expected_count = int(expected_raw) if isinstance(expected_raw, (int, float)) and expected_raw > 0 else 0
        ratio_raw = str(plan.get("ratio") or "16:9").split(" ")[0].strip()
        target_w, target_h = resolve_canvas_dimensions(ratio_raw)
        if target_w > target_h:
            target_w, target_h = 1280, 720
        elif target_h > target_w:
            target_w, target_h = 720, 1280
        else:
            target_w, target_h = 1024, 1024
        title = str(plan.get("title") or "storyboard").strip() or "storyboard"
        work_dir = self._export_path(execution.package_run_id, f".split-{uuid4().hex[:8]}")
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            src_path = await self._materialize_story_media(image_ref, "image", execution, work_dir, "sheet")
            from io import BytesIO
            from PIL import Image

            with Image.open(src_path) as im:
                rgb_im = im.convert("RGB")
                src_w, src_h = rgb_im.size
                boxes = detect_storyboard_panel_boxes(rgb_im, expected_count=expected_count)
                if expected_count > 0 and len(boxes) > expected_count:
                    boxes = boxes[:expected_count]
                panels: list[dict[str, Any]] = []
                for idx, box in enumerate(boxes, start=1):
                    crop = rgb_im.crop(box)
                    fitted = _crop_and_fit_canvas(crop, target_w, target_h)
                    buf = BytesIO()
                    fitted.save(buf, format="PNG")
                    saved = await self._assets.upload_asset(
                        raw_bytes=buf.getvalue(),
                        raw_filename_header=f"panel-{idx}.png",
                        asset_id=None,
                        name=f"{title}-panel-{idx}",
                        kind="image",
                        project=execution.package_id,
                        owner_user_id=execution.owner_user_id,
                        expected_revision=None,
                        enforce_quota=False,
                    )
                    ref = saved.reference
                    panels.append({
                        "panelIndex": idx,
                        "box": list(box),
                        "width": target_w,
                        "height": target_h,
                        "ref": ref,
                        "assetId": ref.get("assetId") if isinstance(ref, dict) else None,
                        "assetVersion": ref.get("assetVersion") if isinstance(ref, dict) else None,
                        "previewUrl": ref.get("previewUrl") if isinstance(ref, dict) else None,
                    })
            return {"panels": panels, "sourceSize": [src_w, src_h], "panelCount": len(panels)}
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    async def _concat_segment_clips(self, plan: dict[str, Any], execution: PackageExecution) -> dict[str, Any]:
        """Concatenate 1-12 completed panel sub-clips into one segment MP4 asset and extract QC/keyframes."""
        parent = await self._packages.get_package_run(execution.package_run_id) if execution.package_run_id else None
        if parent is None or parent.package_id != execution.package_id or parent.owner_user_id != execution.owner_user_id:
            raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行不存在")
        clips = plan.get("clips")
        if not isinstance(clips, list) or not 1 <= len(clips) <= 12:
            raise ApiError(400, "INVALID_EXPORT_PLAN", "需要 1 至 12 段已完成子镜头视频")
        paths: list[Path] = []
        for clip in clips:
            run_id = clip.get("runId") if isinstance(clip, dict) else None
            if not isinstance(run_id, str) or not run_id:
                raise ApiError(400, "INVALID_EXPORT_PLAN", "子镜头缺少运行 ID")
            try:
                run = await self._runs.get_run(run_id, owner_scope=execution.owner_user_id)
            except ApiError as error:
                if error.status_code == 404:
                    raise ApiError(404, "OBJECT_NOT_FOUND", "子镜头运行不存在") from error
                raise
            pkg_run = await self._packages.get_package_run(run.packageRunId) if run.packageRunId else None
            if (run.status != "completed" or run.ownerUserId != execution.owner_user_id or pkg_run is None
                    or pkg_run.package_id != execution.package_id or pkg_run.owner_user_id != execution.owner_user_id):
                raise ApiError(404, "OBJECT_NOT_FOUND", "子镜头运行不存在")
            approved: list[Path] = []
            for output in self._outputs(run):
                if output["type"] != "video_list":
                    continue
                for url in output["value"]:
                    path = self._archive_file(url, run.runId, "video")
                    if path is not None and path.suffix.lower() == ".mp4":
                        approved.append(path)
            listed = clip.get("files")
            chosen: list[Path] = []
            if isinstance(listed, list) and listed:
                for url in listed:
                    path = self._archive_file(url, run.runId, "video") if isinstance(url, str) else None
                    if path is None or path not in approved:
                        raise ApiError(404, "OBJECT_NOT_FOUND", "子镜头视频不是已归档产物")
                    if path not in chosen:
                        chosen.append(path)
            else:
                chosen = list(dict.fromkeys(approved))
            if not chosen:
                raise ApiError(404, "OBJECT_NOT_FOUND", "子镜头没有已归档的 MP4 视频")
            paths.append(chosen[0])

        ffmpeg = await self._ffmpeg_path()
        title = str(plan.get("title") or "segment").strip() or "segment"
        work_dir = self._export_path(execution.package_run_id, f".concat-seg-{uuid4().hex[:8]}")
        work_dir.mkdir(parents=True, exist_ok=True)
        list_path = work_dir / "concat.txt"
        out_path = work_dir / "segment-merged.mp4"
        try:
            list_path.write_text(
                "".join(f"file '{path.as_posix().replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'\n" for path in paths),
                encoding="utf-8",
            )
            code, _stdout, _stderr = await _rt().run_process(
                [ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
                 "-c", "copy", "-movflags", "+faststart", "-f", "mp4", str(out_path)],
                cwd=work_dir, timeout_seconds=_rt()._COMPOSE_TIMEOUT_SECONDS,
            )
            if code != 0 or not out_path.is_file() or out_path.stat().st_size <= 0:
                code2, _stdout2, stderr2 = await _rt().run_process(
                    [ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
                     "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
                     "-c:a", "aac", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", "-f", "mp4", str(out_path)],
                    cwd=work_dir, timeout_seconds=_rt()._COMPOSE_TIMEOUT_SECONDS,
                )
                if code2 != 0 or not out_path.is_file() or out_path.stat().st_size <= 0:
                    detail = stderr2.decode("utf-8", "replace")[-300:]
                    raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", f"ffmpeg 子镜头拼接失败：{detail or code2}")
            raw_bytes = out_path.read_bytes()
            if b"ftyp" not in raw_bytes[:12]:
                raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", "ffmpeg 输出不是有效的 MP4")
            saved = await self._assets.upload_asset(
                raw_bytes=raw_bytes,
                raw_filename_header="segment-merged.mp4",
                asset_id=None,
                name=f"{title}-merged",
                kind="video",
                project=execution.package_id,
                owner_user_id=execution.owner_user_id,
                expected_revision=None,
                enforce_quota=False,
            )
            ref = saved.reference
            kf = await self._extract_keyframes_from_path(out_path, title=title, execution=execution)
            return {
                "file": ref.get("previewUrl") if isinstance(ref, dict) else None,
                "ref": ref,
                "clipCount": len(paths),
                **kf,
            }
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
