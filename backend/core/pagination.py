"""Unified PostgreSQL keyset cursor pagination primitives."""
from __future__ import annotations

import base64
import binascii
import json
from typing import Any, Generic, TypeVar

from pydantic import BaseModel

from .errors import ApiError

T = TypeVar("T")


class PageResponse(BaseModel, Generic[T]):
    """Canonical keyset-paginated list response."""

    items: list[T]
    nextCursor: str | None = None
    hasMore: bool = False


def encode_cursor(values: dict[str, Any], *, filter_hash: str | None = None) -> str:
    """Encode keyset cursor fields and optional query filter digest into URL-safe Base64."""
    payload: dict[str, Any] = {"v": 1, "k": values}
    if filter_hash is not None:
        payload["f"] = filter_hash
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(token: str, *, expected_filter_hash: str | None = None) -> dict[str, Any]:
    """Decode and validate a keyset cursor token; detect query filter drift as 409 PAGE_CHANGED."""
    if not token or not isinstance(token, str):
        raise ApiError(400, "INVALID_CURSOR", "分页游标格式无效")
    padded = token + ("=" * (-len(token) % 4))
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise ApiError(400, "INVALID_CURSOR", "分页游标解析失败") from exc
    if not isinstance(obj, dict) or obj.get("v") != 1 or not isinstance(obj.get("k"), dict):
        raise ApiError(400, "INVALID_CURSOR", "分页游标版本或内容无效")
    if expected_filter_hash is not None and obj.get("f") != expected_filter_hash:
        raise ApiError(409, "PAGE_CHANGED", "筛选条件已变化，请从首页重新分页读取")
    return obj["k"]
