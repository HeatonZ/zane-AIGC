"""FastAPI ASGI application factory assembling core middleware, contracts, domains, MCP, and static proxy."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from backend.contracts.mcp import create_mcp_router
from backend.contracts.openapi import export_openapi
from backend.contracts.registry import OperationRegistry
from backend.core.config import BackendSettings
from backend.core.db import Database
from backend.core.errors import ApiError, install_error_handlers, request_id_from
from backend.core.security import Principal, RequestContext
from backend.domains.ops.routes import register_ops_routes

AuthResolver = Callable[[Request], Awaitable[Principal | None]]
StaticProxyFn = Callable[[str, str], Awaitable["ProxiedAsset | None"]]


@dataclass(frozen=True, slots=True)
class ProxiedAsset:
    """Sanitized static asset returned by the isolated Bun frontend process."""

    status_code: int
    body: bytes
    headers: dict[str, str]


_ALLOWED_STATIC_HEADERS = frozenset(
    {
        "content-type",
        "content-length",
        "cache-control",
        "etag",
        "x-content-type-options",
        "content-security-policy",
        "x-dns-prefetch-control",
    }
)


async def _default_auth_resolver(_request: Request) -> Principal | None:
    return None


def create_app(
    settings: BackendSettings,
    *,
    db: Database | None = None,
    auth_resolver: AuthResolver | None = None,
    public_user_only: bool = False,
    frontend_ready: bool = False,
    static_proxy: StaticProxyFn | None = None,
) -> FastAPI:
    """Assemble an ASGI FastAPI instance for either the admin or public user listener."""
    resolver = auth_resolver or _default_auth_resolver
    registry = OperationRegistry()
    register_ops_routes(registry, settings, db=db, frontend_ready=frontend_ready)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if db is not None:
            await db.open()
        try:
            yield
        finally:
            if db is not None:
                await db.close()

    app = FastAPI(
        title="Zane AIGC Studio Backend",
        version=settings.release_id,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.registry = registry
    app.state.public_user_only = public_user_only

    install_error_handlers(app, redact_errors=settings.is_production or public_user_only)

    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        rid = str(uuid.uuid4())
        request.state.request_id = rid
        response = await call_next(request)
        if "x-request-id" not in response.headers:
            response.headers["X-Request-ID"] = rid
        if request.url.path.startswith(("/api/", "/mcp")) and "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        return response

    async def resolve_context(request: Request) -> RequestContext:
        rid = request_id_from(request)
        principal = await resolver(request)
        actor = request.headers.get("x-zane-actor")
        client_ip = request.client.host if request.client else None
        return RequestContext(
            request_id=rid,
            public_user_only=public_user_only,
            actor_header=actor,
            principal=principal,
            client_ip=client_ip,
        )

    registry.mount_fastapi(app, resolve_context)
    app.include_router(create_mcp_router(registry, resolve_context, release_id=settings.release_id))

    @app.get("/api/v1/openapi.json", include_in_schema=False)
    async def get_openapi_schema(request: Request) -> JSONResponse:
        rid = request_id_from(request)
        if public_user_only:
            principal = await resolver(request)
            if principal is not None and principal.role == "admin":
                raise ApiError(403, "PUBLIC_USER_ONLY", "公共用户入口禁止使用管理员凭证")
        audience = "user-only" if public_user_only else "admin"
        doc = export_openapi(app, registry, audience=audience)
        return JSONResponse(content=doc, headers={"X-Request-ID": rid, "Cache-Control": "no-store"})

    if public_user_only:

        @app.api_route("/api", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"], include_in_schema=False)
        @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"], include_in_schema=False)
        async def public_api_fallback(_request: Request, rest: str = "") -> Response:
            suffix = f"/{rest}" if rest else ""
            raise ApiError(404, "PUBLIC_ENDPOINT_UNAVAILABLE", f"公共入口不提供 /api{suffix}")

    if static_proxy is not None:

        @app.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
        async def proxy_static_frontend(request: Request, full_path: str) -> Response:
            path = "/" + full_path if full_path else "/"
            if path == "/api" or path.startswith("/api/") or path == "/mcp" or path.startswith("/mcp/"):
                code = "PUBLIC_ENDPOINT_UNAVAILABLE" if public_user_only else "OBJECT_NOT_FOUND"
                raise ApiError(404, code, "请求的接口不存在")
            # Never forward Cookie, Authorization, or proxy headers to Bun.
            asset = await static_proxy(request.method, path)
            if asset is None:
                return Response(status_code=404, headers={"Cache-Control": "no-store"})
            safe_headers = {
                k: v for k, v in asset.headers.items() if k.lower() in _ALLOWED_STATIC_HEADERS
            }
            return Response(
                content=b"" if request.method == "HEAD" else asset.body,
                status_code=asset.status_code,
                headers=safe_headers,
            )

    return app
