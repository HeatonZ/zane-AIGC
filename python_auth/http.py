"""Four private browser endpoints; import/construct only. No socket, proxy or database defaults."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from http import HTTPStatus
from urllib.parse import urlsplit
from uuid import uuid4

from .authority import AuthError, AuthEvidence, unauthorized


COOKIE = "zane_private_session"
STATUS, LOGIN = "/api/auth/status", "/api/auth/login"
SELF, LOGOUT = "/api/v1/self/account", "/api/v1/self/logout"
_ROUTES = {STATUS: "GET", LOGIN: "POST", SELF: "GET", LOGOUT: "POST"}


@dataclass(frozen=True, slots=True)
class IngressPolicy:
    """Trusted host's canonical external origin. Never reconstructed from forwarded headers."""
    origin: str
    def __post_init__(self):
        value = urlsplit(self.origin)
        if (value.scheme not in ("https", "http") or not value.hostname or value.username is not None
                or value.password is not None or value.path or value.query or value.fragment
                or value.netloc != value.netloc.lower() or self.origin != value.scheme + "://" + value.netloc
                or any(c.isspace() or ord(c) < 33 for c in self.origin)):
            raise ValueError("canonical private origin required")
        # Explicit cleartext is only available on a numeric loopback during isolated tests.
        if value.scheme == "http" and not ipaddress.ip_address(value.hostname).is_loopback:
            raise ValueError("private HTTP must be loopback")
        if value.port == 0:
            raise ValueError("concrete port required")


class LoginLimiter:
    """Bounded single-host operational counters, never identity storage."""
    policy = {"windowSeconds": 900, "accountAttempts": 8, "sourceAttempts": 30, "maxConcurrent": 4,
              "persistence": "process-local", "counted": "all_attempts", "source": "verified_request_ip"}

    def __init__(self, clock=time.monotonic):
        self._clock, self._buckets, self._active, self._pruned = clock, {}, 0, None
        self._lock = threading.Lock()

    @contextmanager
    def attempt(self, username, peer):
        try:
            addr = ipaddress.ip_address(peer)
            peer = str(getattr(addr, "ipv4_mapped", None) or addr)
        except ValueError:
            peer = "unknown"
        keys = [(b"account", username.lower(), 8), (b"source", peer, 30)]
        keys = [(ns + hashlib.sha256(value.encode()).digest(), limit) for ns, value, limit in keys]
        with self._lock:
            now = self._clock()
            if self._pruned is None or now - self._pruned >= 60:
                self._buckets = {k: v for k, v in self._buckets.items() if v[1] > now}
                self._pruned = now
            def limited(delay):
                raise AuthError(429, "LOGIN_RATE_LIMITED", "登录尝试过于频繁，请稍后重试", max(1, math.ceil(delay)))
            for key, limit in keys:
                count, end = self._buckets.get(key, (0, 0))
                if end > now and count >= limit:
                    limited(end - now)
            if self._active >= 4:
                limited(1)
            if len(self._buckets) + sum(k not in self._buckets for k, _ in keys) > 10000:
                limited(900)
            for key, _ in keys:
                count, end = self._buckets.get(key, (0, 0))
                self._buckets[key] = (count + 1, end) if end > now else (1, now + 900)
            self._active += 1
        try:
            yield
        finally:
            with self._lock:
                self._active -= 1


def request_evidence(env):
    """Select only actual credentials; an explicitly invalid Authorization never falls back."""
    auth = env.get("HTTP_AUTHORIZATION")
    if auth is not None:
        if not isinstance(auth, str) or not auth.startswith("Bearer "):
            raise unauthorized()
        token = auth[7:]
    else:
        raw = env.get("HTTP_COOKIE", "")
        if not isinstance(raw, str) or len(raw) > 8192:
            raise unauthorized()
        values = [part.strip()[len(COOKIE)+1:] for part in raw.split(";") if part.strip().startswith(COOKIE+"=")]
        if len(values) != 1:
            raise unauthorized()
        token = values[0]
    return AuthEvidence.from_token(token, env.get("HTTP_X_ZANE_ACTOR"))


