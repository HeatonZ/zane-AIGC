"""Host capabilities backed by published workflows and owner-scoped archives."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import time
from typing import Any
from urllib.parse import quote, unquote, urlencode
from uuid import UUID, uuid4
from weakref import WeakValueDictionary
from zipfile import ZipFile

from backend.contracts.registry import OperationResult
from backend.core.error_text import extract_error_code
from backend.core.errors import ApiError
from backend.core.media import SECURITY_MEDIA_HEADERS, detect_media_mime_type, serve_media_file
from backend.core.security import Principal, resolve_contained_path
from backend.domains.assets.service import AssetService, MAX_REFERENCE_IMAGE_BYTES
from backend.domains.runs.asset_media import _LEGACY_IMAGE_KEYS
from backend.domains.runs.models import CancelRunRequest, RunDetailResponse, SubmitRunRequest
from backend.domains.runs.service import RunService
from backend.domains.scenes.service import SceneService
from backend.engine.queue import RunSubmissionUnconfirmed
from backend.engine.archived_media import media_collection, media_items
from backend.engine.providers.video_postproc import run_process

from .extensions import ExtensionRegistry, get_default_extension_registry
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
from .frame_extract import final_ref, frame_args
from .segment_audio import audio_source_info, check_execution_cancel, execution_cancel, verify_mixed_clip
from .repo import PackageRepository
from .service import PackageExecution
from .editing_plan import (
    canonical_json_bytes,
    editing_plan_sha256,
    validate_editing_plan,
    write_editing_plan_atomic,
)

_ARCHIVE_URL = re.compile(r"/api/(?:v1/(?:self/)?|workflows/)runs/([^/]+)/media/([^/?#]+)")
_ASSET_MEDIA_URL = re.compile(r"^/api/v1/(?:self/)?assets/([^/?#]+)/versions/(\d+)/media(?:\?.*)?$")
_MEDIA_KINDS = {"image", "video", "audio"}
_SCENE_TIMEOUT_SECONDS = 2100
_EXPORT_LIMIT_BYTES = 2 * 1024 * 1024 * 1024
_EXPORT_MEDIA_LIMIT = 200
_EXPORT_FILENAME = "story-edit-package.zip"
_EPISODE_FILENAME = "episode.mp4"
_COMPOSE_TIMEOUT_SECONDS = 1200
_COMPOSE_SEGMENT_LIMIT = 400
_COMPOSE_OVERLAY_LIMIT = 400
_COMPOSE_SFX_LIMIT = 100
_COMPOSE_FX_LIMIT = 150
_COMPOSE_DUB_LIMIT = 100
_VIDEO_QC_TIMEOUT_SECONDS = 180
_PACKAGE_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_MEDIA_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".tif", ".tiff",
                   ".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac", ".opus"}
_BLACK_RE = re.compile(
    r"black_start:(?P<start>[0-9.]+)\s+black_end:(?P<end>[0-9.]+)\s+black_duration:(?P<dur>[0-9.]+)"
)
_FREEZE_START_RE = re.compile(r"freeze_start:\s*(?P<start>[0-9.]+)")
_FREEZE_END_RE = re.compile(r"freeze_end:\s*(?P<end>[0-9.]+)")
_FREEZE_DUR_RE = re.compile(r"freeze_duration:\s*(?P<dur>[0-9.]+)")
_MEAN_VOL_RE = re.compile(r"mean_volume:\s*(?P<val>-?[0-9.]+)\s*dB")
_MAX_VOL_RE = re.compile(r"max_volume:\s*(?P<val>-?[0-9.]+)\s*dB")
_SILENCE_END_RE = re.compile(r"silence_end:\s*(?P<end>[0-9.]+)\s*\|\s*silence_duration:\s*(?P<dur>[0-9.]+)")
_EDITING_PLAN_SCHEMA = "zane.editing_plan/v1"
_EDITING_PLAN_FILENAME = "editing_plan_v1.json"
_EDITING_MEDIA_DIR = "editing_media"

def _parse_fps(raw: Any) -> float | None:
    if not isinstance(raw, str) or not raw or raw == "0/0":
        return None
    if "/" in raw:
        num, den = raw.split("/", 1)
        try:
            d = float(den)
            return round(float(num) / d, 2) if d > 0 else None
        except ValueError:
            return None
    try:
        return round(float(raw), 2)
    except ValueError:
        return None


def parse_video_qc_output(stderr_text: str, probe_data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Parse ffmpeg blackdetect/freezedetect/volumedetect stderr and ffprobe JSON into structured QC metrics."""
    probe: dict[str, Any] = {}
    if isinstance(probe_data, dict):
        fmt = probe_data.get("format") if isinstance(probe_data.get("format"), dict) else {}
        streams = probe_data.get("streams") if isinstance(probe_data.get("streams"), list) else []
        v_stream = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), None)
        a_stream = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), None)
        dur_raw = fmt.get("duration") or (v_stream.get("duration") if v_stream else None)
        try:
            probe["durationSec"] = round(float(dur_raw), 2) if dur_raw is not None else None
        except (TypeError, ValueError):
            probe["durationSec"] = None
        if v_stream:
            probe["width"] = v_stream.get("width")
            probe["height"] = v_stream.get("height")
            probe["fps"] = _parse_fps(v_stream.get("avg_frame_rate") or v_stream.get("r_frame_rate"))
            probe["videoCodec"] = v_stream.get("codec_name")
        probe["hasAudio"] = a_stream is not None
        if a_stream:
            probe["audioCodec"] = a_stream.get("codec_name")

    black_frames: list[dict[str, float]] = []
    for m in _BLACK_RE.finditer(stderr_text or ""):
        black_frames.append({
            "startSec": round(float(m.group("start")), 2),
            "endSec": round(float(m.group("end")), 2),
            "durationSec": round(float(m.group("dur")), 2),
        })

    freeze_frames: list[dict[str, float]] = []
    pending_freeze_start: float | None = None
    for line in (stderr_text or "").splitlines():
        ms = _FREEZE_START_RE.search(line)
        if ms:
            pending_freeze_start = float(ms.group("start"))
            continue
        me = _FREEZE_END_RE.search(line)
        md = _FREEZE_DUR_RE.search(line)
        if me and pending_freeze_start is not None:
            end_val = float(me.group("end"))
            dur_val = float(md.group("dur")) if md else max(0.0, end_val - pending_freeze_start)
            freeze_frames.append({
                "startSec": round(pending_freeze_start, 2),
                "endSec": round(end_val, 2),
                "durationSec": round(dur_val, 2),
            })
            pending_freeze_start = None
        elif md and pending_freeze_start is not None:
            dur_val = float(md.group("dur"))
            freeze_frames.append({
                "startSec": round(pending_freeze_start, 2),
                "endSec": round(pending_freeze_start + dur_val, 2),
                "durationSec": round(dur_val, 2),
            })
            pending_freeze_start = None
    mean_match = _MEAN_VOL_RE.search(stderr_text or "")
    max_match = _MAX_VOL_RE.search(stderr_text or "")
    mean_db = round(float(mean_match.group("val")), 2) if mean_match else None
    max_db = round(float(max_match.group("val")), 2) if max_match else None
    clipping_risk = max_db is not None and max_db >= -0.3

    silence_gaps: list[dict[str, float]] = []
    for m in _SILENCE_END_RE.finditer(stderr_text or ""):
        end_val = float(m.group("end"))
        dur_val = float(m.group("dur"))
        if dur_val >= 1.5:
            silence_gaps.append({
                "startSec": round(max(0.0, end_val - dur_val), 2),
                "endSec": round(end_val, 2),
                "durationSec": round(dur_val, 2),
            })

    warnings: list[str] = []
    if black_frames:
        spans = ", ".join(f"{b['startSec']}s–{b['endSec']}s" for b in black_frames[:4])
        warnings.append(f"检测到近黑帧区间（{len(black_frames)} 处）：{spans}")
    if freeze_frames:
        spans = ", ".join(f"{f['startSec']}s–{f['endSec']}s" for f in freeze_frames[:4])
        warnings.append(f"检测到冻结/重复静帧区间（{len(freeze_frames)} 处）：{spans}")
    if clipping_risk and max_db is not None:
        warnings.append(f"检测到音频削波风险（max_volume={max_db} dB ≥ -0.3 dB），建议后期限幅")
    if silence_gaps:
        spans = ", ".join(f"{g['startSec']}s–{g['endSec']}s({g['durationSec']}s)" for g in silence_gaps[:4])
        warnings.append(f"检测到长静音断层（{len(silence_gaps)} 处 ≥ 1.5s）：{spans}，建议补充现场音效或剪短空尾帧")
    has_audio = probe.get("hasAudio") if probe else None
    if has_audio is False:
        warnings.append("未检测到音轨（成片无声）")

    return {
        "passed": len(warnings) == 0,
        "warningCount": len(warnings),
        "warnings": warnings,
        "probe": probe,
        "blackFrames": black_frames,
        "freezeFrames": freeze_frames,
        "silenceGaps": silence_gaps,
        "audio": {
            "hasAudio": has_audio,
            "meanVolumeDb": mean_db,
            "maxVolumeDb": max_db,
            "clippingRisk": clipping_risk,
        },
    }


