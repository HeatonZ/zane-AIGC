"""Shared MIME inference and RFC 9110 Range/ETag media response helper."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import tempfile
import uuid

from backend.contracts.registry import OperationResult
from backend.core.mime import detect_media_mime_type

_BYTE_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_MIN_PREVIEW_WIDTH = 64
_MAX_PREVIEW_WIDTH = 1600
_STAT_HASH_THRESHOLD_BYTES = 2 * 1024 * 1024
_THUMB_CACHE_DIR = Path(tempfile.gettempdir()) / "zane_thumb_cache"

SECURITY_MEDIA_HEADERS: dict[str, str] = {
    "Accept-Ranges": "bytes",
    "Cache-Control": "private, no-cache",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
}

IMMUTABLE_CACHE_CONTROL = "private, max-age=86400, immutable"


def parse_preview_width(raw: str | None) -> int | None:
    """Parse optional ?w= query parameter for display thumbnails; returns None when absent/invalid."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        val = int(text)
    except ValueError:
        return None
    if val <= 0:
        return None
    return max(_MIN_PREVIEW_WIDTH, min(_MAX_PREVIEW_WIDTH, val))


def _build_webp_thumbnail(target: Path, digest: str, width: int) -> Path | None:
    """Return a cached downscaled WebP thumbnail for an image file, or None on failure."""
    cache_path = _THUMB_CACHE_DIR / f"{digest[:24]}_w{width}.webp"
    try:
        if cache_path.is_file() and cache_path.stat().st_size > 0:
            return cache_path
    except OSError:
        pass
    try:
        from PIL import Image, ImageOps
    except Exception:
        return None
    tmp_path: Path | None = None
    try:
        _THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with Image.open(target) as raw_img:
            img = ImageOps.exif_transpose(raw_img)
            if img.width > width:
                new_h = max(1, round(img.height * (width / img.width)))
                img = img.resize((width, new_h), Image.Resampling.LANCZOS)
            if img.mode not in ("RGB", "RGBA"):
                has_alpha = "A" in img.getbands() or (img.mode == "P" and "transparency" in img.info)
                img = img.convert("RGBA" if has_alpha else "RGB")
            tmp_path = _THUMB_CACHE_DIR / f".tmp_{uuid.uuid4().hex}.webp"
            img.save(tmp_path, format="WEBP", quality=78, method=4)
        os.replace(tmp_path, cache_path)
        return cache_path
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        return None
def etag_matches(if_none_match: str | None, cache_control: str | None, etag: str) -> bool:
    """Return True when client ETag condition matches and cache-control allows 304."""
    if not if_none_match:
        return False
    if cache_control and "no-store" in cache_control.lower():
        return False
    tokens = [tok.strip() for tok in if_none_match.split(",")]
    return "*" in tokens or etag in tokens


def parse_single_byte_range(range_header: str, total_size: int) -> tuple[int, int] | None:
    """Parse RFC 9110 single byte range; return None when unsatisfiable or invalid."""
    if total_size <= 0 or "," in range_header:
        return None
    m = _BYTE_RANGE_RE.fullmatch(range_header.strip())
    if not m:
        return None
    start_s, end_s = m.group(1), m.group(2)
    if not start_s and not end_s:
        return None
    if not start_s:
        suffix = int(end_s)
        if suffix <= 0:
            return None
        return max(0, total_size - suffix), total_size - 1
    start = int(start_s)
    if start >= total_size:
        return None
    end = min(int(end_s) if end_s else (total_size - 1), total_size - 1)
    if end < start:
        return None
    return start, end


def serve_media_file(
    target: Path,
    *,
    declared_mime: str | None = None,
    filename_hints: tuple[str | None, ...] = (),
    sha256_hint: str | None = None,
    range_header: str | None = None,
    if_none_match: str | None = None,
    cache_control: str | None = None,
    method: str = "GET",
    preview_width: int | None = None,
    immutable_cache: bool = False,
) -> OperationResult:
    """Build an OperationResult supporting ETag/304, HEAD, RFC 9110 206/416 byte ranges, and optional WebP thumbnails."""
    mime_type = detect_media_mime_type(declared_mime, *filename_hints, target.name)
    st = target.stat()
    total_size = st.st_size
    if sha256_hint:
        digest = sha256_hint
    elif total_size > _STAT_HASH_THRESHOLD_BYTES:
        digest = hashlib.sha256(f"{st.st_mtime_ns}:{total_size}:{target.name}".encode("utf-8")).hexdigest()
    else:
        digest = hashlib.sha256(target.read_bytes()).hexdigest()

    etag_suffix = ""
    if preview_width and mime_type.startswith("image/") and mime_type != "image/svg+xml":
        thumb = _build_webp_thumbnail(target, digest, preview_width)
        if thumb is not None:
            target = thumb
            mime_type = "image/webp"
            total_size = thumb.stat().st_size
            etag_suffix = f"-w{preview_width}"

    etag = f'"{digest[:16]}{etag_suffix}-{total_size}"'
    base_headers = dict(SECURITY_MEDIA_HEADERS)
    if immutable_cache:
        base_headers["Cache-Control"] = IMMUTABLE_CACHE_CONTROL

    if etag_matches(if_none_match, cache_control, etag):
        return OperationResult(
            status_code=304,
            headers={"ETag": etag, **base_headers},
        )

    if range_header is not None:
        parsed_range = parse_single_byte_range(range_header, total_size)
        if parsed_range is None:
            return OperationResult(
                status_code=416,
                headers={
                    **base_headers,
                    "ETag": etag,
                    "Content-Range": f"bytes */{total_size}",
                    "Content-Length": "0",
                },
                raw_body=b"",
                media_type=mime_type,
            )
        start, end = parsed_range
        chunk_len = (end - start) + 1
        if method == "HEAD":
            chunk = b""
        else:
            with target.open("rb") as fh:
                fh.seek(start)
                chunk = fh.read(chunk_len)
        return OperationResult(
            status_code=206,
            headers={
                **base_headers,
                "ETag": etag,
                "Content-Range": f"bytes {start}-{end}/{total_size}",
                "Content-Length": str(chunk_len),
            },
            raw_body=chunk,
            media_type=mime_type,
        )

    full_bytes = b"" if method == "HEAD" else target.read_bytes()
    return OperationResult(
        status_code=200,
        headers={
            **base_headers,
            "ETag": etag,
            "Content-Length": str(total_size),
        },
        raw_body=full_bytes,
        media_type=mime_type,
    )
