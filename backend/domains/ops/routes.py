"""Single-source operational and runtime inspection endpoints."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from backend.contracts.registry import OperationRegistry
from backend.core.config import BackendSettings
from backend.core.db import Database
from backend.core.security import RequestContext
from backend.engine.contracts import CORE_CAPABILITY_IDS


class HealthResponse(BaseModel):
    ok: bool
    service: str


class ReadyResponse(BaseModel):
    ready: bool
    dbConfigured: bool
    dbVerified: bool
    frontendReady: bool


class RuntimeInfoResponse(BaseModel):
    releaseId: str
    architecture: str
    operationCount: int
    coreCapabilities: list[str]


class RuntimeReleaseResponse(BaseModel):
    releaseId: str
    actorId: str
    role: str


class CapabilityCatalogResponse(BaseModel):
    schemaVersion: int = 1
    revision: str
    selectionPolicy: dict[str, str] = Field(default_factory=lambda: {"sceneDifferences": "configuration-first", "sceneSpecificLogic": "core.code"})
    capabilities: list[dict[str, Any]]
    hasMore: bool = False


def register_ops_routes(
    registry: OperationRegistry,
    settings: BackendSettings,
    *,
    db: Database | None = None,
    frontend_ready: bool = False,
) -> OperationRegistry:
    """Register M0 operational endpoints onto the unified single-source OperationRegistry."""

    @registry.operation(
        op_id="health_check",
        method="GET",
        path="/api/health",
        access="public",
        summary="基础存活探针",
        response_model=HealthResponse,
        tags=("ops",),
    )
    async def health_check(_ctx: RequestContext) -> HealthResponse:
        return HealthResponse(ok=True, service="zane-aigc-backend")

    @registry.operation(
        op_id="ready_check",
        method="GET",
        path="/api/ready",
        access="public",
        summary="服务与依赖就绪状态（区分监听就绪与数据库校验状态）",
        response_model=ReadyResponse,
        tags=("ops",),
    )
    async def ready_check(_ctx: RequestContext) -> ReadyResponse:
        configured = db is not None and db.is_configured
        verified = db is not None and db.is_open
        return ReadyResponse(
            ready=True,
            dbConfigured=configured,
            dbVerified=verified,
            frontendReady=frontend_ready,
        )

    @registry.operation(
        op_id="get_runtime_info",
        method="GET",
        path="/api/v1/system/runtime-info",
        access="admin",
        mcp_tool="get_runtime_info",
        summary="读取管理员运行架构与核心能力清单",
        response_model=RuntimeInfoResponse,
        tags=("ops",),
    )
    async def get_runtime_info(_ctx: RequestContext) -> RuntimeInfoResponse:
        return RuntimeInfoResponse(
            releaseId=settings.release_id,
            architecture="python-fastapi-pg-m0",
            operationCount=len(registry.operations),
            coreCapabilities=list(CORE_CAPABILITY_IDS),
        )

    @registry.operation(
        op_id="get_runtime_release",
        method="GET",
        path="/api/v1/self/runtime-release",
        access="authenticated",
        mcp_tool="get_runtime_release",
        summary="读取当前已认证身份可见的源码发布版本",
        response_model=RuntimeReleaseResponse,
        tags=("ops",),
    )
    async def get_runtime_release(ctx: RequestContext) -> RuntimeReleaseResponse:
        assert ctx.principal is not None
        return RuntimeReleaseResponse(
            releaseId=settings.release_id,
            actorId=ctx.principal.user_id,
            role=ctx.principal.role,
        )

    @registry.operation(
        op_id="list_capabilities",
        method="GET",
        path="/api/v1/capabilities",
        access="admin",
        summary="只读列出 7 大核心能力目录（供工作台设计器加载）",
        response_model=CapabilityCatalogResponse,
        tags=("ops",),
    )
    async def list_capabilities(_ctx: RequestContext) -> CapabilityCatalogResponse:
        catalog = [
            {
                "id": cap_id,
                "version": "1",
                "label": cap_id,
                "description": cap_id,
                "category": "核心能力",
                "legacy": {"kind": "capability"},
                "inputs": [],
                "outputs": [],
                "config": [],
                "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True},
                "result": {"renderer": "auto"},
            }
            for cap_id in CORE_CAPABILITY_IDS
        ]
        return CapabilityCatalogResponse(revision=settings.release_id, capabilities=catalog)

    return registry