def _flag_enabled(value: Any) -> bool:
    return bool(value.get("enabled")) if isinstance(value, dict) else bool(value)


def _media_input(value: Any, key: str) -> Any:
    if value is None or value == "":
        return value
    if isinstance(value, list):
        return [_media_input(item, key) for item in value]
    if isinstance(value, dict):
        asset_id, version = value.get("assetId"), value.get("assetVersion")
        if isinstance(asset_id, str) and asset_id and type(version) is int and version > 0:
            return {"assetId": asset_id, "assetVersion": version}
    raise ApiError(400, "INVALID_ASSET_REFERENCE", f"{key} 需要固定版本的素材引用")


def _find_divider_spans(mask_1d: list[float], *, threshold: float = 0.80, min_pos: int = 8, max_pos: int | None = None) -> list[tuple[int, int]]:
    """Find contiguous runs where the fraction of near-white pixels exceeds threshold."""
    end_limit = len(mask_1d) if max_pos is None else min(len(mask_1d), max_pos)
    spans: list[tuple[int, int]] = []
    start: int | None = None
    for idx in range(max(0, min_pos), max(0, end_limit)):
        if mask_1d[idx] >= threshold:
            if start is None:
                start = idx
        elif start is not None:
            if idx - start >= 2:
                spans.append((start, idx - 1))
            start = None
    if start is not None and end_limit - start >= 2:
        spans.append((start, end_limit - 1))
    return spans


