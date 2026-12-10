"""Qwen3-TTS settings service preserving exact Node wire projection, ETag, and validation."""
from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from backend.core.errors import ApiError

from .models import QwenTtsUpdateRequest
from .repo import SettingsRepository

QWEN_SETTING_KEY = "qwen-tts"
_DEFAULTS: dict[str, Any] = {
    "revision": 0,
    "enabled": False,
    "pythonPath": "",
    "runnerPath": "",
    "modelPath": "",
    "device": "cuda:0",
    "timeoutSeconds": 600,
}
_PATH_FIELDS = ("pythonPath", "runnerPath", "modelPath")
_TRIM = "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"


def utf16_length(value: str) -> int:
    return len(value.encode("utf-16-le", "surrogatepass")) // 2


def _valid_local_path(path: str) -> bool:
    if not 1 <= utf16_length(path) <= 1024 or path.strip(_TRIM) != path:
        return False
    if "\0" in path or any(ord(c) < 32 or ord(c) == 127 for c in path):
        return False
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return (path.startswith("/") and not path.startswith("//")) or (
        len(path) >= 3 and path[0].isascii() and path[0].isalpha() and path[1] == ":" and path[2] in "/\\"
    )


def json_wire_bytes(document: dict[str, Any]) -> bytes:
    return json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(
        "utf-8", "backslashreplace"
    )


def express_weak_etag(payload: bytes) -> str:
    digest = base64.b64encode(hashlib.sha1(payload, usedforsecurity=False).digest()).decode("ascii")[:27]
    return f'W/"{len(payload):x}-{digest}"'


def is_not_modified(if_none_match: str | None, cache_control: str | None, tag: str) -> bool:
    if cache_control and any(item.strip() == "no-cache" for item in cache_control.split(",")):
        return False
    if not if_none_match:
        return False
    return if_none_match == "*" or any(t.strip().removeprefix("W/") == tag[2:] for t in if_none_match.split(","))


def project_qwen_settings(saved: dict[str, Any] | None, revision: int) -> dict[str, Any]:
    """Project the exact 11-field Node wire shape in schema key order."""
    merged = {**_DEFAULTS, **({} if saved is None else saved), "revision": int(revision)}
    return {
        "revision": int(merged["revision"]),
        "enabled": bool(merged["enabled"]),
        "pythonPath": str(merged["pythonPath"]),
        "runnerPath": str(merged["runnerPath"]),
        "modelPath": str(merged["modelPath"]),
        "device": str(merged["device"]),
        "timeoutSeconds": int(merged["timeoutSeconds"]),
        "id": QWEN_SETTING_KEY,
        "format": "zane-studio.qwen-tts/v1",
        "configured": all(bool(merged[k]) for k in _PATH_FIELDS),
        "nextAction": "check_qwen_tts",
    }


class QwenTtsSettingsService:
    """Read/write Qwen3-TTS configuration without starting models or runners."""

    def __init__(self, repo: SettingsRepository) -> None:
        self._repo = repo

    async def read(self) -> dict[str, Any]:
        row = await self._repo.get(QWEN_SETTING_KEY)
        if row is None:
            return project_qwen_settings(None, 0)
        return project_qwen_settings(row.value, row.revision)

    async def update(self, body: QwenTtsUpdateRequest) -> dict[str, Any]:
        python_path = body.pythonPath.strip(_TRIM)
        runner_path = body.runnerPath.strip(_TRIM)
        model_path = body.modelPath.strip(_TRIM)
        device = body.device.strip(_TRIM)
        if (
            not all(_valid_local_path(p) for p in (python_path, runner_path, model_path))
            or not 1 <= utf16_length(device) <= 64
            or "\0" in device
        ):
            raise ApiError(400, "QWEN_TTS_INVALID_CONFIG", "Qwen3-TTS 配置无效")
        try:
            device.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ApiError(400, "QWEN_TTS_INVALID_CONFIG", "Qwen3-TTS 配置无效") from exc

        payload = {
            "enabled": body.enabled,
            "pythonPath": python_path,
            "runnerPath": runner_path,
            "modelPath": model_path,
            "device": device,
            "timeoutSeconds": int(body.timeoutSeconds),
        }
        stored = await self._repo.put_checked(QWEN_SETTING_KEY, body.revision, payload)
        return project_qwen_settings(stored.value, stored.revision)
