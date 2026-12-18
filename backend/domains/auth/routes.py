"""Single-source HTTP + MCP routes for auth, sessions, API tokens, CDK login, and users."""
from __future__ import annotations

from backend.contracts.registry import CookieDirective, OperationRegistry, OperationResult
from backend.core.errors import ApiError
from backend.core.security import RequestContext

from .models import (
    ApiTokenItem,
    ApiTokenListResponse,
    AuthStatusResponse,
    CdkInspectRequest,
    CdkInspectResponse,
    CdkLoginRequest,
    CdkLoginResponse,
    CreateApiTokenRequest,
    CreateApiTokenResponse,
    CreateUserRequest,
    LoginRequest,
    LogoutResponse,
    PublicUserProjection,
    ResetPasswordRequest,
    RevokeTokenRequest,
    SessionUserResponse,
    SetupAdminRequest,
    UpdateUserRequest,
    UserListResponse,
    UserMutationResponse,
)
from .service import AuthService


def register_auth_routes(registry: OperationRegistry, service: AuthService, *, secure_cookies: bool = False) -> None:
    """Register M1 auth, self, CDK, and user-management endpoints."""

    @registry.operation(
        op_id="get_auth_status",
        method="GET",
        path="/api/auth/status",
        access="public",
        summary="查询身份初始化与入口能力",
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
        op_id="setup_initial_admin",
        method="POST",
        path="/api/auth/setup",
        access="public",
        enforce_cookie_csrf=False,
        summary="在未初始化本机管理员时创建首个管理员并签发会话 Cookie",
        request_model=SetupAdminRequest,
        response_model=SessionUserResponse,
        tags=("auth",),
    )
    async def setup_initial_admin(ctx: RequestContext, body: SetupAdminRequest) -> OperationResult:
        if ctx.public_user_only:
            raise ApiError(404, "PUBLIC_ENDPOINT_UNAVAILABLE", "公共入口不提供管理员初始化")
        user, raw_token = await service.setup_admin(body)
        return OperationResult(
            data=SessionUserResponse(user=user),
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
        op_id="login_password",
        method="POST",
        path="/api/auth/login",
        access="public",
        enforce_cookie_csrf=False,
        summary="用户名密码登录并签发 HttpOnly 会话 Cookie",
        request_model=LoginRequest,
        response_model=SessionUserResponse,
        tags=("auth",),
    )
    async def login_password(ctx: RequestContext, body: LoginRequest) -> OperationResult:
        if ctx.public_user_only:
            raise ApiError(404, "PUBLIC_ENDPOINT_UNAVAILABLE", "公共入口仅支持卡密登录")
        user, raw_token = await service.login(body.username, body.password, client_ip=ctx.client_ip)
        return OperationResult(
            data=SessionUserResponse(user=user),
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
        op_id="cdk_inspect",
        method="POST",
        path="/api/auth/cdk/inspect",
        access="public",
        enforce_cookie_csrf=False,
        summary="只读检查卡密面值与是否已绑定账户",
        request_model=CdkInspectRequest,
        response_model=CdkInspectResponse,
        tags=("auth", "cdk"),
    )
    async def cdk_inspect(ctx: RequestContext, body: CdkInspectRequest) -> CdkInspectResponse:
        return await service.cdk_inspect(body.code, client_ip=ctx.client_ip)

    @registry.operation(
        op_id="cdk_login",
        method="POST",
        path="/api/auth/cdk/login",
        access="public",
        enforce_cookie_csrf=False,
        summary="通过卡密一键开通或回到原账户",
        request_model=CdkLoginRequest,
        response_model=CdkLoginResponse,
        tags=("auth", "cdk"),
    )
    async def cdk_login(ctx: RequestContext, body: CdkLoginRequest) -> OperationResult:
        receipt, raw_token = await service.cdk_login(
            body.code, display_name=body.displayName, client_ip=ctx.client_ip
        )
        return OperationResult(
            data=receipt,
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
        mcp_tool="get_own_account",
        summary="查询当前登录身份信息",
        response_model=SessionUserResponse,
        tags=("auth",),
    )
    async def get_own_account(ctx: RequestContext) -> SessionUserResponse:
        assert ctx.principal is not None
        return SessionUserResponse(user=await service.get_user_projection(ctx.principal.user_id))

    @registry.operation(
        op_id="logout_session",
        method="POST",
        path="/api/v1/self/logout",
        access="authenticated",
        summary="撤销当前会话并清除会话 Cookie",
        response_model=LogoutResponse,
        tags=("auth",),
    )
    async def logout_session(ctx: RequestContext) -> OperationResult:
        await service.logout(ctx.raw_token)
        return OperationResult(
            data=LogoutResponse(loggedOut=True),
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

    @registry.operation(
        op_id="create_own_api_token",
        method="POST",
        path="/api/v1/self/api-tokens",
        access="authenticated",
        summary="签发 90 天 API Bearer 令牌（明文仅返回一次）",
        request_model=CreateApiTokenRequest,
        response_model=CreateApiTokenResponse,
        tags=("auth",),
    )
    async def create_own_api_token(ctx: RequestContext, body: CreateApiTokenRequest) -> CreateApiTokenResponse:
        assert ctx.principal is not None
        return await service.create_api_token(ctx.principal.user_id, body.name, token_id=body.tokenId)

    @registry.operation(
        op_id="list_own_tokens_compat",
        method="GET",
        path="/api/v1/self/tokens",
        access="authenticated",
        summary="列出当前账号个人 API 令牌",
        response_model=ApiTokenListResponse,
        tags=("auth",),
    )
    async def list_own_tokens_compat(ctx: RequestContext) -> ApiTokenListResponse:
        assert ctx.principal is not None
        return await service.list_api_tokens(ctx.principal.user_id)

    @registry.operation(
        op_id="create_own_token_compat",
        method="POST",
        path="/api/v1/self/tokens",
        access="authenticated",
        summary="创建个人 API 令牌",
        request_model=CreateApiTokenRequest,
        response_model=CreateApiTokenResponse,
        tags=("auth",),
    )
    async def create_own_token_compat(ctx: RequestContext, body: CreateApiTokenRequest) -> CreateApiTokenResponse:
        assert ctx.principal is not None
        return await service.create_api_token(ctx.principal.user_id, body.name, token_id=body.tokenId)

    @registry.operation(
        op_id="revoke_own_token_compat",
        method="POST",
        path="/api/v1/self/tokens/{token_id}/revoke",
        access="authenticated",
        summary="吊销当前账号指定 API 令牌",
        request_model=RevokeTokenRequest,
        response_model=ApiTokenItem,
        tags=("auth",),
    )
    async def revoke_own_token_compat(ctx: RequestContext, _body: RevokeTokenRequest) -> ApiTokenItem:
        assert ctx.principal is not None
        token_id = ctx.path_params.get("token_id", "")
        if not token_id:
            raise ApiError(400, "INVALID_REQUEST", "缺少 token_id")
        return await service.revoke_api_token(ctx.principal.user_id, token_id)

    @registry.operation(
        op_id="list_users",
        method="GET",
        path="/api/v1/users",
        access="admin",
        mcp_tool="list_users",
        summary="管理员分页列出账号",
        response_model=UserListResponse,
        tags=("auth", "admin"),
    )
    async def list_users(ctx: RequestContext) -> UserListResponse:
        query = dict(ctx.query_params)
        raw_limit = query.get("limit")
        if raw_limit is not None:
            try:
                limit = int(raw_limit)
            except ValueError as exc:
                raise ApiError(400, "INVALID_REQUEST", "limit 必须为整数") from exc
        else:
            limit = 50
        return await service.list_users(limit=limit, cursor=query.get("cursor"))

    @registry.operation(
        op_id="get_user_detail_compat",
        method="GET",
        path="/api/v1/users/{user_id}",
        access="admin",
        summary="管理员按 ID 读取单个账号详情",
        response_model=SessionUserResponse,
        tags=("auth", "admin"),
    )
    async def get_user_detail_compat(ctx: RequestContext) -> SessionUserResponse:
        user_id = ctx.path_params.get("user_id", "")
        if not user_id:
            raise ApiError(400, "INVALID_REQUEST", "缺少 user_id")
        return SessionUserResponse(user=await service.get_user_projection(user_id))

    @registry.operation(
        op_id="create_user",
        method="POST",
        path="/api/v1/users",
        access="admin",
        summary="管理员创建新账号",
        request_model=CreateUserRequest,
        response_model=UserMutationResponse,
        tags=("auth", "admin"),
    )
    async def create_user(ctx: RequestContext, body: CreateUserRequest) -> UserMutationResponse:
        actor = ctx.principal.user_id if ctx.principal else None
        proj = await service.create_user(body, actor)
        return UserMutationResponse(**proj.model_dump(), user=proj)

    @registry.operation(
        op_id="update_user",
        method="PATCH",
        path="/api/v1/users/{user_id}",
        access="admin",
        idempotency="revision_cas",
        summary="管理员按 revision 乐观锁修改账号（改角色/停用/改密立即失效旧凭证）",
        request_model=UpdateUserRequest,
        response_model=UserMutationResponse,
        tags=("auth", "admin"),
    )
    async def update_user(ctx: RequestContext, body: UpdateUserRequest) -> UserMutationResponse:
        user_id = ctx.path_params.get("user_id", "")
        if not user_id:
            raise ApiError(400, "INVALID_REQUEST", "缺少 user_id")
        actor = ctx.principal.user_id if ctx.principal else None
        proj = await service.update_user(user_id, body, actor)
        return UserMutationResponse(**proj.model_dump(), user=proj)

    @registry.operation(
        op_id="reset_user_password_compat",
        method="POST",
        path="/api/v1/users/{user_id}/password",
        access="admin",
        idempotency="revision_cas",
        summary="管理员重置用户密码并使旧会话/令牌失效",
        request_model=ResetPasswordRequest,
        response_model=UserMutationResponse,
        tags=("auth", "admin"),
    )
    async def reset_user_password_compat(ctx: RequestContext, body: ResetPasswordRequest) -> UserMutationResponse:
        user_id = ctx.path_params.get("user_id", "")
        if not user_id:
            raise ApiError(400, "INVALID_REQUEST", "缺少 user_id")
        actor = ctx.principal.user_id if ctx.principal else None
        proj = await service.update_user(user_id, UpdateUserRequest(revision=body.revision, password=body.password), actor)
        return UserMutationResponse(**proj.model_dump(), user=proj)
