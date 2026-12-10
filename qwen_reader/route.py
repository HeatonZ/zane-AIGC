"""Read-only Qwen settings WSGI slice. No database driver, token store, or worker."""
from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from http import HTTPStatus
from uuid import uuid4

PATH = "/api/v1/settings/qwen-tts"
DOCUMENT_KEY = ("@zane-system", "settings", "qwen-tts")
DEFAULTS = {
    "revision": 0, "enabled": False, "pythonPath": "", "runnerPath": "", "modelPath": "",
    "device": "cuda:0", "timeoutSeconds": 600,
}
DERIVED = ("id", "format", "configured", "nextAction")
PATH_FIELDS = ("pythonPath", "runnerPath", "modelPath")
DocumentReader = Callable[[str, str, str], Mapping | None]


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


def integer(value, low, high):
    # z.int() accepts safe integral JSON numbers; Python bool is not a JSON number.
    return type(value) in (int, float) and low <= value <= high and int(value) == value


def string_length(value, low, high):
    # JS String.length counts UTF-16 code units, including paired surrogates.
    return isinstance(value, str) and low <= len(value.encode("utf-16-le", "surrogatepass")) // 2 <= high


def read_settings(read_document: DocumentReader) -> dict:
    saved = read_document(*DOCUMENT_KEY)
    value = {**DEFAULTS, **({} if saved is None else saved)}
    if (set(value) - set(DEFAULTS) - set(DERIVED)
            or not integer(value["revision"], 0, 2**53 - 1)
            or type(value["enabled"]) is not bool
            or not all(string_length(value[key], 0, 1024) for key in PATH_FIELDS)
            or not string_length(value["device"], 1, 64)
            or not integer(value["timeoutSeconds"], 1, 3600)):
        raise ValueError("invalid saved Qwen settings")
    # Strict read projection uses schema order, never a sorted JSONB payload's order.
    data = {key: value[key] for key in DEFAULTS}
    data["revision"] = int(data["revision"])
    data["timeoutSeconds"] = int(data["timeoutSeconds"])
    return {**data, "id": DOCUMENT_KEY[2], "format": "zane-studio.qwen-tts/v1",
            "configured": all(value[key] for key in PATH_FIELDS), "nextAction": "check_qwen_tts"}


def json_bytes(document):
    return json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(
        "utf-8", "backslashreplace")


def weak_etag(data):
    # Express' default weak entity tag is size in hex + truncated base64 SHA1.
    digest = base64.b64encode(hashlib.sha1(data, usedforsecurity=False).digest()).decode()[:27]
    return f'W/"{len(data):x}-{digest}"'


def has_query(raw_query):
    return any(field for field in raw_query.split("&"))


def not_modified(environ, tag):
    # Same weak comparison for GET/HEAD as Express fresh, including its no-cache override.
    cache = environ.get("HTTP_CACHE_CONTROL", "")
    if any(item.strip() == "no-cache" for item in cache.split(",")):
        return False
    incoming = environ.get("HTTP_IF_NONE_MATCH", "")
    return incoming == "*" or any(t.strip().removeprefix("W/") == tag[2:] for t in incoming.split(","))


def create_app(read_document: DocumentReader, authorize_admin: Callable[[dict], bool] | None = None, *, public_entry=False):
    """A trusted host callback must explicitly grant (True). No HTTP header grants a role here."""
    @contextmanager
    def allowed(env):
        if authorize_admin is None or authorize_admin(env) is not True:
            raise ApiError(403, "ADMIN_REQUIRED", "需要管理员权限")
        yield read_document
    return _scoped_read_app(allowed, public_entry=public_entry)


def _scoped_read_app(authorized_reader, *, public_entry=False):
    """Shared HTTP contract; the trusted context may hold an identity lock through the document read."""
    def application(env, start_response):
        request_id = str(uuid4())
        method = env["REQUEST_METHOD"]
        headers = [("X-Request-ID", request_id), ("Cache-Control", "no-store")]
        try:
            if env.get("PATH_INFO") not in (PATH, PATH + "/"):
                raise ApiError(404, "PILOT_ROUTE_UNAVAILABLE", "此试点不提供该功能")
            if public_entry:
                raise ApiError(404, "PUBLIC_ENDPOINT_UNAVAILABLE", "此入口不提供该功能")
            if method not in ("GET", "HEAD"):
                headers.append(("Allow", "GET, HEAD"))
                raise ApiError(405, "PILOT_METHOD_UNAVAILABLE", "此试点仅提供只读请求")
            with authorized_reader(env) as read_document:
                if has_query(env.get("QUERY_STRING", "")):
                    raise ApiError(400, "QWEN_TTS_INVALID_SETTINGS", "Qwen3-TTS 设置不接受查询参数")
                body = read_settings(read_document)
            status = 200
        except ApiError as exc:
            status = exc.status
            body = {"error": str(exc), "code": exc.code, "requestId": request_id}
        except Exception:
            status = 500
            body = {"error": "服务暂时无法处理请求，请联系管理员并提供请求ID",
                    "code": "INTERNAL_ERROR", "requestId": request_id}
        payload = json_bytes(body)
        tag = weak_etag(payload)
        headers.append(("ETag", tag))
        if status == 200 and not_modified(env, tag):
            start_response("304 Not Modified", headers)
            # An unsized iterable suppresses wsgiref's automatic Content-Length: 0 on 304.
            return iter((b"",))
        if status == 200 and method == "GET":
            headers.append(("Vary", "Accept-Encoding"))
        headers += [("Content-Type", "application/json; charset=utf-8"), ("Content-Length", str(len(payload)))]
        start_response(f"{status} {HTTPStatus(status).phrase}", headers)
        return [] if method == "HEAD" else [payload]
    return application
