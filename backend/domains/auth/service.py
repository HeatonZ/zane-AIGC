"""Card-first public session service (no user accounts or passwords)."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Protocol
import uuid

from fastapi import Request

from backend.core.errors import ApiError
from backend.core.local_access import (
    LOCAL_OWNER_DISPLAY_NAME,
    LOCAL_OWNER_USER_ID,
    LOCAL_OWNER_USERNAME,
)
from backend.core.security import (
    LoginLimiter,
    Principal,
    hash_token,
    new_opaque_token,
)

from .models import (
    AuthStatusResponse,
    CdkInspectResponse,
    CdkLoginResponse,
    PublicUserProjection,
)
from .repo import AuthRepository, StoredCredential

_SESSION_TTL = timedelta(hours=24)
CARD_OWNER_PREFIX = "card:"


def card_owner_id(code_id: str) -> str:
    return f"{CARD_OWNER_PREFIX}{code_id}"


def card_code_id_from_owner(owner_id: str) -> str | None:
    if owner_id.startswith(CARD_OWNER_PREFIX) and len(owner_id) > len(CARD_OWNER_PREFIX):
        return owner_id[len(CARD_OWNER_PREFIX) :]
    return None


class CdkCreditPort(Protocol):
    async def inspect_code_for_cdk(self, raw_code: str) -> tuple[Any, bool]: ...
    async def get_card_for_session(self, code_id: str) -> Any | None: ...
    async def active_package_for_code_id(self, code_id: str) -> str | None: ...
    async def ensure_card_wallet(self, code: Any) -> None: ...
    async def balance(self, user_id: str) -> Any: ...


def _card_hint(code: Any) -> str:
    plain = getattr(code, "code_plain", "") or ""
    if len(plain) >= 4:
        return plain[-4:]
    return str(getattr(code, "code_id", ""))[-4:]


def _card_to_projection(code: Any, *, now_s: str) -> PublicUserProjection:
    hint = _card_hint(code)
    owner_id = card_owner_id(code.code_id)
    pkg_ids = [code.package_id] if code.package_id else []
    return PublicUserProjection(
        id=owner_id,
        revision=1,
        username=f"card-{hint.lower()}",
        displayName=f"卡密 {hint}",
        role="user",
        enabled=True,
        sceneIds=[],
        packageIds=pkg_ids,
        createdAt=now_s,
        updatedAt=now_s,
    )


def _card_to_principal(code: Any) -> Principal:
    hint = _card_hint(code)
    owner_id = card_owner_id(code.code_id)
    pkg_ids = (code.package_id,) if code.package_id else ()
    return Principal(
        user_id=owner_id,
        username=f"card-{hint.lower()}",
        role="user",
        enabled=True,
        auth_version=1,
        scene_ids=(),
        package_ids=pkg_ids,
    )


class AuthService:
    """Card-first session service for public entry; local admin is open with no accounts."""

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

    def bind_credits(self, credit_port: CdkCreditPort) -> None:
        self._credits = credit_port

    async def status(self, *, entry_mode: str = "full") -> AuthStatusResponse:
        resolved = entry_mode if entry_mode in ("full", "user-only", "cdk_only") else "full"
        return AuthStatusResponse(initialized=True, entryMode=resolved, selfSignup=False)

    async def get_user_projection(self, owner_id: str) -> PublicUserProjection:
        now_s = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        if owner_id == LOCAL_OWNER_USER_ID:
            return PublicUserProjection(
                id=LOCAL_OWNER_USER_ID,
                revision=1,
                username=LOCAL_OWNER_USERNAME,
                displayName=LOCAL_OWNER_DISPLAY_NAME,
                role="admin",
                enabled=True,
                sceneIds=[],
                packageIds=[],
                createdAt="1970-01-01T00:00:00Z",
                updatedAt="1970-01-01T00:00:00Z",
            )
        code_id = card_code_id_from_owner(owner_id)
        if code_id is not None and self._credits is not None:
            code = await self._credits.get_card_for_session(code_id)
            if code is not None:
                return _card_to_projection(code, now_s=now_s)
        raise ApiError(404, "OBJECT_NOT_FOUND", "凭证不存在或已失效")

    async def resolve_operator_subject(self, owner_id: str) -> Principal | None:
        """Resolve beneficiary and package grants; never create a session, wallet or identity."""
        code_id = card_code_id_from_owner(owner_id)
        if code_id is not None:
            package = await self._credits.active_package_for_code_id(code_id) if self._credits else None
            return Principal(owner_id, "card", "user", True, package_ids=(package,)) if package else None
        if owner_id == LOCAL_OWNER_USER_ID:
            return None
        # Conventional accounts can only be used when the deployment's identity
        # resolver recognises them. Card-only installations fail closed.
        try:
            user = await self.get_user_projection(owner_id)
        except ApiError as err:
            if err.code == "OBJECT_NOT_FOUND":
                return None
            raise
        if user.role != "user" or not user.enabled or user.id != owner_id:
            return None
        return Principal(user.id, user.username, "user", True,
                         scene_ids=tuple(user.sceneIds), package_ids=tuple(user.packageIds))

    async def _issue_card_session(self, owner_id: str, *, label: str = "cdk-session") -> tuple[str, StoredCredential]:
        now = self._clock().astimezone(timezone.utc)
        raw = new_opaque_token()
        cred = StoredCredential(
            id=str(uuid.uuid4()),
            user_id=owner_id,
            kind="session",
            token_hash=hash_token(raw),
            auth_version=1,
            label=label,
            created_at=now.isoformat().replace("+00:00", "Z"),
            expires_at=(now + _SESSION_TTL).isoformat().replace("+00:00", "Z"),
            revoked_at=None,
        )
        stored = await self._repo.issue_credential(cred)
        return raw, stored

    async def logout(self, raw_token: str | None) -> None:
        if raw_token:
            await self._repo.revoke_credential(hash_token(raw_token))

    async def revoke_card_sessions(self, owner_id: str) -> int:
        return await self._repo.revoke_credentials_for_owner(owner_id)

    async def resolve_request_credentials(
        self, request: Request
    ) -> tuple[Principal | None, Literal["none", "bearer", "cookie"], str | None]:
        """Resolve public card session credentials (Bearer or HttpOnly cookie)."""
        has_auth_header = "authorization" in request.headers
        if has_auth_header:
            header_val = request.headers.get("authorization", "")
            scheme, _, token = header_val.partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                raise ApiError(401, "AUTH_REQUIRED", "卡密凭证无效或已失效")
            raw_token = token.strip()
            source: Literal["bearer", "cookie"] = "bearer"
        else:
            cookie_token = request.cookies.get(self.session_cookie_name)
            if not cookie_token:
                return None, "none", None
            raw_token = cookie_token
            source = "cookie"

        cred = await self._repo.lookup_credential(hash_token(raw_token))
        if cred is None:
            raise ApiError(401, "AUTH_REQUIRED", "会话已失效，请重新输入卡密")
        now_s = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        if cred.revoked_at is not None or cred.expires_at <= now_s:
            raise ApiError(401, "AUTH_REQUIRED", "会话已失效，请重新输入卡密")

        code_id = card_code_id_from_owner(cred.user_id)
        if code_id is None or self._credits is None:
            raise ApiError(401, "AUTH_REQUIRED", "会话已失效，请重新输入卡密")
        code = await self._credits.get_card_for_session(code_id)
        if code is None:
            raise ApiError(401, "AUTH_REQUIRED", "卡密已失效或已作废，请重新输入卡密")
        return _card_to_principal(code), source, raw_token

    async def cdk_inspect(self, raw_code: str, *, client_ip: str | None = None) -> CdkInspectResponse:
        if self._credits is None:
            raise ApiError(503, "SERVICE_UNAVAILABLE", "积分卡密服务未就绪")
        limiter_key = f"cdk:{client_ip or 'unknown'}"
        self._limiter.enter(limiter_key)
        try:
            code, _ = await self._credits.inspect_code_for_cdk(raw_code)
            if not code.package_id:
                raise ApiError(409, "REDEEM_CODE_UNBOUND", "该卡密未绑定服务，请联系管理员重新发放")
            return CdkInspectResponse(
                known=True,
                faceValue=code.face_value_units / 100.0,
                hint=_card_hint(code),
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
            del display_name
            code, _ = await self._credits.inspect_code_for_cdk(raw_code)
            if not code.package_id:
                raise ApiError(409, "REDEEM_CODE_UNBOUND", "该卡密未绑定服务，请联系管理员重新发放")
            await self._credits.ensure_card_wallet(code)
            owner_id = card_owner_id(code.code_id)
            raw_token, _ = await self._issue_card_session(owner_id, label="cdk-session")
            now_s = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            bal = await self._credits.balance(owner_id)
            available = getattr(bal, "available", code.face_value_units / 100.0)
            return (
                CdkLoginResponse(
                    userId=owner_id,
                    cardId=code.code_id,
                    created=False,
                    faceValue=code.face_value_units / 100.0,
                    notice=f"已进入，当前可用余额 {available:g} 积分",
                    packageId=code.package_id,
                    user=_card_to_projection(code, now_s=now_s),
                ),
                raw_token,
            )
        finally:
            self._limiter.leave(limiter_key)