def detect_storyboard_panel_boxes(img: Any, expected_count: int = 0) -> list[tuple[int, int, int, int]]:
    """Detect panel crop boxes (x0, y0, x1, y1) inside a white-divided storyboard sheet.

    Supports L-layouts (3 panels: left full + right 2-stack, or left 2-stack + right full),
    top-full + bottom-2-col, 2x2 4-panel grids, 1xN strips, and Nx1 stacks. Falls back to
    an equal split matching expected_count when clear divider lines are absent.
    Accepts a PIL.Image.Image (zero numpy dependency).
    """
    rgb = img.convert("RGB")
    w, h = rgb.size
    pixels = rgb.tobytes()
    stride = w * 3

    def _is_white(x: int, y: int) -> bool:
        off = y * stride + x * 3
        return pixels[off] > 230 and pixels[off + 1] > 230 and pixels[off + 2] > 230

    def _col_white_frac(x: int, y0: int = 0, y1: int | None = None) -> float:
        end_y = h if y1 is None else y1
        span = end_y - y0
        if span <= 0:
            return 0.0
        hits = 0
        for y in range(y0, end_y):
            if _is_white(x, y):
                hits += 1
        return hits / span

    def _row_white_frac(y: int, x0: int = 0, x1: int | None = None) -> float:
        end_x = w if x1 is None else x1
        span = end_x - x0
        if span <= 0:
            return 0.0
        hits = 0
        base = y * stride
        for x in range(x0, end_x):
            off = base + x * 3
            if pixels[off] > 230 and pixels[off + 1] > 230 and pixels[off + 2] > 230:
                hits += 1
        return hits / span

    margin = 4
    border_x = max(8, w // 20)
    border_y = max(8, h // 20)

    def _pick_center(spans: list[tuple[int, int]], total: int) -> tuple[int, int] | None:
        if not spans:
            return None
        mid = total / 2.0
        return min(spans, key=lambda sp: abs(((sp[0] + sp[1]) / 2.0) - mid))

    col_means = [_col_white_frac(x) if border_x <= x < w - border_x else 0.0 for x in range(w)]
    row_means = [_row_white_frac(y) if border_y <= y < h - border_y else 0.0 for y in range(h)]
    full_v = _find_divider_spans(col_means, threshold=0.80, min_pos=border_x, max_pos=w - border_x)
    full_h = _find_divider_spans(row_means, threshold=0.80, min_pos=border_y, max_pos=h - border_y)

    if full_v and full_h:
        vs = _pick_center(full_v, w)
        hs = _pick_center(full_h, h)
        assert vs is not None and hs is not None
        lx1, rx0 = max(0, vs[0] - margin), min(w, vs[1] + 1 + margin)
        ty1, by0 = max(0, hs[0] - margin), min(h, hs[1] + 1 + margin)
        boxes = [(0, 0, lx1, ty1), (rx0, 0, w, ty1), (0, by0, lx1, h), (rx0, by0, w, h)]
        return boxes[:expected_count] if expected_count in (1, 2, 3) else boxes

    if len(full_v) >= 2 and expected_count in (0, 3, 4):
        cuts = [0]
        for sp in full_v[: expected_count - 1 if expected_count > 1 else len(full_v)]:
            cuts.extend([max(0, sp[0] - margin), min(w, sp[1] + 1 + margin)])
        cuts.append(w)
        return [(cuts[i], 0, cuts[i + 1], h) for i in range(0, len(cuts) - 1, 2) if cuts[i + 1] > cuts[i] + 16]

    if full_v:
        vs = _pick_center(full_v, w)
        assert vs is not None
        lx1, rx0 = max(0, vs[0] - margin), min(w, vs[1] + 1 + margin)
        right_row_means = [_row_white_frac(y, rx0, w) if border_y <= y < h - border_y else 0.0 for y in range(h)]
        left_row_means = [_row_white_frac(y, 0, lx1) if border_y <= y < h - border_y else 0.0 for y in range(h)]
        right_h = _find_divider_spans(right_row_means, threshold=0.80, min_pos=border_y, max_pos=h - border_y)
        left_h = _find_divider_spans(left_row_means, threshold=0.80, min_pos=border_y, max_pos=h - border_y)
        if right_h and expected_count != 2:
            hs = _pick_center(right_h, h)
            assert hs is not None
            return [(0, 0, lx1, h), (rx0, 0, w, max(0, hs[0] - margin)), (rx0, min(h, hs[1] + 1 + margin), w, h)]
        if left_h and expected_count != 2:
            hs = _pick_center(left_h, h)
            assert hs is not None
            return [(0, 0, lx1, max(0, hs[0] - margin)), (0, min(h, hs[1] + 1 + margin), lx1, h), (rx0, 0, w, h)]
        return [(0, 0, lx1, h), (rx0, 0, w, h)]

    if full_h:
        hs = _pick_center(full_h, h)
        assert hs is not None
        ty1, by0 = max(0, hs[0] - margin), min(h, hs[1] + 1 + margin)
        bot_col_means = [_col_white_frac(x, by0, h) if border_x <= x < w - border_x else 0.0 for x in range(w)]
        top_col_means = [_col_white_frac(x, 0, ty1) if border_x <= x < w - border_x else 0.0 for x in range(w)]
        bot_v = _find_divider_spans(bot_col_means, threshold=0.80, min_pos=border_x, max_pos=w - border_x)
        if bot_v and expected_count != 2:
            vs = _pick_center(bot_v, w)
            assert vs is not None
            return [(0, 0, w, ty1), (0, by0, max(0, vs[0] - margin), h), (min(w, vs[1] + 1 + margin), by0, w, h)]
        top_v = _find_divider_spans(top_col_means, threshold=0.80, min_pos=border_x, max_pos=w - border_x)
        if top_v and expected_count != 2:
            vs = _pick_center(top_v, w)
            assert vs is not None
            return [(0, 0, max(0, vs[0] - margin), ty1), (min(w, vs[1] + 1 + margin), 0, w, ty1), (0, by0, w, h)]
        return [(0, 0, w, ty1), (0, by0, w, h)]

    # Fallback: equal split matching expected_count
    count = max(1, min(4, int(expected_count or 1)))
    if count == 1:
        return [(0, 0, w, h)]
    if count == 2:
        hw = w // 2
        return [(0, 0, hw, h), (hw, 0, w, h)]
    if count == 3:
        hw, hh = w // 2, h // 2
        return [(0, 0, hw, h), (hw, 0, w, hh), (hw, hh, w, h)]
    hw, hh = w // 2, h // 2
    return [(0, 0, hw, hh), (hw, 0, w, hh), (0, hh, hw, h), (hw, hh, w, h)]


def _crop_and_fit_canvas(img: Any, target_w: int, target_h: int) -> Any:
    """Fit to target aspect ratio without distortion, biasing tall-to-wide crops upward to keep heads/faces."""
    from PIL import Image

    cw, ch = img.size
    target_ratio = target_w / target_h
    if cw / ch > target_ratio:
        nw = max(1, int(round(ch * target_ratio)))
        off = (cw - nw) // 2
        cropped = img.crop((off, 0, off + nw, ch))
    else:
        nh = max(1, int(round(cw / target_ratio)))
        off = int(round((ch - nh) * 0.22))
        cropped = img.crop((0, off, cw, off + nh))
    return cropped.resize((target_w, target_h), Image.Resampling.LANCZOS)


class PackageRuntime:
    def __init__(self, scenes: SceneService, runs: RunService, assets: AssetService,
                 packages: PackageRepository, *, data_dir: Path, video_postproc: Any = None,
                 admission_gate: Any | None = None,
                 extensions: ExtensionRegistry | None = None) -> None:
        self._extensions = extensions if extensions is not None else get_default_extension_registry()
        self._scenes = scenes
        self._runs = runs
        self._assets = assets
        self._packages = packages
        self._video_postproc = video_postproc
        self._admission_gate = admission_gate
        self._run_root = (data_dir / "runs").resolve()
        self._export_root = (data_dir / "package-exports").resolve()
        self._audio_ticket_locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = WeakValueDictionary()
        self._concat_lock = asyncio.Lock()

    async def _workflow(self, entry: dict[str, str]) -> tuple[int, str, dict[str, Any]]:
        target_version_id = str(entry["versionId"]).strip()
        follow_latest = target_version_id.lower() == "latest"
        cursor = None
        while True:
            try:
                page = await self._scenes.list_versions(entry["sceneId"], limit=100, cursor=cursor)
            except ApiError as error:
                if error.status_code == 404:
                    raise ApiError(404, "SCENE_VERSION_NOT_FOUND", "没有找到绑定的发布场景版本") from error
                raise
            if follow_latest:
                if not page.items:
                    raise ApiError(404, "SCENE_VERSION_NOT_FOUND", "没有找到绑定的发布场景版本")
                latest = max(page.items, key=lambda item: item.version)
                detail = await self._scenes.get_version(entry["sceneId"], latest.version)
                workflow = detail.snapshot.get("workflow")
                if not isinstance(workflow, dict) or not workflow.get("steps"):
                    raise ApiError(409, "INVALID_SCENE_VERSION", "发布快照缺少可执行工作流")
                return latest.version, latest.publicationId, workflow
            for version in page.items:
                if version.publicationId == target_version_id:
                    detail = await self._scenes.get_version(entry["sceneId"], version.version)
                    workflow = detail.snapshot.get("workflow")
                    if not isinstance(workflow, dict) or not workflow.get("steps"):
                        raise ApiError(409, "INVALID_SCENE_VERSION", "发布快照缺少可执行工作流")
                    return version.version, version.publicationId, workflow
            cursor = page.nextCursor
            if cursor is None:
                raise ApiError(404, "SCENE_VERSION_NOT_FOUND", "没有找到绑定的发布场景版本")

    async def run_scene(self, entry: dict[str, str], payload: dict[str, Any],
                        execution: PackageExecution) -> dict[str, Any]:
        if execution.package_run_id is None:
            raise ApiError(403, "PACKAGE_RUN_REQUIRED", "仅场景包运行可提交子运行")
        permit = execution.release_parent_permit
        gate = self._admission_gate if permit is not None else None

        async def wait_for_admission(child_run_id: str | None, timeout: asyncio.Timeout | None = None) -> None:
            assert gate is not None
            if not gate.uncertain:
                return
            deadline = timeout.when() if timeout is not None else None
            loop = asyncio.get_running_loop()
            if deadline is not None:
                remaining = max(0.0, deadline - loop.time())
                timeout.reschedule(None)
            try:
                await gate.wait_for_parent(
                    permit, package_run_id=execution.package_run_id, owner_id=execution.owner_user_id,
                    child_run_id=child_run_id,
                )
            finally:
                if deadline is not None:
                    timeout.reschedule(loop.time() + remaining)

        if gate is not None:
            await wait_for_admission(None)
        if execution.is_cancel_requested is not None and execution.is_cancel_requested():
            raise ApiError(409, "RUN_CANCELLED", "本次场景子任务已取消")
        version, resolved_version_id, workflow = await self._workflow(entry)
        inputs = payload.get("inputValues")
        if not isinstance(inputs, dict):
            raise ApiError(400, "INVALID_REQUEST", "场景输入必须为对象")
        inputs = dict(inputs)
        media_keys: dict[str, str | None] = {key: "image" for key in set(_LEGACY_IMAGE_KEYS) & inputs.keys()}
        for field in workflow.get("inputs") or []:
            if isinstance(field, dict) and field.get("key") in inputs:
                kind = str(field.get("type", "")).removesuffix("_list")
                if kind in _MEDIA_KINDS:
                    media_keys[field["key"]] = kind
        run_id = str(uuid4())
        for key, expected_kind in media_keys.items():
            inputs[key] = await self._resolve_media_input(
                inputs[key], key=key, expected_kind=expected_kind,
                target_run_id=run_id, execution=execution,
            )
        # 只读 fileAccess 已受限于源码根（用于读取 skills/ 等提示词技能），仅拦截任意本地导出。
        if any(isinstance(step, dict) and isinstance(step.get("capabilityConfig"), dict)
               and _flag_enabled(step["capabilityConfig"].get("localExport"))
               for step in workflow.get("steps") or []):
            raise ApiError(403, "PACKAGE_FILE_ACCESS_DENIED", "场景包子运行不得启用主机任意导出")
        run = None
        try:
            async with asyncio.timeout(_SCENE_TIMEOUT_SECONDS) as scene_timeout:
                grant = execution.episode_child_admission
                request = SubmitRunRequest(runId=run_id, sceneId=entry["sceneId"], sceneVersion=version,
                                           runTitle=str(payload.get("title") or "")[:200],
                                           workflow=workflow, inputValues=inputs)
                while run is None:
                    if gate is not None:
                        await wait_for_admission(None, scene_timeout)
                    if grant is not None:
                        # Resolution and an admission pause can suspend long after acceptance.
                        await grant.verify(execution.owner_user_id, execution.package_run_id)
                    try:
                        run = await self._runs.submit_run(
                            request, owner_user_id=execution.owner_user_id,
                            enforce_user_cap=bool(execution.principal),
                            principal=execution.principal, package_run_id=execution.package_run_id,
                            **({"episode_admission": grant} if grant is not None else {}),
                            **({"release_parent_permit": permit} if permit is not None else {}),
                        )
                    except RunSubmissionUnconfirmed as exc:
                        if gate is None or str(exc.run_id) != run_id:
                            raise
                        gate.hold_parent(permit, child_run_id=run_id, reason="child_submission_unconfirmed")
                    except ApiError as exc:
                        if gate is None or not gate.allows_waiting_after_rejection(exc):
                            raise
                        # Only an exact pre-write refusal may retry, using the original UUID.
                        await wait_for_admission(None, scene_timeout)
                sub_factory = getattr(self._runs, "subscribe_run", None)
                sub_ctx = sub_factory(UUID(run_id)) if callable(sub_factory) else None
                if sub_ctx is not None:
                    async with sub_ctx as run_event:
                        last_db_check = 0.0
                        while run.status in ("queued", "running", "cancelling"):
                            if execution.is_cancel_requested is not None and execution.is_cancel_requested():
                                await self._cancel(run_id, execution)
                                raise ApiError(409, "RUN_CANCELLED", "本次场景子任务已取消")
                            if gate is not None and run.status == "queued" and gate.uncertain:
                                await wait_for_admission(run_id, scene_timeout)
                                run_event.clear()
                                run = await self._runs.get_run(run_id, owner_scope=execution.owner_user_id)
                                last_db_check = time.monotonic()
                                continue
                            now = time.monotonic()
                            if last_db_check == 0.0 or run_event.is_set() or (now - last_db_check) >= 5.0:
                                run_event.clear()
                                run = await self._runs.get_run(run_id, owner_scope=execution.owner_user_id)
                                last_db_check = time.monotonic()
                                if run.status not in ("queued", "running", "cancelling"):
                                    break
                            try:
                                await asyncio.wait_for(run_event.wait(), timeout=0.25)
                            except asyncio.TimeoutError:
                                pass
                else:
                    while run.status in ("queued", "running", "cancelling"):
                        if execution.is_cancel_requested is not None and execution.is_cancel_requested():
                            await self._cancel(run_id, execution)
                            raise ApiError(409, "RUN_CANCELLED", "本次场景子任务已取消")
                        if gate is not None and run.status == "queued" and gate.uncertain:
                            await wait_for_admission(run_id, scene_timeout)
                            run = await self._runs.get_run(run_id, owner_scope=execution.owner_user_id)
                            continue
                        await asyncio.sleep(0.25)
                        run = await self._runs.get_run(run_id, owner_scope=execution.owner_user_id)
                if run.status == "waiting":
                    await self._cancel(run_id, execution)
                    raise ApiError(409, "PACKAGE_SCENE_REVIEW_REQUIRED", "绑定场景需要人工审核，已取消子运行")
        except (TimeoutError, asyncio.CancelledError) as exc:
            explicit_cancel = execution.is_cancel_requested is not None and execution.is_cancel_requested()
            if gate is not None:
                if gate.parent_wait(permit) is not None:
                    # Teardown during a recovery wait has not authorized cancellation.
                    if explicit_cancel and run is not None:
                        try:
                            await self._cancel(run_id, execution, missing_ok=False)
                        except (Exception, asyncio.CancelledError):
                            gate.hold_parent(permit, child_run_id=run_id)
                    raise
                if not explicit_cancel and gate.uncertain and run is not None and run.status == "queued":
                    # The scene timer or worker teardown raced the next queued poll.
                    gate.hold_parent(permit, child_run_id=run_id)
            await self._cancel(run_id, execution)
            if isinstance(exc, TimeoutError):
                raise ApiError(504, "PACKAGE_SCENE_TIMEOUT", "等待场景子运行超时") from exc
            raise
        if execution.is_cancel_requested is not None and execution.is_cancel_requested():
            await self._cancel(run_id, execution)
            raise ApiError(409, "RUN_CANCELLED", "本次场景子任务已取消")
        run_snap = getattr(run, "snapshot", None)
        error_code = extract_error_code(run_snap.get("error")) if isinstance(run_snap, dict) else None
        return {"runId": run.runId, "sceneId": run.sceneId, "versionId": resolved_version_id,
                "status": run.status, "error": run.error, "errorCode": error_code,
                "outputs": self._outputs(run) if run.status == "completed" else []}

    async def _cancel(self, run_id: str, execution: PackageExecution, *, missing_ok: bool = True) -> None:
        try:
            await self._runs.cancel_run(run_id, CancelRunRequest(reason="package_execution_stopped"),
                                        owner_scope=execution.owner_user_id)
        except ApiError as error:
            if not missing_ok or error.status_code != 404:
                raise

    def _archive_file(self, value: Any, run_id: str, kind: str) -> Path | None:
        if isinstance(value, dict):
            locator = value.get("locator")
            value = locator.get("value") if isinstance(locator, dict) and locator.get("type") == "url" else value.get("url")
        match = _ARCHIVE_URL.fullmatch(value) if isinstance(value, str) else None
        if match is None or match[1] != run_id:
            return None
        name = unquote(match[2])
        if not name or name in {".", ".."} or any(c in name for c in '/\\:\x00'):
            return None
        try:
            root = resolve_contained_path(self._run_root, f"{run_id}/outputs/media")
            path = resolve_contained_path(root, name)
        except ApiError:
            return None
        return path if path.is_file() and detect_media_mime_type(None, name).startswith(f"{kind}/") else None

    async def _resolve_media_input(
        self,
        value: Any,
        *,
        key: str,
        expected_kind: str | None,
        target_run_id: str,
        execution: PackageExecution,
    ) -> Any:
        if value is None or value == "":
            return value
        if isinstance(value, list):
            return [
                await self._resolve_media_input(
                    item, key=key, expected_kind=expected_kind,
                    target_run_id=target_run_id, execution=execution,
                )
                for item in value
            ]
        if isinstance(value, dict):
            asset_id, version = value.get("assetId"), value.get("assetVersion")
            if isinstance(asset_id, str) and asset_id and type(version) is int and version > 0:
                return {"assetId": asset_id, "assetVersion": version}
        if isinstance(value, str):
            asset_match = _ASSET_MEDIA_URL.fullmatch(value.strip())
            if asset_match is not None and int(asset_match.group(2)) > 0:
                return {"assetId": unquote(asset_match.group(1)), "assetVersion": int(asset_match.group(2))}
            match = _ARCHIVE_URL.fullmatch(value)
            if match is not None:
                src_run = await self._source_run(match[1], execution)
                kinds = [expected_kind] if expected_kind in _MEDIA_KINDS else ["image", "video", "audio"]
                src_path: Path | None = None
                actual_kind: str | None = None
                for candidate_kind in kinds:
                    found = self._archive_file(value, src_run.runId, candidate_kind)
                    if found is not None:
                        src_path = found
                        actual_kind = candidate_kind
                        break
                if src_path is None or actual_kind is None:
                    raise ApiError(404, "OBJECT_NOT_FOUND", f"{key} 指向的归档媒体不存在")
                approved = {
                    self._archive_file(url, src_run.runId, actual_kind)
                    for output in self._outputs(src_run)
                    if output["type"] == f"{actual_kind}_list"
                    for url in output["value"]
                }
                if src_path not in approved:
                    raise ApiError(404, "OBJECT_NOT_FOUND", f"{key} 指向的归档媒体未授权")
                target_dir = resolve_contained_path(self._run_root, f"{target_run_id}/outputs/media")
                target_dir.mkdir(parents=True, exist_ok=True)
                dest_path = resolve_contained_path(target_dir, src_path.name)
                if not dest_path.exists():
                    shutil.copy2(src_path, dest_path)
                return media_collection(actual_kind, [dest_path.name], target_run_id)["items"][0]
        return _media_input(value, key)

    def _archive_url_for(self, run: RunDetailResponse, path: Path) -> str:
        prefix = f"/api/v1/self/runs/{run.runId}/media/" if run.ownerUserId else f"/api/v1/runs/{run.runId}/media/"
        return f"{prefix}{quote(path.name)}"

    def _outputs(self, run: RunDetailResponse) -> list[dict[str, Any]]:
        result = []
        workflow = run.workflow or {}
        for step in workflow.get("steps", []):
            if not isinstance(step, dict):
                continue
            step_id = step.get("id") or step.get("stepId")
            values = next((entry["value"] for entry in run.outputs if entry["key"] == step_id), None)
            if not isinstance(values, dict):
                continue
            ports = {p.get("key"): p.get("type") for p in (step.get("outputs") or []) if isinstance(p, dict)}
            for key, value in values.items():
                port_type = str(ports.get(key) or "")
                kind = port_type.removesuffix("_list")
                if kind not in _MEDIA_KINDS and isinstance(value, dict):
                    kind = value.get("mediaKind")
                if kind in _MEDIA_KINDS:
                    urls: list[str] = []
                    for item in media_items(value):
                        path = self._archive_file(item, run.runId, kind)
                        if path is not None:
                            url = self._archive_url_for(run, path)
                            if url not in urls:
                                urls.append(url)
                    if urls:
                        result.append({"key": key, "stepId": step_id, "type": f"{kind}_list", "value": urls})
                    continue
                if isinstance(value, list) and value and all(isinstance(entry, dict) for entry in value):
                    grouped: dict[tuple[str, str], list[str]] = {}
                    for entry in value:
                        for inner_key, inner_val in entry.items():
                            if not isinstance(inner_val, dict):
                                continue
                            inner_kind = inner_val.get("mediaKind")
                            if inner_kind not in _MEDIA_KINDS:
                                continue
                            bucket = grouped.setdefault((inner_key, inner_kind), [])
                            for item in media_items(inner_val):
                                path = self._archive_file(item, run.runId, inner_kind)
                                if path is not None:
                                    url = self._archive_url_for(run, path)
                                    if url not in bucket:
                                        bucket.append(url)
                    if grouped:
                        for (inner_key, inner_kind), urls in grouped.items():
                            if urls:
                                result.append({"key": inner_key, "stepId": step_id, "type": f"{inner_kind}_list", "value": urls})
                        continue
                if isinstance(value, str) and port_type in {"text", "string", "markdown"}:
                    result.append({"key": key, "stepId": step_id, "type": "text", "value": value})
                elif isinstance(value, (dict, list)) and (
                    port_type in {"json", "object", "array"}
                    or (not port_type and not (isinstance(value, dict) and value.get("__zaneRuntime") == "media"))
                ):
                    result.append({"key": key, "stepId": step_id, "type": "json", "value": value})
        return result

    async def _source_run(self, run_id: str, execution: PackageExecution) -> RunDetailResponse:
        run = await self._runs.get_run(run_id, owner_scope=execution.owner_user_id)
        parent = await self._packages.get_package_run(run.packageRunId) if run.packageRunId else None
        if (run.status != "completed" or run.ownerUserId != execution.owner_user_id or parent is None
                or parent.package_id != execution.package_id or parent.owner_user_id != execution.owner_user_id):
            raise ApiError(404, "OBJECT_NOT_FOUND", "场景包产物不存在")
        return run
    async def save_asset(self, request: Any, _media: Any, execution: PackageExecution) -> dict[str, Any]:
        source = request.get("source") if isinstance(request, dict) else None
        contract = self._extensions.for_package(execution.package_id)
        if contract is None or not contract.asset_save or not isinstance(source, dict):
            raise ApiError(400, "INVALID_ASSET_REFERENCE", "需要已归档的来源图片")
        run_id, key, index = source.get("runId"), source.get("outputKey"), source.get("mediaIndex", 0)
        if not isinstance(run_id, str) or not isinstance(key, str) or type(index) is not int or index < 0:
            raise ApiError(400, "INVALID_ASSET_REFERENCE", "来源图片引用无效")
        run = await self._source_run(run_id, execution)
        outputs = self._outputs(run)
        all_approved = list(dict.fromkeys(
            url for output in outputs if output["type"] == "image_list"
            for url in output["value"]
        ))
        chosen_url: str | None = None
        if isinstance(_media, str) and _media in all_approved:
            chosen_url = _media
        else:
            key_batches = [
                list(dict.fromkeys(output["value"]))
                for output in outputs
                if output["key"] == key and output["type"] == "image_list" and output["value"]
            ]
            if not key_batches:
                key_batches = [
                    list(dict.fromkeys(output["value"]))
                    for output in outputs
                    if output["type"] == "image_list" and output["value"]
                ]
            urls = key_batches[-1] if key_batches else []
            chosen_url = urls[index] if index < len(urls) else None
        path = self._archive_file(chosen_url, run.runId, "image") if chosen_url else None
        if path is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "来源图片不存在")
        with path.open("rb") as file:
            content = file.read(MAX_REFERENCE_IMAGE_BYTES + 1)
        if len(content) > MAX_REFERENCE_IMAGE_BYTES:
            raise ApiError(413, "ASSET_MEDIA_TOO_LARGE", "来源图片超过 20MB")
        saved = await self._assets.upload_asset(
            raw_bytes=content, raw_filename_header=path.name, asset_id=None,
            name=str(request.get("name") or path.name), kind="image", project=execution.package_id,
            owner_user_id=execution.owner_user_id, expected_revision=None, enforce_quota=False,
        )
        return {"reference": saved.reference}

    async def _export_source(self, source: Any, kind: str, execution: PackageExecution) -> tuple[bytes, str]:
        match = _ARCHIVE_URL.fullmatch(source) if isinstance(source, str) else None
        if match is None:
            raise ApiError(400, "INVALID_EXPORT_SOURCE", "仅接受本人同包归档链接或固定版本图片素材")
        run = await self._source_run(match[1], execution)
        path = self._archive_file(source, run.runId, kind)
        approved = {url for output in self._outputs(run) if output["type"] == f"{kind}_list"
                    for url in output["value"]}
        if path is None or not any(self._archive_file(url, run.runId, kind) == path for url in approved):
            raise ApiError(404, "OBJECT_NOT_FOUND", "导出来源不是已归档产物")
        if path.stat().st_size > _EXPORT_LIMIT_BYTES:
            raise ApiError(413, "EXPORT_TOO_LARGE", "导出媒体超过 512MB")
        return path.read_bytes(), path.suffix.lower()

    def _export_path(self, package_run_id: str, filename: str = _EXPORT_FILENAME) -> Path:
        if not _PACKAGE_RUN_ID.fullmatch(package_run_id):
            raise ApiError(400, "INVALID_REQUEST", "场景包运行 ID 无效")
        return resolve_contained_path(self._export_root, f"{package_run_id}/{filename}")

    async def _ffmpeg_path(self) -> str:
        if self._video_postproc is not None:
            try:
                settings = await self._video_postproc.read()
            except Exception:
                settings = {}
            probe = str((settings or {}).get("ffprobePath") or "")
            if probe:
                for name in ("ffmpeg.exe", "ffmpeg"):
                    candidate = Path(probe).with_name(name)
                    if candidate.is_file():
                        return str(candidate)
        resolved = os.environ.get("FFMPEG_PATH") or shutil.which("ffmpeg")
        if resolved:
            return resolved
    async def _probe_media_info(self, video_path: Path) -> dict[str, Any]:
        ffprobe = await self._ffprobe_path()
        code, stdout, _stderr = await run_process(
            [
                ffprobe, "-v", "error", "-print_format", "json",
                "-show_format", "-show_streams", str(video_path),
            ],
            cwd=video_path.parent,
            timeout_seconds=20,
        )
        if code != 0 or not stdout:
            return {}
        try:
            return json.loads(stdout.decode("utf-8", "replace"))
        except Exception:
            return {}

    async def _run_video_qc(self, video_path: Path, work_dir: Path) -> dict[str, Any] | None:
        try:
            ffmpeg = await self._ffmpeg_path()
            probe_data: dict[str, Any] | None = None
            try:
                probe_data = await self._probe_media_info(video_path) or None
            except Exception:
                probe_data = None
            _q_code, _q_out, q_err = await run_process(
                [
                    ffmpeg, "-nostdin", "-hide_banner", "-v", "info",
                    "-i", str(video_path),
                    "-vf", "blackdetect=d=0.25:pix_th=0.10,freezedetect=n=0.003:d=0.6",
                    "-af", "volumedetect,silencedetect=n=-40dB:d=1.5",
                    "-f", "null", "-",
                ],
                cwd=work_dir,
                timeout_seconds=_VIDEO_QC_TIMEOUT_SECONDS,
            )
            return parse_video_qc_output(q_err.decode("utf-8", "replace"), probe_data)
        except Exception:
            return None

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
        backend = plan.get("exportBackend", "ffmpeg")
        if not isinstance(backend, str) or backend not in ("ffmpeg", "concat"):
            raise ApiError(400, "INVALID_EXPORT_PLAN", "exportBackend 只接受 ffmpeg 或 concat")
        if backend == "concat":
            return await self._compose_episode_active(plan, execution, None)
        async with execution_cancel(execution) as cancel:
            return await self._compose_episode_active(plan, execution, cancel)

    async def _compose_episode_active(
        self, plan: dict[str, Any], execution: PackageExecution, cancel: asyncio.Event | None,
    ) -> dict[str, Any]:
        backend = plan.get("exportBackend", "ffmpeg")
        if not isinstance(backend, str) or backend not in ("ffmpeg", "concat"):
            raise ApiError(400, "INVALID_EXPORT_PLAN", "exportBackend 只接受 ffmpeg 或 concat")
        fallback_reason: str | None = None
        if backend == "concat":
            timeout_reason = "concat_timeout"
            commit = concat_backend.ExportCommit()

            async def export() -> dict[str, Any]:
                nonlocal timeout_reason
                segments = await self._episode_segments(plan, execution)
                feature = concat_backend.unsupported_feature(plan)
                if feature is not None:
                    raise concat_backend.ConcatBackendError(f"unsupported_feature:{feature}")
                timeout_reason = "concat_busy"
                async with self._concat_lock:
                    timeout_reason = "concat_timeout"
                    return await self._concat_export(plan, execution, segments, commit=commit)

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
                return await self._compose_episode_ffmpeg_result(plan, execution, fallback_cancel, fallback_reason)
        return await self._compose_episode_ffmpeg_result(plan, execution, cancel, fallback_reason)

    async def _compose_episode_ffmpeg_result(
        self, plan: dict[str, Any], execution: PackageExecution, cancel: asyncio.Event, fallback_reason: str | None,
    ) -> dict[str, Any]:
        result = await self._compose_episode_ffmpeg(plan, execution, cancel)
        target = self._export_path(execution.package_run_id, _EPISODE_FILENAME)
        editing_receipt = result.get("editingPlan") or {}
        try:
            edit_result = concat_backend.write_edit_result(
                target, result["url"], backend="ffmpeg", plan_schema=editing_receipt.get("schema"),
                plan_sha256=editing_receipt.get("sha256"), probe=(result.get("qc") or {}).get("probe") or {},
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
        *, commit: concat_backend.ExportCommit | None = None,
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
            clip_entries = await self._resolve_episode_clips(segments, execution, root)
            editing_plan, _receipt = await prepare_plan(project_target, root)
            return editing_plan

        async def prepare_publication(
            editing_plan: dict[str, Any], root: Path,
        ) -> tuple[list[tuple[Path, Path]], dict[str, Any]]:
            if plan.get("emitEditingPlan") is not True:
                return [], {}
            try:
                warning = self._editing_plan_roots_warning(target.parent)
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
                    "warnings": [*receipt["warnings"], *([warning] if warning is not None else [])],
                }}
            except ApiError as error:
                reason = "concat_timeout" if error.status_code == 504 else "concat_failed:editing_plan_probe_failed"
                raise concat_backend.ConcatBackendError(reason) from error
            except (ValueError, KeyError, TypeError) as error:
                raise concat_backend.ConcatBackendError("unsupported_feature:editing_plan_invalid") from error
            except OSError as error:
                raise concat_backend.ConcatBackendError("concat_failed:editing_plan_io") from error

        return await concat_backend.export_episode(
            target, url, build_plan, self._probe_media_info, timeout_seconds=_COMPOSE_TIMEOUT_SECONDS,
            is_cancel_requested=execution.is_cancel_requested, prepare_publication=prepare_publication, commit=commit,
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
                    receipt = await verify_mixed_clip(self, execution, ticket, path, int(actual_has_audio))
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
                font_path=resolve_cjk_font_path(),
                filter_script_path=work_dir / "episode_filter.ffscript",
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
        code, stdout, stderr = await run_process(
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
            p_code, p_out, _p_err = await run_process(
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
                code, _stdout, _stderr = await run_process(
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
                os_code, _os_out, _os_err = await run_process(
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
                cs_code, _cs_out, _cs_err = await run_process(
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

                _q_code, _q_out, q_err = await run_process(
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
            code, _stdout, _stderr = await run_process(
                [ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
                 "-c", "copy", "-movflags", "+faststart", "-f", "mp4", str(out_path)],
                cwd=work_dir, timeout_seconds=_COMPOSE_TIMEOUT_SECONDS,
            )
            if code != 0 or not out_path.is_file() or out_path.stat().st_size <= 0:
                code2, _stdout2, stderr2 = await run_process(
                    [ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
                     "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
                     "-c:a", "aac", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", "-f", "mp4", str(out_path)],
                    cwd=work_dir, timeout_seconds=_COMPOSE_TIMEOUT_SECONDS,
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

    async def write_export(self, plan: dict[str, Any], execution: PackageExecution) -> dict[str, Any]:
        if not isinstance(plan, dict) or execution.package_run_id is None:
            raise ApiError(400, "INVALID_EXPORT_PLAN", "导出需要有效场景包运行")
        contract = self._extensions.for_package(execution.package_id)
        kind = plan.get("kind")
        if contract is None or kind not in contract.export_kinds:
            raise ApiError(400, "INVALID_EXPORT_PLAN", "未支持的场景包导出计划")
        handlers = {
            "episode-video": self._compose_episode,
            "video-keyframes": self._extract_video_keyframes,
            "split-storyboard-panels": self._split_storyboard_panels,
            "concat-segment-clips": self._concat_segment_clips,
        }
        handler = handlers.get(kind) if isinstance(kind, str) else None
        if handler is not None:
            return await handler(plan, execution)
        extension_handler = contract.export_handlers.get(kind) if isinstance(kind, str) else None
        if extension_handler is not None:
            return await extension_handler(self, plan, execution)
        if kind != "story-timeline":
            raise ApiError(400, "INVALID_EXPORT_PLAN", "未支持的场景包导出计划")
        parent = await self._packages.get_package_run(execution.package_run_id)
        if parent is None or parent.package_id != execution.package_id or parent.owner_user_id != execution.owner_user_id:
            raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行不存在")
        sources = plan.get("images")
        if not isinstance(sources, list) or not 1 <= len(sources) <= _EXPORT_MEDIA_LIMIT:
            raise ApiError(400, "INVALID_EXPORT_PLAN", "需要 1 至 200 张图片")
        texts = {"subtitles.srt": plan.get("srt"), "timeline.fcpxml": plan.get("fcpxml")}
        if any(not isinstance(value, str) or not value or len(value.encode("utf-8")) > 1024 * 1024
               for value in texts.values()):
            raise ApiError(400, "INVALID_EXPORT_PLAN", "字幕或时间线为空或超过 1MB")
        entries = {name: value.encode("utf-8") for name, value in texts.items()}
        total = sum(map(len, entries.values()))
        for index, source in enumerate(sources):
            content, suffix = await self._export_source(source, "image", execution)
            if suffix not in _MEDIA_SUFFIXES:
                raise ApiError(400, "INVALID_EXPORT_SOURCE", "导出媒体格式不支持")
            entries[f"image-{index + 1}{suffix}"] = content
            total += len(content)
            if total > _EXPORT_LIMIT_BYTES:
                raise ApiError(413, "EXPORT_TOO_LARGE", "导出总大小超过 512MB")
        if plan.get("audio"):
            content, suffix = await self._export_source(plan["audio"], "audio", execution)
            if suffix not in _MEDIA_SUFFIXES or total + len(content) > _EXPORT_LIMIT_BYTES:
                raise ApiError(413, "EXPORT_TOO_LARGE", "旁白格式不支持或导出超过 512MB")
            entries[f"narration{suffix}"] = content
        target = self._export_path(execution.package_run_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with ZipFile(target, "w") as archive:
                for name, content in entries.items():
                    archive.writestr(name, content)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        url = f"/api/v1/self/packages/{execution.package_id}/runs/{execution.package_run_id}/export"
        return {"srt": {"path": "subtitles.srt"}, "fcpxml": {"path": "timeline.fcpxml"},
                "bundle": {"path": url}, "entries": list(entries)}

    async def read_export(
        self,
        package_id: str,
        package_run_id: str,
        principal: Principal,
        *,
        range_header: str | None = None,
        if_none_match: str | None = None,
        cache_control: str | None = None,
        method: str = "GET",
        file: str | None = None,
    ) -> OperationResult:
        parent = await self._packages.get_package_run(package_run_id)
        if (parent is None or parent.status != "completed" or parent.package_id != package_id
                or (principal.role != "admin" and parent.owner_user_id != principal.user_id)):
            raise ApiError(404, "OBJECT_NOT_FOUND", "导出文件不存在")

        def _serve(path: Path, media_type: str, filename: str, disposition: str) -> OperationResult:
            st = path.stat()
            res = serve_media_file(
                path,
                declared_mime=media_type,
                filename_hints=(filename,),
                sha256_hint=f"{st.st_mtime_ns:x}{st.st_size:x}".ljust(16, "0"),
                range_header=range_header,
                if_none_match=if_none_match,
                cache_control=cache_control,
                method=method,
            )
            headers = {**(res.headers or {}), "Content-Disposition": f'{disposition}; filename="{filename}"'}
            if media_type.startswith(("video/", "audio/")):
                headers["Content-Security-Policy"] = "default-src 'none'; media-src 'self'; style-src 'unsafe-inline'"
            return OperationResult(
                status_code=res.status_code,
                headers=headers,
                raw_body=res.raw_body,
                media_type=res.media_type,
            )

        if file is not None:
            if file not in ("editing_plan_v1.json", "edit_result.json") and re.fullmatch(
                r"editing_media/[A-Za-z0-9][A-Za-z0-9._-]{0,127}", file
            ) is None:
                raise ApiError(404, "OBJECT_NOT_FOUND", "导出文件不存在")
            path = resolve_contained_path(self._export_path(package_run_id).parent, file)
            if not path.is_file():
                raise ApiError(404, "OBJECT_NOT_FOUND", "导出文件不存在")
            media_type = (
                "application/json" if file in ("editing_plan_v1.json", "edit_result.json")
                else detect_media_mime_type(None, path.name)
            )
            disposition = "inline" if media_type.startswith(("video/", "audio/")) else "attachment"
            return _serve(path, media_type, path.name, disposition)

        contract = self._extensions.for_package(package_id)
        if contract is not None and contract.export_video_filename is not None:
            video_path = self._export_path(package_run_id, contract.export_video_filename)
            if video_path.is_file():
                return _serve(video_path, "video/mp4", contract.export_video_filename, "inline")
            if contract.export_strict_video:
                raise ApiError(404, "OBJECT_NOT_FOUND", "导出文件不存在")
        path = self._export_path(package_run_id)
        if not path.is_file():
            raise ApiError(404, "OBJECT_NOT_FOUND", "导出文件不存在")
        return _serve(path, "application/zip", _EXPORT_FILENAME, "attachment")
