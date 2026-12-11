"""Single-source HTTP + MCP routes for scenes, versions, presets, user drafts, and task drafts."""
from __future__ import annotations

from backend.contracts.registry import OperationRegistry
from backend.core.errors import ApiError
from backend.core.security import RequestContext

from .models import (
    AvailableSceneDetailResponse,
    AvailableSceneListResponse,
    CreateOptionPresetRequest,
    CreateSceneRequest,
    DeleteDraftResponse,
    DeleteOptionPresetResponse,
    DeleteSceneResponse,
    DraftFavoriteRequest,
    OptionPresetListResponse,
    OptionPresetResponse,
    PublishSceneRequest,
    PublishSceneResponse,
    SaveTaskDraftRequest,
    SaveUserDraftRequest,
    SceneDetailResponse,
    SceneDiffResponse,
    SceneDraftDiffPageResponse,
    SceneDraftDiffValuePageResponse,
    SceneListResponse,
    SceneVersionDetailResponse,
    SceneVersionListResponse,
    TaskDraftEnvelopeResponse,
    TaskDraftItem,
    TaskDraftListResponse,
    UpdateOptionPresetRequest,
    UpdateSceneRequest,
    UserDraftEnvelopeResponse,
    UserDraftItem,
    UserDraftListResponse,
    WorkspaceEnvelopeResponse,
    WorkspaceMergeRequest,
    WorkspaceStatusResponse,
)
from .service import SceneService


def _parse_int_param(query: dict[str, str], name: str, *, default: int | None = None, required: bool = False) -> int | None:
    raw = query.get(name)
    if raw is None:
        if required:
            raise ApiError(400, "INVALID_REQUEST", f"缺少参数 {name}")
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ApiError(400, "INVALID_REQUEST", f"{name} 必须为整数") from exc


