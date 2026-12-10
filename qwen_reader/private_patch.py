"""Narrow WSGI transport only. A trusted host must bind authorization and a write to ONE request."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from ipaddress import ip_address
from urllib.parse import urlsplit
from uuid import uuid4

from .patch_contract import cookie_origin_allowed, prepare_update, project_confirmed, read_json
from .route import ApiError, PATH, has_query, json_bytes, weak_etag
from .write_repository import ValidatedSettings


@dataclass(frozen=True, slots=True)
class BoundWrite:
    """Only a host which has already verified the original credential may supply this capability."""
    commit: Callable[[ValidatedSettings], dict]


def _private_origin(origin):
    """Only this source pilot's explicitly pinned numeric-loopback origin, never a client Host."""
    if not isinstance(origin, str) or any(ord(c) < 33 or ord(c) == 127 for c in origin):
        return False
    try:
        parts = urlsplit(origin)
        return (parts.scheme in ("http", "https") and parts.username is parts.password is None
                and ip_address(parts.hostname).is_loopback and parts.port is not None and parts.port > 0
                and origin == f"{parts.scheme}://{parts.netloc}")
    except (TypeError, ValueError):
        return False


def _create_patch_transport(begin: Callable[[dict], BoundWrite], *, trusted_origin: str, public_entry=False):
    """Mount ONLY on private PATCH+PATH. This module doesn't start a listener or provide identity."""
    if not callable(begin) or not _private_origin(trusted_origin):
        raise ValueError("private PATCH requires a trusted authorizer and an explicit numeric-loopback origin with port")
    trusted_host = urlsplit(trusted_origin).netloc.lower()
    def wsgi(env, start_response):
        rid = str(uuid4())
        try:
            if env.get("REQUEST_METHOD") != "PATCH" or env.get("PATH_INFO") not in (PATH, PATH + "/"):
                raise ApiError(404, "PILOT_ROUTE_UNAVAILABLE", "此试点不提供该功能")
            if public_entry:
                raise ApiError(404, "PUBLIC_ENDPOINT_UNAVAILABLE", "此入口不提供该功能")
            if env.get("HTTP_HOST", "").lower() != trusted_host:
                raise ApiError(403, "INVALID_REQUEST_ORIGIN", "请求来源无效")
            bound = begin(env)
            if not isinstance(bound, BoundWrite) or not callable(bound.commit):
                raise ApiError(503, "QWEN_TTS_AUTH_UNAVAILABLE", "无法核验当前管理员权限")
            # A private cookie is not a bearer token. Origin is pinned by the listener host, not supplied by Host.
            sent_origin = env.get("HTTP_ORIGIN")
            if (env.get("HTTP_SEC_FETCH_SITE") == "cross-site"
                    or (sent_origin is not None and sent_origin != trusted_origin)
                    or ("HTTP_AUTHORIZATION" not in env and not cookie_origin_allowed(env, trusted_origin))):
                raise ApiError(403, "INVALID_REQUEST_ORIGIN", "请求来源无效")
            if has_query(env.get("QUERY_STRING", "")):
                raise ApiError(400, "QWEN_TTS_INVALID_SETTINGS", "Qwen3-TTS 设置不接受查询参数")
            value = prepare_update(read_json(env))
            try:
                body = project_confirmed(bound.commit(value), value.revision)
            except ApiError:
                raise
            except Exception:
                # A lost acknowledgement is not permission to repeat a write.
                raise ApiError(503, "QWEN_TTS_WRITE_UNCONFIRMED", "保存结果未确认，请先重新读取设置并核对，不要自动重试") from None
            status = 200
        except ApiError as exc:
            status, body = exc.status, {"error": str(exc), "code": exc.code, "requestId": rid}
        except Exception:
            status, body = 503, {"error": "无法核验当前管理员权限", "code": "QWEN_TTS_AUTH_UNAVAILABLE", "requestId": rid}
        raw = json_bytes(body)
        headers = [("X-Request-ID", rid), ("Cache-Control", "no-store"), ("ETag", weak_etag(raw)),
                   ("Content-Type", "application/json; charset=utf-8"), ("Content-Length", str(len(raw)))]
        if status == 200:
            headers.append(("Vary", "Accept-Encoding"))
        start_response(f"{status} {HTTPStatus(status).phrase}", headers)
        return [raw]
    return wsgi
