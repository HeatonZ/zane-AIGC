"""Pure media MIME inference without HTTP response contracts."""
from __future__ import annotations

import mimetypes
from pathlib import Path

_EXT_MIME_MAP: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".avif": "image/avif",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".mp4": "video/mp4",
    ".m4v": "video/x-m4v",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".mpg": "video/mpeg",
    ".mpeg": "video/mpeg",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/opus",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".aif": "audio/aiff",
    ".aiff": "audio/aiff",
}


def detect_media_mime_type(
    declared_mime: str | None,
    *filename_hints: str | None,
) -> str:
    """Resolve authoritative Content-Type using explicit hints before falling back to generic octet-stream."""
    cleaned = (declared_mime or "").split(";")[0].strip().lower()
    if cleaned and cleaned != "application/octet-stream":
        return cleaned
    for hint in filename_hints:
        if not hint:
            continue
        ext = Path(hint).suffix.lower()
        if ext in _EXT_MIME_MAP:
            return _EXT_MIME_MAP[ext]
        guessed = mimetypes.guess_type(hint)[0]
        if guessed and guessed != "application/octet-stream":
            return guessed
    return "application/octet-stream"
