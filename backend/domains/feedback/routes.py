"""Single-source routes for system feedback and run quality critiques."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from backend.contracts.registry import OperationRegistry
from backend.core.errors import ApiError
from backend.core.security import RequestContext


def _parse_limit(q: dict[str, str], default: int = 30) -> int:
    raw = q.get("limit")
    if raw is None or raw == "":
        return default
    try:
        val = int(raw)
    except ValueError as exc:
        raise ApiError(400, "INVALID_REQUEST", "limit 必须为整数") from exc
    return max(1, min(100, val))


class _AnyDictResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

from .service import (
    CreateCritiqueRequest,
    CreateFeedbackRequest,
    FeedbackService,
    UpdateCritiqueRequest,
    UpdateFeedbackRequest,
)


def register_feedback_routes(registry: OperationRegistry, service: FeedbackService) -> None:
    """Register system feedback & run critique operations."""

    @registry.operation(
        op_id="list_system_feedback",
        method="GET",
        path="/api/v1/system-feedback",
        access="admin",
        summary="管理员分页查看全部系统反馈",
        response_model=_AnyDictResponse,
        tags=("feedback",),
    )
    async def list_system_feedback(ctx: RequestContext) -> dict[str, Any]:
        q = dict(ctx.query_params)
        limit = _parse_limit(q)
        return await service.list_feedback(owner_user_id=None, status=q.get("status"), limit=limit, cursor=q.get("cursor"))

    @registry.operation(
        op_id="submit_admin_system_feedback",
        method="POST",
        path="/api/v1/system-feedback",
        access="admin",
        idempotency="client_id",
        summary="管理员提交系统反馈",
        request_model=CreateFeedbackRequest,
        response_model=_AnyDictResponse,
        tags=("feedback",),
    )
    async def submit_admin_system_feedback(ctx: RequestContext, body: CreateFeedbackRequest) -> dict[str, Any]:
        assert ctx.principal is not None
        return await service.create_feedback(ctx.principal, body, is_admin=True)

    @registry.operation(
        op_id="get_system_feedback",
        method="GET",
        path="/api/v1/system-feedback/{feedback_id}",
        access="admin",
        summary="管理员读取系统反馈详情",
        response_model=_AnyDictResponse,
        tags=("feedback",),
    )
    async def get_system_feedback(ctx: RequestContext) -> dict[str, Any]:
        return await service.get_feedback(ctx.path_params["feedback_id"], owner_scope=None)

    @registry.operation(
        op_id="handle_system_feedback",
        method="PATCH",
        path="/api/v1/system-feedback/{feedback_id}",
        access="admin",
        idempotency="revision_cas",
        summary="管理员按 revision 乐观锁回复与更新系统反馈状态",
        request_model=UpdateFeedbackRequest,
        response_model=_AnyDictResponse,
        tags=("feedback",),
    )
    async def handle_system_feedback(ctx: RequestContext, body: UpdateFeedbackRequest) -> dict[str, Any]:
        actor = ctx.principal.user_id if ctx.principal else None
        return await service.update_feedback(ctx.path_params["feedback_id"], actor, body)

    @registry.operation(
        op_id="list_own_system_feedback",
        method="GET",
        path="/api/v1/self/system-feedback",
        access="authenticated",
        summary="当前用户分页查看自己提交的系统反馈",
        response_model=_AnyDictResponse,
        tags=("feedback",),
    )
    async def list_own_system_feedback(ctx: RequestContext) -> dict[str, Any]:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        limit = _parse_limit(q)
        return await service.list_feedback(
            owner_user_id=ctx.principal.user_id,
            status=q.get("status"),
            limit=limit,
            cursor=q.get("cursor"),
        )

    @registry.operation(
        op_id="submit_own_system_feedback",
        method="POST",
        path="/api/v1/self/system-feedback",
        access="authenticated",
        idempotency="client_id",
        summary="当前用户提交系统反馈",
        request_model=CreateFeedbackRequest,
        response_model=_AnyDictResponse,
        tags=("feedback",),
    )
    async def submit_own_system_feedback(ctx: RequestContext, body: CreateFeedbackRequest) -> dict[str, Any]:
        assert ctx.principal is not None
        return await service.create_feedback(ctx.principal, body, is_admin=False)

    @registry.operation(
        op_id="get_own_system_feedback",
        method="GET",
        path="/api/v1/self/system-feedback/{feedback_id}",
        access="authenticated",
        summary="当前用户读取自己提交的系统反馈详情",
        response_model=_AnyDictResponse,
        tags=("feedback",),
    )
    async def get_own_system_feedback(ctx: RequestContext) -> dict[str, Any]:
        assert ctx.principal is not None
        return await service.get_feedback(ctx.path_params["feedback_id"], owner_scope=ctx.principal.user_id)

    @registry.operation(
        op_id="list_run_critiques",
        method="GET",
        path="/api/v1/runs/{run_id}/critiques",
        access="admin",
        summary="读取指定运行的质检意见列表",
        response_model=_AnyDictResponse,
        tags=("quality",),
    )
    async def list_run_critiques(ctx: RequestContext) -> dict[str, Any]:
        return await service.list_critiques(ctx.path_params["run_id"])

    @registry.operation(
        op_id="create_run_critique",
        method="POST",
        path="/api/v1/runs/{run_id}/critiques",
        access="admin",
        idempotency="client_id",
        summary="为运行创建质检意见",
        request_model=CreateCritiqueRequest,
        response_model=_AnyDictResponse,
        tags=("quality",),
    )
    async def create_run_critique(ctx: RequestContext, body: CreateCritiqueRequest) -> dict[str, Any]:
        actor = ctx.principal.user_id if ctx.principal else None
        return await service.create_critique(ctx.path_params["run_id"], actor, body)

    @registry.operation(
        op_id="get_run_critique",
        method="GET",
        path="/api/v1/quality/critiques/{critique_id}",
        access="admin",
        summary="读取单条质检意见",
        response_model=_AnyDictResponse,
        tags=("quality",),
    )
    async def get_run_critique(ctx: RequestContext) -> dict[str, Any]:
        return await service.get_critique(ctx.path_params["critique_id"])

    @registry.operation(
        op_id="update_run_critique",
        method="PATCH",
        path="/api/v1/quality/critiques/{critique_id}",
        access="admin",
        idempotency="revision_cas",
        summary="按 revision 更新质检意见状态",
        request_model=UpdateCritiqueRequest,
        response_model=_AnyDictResponse,
        tags=("quality",),
    )
    async def update_run_critique(ctx: RequestContext, body: UpdateCritiqueRequest) -> dict[str, Any]:
        return await service.update_critique(ctx.path_params["critique_id"], body)
