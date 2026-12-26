"""Credential-only sanitizer for scene/package business error messages.

Unlike ``backend.core.redaction.redact_error_text`` (fail-closed log scrubbing that
drops ``message:``/``prompt:`` tails and URLs), package run errors are diagnostic
receipts consumed by agents: the business cause after ``message:`` must survive
intact while API keys, tokens, passwords and authorization credentials are still
redacted. Sanitization always runs BEFORE length truncation.
"""
from __future__ import annotations

import re
from typing import Any

PACKAGE_ERROR_MESSAGE_LIMIT = 4000
TRUNCATED_MARKER = "…[TRUNCATED]"
_MAX_SCAN_CHARS = 65536
_REDACTED = "[REDACTED]"

# Credential-bearing key names only. Deliberately excludes message/prompt/body/content
# and bare `key` (workflow output keys), while covering snake_case/camelCase/kebab-case.
_CRED_KEY_NAME = (
    r"(?:password|passwd|secret(?:[_-]?key)?|(?:api|access|auth|refresh|id|bearer)?[_-]?token"
    r"|api[_-]?key|(?:access|private|secret|encryption|signing)[_-]?key|client[_-]?secret"
    r"|authorization|cookies?|set[-_]?cookie|credentials?|session(?:[_-]?(?:id|key))?|dsn)"
)
_CRED_KV_RE = re.compile(
    rf"(?i)(?<![A-Za-z0-9_.-])([\"']?[A-Za-z0-9_.-]*{_CRED_KEY_NAME}[A-Za-z0-9_.-]*[\"']?\s*[=:]\s*)"
    rf"(?!\[REDACTED\])(\"(?:\\.|[^\"\\\r\n])*\"|'(?:\\.|[^'\\\r\n])*'|(?:Bearer|Basic)\s+[^\s,;}}\]]+|[^\s,;}}\]]+)"
)
_BEARER_RE = re.compile(r"\b(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.I)
_URL_USERINFO_RE = re.compile(r"([a-z][a-z0-9+.-]*://[^/\s:@]+:)[^@\s/]+(@)", re.I)
_SK_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9]{16,}\b")


def _redact_kv_value(match: re.Match[str]) -> str:
    prefix, value = match.group(1), match.group(2)
    if _REDACTED in value:
        return match.group(0)
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        return f'{prefix}"{_REDACTED}"'
    if len(value) >= 2 and value[0] == "'" and value[-1] == "'":
        return f"{prefix}'{_REDACTED}'"
    return f"{prefix}{_REDACTED}"


def sanitize_package_error_text(text: str, *, limit: int = PACKAGE_ERROR_MESSAGE_LIMIT) -> tuple[str, bool]:
    """Redact credentials without swallowing `message:` bodies, then clip with marker.

    Returns ``(cleaned_text, truncated)``. When ``truncated`` is True, the returned
    text ends with ``…[TRUNCATED]`` and ``len(cleaned_text) <= limit``.
    """
    if limit <= 0:
        return "", bool(text)
    # Bound input before regex scanning: output never exceeds `limit` chars, so
    # scanning beyond `_MAX_SCAN_CHARS` cannot contribute to the kept prefix.
    raw = text[:_MAX_SCAN_CHARS]
    cleaned = _URL_USERINFO_RE.sub(rf"\1{_REDACTED}\2", raw)
    cleaned = _CRED_KV_RE.sub(_redact_kv_value, cleaned)
    cleaned = _BEARER_RE.sub(rf"\1{_REDACTED}", cleaned)
    cleaned = _SK_TOKEN_RE.sub(_REDACTED, cleaned)

    truncated = len(cleaned) > limit or len(text) > _MAX_SCAN_CHARS
    if truncated:
        suffix = TRUNCATED_MARKER if limit >= len(TRUNCATED_MARKER) else TRUNCATED_MARKER[:limit]
        keep = max(0, limit - len(suffix))
        cleaned = cleaned[:keep] + suffix
    return cleaned, truncated


def extract_error_code(value: Any, *, max_len: int = 100) -> str | None:
    """Extract a non-empty string `code` from a structured `{code, message}` error."""
    if isinstance(value, dict):
        code = value.get("code")
        if isinstance(code, str) and code.strip():
            return code.strip()[:max_len]
    return None
