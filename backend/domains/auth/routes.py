"""Single-source HTTP routes for card-first public sessions and open local entry status."""
from __future__ import annotations

from backend.contracts.registry import CookieDirective, OperationRegistry, OperationResult
from backend.core.security import RequestContext

from .models import (
    AuthStatusResponse,
    CdkInspectRequest,
    CdkInspectResponse,
    CdkLoginRequest,
    CdkLoginResponse,
    LogoutResponse,
    SessionUserResponse,
)
from .service import AuthService


def register_auth_routes(registry: OperationRegistry, service: AuthService, *, secure_cookies: bool = False) -> None:
    """Register entry status, card-session login/logout, and self-context endpoints."""

    @registry.operation(
        op_id="get_auth_status",
        method="GET",
        path="/api/auth/status",
        access="public",
        summary="查询入口能力与卡密模式",
        response_model=AuthStatusResponse,
        tags=("auth",),
    )
    async def get_auth_status(ctx: RequestContext) -> AuthStatusResponse:
        if ctx.public_user_only:
            entry_mode = "cdk_only"
        elif ctx.is_public_entry:
            entry_mode = "user-only"
        else:
            entry_mode = "full"
        return await service.status(entry_mode=entry_mode)

    @registry.operation(
        op_id="cdk_inspect",
        method="POST",
        path="/api/auth/cdk/inspect",
        access="public",
        enforce_cookie_csrf=False,
        summary="只读检查卡密面值与绑定服务",
        request_model=CdkInspectRequest,
        response_model=CdkInspectResponse,
        tags=("auth",),
    )
    async def cdk_inspect(ctx: RequestContext, body: CdkInspectRequest) -> CdkInspectResponse:
        return await service.cdk_inspect(body.code, client_ip=ctx.client_ip)

    @registry.operation(
        op_id="cdk_login",
        method="POST",
        path="/api/auth/cdk/login",
        access="public",
        enforce_cookie_csrf=False,
        summary="使用独立卡密进入对应服务并签发 HttpOnly 会话 Cookie",
        request_model=CdkLoginRequest,
        response_model=CdkLoginResponse,
        tags=("auth",),
    )
    async def cdk_login(ctx: RequestContext, body: CdkLoginRequest) -> OperationResult:
        result, raw_token = await service.cdk_login(
            body.code,
            display_name=body.displayName,
            client_ip=ctx.client_ip,
        )
        return OperationResult(
            data=result,
            cookies=(
                CookieDirective(
                    name=service.session_cookie_name,
                    value=raw_token,
                    max_age=24 * 3600,
                    httponly=True,
                    samesite="strict",
                    secure=secure_cookies,
                ),
            ),
        )

    @registry.operation(
        op_id="get_own_account",
        method="GET",
        path="/api/v1/self/account",
        access="authenticated",
        summary="获取当前工作台或卡密会话上下文",
        response_model=SessionUserResponse,
        tags=("auth",),
    )
    async def get_own_account(ctx: RequestContext) -> SessionUserResponse:
        assert ctx.principal is not None
        proj = await service.get_user_projection(ctx.principal.user_id)
        return SessionUserResponse(user=proj)

    @registry.operation(
        op_id="logout_session",
        method="POST",
        path="/api/v1/self/logout",
        access="authenticated",
        summary="退出当前卡密会话并清理会话 Cookie",
        response_model=LogoutResponse,
        tags=("auth",),
    )
    async def logout_session(ctx: RequestContext) -> OperationResult:
        await service.logout(ctx.raw_token)
        return OperationResult(
            data=LogoutResponse(ok=True),
            cookies=(
                CookieDirective(
                    name=service.session_cookie_name,
                    value="",
                    max_age=0,
                    httponly=True,
                    samesite="strict",
                    secure=secure_cookies,
                ),
            ),
        )
