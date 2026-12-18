"""Pydantic schemas for auth, users, sessions, API tokens, and CDK login."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AuthStatusResponse(BaseModel):
    initialized: bool
    entryMode: Literal["full", "user-only", "cdk_only"] = "full"
    selfSignup: bool = False


class SetupAdminRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    userId: str | None = Field(default=None, min_length=1, max_length=64)
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-z0-9_.-]{3,64}$")
    displayName: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=10, max_length=256)
    role: Literal["admin"] = "admin"


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class PublicUserProjection(BaseModel):
    id: str
    revision: int
    username: str
    displayName: str
    role: Literal["admin", "user"]
    enabled: bool
    sceneIds: list[str]
    packageIds: list[str]
    createdAt: str
    updatedAt: str


class UserMutationResponse(PublicUserProjection):
    user: PublicUserProjection | None = None


class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    password: str = Field(min_length=6, max_length=256)


class SessionUserResponse(BaseModel):
    user: PublicUserProjection


class LogoutResponse(BaseModel):
    loggedOut: bool = True


class CreateApiTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="api-token", min_length=1, max_length=80)
    tokenId: str | None = Field(default=None, min_length=1, max_length=128)


class CreateApiTokenResponse(BaseModel):
    token: str
    id: str
    name: str
    expiresAt: str


class ApiTokenItem(BaseModel):
    id: str
    name: str
    createdAt: str
    expiresAt: str
    revoked: bool
    revision: int = 1


class ApiTokenListResponse(BaseModel):
    items: list[ApiTokenItem]
    nextCursor: str | None = None
    hasMore: bool = False


class RevokeTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(default=1, ge=0)


class CreateUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    userId: str | None = Field(default=None, min_length=1, max_length=128)
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-z0-9_.-]{3,64}$")
    displayName: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=6, max_length=256)
    role: Literal["admin", "user"] = "user"
    enabled: bool = True
    sceneIds: list[str] = Field(default_factory=list)
    packageIds: list[str] = Field(default_factory=list)


class UpdateUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    displayName: str | None = Field(default=None, min_length=1, max_length=100)
    role: Literal["admin", "user"] | None = None
    enabled: bool | None = None
    password: str | None = Field(default=None, min_length=6, max_length=256)
    sceneIds: list[str] | None = None
    packageIds: list[str] | None = None


class UserListResponse(BaseModel):
    items: list[PublicUserProjection]
    nextCursor: str | None = None
    hasMore: bool = False


class CdkInspectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=8, max_length=128)


class CdkInspectResponse(BaseModel):
    known: bool
    faceValue: float
    hint: str
    packageId: str | None = None


class CdkLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=8, max_length=128)
    displayName: str | None = Field(default=None, max_length=40)


class CdkLoginResponse(BaseModel):
    userId: str
    cardId: str
    created: bool
    faceValue: float
    notice: str
    packageId: str | None = None
    user: PublicUserProjection | None = None
