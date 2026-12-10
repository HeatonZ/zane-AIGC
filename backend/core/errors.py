"""Unified API error envelope, secret/path redaction, and FastAPI exception handlers."""
from __future__ import annotations

import re
from typing import Any
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

_DSN_RE = re.compile(r"\b(?:postgres(?:ql)?|mysql|redis|amqp|https?)://[^\s\"']+", re.IGNORECASE)
_BEARER_RE = re.compile(r"\b(Bearer\s+)(?!Bearer\b)[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_SECRET_KV_RE = re.compile(
    r"((?:password|passwd|secret|token|api[_-]?key|authorization)\s*[=:]\s*)([^\s,;\"']+)",
    re.IGNORECASE,
)
_WIN_PATH_RE = re.compile(r"\b[A-Za-z]:\\(?:[^\\\s\"'<>|]+\\)*[^\\\s\"'<>|]*")
_POSIX_SENSITIVE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])/(?:home|Users|var|etc|opt|srv|root|tmp|mnt|Volumes)/[^\s\"']+")
_INTERNAL_HOST_PORT_RE = re.compile(r"\b(?:127\.0\.0\.1|0\.0\.0\.0|localhost|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+):\d+\b")


class ApiError(Exception):
    """Domain or protocol error mapped to the canonical JSON error envelope."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        retry_after: int | None = None,
        outcome: str | None = None,
        recovery: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.retry_after = retry_after
        self.outcome = outcome
        self.recovery = recovery


def redact_error_text(text: str) -> str:
    """Scrub credentials, DSNs, local filesystem paths, and internal host:port strings."""
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", text)
    cleaned = _SECRET_KV_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _DSN_RE.sub("[REDACTED_URL]", cleaned)
    cleaned = _WIN_PATH_RE.sub("[REDACTED_PATH]", cleaned)
    cleaned = _POSIX_SENSITIVE_PATH_RE.sub("[REDACTED_PATH]", cleaned)
    cleaned = _INTERNAL_HOST_PORT_RE.sub("[REDACTED_ADDR]", cleaned)
    return cleaned


def error_payload(
    code: str,
    message: str,
    request_id: str,
    *,
    details: dict[str, Any] | None = None,
    redact: bool = False,
) -> dict[str, Any]:
    """Build the canonical error envelope {error, code, requestId, details?}."""
    rendered = redact_error_text(message) if redact else message
    payload: dict[str, Any] = {
        "error": rendered,
        "code": code,
        "requestId": request_id,
    }
    if details is not None and not redact:
        payload["details"] = details
    return payload


def request_id_from(request: Request) -> str:
    """Return the bound request ID or generate one if missing."""
    rid = getattr(request.state, "request_id", None)
    if isinstance(rid, str) and rid:
        return rid
    rid = str(uuid.uuid4())
    request.state.request_id = rid
    return rid


def _error_response(
    status_code: int,
    code: str,
    message: str,
    request_id: str,
    *,
    details: dict[str, Any] | None = None,
    retry_after: int | None = None,
    redact: bool = False,
) -> JSONResponse:
    headers = {
        "X-Request-ID": request_id,
        "Cache-Control": "no-store",
    }
    if retry_after is not None:
        headers["Retry-After"] = str(max(1, int(retry_after)))
    return JSONResponse(
        status_code=status_code,
        content=error_payload(code, message, request_id, details=details, redact=redact),
        media_type="application/json; charset=utf-8",
        headers=headers,
    )


def install_error_handlers(app: FastAPI, *, redact_errors: bool) -> None:
    """Register unified exception handlers preserving the canonical error contract."""

    @app.exception_handler(ApiError)
    async def _handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        rid = request_id_from(request)
        msg = "服务暂时不可用，请稍后重试" if redact_errors and exc.status_code >= 500 else exc.message
        return _error_response(
            exc.status_code,
            exc.code,
            msg,
            rid,
            details=exc.details,
            retry_after=exc.retry_after,
            redact=redact_errors,
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        rid = request_id_from(request)
        details = None if redact_errors else {"issues": exc.errors()}
        return _error_response(
            400,
            "INVALID_REQUEST",
            "请求参数校验失败",
            rid,
            details=details,
            redact=redact_errors,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        rid = request_id_from(request)
        code = "OBJECT_NOT_FOUND" if exc.status_code == 404 else f"HTTP_{exc.status_code}"
        msg = "服务内部错误" if redact_errors and exc.status_code >= 500 else str(exc.detail)
        return _error_response(exc.status_code, code, msg, rid, redact=redact_errors)

    @app.exception_handler(Exception)
    async def _handle_unhandled_error(request: Request, _exc: Exception) -> JSONResponse:
        rid = request_id_from(request)
        return _error_response(
            500,
            "INTERNAL_ERROR",
            "服务器内部错误，请凭 requestId 排查",
            rid,
            redact=redact_errors,
        )