def register_scene_routes(registry: OperationRegistry, service: SceneService) -> None:
    """Register admin and user-portal scene, preset, and draft operations onto OperationRegistry."""

    @registry.operation(
        op_id="list_scenes",
        method="GET",
        path="/api/v1/scenes",
        access="admin",
        mcp_tool="list_scenes",
        summary="分页列出管理端场景草稿",
        response_model=SceneListResponse,
        tags=("scenes",),
    )
    async def list_scenes(ctx: RequestContext) -> SceneListResponse:
        q = dict(ctx.query_params)
        limit = _parse_int_param(q, "limit", default=20)
        assert limit is not None
        return await service.list_scenes(limit=limit, cursor=q.get("cursor"))

    @registry.operation(
        op_id="create_scene",
        method="POST",
        path="/api/v1/scenes",
        access="admin",
        mcp_tool="create_scene",
        idempotency="client_id",
        summary="创建独立场景草稿（行级 revision=1）",
        request_model=CreateSceneRequest,
        response_model=SceneDetailResponse,
        tags=("scenes",),
    )
    async def create_scene(_ctx: RequestContext, body: CreateSceneRequest) -> SceneDetailResponse:
        return await service.create_scene(body)

    @registry.operation(
        op_id="get_scene",
        method="GET",
        path="/api/v1/scenes/{scene_id}",
        access="admin",
        mcp_tool="get_scene",
        summary="读取场景草稿详情、缺失预设提示与已发布版本列表",
        response_model=SceneDetailResponse,
        tags=("scenes",),
    )
    async def get_scene(ctx: RequestContext) -> SceneDetailResponse:
        return await service.get_scene(ctx.path_params["scene_id"])

    @registry.operation(
        op_id="update_scene",
        method="PATCH",
        path="/api/v1/scenes/{scene_id}",
        access="admin",
        mcp_tool="update_scene",
        idempotency="revision_cas",
        summary="按行级 revision 乐观锁更新场景草稿（不影响其他场景）",
        request_model=UpdateSceneRequest,
        response_model=SceneDetailResponse,
        tags=("scenes",),
    )
    async def update_scene(ctx: RequestContext, body: UpdateSceneRequest) -> SceneDetailResponse:
        return await service.update_scene(ctx.path_params["scene_id"], body)

    @registry.operation(
        op_id="delete_scene",
        method="DELETE",
        path="/api/v1/scenes/{scene_id}",
        access="admin",
        mcp_tool="delete_scene",
        idempotency="revision_cas",
        summary="按行级 revision 乐观锁删除场景",
        response_model=DeleteSceneResponse,
        tags=("scenes",),
    )
    async def delete_scene(ctx: RequestContext) -> DeleteSceneResponse:
        q = dict(ctx.query_params)
        rev = _parse_int_param(q, "revision", required=True)
        assert rev is not None
        return await service.delete_scene(ctx.path_params["scene_id"], revision=rev)

    @registry.operation(
        op_id="publish_scene",
        method="POST",
        path="/api/v1/scenes/{scene_id}/publish",
        access="admin",
        mcp_tool="publish_scene",
        idempotency="client_id",
        summary="按 publicationId 幂等发布不可变场景版本快照",
        request_model=PublishSceneRequest,
        response_model=PublishSceneResponse,
        tags=("scenes",),
    )
    async def publish_scene(ctx: RequestContext, body: PublishSceneRequest) -> PublishSceneResponse:
        actor = ctx.principal.user_id if ctx.principal else None
        return await service.publish_scene(ctx.path_params["scene_id"], body, actor_id=actor)

    @registry.operation(
        op_id="list_scene_versions",
        method="GET",
        path="/api/v1/scenes/{scene_id}/versions",
        access="admin",
        mcp_tool="list_scene_versions",
        summary="分页查询场景不可变发布版本历史",
        response_model=SceneVersionListResponse,
        tags=("scenes",),
    )
    async def list_scene_versions(ctx: RequestContext) -> SceneVersionListResponse:
        q = dict(ctx.query_params)
        limit = _parse_int_param(q, "limit", default=20)
        assert limit is not None
        return await service.list_versions(ctx.path_params["scene_id"], limit=limit, cursor=q.get("cursor"))

    @registry.operation(
        op_id="get_scene_version",
        method="GET",
        path="/api/v1/scenes/{scene_id}/versions/{version}",
        access="admin",
        mcp_tool="get_scene_version",
        summary="读取指定不可变场景发布版本快照",
        response_model=SceneVersionDetailResponse,
        tags=("scenes",),
    )
    async def get_scene_version(ctx: RequestContext) -> SceneVersionDetailResponse:
        try:
            ver = int(ctx.path_params["version"])
        except ValueError as exc:
            raise ApiError(400, "INVALID_REQUEST", "version 必须为整数") from exc
        return await service.get_version(ctx.path_params["scene_id"], ver)

    @registry.operation(
        op_id="diff_scene",
        method="GET",
        path="/api/v1/scenes/{scene_id}/diff",
        access="admin",
        mcp_tool="diff_scene",
        summary="对比场景草稿与已发布快照差异",
        response_model=SceneDiffResponse,
        tags=("scenes",),
    )
    async def diff_scene(ctx: RequestContext) -> SceneDiffResponse:
        q = dict(ctx.query_params)
        target_ver = _parse_int_param(q, "version", default=None)
        return await service.diff_scene(ctx.path_params["scene_id"], target_version=target_ver)

    @registry.operation(
        op_id="diff_scene_draft_page_compat",
        method="GET",
        path="/api/v1/scenes/{scene_id}/draft/diff",
        access="admin",
        summary="前端差异预览：对比场景草稿与基线发布的分页结构化差异",
        response_model=SceneDraftDiffPageResponse,
        tags=("scenes",),
    )
    async def diff_scene_draft_page_compat(ctx: RequestContext) -> SceneDraftDiffPageResponse:
        q = dict(ctx.query_params)
        limit = _parse_int_param(q, "limit", default=50)
        value_limit = _parse_int_param(q, "valueLimit", default=4096)
        assert limit is not None and value_limit is not None
        return await service.diff_scene_draft_page(
            ctx.path_params["scene_id"],
            cursor=q.get("cursor"),
            limit=limit,
            value_limit=value_limit,
        )

    @registry.operation(
        op_id="diff_scene_draft_value_compat",
        method="GET",
        path="/api/v1/scenes/{scene_id}/draft/diff/value",
        access="admin",
        summary="前端差异预览：按需读取单条差异大值切片",
        response_model=SceneDraftDiffValuePageResponse,
        tags=("scenes",),
    )
    async def diff_scene_draft_value_compat(ctx: RequestContext) -> SceneDraftDiffValuePageResponse:
        q = dict(ctx.query_params)
        revision = q.get("revision", "")
        change_id = q.get("changeId", "")
        side = q.get("side", "after")
        offset = _parse_int_param(q, "offset", default=0)
        limit = _parse_int_param(q, "limit", default=16384)
        assert offset is not None and limit is not None
        if side not in ("before", "after"):
            raise ApiError(400, "INVALID_REQUEST", "side 必须为 before 或 after")
        return await service.diff_scene_draft_value(
            ctx.path_params["scene_id"],
            revision=revision,
            change_id=change_id,
            side=side,  # type: ignore[arg-type]
            offset=offset,
            limit=limit,
        )

    @registry.operation(
        op_id="list_option_presets",
        method="GET",
        path="/api/v1/option-presets",
        access="admin",
        mcp_tool="list_option_presets",
        summary="列出全部选项预设",
        response_model=OptionPresetListResponse,
        tags=("scenes",),
    )
    async def list_option_presets(_ctx: RequestContext) -> OptionPresetListResponse:
        return await service.list_presets()

    @registry.operation(
        op_id="create_option_preset",
        method="POST",
        path="/api/v1/option-presets",
        access="admin",
        mcp_tool="create_option_preset",
        idempotency="client_id",
        summary="创建选项预设",
        request_model=CreateOptionPresetRequest,
        response_model=OptionPresetResponse,
        tags=("scenes",),
    )
    async def create_option_preset(_ctx: RequestContext, body: CreateOptionPresetRequest) -> OptionPresetResponse:
        return await service.create_preset(body)

    @registry.operation(
        op_id="get_option_preset",
        method="GET",
        path="/api/v1/option-presets/{preset_id}",
        access="admin",
        mcp_tool="get_option_preset",
        summary="读取单个选项预设",
        response_model=OptionPresetResponse,
        tags=("scenes",),
    )
    async def get_option_preset(ctx: RequestContext) -> OptionPresetResponse:
        return await service.get_preset(ctx.path_params["preset_id"])

    @registry.operation(
        op_id="update_option_preset",
        method="PATCH",
        path="/api/v1/option-presets/{preset_id}",
        access="admin",
        mcp_tool="update_option_preset",
        idempotency="revision_cas",
        summary="按 revision 乐观锁更新选项预设（不影响已发布快照）",
        request_model=UpdateOptionPresetRequest,
        response_model=OptionPresetResponse,
        tags=("scenes",),
    )
    async def update_option_preset(ctx: RequestContext, body: UpdateOptionPresetRequest) -> OptionPresetResponse:
        return await service.update_preset(ctx.path_params["preset_id"], body)

    @registry.operation(
        op_id="delete_option_preset",
        method="DELETE",
        path="/api/v1/option-presets/{preset_id}",
        access="admin",
        mcp_tool="delete_option_preset",
        idempotency="revision_cas",
        summary="按 revision 乐观锁删除选项预设（被草稿引用时返回 409）",
        response_model=DeleteOptionPresetResponse,
        tags=("scenes",),
    )
    async def delete_option_preset(ctx: RequestContext) -> DeleteOptionPresetResponse:
        q = dict(ctx.query_params)
        rev = _parse_int_param(q, "revision", required=True)
        assert rev is not None
        return await service.delete_preset(ctx.path_params["preset_id"], revision=rev)

    @registry.operation(
        op_id="list_task_drafts",
        method="GET",
        path="/api/v1/task-drafts",
        access="admin",
        mcp_tool="list_task_drafts",
        summary="分页列出管理端任务草稿（收藏置顶）",
        response_model=TaskDraftListResponse,
        tags=("scenes",),
    )
    async def list_task_drafts(ctx: RequestContext) -> TaskDraftListResponse:
        q = dict(ctx.query_params)
        limit = _parse_int_param(q, "limit", default=20)
        assert limit is not None
        return await service.list_task_drafts(limit=limit, cursor=q.get("cursor"))

    @registry.operation(
        op_id="save_task_draft",
        method="POST",
        path="/api/v1/task-drafts",
        access="admin",
        mcp_tool="save_task_draft",
        idempotency="revision_cas",
        summary="创建或按 revision 乐观锁保存管理端任务草稿",
        request_model=SaveTaskDraftRequest,
        response_model=TaskDraftEnvelopeResponse,
        tags=("scenes",),
    )
    async def save_task_draft(_ctx: RequestContext, body: SaveTaskDraftRequest) -> TaskDraftEnvelopeResponse:
        return await service.save_task_draft(body)

    @registry.operation(
        op_id="get_task_draft",
        method="GET",
        path="/api/v1/task-drafts/{draft_id}",
        access="admin",
        mcp_tool="get_task_draft",
        summary="读取管理端任务草稿详情",
        response_model=TaskDraftEnvelopeResponse,
        tags=("scenes",),
    )
    async def get_task_draft(ctx: RequestContext) -> TaskDraftEnvelopeResponse:
        return await service.get_task_draft(ctx.path_params["draft_id"])

    @registry.operation(
        op_id="set_task_draft_favorite",
        method="PATCH",
        path="/api/v1/task-drafts/{draft_id}/favorite",
        access="admin",
        mcp_tool="set_task_draft_favorite",
        idempotency="revision_cas",
        summary="设置或取消管理端任务草稿收藏标记",
        request_model=DraftFavoriteRequest,
        response_model=TaskDraftEnvelopeResponse,
        tags=("scenes",),
    )
    async def set_task_draft_favorite(ctx: RequestContext, body: DraftFavoriteRequest) -> TaskDraftEnvelopeResponse:
        return await service.set_task_draft_favorite(ctx.path_params["draft_id"], body)

    # Authenticated user-portal endpoints
    @registry.operation(
        op_id="list_available_scenes",
        method="GET",
        path="/api/v1/self/scenes",
        access="authenticated",
        mcp_tool="list_available_scenes",
        summary="列出当前用户已获授权且已发布的场景目录",
        response_model=AvailableSceneListResponse,
        tags=("scenes",),
    )
    async def list_available_scenes(ctx: RequestContext) -> AvailableSceneListResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        limit = _parse_int_param(q, "limit", default=20)
        assert limit is not None
        return await service.list_available_scenes(ctx.principal, limit=limit, cursor=q.get("cursor"))

    @registry.operation(
        op_id="get_available_scene",
        method="GET",
        path="/api/v1/self/scenes/{scene_id}",
        access="authenticated",
        mcp_tool="get_available_scene",
        summary="读取授权场景的最新已发布快照详情",
        response_model=AvailableSceneDetailResponse,
        tags=("scenes",),
    )
    async def get_available_scene(ctx: RequestContext) -> AvailableSceneDetailResponse:
        assert ctx.principal is not None
        return await service.get_available_scene(ctx.principal, ctx.path_params["scene_id"])

    @registry.operation(
        op_id="list_own_drafts",
        method="GET",
        path="/api/v1/self/drafts",
        access="authenticated",
        mcp_tool="list_own_drafts",
        summary="分页列出当前登录用户自己的草稿（收藏置顶）",
        response_model=UserDraftListResponse,
        tags=("scenes",),
    )
    async def list_own_drafts(ctx: RequestContext) -> UserDraftListResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        limit = _parse_int_param(q, "limit", default=20)
        assert limit is not None
        return await service.list_user_drafts(ctx.principal, limit=limit, cursor=q.get("cursor"))

    @registry.operation(
        op_id="save_own_draft",
        method="POST",
        path="/api/v1/self/drafts",
        access="authenticated",
        mcp_tool="save_own_draft",
        idempotency="revision_cas",
        summary="创建或按 revision 乐观锁保存当前用户草稿",
        request_model=SaveUserDraftRequest,
        response_model=UserDraftEnvelopeResponse,
        tags=("scenes",),
    )
    async def save_own_draft(ctx: RequestContext, body: SaveUserDraftRequest) -> UserDraftEnvelopeResponse:
        assert ctx.principal is not None
        return await service.save_user_draft(ctx.principal, body)

    @registry.operation(
        op_id="get_own_draft",
        method="GET",
        path="/api/v1/self/drafts/{draft_id}",
        access="authenticated",
        mcp_tool="get_own_draft",
        summary="读取当前登录用户自己的草稿",
        response_model=UserDraftEnvelopeResponse,
        tags=("scenes",),
    )
    async def get_own_draft(ctx: RequestContext) -> UserDraftEnvelopeResponse:
        assert ctx.principal is not None
        return await service.get_user_draft(ctx.principal, ctx.path_params["draft_id"])

    @registry.operation(
        op_id="set_own_draft_favorite",
        method="PATCH",
        path="/api/v1/self/drafts/{draft_id}/favorite",
        access="authenticated",
        mcp_tool="set_own_draft_favorite",
        idempotency="revision_cas",
        summary="设置或取消当前用户草稿收藏标记",
        request_model=DraftFavoriteRequest,
        response_model=UserDraftEnvelopeResponse,
        tags=("scenes",),
    )
    async def set_own_draft_favorite(
        ctx: RequestContext, body: DraftFavoriteRequest
    ) -> UserDraftEnvelopeResponse:
        assert ctx.principal is not None
        return await service.set_user_draft_favorite(ctx.principal, ctx.path_params["draft_id"], body)

    @registry.operation(
        op_id="delete_own_draft",
        method="DELETE",
        path="/api/v1/self/drafts/{draft_id}",
        access="authenticated",
        mcp_tool="delete_own_draft",
        idempotency="revision_cas",
        summary="删除当前登录用户自己的草稿",
        response_model=DeleteDraftResponse,
        tags=("scenes",),
    )
    async def delete_own_draft(ctx: RequestContext) -> DeleteDraftResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        rev = _parse_int_param(q, "revision", required=True)
        assert rev is not None
        return await service.delete_user_draft(ctx.principal, ctx.path_params["draft_id"], revision=rev)

    @registry.operation(
        op_id="get_workspace_status",
        method="GET",
        path="/api/workspace/status",
        access="admin",
        summary="读取工作区归一化目录投影状态",
        response_model=WorkspaceStatusResponse,
        tags=("scenes",),
    )
    async def get_workspace_status(_ctx: RequestContext) -> WorkspaceStatusResponse:
        return await service.workspace_status()

    @registry.operation(
        op_id="get_workspace_projection",
        method="GET",
        path="/api/workspace",
        access="admin",
        summary="读取由归一化表实时投影的工作区快照",
        response_model=WorkspaceEnvelopeResponse,
        tags=("scenes",),
    )
    async def get_workspace_projection(_ctx: RequestContext) -> WorkspaceEnvelopeResponse:
        return await service.workspace_snapshot(auto_initialize=False)

    @registry.operation(
        op_id="initialize_workspace_projection",
        method="POST",
        path="/api/workspace/initialize",
        access="admin",
        summary="显式初始化工作区目录视图",
        response_model=WorkspaceEnvelopeResponse,
        tags=("scenes",),
    )
    async def initialize_workspace_projection(_ctx: RequestContext) -> WorkspaceEnvelopeResponse:
        return await service.workspace_snapshot(auto_initialize=True)

    @registry.operation(
        op_id="merge_workspace_projection",
        method="POST",
        path="/api/workspace/merge",
        access="admin",
        summary="按三方工作区差分增量合并场景、预设与任务草稿",
        request_model=WorkspaceMergeRequest,
        response_model=WorkspaceEnvelopeResponse,
        tags=("scenes",),
    )
    async def merge_workspace_projection(_ctx: RequestContext, body: WorkspaceMergeRequest) -> WorkspaceEnvelopeResponse:
        return await service.merge_workspace(body.base, body.workspace)
