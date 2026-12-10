"""Private Qwen PATCH wire contract. These helpers neither authorize a request nor open a DB."""
from __future__ import annotations

import json

from .route import ApiError, DEFAULTS, DOCUMENT_KEY, PATH_FIELDS, integer, read_settings
from .write_repository import ValidatedSettings, _TRIM, checked_settings

# A fully escaped legal document fits: three 1024 UTF-16-unit paths plus a 64-unit device.
MAX_SETTINGS_BODY = 32 * 1024
_REQUIRED = {"revision", "enabled", *PATH_FIELDS}
_OPTIONAL = {"device", "timeoutSeconds"}


def invalid_config():
    return ApiError(400, "QWEN_TTS_INVALID_CONFIG", "Qwen3-TTS 配置无效")


def prepare_update(raw) -> ValidatedSettings:
    """Full replacement. Omission resets optional values; input never supplies derived response fields."""
    if type(raw) is not dict or not _REQUIRED <= raw.keys() or raw.keys() - (_REQUIRED | _OPTIONAL):
        raise invalid_config()
    def text(name, fallback=None):
        value = raw.get(name, fallback)
        if not isinstance(value, str):
            raise invalid_config()
        return value.strip(_TRIM)
    def number(name, low, high, fallback=None):
        value = raw.get(name, fallback)
        if not integer(value, low, high):
            raise invalid_config()
        return int(value)
    return checked_settings(ValidatedSettings(number("revision", 0, 2**53 - 1), raw["enabled"],
                            *(text(name) for name in PATH_FIELDS), text("device", DEFAULTS["device"]),
                            number("timeoutSeconds", 1, 3600, DEFAULTS["timeoutSeconds"])))


def project_confirmed(snapshot, expected_revision):
    """Do not report success from a missing/stale/malformed receipt or re-read after commit."""
    if (type(snapshot) is not dict or set(snapshot) != (set(DEFAULTS) | {"id"})
            or snapshot.get("id") != DOCUMENT_KEY[2] or snapshot.get("revision") != expected_revision + 1):
        raise RuntimeError("Qwen settings write not confirmed; read the current settings")
    return read_settings(lambda *_: snapshot)


def cookie_origin_allowed(environ, trusted_origin):
    """A private host passes its configured origin; never derive it from Host or forwarded headers."""
    return bool(trusted_origin and environ.get("HTTP_ORIGIN") == trusted_origin)


def read_json(environ):
    """Call only after entry authorization and query rejection. Never read an unbounded WSGI stream."""
    if environ.get("HTTP_CONTENT_ENCODING", "").lower() not in ("", "identity"):
        raise ApiError(415, "UNSUPPORTED_CONTENT_ENCODING", "此设置入口不接受压缩请求")
    media = environ.get("CONTENT_TYPE", "").partition(";")[0].strip().lower()
    if media != "application/json":
        raise invalid_config()
    raw_length = environ.get("CONTENT_LENGTH", "")
    stream = environ.get("wsgi.input")
    too_large = ApiError(413, "REQUEST_TOO_LARGE", "请求内容过大，请缩小后重试")
    bad = ApiError(400, "INVALID_JSON", "请求参数或JSON格式无效")
    if stream is None:
        raise bad
    if raw_length != "":
        if not (isinstance(raw_length, str) and raw_length.isascii() and raw_length.isdecimal()):
            raise bad
        if len(raw_length.lstrip("0")) > 6:
            raise too_large
        length = int(raw_length.lstrip("0") or "0")
        if length > MAX_SETTINGS_BODY:
            raise too_large
        data = stream.read(length)
        if len(data) != length:
            raise bad
    elif environ.get("wsgi.input_terminated") is True:
        data = stream.read(MAX_SETTINGS_BODY + 1)
        if len(data) > MAX_SETTINGS_BODY:
            raise too_large
    else:
        raise ApiError(411, "LENGTH_REQUIRED", "需要有界的 JSON 请求体")
    def reject_constant(_):
        raise ValueError("not JSON")
    try:
        return json.loads(data.decode("utf-8-sig"), parse_constant=reject_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise bad from None
