"""Unified API error envelope, secret/path redaction, and FastAPI exception handlers."""
from __future__ import annotations

import sys
import time
from typing import Any
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.core.logging import log
from backend.core.redaction import redact_error_text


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


def _error_origin() -> str:
    """Return the failing frame as ``module:function:line`` without locals or source text.

    A traceback can carry prompt text, response bodies, and credentials in its
    formatted string; the origin coordinate is what a maintainer needs.
    """
    try:
        exc_type, _exc, tb = sys.exc_info()
        if tb is None:
            return "unknown"
        frame = tb
        while frame.tb_next is not None:
            frame = frame.tb_next
        code = frame.tb_frame.f_code
        return f"{code.co_filename.rsplit('/', 1)[-1].rsplit(chr(92), 1)[-1]}:{code.co_name}:{frame.tb_lineno}"
    except Exception:
        return "unknown"


def _duration_ms(request: Request) -> float:
    started = getattr(request.state, "log_started_at", None)
    if not isinstance(started, (int, float)):
        return 0.0
    return round((time.perf_counter() - float(started)) * 1000, 2)


def install_error_handlers(app: FastAPI, *, redact_errors: bool) -> None:
    """Register unified exception handlers preserving the canonical error contract."""

    @app.exception_handler(ApiError)
    async def _handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        rid = request_id_from(request)
        log(
            "error" if exc.status_code >= 500 else "warn",
            "http.error",
            requestId=rid,
            method=request.method,
            path=request.url.path,
            status=exc.status_code,
            code=exc.code,
            errorSummary=redact_error_text(exc.message)[:160],
            durationMs=_duration_ms(request),
        )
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
        log(
            "warn",
            "http.error",
            requestId=rid,
            method=request.method,
            path=request.url.path,
            status=400,
            code="INVALID_REQUEST",
            errorSummary="请求参数校验失败",
            issueCount=len(exc.errors()),
            issueLocs=[
                ".".join(str(part) for part in item.get("loc", ()))[:64]
                for item in exc.errors()[:5]
            ],
            durationMs=_duration_ms(request),
        )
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
        log(
            "error" if exc.status_code >= 500 else "warn",
            "http.error",
            requestId=rid,
            method=request.method,
            path=request.url.path,
            status=exc.status_code,
            code=code,
            errorSummary=redact_error_text(str(exc.detail))[:160],
            durationMs=_duration_ms(request),
        )
        msg = "服务内部错误" if redact_errors and exc.status_code >= 500 else str(exc.detail)
        return _error_response(exc.status_code, code, msg, rid, redact=redact_errors)

    @app.exception_handler(Exception)
    async def _handle_unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        rid = request_id_from(request)
        log(
            "error",
            "http.error",
            requestId=rid,
            method=request.method,
            path=request.url.path,
            status=500,
            code="INTERNAL_ERROR",
            errorType=type(exc).__name__,
            # Never log str(exc) or a formatted traceback here: both can carry prompt
            # text, response bodies, or DSNs. The frame coordinate is enough to locate it.
            origin=_error_origin(),
            durationMs=_duration_ms(request),
        )
        return _error_response(
            500,
            "INTERNAL_ERROR",
            "服务器内部错误，请凭 requestId 排查",
            rid,
            redact=redact_errors,
        )
