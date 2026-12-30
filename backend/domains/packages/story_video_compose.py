"""Pure helpers for story-video ASS subtitle generation and FFmpeg filtergraph construction."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

_RATIO_DIMENSIONS: dict[str, tuple[int, int]] = {
    "9:16": (1080, 1920),
    "16:9": (1920, 1080),
    "1:1": (1080, 1080),
    "3:4": (1080, 1440),
    "4:3": (1440, 1080),
    "2:3": (1080, 1620),
    "3:2": (1620, 1080),
}

_SUBTITLE_ALIGNMENTS: dict[str, int] = {
    "center": 5,
    "bottom": 2,
    "top": 8,
}

_SUBTITLE_SIZE_RATIOS: dict[str, float] = {
    "small": 0.044,
    "medium": 0.056,
    "large": 0.072,
    "xlarge": 0.088,
}

_SUBTITLE_STYLES: dict[str, dict[str, Any]] = {
    "white_outline": {
        "primary": "&H00FFFFFF",
        "outline_color": "&H00000000",
        "back_color": "&H80000000",
        "border_style": 1,
        "outline": 4,
        "shadow": 2,
    },
    "yellow_outline": {
        "primary": "&H0000E5FF",
        "outline_color": "&H00000000",
        "back_color": "&H80000000",
        "border_style": 1,
        "outline": 4,
        "shadow": 2,
    },
    "white_box": {
        "primary": "&H00FFFFFF",
        "outline_color": "&H96000000",
        "back_color": "&H96000000",
        "border_style": 3,
        "outline": 14,
        "shadow": 0,
    },
}


@dataclass(frozen=True)
class SubtitleCue:
    start: float
    end: float
    text: str


def resolve_canvas_dimensions(ratio: str | None) -> tuple[int, int]:
    raw = str(ratio or "9:16").strip()
    token = raw.split(" ", 1)[0]
    return _RATIO_DIMENSIONS.get(token, (1080, 1920))


def _format_ass_time(seconds: float) -> str:
    total_cs = max(0, int(round(seconds * 100)))
    h = total_cs // 360000
    m = (total_cs % 360000) // 6000
    s = (total_cs % 6000) // 100
    cs = total_cs % 100
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_ass_text(text: str) -> str:
    return (
        text.replace("\\", r"\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
    )


_NO_LINE_START_PUNCT = frozenset("。，、！？；：”’》）】…,.!?;:)]}")
_WRAP_BREAK_CHARS = frozenset("，。！？；：、,.!?;: ）】》」』")


def _balanced_two_line_split(para: str, max_units: float) -> tuple[str, str] | None:
    total_units = sum(0.55 if ord(c) < 128 else 1.0 for c in para)
    if total_units <= max_units or total_units > max_units * 1.95:
        return None
    half = total_units / 2.0
    best_idx = -1
    best_dist = float("inf")
    running = 0.0
    for idx, ch in enumerate(para):
        running += 0.55 if ord(ch) < 128 else 1.0
        if ch not in _WRAP_BREAK_CHARS:
            continue
        split_at = idx + 1
        left = para[:split_at].strip()
        right = para[split_at:].strip()
        if not left or not right or len(right) <= 2 or right[0] in _NO_LINE_START_PUNCT:
            continue
        left_u = sum(0.55 if ord(c) < 128 else 1.0 for c in left)
        right_u = sum(0.55 if ord(c) < 128 else 1.0 for c in right)
        if left_u > max_units or right_u > max_units:
            continue
        dist = abs(running - half)
        if dist < best_dist:
            best_dist = dist
            best_idx = split_at
    if best_idx > 0:
        return para[:best_idx].strip(), para[best_idx:].strip()
    return None


def wrap_subtitle_text(text: str, *, width: int, font_size: int) -> str:
    """Wrap subtitle text by visual width (CJK=1.0, ASCII=0.55) without orphan punctuation lines."""
    cleaned = _escape_ass_text(text.strip())
    if not cleaned:
        return ""
    max_units = max(8.0, (width * 0.84) / max(font_size, 24))
    out_lines: list[str] = []
    for paragraph in cleaned.split("\n"):
        para = paragraph.strip()
        if not para:
            continue
        balanced = _balanced_two_line_split(para, max_units)
        if balanced is not None:
            out_lines.extend(balanced)
            continue
        buf: list[str] = []
        units = 0.0
        for ch in para:
            ch_units = 0.55 if ord(ch) < 128 else 1.0
            if buf and units + ch_units > max_units:
                if ch in _NO_LINE_START_PUNCT:
                    buf.append(ch)
                    units += ch_units
                    continue
                out_lines.append("".join(buf).strip())
                buf = [ch]
                units = ch_units
            else:
                buf.append(ch)
                units += ch_units
        if buf:
            out_lines.append("".join(buf).strip())
    return r"\N".join(out_lines)


def build_story_ass(
    cues: list[SubtitleCue],
    *,
    width: int,
    height: int,
    subtitle_cfg: dict[str, Any] | None = None,
) -> str:
    """Build an ASS subtitle script. Defaults to centered large white-outline subtitles."""
    cfg = subtitle_cfg if isinstance(subtitle_cfg, dict) else {}
    position = str(cfg.get("position") or "center").strip().lower()
    if position == "none" or not cues:
        return ""
    alignment = _SUBTITLE_ALIGNMENTS.get(position, 5)

    raw_size = cfg.get("size", "large")
    base = min(width, height)
    if isinstance(raw_size, (int, float)) and not isinstance(raw_size, bool):
        font_size = max(24, min(140, int(round(raw_size))))
    else:
        ratio = _SUBTITLE_SIZE_RATIOS.get(str(raw_size or "large").strip().lower(), 0.072)
        font_size = max(28, min(140, int(round(base * ratio))))

    style_key = str(cfg.get("color") or cfg.get("style") or "white_outline").strip().lower()
    style = _SUBTITLE_STYLES.get(style_key, _SUBTITLE_STYLES["white_outline"])
    raw_margin_ratio = cfg.get("margin_v_ratio")
    if position == "center":
        margin_v = 0
    elif isinstance(raw_margin_ratio, (int, float)) and not isinstance(raw_margin_ratio, bool):
        margin_v = int(round(height * max(0.04, min(0.35, float(raw_margin_ratio)))))
    elif position == "bottom":
        margin_v = int(round(height * 0.16))
    else:
        margin_v = int(round(height * 0.10))
    margin_lr = max(40, int(round(width * 0.06)))

    header = "\n".join([
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,Microsoft YaHei,{font_size},{style['primary']},&H000000FF,"
        f"{style['outline_color']},{style['back_color']},-1,0,0,0,100,100,0,0,"
        f"{style['border_style']},{style['outline']},{style['shadow']},{alignment},"
        f"{margin_lr},{margin_lr},{margin_v},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ])
    lines = [header]
    for cue in cues:
        if cue.end <= cue.start:
            continue
        single_line = " ".join(p.strip() for p in str(cue.text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n") if p.strip())
        escaped = _escape_ass_text(single_line)
        if not escaped:
            continue
        total_units = sum(0.55 if ord(c) < 128 else 1.0 for c in escaped)
        fit_size = int((width * 0.90) / max(1.0, total_units))
        if fit_size >= 18:
            target_fs = min(font_size, fit_size)
            rendered = f"{{\\fs{target_fs}}}{escaped}" if target_fs < font_size else escaped
        else:
            rendered = f"{{\\fs18}}{wrap_subtitle_text(single_line, width=width, font_size=18)}"
        lines.append(
            f"Dialogue: 0,{_format_ass_time(cue.start)},{_format_ass_time(cue.end)},Default,,0,0,0,,{rendered}"
        )
    if len(lines) == 1:
        return ""
    return "\n".join(lines) + "\n"


def distribute_cue_timings(texts: list[str], total_duration: float) -> list[SubtitleCue]:
    """Distribute subtitle cues across total_duration proportionally by non-space length."""
    cleaned = [t.strip() for t in texts if isinstance(t, str) and t.strip()]
    if not cleaned or total_duration <= 0:
        return []
    weights = [max(1, len("".join(t.split()))) for t in cleaned]
    total_w = sum(weights)
    cues: list[SubtitleCue] = []
    cursor = 0.0
    for idx, (text, w) in enumerate(zip(cleaned, weights)):
        dur = (total_duration - cursor) if idx == len(cleaned) - 1 else (total_duration * w / total_w)
        end = min(total_duration, cursor + max(0.2, dur))
        cues.append(SubtitleCue(start=round(cursor, 3), end=round(end, 3), text=text))
        cursor = end
    return cues


VALID_STORY_MOTIONS: frozenset[str] = frozenset({
    "ken_burns",
    "cinematic",
    "static",
    "none",
    "zoom_in",
    "zoom_out",
    "pan_left",
    "pan_right",
    "tilt_up",
    "tilt_down",
    "dramatic_push",
})
_CINEMATIC_MOTION_CYCLE: tuple[str, ...] = (
    "zoom_in",
    "pan_right",
    "dramatic_push",
    "pan_left",
    "zoom_out",
    "tilt_up",
)


def _resolve_frame_motion(global_motion: str, per_frame_motion: str | None, index: int) -> str:
    candidate = str(per_frame_motion or "").strip().lower()
    raw = candidate if candidate in VALID_STORY_MOTIONS else str(global_motion or "ken_burns").strip().lower()
    if raw not in VALID_STORY_MOTIONS:
        raw = "ken_burns"
    if raw == "none":
        return "static"
    if raw == "ken_burns":
        return "kb_in" if index % 2 == 0 else "kb_out"
    if raw == "cinematic":
        return _CINEMATIC_MOTION_CYCLE[index % len(_CINEMATIC_MOTION_CYCLE)]
    return raw


def _build_zoompan_expr(resolved_motion: str, frames: int) -> tuple[str, str, str]:
    denom = max(1, frames - 1)
    cx = "iw/2-(iw/zoom/2)"
    cy = "ih/2-(ih/zoom/2)"
    if resolved_motion == "kb_in":
        return (f"1+0.08*(on/{denom})", cx, cy)
    if resolved_motion == "kb_out":
        return (f"1.08-0.08*(on/{denom})", cx, cy)
    if resolved_motion == "zoom_in":
        return (f"1+0.12*(on/{denom})", cx, cy)
    if resolved_motion == "zoom_out":
        return (f"1.12-0.12*(on/{denom})", cx, cy)
    if resolved_motion == "dramatic_push":
        t = f"(on/{denom})"
        return (f"1+0.16*({t}*(2-{t}))", cx, cy)
    if resolved_motion == "pan_left":
        return ("1.12", f"(iw-iw/zoom)*(1-(on/{denom}))", "(ih-ih/zoom)/2")
    if resolved_motion == "pan_right":
        return ("1.12", f"(iw-iw/zoom)*(on/{denom})", "(ih-ih/zoom)/2")
    if resolved_motion == "tilt_up":
        return ("1.12", "(iw-iw/zoom)/2", f"(ih-ih/zoom)*(1-(on/{denom}))")
    if resolved_motion == "tilt_down":
        return ("1.12", "(iw-iw/zoom)/2", f"(ih-ih/zoom)*(on/{denom})")
    return (f"1+0.08*(on/{denom})", cx, cy)


def build_story_ffmpeg_args(
    *,
    ffmpeg: str,
    image_paths: list[Path],
    image_durations: list[float],
    narration_paths: list[Path],
    bgm_path: Path | None,
    bgm_volume: float,
    total_duration: float,
    width: int,
    height: int,
    fps: int,
    motion: str,
    transition: str,
    ass_filename: str | None,
    output_path: Path,
    filter_script_path: Path | None = None,
    image_motions: list[str] | None = None,
    bgm_sidechain: bool = False,
) -> list[str]:
    """Construct the FFmpeg CLI arguments for composing images + voiceover + BGM + ASS subtitles."""
    n_imgs = len(image_paths)
    n_narr = len(narration_paths)
    use_fade = transition == "crossfade" and n_imgs >= 2
    min_dur = min(image_durations)
    fade_dur = round(min(0.4, min_dur * 0.3), 3) if use_fade else 0.0
    if fade_dur < 0.05:
        use_fade = False
        fade_dur = 0.0

    args: list[str] = [ffmpeg, "-nostdin", "-v", "error", "-y"]
    clip_durs: list[float] = []
    resolved_motions: list[str] = []
    for i, (img_path, dur) in enumerate(zip(image_paths, image_durations)):
        # Extend non-last clips by fade_dur so xfade overlap preserves exact total duration
        eff_dur = dur + (fade_dur if (use_fade and i < n_imgs - 1) else 0.0)
        clip_durs.append(eff_dur)
        per_frame = image_motions[i] if (image_motions is not None and i < len(image_motions)) else None
        resolved = _resolve_frame_motion(motion, per_frame, i)
        resolved_motions.append(resolved)
        if resolved != "static":
            # Feed each still once and let zoompan emit d=frames from a 4x oversampled canvas
            # so subpixel pan/zoom stays silky-smooth without 1px integer-truncation jitter.
            args.extend(["-i", str(img_path)])
        else:
            args.extend(["-loop", "1", "-framerate", str(fps), "-t", f"{eff_dur:.3f}", "-i", str(img_path)])

    for narr_path in narration_paths:
        args.extend(["-i", str(narr_path)])

    bgm_idx: int | None = None
    if bgm_path is not None:
        bgm_idx = n_imgs + n_narr
        args.extend(["-stream_loop", "-1", "-i", str(bgm_path)])

    filters: list[str] = []
    oversample = 4 if max(width, height) <= 1920 else 2
    kb_w = width * oversample
    kb_h = height * oversample
    for i, eff_dur in enumerate(clip_durs):
        frames = max(1, int(round(eff_dur * fps)))
        resolved = resolved_motions[i]
        if resolved != "static":
            zoom_expr, x_expr, y_expr = _build_zoompan_expr(resolved, frames)
            filters.append(
                f"[{i}:v]scale={kb_w}:{kb_h}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={kb_w}:{kb_h},"
                f"zoompan=z='{zoom_expr}':x='{x_expr}':y='{y_expr}':"
                f"d={frames}:s={width}x{height}:fps={fps},setpts=PTS-STARTPTS,format=yuv420p,setsar=1[v{i}]"
            )
        else:
            filters.append(
                f"[{i}:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},fps={fps},format=yuv420p,setsar=1[v{i}]"
            )

    if n_imgs == 1:
        v_chain = "[v0]"
    elif use_fade:
        prev = "[v0]"
        offset = 0.0
        for i in range(1, n_imgs):
            offset += image_durations[i - 1]
            nxt = f"[vx{i}]"
            filters.append(
                f"{prev}[v{i}]xfade=transition=fade:duration={fade_dur:.3f}:offset={offset:.3f}{nxt}"
            )
            prev = nxt
        v_chain = prev
    else:
        concat_in = "".join(f"[v{i}]" for i in range(n_imgs))
        filters.append(f"{concat_in}concat=n={n_imgs}:v=1:a=0[vcat]")
        v_chain = "[vcat]"

    if ass_filename:
        filters.append(f"{v_chain}ass={ass_filename}[vout]")
        v_map = "[vout]"
    else:
        v_map = v_chain

    if n_narr == 1:
        filters.append(
            f"[{n_imgs}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[voice]"
        )
    else:
        a_parts: list[str] = []
        for j in range(n_narr):
            idx = n_imgs + j
            filters.append(
                f"[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[va{j}]"
            )
            a_parts.append(f"[va{j}]")
        filters.append(f"{''.join(a_parts)}concat=n={n_narr}:v=0:a=1[voice]")

    if bgm_idx is not None:
        fade_out_start = max(0.0, total_duration - 1.5)
        vol = max(0.02, min(0.8, float(bgm_volume)))
        filters.append(
            f"[{bgm_idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=0:{total_duration:.3f},asetpts=PTS-STARTPTS,"
            f"volume={vol:.3f},afade=t=in:st=0:d=0.6,"
            f"afade=t=out:st={fade_out_start:.3f}:d=1.5[bgm]"
        )
        if bgm_sidechain:
            filters.append("[voice]asplit=2[voice_main][voice_sc]")
            filters.append(
                "[bgm][voice_sc]sidechaincompress=threshold=0.025:ratio=7.5:attack=15:release=420:makeup=1[bgm_duck]"
            )
            filters.append(
                "[voice_main][bgm_duck]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
            )
        else:
            filters.append(
                "[voice][bgm]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
            )
        a_map = "[aout]"
    else:
        a_map = "[voice]"

    filter_graph = ";".join(filters)
    if filter_script_path is not None:
        filter_script_path.write_text(filter_graph, encoding="utf-8")
        filter_args = ["-filter_complex_script", str(filter_script_path)]
    else:
        filter_args = ["-filter_complex", filter_graph]
    args.extend([
        *filter_args,
        "-map", v_map,
        "-map", a_map,
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "20",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "192k",
        "-movflags", "+faststart",
        "-shortest",
        "-f", "mp4",
        str(output_path),
    ])
    return args
