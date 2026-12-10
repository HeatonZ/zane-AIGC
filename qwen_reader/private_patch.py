"""Narrow WSGI transport only. A trusted host must bind authorization and a write to ONE request."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import partial
from http import HTTPStatus
from ipaddress import ip_address
from urllib.parse import urlsplit
from uuid import uuid4

from .patch_contract import cookie_origin_allowed, prepare_update, project_confirmed, read_json
from .postgres import read_on_cursor
from .route import ApiError, PATH, _scoped_read_app, has_query, json_bytes, weak_etag
from .write_repository import TrustedWrite, ValidatedSettings, make_writer


@dataclass(frozen=True, slots=True)
class BoundWrite:
    """Only a host which has already verified the original credential may supply this capability."""
    commit: Callable[[ValidatedSettings], dict]


@dataclass(frozen=True, slots=True)
class _Credential:
    """A has parsed the original credential without I/O, but has not yet verified its authority."""
    bearer: bool
    authorize: Callable[[], BoundWrite]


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


def _create_patch_transport(select: Callable[[dict], _Credential], *, trusted_origin: str, public_entry=False):
    """Mount ONLY on private PATCH+PATH. This module doesn't start a listener or provide identity."""
    if not callable(select) or not _private_origin(trusted_origin):
        raise ValueError("private PATCH requires a trusted authorizer and an explicit numeric-loopback origin with port")
    trusted_host = urlsplit(trusted_origin).netloc.lower()
    def wsgi(env, start_response):
        rid = str(uuid4())
        try:
            if env.get("REQUEST_METHOD") != "PATCH" or env.get("PATH_INFO") not in (PATH, PATH + "/"):
                raise ApiError(404, "PILOT_ROUTE_UNAVAILABLE", "此试点不提供该功能")
            if public_entry:
                raise ApiError(404, "PUBLIC_ENDPOINT_UNAVAILABLE", "此入口不提供该功能")
            origin = env.get("HTTP_ORIGIN")
            if (env.get("HTTP_HOST", "").lower() != trusted_host or env.get("HTTP_SEC_FETCH_SITE") == "cross-site"
                    or (origin is not None and origin != trusted_origin)):
                raise ApiError(403, "INVALID_REQUEST_ORIGIN", "请求来源无效")
            source = select(env)  # Actual A parser chooses Bearer or private Cookie; zero DB and no body read.
            if not isinstance(source, _Credential) or type(source.bearer) is not bool or not callable(source.authorize):
                raise ApiError(503, "QWEN_TTS_AUTH_UNAVAILABLE", "无法核验当前管理员权限")
            if not source.bearer and not cookie_origin_allowed(env, trusted_origin):
                raise ApiError(403, "INVALID_REQUEST_ORIGIN", "请求来源无效")
            bound = source.authorize()
            if not isinstance(bound, BoundWrite) or not callable(bound.commit):
                raise ApiError(503, "QWEN_TTS_AUTH_UNAVAILABLE", "无法核验当前管理员权限")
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

def _private_authority(connect, origin):
    """Prepare real private authority; construction is side-effect free, and cannot grant a role."""
    if not callable(connect) or not _private_origin(origin):
        raise ValueError("explicit connection factory and private numeric-loopback origin required")
    try:
        from python_auth import AuthError, request_evidence, require_admin_in_tx
        from python_auth.authority import Principal
    except ImportError:
        raise RuntimeError("private settings require the PostgreSQL identity authority") from None

    safe_auth = {(401, "AUTH_REQUIRED"): "请登录或配置有效的私有凭证",
                 (401, "ACCOUNT_DISABLED"): "账户已停用或会话已失效",
                 (403, "ADMIN_REQUIRED"): "需要管理员权限",
                 (409, "IDENTITY_CHANGED"): "登录身份已变化，请重新加载页面"}

    def auth_call(fn, *args):
        try:
            return fn(*args)
        except AuthError as exc:
            key = (exc.status, exc.code)
            if key in safe_auth:
                raise ApiError(*key, safe_auth[key]) from None
        except Exception:
            pass
        raise ApiError(503, "QWEN_TTS_AUTH_UNAVAILABLE", "无法核验当前管理员权限") from None

    def pin(cur, evidence):
        subject = auth_call(require_admin_in_tx, cur, evidence)
        if type(subject) is not Principal or not subject.id or subject.role != "admin":
            raise ApiError(503, "QWEN_TTS_AUTH_UNAVAILABLE", "无法核验当前管理员权限")
        if evidence.expected_actor is not None and subject.id != evidence.expected_actor:
            raise ApiError(409, "IDENTITY_CHANGED", "登录身份已变化，请重新加载页面")
        return subject

    def select(env):
        evidence = auth_call(request_evidence, env)
        # Only after A accepts the raw credential. Blank/malformed Authorization never falls back.
        return evidence, env.get("HTTP_AUTHORIZATION") is not None

    @contextmanager
    def request_transaction(evidence):
        conn = connect()
        try:
            if conn.info.transaction_status.name != "IDLE":
                raise RuntimeError("fresh private authority connection required")
            with conn.transaction(), conn.cursor() as cur:
                cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                subject = pin(cur, evidence)
                yield cur, subject, replace(evidence, expected_actor=subject.id)
        finally:
            conn.close()
    return select, request_transaction, pin


def create_private_patch(connect, *, trusted_origin: str):
    """Unmounted private PATCH using fixed settings CRUD + auth pin_admin, never a general auth role."""
    source, transaction, pin = _private_authority(connect, trusted_origin)
    writer = make_writer(connect)
    def select(env):
        evidence, bearer = source(env)
        def authorize():
            with transaction(evidence) as (_, subject, bound):
                pass  # Release admission locks BEFORE trying to acquire the Qwen key/row.
            def commit(value):
                return writer(TrustedWrite(lambda: subject.role == "admin", lambda: value,
                                           lambda cur: pin(cur, bound) == subject))
            return BoundWrite(commit)
        return _Credential(bearer, authorize)
    return _create_patch_transport(select, trusted_origin=trusted_origin)


def create_private_read(connect, *, trusted_origin: str):
    """Unmounted GET/HEAD. Role gets settings SELECT + only pin_admin in the identity schema.

    PostgreSQL READ ONLY cannot take identity share locks; use READ COMMITTED but grant the
    role NO document writes, identity table access or other identity procedures.
    """
    source, transaction, _ = _private_authority(connect, trusted_origin)
    host = urlsplit(trusted_origin).netloc.lower()
    @contextmanager
    def authorized_reader(env):
        if (env.get("HTTP_HOST", "").lower() != host or env.get("HTTP_SEC_FETCH_SITE") == "cross-site"
                or env.get("HTTP_ORIGIN") not in (None, trusted_origin)):
            raise ApiError(403, "INVALID_REQUEST_ORIGIN", "请求来源无效")
        evidence, _bearer = source(env)
        with transaction(evidence) as (cur, _, _evidence):
            yield partial(read_on_cursor, cur)  # pin and SELECT share this cursor until the read returns
    return _scoped_read_app(authorized_reader)
