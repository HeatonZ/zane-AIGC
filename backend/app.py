"""FastAPI ASGI application factory assembling core middleware, contracts, domains, MCP, and static proxy."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal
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

if TYPE_CHECKING:
    from backend.domains.assets.service import AssetService
    from backend.domains.auth.service import AuthService
    from backend.domains.credits.service import CreditService
    from backend.domains.packages.service import CodePackageService
    from backend.domains.runs.service import RunService
    from backend.domains.scenes.service import SceneService
    from backend.domains.settings.service import QwenTtsSettingsService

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
    auth_service: AuthService | None = None,
    credit_service: CreditService | None = None,
    settings_service: QwenTtsSettingsService | None = None,
    scene_service: SceneService | None = None,
    asset_service: AssetService | None = None,
    run_service: RunService | None = None,
    run_executor: Any | None = None,
    package_service: CodePackageService | None = None,
    trusted_origin: str | None = None,
    secure_cookies: bool = False,
    public_user_only: bool = False,
    frontend_ready: bool = False,
    static_proxy: StaticProxyFn | None = None,
) -> FastAPI:
    """Assemble an ASGI FastAPI instance for either the admin or public user listener."""
    if auth_service is not None and credit_service is not None:
        auth_service.bind_credits(credit_service)
        credit_service.bind_identity(auth_service)

    registry = OperationRegistry()
    register_ops_routes(registry, settings, db=db, frontend_ready=frontend_ready)
    if auth_service is not None:
        from backend.domains.auth.routes import register_auth_routes

        register_auth_routes(registry, auth_service, secure_cookies=secure_cookies)
    if credit_service is not None:
        from backend.domains.credits.routes import register_credit_routes

        register_credit_routes(registry, credit_service)
    if settings_service is not None:
        from backend.domains.settings.routes import register_settings_routes

        register_settings_routes(registry, settings_service)
    if scene_service is not None:
        from backend.domains.scenes.routes import register_scene_routes

        register_scene_routes(registry, scene_service)
    if asset_service is not None:
        from backend.domains.assets.routes import register_asset_routes

        register_asset_routes(registry, asset_service)
    if run_service is not None:
        from backend.domains.runs.routes import register_run_routes

        register_run_routes(registry, run_service)
    if package_service is not None:
        from backend.domains.packages.routes import register_package_routes

        register_package_routes(registry, package_service)

    stop_event = asyncio.Event()

    async def _worker_loop() -> None:
        assert run_service is not None and run_executor is not None
        while not stop_event.is_set():
            try:
                claim_token = uuid.uuid4()
                claimed = await run_service._store.claim_next("default", claim_token, 30)
                if claimed is not None:
                    await run_executor.execute_claimed(claimed)
                    if stop_event.is_set():
                        break
                    continue
                await run_service._store.recover_expired("default", limit=32)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(0.05)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if db is not None:
            await db.open()
        worker_task: asyncio.Task[None] | None = None
        if run_executor is not None and run_service is not None:
            worker_task = asyncio.create_task(_worker_loop())
        try:
            yield
        finally:
            stop_event.set()
            if worker_task is not None:
                worker_task.cancel()
                with suppress(asyncio.CancelledError):
                    await worker_task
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

    custom_resolver = auth_resolver or (_default_auth_resolver if auth_service is None else None)

    async def resolve_context(request: Request) -> RequestContext:
        rid = request_id_from(request)
        raw_token: str | None = None
        auth_source: Literal["none", "bearer", "cookie"] = "none"
        if custom_resolver is not None:
            principal = await custom_resolver(request)
            if principal is not None:
                if "authorization" in request.headers:
                    auth_source = "bearer"
                elif request.cookies:
                    auth_source = "cookie"
        else:
            assert auth_service is not None
            principal, auth_source, raw_token = await auth_service.resolve_request_credentials(request)

        return RequestContext(
            request_id=rid,
            public_user_only=public_user_only,
            actor_header=request.headers.get("x-zane-actor"),
            principal=principal,
            client_ip=request.client.host if request.client else None,
            method=request.method,
            auth_source=auth_source,
            path_params=dict(request.path_params),
            query_params=tuple(request.query_params.multi_items()),
            origin=request.headers.get("origin"),
            host=request.headers.get("host"),
            sec_fetch_site=request.headers.get("sec-fetch-site"),
            if_none_match=request.headers.get("if-none-match"),
            cache_control=request.headers.get("cache-control"),
            raw_token=raw_token,
            range_header=request.headers.get("range"),
            file_name_header=request.headers.get("x-file-name"),
            content_type=request.headers.get("content-type"),
        )

    registry.mount_fastapi(app, resolve_context, trusted_origin=trusted_origin)
    if run_service is not None:
        from backend.domains.runs.routes import mount_run_sse_routes

        mount_run_sse_routes(app, run_service, resolve_context, trusted_origin=trusted_origin)
    app.include_router(
        create_mcp_router(
            registry,
            resolve_context,
            release_id=settings.release_id,
            trusted_origin=trusted_origin,
        )
    )

    @app.get("/api/v1/openapi.json", include_in_schema=False)
    async def get_openapi_schema(request: Request) -> JSONResponse:
        rid = request_id_from(request)
        if public_user_only:
            if custom_resolver is not None:
                principal = await custom_resolver(request)
            else:
                assert auth_service is not None
                principal, _, _ = await auth_service.resolve_request_credentials(request)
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
