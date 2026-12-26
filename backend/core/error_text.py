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
# Key names and URL schemes stay bounded with word-boundary / lookbehind anchors so there
# are no O(N^2) start positions. Secret VALUES must NOT be length-capped: a capped value
# match would redact only a prefix and leave the long secret tail in plaintext below the
# 4000-char output limit. Instead values are consumed in full via linear, non-overlapping
# patterns (quoted bodies use disjoint `\\.` vs `[^"\\]` alternatives; unquoted bodies stop
# at delimiters), so backtracking never scans the same span from multiple start positions.
_CRED_KV_RE = re.compile(
    rf"(?i)(?<![A-Za-z0-9_.-])([\"']?[A-Za-z0-9_.-]{{0,32}}{_CRED_KEY_NAME}[A-Za-z0-9_.-]{{0,24}}[\"']?[ \t]{{0,4}}[=:][ \t]{{0,4}})"
    rf"(?!\[REDACTED\])("
    rf"\"(?:\\.|[^\"\\\r\n])*\""
    rf"|'(?:\\.|[^'\\\r\n])*'"
    rf"|\"(?:\\.|[^\"\\\r\n])*"
    rf"|'(?:\\.|[^'\\\r\n])*"
    rf"|(?:Bearer|Basic)[ \t]+[^\s,;}}\]]+"
    rf"|[^\s,;}}\]]+"
    rf")"
)
_BEARER_RE = re.compile(r"\b(Bearer[ \t]+)[A-Za-z0-9._~+/=-]+", re.I)
_URL_USERINFO_RE = re.compile(r"\b([a-z][a-z0-9+.-]{0,31}://[^/\s:@]+:)[^@\s/]+(@)", re.I)
_SK_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9]{16,}\b")


def _redact_kv_value(match: re.Match[str]) -> str:
    prefix, value = match.group(1), match.group(2)
    if _REDACTED in value:
        return match.group(0)
    if value.startswith('"'):
        return f'{prefix}"{_REDACTED}"'
    if value.startswith("'"):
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
