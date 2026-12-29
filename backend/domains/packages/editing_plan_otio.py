"""Zero-dependency OpenTimelineIO (OTIO Timeline.1) exporter for zane.editing_plan/v1."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import tempfile
from typing import Any

from .editing_plan import validate_editing_plan

OTIO_SCHEMA = "OTIO.Timeline.1"
OTIO_FILENAME = "episode.otio"

_EPSILON = 1e-6
_ROLE_ORDER = ("narration", "ambience", "bgm")


def _basename(raw_path: str) -> str:
    if PureWindowsPath(raw_path).drive or "\\" in raw_path:
        return PureWindowsPath(raw_path).name
    return PurePosixPath(raw_path).name


def _rational_time(seconds: float, rate: float) -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": "RationalTime.1",
        "rate": rate,
        "value": round(float(seconds) * rate, 6),
    }


def _time_range(start_sec: float, duration_sec: float, rate: float) -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": "TimeRange.1",
        "start_time": _rational_time(start_sec, rate),
        "duration": _rational_time(duration_sec, rate),
    }


def _gap(duration_sec: float, rate: float) -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": "Gap.1",
        "name": "",
        "metadata": {},
        "source_range": _time_range(0.0, duration_sec, rate),
        "effects": [],
        "markers": [],
    }


def _external_ref(media: dict[str, Any], rate: float) -> dict[str, Any]:
    name = _basename(str(media["path"]))
    ref: dict[str, Any] = {
        "OTIO_SCHEMA": "ExternalReference.1",
        "name": name,
        "target_url": f"editing_media/{name}",
        "metadata": {
            "zane": {
                "id": media["id"],
                "kind": media["kind"],
                "sha256": media["sha256"],
                "absolutePath": media["path"],
            }
        },
    }
    if "duration" in media:
        ref["available_range"] = _time_range(0.0, float(media["duration"]), rate)
    return ref


def _video_track(
    plan: dict[str, Any],
    media_by_id: dict[str, dict[str, Any]],
    rate: float,
) -> dict[str, Any]:
    children: list[dict[str, Any]] = []
    cursor = 0.0
    clips = sorted(plan["clips"], key=lambda item: float(item["start"]))
    for clip in clips:
        media = media_by_id[clip["media"]]
        start = float(clip["start"])
        if start - cursor > _EPSILON:
            children.append(_gap(start - cursor, rate))
            cursor = start
        source_in = float(clip.get("sourceIn", 0.0))
        source_out = float(clip["sourceOut"])
        source_dur = source_out - source_in
        speed = float(clip.get("speed", 1.0))
        effects: list[dict[str, Any]] = []
        if abs(speed - 1.0) > _EPSILON:
            effects.append(
                {
                    "OTIO_SCHEMA": "LinearTimeWarp.1",
                    "name": "",
                    "metadata": {},
                    "effect_name": "LinearTimeWarp",
                    "time_scalar": speed,
                }
            )
        children.append(
            {
                "OTIO_SCHEMA": "Clip.2",
                "name": _basename(str(media["path"])),
                "media_references": {"DEFAULT_MEDIA": _external_ref(media, rate)},
                "active_media_reference_key": "DEFAULT_MEDIA",
                "source_range": _time_range(source_in, source_dur, rate),
                "effects": effects,
                "markers": [],
                "metadata": {
                    "zane": {
                        "media": clip["media"],
                        "audio": clip["audio"],
                        "volume": float(clip.get("volume", 1.0)),
                        "allowSpeedWithAudio": bool(clip.get("allowSpeedWithAudio", False)),
                    }
                },
            }
        )
        cursor = start + source_dur / speed

    markers: list[dict[str, Any]] = []
    track_meta: dict[str, Any] = {}
    captions = plan.get("captions")
    if isinstance(captions, dict):
        cues = captions.get("cues") or []
        for cue in cues:
            cue_start = float(cue["start"])
            cue_end = float(cue["end"])
            markers.append(
                {
                    "OTIO_SCHEMA": "Marker.2",
                    "name": cue["text"],
                    "color": "CYAN",
                    "marked_range": _time_range(cue_start, cue_end - cue_start, rate),
                    "metadata": {"zane": {"type": "caption"}},
                }
            )
        track_meta["zane"] = {
            "captionsBurn": bool(captions.get("burn", True)),
            "captionsStyle": captions.get("style", {}),
        }

    return {
        "OTIO_SCHEMA": "Track.1",
        "name": "V1",
        "kind": "Video",
        "children": children,
        "effects": [],
        "markers": markers,
        "metadata": track_meta,
    }


def _audio_tracks(
    plan: dict[str, Any],
    media_by_id: dict[str, dict[str, Any]],
    rate: float,
) -> list[dict[str, Any]]:
    raw_audio = plan.get("audio") or []
    if not raw_audio:
        return []

    by_role: dict[str, list[dict[str, Any]]] = {}
    for entry in raw_audio:
        by_role.setdefault(str(entry["role"]), []).append(entry)

    ordered_roles = [role for role in _ROLE_ORDER if role in by_role]
    ordered_roles.extend(sorted(role for role in by_role if role not in _ROLE_ORDER))

    tracks: list[dict[str, Any]] = []
    for role in ordered_roles:
        entries = sorted(by_role[role], key=lambda item: (float(item["start"]), str(item["id"])))
        lanes: list[tuple[float, list[dict[str, Any]]]] = []
        for entry in entries:
            media = media_by_id[entry["media"]]
            start = float(entry["start"])
            duration = float(media["duration"]) if "duration" in media else 0.0
            placed = False
            for lane_idx, (lane_end, lane_items) in enumerate(lanes):
                if start >= lane_end - _EPSILON:
                    lane_items.append(entry)
                    lanes[lane_idx] = (max(lane_end, start + duration), lane_items)
                    placed = True
                    break
            if not placed:
                lanes.append((start + duration, [entry]))

        for lane_idx, (_lane_end, lane_items) in enumerate(lanes):
            name = f"A-{role}" if lane_idx == 0 else f"A-{role}-{lane_idx + 1}"
            children: list[dict[str, Any]] = []
            cursor = 0.0
            for entry in lane_items:
                media = media_by_id[entry["media"]]
                start = float(entry["start"])
                if start - cursor > _EPSILON:
                    children.append(_gap(start - cursor, rate))
                    cursor = start
                duration = float(media["duration"]) if "duration" in media else 0.0
                children.append(
                    {
                        "OTIO_SCHEMA": "Clip.2",
                        "name": str(entry["id"]),
                        "media_references": {"DEFAULT_MEDIA": _external_ref(media, rate)},
                        "active_media_reference_key": "DEFAULT_MEDIA",
                        "source_range": _time_range(0.0, duration, rate),
                        "effects": [],
                        "markers": [],
                        "metadata": {
                            "zane": {
                                "id": entry["id"],
                                "media": entry["media"],
                                "role": role,
                                "volume": float(entry.get("volume", 1.0)),
                            }
                        },
                    }
                )
                cursor = start + duration
            tracks.append(
                {
                    "OTIO_SCHEMA": "Track.1",
                    "name": name,
                    "kind": "Audio",
                    "children": children,
                    "effects": [],
                    "markers": [],
                    "metadata": {"zane": {"role": role}},
                }
            )
    return tracks


def editing_plan_to_otio(plan: dict[str, Any]) -> dict[str, Any]:
    """Convert a validated zane.editing_plan/v1 dict into an OTIO Timeline.1 dict."""
    validate_editing_plan(plan)
    canvas = plan["project"]["canvas"]
    rate = round(float(canvas["rateNum"]) / float(canvas["rateDen"]), 6)
    media_by_id = {entry["id"]: entry for entry in plan["media"]}

    tracks = [_video_track(plan, media_by_id, rate)]
    tracks.extend(_audio_tracks(plan, media_by_id, rate))

    return {
        "OTIO_SCHEMA": "Timeline.1",
        "name": plan["project"]["name"],
        "global_start_time": _rational_time(0.0, rate),
        "tracks": {
            "OTIO_SCHEMA": "Stack.1",
            "name": "tracks",
            "children": tracks,
            "effects": [],
            "markers": [],
            "metadata": {},
        },
        "metadata": {
            "zane": {
                "schema": plan["schema"],
                "planId": plan["planId"],
                "origin": plan["origin"],
                "canvas": canvas,
            }
        },
    }


def canonical_otio_bytes(plan: dict[str, Any]) -> bytes:
    """Serialize the OTIO timeline canonically with trailing newline."""
    timeline = editing_plan_to_otio(plan)
    payload = json.dumps(
        timeline,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return (payload + "\n").encode("utf-8")


def otio_sha256(plan: dict[str, Any]) -> str:
    """Return SHA-256 hex digest of canonical OTIO bytes."""
    return hashlib.sha256(canonical_otio_bytes(plan)).hexdigest()


def write_otio_atomic(plan: dict[str, Any], path: str | Path) -> tuple[str, str]:
    """Atomically write the canonical OTIO JSON to path; return (resolved_path, sha256)."""
    content = canonical_otio_bytes(plan)
    digest = hashlib.sha256(content).hexdigest()
    destination = Path(path).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=destination.parent,
            prefix=f".{destination.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return str(destination), digest
