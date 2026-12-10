"""Security primitives: actor context, origin/CSRF guard, rate limiters, SSRF DNS pinning, path containment."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path
import socket
import threading
import time
from typing import Callable, Literal
from urllib.parse import urlsplit

from .errors import ApiError


@dataclass(frozen=True, slots=True)
class Principal:
    """Authoritative server-verified actor projection (never client-asserted)."""

    user_id: str
    username: str
    role: Literal["admin", "user"]
    enabled: bool
    auth_version: int = 1


@dataclass(frozen=True, slots=True)
class RequestContext:
    """Per-request context passed through single-source operation handlers."""

    request_id: str
    public_user_only: bool = False
    actor_header: str | None = None
    principal: Principal | None = None
    client_ip: str | None = None


def validate_same_origin(
    *,
    origin: str | None,
    host: str | None,
    sec_fetch_site: str | None,
    trusted_origin: str,
) -> None:
    """Enforce exact origin/host/fetch-site agreement for cookie-authenticated mutations."""
    trusted = urlsplit(trusted_origin)
    if sec_fetch_site == "cross-site":
        raise ApiError(403, "INVALID_REQUEST_ORIGIN", "禁止跨站请求")
    if not host or host.lower() != trusted.netloc.lower():
        raise ApiError(403, "INVALID_REQUEST_ORIGIN", "请求 Host 与受信任来源不一致")
    if origin is None or origin != f"{trusted.scheme}://{trusted.netloc}":
        raise ApiError(403, "INVALID_REQUEST_ORIGIN", "请求 Origin 无效或缺失")


def validate_actor_header(actor_header: str | None, principal: Principal | None) -> None:
    """Reject stale browser tabs whose X-Zane-Actor disagrees with the active session principal."""
    if actor_header is not None and principal is not None and actor_header != principal.user_id:
        raise ApiError(409, "IDENTITY_CHANGED", "登录身份已变化，请刷新页面后重试")


class LoginLimiter:
    """In-memory sliding-window and in-flight concurrency limiter for login attempts."""

    def __init__(
        self,
        *,
        window_seconds: float = 60.0,
        max_attempts: int = 10,
        max_concurrent: int = 4,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window = window_seconds
        self._max_attempts = max_attempts
        self._max_concurrent = max_concurrent
        self._clock = clock
        self._lock = threading.Lock()
        self._attempts: dict[str, deque[float]] = {}
        self._active: dict[str, int] = {}

    def enter(self, key: str) -> None:
        """Reserve one login attempt slot for key, or raise 429 LOGIN_RATE_LIMITED."""
        now = self._clock()
        with self._lock:
            bucket = self._attempts.setdefault(key, deque())
            cutoff = now - self._window
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self._max_attempts:
                retry_after = max(1, int(bucket[0] + self._window - now) + 1)
                raise ApiError(429, "LOGIN_RATE_LIMITED", "登录尝试过于频繁，请稍后重试", retry_after=retry_after)
            current = self._active.get(key, 0)
            if current >= self._max_concurrent:
                raise ApiError(429, "LOGIN_RATE_LIMITED", "并发登录请求过多，请稍后重试", retry_after=1)
            bucket.append(now)
            self._active[key] = current + 1

    def leave(self, key: str) -> None:
        """Release the in-flight concurrency slot for key."""
        with self._lock:
            current = self._active.get(key, 0)
            if current <= 1:
                self._active.pop(key, None)
            else:
                self._active[key] = current - 1


def is_public_ip(ip_text: str) -> bool:
    """Return True only when ip_text is a globally routable unicast IP."""
    try:
        addr = ip_address(ip_text.split("%", 1)[0])
    except ValueError:
        return False
    if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_reserved or addr.is_unspecified:
        return False
    return bool(addr.is_global)


def validate_public_http_url(
    url: str,
    *,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> list[str]:
    """Validate http/https URL and resolve all target IPs to block SSRF to internal networks."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ApiError(400, "INVALID_REQUEST", "外部 URL 必须为合法的 http 或 https 地址")
    if parts.username is not None or parts.password is not None:
        raise ApiError(400, "INVALID_REQUEST", "外部 URL 不允许内嵌用户凭据")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    host = parts.hostname
    if resolver is None:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ApiError(400, "INVALID_REQUEST", "无法解析外部目标主机") from exc
        ips = list(dict.fromkeys(info[4][0] for info in infos))
    else:
        ips = list(dict.fromkeys(resolver(host, port)))
    if not ips or not all(is_public_ip(ip) for ip in ips):
        raise ApiError(403, "SSRF_BLOCKED", "目标地址不属于允许访问的公网 IP")
    return ips


def resolve_contained_path(root: Path, relative: str) -> Path:
    """Resolve relative under root using realpath and reject empty, NUL, absolute, or escaping paths."""
    if not relative or "\0" in relative or Path(relative).is_absolute():
        raise ApiError(400, "INVALID_PATH", "文件路径必须为非空相对路径")
    root_real = root.resolve()
    target_real = (root_real / relative).resolve()
    if target_real != root_real and not target_real.is_relative_to(root_real):
        raise ApiError(403, "PATH_OUTSIDE_ROOT", "文件路径超出允许的根目录范围")
    return target_real
