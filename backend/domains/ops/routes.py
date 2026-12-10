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


_CAPABILITY_METADATA: dict[str, dict[str, Any]] = {
    "core.comfyui": {
        "label": "ComfyUI",
        "description": "执行 ComfyUI 工作流，绑定图片、音频与视频端口，支持逐项批量生成。",
        "category": "模型",
        "legacy": {"kind": "comfyui"},
        "editor": {"inputs": "bindings", "outputs": "bindings", "bindings": True},
        "result": {"renderer": "auto"},
    },
    "core.llm": {
        "label": "大语言模型",
        "description": "使用可配置的 OpenAI 兼容或自定义服务生成文本或 JSON 结构化输出。",
        "category": "模型",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "prompt": True},
        "result": {"renderer": "text"},
    },
    "core.http_request": {
        "version": "2",
        "label": "第三方接口请求",
        "description": "向固定公网 HTTP/HTTPS 地址发送 JSON 或 multipart 请求，读取状态码、响应与图片输出。",
        "category": "接口",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "editableInputs": True, "editableOutputs": False},
        "result": {"renderer": "json"},
    },
    "core.mcp_tool": {
        "label": "MCP 工具调用",
        "description": "将系统配置的 Streamable HTTP MCP 工具作为工作流步骤执行，支持异步任务轮询。",
        "category": "接口",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "editableInputs": True, "editableOutputs": False},
        "result": {"renderer": "auto"},
    },
    "core.tela": {
        "label": "Tela H3",
        "description": "通过本机 Tela CLI 执行图片与有声视频生成（fl2va/ref2va/image）。",
        "category": "模型",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "editableInputs": True, "editableOutputs": True},
        "result": {"renderer": "media"},
    },
    "core.qwen_tts": {
        "label": "Qwen3-TTS",
        "description": "通过独立 Python runner 执行 Qwen3-TTS 语音合成、声音设计与音频克隆。",
        "category": "模型",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "editableInputs": True, "editableOutputs": False},
        "result": {"renderer": "media"},
    },
    "core.code": {
        "label": "自定义代码",
        "description": "在隔离 Bun Worker 沙箱内执行确定性脚本编排、模板拼装与媒体选择计划。",
        "category": "数据",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True},
        "result": {"renderer": "auto"},
    },
}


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
        catalog = []
        for cap_id in CORE_CAPABILITY_IDS:
            meta = _CAPABILITY_METADATA.get(cap_id, {})
            catalog.append(
                {
                    "id": cap_id,
                    "version": meta.get("version", "1"),
                    "label": meta.get("label", cap_id),
                    "description": meta.get("description", cap_id),
                    "category": meta.get("category", "核心能力"),
                    "legacy": meta.get("legacy", {"kind": "capability"}),
                    "inputs": [],
                    "outputs": [],
                    "config": [],
                    "editor": meta.get("editor", {"inputs": "ports", "outputs": "ports", "editablePorts": True}),
                    "result": meta.get("result", {"renderer": "auto"}),
                }
            )
        return CapabilityCatalogResponse(revision=settings.release_id, capabilities=catalog)

    return registry
