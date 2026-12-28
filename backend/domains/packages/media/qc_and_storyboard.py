"""Video QC output parsing and storyboard panel detection/cropping helpers."""
from __future__ import annotations

import json
import math
import re
from typing import Any

from backend.core.errors import ApiError

_BLACK_RE = re.compile(
    r"black_start:(?P<start>[0-9.]+)\s+black_end:(?P<end>[0-9.]+)\s+black_duration:(?P<dur>[0-9.]+)"
)
_FREEZE_START_RE = re.compile(r"freeze_start:\s*(?P<start>[0-9.]+)")
_FREEZE_END_RE = re.compile(r"freeze_end:\s*(?P<end>[0-9.]+)")
_FREEZE_DUR_RE = re.compile(r"freeze_duration:\s*(?P<dur>[0-9.]+)")
_MEAN_VOL_RE = re.compile(r"mean_volume:\s*(?P<val>-?[0-9.]+)\s*dB")
_MAX_VOL_RE = re.compile(r"max_volume:\s*(?P<val>-?[0-9.]+)\s*dB")
_SILENCE_END_RE = re.compile(r"silence_end:\s*(?P<end>[0-9.]+)\s*\|\s*silence_duration:\s*(?P<dur>[0-9.]+)")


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
