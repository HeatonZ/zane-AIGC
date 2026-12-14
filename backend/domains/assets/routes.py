"""Single-source HTTP + MCP routes for assets, Range media delivery, and clip selections."""
from __future__ import annotations

import json

from backend.contracts.registry import OperationRegistry, OperationResult
from backend.core.errors import ApiError
from backend.core.security import RequestContext

from .models import (
    AssetDetailResponse,
    AssetListResponse,
    AssetMcpUpload,
    AssetProjectsResponse,
    AssetUpdateRequest,
    AssetVersionEnvelopeResponse,
    AssetVersionPageResponse,
    ClipSelectionCandidatesResponse,
    ClipSelectionListResponse,
    ClipSelectionResponse,
    DeleteClipSelectionResponse,
    MediaReadStubResponse,
    PatchClipSelectionRequest,
    SaveClipSelectionRequest,
)
from .service import AssetService


def _parse_tags_param(raw: str | None) -> list[str] | None:
    if raw is None or raw == "":
        return None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(x) for x in parsed if str(x)]
    except ValueError:
        pass
    return [part.strip() for part in raw.split(",") if part.strip()]


def _parse_int(q: dict[str, str], key: str, *, default: int | None = None, required: bool = False) -> int | None:
    raw = q.get(key)
    if raw is None:
        if required:
            raise ApiError(400, "INVALID_REQUEST", f"缺少参数 {key}")
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ApiError(400, "INVALID_REQUEST", f"{key} 必须为整数") from exc


def _parse_bool(q: dict[str, str], key: str) -> bool | None:
    raw = q.get(key)
    if raw is None:
        return None
    if raw == "true":
        return True
    if raw == "false":
        return False
    raise ApiError(400, "INVALID_ASSET_REQUEST", f"{key} 必须为 true 或 false")


