"""Fail-closed diagnostic sanitization, before any UTF-8 truncation."""
from __future__ import annotations

import json
import math
import re
from typing import Any

_REDACTED = '[REDACTED]'
_CORRELATION = ('requestId', 'runId', 'stepId', 'sceneId', 'packageRunId', 'releaseId', 'actorId')
_URL_RE = re.compile(r'\b(?:https?|postgres(?:ql)?|mysql|redis|amqp)://[^\s\"\'<>]+', re.I)
_BEARER_RE = re.compile(r'\bBearer\s+[A-Za-z0-9._~+/=-]+', re.I)
_WIN_PATH_RE = re.compile(r'\b[A-Za-z]:\\(?:[^\\\s\"\'<>|]+\\)*[^\\\s\"\'<>|]*')
_POSIX_PATH_RE = re.compile(r'(?<![A-Za-z0-9_])/(?:home|Users|var|etc|opt|srv|root|tmp|mnt|Volumes)/[^\s\"\']+')
_ADDR_RE = re.compile(r'\b(?:127\.0\.0\.1|0\.0\.0\.0|localhost|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+):\d+\b')
# Remove the entire remaining value/line, not a prefix of a multi-word secret.
# Use ASCII key chars ([A-Za-z0-9_.-]) so Unicode text (e.g., long Chinese strings) cannot trigger O(N^2) regex backtracking.
_KV_RE = re.compile(r'(?i)(?<![A-Za-z0-9_.-])([A-Za-z0-9_.-]*(?:password|passwd|secret|token|api[_-]?key|authorization|cookie|credential|private[_-]?key|session|dsn|prompt|message|body|content|conversation)[A-Za-z0-9_.-]*[\"\']?\s*[=:]\s*).*')


_SAFE_METADATA_KEYS = frozenset({'outputcount', 'inputcount'})


def _sensitive(key: str) -> bool:
    normalized = re.sub(r'[^a-z0-9]', '', key.casefold())
    if normalized in _SAFE_METADATA_KEYS:
        return False
    return any(part in normalized for part in ('password', 'passwd', 'secret', 'token', 'apikey', 'authorization', 'cookie', 'credential', 'privatekey', 'session', 'dsn', 'databaseurl', 'prompt', 'conversation', 'body', 'content', 'payload', 'input', 'output', 'stack', 'errormessage', 'causemessage')) or normalized in {'error', 'message', 'messages', 'headers', 'response', 'request', 'arguments'}


def _clip(text: str, limit: int) -> tuple[str, bool]:
    raw = text.encode('utf-8', errors='replace')
    if len(raw) <= limit:
        return text, False
    suffix = '…[TRUNCATED]'
    return raw[:max(0, limit - len(suffix.encode('utf-8')))].decode('utf-8', errors='ignore') + (suffix if limit >= len(suffix.encode('utf-8')) else ''), True


def _scrub(text: str) -> str:
    # URLs are untrusted and may put credentials in paths as well as userinfo.
    text = _URL_RE.sub('[REDACTED_URL]', text)
    text = _BEARER_RE.sub('Bearer [REDACTED]', text)
    return '\n'.join(_KV_RE.sub(r'\1[REDACTED]', line) for line in text.split('\n'))


def redact_error_text(text: str) -> str:
    cleaned = _scrub(text)
    cleaned = _WIN_PATH_RE.sub('[REDACTED_PATH]', cleaned)
    cleaned = _POSIX_PATH_RE.sub('[REDACTED_PATH]', cleaned)
    return _ADDR_RE.sub('[REDACTED_ADDR]', cleaned)


def redact_log_text(text: str, *, limit: int = 2000) -> tuple[str, bool]:
    # Oversized untrusted strings are not partially scanned: fail closed.
    if len(text) > 4 * 1024 * 1024:
        return '[OMITTED_OVERSIZE]', True
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        cleaned = _scrub(text)
    else:
        if isinstance(parsed, (dict, list)):
            cleaned_value, _ = _value(parsed, depth=0, max_depth=6, max_string=2000)
            cleaned = json.dumps(cleaned_value, ensure_ascii=False, allow_nan=False)
        else:
            cleaned = _scrub(text)
    return _clip(cleaned, limit)


def _value(value: Any, *, depth: int, max_depth: int, max_string: int) -> tuple[Any, bool]:
    if depth > max_depth:
        return '[TRUNCATED_DEPTH]', True
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        truncated = len(value) > 64
        # Preserve identity even if a huge preceding field exhausts the budget.
        keys = [k for k in _CORRELATION if k in value] + [k for k in value if k not in _CORRELATION][:64]
        for key in keys:
            if not isinstance(key, str):
                truncated = True
                continue
            safe_key, clipped = _clip(_scrub(key), 128)
            if _sensitive(key):
                result[safe_key] = _REDACTED
            else:
                result[safe_key], child = _value(value[key], depth=depth + 1, max_depth=max_depth, max_string=max_string)
                truncated |= child
            truncated |= clipped
        return result, truncated
    if isinstance(value, (list, tuple, set)):
        result_list = []
        truncated = len(value) > 32
        for i, item in enumerate(value):
            if i >= 32:
                break
            cleaned, child = _value(item, depth=depth + 1, max_depth=max_depth, max_string=max_string)
            result_list.append(cleaned)
            truncated |= child
        return result_list, truncated
    if isinstance(value, str):
        return redact_log_text(value, limit=max_string)
    if value is None or isinstance(value, bool):
        return value, False
    if isinstance(value, int):
        return (value, False) if value.bit_length() < 128 else ('[OMITTED_NUMBER]', True)
    if isinstance(value, float):
        return (value, False) if math.isfinite(value) else ('[OMITTED_NUMBER]', True)
    # Never call untrusted __str__ / serializer implementations.
    return '[OMITTED_VALUE]', True


def _json_size(fields: dict[str, Any]) -> int:
    return len(json.dumps(fields, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8'))


def redact_fields(fields: dict[str, Any], *, max_depth: int = 6, max_string: int = 2000, max_bytes: int = 16 * 1024) -> tuple[dict[str, Any], bool]:
    try:
        cleaned, truncated = _value(fields, depth=0, max_depth=max_depth, max_string=max_string)
        kept: dict[str, Any] = {}
        for key, value in cleaned.items():
            candidate = {**kept, key: value}
            if _json_size(candidate) <= max_bytes:
                kept = candidate
            else:
                truncated = True
        return kept, truncated
    except Exception:
        return {}, True
