"""Single-source routes for system settings parity and ComfyUI admin proxy."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, RootModel

from backend.contracts.registry import OperationRegistry
from backend.core.errors import ApiError
from backend.core.security import RequestContext


def _parse_int_query(q: dict[str, str], name: str, *, default: int, minimum: int, maximum: int) -> int:
    raw = q.get(name)
    if raw is None or raw == "":
        return default
    try:
        val = int(raw)
    except ValueError as exc:
        raise ApiError(400, "INVALID_REQUEST", f"{name} 必须为整数") from exc
    return max(minimum, min(maximum, val))


class _AnyDictResponse(BaseModel):
    model_config = ConfigDict(extra="allow")


class _AnyListResponse(RootModel[list[dict[str, Any]]]):
    pass

from .system_service import (
    ConnectionSettingsUpdate,
    DeleteWithRevisionRequest,
    DirectLlmCreateRequest,
    DirectLlmUpdateRequest,
    LocalExportUpdateRequest,
    McpServerCreateRequest,
    McpServerUpdateRequest,
    NotificationWebhookUpdateRequest,
    SystemSettingsService,
    TaskConcurrencyUpdateRequest,
    TelaUpdateRequest,
)
from .models import AudioCppAsrUpdateRequest, AudioCppTtsUpdateRequest, BlenderUpdateRequest, MusicUpdateRequest, VideoPostprocUpdateRequest


def register_system_settings_routes(registry: OperationRegistry, service: SystemSettingsService) -> None:
    """Register admin-only settings parity and ComfyUI proxy endpoints onto OperationRegistry."""

    @registry.operation(
        op_id="get_connection_settings",
        method="GET",
        path="/api/settings",
        access="admin",
        summary="读取 ComfyUI 与工作目录基础连接设置",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def get_connection_settings(_ctx: RequestContext) -> dict[str, Any]:
        return await service.get_connections()

    @registry.operation(
        op_id="put_connection_settings",
        method="PUT",
        path="/api/settings",
        access="admin",
        summary="保存 ComfyUI 与工作目录基础连接设置",
        request_model=ConnectionSettingsUpdate,
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def put_connection_settings(_ctx: RequestContext, body: ConnectionSettingsUpdate) -> dict[str, Any]:
        return await service.put_connections(body)

    @registry.operation(
        op_id="check_integrations",
        method="POST",
        path="/api/integrations/check",
        access="admin",
        summary="探测已配置的外部连接器连通状态",
        response_model=_AnyListResponse,
        tags=("settings",),
    )
    async def check_integrations(_ctx: RequestContext) -> list[dict[str, Any]]:
        return await service.check_integrations()

    @registry.operation(
        op_id="get_audiocpp_tts_settings", method="GET", path="/api/v1/settings/audiocpp-tts",
        access="admin", mcp_tool="get_audiocpp_tts_settings",
        summary="读取本机 audio.cpp TTS 设置并探测 CLI 版本（不加载模型）",
        response_model=_AnyDictResponse, tags=("settings",),
    )
    async def get_audiocpp_tts_settings(_ctx: RequestContext) -> dict[str, Any]:
        return await service.get_audiocpp_tts()

    @registry.operation(
        op_id="patch_audiocpp_tts_settings", method="PATCH", path="/api/v1/settings/audiocpp-tts",
        access="admin", mcp_tool="update_audiocpp_tts_settings", idempotency="revision_cas",
        summary="按 revision 乐观锁保存本机 audio.cpp TTS 配置",
        request_model=AudioCppTtsUpdateRequest, response_model=_AnyDictResponse, tags=("settings",),
    )
    async def patch_audiocpp_tts_settings(_ctx: RequestContext, body: AudioCppTtsUpdateRequest) -> dict[str, Any]:
        return await service.update_audiocpp_tts(body)

    @registry.operation(
        op_id="check_audiocpp_tts_settings", method="POST", path="/api/v1/settings/audiocpp-tts/check",
        access="admin", mcp_tool="check_audiocpp_tts_settings",
        summary="只读检查 audio.cpp CLI 版本与 TTS 模型文件（VoxCPM2 / Ming3，不加载模型）",
        response_model=_AnyDictResponse, tags=("settings",),
    )
    async def check_audiocpp_tts_settings(_ctx: RequestContext) -> dict[str, Any]:
        return await service.check_audiocpp_tts()

    @registry.operation(
        op_id="get_audiocpp_asr_settings", method="GET", path="/api/v1/settings/audiocpp-asr",
        access="admin", mcp_tool="get_audiocpp_asr_settings",
        summary="读取本机 audio.cpp ASR 设置并探测 CLI 版本（不加载模型）",
        response_model=_AnyDictResponse, tags=("settings",),
    )
    async def get_audiocpp_asr_settings(_ctx: RequestContext) -> dict[str, Any]:
        return await service.get_audiocpp_asr()

    @registry.operation(
        op_id="patch_audiocpp_asr_settings", method="PATCH", path="/api/v1/settings/audiocpp-asr",
        access="admin", mcp_tool="update_audiocpp_asr_settings", idempotency="revision_cas",
        summary="按 revision 乐观锁保存本机 audio.cpp ASR 配置",
        request_model=AudioCppAsrUpdateRequest, response_model=_AnyDictResponse, tags=("settings",),
    )
    async def patch_audiocpp_asr_settings(_ctx: RequestContext, body: AudioCppAsrUpdateRequest) -> dict[str, Any]:
        return await service.update_audiocpp_asr(body)

    @registry.operation(
        op_id="check_audiocpp_asr_settings", method="POST", path="/api/v1/settings/audiocpp-asr/check",
        access="admin", mcp_tool="check_audiocpp_asr_settings",
        summary="只读检查 audio.cpp CLI 版本与 ASR 模型文件（不加载模型）",
        response_model=_AnyDictResponse, tags=("settings",),
    )
    async def check_audiocpp_asr_settings(_ctx: RequestContext) -> dict[str, Any]:
        return await service.check_audiocpp_asr()

    @registry.operation(
        op_id="get_music_settings",
        method="GET",
        path="/api/v1/settings/music",
        access="admin",
        mcp_tool="get_music_settings",
        summary="读取本机 audio.cpp (ACE-Step 1.5) 音乐生成配置",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def get_music_settings(_ctx: RequestContext) -> dict[str, Any]:
        return await service.get_music()

    @registry.operation(
        op_id="patch_music_settings",
        method="PATCH",
        path="/api/v1/settings/music",
        access="admin",
        mcp_tool="update_music_settings",
        idempotency="revision_cas",
        summary="按 revision 乐观锁保存本机 audio.cpp 音乐生成配置",
        request_model=MusicUpdateRequest,
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def patch_music_settings(_ctx: RequestContext, body: MusicUpdateRequest) -> dict[str, Any]:
        return await service.update_music(body)

    @registry.operation(
        op_id="check_music_settings",
        method="POST",
        path="/api/v1/settings/music/check",
        access="admin",
        mcp_tool="check_music_settings",
        summary="只读检查 audio.cpp CLI 版本与 ACE-Step 模型路径是否就绪（不加载模型）",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def check_music_settings(_ctx: RequestContext) -> dict[str, Any]:
        return await service.check_music()

    @registry.operation(
        op_id="get_blender_settings",
        method="GET",
        path="/api/v1/settings/blender",
        access="admin",
        mcp_tool="get_blender_settings",
        summary="读取本机无头 Blender 白模预演配置",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def get_blender_settings(_ctx: RequestContext) -> dict[str, Any]:
        return await service.get_blender()

    @registry.operation(
        op_id="patch_blender_settings",
        method="PATCH",
        path="/api/v1/settings/blender",
        access="admin",
        mcp_tool="update_blender_settings",
        idempotency="revision_cas",
        summary="按 revision 乐观锁保存本机 Blender 白模预演配置",
        request_model=BlenderUpdateRequest,
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def patch_blender_settings(_ctx: RequestContext, body: BlenderUpdateRequest) -> dict[str, Any]:
        return await service.update_blender(body)

    @registry.operation(
        op_id="check_blender_settings",
        method="POST",
        path="/api/v1/settings/blender/check",
        access="admin",
        mcp_tool="check_blender_settings",
        summary="只读检查本机 Blender 版本与预演模板脚本是否就绪",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def check_blender_settings(_ctx: RequestContext) -> dict[str, Any]:
        return await service.check_blender()

    @registry.operation(
        op_id="get_tela_settings",
        method="GET",
        path="/api/v1/settings/tela",
        access="admin",
        summary="读取 Tela H3 配置",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def get_tela_settings(_ctx: RequestContext) -> dict[str, Any]:
        return await service.get_tela()

    @registry.operation(
        op_id="patch_tela_settings",
        method="PATCH",
        path="/api/v1/settings/tela",
        access="admin",
        idempotency="revision_cas",
        summary="按 revision 乐观锁保存 Tela H3 配置",
        request_model=TelaUpdateRequest,
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def patch_tela_settings(_ctx: RequestContext, body: TelaUpdateRequest) -> dict[str, Any]:
        return await service.update_tela(body)

    @registry.operation(
        op_id="check_tela_settings",
        method="POST",
        path="/api/v1/settings/tela/check",
        access="admin",
        summary="检验 Tela CLI 与模型目录就绪状态",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def check_tela_settings(_ctx: RequestContext) -> dict[str, Any]:
        return await service.check_tela()

    @registry.operation(
        op_id="get_video_postproc_settings",
        method="GET",
        path="/api/v1/settings/video-postproc",
        access="admin",
        summary="读取视频后处理（RIFE + Tela RelayVSR）配置",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def get_video_postproc_settings(_ctx: RequestContext) -> dict[str, Any]:
        return await service.get_video_postproc()

    @registry.operation(
        op_id="patch_video_postproc_settings",
        method="PATCH",
        path="/api/v1/settings/video-postproc",
        access="admin",
        idempotency="revision_cas",
        summary="按 revision 乐观锁保存视频后处理配置",
        request_model=VideoPostprocUpdateRequest,
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def patch_video_postproc_settings(_ctx: RequestContext, body: VideoPostprocUpdateRequest) -> dict[str, Any]:
        return await service.update_video_postproc(body)

    @registry.operation(
        op_id="check_video_postproc_readiness",
        method="POST",
        path="/api/v1/settings/video-postproc/check",
        access="admin",
        summary="只读检查 RIFE、RelayVSR 权重、Tela 可执行文件与版本（不启动推理）",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def check_video_postproc_readiness(_ctx: RequestContext) -> dict[str, Any]:
        return await service.check_video_postproc()

    @registry.operation(
        op_id="list_tela_models",
        method="GET",
        path="/api/v1/settings/tela/models",
        access="admin",
        summary="列举 Tela 模型目录文件",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def list_tela_models(ctx: RequestContext) -> dict[str, Any]:
        q = dict(ctx.query_params)
        directory = q.get("directory", "diffusion_models")
        offset = _parse_int_query(q, "offset", default=0, minimum=0, maximum=100_000)
        limit = _parse_int_query(q, "limit", default=100, minimum=1, maximum=200)
        return await service.list_tela_models(directory, offset=offset, limit=limit)

    @registry.operation(
        op_id="get_task_concurrency",
        method="GET",
        path="/api/v1/settings/task-concurrency",
        access="admin",
        summary="读取任务并发上限配置",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def get_task_concurrency(_ctx: RequestContext) -> dict[str, Any]:
        return await service.get_task_concurrency()

    @registry.operation(
        op_id="patch_task_concurrency",
        method="PATCH",
        path="/api/v1/settings/task-concurrency",
        access="admin",
        idempotency="revision_cas",
        summary="按 revision 乐观锁更新并发上限并热生效至调度器",
        request_model=TaskConcurrencyUpdateRequest,
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def patch_task_concurrency(_ctx: RequestContext, body: TaskConcurrencyUpdateRequest) -> dict[str, Any]:
        return await service.update_task_concurrency(body)

    @registry.operation(
        op_id="get_local_export_settings",
        method="GET",
        path="/api/v1/settings/local-export",
        access="admin",
        summary="读取受控本地导出根目录配置",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def get_local_export_settings(_ctx: RequestContext) -> dict[str, Any]:
        return await service.get_local_export()

    @registry.operation(
        op_id="patch_local_export_settings",
        method="PATCH",
        path="/api/v1/settings/local-export",
        access="admin",
        idempotency="revision_cas",
        summary="按 revision 乐观锁保存受控本地导出根目录",
        request_model=LocalExportUpdateRequest,
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def patch_local_export_settings(_ctx: RequestContext, body: LocalExportUpdateRequest) -> dict[str, Any]:
        return await service.update_local_export(body)

    @registry.operation(
        op_id="get_notification_webhook",
        method="GET",
        path="/api/v1/settings/notification-webhook",
        access="admin",
        summary="读取脱敏后的通知 Webhook 配置",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def get_notification_webhook(_ctx: RequestContext) -> dict[str, Any]:
        return await service.get_webhook()

    @registry.operation(
        op_id="patch_notification_webhook",
        method="PATCH",
        path="/api/v1/settings/notification-webhook",
        access="admin",
        idempotency="revision_cas",
        summary="按 revision 乐观锁更新通知 Webhook（url 支持三态）",
        request_model=NotificationWebhookUpdateRequest,
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def patch_notification_webhook(_ctx: RequestContext, body: NotificationWebhookUpdateRequest) -> dict[str, Any]:
        return await service.update_webhook(body)

    @registry.operation(
        op_id="test_notification_webhook",
        method="POST",
        path="/api/v1/settings/notification-webhook/test",
        access="admin",
        summary="发送 Webhook 连通测试请求",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def test_notification_webhook(_ctx: RequestContext) -> dict[str, Any]:
        return await service.test_webhook()

    @registry.operation(
        op_id="list_direct_llm_providers",
        method="GET",
        path="/api/v1/settings/direct-llm/providers",
        access="admin",
        summary="列出 Direct LLM 模型提供商配置（密钥仅返回掩码）",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def list_direct_llm_providers(ctx: RequestContext) -> dict[str, Any]:
        q = dict(ctx.query_params)
        limit = _parse_int_query(q, "limit", default=50, minimum=1, maximum=100)
        return await service.list_direct_llm(limit=limit, q=q.get("q", ""))

    @registry.operation(
        op_id="create_direct_llm_provider",
        method="POST",
        path="/api/v1/settings/direct-llm/providers",
        access="admin",
        summary="创建 Direct LLM 提供商",
        request_model=DirectLlmCreateRequest,
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def create_direct_llm_provider(_ctx: RequestContext, body: DirectLlmCreateRequest) -> dict[str, Any]:
        return await service.create_direct_llm(body)

    @registry.operation(
        op_id="update_direct_llm_provider",
        method="PATCH",
        path="/api/v1/settings/direct-llm/providers/{provider_id}",
        access="admin",
        idempotency="revision_cas",
        summary="按 revision 乐观锁更新 Direct LLM 提供商（apiKey 支持三态）",
        request_model=DirectLlmUpdateRequest,
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def update_direct_llm_provider(ctx: RequestContext, body: DirectLlmUpdateRequest) -> dict[str, Any]:
        return await service.update_direct_llm(ctx.path_params["provider_id"], body)

    @registry.operation(
        op_id="delete_direct_llm_provider",
        method="DELETE",
        path="/api/v1/settings/direct-llm/providers/{provider_id}",
        access="admin",
        idempotency="revision_cas",
        summary="按 revision 乐观锁删除 Direct LLM 提供商",
        request_model=DeleteWithRevisionRequest,
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def delete_direct_llm_provider(ctx: RequestContext, body: DeleteWithRevisionRequest) -> dict[str, Any]:
        return await service.delete_direct_llm(ctx.path_params["provider_id"], body.revision)

    @registry.operation(
        op_id="query_direct_llm_models",
        method="POST",
        path="/api/v1/settings/direct-llm/providers/{provider_id}/models",
        access="admin",
        summary="向上游提供商只读探测模型列表并缓存",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def query_direct_llm_models(ctx: RequestContext) -> dict[str, Any]:
        return await service.query_direct_llm_models(ctx.path_params["provider_id"])

    @registry.operation(
        op_id="list_mcp_servers",
        method="GET",
        path="/api/v1/settings/mcp-servers",
        access="admin",
        summary="列出已配置的系统 MCP 服务",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def list_mcp_servers(ctx: RequestContext) -> dict[str, Any]:
        q = dict(ctx.query_params)
        limit = _parse_int_query(q, "limit", default=50, minimum=1, maximum=100)
        return await service.list_mcp_servers(limit=limit, q=q.get("q", ""))

    @registry.operation(
        op_id="get_mcp_server",
        method="GET",
        path="/api/v1/settings/mcp-servers/{server_id}",
        access="admin",
        summary="读取单个 MCP 服务详情",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def get_mcp_server(ctx: RequestContext) -> dict[str, Any]:
        return await service.get_mcp_server(ctx.path_params["server_id"])

    @registry.operation(
        op_id="create_mcp_server",
        method="POST",
        path="/api/v1/settings/mcp-servers",
        access="admin",
        summary="创建系统 MCP 服务",
        request_model=McpServerCreateRequest,
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def create_mcp_server(_ctx: RequestContext, body: McpServerCreateRequest) -> dict[str, Any]:
        return await service.create_mcp_server(body)

    @registry.operation(
        op_id="update_mcp_server",
        method="PATCH",
        path="/api/v1/settings/mcp-servers/{server_id}",
        access="admin",
        idempotency="revision_cas",
        summary="按 revision 乐观锁更新 MCP 服务",
        request_model=McpServerUpdateRequest,
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def update_mcp_server(ctx: RequestContext, body: McpServerUpdateRequest) -> dict[str, Any]:
        return await service.update_mcp_server(ctx.path_params["server_id"], body)

    @registry.operation(
        op_id="delete_mcp_server",
        method="DELETE",
        path="/api/v1/settings/mcp-servers/{server_id}",
        access="admin",
        idempotency="revision_cas",
        summary="按 revision 乐观锁删除 MCP 服务",
        request_model=DeleteWithRevisionRequest,
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def delete_mcp_server(ctx: RequestContext, body: DeleteWithRevisionRequest) -> dict[str, Any]:
        return await service.delete_mcp_server(ctx.path_params["server_id"], body.revision)

    @registry.operation(
        op_id="discover_mcp_tools",
        method="POST",
        path="/api/v1/settings/mcp-servers/{server_id}/tools",
        access="admin",
        summary="发现外部 MCP 服务工具清单",
        response_model=_AnyDictResponse,
        tags=("settings",),
    )
    async def discover_mcp_tools(ctx: RequestContext) -> dict[str, Any]:
        return await service.discover_mcp_tools(ctx.path_params["server_id"])

    # ---- ComfyUI Admin Proxy (/api/comfyui/*) ----
    @registry.operation(
        op_id="list_comfyui_workflows",
        method="GET",
        path="/api/comfyui/workflows",
        access="admin",
        summary="列举 ComfyUI 工作流列表",
        response_model=_AnyListResponse,
        tags=("comfyui",),
    )
    async def list_comfyui_workflows(_ctx: RequestContext) -> list[dict[str, Any]]:
        return await service.comfyui_workflows()

    @registry.operation(
        op_id="get_comfyui_workflow",
        method="GET",
        path="/api/comfyui/workflow",
        access="admin",
        summary="读取 ComfyUI 指定工作流 JSON",
        response_model=_AnyDictResponse,
        tags=("comfyui",),
    )
    async def get_comfyui_workflow(ctx: RequestContext) -> dict[str, Any]:
        q = dict(ctx.query_params)
        return await service.comfyui_workflow_detail(q.get("filename", ""))

    @registry.operation(
        op_id="get_comfyui_node_info",
        method="GET",
        path="/api/comfyui/node-info",
        access="admin",
        summary="读取 ComfyUI 节点定义信息",
        response_model=_AnyDictResponse,
        tags=("comfyui",),
    )
    async def get_comfyui_node_info(ctx: RequestContext) -> dict[str, Any]:
        q = dict(ctx.query_params)
        return await service.comfyui_node_info(q.get("type", ""))

    @registry.operation(
        op_id="upload_comfyui_image",
        method="POST",
        path="/api/comfyui/upload-image",
        access="admin",
        summary="向 ComfyUI 上传参考图片",
        response_model=_AnyDictResponse,
        accept_raw_body=True,
        tags=("comfyui",),
    )
    async def upload_comfyui_image(ctx: RequestContext) -> dict[str, Any]:
        return await service.comfyui_upload(
            "image",
            raw_bytes=ctx.raw_body or b"",
            file_name=ctx.file_name_header or "image.png",
            mime_type=ctx.content_type or "image/png",
        )

    @registry.operation(
        op_id="upload_comfyui_audio",
        method="POST",
        path="/api/comfyui/upload-audio",
        access="admin",
        summary="向 ComfyUI 上传参考音频",
        response_model=_AnyDictResponse,
        accept_raw_body=True,
        tags=("comfyui",),
    )
    async def upload_comfyui_audio(ctx: RequestContext) -> dict[str, Any]:
        return await service.comfyui_upload(
            "audio",
            raw_bytes=ctx.raw_body or b"",
            file_name=ctx.file_name_header or "audio.wav",
            mime_type=ctx.content_type or "audio/wav",
        )