def register_asset_routes(registry: OperationRegistry, service: AssetService) -> None:
    """Register admin and user-portal asset & clip-selection routes (static subpaths before {asset_id})."""

    @registry.operation(
        op_id="list_assets",
        method="GET",
        path="/api/v1/assets",
        access="admin",
        mcp_tool="list_assets",
        summary="分页列出管理端素材目录",
        response_model=AssetListResponse,
        tags=("assets",),
    )
    async def list_assets(ctx: RequestContext) -> AssetListResponse:
        q = dict(ctx.query_params)
        limit = _parse_int(q, "limit", default=20)
        assert limit is not None
        return await service.list_assets(
            project=q.get("project"),
            archived=_parse_bool(q, "archived"),
            kind=q.get("kind"),
            q=q.get("q"),
            category=q.get("category"),
            group=q.get("group"),
            tag=q.get("tag"),
            limit=limit,
            cursor=q.get("cursor"),
        )

    async def _upload(
        ctx: RequestContext, body: AssetMcpUpload | None, *, own: bool,
    ) -> AssetDetailResponse:
        assert ctx.principal is not None
        owner = ctx.principal.user_id
        if body is None:
            # Existing HTTP upload: binary body, X-File-Name and query metadata.
            q = dict(ctx.query_params)
            raw, filename = ctx.raw_body or b"", ctx.file_name_header
            asset_id = q.get("assetId") or q.get("createId")
            revision = _parse_int(q, "revision")
            project, kind = q.get("project", "default"), q.get("kind", "other")
            name, tags = q.get("name"), _parse_tags_param(q.get("tags"))
            category, group, description = q.get("category"), q.get("group"), q.get("description")
        else:
            raw, filename = body.contentBase64, body.fileName
            asset_id, revision = body.createId or body.assetId, body.revision
            project, kind = body.project or "default", body.kind or "other"
            name, tags = body.name or (filename if body.createId else None), body.tags
            category, group, description = body.category, body.group, body.description
            assert asset_id is not None
            # Reject known retries before consuming quota. Concurrent writes still race at repository CAS.
            current = await service.find_owned_summary(asset_id, owner_user_id=owner)
            if current is not None and current.revision != revision:
                raise ApiError(409, "ASSET_REVISION_CONFLICT", "素材已被修改，请刷新后重试")
            if body.assetId:
                if current is None:
                    raise ApiError(404, "OBJECT_NOT_FOUND", "素材不存在")
                if (body.project and body.project != current.project) or (body.kind and body.kind != current.kind):
                    raise ApiError(400, "INVALID_ASSET_REQUEST", "续版的 project 和 kind 须与原素材一致")
                project, kind, name = current.project, current.kind, body.name or current.name
        return await service.upload_asset(
            raw_bytes=raw, raw_filename_header=filename, asset_id=asset_id,
            name=name, kind=kind, project=project, owner_user_id=owner,
            expected_revision=revision, enforce_quota=own, quota_key=owner if own else None,
            category=category, group=group, description=description, tags=tags,
        )

    @registry.operation(
        op_id="upload_asset",
        method="POST",
        path="/api/v1/assets/upload",
        access="admin",
        accept_raw_body=True,
        mcp_tool="upload_asset",
        raw_mcp_model=AssetMcpUpload,
        summary="管理端素材库：createId 新建并上传，或 assetId + revision 续版。MCP 传 fileName + contentBase64，解码最多 8 MiB；HTTP 传原始二进制。",
        response_model=AssetDetailResponse,
        tags=("assets",),
    )
    async def upload_asset(ctx: RequestContext, body: AssetMcpUpload | None = None) -> AssetDetailResponse:
        return await _upload(ctx, body, own=False)

    @registry.operation(
        op_id="list_asset_projects",
        method="GET",
        path="/api/v1/assets/projects",
        access="admin",
        mcp_tool="list_asset_projects",
        summary="汇总管理端素材所属项目分组",
        response_model=AssetProjectsResponse,
        tags=("assets",),
    )
    async def list_asset_projects(_ctx: RequestContext) -> AssetProjectsResponse:
        return await service.list_projects()

    @registry.operation(
        op_id="get_asset",
        method="GET",
        path="/api/v1/assets/{asset_id}",
        access="admin",
        mcp_tool="get_asset",
        summary="读取管理端素材详情",
        response_model=AssetDetailResponse,
        tags=("assets",),
    )
    async def get_asset(ctx: RequestContext) -> AssetDetailResponse:
        return await service.get_asset(ctx.path_params["asset_id"])

    @registry.operation(
        op_id="update_asset",
        method="PATCH",
        path="/api/v1/assets/{asset_id}",
        access="admin",
        mcp_tool="update_asset",
        idempotency="revision_cas",
        summary="按 revision 乐观锁更新管理端素材元数据或归档状态",
        request_model=AssetUpdateRequest,
        response_model=AssetDetailResponse,
        tags=("assets",),
    )
    async def update_asset(ctx: RequestContext, body: AssetUpdateRequest) -> AssetDetailResponse:
        return await service.update_asset(ctx.path_params["asset_id"], body)

    # Media binary & Range read: accessible to admin OR asset owner (404 across users)
    @registry.operation(
        op_id="list_asset_versions_compat",
        method="GET",
        path="/api/v1/assets/{asset_id}/versions",
        access="admin",
        summary="分页读取素材版本历史",
        response_model=AssetVersionPageResponse,
        tags=("assets",),
    )
    async def list_asset_versions_compat(ctx: RequestContext) -> AssetVersionPageResponse:
        q = dict(ctx.query_params)
        limit = _parse_int(q, "limit", default=20)
        assert limit is not None
        return await service.list_asset_versions(
            ctx.path_params["asset_id"],
            limit=limit,
            cursor=q.get("cursor"),
        )

    @registry.operation(
        op_id="get_asset_version_compat",
        method="GET",
        path="/api/v1/assets/{asset_id}/versions/{version}",
        access="admin",
        summary="读取素材单个版本详情及可选分片参数",
        response_model=AssetVersionEnvelopeResponse,
        tags=("assets",),
    )
    async def get_asset_version_compat(ctx: RequestContext) -> AssetVersionEnvelopeResponse:
        try:
            ver = int(ctx.path_params["version"])
        except ValueError as exc:
            raise ApiError(400, "INVALID_ASSET_REQUEST", "素材版本无效") from exc
        q = dict(ctx.query_params)
        include_params = q.get("includeParameters") == "true"
        offset = _parse_int(q, "parametersOffset", default=0) or 0
        limit = _parse_int(q, "parametersLimit", default=16384) or 16384
        return await service.get_asset_version(
            ctx.path_params["asset_id"],
            ver,
            include_parameters=include_params,
            parameters_offset=offset,
            parameters_limit=limit,
        )

    @registry.operation(
        op_id="read_asset_version_media",
        method="GET",
        path="/api/v1/assets/{asset_id}/versions/{version}/media",
        access="authenticated",
        allow_head=True,
        summary="读取素材指定版本二进制内容（支持 Range / ETag / HEAD 与本人鉴权隔离）",
        response_model=MediaReadStubResponse,
        tags=("assets",),
    )
    async def read_asset_version_media(ctx: RequestContext) -> OperationResult:
        assert ctx.principal is not None
        try:
            ver = int(ctx.path_params["version"])
        except ValueError as exc:
            raise ApiError(400, "INVALID_ASSET_REQUEST", "素材版本无效") from exc
        return await service.read_version_media(
            ctx.path_params["asset_id"],
            ver,
            principal=ctx.principal,
            range_header=ctx.range_header,
            if_none_match=ctx.if_none_match,
            cache_control=ctx.cache_control,
            method=ctx.method,
        )

    @registry.operation(
        op_id="read_asset_version_preview_compat",
        method="GET",
        path="/api/v1/assets/{asset_id}/versions/{version}/preview",
        access="authenticated",
        allow_head=True,
        summary="读取素材指定版本预览流",
        response_model=MediaReadStubResponse,
        tags=("assets",),
    )
    async def read_asset_version_preview_compat(ctx: RequestContext) -> OperationResult:
        return await read_asset_version_media(ctx)

    # Self user-portal assets (must register static subpaths before {asset_id})
    @registry.operation(
        op_id="list_own_assets",
        method="GET",
        path="/api/v1/self/assets",
        access="authenticated",
        mcp_tool="list_own_assets",
        summary="分页列出当前登录用户自己的素材",
        response_model=AssetListResponse,
        tags=("assets",),
    )
    async def list_own_assets(ctx: RequestContext) -> AssetListResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        limit = _parse_int(q, "limit", default=20)
        assert limit is not None
        return await service.list_assets(
            project=q.get("project"),
            owner_user_id=ctx.principal.user_id,
            archived=_parse_bool(q, "archived"),
            kind=q.get("kind"),
            q=q.get("q"),
            category=q.get("category"),
            group=q.get("group"),
            tag=q.get("tag"),
            limit=limit,
            cursor=q.get("cursor"),
        )

    @registry.operation(
        op_id="upload_own_asset",
        method="POST",
        path="/api/v1/self/assets/upload",
        access="authenticated",
        accept_raw_body=True,
        mcp_tool="upload_own_asset",
        raw_mcp_model=AssetMcpUpload,
        summary="本人素材库：createId 新建并上传，或 assetId + revision 续版。MCP 传 fileName + contentBase64，解码最多 8 MiB；HTTP 传原始二进制。受本人上传配额限制。",
        response_model=AssetDetailResponse,
        tags=("assets",),
    )
    async def upload_own_asset(ctx: RequestContext, body: AssetMcpUpload | None = None) -> AssetDetailResponse:
        return await _upload(ctx, body, own=True)

    @registry.operation(
        op_id="list_own_asset_projects",
        method="GET",
        path="/api/v1/self/assets/projects",
        access="authenticated",
        mcp_tool="list_own_asset_projects",
        summary="汇总当前登录用户自己素材的项目分组",
        response_model=AssetProjectsResponse,
        tags=("assets",),
    )
    async def list_own_asset_projects(ctx: RequestContext) -> AssetProjectsResponse:
        assert ctx.principal is not None
        return await service.list_projects(owner_user_id=ctx.principal.user_id)

    @registry.operation(
        op_id="get_own_asset",
        method="GET",
        path="/api/v1/self/assets/{asset_id}",
        access="authenticated",
        mcp_tool="get_own_asset",
        summary="读取当前登录用户自己的素材详情",
        response_model=AssetDetailResponse,
        tags=("assets",),
    )
    async def get_own_asset(ctx: RequestContext) -> AssetDetailResponse:
        assert ctx.principal is not None
        return await service.get_asset(ctx.path_params["asset_id"], owner_scope=ctx.principal.user_id)

    @registry.operation(
        op_id="update_own_asset",
        method="PATCH",
        path="/api/v1/self/assets/{asset_id}",
        access="authenticated",
        mcp_tool="update_own_asset",
        idempotency="revision_cas",
        summary="按 revision 乐观锁更新当前登录用户自己的素材",
        request_model=AssetUpdateRequest,
        response_model=AssetDetailResponse,
        tags=("assets",),
    )
    async def update_own_asset(ctx: RequestContext, body: AssetUpdateRequest) -> AssetDetailResponse:
        assert ctx.principal is not None
        return await service.update_asset(ctx.path_params["asset_id"], body, owner_scope=ctx.principal.user_id)

    # Admin & self clip-selections
    @registry.operation(
        op_id="list_clip_selections",
        method="GET",
        path="/api/v1/clip-selections",
        access="admin",
        mcp_tool="list_clip_selections",
        summary="分页列出管理端选片清单",
        response_model=ClipSelectionListResponse,
        tags=("assets",),
    )
    async def list_clip_selections(ctx: RequestContext) -> ClipSelectionListResponse:
        q = dict(ctx.query_params)
        limit = _parse_int(q, "limit", default=20)
        assert limit is not None
        return await service.list_clip_selections(
            owner_scope=None, run_id=q.get("runId"), limit=limit, cursor=q.get("cursor")
        )

    @registry.operation(
        op_id="save_clip_selection",
        method="POST",
        path="/api/v1/clip-selections",
        access="admin",
        mcp_tool="save_clip_selection",
        idempotency="revision_cas",
        summary="创建或按 revision 乐观锁保存管理端选片清单",
        request_model=SaveClipSelectionRequest,
        response_model=ClipSelectionResponse,
        tags=("assets",),
    )
    async def save_clip_selection(ctx: RequestContext, body: SaveClipSelectionRequest) -> ClipSelectionResponse:
        return await service.save_clip_selection(
            body,
            owner_user_id=ctx.principal.user_id if ctx.principal else None,
            require_owner_match=False,
        )

    @registry.operation(
        op_id="get_clip_selection",
        method="GET",
        path="/api/v1/clip-selections/{selection_id}",
        access="admin",
        mcp_tool="get_clip_selection",
        summary="读取管理端选片清单详情",
        response_model=ClipSelectionResponse,
        tags=("assets",),
    )
    async def get_clip_selection(ctx: RequestContext) -> ClipSelectionResponse:
        return await service.get_clip_selection(ctx.path_params["selection_id"])

    @registry.operation(
        op_id="patch_clip_selection_compat",
        method="PATCH",
        path="/api/v1/clip-selections/{selection_id}",
        access="admin",
        idempotency="revision_cas",
        summary="按 revision 增量修改选片清单镜头选择或名称",
        request_model=PatchClipSelectionRequest,
        response_model=ClipSelectionResponse,
        tags=("assets",),
    )
    async def patch_clip_selection_compat(ctx: RequestContext, body: PatchClipSelectionRequest) -> ClipSelectionResponse:
        return await service.patch_clip_selection(ctx.path_params["selection_id"], body)

    @registry.operation(
        op_id="get_clip_selection_candidates_compat",
        method="GET",
        path="/api/v1/clip-selections/{selection_id}/candidates",
        access="admin",
        summary="读取选片清单各镜头候选素材",
        response_model=ClipSelectionCandidatesResponse,
        tags=("assets",),
    )
    async def get_clip_selection_candidates_compat(ctx: RequestContext) -> ClipSelectionCandidatesResponse:
        return await service.get_clip_candidates(ctx.path_params["selection_id"])

    @registry.operation(
        op_id="delete_clip_selection",
        method="DELETE",
        path="/api/v1/clip-selections/{selection_id}",
        access="admin",
        mcp_tool="delete_clip_selection",
        idempotency="revision_cas",
        summary="按 revision 乐观锁删除管理端选片清单",
        response_model=DeleteClipSelectionResponse,
        tags=("assets",),
    )
    async def delete_clip_selection(ctx: RequestContext) -> DeleteClipSelectionResponse:
        q = dict(ctx.query_params)
        rev = _parse_int(q, "revision", required=True)
        assert rev is not None
        return await service.delete_clip_selection(ctx.path_params["selection_id"], revision=rev)

    @registry.operation(
        op_id="list_own_clip_selections",
        method="GET",
        path="/api/v1/self/clip-selections",
        access="authenticated",
        mcp_tool="list_own_clip_selections",
        summary="分页列出当前登录用户自己的选片清单",
        response_model=ClipSelectionListResponse,
        tags=("assets",),
    )
    async def list_own_clip_selections(ctx: RequestContext) -> ClipSelectionListResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        limit = _parse_int(q, "limit", default=20)
        assert limit is not None
        return await service.list_clip_selections(
            owner_scope=ctx.principal.user_id, run_id=q.get("runId"), limit=limit, cursor=q.get("cursor")
        )

    @registry.operation(
        op_id="save_own_clip_selection",
        method="POST",
        path="/api/v1/self/clip-selections",
        access="authenticated",
        mcp_tool="save_own_clip_selection",
        idempotency="revision_cas",
        summary="创建或按 revision 乐观锁保存当前用户自己的选片清单",
        request_model=SaveClipSelectionRequest,
        response_model=ClipSelectionResponse,
        tags=("assets",),
    )
    async def save_own_clip_selection(ctx: RequestContext, body: SaveClipSelectionRequest) -> ClipSelectionResponse:
        assert ctx.principal is not None
        return await service.save_clip_selection(
            body, owner_user_id=ctx.principal.user_id, require_owner_match=True
        )

    @registry.operation(
        op_id="get_own_clip_selection",
        method="GET",
        path="/api/v1/self/clip-selections/{selection_id}",
        access="authenticated",
        mcp_tool="get_own_clip_selection",
        summary="读取当前登录用户自己的选片清单",
        response_model=ClipSelectionResponse,
        tags=("assets",),
    )
    async def get_own_clip_selection(ctx: RequestContext) -> ClipSelectionResponse:
        assert ctx.principal is not None
        return await service.get_clip_selection(ctx.path_params["selection_id"], owner_scope=ctx.principal.user_id)

    @registry.operation(
        op_id="delete_own_clip_selection",
        method="DELETE",
        path="/api/v1/self/clip-selections/{selection_id}",
        access="authenticated",
        mcp_tool="delete_own_clip_selection",
        idempotency="revision_cas",
        summary="按 revision 乐观锁删除当前登录用户自己的选片清单",
        response_model=DeleteClipSelectionResponse,
        tags=("assets",),
    )
    async def delete_own_clip_selection(ctx: RequestContext) -> DeleteClipSelectionResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        rev = _parse_int(q, "revision", required=True)
        assert rev is not None
        return await service.delete_clip_selection(
            ctx.path_params["selection_id"], revision=rev, owner_scope=ctx.principal.user_id
        )
