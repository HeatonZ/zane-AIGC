"""Authentication service: scrypt login, strict Bearer-first resolution, CDK login, and card suspension."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import secrets
from typing import Literal, Protocol
import uuid

from fastapi import Request

from backend.core.errors import ApiError
from backend.core.pagination import decode_cursor, encode_cursor
from backend.core.security import (
    LoginLimiter,
    Principal,
    hash_password_scrypt,
    hash_token,
    new_opaque_token,
    verify_password_scrypt,
)

from .models import (
    ApiTokenItem,
    ApiTokenListResponse,
    AuthStatusResponse,
    CdkInspectResponse,
    CdkLoginResponse,
    CreateApiTokenResponse,
    CreateUserRequest,
    PublicUserProjection,
    SetupAdminRequest,
    UpdateUserRequest,
    UserListResponse,
)
from .repo import AuthRepository, StoredCredential, StoredUser

_DUMMY_VERIFIER = hash_password_scrypt("zane-dummy-constant-time-check")
_SESSION_TTL = timedelta(hours=24)
_API_TOKEN_TTL = timedelta(days=90)


class CdkCreditPort(Protocol):
    async def inspect_code_for_cdk(self, raw_code: str) -> tuple[Any, bool]: ...
    async def claim_code_for_cdk(self, raw_code: str, user_id: str) -> tuple[str, Any]: ...
    async def has_active_redeemed_code(self, user_id: str) -> bool: ...


def _to_public_user(user: StoredUser) -> PublicUserProjection:
    return PublicUserProjection(
        id=user.id,
        revision=user.revision,
        username=user.username,
        displayName=user.display_name,
        role=user.role,
        enabled=user.enabled,
        sceneIds=list(user.scene_ids),
        packageIds=list(user.package_ids),
        createdAt=user.created_at,
        updatedAt=user.updated_at,
    )


def _to_principal(user: StoredUser) -> Principal:
    return Principal(
        user_id=user.id,
        username=user.username,
        role=user.role,
        enabled=user.enabled,
        auth_version=user.auth_version,
        scene_ids=tuple(user.scene_ids),
        package_ids=tuple(user.package_ids),
    )


class AuthService:
    """Authoritative identity, session/API credential, and CDK login service."""

    def __init__(
        self,
        repo: AuthRepository,
        *,
        credit_port: CdkCreditPort | None = None,
        login_limiter: LoginLimiter | None = None,
        session_cookie_name: str = "zane_v2_session",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._repo = repo
        self._credits = credit_port
        self._limiter = login_limiter or LoginLimiter()
        self.session_cookie_name = session_cookie_name
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._setup_lock = asyncio.Lock()

    def bind_credits(self, credit_port: CdkCreditPort) -> None:
        self._credits = credit_port
    async def status(self, *, entry_mode: str = "full") -> AuthStatusResponse:
        initialized = (await self._repo.count_admins()) > 0
        resolved = entry_mode if entry_mode in ("full", "user-only", "cdk_only") else "full"
        return AuthStatusResponse(initialized=initialized, entryMode=resolved, selfSignup=False)

    async def ensure_local_owner(self) -> None:
        """Idempotently create the fixed single-tenant local owner user.

        In local/LAN mode there is no account login, but the fixed owner still
        needs a row in ``users`` so credit accounts and owned resources satisfy
        their foreign keys.
        """
        from backend.core.local_access import (
            LOCAL_OWNER_DISPLAY_NAME,
            LOCAL_OWNER_PASSWORD_HASH,
            LOCAL_OWNER_USER_ID,
            LOCAL_OWNER_USERNAME,
        )

        if await self._repo.get_user_by_id(LOCAL_OWNER_USER_ID) is not None:
            return
        if await self._repo.get_user_by_username(LOCAL_OWNER_USERNAME) is not None:
            return
        now_s = "1970-01-01T00:00:00Z"
        try:
            await self._repo.create_user(
                StoredUser(
                    id=LOCAL_OWNER_USER_ID,
                    username=LOCAL_OWNER_USERNAME,
                    display_name=LOCAL_OWNER_DISPLAY_NAME,
                    role="admin",
                    enabled=True,
                    password_hash=LOCAL_OWNER_PASSWORD_HASH,
                    auth_version=1,
                    revision=1,
                    scene_ids=(),
                    package_ids=(),
                    created_at=now_s,
                    updated_at=now_s,
                )
            )
        except ApiError as exc:
            # Two listeners (admin/public apps) share one auth service; each app
            # has its own lazy-init guard, so the loser of a concurrent first
            # request gets a duplicate-user conflict. Verify the row exists.
            if exc.code != "USER_ALREADY_EXISTS":
                raise
            if await self._repo.get_user_by_id(LOCAL_OWNER_USER_ID) is None:
                raise

    async def setup_admin(self, req: SetupAdminRequest) -> tuple[PublicUserProjection, str]:
        async with self._setup_lock:
            if (await self._repo.count_admins()) > 0:
                raise ApiError(409, "ALREADY_INITIALIZED", "管理员已初始化")
            now_s = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            user = StoredUser(
                id=req.userId or str(uuid.uuid4()),
                username=req.username.strip().lower(),
                display_name=req.displayName.strip(),
                role="admin",
                enabled=True,
                password_hash=hash_password_scrypt(req.password),
                auth_version=1,
                revision=1,
                scene_ids=(),
                package_ids=(),
                created_at=now_s,
                updated_at=now_s,
            )
            created = await self._repo.create_user(user)
            await self._repo.write_audit(created.id, "user.setup_admin", "user", created.id, {"username": created.username})
            raw_token, _ = await self._issue_token(created, kind="session", label="admin-setup")
            return _to_public_user(created), raw_token

    async def create_user(self, req: CreateUserRequest, actor_id: str | None) -> PublicUserProjection:
        now_s = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        user_id = req.userId.strip() if req.userId and req.userId.strip() else str(uuid.uuid4())
        user = StoredUser(
            id=user_id,
            username=req.username,
            display_name=req.displayName.strip(),
            role=req.role,
            enabled=req.enabled,
            password_hash=hash_password_scrypt(req.password),
            auth_version=1,
            revision=1,
            scene_ids=tuple(req.sceneIds),
            package_ids=tuple(req.packageIds),
            created_at=now_s,
            updated_at=now_s,
        )
        created = await self._repo.create_user(user)
        await self._repo.write_audit(actor_id, "user.create", "user", created.id, {"role": created.role})
        return _to_public_user(created)

    async def update_user(self, user_id: str, req: UpdateUserRequest, actor_id: str | None) -> PublicUserProjection:
        pw_hash = hash_password_scrypt(req.password) if req.password is not None else None
        updated = await self._repo.update_user(
            user_id,
            expected_revision=req.revision,
            display_name=req.displayName.strip() if req.displayName is not None else None,
            role=req.role,
            enabled=req.enabled,
            password_hash=pw_hash,
            scene_ids=tuple(req.sceneIds) if req.sceneIds is not None else None,
            package_ids=tuple(req.packageIds) if req.packageIds is not None else None,
        )
        await self._repo.write_audit(actor_id, "user.update", "user", updated.id, {"revision": updated.revision})
        return _to_public_user(updated)

    async def get_user_projection(self, user_id: str) -> PublicUserProjection:
        user = await self._repo.get_user_by_id(user_id)
        if user is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "账号不存在")
        return _to_public_user(user)

    async def list_users(self, *, limit: int = 50, cursor: str | None = None) -> UserListResponse:
        if limit < 1 or limit > 200:
            raise ApiError(400, "INVALID_REQUEST", "分页条数必须在 1..200 之间")
        after_at: str | None = None
        after_id: str | None = None
        if cursor is not None:
            parsed = decode_cursor(cursor, expected_filter_hash="users")
            if not isinstance(parsed.get("at"), str) or not isinstance(parsed.get("id"), str):
                raise ApiError(400, "INVALID_CURSOR", "用户分页游标格式无效")
            after_at, after_id = parsed["at"], parsed["id"]
        rows = await self._repo.list_users(limit=limit, after_created_at=after_at, after_id=after_id)
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor = (
            encode_cursor({"at": page[-1].created_at, "id": page[-1].id}, filter_hash="users")
            if has_more and page
            else None
        )
        return UserListResponse(items=[_to_public_user(u) for u in page], nextCursor=next_cursor, hasMore=has_more)

    async def _issue_token(
        self,
        user: StoredUser,
        *,
        kind: Literal["session", "api"],
        label: str,
        token_id: str | None = None,
    ) -> tuple[str, StoredCredential]:
        now = self._clock().astimezone(timezone.utc)
        ttl = _SESSION_TTL if kind == "session" else _API_TOKEN_TTL
        raw = new_opaque_token()
        cred = StoredCredential(
            id=token_id.strip() if token_id and token_id.strip() else str(uuid.uuid4()),
            user_id=user.id,
            kind=kind,
            token_hash=hash_token(raw),
            auth_version=user.auth_version,
            label=label,
            created_at=now.isoformat().replace("+00:00", "Z"),
            expires_at=(now + ttl).isoformat().replace("+00:00", "Z"),
            revoked_at=None,
        )
        stored = await self._repo.issue_credential(cred)
        return raw, stored

    async def login(self, username: str, password: str, *, client_ip: str | None) -> tuple[PublicUserProjection, str]:
        limiter_key = f"{client_ip or 'unknown'}:{username.lower()}"
        self._limiter.enter(limiter_key)
        try:
            user = await self._repo.get_user_by_username(username)
            if user is None:
                verify_password_scrypt(password, _DUMMY_VERIFIER)
                raise ApiError(401, "LOGIN_FAILED", "用户名或密码错误")
            if not verify_password_scrypt(password, user.password_hash):
                raise ApiError(401, "LOGIN_FAILED", "用户名或密码错误")
            if not user.enabled:
                raise ApiError(401, "ACCOUNT_DISABLED", "账号已停用")
            raw_token, _ = await self._issue_token(user, kind="session", label="web-session")
            return _to_public_user(user), raw_token
        finally:
            self._limiter.leave(limiter_key)

    async def logout(self, raw_token: str | None) -> None:
        if raw_token:
            await self._repo.revoke_credential(hash_token(raw_token))

    async def create_api_token(self, user_id: str, name: str, *, token_id: str | None = None) -> CreateApiTokenResponse:
        user = await self._repo.get_user_by_id(user_id)
        if user is None or not user.enabled:
            raise ApiError(401, "ACCOUNT_DISABLED", "账号不可用")
        raw, stored = await self._issue_token(user, kind="api", label=name, token_id=token_id)
        return CreateApiTokenResponse(token=raw, id=stored.id, name=stored.label, expiresAt=stored.expires_at)

    async def list_api_tokens(self, user_id: str) -> ApiTokenListResponse:
        user = await self._repo.get_user_by_id(user_id)
        if user is None or not user.enabled:
            raise ApiError(401, "ACCOUNT_DISABLED", "账号不可用")
        creds = await self._repo.list_credentials(user_id, kind="api")
        return ApiTokenListResponse(
            items=[
                ApiTokenItem(
                    id=c.id,
                    name=c.label,
                    createdAt=c.created_at,
                    expiresAt=c.expires_at,
                    revoked=c.revoked_at is not None,
                    revision=1,
                )
                for c in creds
            ]
        )

    async def revoke_api_token(self, user_id: str, token_id: str) -> ApiTokenItem:
        cred = await self._repo.revoke_credential_by_id(user_id, token_id)
        if cred is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "API 令牌不存在")
        return ApiTokenItem(
            id=cred.id,
            name=cred.label,
            createdAt=cred.created_at,
            expiresAt=cred.expires_at,
            revoked=True,
            revision=1,
        )

    async def resolve_request_credentials(
        self, request: Request
    ) -> tuple[Principal | None, Literal["none", "bearer", "cookie"], str | None]:
        """Strict Bearer-first resolution: ANY Authorization header blocks cookie fallback."""
        has_auth_header = "authorization" in request.headers
        if has_auth_header:
            header_val = request.headers.get("authorization", "")
            scheme, _, token = header_val.partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                raise ApiError(401, "AUTH_REQUIRED", "登录或AI凭证已失效")
            raw_token = token.strip()
            found = await self._repo.lookup_credential_and_user(hash_token(raw_token))
            if found is None:
                raise ApiError(401, "AUTH_REQUIRED", "登录或AI凭证已失效")
            cred, user = found
            now_s = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            if cred.revoked_at is not None or cred.expires_at <= now_s:
                raise ApiError(401, "AUTH_REQUIRED", "登录或AI凭证已失效")
            if not user.enabled or user.auth_version != cred.auth_version:
                raise ApiError(401, "ACCOUNT_DISABLED", "账号已停用或凭证已失效")
            return _to_principal(user), "bearer", raw_token

        cookie_token = request.cookies.get(self.session_cookie_name)
        if not cookie_token:
            return None, "none", None

        found = await self._repo.lookup_credential_and_user(hash_token(cookie_token))
        if found is None:
            raise ApiError(401, "AUTH_REQUIRED", "会话已失效，请重新登录")
        cred, user = found
        now_s = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        if cred.kind != "session" or cred.revoked_at is not None or cred.expires_at <= now_s:
            raise ApiError(401, "AUTH_REQUIRED", "会话已失效，请重新登录")
        if not user.enabled or user.auth_version != cred.auth_version:
            raise ApiError(401, "ACCOUNT_DISABLED", "账号已停用或会话已失效")
        return _to_principal(user), "cookie", cookie_token

    async def suspend_without_active_card(self, user_id: str, actor_id: str | None) -> bool:
        user = await self._repo.get_user_by_id(user_id)
        if user is None or user.role == "admin" or not user.enabled:
            return False
        await self._repo.update_user(user_id, expected_revision=user.revision, enabled=False)
        await self._repo.write_audit(actor_id, "user.suspend_card_voided", "user", user_id, {})
        return True

    async def reactivate_for_card(self, user_id: str) -> bool:
        user = await self._repo.get_user_by_id(user_id)
        if user is None or user.enabled:
            return False
        await self._repo.update_user(user_id, expected_revision=user.revision, enabled=True)
        await self._repo.write_audit(user_id, "user.reactivate_card_redeemed", "user", user_id, {})
        return True

    async def cdk_inspect(self, raw_code: str, *, client_ip: str | None = None) -> CdkInspectResponse:
        if self._credits is None:
            raise ApiError(503, "SERVICE_UNAVAILABLE", "积分卡密服务未就绪")
        limiter_key = f"cdk:{client_ip or 'unknown'}"
        self._limiter.enter(limiter_key)
        try:
            code, known = await self._credits.inspect_code_for_cdk(raw_code)
            if not code.package_id:
                raise ApiError(409, "REDEEM_CODE_UNBOUND", "该卡密未绑定服务，请联系管理员重新发放")
            return CdkInspectResponse(
                known=known,
                faceValue=code.face_value_units / 100.0,
                hint=code.code_plain[-4:] if code.code_plain else "",
                packageId=code.package_id,
            )
        finally:
            self._limiter.leave(limiter_key)

    async def cdk_login(
        self,
        raw_code: str,
        *,
        display_name: str | None = None,
        client_ip: str | None = None,
    ) -> tuple[CdkLoginResponse, str]:
        if self._credits is None:
            raise ApiError(503, "SERVICE_UNAVAILABLE", "积分卡密服务未就绪")
        limiter_key = f"cdk:{client_ip or 'unknown'}"
        self._limiter.enter(limiter_key)
        try:
            return await self._cdk_login_inner(raw_code, display_name=display_name)
        finally:
            self._limiter.leave(limiter_key)

    async def _cdk_login_inner(self, raw_code: str, *, display_name: str | None = None) -> tuple[CdkLoginResponse, str]:
        assert self._credits is not None
        code, known = await self._credits.inspect_code_for_cdk(raw_code)
        if not code.package_id:
            raise ApiError(409, "REDEEM_CODE_UNBOUND", "该卡密未绑定服务，请联系管理员重新发放")
        bound_pkg = code.package_id
        if known:
            if not code.redeemed_by:
                raise ApiError(409, "REDEEM_CODE_STATE_INVALID", "卡密状态异常，请联系管理员")
            user = await self._repo.get_user_by_id(code.redeemed_by)
            if user is None:
                raise ApiError(409, "REDEEM_CODE_STATE_INVALID", "卡密绑定账号不存在")
            if not user.enabled:
                if await self._credits.has_active_redeemed_code(user.id):
                    user = await self._repo.update_user(
                        user.id, expected_revision=user.revision, enabled=True, package_ids=(bound_pkg,)
                    )
                else:
                    raise ApiError(401, "ACCOUNT_DISABLED", "账号已停用")
            elif user.package_ids != (bound_pkg,):
                user = await self._repo.update_user(
                    user.id, expected_revision=user.revision, package_ids=(bound_pkg,)
                )
            raw_token, _ = await self._issue_token(user, kind="session", label="cdk-session")
            return (
                CdkLoginResponse(
                    userId=user.id,
                    cardId=code.code_id,
                    created=False,
                    faceValue=code.face_value_units / 100.0,
                    notice="欢迎回来",
                    packageId=bound_pkg,
                    user=_to_public_user(user),
                ),
                raw_token,
            )

        now_s = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        user_id = str(uuid.uuid4())
        pkg_ids = (bound_pkg,)
        hint = code.code_plain[-4:] if code.code_plain else code.code_id[-4:]
        clean_name = (display_name or "").strip()[:40] or f"创作者 {hint}"
        new_user = StoredUser(
            id=user_id,
            username="c" + secrets.token_hex(6),
            display_name=clean_name,
            role="user",
            enabled=True,
            password_hash=hash_password_scrypt(secrets.token_urlsafe(24)),
            auth_version=1,
            revision=1,
            scene_ids=(),
            package_ids=pkg_ids,
            created_at=now_s,
            updated_at=now_s,
        )
        created_user = await self._repo.create_user(new_user)
        status, claimed = await self._credits.claim_code_for_cdk(raw_code, created_user.id)
        if status == "already":
            if not claimed.redeemed_by:
                raise ApiError(409, "REDEEM_CODE_STATE_INVALID", "卡密状态异常，请联系管理员")
            existing = await self._repo.get_user_by_id(claimed.redeemed_by)
            if existing is None or not existing.enabled:
                raise ApiError(401, "ACCOUNT_DISABLED", "账号不可用")
            raw_token, _ = await self._issue_token(existing, kind="session", label="cdk-session")
            return (
                CdkLoginResponse(
                    userId=existing.id,
                    cardId=claimed.code_id,
                    created=False,
                    faceValue=claimed.face_value_units / 100.0,
                    notice="欢迎回来",
                    packageId=claimed.package_id,
                    user=_to_public_user(existing),
                ),
                raw_token,
            )
        raw_token, _ = await self._issue_token(created_user, kind="session", label="cdk-session")
        face = claimed.face_value_units / 100.0
        return (
            CdkLoginResponse(
                userId=created_user.id,
                cardId=claimed.code_id,
                created=True,
                faceValue=face,
                notice=f"已为你开通，余额 {face:g} 积分",
                packageId=claimed.package_id,
                user=_to_public_user(created_user),
            ),
            raw_token,
        )
