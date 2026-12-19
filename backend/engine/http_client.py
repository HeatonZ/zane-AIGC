"""Unified httpx transport with DNS-pinned SSRF guard, redirect blocking, cancellation, and no blind retries."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

from backend.core.config import is_loopback_host
from backend.core.errors import ApiError
from backend.core.logging import log
from backend.core.security import validate_public_http_url


class ExternalTransportError(RuntimeError):
    """Raised on provider HTTP failures with explicit ambiguity flag."""

    def __init__(self, code: str, message: str, *, outcome_unknown: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.outcome_unknown = outcome_unknown


class SafeHttpClient:
    """Shared async HTTP transport used by external capability adapters and outbox webhooks."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 30.0,
        allow_loopback_hosts: bool = False,
        resolver: Callable[[str, int], list[str]] | None = None,
    ) -> None:
        self._transport = transport
        self._timeout = timeout_seconds
        self._allow_loopback_hosts = allow_loopback_hosts
        self._resolver = resolver
        self._client: httpx.AsyncClient | None = None

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                transport=self._transport,
                follow_redirects=False,
                timeout=httpx.Timeout(self._timeout),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _validate_target(self, url: str, *, allow_loopback: bool) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ApiError(400, "INVALID_REQUEST", "外部 URL 必须为合法的 http 或 https 地址")
        if parts.username is not None or parts.password is not None:
            raise ApiError(400, "INVALID_REQUEST", "外部 URL 不允许内嵌用户凭据")
        if allow_loopback and self._allow_loopback_hosts and is_loopback_host(parts.hostname):
            return
        validate_public_http_url(url, resolver=self._resolver)

    async def request(
        self,
        method: str,
        url: str,
        *,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        cancel_event: asyncio.Event | None = None,
        allow_loopback: bool = False,
        idempotent_retries: int = 0,
        form_data: dict[str, str] | None = None,
        files: list[tuple[str, tuple[str, bytes, str]]] | None = None,
        timeout_seconds: float | None = None,
        max_response_bytes: int = 4 * 1024 * 1024,
        connect_retries: int = 2,
    ) -> httpx.Response:
        """Execute an SSRF-guarded HTTP request with redirect blocking and explicit unknown handling."""
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError("Run cancelled before external HTTP request")
        self._validate_target(url, allow_loopback=allow_loopback)
        client = await self._ensure_client()

        async def bounded_request() -> httpx.Response:
            kwargs: dict[str, Any] = {"headers": headers}
            if files is not None:
                kwargs.update(data=form_data, files=files)
            else:
                kwargs["json"] = json_body
            if timeout_seconds is not None:
                kwargs["timeout"] = httpx.Timeout(timeout_seconds)
            async with client.stream(method.upper(), url, **kwargs) as response:
                if 300 <= response.status_code < 400:
                    raise ExternalTransportError("REDIRECT_BLOCKED", "禁止跟踪外部 HTTP 重定向")
                length = response.headers.get("content-length", "")
                if length.isdigit() and int(length) > max_response_bytes:
                    raise ExternalTransportError("HTTP_RESPONSE_TOO_LARGE", "外部响应超过大小限制")
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(content) + len(chunk) > max_response_bytes:
                        raise ExternalTransportError("HTTP_RESPONSE_TOO_LARGE", "外部响应超过大小限制")
                    content.extend(chunk)
                # aiter_bytes already decoded the wire representation. Do not decode it twice.
                decoded_headers = httpx.Headers(response.headers)
                decoded_headers.pop("content-encoding", None)
                decoded_headers.pop("content-length", None)
                decoded_headers.pop("transfer-encoding", None)
                return httpx.Response(response.status_code, headers=decoded_headers, content=bytes(content), request=response.request)

        attempt = 0
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError("Run cancelled during external HTTP request")
            try:
                req_coro = bounded_request()
                if cancel_event is None:
                    resp = await req_coro
                else:
                    req_task = asyncio.create_task(req_coro)
                    cancel_task = asyncio.create_task(cancel_event.wait())
                    done, pending = await asyncio.wait({req_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED)
                    for p in pending:
                        p.cancel()
                        try:
                            await p
                        except BaseException:
                            pass
                    if cancel_task in done and cancel_event.is_set():
                        raise asyncio.CancelledError("Run cancelled while awaiting HTTP response")
                    resp = req_task.result()
            except asyncio.CancelledError:
                raise
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                # Connection never established: the request was not sent, so retrying is safe for any method.
                can_retry = attempt < connect_retries and not (cancel_event is not None and cancel_event.is_set())
                log(
                    "warn",
                    "provider.transport_retry" if can_retry else "provider.transport_failed",
                    method=method.upper(),
                    host=urlsplit(url).hostname or "",
                    errorType=type(exc).__name__,
                    outcomeUnknown=False,
                    attempt=attempt + 1,
                )
                if can_retry:
                    attempt += 1
                    await asyncio.sleep(min(0.4 * attempt, 1.5))
                    continue
                raise ExternalTransportError("EXTERNAL_CONNECT_ERROR", f"外部服务连接失败: {exc}", outcome_unknown=False) from exc
            except (httpx.TimeoutException, httpx.ReadError, httpx.RemoteProtocolError) as exc:
                # Response may have already been accepted remotely — mark outcome_unknown unless explicitly read-only retryable.
                retryable = idempotent_retries > attempt and method.upper() in ("GET", "HEAD")
                log(
                    "warn",
                    "provider.transport_retry" if retryable else "provider.transport_failed",
                    method=method.upper(),
                    host=urlsplit(url).hostname or "",
                    errorType=type(exc).__name__,
                    outcomeUnknown=method.upper() not in ("GET", "HEAD"),
                    attempt=attempt + 1,
                )
                if retryable:
                    attempt += 1
                    await asyncio.sleep(0.05 * attempt)
                    continue
                detail = str(exc).strip() or type(exc).__name__
                raise ExternalTransportError(
                    "EXTERNAL_OUTCOME_UNKNOWN",
                    f"外部请求等待结果超时或连接中断，严禁自动重提: {detail}",
                    outcome_unknown=method.upper() not in ("GET", "HEAD"),
                ) from exc

            if 300 <= resp.status_code < 400:
                raise ExternalTransportError("REDIRECT_BLOCKED", "禁止跟踪外部 HTTP 重定向", outcome_unknown=False)
            if resp.status_code >= 500 and idempotent_retries > attempt and method.upper() in ("GET", "HEAD"):
                attempt += 1
                await asyncio.sleep(0.05 * attempt)
                continue
            return resp