def _input(env):
    def invalid():
        return AuthError(400, "INVALID_ACCESS_REQUEST", "请求参数无效")
    length = env.get("CONTENT_LENGTH", "")
    if not isinstance(length, str) or not re.fullmatch(r"[0-9]{1,5}", length):
        raise invalid()
    if int(length) > 4096:
        raise AuthError(413, "REQUEST_TOO_LARGE", "请求体过大")
    if (env.get("HTTP_TRANSFER_ENCODING") or
            env.get("CONTENT_TYPE", "").split(";", 1)[0].strip().lower() != "application/json"):
        raise invalid()
    data = env["wsgi.input"].read(int(length))
    def unique(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise invalid()
        return fields
    try:
        if len(data) != int(length):
            raise invalid()
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
        if (not isinstance(obj, dict) or set(obj) != {"username", "password"} or
                not all(isinstance(v, str) for v in obj.values()) or
                not 1 <= len(obj["username"].encode("utf-16-le")) // 2 <= 64 or
                not 1 <= len(obj["password"].encode("utf-16-le")) // 2 <= 256):
            raise invalid()
        return obj["username"], obj["password"]
    except (ValueError, UnicodeError, RecursionError):
        raise invalid() from None


def create_private_auth_app(authority, ingress_policy: IngressPolicy):
    """Unregistered WSGI callable: only a trusted private mount may call this factory."""
    if not isinstance(ingress_policy, IngressPolicy):
        raise ValueError("explicit private ingress policy required")
    origin = ingress_policy.origin
    host = urlsplit(origin).netloc
    secure = "; Secure" if origin.startswith("https://") else ""
    cookie_options = "; Path=/; HttpOnly; SameSite=Strict" + secure
    limiter = LoginLimiter()

    def application(env, start_response):
        headers = [("Cache-Control", "no-store"), ("X-Request-ID", str(uuid4()))]
        path = env.get("PATH_INFO", "")
        method = env.get("REQUEST_METHOD", "")
        try:
            if path not in _ROUTES:
                raise AuthError(404, "PRIVATE_AUTH_ROUTE_UNAVAILABLE", "此入口不提供该功能")
            if env.get("HTTP_HOST", "").lower() != host:
                raise AuthError(403, "INVALID_REQUEST_ORIGIN", "请求来源无效")
            if method != _ROUTES[path]:
                headers.append(("Allow", _ROUTES[path]))
                raise AuthError(405, "PRIVATE_AUTH_METHOD_UNAVAILABLE", "此入口不提供该方法")
            client_origin = env.get("HTTP_ORIGIN")
            if ((client_origin is not None and client_origin != origin) or
                    (method == "POST" and client_origin != origin and
                     not (path == LOGOUT and env.get("HTTP_AUTHORIZATION", "").startswith("Bearer ")))
                    or env.get("HTTP_SEC_FETCH_SITE") == "cross-site"):
                raise AuthError(403, "INVALID_REQUEST_ORIGIN", "请求来源无效")
            if path == STATUS:
                ready = authority.initialized()
                body = {"initialized": ready, "entryMode": "full", "setupAllowed": False, "signupAvailable": False,
                        "cdkLogin": False, "nextAction": "login" if ready else "contact_admin",
                        "security": {"entryMode": "full", "setupAvailable": False, "administratorCredentials": "allowed",
                                     "loginRateLimit": limiter.policy}}
            elif path == LOGIN:
                username, password = _input(env)
                with limiter.attempt(username, env.get("REMOTE_ADDR", "")):
                    user, token = authority.login(username, password)
                headers.append(("Set-Cookie", COOKIE+"="+token+cookie_options+"; Max-Age=86400"))
                body = {"user": user}
            elif path == SELF:
                user = authority.account(request_evidence(env))
                body = {"user": user, "nextAction": "list_users" if user["role"] == "admin" else "list_available_scenes"}
            else:
                authority.logout(request_evidence(env))
                headers.append(("Set-Cookie", COOKIE+"="+cookie_options+"; Max-Age=0"))
                body = {"loggedOut": True}
            status = 200
        except AuthError as exc:
            status = exc.status
            body = {"error": str(exc), "code": exc.code, "requestId": headers[1][1]}
            if exc.retry_after is not None:
                headers.append(("Retry-After", str(exc.retry_after)))
                body["details"] = {"retryAfterSeconds": exc.retry_after}
        except Exception:
            status = 503
            body = {"error": "身份服务暂时不可用", "code": "PRIVATE_AUTH_UNAVAILABLE", "requestId": headers[1][1]}
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers.extend((("Content-Type", "application/json; charset=utf-8"), ("Content-Length", str(len(data)))))
        start_response(f"{status} {HTTPStatus(status).phrase}", headers)
        return [data]
    return application
