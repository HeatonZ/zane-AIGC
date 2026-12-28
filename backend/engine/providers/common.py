"""Shared provider helpers for media packaging, error formatting, and templates."""
from __future__ import annotations

import re
from typing import Any

from backend.engine.archived_media import media_collection
from backend.engine.contracts import ExternalReceiptState, ProviderOutcome

_IMAGE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"RIFF", ".webp"),
    (b"BM", ".bmp"),
)
_TEMPLATE_RE = re.compile(r"\{\{\s*([a-zA-Z][a-zA-Z0-9_.]*)\s*\}\}")


def _provider_failure(
    code: str, message: str, *, outcome_unknown: bool = False, external_id: str | None = None
) -> ProviderOutcome:
    return ProviderOutcome(
        status="failed",
        outputs={},
        external_id=external_id,
        outcome_unknown=outcome_unknown,
        error_code=code,
        error_message=message,
        receipt_state=ExternalReceiptState.UNKNOWN if outcome_unknown else ExternalReceiptState.FAILED,
    )


def _media_value(kind: str, filename: str, run_id: Any) -> dict[str, Any]:
    return media_collection(kind, [filename], run_id)


def _media_collection(kind: str, filenames: list[str], run_id: Any) -> dict[str, Any]:
    return media_collection(kind, filenames, run_id)


def _safe_provider_message(value: Any, token: str = "", limit: int = 400) -> str:
    text = str(value or "")
    if token and len(token) >= 4:
        text = text.replace(token, "[已隐藏]")
    text = re.sub(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", r"\1[已隐藏]", text, flags=re.IGNORECASE)
    return re.sub(r"[\0\r\n\t]+", " ", text)[:limit]


def _image_extension(data: bytes) -> str | None:
    for signature, extension in _IMAGE_SIGNATURES:
        if data.startswith(signature):
            if signature == b"RIFF" and data[8:12] != b"WEBP":
                continue
            return extension
    if len(data) >= 12 and data[4:12].startswith(b"ftyp"):
        return ".avif"
    return None



def _json_pointer(value: Any, path: str) -> Any:
    if not path:
        return value
    cur = value
    for raw in path.lstrip("/").split("/"):
        if isinstance(cur, dict):
            cur = cur.get(raw)
        elif isinstance(cur, list):
            try:
                cur = cur[int(raw)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return cur


_MUSIC_BACKENDS = {"cuda", "cpu", "vulkan", "hip", "best"}

