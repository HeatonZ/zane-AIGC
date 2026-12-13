"""Shared MIME inference and RFC 9110 Range/ETag media response helper."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re

from backend.contracts.registry import OperationResult
from backend.core.mime import detect_media_mime_type

_BYTE_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")

SECURITY_MEDIA_HEADERS: dict[str, str] = {
    "Accept-Ranges": "bytes",
    "Cache-Control": "private, no-cache",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
}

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
) -> OperationResult:
    """Build an OperationResult supporting ETag/304, HEAD, and RFC 9110 206/416 byte ranges."""
    mime_type = detect_media_mime_type(declared_mime, *filename_hints, target.name)
    total_size = target.stat().st_size
    digest = sha256_hint or hashlib.sha256(target.read_bytes()).hexdigest()
    etag = f'"{digest[:16]}-{total_size}"'

    if etag_matches(if_none_match, cache_control, etag):
        return OperationResult(
            status_code=304,
            headers={"ETag": etag, **SECURITY_MEDIA_HEADERS},
        )

    if range_header is not None:
        parsed_range = parse_single_byte_range(range_header, total_size)
        if parsed_range is None:
            return OperationResult(
                status_code=416,
                headers={
                    **SECURITY_MEDIA_HEADERS,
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
                **SECURITY_MEDIA_HEADERS,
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
            **SECURITY_MEDIA_HEADERS,
            "ETag": etag,
            "Content-Length": str(total_size),
        },
        raw_body=full_bytes,
        media_type=mime_type,
    )
