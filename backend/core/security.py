"""Security primitives: actor context, origin/CSRF guard, rate limiters, SSRF DNS pinning, path containment."""
from __future__ import annotations

from collections import deque
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass, field
import hashlib
import hmac
from ipaddress import ip_address
import json
from pathlib import Path
import re
import secrets
import socket
import threading
import time
from typing import Any, Callable, Literal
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
    scene_ids: tuple[str, ...] = ()
    package_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EpisodeChildAdmission:
    """Internal only: never accepted from a request or from a package's JavaScript.

    ``package_id`` is the business package id declared by the caller that constructed this
    admission (required; never defaulted inside the platform core).
    """
    owner_id: str
    parent_id: str
    episode_ref: str
    actor_id: str
    read_current_subject: Callable[[], Awaitable[Principal]]
    package_id: str

    def check_target(self, owner_id: str | None, parent_id: str | None) -> None:
        if (owner_id, parent_id) != (self.owner_id, self.parent_id):
            raise ApiError(403, "EPISODE_SCOPE_REQUIRED", "子任务与已授权的归属和分集不符")

    async def verify(self, owner_id: str | None, parent_id: str | None) -> None:
        self.check_target(owner_id, parent_id)
        subject = await self.read_current_subject()
        if subject.user_id != owner_id or subject.role != "user" or not subject.enabled or self.package_id not in subject.package_ids:
            raise ApiError(403, "EPISODE_OWNER_AUTH_CHANGED", "分集归属者的授权已失效")


@dataclass(frozen=True, slots=True)
class RequestContext:
    """Per-request context passed through single-source operation handlers."""

    request_id: str
    public_user_only: bool = False
    is_public_entry: bool = False
    actor_header: str | None = None
    principal: Principal | None = None
    client_ip: str | None = None
    method: str = "GET"
    auth_source: Literal["none", "bearer", "cookie"] = "none"
    path_params: Mapping[str, str] = field(default_factory=dict)
    query_params: tuple[tuple[str, str], ...] = ()
    origin: str | None = None
    host: str | None = None
    sec_fetch_site: str | None = None
    if_none_match: str | None = None
    cache_control: str | None = None
    raw_token: str | None = None
    range_header: str | None = None
    file_name_header: str | None = None
    content_type: str | None = None
    accept_header: str | None = None
    raw_body: bytes | None = None
    local_only: bool = False
    # Set by the management listener after checking its independent credential.
    episode_operator_scope: Literal["admin_safe", "admin_ops"] | None = None


_SCRYPT_VERIFIER_RE = re.compile(r"^scrypt-v1:([0-9a-f]{32}):([0-9a-f]{64})$")
_LEGACY_SCRYPT_VERIFIER_RE = re.compile(r"^legacy-scrypt:([0-9a-f]{32}):([0-9a-f]{128})$")
_LEGACY_NODE_RAW_SCRYPT_RE = re.compile(r"^([0-9a-f]{32}):([0-9a-f]{128})$")
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1


def normalize_legacy_password_hash(stored: str) -> str:
    """Normalize a legacy Node scrypt (<32hex>:<128hex>) or existing verifier into schema-checked form."""
    if not isinstance(stored, str):
        raise ValueError("password hash must be a string")
    cleaned = stored.strip().lower()
    if _SCRYPT_VERIFIER_RE.fullmatch(cleaned) or _LEGACY_SCRYPT_VERIFIER_RE.fullmatch(cleaned):
        return cleaned
    if _LEGACY_NODE_RAW_SCRYPT_RE.fullmatch(cleaned):
        return f"legacy-scrypt:{cleaned}"
    raise ValueError("unsupported legacy password hash format")


def hash_password_scrypt(password: str) -> str:
    """Hash a password with fixed-parameter scrypt matching the 0001_foundation.sql CHECK constraint."""
    if not isinstance(password, str) or not password or "\0" in password:
        raise ValueError("password must be a non-empty string without NUL")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
    return f"scrypt-v1:{salt.hex()}:{dk.hex()}"


def verify_password_scrypt(password: str, verifier: str) -> bool:
    """Constant-time verification of a password against scrypt-v1 or migrated legacy-scrypt verifiers."""
    if not isinstance(password, str) or not isinstance(verifier, str):
        return False
    match = _SCRYPT_VERIFIER_RE.fullmatch(verifier)
    if match:
        salt = bytes.fromhex(match.group(1))
        expected = bytes.fromhex(match.group(2))
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
        return hmac.compare_digest(actual, expected)
    legacy = _LEGACY_SCRYPT_VERIFIER_RE.fullmatch(verifier)
    if legacy:
        salt_ascii = legacy.group(1).encode("utf-8")
        expected = bytes.fromhex(legacy.group(2))
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt_ascii,
            n=_SCRYPT_N,
            r=_SCRYPT_R,
            p=_SCRYPT_P,
            dklen=64,
        )
        return hmac.compare_digest(actual, expected)
    return False


def new_opaque_token() -> str:
    """Generate a high-entropy URL-safe opaque session or API token."""
    return secrets.token_urlsafe(32)


def hash_token(raw_token: str) -> bytes:
    """Derive the 32-byte SHA-256 digest stored in credentials.token_hash."""
    return hashlib.sha256(raw_token.encode("utf-8")).digest()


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
        raise ApiError(409, "IDENTITY_CHANGED", "登录身份已变化，请重新加载页面")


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


class UploadQuotaLimiter:
    """Per-user sliding-window upload count and byte-volume limiter."""

    def __init__(
        self,
        *,
        window_seconds: float = 60.0,
        max_uploads: int = 30,
        max_bytes: int = 250 * 1024 * 1024,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window = window_seconds
        self._max_uploads = max_uploads
        self._max_bytes = max_bytes
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, deque[tuple[float, int]]] = {}

    def consume(self, user_id: str, size_bytes: int) -> None:
        """Reserve upload count/byte quota or raise 413/429 before writing disk blobs."""
        if size_bytes < 0:
            raise ApiError(400, "INVALID_ASSET_REQUEST", "上传大小无效")
        if size_bytes > self._max_bytes:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "单个上传文件超出最大字节限制")
        now = self._clock()
        with self._lock:
            bucket = self._entries.setdefault(user_id, deque())
            cutoff = now - self._window
            while bucket and bucket[0][0] <= cutoff:
                bucket.popleft()
            used_bytes = sum(item[1] for item in bucket)
            if len(bucket) >= self._max_uploads or used_bytes + size_bytes > self._max_bytes:
                oldest = bucket[0][0] if bucket else now
                retry_after = max(1, int(oldest + self._window - now) + 1)
                raise ApiError(
                    429,
                    "UPLOAD_QUOTA_EXCEEDED",
                    "上传次数或总字节数超出窗口配额，请稍后重试",
                    retry_after=retry_after,
                )
            bucket.append((now, size_bytes))


def canonical_json(value: Any) -> str:
    """Serialize JSON deterministically with lexicographically sorted keys and no extra whitespace."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def canonical_sha256(value: Any) -> str:
    """Compute a 64-char SHA-256 hex digest over canonical JSON."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def scene_short_hash(value: Any) -> str:
    """Compute the UI-compatible 8-char MD5 hex prefix over canonical JSON."""
    return hashlib.md5(canonical_json(value).encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
