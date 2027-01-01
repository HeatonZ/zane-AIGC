"""Single-source @operation decorator and registry driving HTTP, public allowlists, OpenAPI, and MCP."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
import inspect
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import Body, Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from backend.core.errors import ApiError, request_id_from
from backend.core.local_access import LOCAL_ONLY_BLOCKED_OP_IDS
from backend.core.security import RequestContext, validate_actor_header, validate_same_origin

AccessLevel = Literal["public", "authenticated", "admin"]
IdempotencyKind = Literal["none", "client_id", "revision_cas"]
_PATH_PARAM_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


@dataclass(frozen=True, slots=True)
class CookieDirective:
    """Transport-agnostic HTTP cookie mutation returned inside OperationResult."""

    name: str
    value: str
    max_age: int | None = None
    httponly: bool = True
    samesite: Literal["lax", "strict", "none"] = "strict"
    secure: bool = False
    path: str = "/"


@dataclass(frozen=True, slots=True)
class OperationResult:
    """Optional wrapper allowing a handler to emit exact HTTP status/headers/cookies while returning data to MCP."""

    data: Any = None
    status_code: int = 200
    headers: Mapping[str, str] | None = None
    cookies: tuple[CookieDirective, ...] = ()
    raw_body: bytes | None = None
    media_type: str | None = None


@dataclass(frozen=True, slots=True)
class OperationSpec:
    """Single canonical definition for one backend operation."""

    op_id: str
    method: str
    path: str
    access: AccessLevel
    summary: str
    response_model: type[BaseModel]
    handler: Callable[..., Awaitable[Any]]
    request_model: type[BaseModel] | None = None
    mcp_tool: str | None = None
    idempotency: IdempotencyKind = "none"
    tags: tuple[str, ...] = ()
    allow_head: bool = False
    allow_trailing_slash: bool = False
    enforce_cookie_csrf: bool = True
    accept_raw_body: bool = False
    max_body_bytes: int = 250 * 1024 * 1024
    raw_mcp_model: type[BaseModel] | None = None

    @property
    def mcp_input_model(self) -> type[BaseModel] | None:
        """Raw HTTP operations can opt in to a separate typed, JSON-only MCP input."""
        return self.raw_mcp_model or self.request_model


def _model_accepts_empty_body(model: type[BaseModel]) -> bool:
    """Return True when every field has a default and empty construction validates."""
    if not all(not field.is_required() for field in model.model_fields.values()):
        return False
    try:
        model()
    except Exception:
        return False
    return True


def path_parameter_names(path: str) -> tuple[str, ...]:
    """Extract ordered path placeholder names from a FastAPI route template."""
    return tuple(_PATH_PARAM_RE.findall(path))


async def enforce_access(op: OperationSpec, ctx: RequestContext, *, trusted_origin: str | None = None) -> None:
    """Enforce audience, role, actor consistency, and cookie CSRF before running a handler."""
    if ctx.local_only and op.op_id in LOCAL_ONLY_BLOCKED_OP_IDS:
        raise ApiError(404, "OBJECT_NOT_FOUND", "本机局域网模式不提供该接口")

    if ctx.public_user_only:
        if op.access == "admin":
            raise ApiError(404, "PUBLIC_ENDPOINT_UNAVAILABLE", "此入口不提供该功能")
        if (
            op.access != "public"
            and op.op_id != "logout_session"
            and ctx.principal is not None
            and ctx.principal.role == "admin"
        ):
            raise ApiError(403, "PUBLIC_USER_ONLY", "公共用户入口禁止使用管理员凭证")

    if op.access in ("authenticated", "admin"):
        if ctx.principal is None:
            raise ApiError(401, "AUTH_REQUIRED", "请登录或配置AI凭证")
        if not ctx.principal.enabled:
            raise ApiError(401, "ACCOUNT_DISABLED", "账号已停用")
        if op.access == "admin" and ctx.principal.role != "admin":
            raise ApiError(403, "ADMIN_REQUIRED", "需要管理员权限")

    validate_actor_header(ctx.actor_header, ctx.principal)

    if op.method in ("POST", "PUT", "PATCH", "DELETE") and op.enforce_cookie_csrf:
        if ctx.sec_fetch_site == "cross-site":
            raise ApiError(403, "INVALID_REQUEST_ORIGIN", "禁止跨站请求")
        if ctx.local_only:
            # No cookies exist in local mode, but a browser on the LAN can still
            # be tricked into cross-site POSTs to localhost. Require the Origin
            if ctx.origin is not None:
                origin_host = urlsplit(ctx.origin).netloc
                if not ctx.host or origin_host.lower() != ctx.host.lower():
                    raise ApiError(403, "INVALID_REQUEST_ORIGIN", "请求 Origin 无效")
        elif trusted_origin is not None:
            if ctx.auth_source == "cookie":
                validate_same_origin(
                    origin=ctx.origin,
                    host=ctx.host,
                    sec_fetch_site=ctx.sec_fetch_site,
                    trusted_origin=trusted_origin,
                )
            elif ctx.origin is not None and ctx.origin != trusted_origin:
                raise ApiError(403, "INVALID_REQUEST_ORIGIN", "请求 Origin 无效")
        elif ctx.origin is not None:
            # Public reverse-proxy / tunnel mode without a pinned trusted_origin:
            # still reject cross-origin browser mutations where Origin != Host.
            origin_host = urlsplit(ctx.origin).netloc
            if not ctx.host or origin_host.lower() != ctx.host.lower():
                raise ApiError(403, "INVALID_REQUEST_ORIGIN", "请求 Origin 无效")


def _apply_cookies(response: Response, cookies: tuple[CookieDirective, ...]) -> None:
    for item in cookies:
        if item.max_age == 0:
            response.delete_cookie(
                key=item.name,
                path=item.path,
                httponly=item.httponly,
                samesite=item.samesite,
                secure=item.secure,
            )
        else:
            response.set_cookie(
                key=item.name,
                value=item.value,
                max_age=item.max_age,
                httponly=item.httponly,
                samesite=item.samesite,
                secure=item.secure,
                path=item.path,
            )


def _to_http_response(op: OperationSpec, result: Any, request_id: str, *, method: str = "GET") -> Any:
    if not isinstance(result, OperationResult):
        return result
    headers = {"X-Request-ID": request_id, "Cache-Control": "no-store"}
    if result.headers:
        headers.update(result.headers)
    if result.raw_body is not None:
        mtype = result.media_type or "application/octet-stream"
        body_bytes = b"" if method == "HEAD" else result.raw_body
        if method == "HEAD" and not any(k.lower() == "content-length" for k in headers):
            headers["Content-Length"] = str(len(result.raw_body))
        resp = Response(content=body_bytes, status_code=result.status_code, headers=headers, media_type=mtype)
        _apply_cookies(resp, result.cookies)
        return resp
    if result.status_code in (204, 304) or method == "HEAD":
        resp = Response(status_code=result.status_code, headers=headers, media_type=result.media_type)
        _apply_cookies(resp, result.cookies)
        return resp
    validated = (
        result.data
        if isinstance(result.data, op.response_model)
        else op.response_model.model_validate(result.data)
    )
    resp = JSONResponse(
        content=validated.model_dump(mode="json"),
        status_code=result.status_code,
        media_type="application/json; charset=utf-8",
        headers=headers,
    )
    _apply_cookies(resp, result.cookies)
    return resp


class OperationRegistry:
    """Central registry preventing duplicate route/operation/MCP declarations."""

    def __init__(self) -> None:
        self._ops: list[OperationSpec] = []
        self._by_id: dict[str, OperationSpec] = {}
        self._by_mcp: dict[str, OperationSpec] = {}
        self._by_route: dict[tuple[str, str], OperationSpec] = {}

    @property
    def operations(self) -> tuple[OperationSpec, ...]:
        return tuple(self._ops)

    def get_by_id(self, op_id: str) -> OperationSpec | None:
        return self._by_id.get(op_id)

    def get_by_mcp(self, tool_name: str) -> OperationSpec | None:
        return self._by_mcp.get(tool_name)

    def operation(
        self,
        *,
        op_id: str,
        method: str,
        path: str,
        access: AccessLevel,
        summary: str,
        response_model: type[BaseModel],
        request_model: type[BaseModel] | None = None,
        mcp_tool: str | None = None,
        idempotency: IdempotencyKind = "none",
        tags: tuple[str, ...] = (),
        allow_head: bool = False,
        allow_trailing_slash: bool = False,
        enforce_cookie_csrf: bool = True,
        accept_raw_body: bool = False,
        max_body_bytes: int = 250 * 1024 * 1024,
        raw_mcp_model: type[BaseModel] | None = None,
    ) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
        """Register an async operation handler as the single source of HTTP + OpenAPI + MCP."""
        normalized_method = method.upper()
        if accept_raw_body and request_model is not None:
            raise ValueError(f"Operation {op_id} cannot combine accept_raw_body with request_model")
        if (accept_raw_body and mcp_tool is not None) != (raw_mcp_model is not None):
            raise ValueError(f"Operation {op_id} requires raw_mcp_model exactly for raw HTTP with MCP")
        if not path.startswith("/"):
            raise ValueError(f"Operation path must start with '/': {path}")
        if op_id in self._by_id:
            raise ValueError(f"Duplicate op_id: {op_id}")
        route_key = (normalized_method, path)
        if route_key in self._by_route:
            raise ValueError(f"Duplicate HTTP route: {normalized_method} {path}")
        if mcp_tool is not None and mcp_tool in self._by_mcp:
            raise ValueError(f"Duplicate mcp_tool: {mcp_tool}")

        def decorator(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
            if not inspect.iscoroutinefunction(fn):
                raise TypeError(f"Operation handler {op_id} must be async")
            spec = OperationSpec(
                op_id=op_id,
                method=normalized_method,
                path=path,
                access=access,
                summary=summary,
                response_model=response_model,
                handler=fn,
                request_model=request_model,
                mcp_tool=mcp_tool,
                idempotency=idempotency,
                tags=tags,
                allow_head=allow_head,
                allow_trailing_slash=allow_trailing_slash,
                enforce_cookie_csrf=enforce_cookie_csrf,
                accept_raw_body=accept_raw_body,
                max_body_bytes=max_body_bytes,
                raw_mcp_model=raw_mcp_model,
            )
            self._ops.append(spec)
            self._by_id[op_id] = spec
            self._by_route[route_key] = spec
            if mcp_tool is not None:
                self._by_mcp[mcp_tool] = spec
            return fn

        return decorator

    def public_allowed_routes(self) -> set[tuple[str, str]]:
        """Derive the fail-closed public listener allowlist directly from registered metadata."""
        allowed: set[tuple[str, str]] = set()
        for op in self._ops:
            if op.access not in ("public", "authenticated"):
                continue
            methods = [op.method, "HEAD"] if (op.allow_head and op.method == "GET") else [op.method]
            paths = [op.path, op.path + "/"] if (op.allow_trailing_slash and not op.path.endswith("/")) else [op.path]
            for m in methods:
                for p in paths:
                    allowed.add((m, p))
        return allowed

    def mcp_tool_definitions(self, *, public_user_only: bool = False) -> list[dict[str, Any]]:
        """Generate MCP tool descriptors and JSON Schemas from registered Pydantic models."""
        tools: list[dict[str, Any]] = []
        for op in self._ops:
            if op.mcp_tool is None:
                continue
            if public_user_only and op.access == "admin":
                continue
            schema = (
                op.mcp_input_model.model_json_schema()
                if op.mcp_input_model is not None
                else {"type": "object", "properties": {}, "additionalProperties": False}
            )
            path_params = path_parameter_names(op.path)
            if path_params:
                props = dict(schema.get("properties", {}))
                req = list(schema.get("required", []))
                for pname in path_params:
                    props.setdefault(pname, {"type": "string", "minLength": 1})
                    if pname not in req:
                        req.append(pname)
                schema = {**schema, "properties": props, "required": req}
            tools.append(
                {
                    "name": op.mcp_tool,
                    "description": op.summary,
                    "inputSchema": schema,
                    "annotations": {
                        "readOnlyHint": op.method in ("GET", "HEAD"),
                        "idempotentHint": op.idempotency != "none" or op.method in ("GET", "HEAD", "PUT", "DELETE"),
                    },
                }
            )
        return tools

    def mount_fastapi(
        self,
        app: FastAPI,
        resolve_context: Callable[[Request], Awaitable[RequestContext]],
        *,
        trusted_origin: str | None = None,
    ) -> None:
        """Bind all registered operations to FastAPI routes with unified access & schema validation."""
        for op in self._ops:
            self._mount_single(app, op, resolve_context, trusted_origin=trusted_origin)

    def _mount_single(
        self,
        app: FastAPI,
        op: OperationSpec,
        resolve_context: Callable[[Request], Awaitable[RequestContext]],
        *,
        trusted_origin: str | None = None,
    ) -> None:
        async def _context_dep(request: Request) -> RequestContext:
            request_id_from(request)
            if getattr(request.app.state, "public_user_only", False) and op.access == "admin":
                raise ApiError(404, "PUBLIC_ENDPOINT_UNAVAILABLE", "此入口不提供该功能")
            try:
                ctx = await resolve_context(request)
            except ApiError as err:
                # A stale/disabled session cookie must not block public auth/status/login endpoints.
                if op.access == "public" and err.status_code == 401 and "authorization" not in request.headers:
                    ctx = RequestContext(
                        request_id=request_id_from(request),
                        public_user_only=bool(getattr(request.app.state, "public_user_only", False)),
                        is_public_entry=bool(getattr(request.app.state, "is_public_entry", False)),
                        client_ip=request.client.host if request.client else None,
                        method=request.method,
                        path_params=dict(request.path_params),
                        query_params=tuple(request.query_params.multi_items()),
                        origin=request.headers.get("origin"),
                        host=request.headers.get("host"),
                        sec_fetch_site=request.headers.get("sec-fetch-site"),
                    )
                else:
                    raise
            # Ensure standalone test FastAPI apps without full middleware still get path/query/method metadata.
            if not ctx.path_params and request.path_params:
                ctx = replace(ctx, path_params=dict(request.path_params))
            if not ctx.query_params and request.query_params:
                ctx = replace(ctx, query_params=tuple(request.query_params.multi_items()))
            if ctx.method != request.method:
                ctx = replace(ctx, method=request.method)
            if (
                ctx.range_header is None
                and ctx.file_name_header is None
                and ctx.content_type is None
            ):
                ctx = replace(
                    ctx,
                    range_header=request.headers.get("range"),
                    file_name_header=request.headers.get("x-file-name"),
                    content_type=request.headers.get("content-type"),
                    accept_header=request.headers.get("accept"),
                )
            await enforce_access(op, ctx, trusted_origin=trusted_origin)
            if op.accept_raw_body:
                cl_raw = request.headers.get("content-length")
                if cl_raw is not None:
                    try:
                        if int(cl_raw) > op.max_body_bytes:
                            raise ApiError(413, "PAYLOAD_TOO_LARGE", "上传体大小超出限制")
                    except ValueError:
                        pass
                raw_bytes = await request.body()
                if len(raw_bytes) > op.max_body_bytes:
                    raise ApiError(413, "PAYLOAD_TOO_LARGE", "上传体大小超出限制")
                ctx = replace(ctx, raw_body=raw_bytes)
            return ctx

        if op.request_model is not None:
            req_model = op.request_model
            if _model_accepts_empty_body(req_model):

                async def endpoint_with_optional_body(
                    body=Body(default=None),
                    ctx: RequestContext = Depends(_context_dep),
                ):
                    result = await op.handler(ctx, req_model() if body is None else body)
                    return _to_http_response(op, result, ctx.request_id, method=ctx.method)

                endpoint_with_optional_body.__annotations__ = {
                    "body": req_model | None,
                    "ctx": RequestContext,
                    "return": Any,
                }
                endpoint = endpoint_with_optional_body
            else:

                async def endpoint_with_body(
                    body,
                    ctx: RequestContext = Depends(_context_dep),
                ):
                    result = await op.handler(ctx, body)
                    return _to_http_response(op, result, ctx.request_id, method=ctx.method)

                endpoint_with_body.__annotations__ = {
                    "body": req_model,
                    "ctx": RequestContext,
                    "return": Any,
                }
                endpoint = endpoint_with_body
        else:

            async def endpoint_no_body(
                ctx: RequestContext = Depends(_context_dep),
            ):
                result = await op.handler(ctx)
                return _to_http_response(op, result, ctx.request_id, method=ctx.method)

            endpoint_no_body.__annotations__ = {
                "ctx": RequestContext,
                "return": Any,
            }
            endpoint = endpoint_no_body

        endpoint.__name__ = f"op_{op.op_id}"
        app.add_api_route(
            op.path,
            endpoint,
            methods=[op.method],
            response_model=op.response_model,
            operation_id=op.op_id,
            summary=op.summary,
            tags=list(op.tags) if op.tags else None,
        )
        if op.allow_head and op.method == "GET":
            app.add_api_route(
                op.path,
                endpoint,
                methods=["HEAD"],
                response_model=op.response_model,
                operation_id=f"{op.op_id}_head",
                include_in_schema=False,
            )
        if op.allow_trailing_slash and not op.path.endswith("/"):
            slash_methods = [op.method, "HEAD"] if (op.allow_head and op.method == "GET") else [op.method]
            app.add_api_route(
                op.path + "/",
                endpoint,
                methods=slash_methods,
                response_model=op.response_model,
                operation_id=f"{op.op_id}_slash",
                include_in_schema=False,
            )
