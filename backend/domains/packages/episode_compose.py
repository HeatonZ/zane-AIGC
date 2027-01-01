"""NLE episode composition helpers: frame-accurate trimming, post-production overlays, multi-track audio mix, and anti-clipping limiter."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class EpisodeClipSpec:
    path: Path
    duration_sec: float
    has_audio: bool
    trim_start: float | None = None
    trim_end: float | None = None
    j_cut_sec: float = 0.0
    l_cut_sec: float = 0.0
    keep_audio: bool | None = None
    gain_db: float = 0.0

@dataclass(frozen=True)
class EpisodeOverlaySpec:
    kind: str  # "text" | "ugc_caption" | "number" | "stamp" | "inner_monologue"
    text: str
    start_sec: float
    end_sec: float
    position: str = "bottom"
    font_size: int | None = None
    color: str | None = None
    bold: bool = False
    border_w: int | None = None
    box: bool = False
    line_height_ratio: float | None = None
    y_percent: float | None = None
    x_align: str | None = None
    max_lines: int | None = None
    border_color: str | None = None

@dataclass(frozen=True)
class EpisodeSfxSpec:
    path: Path
    start_sec: float
    volume: float = 0.85


@dataclass(frozen=True)
class EpisodeFxSpec:
    kind: str  # "shake" | "flash_white" | "flash_black" | "punch_zoom"
    start_sec: float
    duration_sec: float = 0.25
    intensity: float = 1.0


@dataclass(frozen=True)
class EpisodeDubSpec:
    path: Path
    start_sec: float
    duration_sec: float | None = None
    volume: float = 1.0
    replace_mode: str = "mute_original"  # "mute_original" | "duck_original" | "mix"


def _episode_clip_bounds(clip: EpisodeClipSpec) -> tuple[float, float, float]:
    start = max(0.0, float(clip.trim_start)) if clip.trim_start is not None else 0.0
    raw_end = float(clip.trim_end) if clip.trim_end is not None else clip.duration_sec
    end = max(start + 0.1, min(raw_end, clip.duration_sec)) if clip.duration_sec > 0 else max(start + 0.1, raw_end)
    return start, end, max(0.1, end - start)


def _episode_jl_audio_bounds(
    clip: EpisodeClipSpec, start: float, end: float, video_start: float,
) -> tuple[float, float, float, float]:
    j_sec = max(0.0, min(2.0, float(clip.j_cut_sec or 0.0)))
    l_sec = max(0.0, min(2.0, float(clip.l_cut_sec or 0.0)))
    timeline_start = max(0.0, video_start - j_sec)
    source_start = max(0.0, start - (video_start - timeline_start))
    source_end = min(clip.duration_sec, end + l_sec) if clip.duration_sec > 0 else end + l_sec
    return timeline_start, source_start, source_end, max(0.05, source_end - source_start)


def effective_episode_audio_cuts(
    clips: list[EpisodeClipSpec], *, keep_original_audio: bool = True, original_volume: float = 1.0,
) -> dict[str, list[float]]:
    bounds = [_episode_clip_bounds(clip) for clip in clips]
    total_duration = sum(duration for _start, _end, duration in bounds)
    video_start = 0.0
    effective_j: list[float] = []
    effective_l: list[float] = []
    for clip, (start, end, duration) in zip(clips, bounds, strict=True):
        actual_j = actual_l = 0.0
        keep_clip_audio = clip.has_audio and (keep_original_audio if clip.keep_audio is None else clip.keep_audio)
        if keep_clip_audio and original_volume > 0:
            timeline_start, _source_start, _source_end, audio_duration = _episode_jl_audio_bounds(clip, start, end, video_start)
            actual_j = video_start - timeline_start
            actual_l = max(0.0, min(total_duration, timeline_start + audio_duration) - (video_start + duration))
        effective_j.append(round(actual_j, 6))
        effective_l.append(round(actual_l, 6))
        video_start += duration
    return {"effectiveJCutSec": effective_j, "effectiveLCutSec": effective_l}


ROOM_TONE_PRESETS: dict[str, str] = {
    "quiet_room": "anoisesrc=color=brown:r=48000:a=0.008,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,highpass=f=45,lowpass=f=220",
    "night_exterior": "anoisesrc=color=pink:r=48000:a=0.006,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,highpass=f=60,lowpass=f=460",
    "tension_drone": "anoisesrc=color=brown:r=48000:a=0.014,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,highpass=f=36,lowpass=f=135",
}


def needs_nle_pipeline(plan: dict[str, Any]) -> bool:
    """Return True when the episode compose plan requests trimming, J/L-cut, FX, dubbing, overlays, room tone, audio mixing, or peak limiting."""
    if not isinstance(plan, dict):
        return False
    req_w = plan.get("targetWidth")
    req_h = plan.get("targetHeight")
    if isinstance(req_w, (int, float)) and isinstance(req_h, (int, float)) and int(req_w) >= 64 and int(req_h) >= 64:
        return True
    if str(plan.get("roomTone") or "").strip().lower() in ROOM_TONE_PRESETS:
        return True
    if plan.get("keepOriginalAudio") is False:
        return True
    if plan.get("audioLimiter") is True:
        return True
    if plan.get("bgmAudio"):
        return True
    if isinstance(plan.get("sfxTracks"), list) and len(plan["sfxTracks"]) > 0:
        return True
    if isinstance(plan.get("dubTracks"), list) and len(plan["dubTracks"]) > 0:
        return True
    if isinstance(plan.get("fxEvents"), list) and len(plan["fxEvents"]) > 0:
        return True
    if isinstance(plan.get("overlays"), list) and len(plan["overlays"]) > 0:
        return True
    orig_vol = plan.get("originalVolume")
    if isinstance(orig_vol, (int, float)) and abs(float(orig_vol) - 1.0) > 1e-3:
        return True
    segments = plan.get("segments")
    if isinstance(segments, list):
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            if (
                seg.get("trimStart") is not None
                or seg.get("trimEnd") is not None
                or seg.get("durationSec") is not None
                or seg.get("autoTrimSpeechTail") is True
                or (isinstance(seg.get("jCutSec"), (int, float)) and float(seg["jCutSec"]) > 0)
                or (isinstance(seg.get("lCutSec"), (int, float)) and float(seg["lCutSec"]) > 0)
            ):
                return True
    return False


def resolve_cjk_font_path() -> str | None:
    candidates = [
        Path("C:/Windows/Fonts/msyh.ttc"),
        Path("C:/Windows/Fonts/msyhbd.ttc"),
        Path("C:/Windows/Fonts/simhei.ttf"),
        Path("C:/Windows/Fonts/simsun.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
        Path("/System/Library/Fonts/PingFang.ttc"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.as_posix()
    return None
def resolve_cjk_bold_font_path() -> str | None:
    candidates = [
        Path("C:/Windows/Fonts/msyhbd.ttc"),
        Path("C:/Windows/Fonts/simhei.ttf"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
        Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc"),
        Path("/System/Library/Fonts/PingFang.ttc"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.as_posix()
    return resolve_cjk_font_path()


def _char_display_width(ch: str) -> float:
    if ch.isspace():
        return 0.35
    code = ord(ch)
    if code < 128:
        return 0.56
    return 1.0


_NO_LINE_START_PUNCT = frozenset("。，、！？；：”’》）】…,.!?;:)]}")
_WRAP_BREAK_CHARS = frozenset("，。！？；：、,.!?;: ）】》」』")


def _text_units(text: str) -> float:
    return sum(_char_display_width(c) for c in text)


def _word_wrap_two_lines(words: list[str], max_units: float) -> tuple[str, str] | None:
    """Split word list into two lines near the visual midpoint without ever breaking a word."""
    if len(words) < 2:
        return None
    half = _text_units(" ".join(words)) / 2.0
    best_pair: tuple[str, str] | None = None
    best_key: tuple[int, float] | None = None
    for i in range(1, len(words)):
        left = " ".join(words[:i])
        right = " ".join(words[i:])
        left_u = _text_units(left)
        right_u = _text_units(right)
        overflow = max(0.0, left_u - max_units) + max(0.0, right_u - max_units)
        if overflow <= 1e-6:
            key = (0, abs(left_u - right_u) + abs(left_u - half))
        else:
            key = (1, overflow * 10.0 + abs(left_u - right_u))
        if best_key is None or key < best_key:
            best_key = key
            best_pair = (left, right)
    return best_pair


_WRAP_TOKEN_RE = re.compile(r"\S+")


def _wrap_space_text_by_word(para: str, max_units: float) -> list[str]:
    """Greedy wrap on whitespace-separated chunks: never splits a chunk mid-word.

    For pure CJK paragraphs containing spaces, CJK characters can still break
    individually so width budget is respected.
    """
    lines: list[str] = []
    cur = ""
    cur_w = 0.0
    for chunk in _WRAP_TOKEN_RE.findall(para):
        pieces = [chunk]
        if sum(_text_units(piece) for piece in pieces) > max_units and not re.search(r"[A-Za-z0-9]", chunk):
            pieces = list(chunk)
        for piece in pieces:
            pw = _text_units(piece)
            sep_w = _char_display_width(" ") if cur else 0.0
            if cur and cur_w + sep_w + pw > max_units:
                lines.append(cur)
                cur = piece
                cur_w = pw
            else:
                cur = f"{cur} {piece}" if cur and re.search(r"[A-Za-z0-9]", cur + piece) else (cur + piece if cur else piece)
                cur_w = _text_units(cur)
    if cur:
        lines.append(cur)
    return lines


def _balanced_two_line_split(para: str, max_units: float) -> tuple[str, str] | None:
    """When a paragraph fits comfortably on two lines, split near the visual midpoint at word/punctuation boundary."""
    total_units = _text_units(para)
    if total_units <= max_units or total_units > max_units * 1.95:
        return None
    if " " in para.strip():
        # Space-separated (Latin) text: candidate cuts only at whitespace boundaries.
        words = para.split()
        if len(words) < 2:
            return None
        best_idx = 0
        best_dist = float("inf")
        acc = 0.0
        for i, ch in enumerate(para):
            acc += _char_display_width(ch)
            if ch == " ":
                left = para[:i].strip()
                right = para[i:].strip()
                if not left or not right:
                    continue
                left_u = _text_units(left)
                right_u = _text_units(right)
                if left_u > max_units or right_u > max_units:
                    continue
                dist = abs(acc - total_units / 2.0)
                if dist < best_dist:
                    best_dist = dist
                    best_idx = i
        if best_idx <= 0:
            return None
        return para[:best_idx].strip(), para[best_idx:].strip()
    half = total_units / 2.0
    best_idx = -1
    best_dist = float("inf")
    running = 0.0
    for idx, ch in enumerate(para):
        running += _char_display_width(ch)
        if ch not in _WRAP_BREAK_CHARS:
            continue
        split_at = idx + 1
        left = para[:split_at].strip()
        right = para[split_at:].strip()
        if not left or not right:
            continue
        left_u = _text_units(left)
        right_u = _text_units(right)
        if left_u > max_units or right_u > max_units:
            continue
        if len(right) <= 2 or right[0] in _NO_LINE_START_PUNCT:
            continue
        dist = abs(running - half)
        if dist < best_dist:
            best_dist = dist
            best_idx = split_at
    if best_idx > 0:
        return para[:best_idx].strip(), para[best_idx:].strip()
    return None


def _wrap_overlay_text(
    raw: str,
    font_size: int,
    video_width: int | None,
    kind: str,
    max_lines: int | None = None,
) -> tuple[str, int]:
    """Auto-wrap long subtitle lines and adaptively cap font size so text never clips off-screen."""
    normalized = str(raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized or not video_width or video_width <= 0:
        return normalized, font_size

    effective_size = font_size
    if kind in ("text", "inner_monologue"):
        single_line = " ".join(p.strip() for p in normalized.split("\n") if p.strip())
        max_for_width = max(20, int(round(video_width * (0.052 if video_width <= 800 else 0.036))))
        effective_size = min(effective_size, max_for_width)
        total_units = sum(_char_display_width(c) for c in single_line)
        max_line_px = max(120.0, float(video_width) * 0.90)
        fit_size = int(max_line_px / max(1.0, total_units * 1.04))
        if fit_size >= 16:
            return single_line, max(16, min(effective_size, fit_size))
        effective_size = 16
        normalized = single_line
    elif kind == "ugc_caption":
        # UGC ad captions: respect user max_lines (1, 2, or 3; default 2).
        cap_lines = max(1, min(3, int(max_lines))) if max_lines else 2
        single_line = " ".join(p.strip() for p in normalized.split("\n") if p.strip())
        max_line_px = max(120.0, float(video_width) * 0.88)
        total_units = sum(_char_display_width(c) for c in single_line)
        line_budget = 0.98 if cap_lines == 1 else (1.92 if cap_lines == 2 else 2.85)
        while effective_size > 20:
            cap_units = max(5.0, max_line_px / max(12.0, float(effective_size) * 1.04))
            if total_units <= cap_units * line_budget:
                break
            effective_size -= 2
        cap_units = max(5.0, max_line_px / max(12.0, float(effective_size) * 1.04))
        if cap_lines == 1 or total_units <= cap_units:
            return single_line, effective_size
        if cap_lines == 2:
            balanced = _balanced_two_line_split(single_line, cap_units)
            if balanced is not None:
                return f"{balanced[0]}\n{balanced[1]}", effective_size
            if " " in single_line and re.search(r"[A-Za-z0-9]", single_line):
                words = single_line.split()
                pair = _word_wrap_two_lines(words, cap_units)
                if pair is not None:
                    return f"{pair[0]}\n{pair[1]}", effective_size
                wrapped = _wrap_space_text_by_word(single_line, cap_units)
                return "\n".join(wrapped[:cap_lines]) if wrapped else single_line, effective_size
            half = total_units / 2.0
            acc = 0.0
            split_at = max(1, len(single_line) // 2)
            for idx, ch in enumerate(single_line):
                acc += _char_display_width(ch)
                if acc >= half:
                    split_at = idx + 1
                    break
            while split_at < len(single_line) and single_line[split_at] in _NO_LINE_START_PUNCT:
                split_at += 1
            left = single_line[:split_at].strip()
            right = single_line[split_at:].strip()
            if left and right:
                return f"{left}\n{right}", effective_size
            return single_line, effective_size
        # cap_lines == 3: fall through to general multi-line wrap below with single_line
        normalized = single_line
    max_line_px = max(120.0, float(video_width) * 0.90)
    max_units = max(6.0, max_line_px / max(12.0, float(effective_size) * 1.04))

    wrapped_lines: list[str] = []
    for paragraph in normalized.split("\n"):
        para = paragraph.strip()
        if not para:
            continue
        if " " in para and re.search(r"[A-Za-z0-9]", para):
            wrapped_lines.extend(_wrap_space_text_by_word(para, max_units))
            continue
        balanced = _balanced_two_line_split(para, max_units)
        if balanced is not None:
            wrapped_lines.extend(balanced)
            continue
        cur = ""
        cur_w = 0.0
        for ch in para:
            w = _char_display_width(ch)
            if cur and cur_w + w > max_units:
                # Never push closing/comma punctuation onto the start of the next line.
                if ch in _NO_LINE_START_PUNCT:
                    cur += ch
                    cur_w += w
                    continue
                # Prefer breaking after the last natural punctuation mark in the second half of the line
                split_idx = -1
                for i in range(len(cur) - 1, max(0, len(cur) // 2) - 1, -1):
                    if cur[i] in _WRAP_BREAK_CHARS:
                        rem_candidate = cur[i + 1:].lstrip()
                        if not rem_candidate or rem_candidate[0] not in _NO_LINE_START_PUNCT:
                            split_idx = i + 1
                            break
                if split_idx > 0 and split_idx < len(cur):
                    wrapped_lines.append(cur[:split_idx].strip())
                    rem = cur[split_idx:].lstrip()
                    cur = rem + ch
                    cur_w = sum(_char_display_width(c) for c in cur)
                else:
                    wrapped_lines.append(cur.strip())
                    cur = ch.lstrip()
                    cur_w = sum(_char_display_width(c) for c in cur)
            else:
                cur += ch
                cur_w += w
        if cur.strip():
            wrapped_lines.append(cur.strip())

    return "\n".join(wrapped_lines) if wrapped_lines else normalized, effective_size


def _escape_drawtext_value(raw: str) -> str:
    text = str(raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    text = text.replace("\\", "\\\\")
    text = text.replace(":", "\\:")
    text = text.replace("'", "\\'")
    text = text.replace("%", "\\%")
    text = text.replace(",", "\\,")
    return text


def _escape_fontfile(path_str: str) -> str:
    return path_str.replace("\\", "/").replace(":", "\\:")


def _overlay_xy(position: str) -> tuple[str, str]:
    pos = (position or "bottom").strip().lower()
    mapping = {
        "top": ("(w-text_w)/2", "h*0.08"),
        "center": ("(w-text_w)/2", "(h-text_h)/2"),
        "lower_third": ("(w-text_w)/2", "h*0.74-text_h/2"),
        "bottom": ("(w-text_w)/2", "h*0.84-text_h/2"),
        "top_left": ("w*0.06", "h*0.08"),
        "top_right": ("w*0.94-text_w", "h*0.08"),
        "bottom_left": ("w*0.06", "h*0.84-text_h/2"),
        "bottom_right": ("w*0.94-text_w", "h*0.84-text_h/2"),
    }
    return mapping.get(pos, mapping["bottom"])


def build_drawtext_filter(
    overlay: EpisodeOverlaySpec,
    font_path: str | None,
    video_height: int,
    video_width: int | None = None,
) -> str:
    kind = (overlay.kind or "text").strip().lower()
    x_expr, y_expr = _overlay_xy(overlay.position)
    if overlay.x_align:
        align_norm = overlay.x_align.strip().lower()
        if align_norm == "left":
            x_expr = "w*0.06"
        elif align_norm == "right":
            x_expr = "w*0.94-text_w"
        elif align_norm == "center":
            x_expr = "(w-text_w)/2"
    if overlay.y_percent is not None:
        yp = max(5.0, min(95.0, float(overlay.y_percent)))
        y_expr = f"h*{yp / 100.0:.3f}-text_h/2"
    default_size = max(24, int(round(video_height * (0.052 if kind in ("number", "stamp") else 0.042))))
    font_size = max(16, min(160, int(overlay.font_size))) if overlay.font_size else default_size
    wrapped_text, font_size = _wrap_overlay_text(
        overlay.text, font_size, video_width, kind, max_lines=overlay.max_lines
    )
    if kind == "stamp":
        font_color = overlay.color or "#D91E18"
        box_color = "#FFFFFF@0.82"
        extra = "borderw=3:bordercolor=#D91E18:box=1:boxcolor=" + box_color + ":boxborderw=14:line_spacing=6"
    elif kind == "number":
        font_color = overlay.color or "#FFD54F"
        box_color = "#000000@0.78"
        extra = "borderw=2:bordercolor=#000000:box=1:boxcolor=" + box_color + ":boxborderw=14:line_spacing=6"
    elif kind == "inner_monologue":
        font_color = overlay.color or "#D8ECFF"
        extra = "borderw=3:bordercolor=#102030@0.92:shadowcolor=#000000@0.65:shadowx=0:shadowy=2:line_spacing=8"
    elif kind == "ugc_caption":
        font_color = overlay.color or "#FFFFFF"
        bw = max(0, min(10, int(overlay.border_w))) if overlay.border_w is not None else 4
        bcolor = (overlay.border_color or "#000000").strip()
        if "@" not in bcolor:
            bcolor += "@0.95"
        extra = f"borderw={bw}:bordercolor={bcolor}:shadowcolor=#000000@0.75:shadowx=0:shadowy=3:line_spacing=0"
        if overlay.box:
            extra += ":box=1:boxcolor=#000000@0.65:boxborderw=14"
    else:
        font_color = overlay.color or "#FFFFFF"
        extra = "borderw=3:bordercolor=#000000@0.92:shadowcolor=#000000@0.68:shadowx=0:shadowy=2:line_spacing=8"
    effective_font = resolve_cjk_bold_font_path() if (overlay.bold or kind == "ugc_caption") else font_path
    enable_expr = f"enable='between(t,{max(0.0, overlay.start_sec):.3f},{max(overlay.start_sec + 0.05, overlay.end_sec):.3f})'"

    # For multi-line ugc_caption, emit one centered/aligned drawtext per line with configurable line_height_ratio.
    if kind == "ugc_caption" and "\n" in wrapped_text:
        cap_lines = max(1, min(3, int(overlay.max_lines))) if overlay.max_lines else 2
        lines = [ln.strip() for ln in wrapped_text.split("\n") if ln.strip()][:cap_lines]
        if len(lines) > 1:
            lh_ratio = max(0.90, min(2.0, float(overlay.line_height_ratio))) if overlay.line_height_ratio else 1.06
            line_step = max(int(round(font_size * 0.90)), int(round(font_size * lh_ratio)))
            pos_norm = (overlay.position or "bottom").strip().lower()
            is_top_anchor = overlay.y_percent is None and pos_norm.startswith("top")
            filters_out: list[str] = []
            for idx, line_text in enumerate(lines):
                if is_top_anchor:
                    line_y = f"({y_expr})+{idx * line_step}" if idx > 0 else y_expr
                else:
                    offset = int(round((idx - (len(lines) - 1) / 2.0) * line_step))
                    line_y = f"({y_expr}){offset:+d}" if offset != 0 else y_expr
                line_parts = [
                    f"text='{_escape_drawtext_value(line_text)}'",
                    f"fontsize={font_size}",
                    f"fontcolor={font_color}",
                    f"x={x_expr}",
                    f"y={line_y}",
                    extra,
                    enable_expr,
                ]
                if effective_font:
                    line_parts.insert(0, f"fontfile='{_escape_fontfile(effective_font)}'")
                filters_out.append("drawtext=" + ":".join(line_parts))
            return ",".join(filters_out)
    parts = [
        f"text='{_escape_drawtext_value(wrapped_text)}'",
        f"fontsize={font_size}",
        f"fontcolor={font_color}",
        f"x={x_expr}",
        f"y={y_expr}",
        extra,
        enable_expr,
    ]
    if effective_font:
        parts.insert(0, f"fontfile='{_escape_fontfile(effective_font)}'")
    return "drawtext=" + ":".join(parts)


def _even_int(value: float) -> int:
    n = max(2, int(round(value)))
    return n if n % 2 == 0 else n + 1


def build_fx_filters(
    fx_events: list[EpisodeFxSpec],
    width: int,
    height: int,
) -> list[str]:
    """Build FFmpeg video filter chain segments for impact FX (shake, flash_white, flash_black, punch_zoom)."""
    out: list[str] = []
    for fx in fx_events:
        kind = (fx.kind or "").strip().lower()
        t0 = max(0.0, float(fx.start_sec))
        dur = max(0.06, min(3.0, float(fx.duration_sec or 0.25)))
        t1 = t0 + dur
        intensity = max(0.2, min(2.5, float(fx.intensity if fx.intensity is not None else 1.0)))

        if kind == "shake":
            pad_w = _even_int(width * 1.06)
            pad_h = _even_int(height * 1.06)
            amp_x = max(2, min((pad_w - width) // 2, int(round(width * 0.016 * intensity))))
            amp_y = max(2, min((pad_h - height) // 2, int(round(height * 0.012 * intensity))))
            x_expr = f"(iw-ow)/2+if(between(t\\,{t0:.3f}\\,{t1:.3f})\\,{amp_x}*sin(65*(t-{t0:.3f}))*(1-(t-{t0:.3f})/{dur:.3f})\\,0)"
            y_expr = f"(ih-oh)/2+if(between(t\\,{t0:.3f}\\,{t1:.3f})\\,{amp_y}*cos(82*(t-{t0:.3f}))*(1-(t-{t0:.3f})/{dur:.3f})\\,0)"
            out.append(f"scale={pad_w}:{pad_h},crop={width}:{height}:x='{x_expr}':y='{y_expr}'")
        elif kind in ("flash_white", "flash_black"):
            color = "white" if kind == "flash_white" else "black"
            alpha = min(0.95, max(0.25, 0.78 * intensity))
            out.append(
                f"drawbox=x=0:y=0:w=iw:h=ih:color={color}@{alpha:.2f}:t=fill:enable='between(t,{t0:.3f},{t1:.3f})'"
            )
        elif kind == "punch_zoom":
            # Smooth 1.0 -> (1 + 0.08*intensity) -> 1.0 center zoom pulse via pad/crop-safe scale+crop
            scale_factor = min(1.22, 1.0 + 0.08 * intensity)
            zw = _even_int(width * scale_factor)
            zh = _even_int(height * scale_factor)
            # Instantaneous punch-in during the impact window using conditional overlay-free crop via scale + enable-safe blend
            # Use crop on pre-scaled frame with time-gated subtle vertical punch + brightness emphasis
            amp_y = max(2, min((zh - height) // 2, int(round(height * 0.015 * intensity))))
            y_expr = f"(ih-oh)/2-if(between(t\\,{t0:.3f}\\,{t1:.3f})\\,{amp_y}*sin(3.14159*(t-{t0:.3f})/{dur:.3f})\\,0)"
            out.append(f"scale={zw}:{zh},crop={width}:{height}:x='(iw-ow)/2':y='{y_expr}'")
    return out


def build_episode_ffmpeg_args(
    *,
    ffmpeg: str,
    clips: list[EpisodeClipSpec],
    output_path: Path,
    width: int,
    height: int,
    fps: float = 24.0,
    overlays: list[EpisodeOverlaySpec] | None = None,
    fx_events: list[EpisodeFxSpec] | None = None,
    keep_original_audio: bool = True,
    original_volume: float = 1.0,
    bgm_path: Path | None = None,
    bgm_volume: float = 0.22,
    sfx_tracks: list[EpisodeSfxSpec] | None = None,
    dub_tracks: list[EpisodeDubSpec] | None = None,
    audio_limiter: bool = True,
    room_tone: str = "none",
    audio_crossfade_sec: float = 0.0,
    font_path: str | None = None,
    filter_script_path: Path | None = None,
    scale_mode: str = "contain",
) -> tuple[list[str], float]:
    """Build ffmpeg command and estimated total master duration for NLE episode assembly."""
    if not clips:
        raise ValueError("clips must be non-empty")

    safe_w = max(2, int(width) - (int(width) % 2))
    safe_h = max(2, int(height) - (int(height) % 2))
    safe_fps = max(12.0, min(60.0, float(fps or 24.0)))

    cmd: list[str] = [ffmpeg, "-nostdin", "-v", "error", "-y"]
    for clip in clips:
        cmd.extend(["-i", str(clip.path)])

    bgm_input_idx: int | None = None
    next_idx = len(clips)
    if bgm_path is not None:
        cmd.extend(["-stream_loop", "-1", "-i", str(bgm_path)])
        bgm_input_idx = next_idx
        next_idx += 1

    sfx_list = list(sfx_tracks or [])
    sfx_indices: list[tuple[int, EpisodeSfxSpec]] = []
    for sfx in sfx_list:
        cmd.extend(["-i", str(sfx.path)])
        sfx_indices.append((next_idx, sfx))
        next_idx += 1

    dub_list = list(dub_tracks or [])
    dub_indices: list[tuple[int, EpisodeDubSpec]] = []
    for dub in dub_list:
        cmd.extend(["-i", str(dub.path)])
        dub_indices.append((next_idx, dub))
        next_idx += 1

    has_jl_cut = any(
        (float(c.j_cut_sec or 0.0) > 0.0) or (float(c.l_cut_sec or 0.0) > 0.0)
        for c in clips
    )
    safe_xfade = max(0.0, min(0.15, float(audio_crossfade_sec or 0.0)))
    use_xfade_timeline = (not has_jl_cut) and safe_xfade > 0.0 and len(clips) > 1

    filters: list[str] = []
    concat_v_inputs: list[str] = []
    concat_va_inputs: list[str] = []
    jl_audio_labels: list[str] = []
    xf_audio_labels: list[str] = []
    total_duration = 0.0

    for idx, clip in enumerate(clips):
        start, end, clip_dur = _episode_clip_bounds(clip)
        v_start = total_duration
        total_duration += clip_dur

        if str(scale_mode or "contain").strip().lower() == "cover":
            scale_filter = (
                f"scale={safe_w}:{safe_h}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={safe_w}:{safe_h},setsar=1,format=yuv420p"
            )
        else:
            scale_filter = (
                f"scale={safe_w}:{safe_h}:force_original_aspect_ratio=decrease:flags=lanczos,"
                f"pad={safe_w}:{safe_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
            )
        v_chain = (
            f"[{idx}:v]"
            f"trim=start={start:.3f}:end={end:.3f},setpts=PTS-STARTPTS,"
            f"fps={safe_fps:.3f},"
            f"{scale_filter}"
            f"[v{idx}]"
        )
        filters.append(v_chain)
        concat_v_inputs.append(f"[v{idx}]")
        clip_gain_db = max(-12.0, min(12.0, float(clip.gain_db or 0.0)))
        clip_vol = max(0.0, min(4.0, float(original_volume) * (10.0 ** (clip_gain_db / 20.0))))

        if use_xfade_timeline:
            keep_clip_audio = clip.has_audio and (keep_original_audio if clip.keep_audio is None else clip.keep_audio)
            if keep_clip_audio:
                pad_left = min(safe_xfade * 0.5, start) if idx > 0 else 0.0
                pad_right = (
                    min(safe_xfade * 0.5, max(0.0, clip.duration_sec - end))
                    if (idx < len(clips) - 1 and clip.duration_sec > 0)
                    else 0.0
                )
                a_src_start = max(0.0, start - pad_left)
                a_src_end = min(clip.duration_sec, end + pad_right) if clip.duration_sec > 0 else end + pad_right
                a_dur = max(0.05, a_src_end - a_src_start)
                a_timeline_start = max(0.0, v_start - pad_left)
                delay_ms = max(0, int(round(a_timeline_start * 1000)))
                fade_in_d = min(max(0.015, safe_xfade * 0.5 + (pad_left if pad_left > 0 else 0.0)), a_dur * 0.2)
                fade_out_d = min(max(0.015, safe_xfade * 0.5 + (pad_right if pad_right > 0 else 0.0)), a_dur * 0.2)
                fade_out_st = max(0.0, a_dur - fade_out_d)
                a_chain = (
                    f"[{idx}:a]"
                    f"atrim=start={a_src_start:.3f}:end={a_src_end:.3f},asetpts=PTS-STARTPTS,"
                    f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                    f"volume={clip_vol:.3f},"
                    f"afade=t=in:st=0:d={fade_in_d:.3f}:curve=qsin,"
                    f"afade=t=out:st={fade_out_st:.3f}:d={fade_out_d:.3f}:curve=qsin,"
                    f"adelay={delay_ms}|{delay_ms}"
                    f"[axf{idx}]"
                )
                filters.append(a_chain)
                xf_audio_labels.append(f"[axf{idx}]")
        elif not has_jl_cut:
            keep_clip_audio = clip.has_audio and (keep_original_audio if clip.keep_audio is None else clip.keep_audio)
            if keep_clip_audio:
                fade_d = min(0.015, clip_dur * 0.2)
                fade_out_st = max(0.0, clip_dur - fade_d)
                a_chain = (
                    f"[{idx}:a]"
                    f"atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS,"
                    f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                    f"volume={clip_vol:.3f},"
                    f"afade=t=in:st=0:d={fade_d:.3f}:curve=qsin,"
                    f"afade=t=out:st={fade_out_st:.3f}:d={fade_d:.3f}:curve=qsin"
                    f"[a{idx}]"
                )
            else:
                a_chain = (
                    f"anullsrc=r=48000:cl=stereo,"
                    f"atrim=start=0:duration={clip_dur:.3f},asetpts=PTS-STARTPTS"
                    f"[a{idx}]"
                )
            filters.append(a_chain)
            concat_va_inputs.append(f"[v{idx}][a{idx}]")
        else:
            keep_clip_audio = clip.has_audio and (keep_original_audio if clip.keep_audio is None else clip.keep_audio)
            if keep_clip_audio:
                a_timeline_start, a_src_start, a_src_end, a_dur = _episode_jl_audio_bounds(clip, start, end, v_start)
                delay_ms = max(0, int(round(a_timeline_start * 1000)))
                fade_d = min(0.015, a_dur * 0.2)
                fade_out_st = max(0.0, a_dur - fade_d)
                a_chain = (
                    f"[{idx}:a]"
                    f"atrim=start={a_src_start:.3f}:end={a_src_end:.3f},asetpts=PTS-STARTPTS,"
                    f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                    f"volume={clip_vol:.3f},"
                    f"afade=t=in:st=0:d={fade_d:.3f}:curve=qsin,"
                    f"afade=t=out:st={fade_out_st:.3f}:d={fade_d:.3f}:curve=qsin,"
                    f"adelay={delay_ms}|{delay_ms}"
                    f"[ajl{idx}]"
                )
                filters.append(a_chain)
                jl_audio_labels.append(f"[ajl{idx}]")

    if use_xfade_timeline:
        filters.append(f"{''.join(concat_v_inputs)}concat=n={len(clips)}:v=1:a=0[vcat]")
        filters.append(
            f"anullsrc=r=48000:cl=stereo,atrim=start=0:duration={total_duration:.3f},asetpts=PTS-STARTPTS[abase]"
        )
        if xf_audio_labels:
            all_xf = ["[abase]", *xf_audio_labels]
            filters.append(
                f"{''.join(all_xf)}amix=inputs={len(all_xf)}:duration=first:dropout_transition=0:normalize=0[acat]"
            )
        else:
            filters.append("[abase]acopy[acat]")
    elif not has_jl_cut:
        filters.append(f"{''.join(concat_va_inputs)}concat=n={len(clips)}:v=1:a=1[vcat][acat]")
    else:
        filters.append(f"{''.join(concat_v_inputs)}concat=n={len(clips)}:v=1:a=0[vcat]")
        filters.append(
            f"anullsrc=r=48000:cl=stereo,atrim=start=0:duration={total_duration:.3f},asetpts=PTS-STARTPTS[abase]"
        )
        if jl_audio_labels:
            all_jl = ["[abase]", *jl_audio_labels]
            filters.append(
                f"{''.join(all_jl)}amix=inputs={len(all_jl)}:duration=first:dropout_transition=0:normalize=0[acat]"
            )
        else:
            filters.append("[abase]acopy[acat]")

    v_label = "vcat"
    fx_list = list(fx_events or [])
    if fx_list:
        fx_chain = build_fx_filters(fx_list, safe_w, safe_h)
        if fx_chain:
            filters.append(f"[{v_label}]{','.join(fx_chain)}[vfx]")
            v_label = "vfx"

    overlay_list = list(overlays or [])
    if overlay_list:
        draw_filters = [build_drawtext_filter(ov, font_path, safe_h, video_width=safe_w) for ov in overlay_list]
        filters.append(f"[{v_label}]{','.join(draw_filters)}[vout]")
        v_label = "vout"

    # Apply original-audio muting/ducking windows for independent dubbing tracks before mixing SFX/dubs
    orig_a_label = "acat"
    duck_filters: list[str] = []
    for dub in dub_list:
        mode = (dub.replace_mode or "mute_original").strip().lower()
        if mode not in ("mute_original", "duck_original"):
            continue
        if dub.duration_sec is None or float(dub.duration_sec) <= 0:
            continue
        t0 = max(0.0, float(dub.start_sec))
        t1 = t0 + max(0.05, float(dub.duration_sec))
        target_gain = 0.0 if mode == "mute_original" else 0.12
        duck_filters.append(f"volume={target_gain:.3f}:enable='between(t,{t0:.3f},{t1:.3f})'")
    if duck_filters:
        filters.append(f"[{orig_a_label}]{','.join(duck_filters)}[acat_duck]")
        orig_a_label = "acat_duck"

    audio_mix_labels: list[str] = [f"[{orig_a_label}]"]
    safe_room_tone = str(room_tone or "none").strip().lower()
    if safe_room_tone in ROOM_TONE_PRESETS:
        rt_fade = min(0.3, max(0.05, total_duration * 0.08))
        rt_fade_out_st = max(0.0, total_duration - rt_fade)
        filters.append(
            f"{ROOM_TONE_PRESETS[safe_room_tone]},"
            f"atrim=start=0:duration={total_duration:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d={rt_fade:.3f},"
            f"afade=t=out:st={rt_fade_out_st:.3f}:d={rt_fade:.3f}"
            f"[aroom]"
        )
        audio_mix_labels.append("[aroom]")
    if bgm_input_idx is not None:
        bgm_vol = max(0.0, min(2.0, float(bgm_volume)))
        fade_dur = min(0.8, max(0.2, total_duration * 0.1))
        fade_st = max(0.0, total_duration - fade_dur)
        filters.append(
            f"[{bgm_input_idx}:a]"
            f"atrim=start=0:duration={total_duration:.3f},asetpts=PTS-STARTPTS,"
            f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"volume={bgm_vol:.3f},"
            f"afade=t=out:st={fade_st:.3f}:d={fade_dur:.3f}"
            f"[abgm]"
        )
        has_dialogue_bed = keep_original_audio or bool(dub_list)
        if has_dialogue_bed:
            filters.append(f"[{orig_a_label}]asplit=2[adlg_main][adlg_sc]")
            filters.append(
                "[abgm][adlg_sc]sidechaincompress=threshold=0.03:ratio=5:attack=15:release=250[abgm_duck]"
            )
            audio_mix_labels[0] = "[adlg_main]"
            audio_mix_labels.append("[abgm_duck]")
        else:
            audio_mix_labels.append("[abgm]")

    for s_pos, (in_idx, sfx) in enumerate(sfx_indices):
        delay_ms = max(0, int(round(max(0.0, sfx.start_sec) * 1000)))
        sfx_vol = max(0.0, min(3.0, float(sfx.volume)))
        filters.append(
            f"[{in_idx}:a]"
            f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"volume={sfx_vol:.3f},"
            f"adelay={delay_ms}|{delay_ms}"
            f"[asfx{s_pos}]"
        )
        audio_mix_labels.append(f"[asfx{s_pos}]")

    for d_pos, (in_idx, dub) in enumerate(dub_indices):
        delay_ms = max(0, int(round(max(0.0, dub.start_sec) * 1000)))
        dub_vol = max(0.0, min(3.0, float(dub.volume)))
        # Host probes and rejects out-of-timeline dialogue; never trim a complete dub.
        trim_part = "asetpts=PTS-STARTPTS,"
        filters.append(
            f"[{in_idx}:a]"
            f"{trim_part}"
            f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"volume={dub_vol:.3f},"
            f"adelay={delay_ms}|{delay_ms}"
            f"[adub{d_pos}]"
        )
        audio_mix_labels.append(f"[adub{d_pos}]")

    a_label = orig_a_label
    if len(audio_mix_labels) > 1:
        filters.append(
            f"{''.join(audio_mix_labels)}"
            f"amix=inputs={len(audio_mix_labels)}:duration=first:dropout_transition=2:normalize=0"
            f"[amixout]"
        )
        a_label = "amixout"

    if audio_limiter:
        # Gentle broadcast voice polish (sub-bass cut + light dynamic smoothing) followed by -2.0 dB peak ceiling
        filters.append(
            f"[{a_label}]"
            f"highpass=f=75,"
            f"acompressor=threshold=-20dB:ratio=2.2:attack=8:release=120:makeup=3dB,"
            f"alimiter=limit=0.794:attack=1:release=50:level=false"
            f"[aout]"
        )
        a_label = "aout"
    filter_graph = ";".join(filters)
    if filter_script_path is not None:
        filter_script_path.write_text(filter_graph, encoding="utf-8")
        filter_args = ["-filter_complex_script", str(filter_script_path)]
    else:
        filter_args = ["-filter_complex", filter_graph]
    cmd.extend([
        *filter_args,
        "-map", f"[{v_label}]",
        "-map", f"[{a_label}]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart",
        "-f", "mp4",
        str(output_path),
    ])
    return cmd, round(total_duration, 2)
