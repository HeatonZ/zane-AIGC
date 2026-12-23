"""Frame selection for drama continuity, independent of audio/container duration."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any


def video_end_seek(probe: dict[str, Any] | None) -> list[str]:
    """Use the video stream's end even when the soundtrack continues past it."""
    probe = probe or {}
    try:
        video = next(s for s in probe.get("streams", []) if s.get("codec_type") == "video")
        video_duration = float(video["duration"])
        start = float(video.get("start_time", 0)) - float(probe.get("format", {}).get("start_time", 0))
        if math.isfinite(start) and math.isfinite(video_duration) and video_duration > 0:
            return ["-ss", f"{max(0, start + video_duration - 1):.6f}"]
    except (StopIteration, KeyError, TypeError, ValueError):
        pass
    return ["-sseof", "-1"]


def frame_args(ffmpeg: str, source: Path, target: Path, timestamp: float | None, probe: dict | None) -> list[str]:
    # Reverse only the tail window. The first output is the last decoded image,
    # including a single-frame change at the cut; no assumed FPS or guessed PTS.
    seek = video_end_seek(probe) if timestamp is None else ["-ss", f"{timestamp:.3f}"]
    filters = ["-vf", "reverse"] if timestamp is None else []
    return [ffmpeg, "-nostdin", "-v", "error", "-y", *seek, "-i", str(source),
            "-map", "0:v:0", *filters, "-frames:v", "1", str(target)]


def final_ref(frames: list[dict[str, Any]]) -> Any:
    return next((f["ref"] for f in frames if f.get("position") == "end" and f.get("exactEnd") and f.get("ref")), None)
