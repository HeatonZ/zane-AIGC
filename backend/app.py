"""FastAPI ASGI application factory assembling core middleware, contracts, domains, MCP, and static proxy."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
import json
import os
import time
from typing import TYPE_CHECKING, Any, Literal
import uuid
import zlib

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from backend.contracts.openapi import export_openapi
from backend.contracts.package_mcp import create_package_mcp_router
from backend.contracts.registry import OperationRegistry
from backend.core.config import BackendSettings, is_loopback_host
from backend.core.db import Database
from backend.core.errors import ApiError, install_error_handlers, request_id_from
from backend.core.local_access import is_allowed_ingress_ip, local_owner_principal
from backend.core.logging import bind_context, configure_logging, get_runtime, log
from backend.core.security import Principal, RequestContext
from backend.domains.ops.routes import register_ops_routes
from backend.domains.packages.extensions import get_default_extension_registry
from backend.domains.packages.extensions.contract import AdminMcpContribution

if TYPE_CHECKING:
    from backend.domains.assets.service import AssetService
    from backend.domains.auth.service import AuthService
    from backend.domains.credits.service import CreditService
    from backend.domains.packages.service import CodePackageService
    from backend.domains.runs.service import RunService
    from backend.domains.scenes.service import SceneService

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


def _resolve_extension_scope(
    contributions: Iterable[AdminMcpContribution],
    path: str,
    headers: Any,
    loopback_ok: bool,
) -> str | None:
    """Resolve an extension admin scope from contract path/header declarations."""
    if not loopback_ok:
        return None
    for c in contributions:
        if path == c.endpoint or any(path.startswith(prefix) for prefix in c.path_prefixes):
            return c.resolve_key(headers.get(c.key_header))
    return None


_MAX_GZIP_DECOMPRESSED_BYTES = 32 * 1024 * 1024


class _GzipRequestMiddleware:
    """Bounded streaming ASGI gzip request decoder for compressed API uploads (e.g. workspace/merge)."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        headers = list(scope.get("headers") or [])
        encoding = ""
        for k, v in headers:
            if k.lower() == b"content-encoding":
                encoding = v.decode("latin-1").strip().lower()
                break
        if encoding != "gzip":
            await self.app(scope, receive, send)
            return

        compressed_chunks: list[bytes] = []
        total_compressed = 0
        more = True
        while more:
            msg = await receive()
            if msg.get("type") != "http.request":
                break
            chunk = msg.get("body", b"")
            total_compressed += len(chunk)
            if total_compressed > _MAX_GZIP_DECOMPRESSED_BYTES:
                await _send_json_error(send, 413, "PAYLOAD_TOO_LARGE", "压缩请求体超过大小限制")
                return
            compressed_chunks.append(chunk)
            more = bool(msg.get("more_body", False))

        dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
        out_parts: list[bytes] = []
        total_out = 0
        try:
            for chunk in compressed_chunks:
                part = dec.decompress(chunk, _MAX_GZIP_DECOMPRESSED_BYTES - total_out + 1)
                total_out += len(part)
                if total_out > _MAX_GZIP_DECOMPRESSED_BYTES or dec.unconsumed_tail:
                    await _send_json_error(send, 413, "PAYLOAD_TOO_LARGE", "解压后的请求体超过大小限制")
                    return
                if part:
                    out_parts.append(part)
            tail = dec.flush(_MAX_GZIP_DECOMPRESSED_BYTES - total_out + 1)
            total_out += len(tail)
            if total_out > _MAX_GZIP_DECOMPRESSED_BYTES or not dec.eof:
                await _send_json_error(send, 400, "INVALID_GZIP_BODY", "无效的 gzip 请求正文")
                return
            if tail:
                out_parts.append(tail)
        except zlib.error:
            await _send_json_error(send, 400, "INVALID_GZIP_BODY", "无效的 gzip 请求正文")
            return

        body_bytes = b"".join(out_parts)
        new_headers = [(k, v) for k, v in headers if k.lower() not in (b"content-encoding", b"content-length")]
        new_headers.append((b"content-length", str(len(body_bytes)).encode("ascii")))
        new_scope = {**scope, "headers": new_headers}
        sent = False

        async def _decoded_receive() -> dict[str, Any]:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            return {"type": "http.disconnect"}

        await self.app(new_scope, _decoded_receive, send)


async def _send_json_error(send: Any, status: int, code: str, message: str) -> None:
    payload = json.dumps({"error": message, "code": code}, ensure_ascii=False).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(payload)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": payload})


