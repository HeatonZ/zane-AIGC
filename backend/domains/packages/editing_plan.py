from __future__ import annotations

import hashlib
import json
import math
import ntpath
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import tempfile


def _object(value: object, field: str, required: set[str], optional: set[str]) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{field}: expected an object")
    unknown = set(value) - required - optional
    if unknown:
        raise ValueError(f"{field}: unknown keys {', '.join(sorted(map(repr, unknown)))}")
    missing = required - set(value)
    if missing:
        raise ValueError(f"{field}: missing required keys {', '.join(sorted(missing))}")
    return value


def _array(value: object, field: str, minimum: int = 0, maximum: int | None = None) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{field}: expected an array")
    if len(value) < minimum or (maximum is not None and len(value) > maximum):
        raise ValueError(f"{field}: invalid item count")
    return value


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{field}: expected a nonempty string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError(f"{field}: expected UTF-8 text") from error
    return value


def _number(value: object, field: str, minimum: float | None = None, positive: bool = False) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field}: expected a finite number")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite or (minimum is not None and value < minimum) or (positive and value <= 0):
        raise ValueError(f"{field}: invalid numeric value")
    return value


def _integer(value: object, field: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{field}: expected an integer >= {minimum}")
    return value


def _boolean(value: object, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field}: expected a boolean")
    return value


def _enum(value: object, field: str, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"{field}: expected one of {choices}")
    return value


def _absolute_path(value: object, field: str) -> str:
    path = _text(value, field)
    if not (PureWindowsPath(path).is_absolute() or PurePosixPath(path).is_absolute()):
        raise ValueError(f"{field}: expected an absolute path")
    return path


def _resolved_path(value: str) -> Path | PureWindowsPath:
    if os.name != "nt" and PureWindowsPath(value).is_absolute():
        return PureWindowsPath(ntpath.normpath(value))
    return Path(value).resolve()


def _within(path: str, root: str) -> bool:
    try:
        _resolved_path(path).relative_to(_resolved_path(root))
    except ValueError:
        return False
    return True


def _check_roots(path: str, field: str) -> None:
    configured = os.environ.get("CONCAT_MCP_ROOTS", "").strip()
    if not configured:
        return
    separator = ";" if ";" in configured or PureWindowsPath(configured).is_absolute() else os.pathsep
    roots = [root.strip() for root in configured.split(separator) if root.strip()]
    for root in roots:
        _absolute_path(root, "CONCAT_MCP_ROOTS")
    if not any(_within(path, root) for root in roots):
        raise ValueError(f"{field}: outside CONCAT_MCP_ROOTS")


def _timed_text(value: dict, field: str, duration: float) -> str:
    start = _number(value["start"], f"{field}.start", minimum=0)
    end = _number(value["end"], f"{field}.end", minimum=0)
    if end <= start or end > duration:
        raise ValueError(f"{field}.end: must be after start and inside the video timeline")
    text = _text(value["text"], f"{field}.text")
    if any(separator in text for separator in ("\r", "\v", "\f", "\x85", "\u2028", "\u2029")):
        raise ValueError(f"{field}.text: line breaks must use \\n")
    return text


def _style(value: object, field: str, texts: list[str], title: bool = False) -> None:
    allowed = {"fontFamily", "fontPath", "fontSize", "maxWidth"}
    if not title:
        allowed |= {"color", "background", "offsetY"}
    style = _object(value, field, set(), allowed)
    needs_font = any(not text.isascii() for text in texts)
    for font in ("fontFamily", "fontPath"):
        if needs_font and font not in style:
            raise ValueError(f"{field}.{font}: required for non-ASCII text")
        if font in style:
            if font == "fontPath":
                _absolute_path(style[font], f"{field}.{font}")
            else:
                _text(style[font], f"{field}.{font}")
    _number(style.get("fontSize", 0.055 if title else 0.032), f"{field}.fontSize", positive=True)
    width = _number(style.get("maxWidth", 0.9), f"{field}.maxWidth", positive=True)
    if width > 1:
        raise ValueError(f"{field}.maxWidth: must be <= 1")
    if not title:
        for color, default in (("color", "#ffffff"), ("background", "#000000aa")):
            text = _text(style.get(color, default), f"{field}.{color}")
            if re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", text) is None:
                raise ValueError(f"{field}.{color}: expected a hexadecimal color")
        _number(style.get("offsetY", 0.34), f"{field}.offsetY")


def validate_editing_plan(plan: object) -> None:
    plan = _object(plan, "plan", {
        "schema", "planId", "origin", "project", "media", "clips", "audio", "export",
    }, {"captions", "title"})
    _enum(plan["schema"], "schema", ("zane.editing_plan/v1",))
    plan_id = _text(plan["planId"], "planId")
    if re.fullmatch(r"[A-Za-z0-9_-]+", plan_id) is None:
        raise ValueError("planId: expected [A-Za-z0-9_-]+")
    origin = _object(plan["origin"], "origin", {"package", "runId"}, {"packageVersion"})
    package_id = _text(origin["package"], "origin.package")
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", package_id) is None:
        raise ValueError("origin.package: expected [A-Za-z0-9][A-Za-z0-9._-]{0,127}")
    _text(origin["runId"], "origin.runId")
    if "packageVersion" in origin:
        _text(origin["packageVersion"], "origin.packageVersion")
    project = _object(plan["project"], "project", {"name", "dir", "canvas"}, set())
    _text(project["name"], "project.name")
    project_dir = _absolute_path(project["dir"], "project.dir")
    canvas = _object(project["canvas"], "project.canvas", {
        "width", "height", "rateNum", "rateDen",
    }, {"colorSpace"})
    for dimension in ("width", "height", "rateNum", "rateDen"):
        _integer(canvas[dimension], f"project.canvas.{dimension}", 1)
    _enum(canvas.get("colorSpace", "sdr"), "project.canvas.colorSpace", ("sdr",))
    media_by_id = {}
    for index, value in enumerate(_array(plan["media"], "media", minimum=1)):
        field = f"media[{index}]"
        media = _object(value, field, {"id", "kind", "path", "sha256"}, {
            "duration", "hasAudio", "audioStream",
        })
        media_id = _text(media["id"], f"{field}.id")
        if media_id in media_by_id:
            raise ValueError(f"{field}.id: duplicate media id")
        _enum(media["kind"], f"{field}.kind", ("video", "audio"))
        _absolute_path(media["path"], f"{field}.path")
        sha256 = _text(media["sha256"], f"{field}.sha256")
        if re.fullmatch(r"[0-9a-fA-F]{64}", sha256) is None:
            raise ValueError(f"{field}.sha256: expected 64 hexadecimal characters")
        if "duration" in media:
            _number(media["duration"], f"{field}.duration", positive=True)
        if "hasAudio" in media:
            _boolean(media["hasAudio"], f"{field}.hasAudio")
        if "audioStream" in media:
            _integer(media["audioStream"], f"{field}.audioStream", 0)
        media_by_id[media_id] = media
    duration = 0.0
    for index, value in enumerate(_array(plan["clips"], "clips", minimum=1, maximum=60)):
        field = f"clips[{index}]"
        clip = _object(value, field, {"media", "start", "sourceOut", "audio"}, {
            "sourceIn", "speed", "volume", "allowSpeedWithAudio",
        })
        reference = _text(clip["media"], f"{field}.media")
        media = media_by_id.get(reference)
        if media is None or media["kind"] != "video":
            raise ValueError(f"{field}.media: must reference video media")
        start = _number(clip["start"], f"{field}.start", minimum=0)
        source_in = _number(clip.get("sourceIn", 0), f"{field}.sourceIn", minimum=0)
        source_out = _number(clip["sourceOut"], f"{field}.sourceOut", minimum=0)
        if source_out <= source_in:
            raise ValueError(f"{field}.sourceOut: must be greater than sourceIn")
        speed = _number(clip.get("speed", 1.0), f"{field}.speed", positive=True)
        mode = _enum(clip["audio"], f"{field}.audio", ("keep", "mute", "detach"))
        _number(clip.get("volume", 1.0), f"{field}.volume", minimum=0)
        allow_speed = _boolean(clip.get("allowSpeedWithAudio", False), f"{field}.allowSpeedWithAudio")
        if mode != "mute" and media.get("hasAudio") is not True:
            raise ValueError(f"{field}.audio: keep and detach require hasAudio=true")
        if speed != 1.0 and mode != "mute" and not allow_speed:
            raise ValueError(f"{field}.allowSpeedWithAudio: must be true for speed changes with audio")
        end = start + (source_out - source_in) / speed
        if not math.isfinite(end) or end > 60:
            raise ValueError(f"{field}: clips must end within 60 seconds")
        duration = max(duration, end)
    audio_ids = set()
    for index, value in enumerate(_array(plan["audio"], "audio")):
        field = f"audio[{index}]"
        audio = _object(value, field, {"id", "media", "start", "role"}, {"volume"})
        audio_id = _text(audio["id"], f"{field}.id")
        if audio_id in audio_ids:
            raise ValueError(f"{field}.id: duplicate audio id")
        audio_ids.add(audio_id)
        reference = _text(audio["media"], f"{field}.media")
        media = media_by_id.get(reference)
        if media is None or media["kind"] != "audio":
            raise ValueError(f"{field}.media: must reference audio media")
        start = _number(audio["start"], f"{field}.start", minimum=0)
        if start > duration:
            raise ValueError(f"{field}.start: outside the video timeline")
        _number(audio.get("volume", 1.0), f"{field}.volume", minimum=0)
        _enum(audio["role"], f"{field}.role", ("narration", "bgm", "ambience"))
    if "captions" in plan:
        captions = _object(plan["captions"], "captions", {"burn", "style", "cues"}, set())
        if captions["burn"] is not True:
            raise ValueError("captions.burn: must be true")
        texts = []
        for index, value in enumerate(_array(captions["cues"], "captions.cues", minimum=1, maximum=150)):
            field = f"captions.cues[{index}]"
            cue = _object(value, field, {"start", "end", "text"}, set())
            texts.append(_timed_text(cue, field, duration))
        _style(captions["style"], "captions.style", texts)
    if "title" in plan:
        title = _object(plan["title"], "title", {"text", "start", "end", "style"}, set())
        text = _timed_text(title, "title", duration)
        _style(title["style"], "title.style", [text], title=True)
    export = _object(plan["export"], "export", set(), {"output", "codec", "crf", "preset"})
    output = _text(export.get("output", "final.mp4"), "export.output")
    normalized = ntpath.normpath(output)
    if (PureWindowsPath(output).drive or PureWindowsPath(output).root
            or PurePosixPath(output).is_absolute() or normalized in (".", "..")
            or normalized.startswith("..\\")):
        raise ValueError("export.output: must be relative and stay inside project.dir")
    _enum(export.get("codec", "h264"), "export.codec", ("h264",))
    crf = _integer(export.get("crf", 20), "export.crf", 0)
    if crf > 51:
        raise ValueError("export.crf: must be <= 51")
    _enum(export.get("preset", "medium"), "export.preset", (
        "ultrafast", "superfast", "veryfast", "faster", "fast", "medium",
        "slow", "slower", "veryslow", "placebo",
    ))


def canonical_json_bytes(plan: object) -> bytes:
    validate_editing_plan(plan)
    return json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def editing_plan_sha256(plan: object) -> str:
    return hashlib.sha256(canonical_json_bytes(plan)).hexdigest()


def write_editing_plan_atomic(plan: dict, path: str | Path) -> str:
    content = canonical_json_bytes(plan)
    project_dir = Path(plan["project"]["dir"]).resolve()
    try:
        destination = Path(path)
    except (TypeError, ValueError) as error:
        raise ValueError("path: expected a file path") from error
    if not destination.is_absolute():
        destination = project_dir / destination
    destination = destination.resolve()
    if not _within(str(destination), str(project_dir)) or destination == project_dir or destination.is_dir():
        raise ValueError("path: must be a file inside project.dir")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return str(destination)
