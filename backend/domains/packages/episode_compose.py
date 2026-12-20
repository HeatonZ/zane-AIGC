"""NLE episode composition helpers: frame-accurate trimming, post-production overlays, multi-track audio mix, and anti-clipping limiter."""

from __future__ import annotations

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


@dataclass(frozen=True)
class EpisodeOverlaySpec:
    kind: str  # "text" | "number" | "stamp"
    text: str
    start_sec: float
    end_sec: float
    position: str = "bottom"
    font_size: int | None = None
    color: str | None = None


@dataclass(frozen=True)
class EpisodeSfxSpec:
    path: Path
    start_sec: float
    volume: float = 0.85


def needs_nle_pipeline(plan: dict[str, Any]) -> bool:
    """Return True when the episode compose plan requests trimming, overlays, audio mixing, or peak limiting."""
    if not isinstance(plan, dict):
        return False
    if plan.get("keepOriginalAudio") is False:
        return True
    if plan.get("audioLimiter") is True:
        return True
    if plan.get("bgmAudio"):
        return True
    if isinstance(plan.get("sfxTracks"), list) and len(plan["sfxTracks"]) > 0:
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
            if seg.get("trimStart") is not None or seg.get("trimEnd") is not None or seg.get("durationSec") is not None:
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


def _escape_drawtext_value(raw: str) -> str:
    text = str(raw or "").replace("\r\n", " ").replace("\n", " ").strip()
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
        "bottom": ("(w-text_w)/2", "h*0.84-text_h/2"),
        "top_left": ("w*0.06", "h*0.08"),
        "top_right": ("w*0.94-text_w", "h*0.08"),
        "bottom_left": ("w*0.06", "h*0.84-text_h/2"),
        "bottom_right": ("w*0.94-text_w", "h*0.84-text_h/2"),
    }
    return mapping.get(pos, mapping["bottom"])


def build_drawtext_filter(overlay: EpisodeOverlaySpec, font_path: str | None, video_height: int) -> str:
    kind = (overlay.kind or "text").strip().lower()
    x_expr, y_expr = _overlay_xy(overlay.position)
    default_size = max(24, int(round(video_height * (0.052 if kind in ("number", "stamp") else 0.042))))
    font_size = max(16, min(160, int(overlay.font_size))) if overlay.font_size else default_size

    if kind == "stamp":
        font_color = overlay.color or "#D91E18"
        box_color = "#FFFFFF@0.82"
        extra = "borderw=3:bordercolor=#D91E18:box=1:boxcolor=" + box_color + ":boxborderw=14"
    elif kind == "number":
        font_color = overlay.color or "#FFD54F"
        box_color = "#000000@0.78"
        extra = "borderw=2:bordercolor=#000000:box=1:boxcolor=" + box_color + ":boxborderw=14"
    else:
        font_color = overlay.color or "#FFFFFF"
        box_color = "#000000@0.58"
        extra = "borderw=2:bordercolor=#000000:box=1:boxcolor=" + box_color + ":boxborderw=10"

    parts = [
        f"text='{_escape_drawtext_value(overlay.text)}'",
        f"fontsize={font_size}",
        f"fontcolor={font_color}",
        f"x={x_expr}",
        f"y={y_expr}",
        extra,
        f"enable='between(t,{max(0.0, overlay.start_sec):.3f},{max(overlay.start_sec + 0.05, overlay.end_sec):.3f})'",
    ]
    if font_path:
        parts.insert(0, f"fontfile='{_escape_fontfile(font_path)}'")
    return "drawtext=" + ":".join(parts)


def build_episode_ffmpeg_args(
    *,
    ffmpeg: str,
    clips: list[EpisodeClipSpec],
    output_path: Path,
    width: int,
    height: int,
    fps: float = 24.0,
    overlays: list[EpisodeOverlaySpec] | None = None,
    keep_original_audio: bool = True,
    original_volume: float = 1.0,
    bgm_path: Path | None = None,
    bgm_volume: float = 0.22,
    sfx_tracks: list[EpisodeSfxSpec] | None = None,
    audio_limiter: bool = True,
    font_path: str | None = None,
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

    filters: list[str] = []
    concat_inputs: list[str] = []
    total_duration = 0.0

    for idx, clip in enumerate(clips):
        start = max(0.0, float(clip.trim_start)) if clip.trim_start is not None else 0.0
        raw_end = float(clip.trim_end) if clip.trim_end is not None else clip.duration_sec
        end = max(start + 0.1, min(raw_end, clip.duration_sec)) if clip.duration_sec > 0 else max(start + 0.1, raw_end)
        clip_dur = max(0.1, end - start)
        total_duration += clip_dur

        v_chain = (
            f"[{idx}:v]"
            f"trim=start={start:.3f}:end={end:.3f},setpts=PTS-STARTPTS,"
            f"fps={safe_fps:.3f},"
            f"scale={safe_w}:{safe_h}:force_original_aspect_ratio=decrease,"
            f"pad={safe_w}:{safe_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
            f"[v{idx}]"
        )
        filters.append(v_chain)

        if clip.has_audio and keep_original_audio:
            vol = max(0.0, min(3.0, float(original_volume)))
            a_chain = (
                f"[{idx}:a]"
                f"atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS,"
                f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"volume={vol:.3f}"
                f"[a{idx}]"
            )
        else:
            a_chain = (
                f"anullsrc=r=48000:cl=stereo,"
                f"atrim=start=0:duration={clip_dur:.3f},asetpts=PTS-STARTPTS"
                f"[a{idx}]"
            )
        filters.append(a_chain)
        concat_inputs.append(f"[v{idx}][a{idx}]")

    filters.append(f"{''.join(concat_inputs)}concat=n={len(clips)}:v=1:a=1[vcat][acat]")

    v_label = "vcat"
    overlay_list = list(overlays or [])
    if overlay_list:
        draw_filters = [build_drawtext_filter(ov, font_path, safe_h) for ov in overlay_list]
        filters.append(f"[{v_label}]{','.join(draw_filters)}[vout]")
        v_label = "vout"

    audio_mix_labels: list[str] = ["[acat]"]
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

    a_label = "acat"
    if len(audio_mix_labels) > 1:
        filters.append(
            f"{''.join(audio_mix_labels)}"
            f"amix=inputs={len(audio_mix_labels)}:duration=first:dropout_transition=2:normalize=0"
            f"[amixout]"
        )
        a_label = "amixout"

    if audio_limiter:
        # Hard peak ceiling at -1.0 dB (linear 0.891) to prevent 0.0 dB digital clipping
        filters.append(f"[{a_label}]alimiter=limit=0.891:attack=5:release=50:level=false[aout]")
        a_label = "aout"

    cmd.extend([
        "-filter_complex", ";".join(filters),
        "-map", f"[{v_label}]",
        "-map", f"[{a_label}]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart",
        "-f", "mp4",
        str(output_path),
    ])
    return cmd, round(total_duration, 2)