def create_app(
    settings: BackendSettings,
    *,
    db: Database | None = None,
    manage_db_lifecycle: bool = True,
    manage_worker_lifecycle: bool = True,
    admission_gate: Any | None = None,
    auto_migrate: bool = False,
    auth_resolver: AuthResolver | None = None,
    auth_service: AuthService | None = None,
    credit_service: CreditService | None = None,
    system_settings_service: Any | None = None,
    scene_service: SceneService | None = None,
    asset_service: AssetService | None = None,
    run_service: RunService | None = None,
    run_executor: Any | None = None,
    package_service: CodePackageService | None = None,
    feedback_service: Any | None = None,
    trusted_origin: str | None = None,
    secure_cookies: bool = False,
    public_user_only: bool = False,
    is_public_entry: bool = False,
    frontend_ready: bool = False,
    frontend_release_id: str | None = None,
    static_proxy: StaticProxyFn | None = None,
    tela_serve_manager: Any | None = None,
    local_only: bool = True,
) -> FastAPI:
    """Assemble an ASGI FastAPI instance for either the admin or public user listener.

    In ``local_only`` mode the workbench is a single-tenant tool: every request
    is authorized by network location (loopback/private/link-local) and runs as
    one fixed local owner identity. No account, cookie or token is consulted.
    """
    # Admin, public, and hot-updated generations share one process logger; repeated
    # calls with the same configuration reuse it instead of stopping persistence.
    configure_logging(settings)
    if auth_service is not None and credit_service is not None:
        auth_service.bind_credits(credit_service)
        credit_service.bind_identity(auth_service)

    registry = OperationRegistry()
    admin_contributions = get_default_extension_registry().admin_contributions()
    register_ops_routes(
        registry,
        settings,
        db=db,
        frontend_ready=frontend_ready,
        frontend_release_id=frontend_release_id,
        log_max_rows=get_runtime().max_rows,
    )
    if auth_service is not None:
        from backend.domains.auth.routes import register_auth_routes

        register_auth_routes(registry, auth_service, secure_cookies=secure_cookies)
    if credit_service is not None:
        from backend.domains.credits.routes import register_credit_routes

        register_credit_routes(registry, credit_service)
    if system_settings_service is not None:
        from backend.domains.settings.system_routes import register_system_settings_routes

        register_system_settings_routes(registry, system_settings_service)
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
        if auth_service is not None and not public_user_only:
            for c in admin_contributions:
                c.register_operations(registry, package_service, auth_service)
    if feedback_service is not None:
        from backend.domains.feedback.routes import register_feedback_routes

        register_feedback_routes(registry, feedback_service)
    # Legacy-name MCP compatibility layer for story25: re-exposes the old
    # submit-and-collect tool names as thin adapters over SceneService/RunService.
    # Needs both services; registration is a no-op for listeners missing either.
    if scene_service is not None and run_service is not None:
        from backend.domains.compat.routes import is_story25_compat_enabled, register_compat_routes

        if is_story25_compat_enabled():
            register_compat_routes(
                registry,
                scene_service,
                run_service,
                system_settings_service,
                release_id=settings.release_id,
            )
        else:
            log("info", "compat.story25.disabled", releaseId=settings.release_id)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        dispatcher: Any | None = None
        if db is not None and manage_db_lifecycle:
            await db.open()
            if auto_migrate:
                from backend.migrations.runner import apply_migrations

                async with db.write_tx() as cur:
                    await apply_migrations(cur)
        # Apply the saved (or env-default) step caps before any worker claims a run;
        # otherwise a restart silently falls back to the scheduler constructor values.
        if system_settings_service is not None:
            bootstrap = getattr(system_settings_service, "bootstrap_concurrency", None)
            if callable(bootstrap):
                await bootstrap()
        # The worker lifecycle (package-run recovery + run dispatcher) belongs to the
        # listener that owns a run executor. Public listeners carry run_executor=None
        # and generation builds set manage_worker_lifecycle=False (the hot-update host
        # runs the shared dispatcher instead); neither must claim runs.
        if (
            manage_worker_lifecycle
            and package_service is not None
            and run_service is not None
            and run_executor is not None
        ):
            with suppress(Exception):
                await package_service.recover_orphaned_runs()
            from backend.engine.dispatcher import RunDispatcher, RunTarget

            # One task per claimed run; the shared ResourceScheduler throttles steps.
            dispatcher = RunDispatcher(
                run_service._store,
                lambda: RunTarget(executor=run_executor),
                project_key="default",
                admission_gate=admission_gate,
            )
            await dispatcher.start()
        try:
            yield
        finally:
            if dispatcher is not None:
                await dispatcher.stop()
            if package_service is not None:
                # Stop renewing package-run leases before the DB closes; the lease then
                # expires and a successor can reclaim any run this process still owns.
                with suppress(Exception):
                    await package_service.shutdown()
            if tela_serve_manager is not None:
                # 关闭常驻 serve：取消空闲计时器并终止子进程；幂等，未启动也安全。
                with suppress(Exception):
                    await tela_serve_manager.stop()
            # Bounded drain: a listener shutdown must not lose the batch that is
            # already queued, but it must also never hang on an unreachable database.
            get_runtime().flush(timeout=2.0)
            if db is not None and manage_db_lifecycle:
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
    app.state.is_public_entry = is_public_entry or public_user_only

    install_error_handlers(app, redact_errors=settings.is_production or public_user_only)

    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        rid = str(uuid.uuid4())
        request.state.request_id = rid
        request.state.log_started_at = time.perf_counter()
        if local_only:
            client_ip = request.client.host if request.client else None
            if not is_allowed_ingress_ip(client_ip):
                log("warn", "ingress.denied", requestId=rid, clientIp=client_ip, path=request.url.path)
                return Response(
                    content='{"code":"INGRESS_DENIED","message":"仅允许本机或局域网访问"}',
                    status_code=403,
                    media_type="application/json; charset=utf-8",
                    headers={"X-Request-ID": rid, "Cache-Control": "no-store"},
                )
        with bind_context(request_id=rid):
            response = await call_next(request)
            if "x-request-id" not in response.headers:
                response.headers["X-Request-ID"] = rid
            path = request.url.path
            is_api = path.startswith(("/api/", "/mcp"))
            if is_api and "cache-control" not in response.headers:
                response.headers["Cache-Control"] = "no-store"
            # Health probes are high-frequency; keep them out of the bounded log
            # window unless an operator explicitly asks for them. Successful
            # static asset requests are also noise; failures still get recorded.
            health_probe = path in ("/api/health", "/api/ready")
            log_health = os.environ.get("ZANE_LOG_HEALTH", "").strip().lower() in {"1", "true", "yes", "on"}
            if (is_api or response.status_code >= 400) and (not health_probe or log_health):
                duration_ms = round((time.perf_counter() - request.state.log_started_at) * 1000, 2)
                content_type = response.headers.get("content-type", "")
                log(
                    "warn" if response.status_code >= 400 else "info",
                    "http.request",
                    method=request.method,
                    path=path,
                    status=response.status_code,
                    durationMs=duration_ms,
                    stream=content_type.startswith("text/event-stream"),
                )
            return response

    custom_resolver = auth_resolver or (_default_auth_resolver if auth_service is None else None)

    async def resolve_context(request: Request) -> RequestContext:
        rid = request_id_from(request)
        loopback_ok = (not public_user_only and not is_public_entry
                       and request.client is not None and is_loopback_host(request.client.host)
                       and is_loopback_host(request.url.hostname or ""))
        episode_scope = _resolve_extension_scope(admin_contributions, request.url.path, request.headers, loopback_ok)
        if local_only:
            # No account, cookie or token is consulted in single-tenant mode.
            # Keep the real Origin/Host/Sec-Fetch-Site headers: even without
            # cookies, browsers can be tricked into cross-site POSTs to localhost.
            return RequestContext(
                request_id=rid,
                public_user_only=False,
                is_public_entry=is_public_entry or public_user_only,
                actor_header=None,
                principal=local_owner_principal(),
                client_ip=request.client.host if request.client else None,
                method=request.method,
                auth_source="none",
                path_params=dict(request.path_params),
                query_params=tuple(request.query_params.multi_items()),
                origin=request.headers.get("origin"),
                host=request.headers.get("host"),
                sec_fetch_site=request.headers.get("sec-fetch-site"),
                if_none_match=request.headers.get("if-none-match"),
                cache_control=request.headers.get("cache-control"),
                range_header=request.headers.get("range"),
                file_name_header=request.headers.get("x-file-name"),
                content_type=request.headers.get("content-type"),
                accept_header=request.headers.get("accept"),
                local_only=True,
                episode_operator_scope=episode_scope,
            )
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
            is_public_entry=is_public_entry or public_user_only,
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
            accept_header=request.headers.get("accept"),
            episode_operator_scope=episode_scope,
        )

    registry.mount_fastapi(app, resolve_context, trusted_origin=trusted_origin)
    if run_service is not None:
        from backend.domains.runs.routes import mount_run_sse_routes

        mount_run_sse_routes(app, run_service, resolve_context, trusted_origin=trusted_origin)
    if package_service is not None and not public_user_only:
        if auth_service is not None and not is_public_entry:
            from backend.contracts.mcp import create_mcp_router
            for c in admin_contributions:
                app.include_router(create_mcp_router(
                    registry, resolve_context, release_id=settings.release_id, trusted_origin=trusted_origin,
                    endpoint=c.endpoint, scoped_tools=c.scoped_tools))
        app.include_router(
            create_package_mcp_router(
                package_service,
                resolve_context,
                run_service=run_service,
                credit_service=credit_service,
                asset_service=asset_service,
                release_id=settings.release_id,
                mount_root_mcp=True,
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

        @app.api_route("/mcp", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"], include_in_schema=False)
        @app.api_route("/mcp/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"], include_in_schema=False)
        async def public_mcp_fallback(_request: Request, rest: str = "") -> Response:
            suffix = f"/{rest}" if rest else ""
            raise ApiError(404, "PUBLIC_ENDPOINT_UNAVAILABLE", f"公共入口不提供 /mcp{suffix}")

        async def denied_mcp_contract() -> dict[str, Any]:
            return {}

        # Explicitly declare the intentionally empty surface of the deny fallback;
        # uninstrumented MCP POST handlers otherwise fail closed in the host gate.
        public_mcp_fallback.__mcp_contract__ = denied_mcp_contract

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

    app.add_middleware(_GzipRequestMiddleware)
    return app
