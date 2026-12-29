"""Shared run-archive media values and input path resolution."""
from __future__ import annotations

import asyncio
import base64
import binascii
from pathlib import Path
import re
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

from backend.core.errors import ApiError

_RUN_MEDIA_URL_RE = re.compile(r"^/api/(?:v1(?:/self)?|workflows)/runs/([^/]+)/media/([^/?#]+)$")
_DATA_URL_RE = re.compile(r"^data:([^;,]+);base64,(.+)$", re.IGNORECASE | re.DOTALL)
_SAFE_SUFFIX_RE = re.compile(r"^\.[A-Za-z0-9]{1,8}$")

_DEFAULT_EXT_BY_KIND = {"image": ".png", "audio": ".wav", "video": ".mp4"}
_DEFAULT_MAX_BYTES_BY_KIND = {
    "image": 25 * 1024 * 1024,
    "audio": 100 * 1024 * 1024,
    "video": 256 * 1024 * 1024,
}
_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
    "image/svg+xml": ".svg",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/webm": ".webm",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-matroska": ".mkv",
    "video/x-msvideo": ".avi",
    "video/mpeg": ".mpeg",
}


def _resolve_run_media_url(raw: str, run_dir: Path) -> str | None:
    text = raw.strip()
    if not text:
        return None
    if text.startswith("/"):
        api_path = urlsplit(text).path
    elif text.lower().startswith(("http://", "https://")):
        parsed = urlsplit(text)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            return None
        api_path = parsed.path
    else:
        return None
    match = _RUN_MEDIA_URL_RE.fullmatch(api_path)
    if not match or match.group(1) != run_dir.name:
        return None
    filename = unquote(match.group(2)).strip()
    if not filename or "/" in filename or "\\" in filename or filename in (".", "..") or "\0" in filename:
        return None
    return str(run_dir / "outputs" / "media" / filename)


def media_collection(kind: str, filenames: list[str], run_id: Any) -> dict[str, Any]:
    return {
        "kind": "media",
        "__zaneRuntime": "media",
        "mediaKind": kind,
        "items": [
            {
                "id": filename,
                "kind": kind,
                "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/{filename}"},
                "filename": filename,
            }
            for filename in filenames
        ],
    }


def media_items(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    if isinstance(value, dict) and isinstance(value.get("items"), list):
        return list(value["items"])
    if isinstance(value, list):
        flattened: list[Any] = []
        for item in value:
            if isinstance(item, dict) and isinstance(item.get("items"), list):
                flattened.extend(item["items"])
            else:
                flattened.append(item)
        return flattened
    return [value]


def resolve_media_files(value: Any, *, kind: str, run_dir: Path, max_items: int) -> list[Path]:
    items = media_items(value)
    if len(items) > max_items:
        raise ApiError(400, "TELA_INVALID_INPUT", f"Tela {kind} 媒体数量超限")
    files: list[Path] = []
    allowed_roots = [(run_dir / "inputs" / "files").resolve(), (run_dir / "outputs" / "media").resolve()]
    for item in items:
        candidate: str | None = None
        item_kind = kind
        if isinstance(item, str):
            candidate = _resolve_run_media_url(item, run_dir) or item
        elif isinstance(item, dict):
            raw_kind = item.get("kind")
            item_kind = str((item.get("mediaKind") if raw_kind == "media" else raw_kind) or item.get("mediaKind") or kind)
            locator = item.get("locator") if isinstance(item.get("locator"), dict) else item
            locator_type = locator.get("type") if isinstance(locator, dict) else None
            if locator_type == "path" and isinstance(locator.get("value"), str):
                candidate = locator["value"]
            elif locator_type == "url" and isinstance(locator.get("value"), str):
                candidate = _resolve_run_media_url(locator["value"], run_dir)
            elif isinstance(item.get("path"), str):
                candidate = item["path"]
            elif isinstance(item.get("url"), str):
                candidate = _resolve_run_media_url(item["url"], run_dir) or item["url"]
        if item_kind != kind or not candidate or not Path(candidate).is_absolute():
            raise ApiError(400, "TELA_INVALID_INPUT", f"Tela {kind} 需要本次运行已归档的 {kind} 媒体")
        resolved = Path(candidate).resolve()
        if not any(resolved.is_relative_to(root) for root in allowed_roots) or not resolved.is_file():
            raise ApiError(400, "TELA_INVALID_INPUT", f"Tela {kind} 媒体不在本次运行归档目录内")
        files.append(resolved)
    return files


def _item_has_conflicting_kind(item: Any, expected_kind: str) -> bool:
    if not isinstance(item, dict):
        return False
    raw_kind = item.get("kind")
    effective = (item.get("mediaKind") if raw_kind == "media" else raw_kind) or item.get("mediaKind")
    return isinstance(effective, str) and bool(effective) and effective != expected_kind


def _extract_item_data_url(item: Any, *, expected_kind: str) -> str | None:
    if isinstance(item, str):
        text = item.strip()
        return text if text.lower().startswith("data:") else None
    if not isinstance(item, dict) or _item_has_conflicting_kind(item, expected_kind):
        return None
    for key in ("dataUrl", "url"):
        val = item.get(key)
        if isinstance(val, str) and val.lstrip().lower().startswith("data:"):
            return val.strip()
    locator = item.get("locator")
    if isinstance(locator, dict):
        loc_type = locator.get("type")
        loc_val = locator.get("value")
        if loc_type in ("data_url", "dataUrl", "url") and isinstance(loc_val, str) and loc_val.lstrip().lower().startswith("data:"):
            return loc_val.strip()
    return None


def _extract_item_http_url(item: Any, *, expected_kind: str) -> str | None:
    if isinstance(item, str):
        text = item.strip()
        return text if text.lower().startswith(("http://", "https://")) else None
    if not isinstance(item, dict) or _item_has_conflicting_kind(item, expected_kind):
        return None
    locator = item.get("locator")
    if isinstance(locator, dict):
        if locator.get("type") == "url" and isinstance(locator.get("value"), str):
            text = locator["value"].strip()
            return text if text.lower().startswith(("http://", "https://")) else None
        return None
    for key in ("url", "previewUrl"):
        val = item.get(key)
        if isinstance(val, str) and val.lstrip().lower().startswith(("http://", "https://")):
            return val.strip()
    return None


def _decode_inline_media(
    data_url: str, *, kind: str, max_bytes: int, error_code: str, label: str
) -> tuple[bytes, str]:
    match = _DATA_URL_RE.fullmatch(data_url.strip())
    if match is None:
        raise ApiError(400, error_code, f"{label}：data URL 仅支持 base64 编码的 {kind} 媒体")
    mime = match.group(1).strip().lower()
    ext = _EXT_BY_MIME.get(mime)
    if not ext or not mime.startswith(f"{kind}/"):
        raise ApiError(400, error_code, f"{label}：不支持的 {kind} data URL 类型：{mime}")
    payload_b64 = re.sub(r"\s+", "", match.group(2))
    if not payload_b64:
        raise ApiError(400, error_code, f"{label}：base64 {kind} 媒体内容为空")
    if (len(payload_b64) * 3) // 4 > max_bytes + 4:
        mb = max(1, max_bytes // (1024 * 1024))
        raise ApiError(413, error_code, f"{label}：内联 {kind} 媒体超过 {mb}MB 上限")
    try:
        raw = base64.b64decode(payload_b64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ApiError(400, error_code, f"{label}：base64 {kind} 媒体解码失败") from exc
    if not raw:
        raise ApiError(400, error_code, f"{label}：base64 {kind} 媒体内容为空")
    if len(raw) > max_bytes:
        mb = max(1, max_bytes // (1024 * 1024))
        raise ApiError(413, error_code, f"{label}：内联 {kind} 媒体超过 {mb}MB 上限")
    return raw, ext


async def _download_remote_media(
    http_url: str,
    *,
    kind: str,
    scratch_dir: Path,
    cancel_event: asyncio.Event | None,
    max_bytes: int,
    error_code: str,
    label: str,
) -> Path:
    parsed = urlsplit(http_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise ApiError(400, error_code, f"{label}：远程 {kind} 媒体 URL 无效")
    from backend.core.config import is_loopback_host
    from backend.core.security import validate_public_http_url

    if not is_loopback_host(parsed.hostname):
        validate_public_http_url(http_url)

    timeout = httpx.Timeout(30.0, connect=10.0, read=120.0)
    chunks = bytearray()
    content_type = ""
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            async with client.stream("GET", http_url) as resp:
                if resp.status_code != 200:
                    raise ApiError(400, error_code, f"{label}：下载远程 {kind} 媒体失败（HTTP {resp.status_code}）")
                content_type = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                if content_type and content_type != "application/octet-stream" and not content_type.startswith(f"{kind}/"):
                    raise ApiError(400, error_code, f"{label}：远程地址返回的不是 {kind} 媒体（{content_type}）")
                async for chunk in resp.aiter_bytes(65536):
                    if cancel_event is not None and cancel_event.is_set():
                        raise ApiError(499, "RUN_CANCELLED", "任务已取消")
                    chunks.extend(chunk)
                    if len(chunks) > max_bytes:
                        mb = max(1, max_bytes // (1024 * 1024))
                        raise ApiError(413, error_code, f"{label}：远程 {kind} 媒体超过 {mb}MB 上限")
    except ApiError:
        raise
    except httpx.HTTPError as exc:
        raise ApiError(400, error_code, f"{label}：无法下载远程 {kind} 媒体：{exc}") from exc

    if not chunks:
        raise ApiError(400, error_code, f"{label}：远程 {kind} 媒体内容为空")

    ext = _EXT_BY_MIME.get(content_type, "")
    if not ext:
        url_suffix = Path(unquote(parsed.path)).suffix.lower()
        if _SAFE_SUFFIX_RE.fullmatch(url_suffix):
            ext = url_suffix
        else:
            ext = _DEFAULT_EXT_BY_KIND.get(kind, ".bin")
    target = (scratch_dir / f"source{ext}").resolve()
    target.write_bytes(bytes(chunks))
    return target


async def resolve_or_fetch_media_file(
    value: Any,
    *,
    kind: str,
    run_dir: Path,
    scratch_dir: Path,
    cancel_event: asyncio.Event | None = None,
    max_bytes: int | None = None,
    error_code: str = "INVALID_MEDIA_INPUT",
    label: str = "媒体输入无效",
) -> Path:
    """Resolve a single media input from current-run archive, inline data URL, or remote http(s) URL."""
    items = media_items(value)
    if not items:
        raise ApiError(400, error_code, f"{label}：未提供有效的 {kind} 媒体")
    if len(items) > 1:
        raise ApiError(400, error_code, f"{label}：仅支持提供 1 条 {kind} 媒体")
    item = items[0]

    try:
        archived = resolve_media_files([item], kind=kind, run_dir=run_dir, max_items=1)
        if archived:
            return archived[0]
    except ApiError:
        pass

    limit = max_bytes if max_bytes is not None else _DEFAULT_MAX_BYTES_BY_KIND.get(kind, 100 * 1024 * 1024)

    data_url = _extract_item_data_url(item, expected_kind=kind)
    if data_url is not None:
        raw, ext = _decode_inline_media(data_url, kind=kind, max_bytes=limit, error_code=error_code, label=label)
        target = (scratch_dir / f"source{ext}").resolve()
        target.write_bytes(raw)
        return target

    http_url = _extract_item_http_url(item, expected_kind=kind)
    if http_url is not None:
        return await _download_remote_media(
            http_url,
            kind=kind,
            scratch_dir=scratch_dir,
            cancel_event=cancel_event,
            max_bytes=limit,
            error_code=error_code,
            label=label,
        )

    raise ApiError(
        400,
        error_code,
        f"{label}：未找到可用的 {kind} 媒体（支持已归档媒体、素材库引用、跨运行媒体 URL、data URL 或 http(s) URL）",
    )
