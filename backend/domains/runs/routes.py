"""Single-source HTTP + MCP + SSE routes for runs, reviews, reruns, and wake subscriptions."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from backend.contracts.registry import OperationRegistry, OperationResult, enforce_access
from backend.core.errors import ApiError, request_id_from
from backend.core.security import RequestContext

from .models import (
    CancelRunRequest,
    CreateSubscriptionEnvelope,
    CreateSubscriptionRequest,
    ExecuteRerunRequest,
    RerunPlanRequest,
    RerunPlanResponse,
    ReviewDecisionRequest,
    RunDetailResponse,
    RunEventListResponse,
    RunListResponse,
    RunSubscriptionResponse,
    SubmitRunRequest,
    SubscriptionListResponse,
)
from .service import RunService


def _wants_sse(ctx: RequestContext, q: dict[str, str]) -> bool:
    if q.get("format") == "delta-v1":
        return True
    accept = (ctx.accept_header or "").lower()
    return "text/event-stream" in accept


class _RunMediaStubResponse(BaseModel):
    ok: bool = True


def _parse_int(q: dict[str, str], name: str, *, default: int | None = None, required: bool = False) -> int | None:
    raw = q.get(name)
    if raw is None:
        if required:
            raise ApiError(400, "INVALID_REQUEST", f"缺少参数 {name}")
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ApiError(400, "INVALID_REQUEST", f"{name} 必须为整数") from exc


def register_run_routes(registry: OperationRegistry, service: RunService) -> None:
    """Register admin and user-portal run operations onto OperationRegistry."""

    @registry.operation(
        op_id="list_runs",
        method="GET",
        path="/api/v1/runs",
        access="admin",
        mcp_tool="list_runs",
        summary="分页列出工作流运行记录",
        response_model=RunListResponse,
        tags=("runs",),
    )
    async def list_runs(ctx: RequestContext) -> RunListResponse:
        q = dict(ctx.query_params)
        limit = _parse_int(q, "limit", default=20)
        assert limit is not None
        return await service.list_runs(
            project_key=q.get("projectKey"),
            status=q.get("status"),
            scene_id=q.get("sceneId"),
            package_run_id=q.get("packageRunId"),
            query=q.get("q"),
            limit=limit,
            cursor=q.get("cursor"),
        )

    @registry.operation(
        op_id="submit_run",
        method="POST",
        path="/api/v1/runs",
        access="admin",
        mcp_tool="submit_run",
        idempotency="client_id",
        summary="提交工作流运行并在同一事务内完成积分预扣",
        request_model=SubmitRunRequest,
        response_model=RunDetailResponse,
        tags=("runs",),
    )
    async def submit_run(ctx: RequestContext, body: SubmitRunRequest) -> RunDetailResponse:
        owner_id = ctx.principal.user_id if ctx.principal else None
        return await service.submit_run(
            body, owner_user_id=owner_id, enforce_user_cap=False, principal=ctx.principal
        )

    @registry.operation(
        op_id="get_run",
        method="GET",
        path="/api/v1/runs/{run_id}",
        access="admin",
        mcp_tool="get_run",
        summary="查询运行状态、步骤快照与结算详情",
        response_model=RunDetailResponse,
        tags=("runs",),
    )
    async def get_run(ctx: RequestContext) -> RunDetailResponse:
        return await service.get_run(ctx.path_params["run_id"])

    @registry.operation(
        op_id="cancel_run",
        method="POST",
        path="/api/v1/runs/{run_id}/cancel",
        access="admin",
        mcp_tool="cancel_run",
        summary="请求取消运行或直接取消排队/挂起任务并退回全额预扣积分",
        request_model=CancelRunRequest,
        response_model=RunDetailResponse,
        tags=("runs",),
    )
    async def cancel_run(ctx: RequestContext, body: CancelRunRequest) -> RunDetailResponse:
        return await service.cancel_run(ctx.path_params["run_id"], body)

    @registry.operation(
        op_id="resolve_run_review",
        method="POST",
        path="/api/v1/runs/{run_id}/review",
        access="admin",
        mcp_tool="resolve_run_review",
        summary="裁决处于 waiting 人工审核状态的运行（通过续跑或驳回取消）",
        request_model=ReviewDecisionRequest,
        response_model=RunDetailResponse,
        tags=("runs",),
    )
    async def resolve_run_review(ctx: RequestContext, body: ReviewDecisionRequest) -> RunDetailResponse:
        actor = ctx.principal.user_id if ctx.principal else None
        return await service.resolve_review(ctx.path_params["run_id"], body, actor_id=actor)

    @registry.operation(
        op_id="plan_run_rerun",
        method="POST",
        path="/api/v1/runs/{run_id}/rerun/plan",
        access="admin",
        mcp_tool="plan_run_rerun",
        summary="纯函数规划局部重跑（标注复用与计费步骤，不写库不调用能力）",
        request_model=RerunPlanRequest,
        response_model=RerunPlanResponse,
        tags=("runs",),
    )
    async def plan_run_rerun(ctx: RequestContext, body: RerunPlanRequest) -> RerunPlanResponse:
        return await service.preview_rerun(ctx.path_params["run_id"], body)

    @registry.operation(
        op_id="preview_run_rerun_compat",
        method="POST",
        path="/api/v1/runs/{run_id}/rerun/preview",
        access="admin",
        summary="前端局部重跑预览兼容入口",
        request_model=RerunPlanRequest,
        response_model=RerunPlanResponse,
        tags=("runs",),
    )
    async def preview_run_rerun_compat(ctx: RequestContext, body: RerunPlanRequest) -> RerunPlanResponse:
        return await service.preview_rerun(ctx.path_params["run_id"], body)

    @registry.operation(
        op_id="execute_run_rerun",
        method="POST",
        path="/api/v1/runs/{run_id}/rerun",
        access="admin",
        mcp_tool="execute_run_rerun",
        idempotency="client_id",
        summary="提交局部重跑任务（复用已完成上游输出且不再计费）",
        request_model=ExecuteRerunRequest,
        response_model=RunDetailResponse,
        tags=("runs",),
    )
    async def execute_run_rerun(ctx: RequestContext, body: ExecuteRerunRequest) -> RunDetailResponse:
        actor = ctx.principal.user_id if ctx.principal else None
        return await service.execute_rerun(ctx.path_params["run_id"], body, owner_user_id=actor)
        return await service.execute_rerun(ctx.path_params["run_id"], body, owner_user_id=actor, principal=ctx.principal)
    @registry.operation(
        op_id="list_run_events",
        method="GET",
        path="/api/v1/runs/{run_id}/events",
        access="admin",
        mcp_tool="list_run_events",
        summary="读取有序运行事件序列",
        response_model=RunEventListResponse,
        tags=("runs",),
    )
    async def list_run_events(ctx: RequestContext) -> Any:
        q = dict(ctx.query_params)
        if _wants_sse(ctx, q):
            run_id = ctx.path_params["run_id"]
            await service.get_run(run_id, owner_scope=None)
            gen = service.stream_run_delta_v1_sse(run_id, owner_scope=None)
            return StreamingResponse(
                gen,
                media_type="text/event-stream",
                headers={"Cache-Control": "no-store", "X-Request-ID": ctx.request_id},
            )
        after_seq = _parse_int(q, "afterSequence", default=-1)
        limit = _parse_int(q, "limit", default=200)
        assert after_seq is not None and limit is not None
        return await service.list_events(ctx.path_params["run_id"], after_sequence=after_seq, limit=limit)

    @registry.operation(
        op_id="read_run_media_admin",
        method="GET",
        path="/api/v1/runs/{run_id}/media/{filename}",
        access="admin",
        allow_head=True,
        summary="读取管理端运行输出媒体文件",
        response_model=_RunMediaStubResponse,
        tags=("runs",),
    )
    async def read_run_media_admin(ctx: RequestContext) -> OperationResult:
        return await service.read_run_media(
            ctx.path_params["run_id"],
            ctx.path_params["filename"],
            owner_scope=None,
            range_header=ctx.range_header,
            if_none_match=ctx.if_none_match,
            cache_control=ctx.cache_control,
            method=ctx.method,
        )

    @registry.operation(
        op_id="read_run_media_legacy_admin",
        method="GET",
        path="/api/workflows/runs/{run_id}/media/{filename}",
        access="admin",
        allow_head=True,
        summary="兼容读取历史运行输出媒体文件",
        response_model=_RunMediaStubResponse,
        tags=("runs",),
    )
    async def read_run_media_legacy_admin(ctx: RequestContext) -> OperationResult:
        return await service.read_run_media(
            ctx.path_params["run_id"],
            ctx.path_params["filename"],
            owner_scope=None,
            range_header=ctx.range_header,
            if_none_match=ctx.if_none_match,
            cache_control=ctx.cache_control,
            method=ctx.method,
        )

    @registry.operation(
        op_id="read_run_output_media_admin",
        method="GET",
        path="/api/v1/runs/{run_id}/output-media",
        access="admin",
        allow_head=True,
        summary="按输出坐标读取管理端运行媒体",
        response_model=_RunMediaStubResponse,
        tags=("runs",),
    )
    async def read_run_output_media_admin(ctx: RequestContext) -> OperationResult:
        q = dict(ctx.query_params)
        output_key = q.get("outputKey", "")
        if not output_key:
            raise ApiError(400, "INVALID_REQUEST", "缺少参数 outputKey")
        media_index = _parse_int(q, "mediaIndex", default=0)
        item_index = _parse_int(q, "itemIndex", default=None)
        assert media_index is not None
        return await service.read_run_output_media(
            ctx.path_params["run_id"],
            output_key=output_key,
            media_index=media_index,
            step_id=q.get("stepId"),
            item_index=item_index,
            owner_scope=None,
            range_header=ctx.range_header,
            if_none_match=ctx.if_none_match,
            cache_control=ctx.cache_control,
            method=ctx.method,
        )

    @registry.operation(
        op_id="list_run_subscriptions",
        method="GET",
        path="/api/v1/run-subscriptions",
        access="admin",
        mcp_tool="list_run_subscriptions",
        summary="列出当前管理员创建的运行状态唤醒订阅",
        response_model=SubscriptionListResponse,
        tags=("runs",),
    )
    async def list_run_subscriptions(ctx: RequestContext) -> SubscriptionListResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        limit = _parse_int(q, "limit", default=20)
        assert limit is not None
        return await service.list_subscriptions(owner_user_id=ctx.principal.user_id, limit=limit)

    @registry.operation(
        op_id="create_run_subscription",
        method="POST",
        path="/api/v1/run-subscriptions",
        access="admin",
        mcp_tool="create_run_subscription",
        idempotency="client_id",
        summary="创建幂等运行状态唤醒订阅（同事务补查现状并写 outbox）",
        request_model=CreateSubscriptionRequest,
        response_model=CreateSubscriptionEnvelope,
        tags=("runs",),
    )
    async def create_run_subscription(ctx: RequestContext, body: CreateSubscriptionRequest) -> CreateSubscriptionEnvelope:
        assert ctx.principal is not None
        return await service.create_subscription(body, principal=ctx.principal)

    @registry.operation(
        op_id="cancel_run_subscription",
        method="DELETE",
        path="/api/v1/run-subscriptions/{subscription_id}",
        access="admin",
        mcp_tool="cancel_run_subscription",
        idempotency="revision_cas",
        summary="取消运行唤醒订阅并同步取消待派发 outbox",
        response_model=RunSubscriptionResponse,
        tags=("runs",),
    )
    async def cancel_run_subscription(ctx: RequestContext) -> RunSubscriptionResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        rev = _parse_int(q, "revision", required=True)
        assert rev is not None
        return await service.cancel_subscription(
            ctx.path_params["subscription_id"], owner_user_id=ctx.principal.user_id, revision=rev
        )

    # Authenticated user-portal run operations (owner-isolated, cross-user -> 404)
    @registry.operation(
        op_id="list_own_runs",
        method="GET",
        path="/api/v1/self/runs",
        access="authenticated",
        mcp_tool="list_own_runs",
        summary="分页列出当前登录用户自己的运行记录",
        response_model=RunListResponse,
        tags=("runs",),
    )
    async def list_own_runs(ctx: RequestContext) -> RunListResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        limit = _parse_int(q, "limit", default=20)
        assert limit is not None
        return await service.list_runs(
            project_key=q.get("projectKey"),
            owner_scope=ctx.principal.user_id,
            status=q.get("status"),
            scene_id=q.get("sceneId"),
            query=q.get("q"),
            limit=limit,
            cursor=q.get("cursor"),
        )

    @registry.operation(
        op_id="submit_own_run",
        method="POST",
        path="/api/v1/self/runs",
        access="authenticated",
        mcp_tool="submit_own_run",
        idempotency="client_id",
        summary="用户门户提交工作流运行（单事务校验并发上限与积分预扣）",
        request_model=SubmitRunRequest,
        response_model=RunDetailResponse,
        tags=("runs",),
    )
    async def submit_own_run(ctx: RequestContext, body: SubmitRunRequest) -> RunDetailResponse:
        assert ctx.principal is not None
        return await service.submit_run(
            body, owner_user_id=ctx.principal.user_id, enforce_user_cap=True, principal=ctx.principal
        )

    @registry.operation(
        op_id="get_own_run",
        method="GET",
        path="/api/v1/self/runs/{run_id}",
        access="authenticated",
        mcp_tool="get_own_run",
        summary="查询当前登录用户自己的运行详情",
        response_model=RunDetailResponse,
        tags=("runs",),
    )
    async def get_own_run(ctx: RequestContext) -> RunDetailResponse:
        assert ctx.principal is not None
        return await service.get_run(ctx.path_params["run_id"], owner_scope=ctx.principal.user_id)

    @registry.operation(
        op_id="cancel_own_run",
        method="POST",
        path="/api/v1/self/runs/{run_id}/cancel",
        access="authenticated",
        mcp_tool="cancel_own_run",
        summary="取消当前登录用户自己的运行任务",
        request_model=CancelRunRequest,
        response_model=RunDetailResponse,
        tags=("runs",),
    )
    async def cancel_own_run(ctx: RequestContext, body: CancelRunRequest) -> RunDetailResponse:
        assert ctx.principal is not None
        return await service.cancel_run(ctx.path_params["run_id"], body, owner_scope=ctx.principal.user_id)

    @registry.operation(
        op_id="resolve_own_run_review",
        method="POST",
        path="/api/v1/self/runs/{run_id}/review",
        access="authenticated",
        mcp_tool="resolve_own_run_review",
        summary="裁决当前用户自己的 waiting 人工审核节点",
        request_model=ReviewDecisionRequest,
        response_model=RunDetailResponse,
        tags=("runs",),
    )
    async def resolve_own_run_review(ctx: RequestContext, body: ReviewDecisionRequest) -> RunDetailResponse:
        assert ctx.principal is not None
        return await service.resolve_review(
            ctx.path_params["run_id"], body, actor_id=ctx.principal.user_id, owner_scope=ctx.principal.user_id
        )

    @registry.operation(
        op_id="list_own_run_events",
        method="GET",
        path="/api/v1/self/runs/{run_id}/events",
        access="authenticated",
        mcp_tool="list_own_run_events",
        summary="读取当前登录用户自己的运行事件序列",
        response_model=RunEventListResponse,
        tags=("runs",),
    )
    async def list_own_run_events(ctx: RequestContext) -> Any:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        if _wants_sse(ctx, q):
            run_id = ctx.path_params["run_id"]
            await service.get_run(run_id, owner_scope=ctx.principal.user_id)
            gen = service.stream_run_delta_v1_sse(run_id, owner_scope=ctx.principal.user_id)
            return StreamingResponse(
                gen,
                media_type="text/event-stream",
                headers={"Cache-Control": "no-store", "X-Request-ID": ctx.request_id},
            )
        after_seq = _parse_int(q, "afterSequence", default=-1)
        limit = _parse_int(q, "limit", default=200)
        assert after_seq is not None and limit is not None
        return await service.list_events(
            ctx.path_params["run_id"], owner_scope=ctx.principal.user_id, after_sequence=after_seq, limit=limit
        )

    @registry.operation(
        op_id="read_own_run_media",
        method="GET",
        path="/api/v1/self/runs/{run_id}/media/{filename}",
        access="authenticated",
        allow_head=True,
        summary="读取当前用户自己的运行输出媒体文件",
        response_model=_RunMediaStubResponse,
        tags=("runs",),
    )
    async def read_own_run_media(ctx: RequestContext) -> OperationResult:
        assert ctx.principal is not None
        return await service.read_run_media(
            ctx.path_params["run_id"],
            ctx.path_params["filename"],
            owner_scope=ctx.principal.user_id,
            range_header=ctx.range_header,
            if_none_match=ctx.if_none_match,
            cache_control=ctx.cache_control,
            method=ctx.method,
        )

    @registry.operation(
        op_id="read_own_run_output_media",
        method="GET",
        path="/api/v1/self/runs/{run_id}/output-media",
        access="authenticated",
        allow_head=True,
        summary="按输出坐标读取当前用户自己的运行媒体",
        response_model=_RunMediaStubResponse,
        tags=("runs",),
    )
    async def read_own_run_output_media(ctx: RequestContext) -> OperationResult:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        output_key = q.get("outputKey", "")
        if not output_key:
            raise ApiError(400, "INVALID_REQUEST", "缺少参数 outputKey")
        media_index = _parse_int(q, "mediaIndex", default=0)
        item_index = _parse_int(q, "itemIndex", default=None)
        assert media_index is not None
        return await service.read_run_output_media(
            ctx.path_params["run_id"],
            output_key=output_key,
            media_index=media_index,
            step_id=q.get("stepId"),
            item_index=item_index,
            owner_scope=ctx.principal.user_id,
            range_header=ctx.range_header,
            if_none_match=ctx.if_none_match,
            cache_control=ctx.cache_control,
            method=ctx.method,
        )

    @registry.operation(
        op_id="list_own_run_subscriptions",
        method="GET",
        path="/api/v1/self/run-subscriptions",
        access="authenticated",
        mcp_tool="list_own_run_subscriptions",
        summary="列出当前用户的运行状态唤醒订阅",
        response_model=SubscriptionListResponse,
        tags=("runs",),
    )
    async def list_own_run_subscriptions(ctx: RequestContext) -> SubscriptionListResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        limit = _parse_int(q, "limit", default=20)
        assert limit is not None
        return await service.list_subscriptions(owner_user_id=ctx.principal.user_id, limit=limit)

    @registry.operation(
        op_id="create_own_run_subscription",
        method="POST",
        path="/api/v1/self/run-subscriptions",
        access="authenticated",
        mcp_tool="create_own_run_subscription",
        idempotency="client_id",
        summary="为用户自己的运行创建幂等状态唤醒订阅",
        request_model=CreateSubscriptionRequest,
        response_model=CreateSubscriptionEnvelope,
        tags=("runs",),
    )
    async def create_own_run_subscription(ctx: RequestContext, body: CreateSubscriptionRequest) -> CreateSubscriptionEnvelope:
        assert ctx.principal is not None
        await service.get_run(body.runId, owner_scope=ctx.principal.user_id)
        return await service.create_subscription(body, principal=ctx.principal)

    @registry.operation(
        op_id="cancel_own_run_subscription",
        method="DELETE",
        path="/api/v1/self/run-subscriptions/{subscription_id}",
        access="authenticated",
        mcp_tool="cancel_own_run_subscription",
        idempotency="revision_cas",
        summary="取消当前用户自己的运行唤醒订阅",
        response_model=RunSubscriptionResponse,
        tags=("runs",),
    )
    async def cancel_own_run_subscription(ctx: RequestContext) -> RunSubscriptionResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        rev = _parse_int(q, "revision", required=True)
        assert rev is not None
        return await service.cancel_subscription(
            ctx.path_params["subscription_id"], owner_user_id=ctx.principal.user_id, revision=rev
        )


def mount_run_sse_routes(
    app: FastAPI,
    service: RunService,
    resolve_context: Callable[[Request], Awaitable[RequestContext]],
    *,
    trusted_origin: str | None = None,
) -> None:
    """Mount SSE /stream routes cleanly with identical access & owner isolation guards."""

    async def _guard(request: Request, *, access: str) -> RequestContext:
        request_id_from(request)
        if getattr(request.app.state, "public_user_only", False) and access == "admin":
            raise ApiError(404, "PUBLIC_ENDPOINT_UNAVAILABLE", "此入口不提供该功能")
        ctx = await resolve_context(request)
        from backend.contracts.registry import OperationSpec
        from pydantic import BaseModel

        stub = OperationSpec(
            op_id=f"sse_{access}",
            method="GET",
            path=request.url.path,
            access=access,  # type: ignore[arg-type]
            summary="SSE stream",
            response_model=BaseModel,
            handler=lambda *_a: None,  # type: ignore[arg-type, return-value]
        )
        await enforce_access(stub, ctx, trusted_origin=trusted_origin)
        return ctx

    async def _admin_ctx(request: Request) -> RequestContext:
        return await _guard(request, access="admin")

    async def _self_ctx(request: Request) -> RequestContext:
        return await _guard(request, access="authenticated")

    @app.get("/api/v1/runs/{run_id}/stream", include_in_schema=False)
    async def stream_admin_run(run_id: str, ctx: RequestContext = Depends(_admin_ctx)) -> StreamingResponse:
        await service.get_run(run_id, owner_scope=None)
        gen = service.stream_run_sse(run_id, owner_scope=None)
        return StreamingResponse(
            gen,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Request-ID": ctx.request_id},
        )

    @app.get("/api/v1/self/runs/{run_id}/stream", include_in_schema=False)
    async def stream_own_run(run_id: str, ctx: RequestContext = Depends(_self_ctx)) -> StreamingResponse:
        assert ctx.principal is not None
        await service.get_run(run_id, owner_scope=ctx.principal.user_id)
        gen = service.stream_run_sse(run_id, owner_scope=ctx.principal.user_id)
        return StreamingResponse(
            gen,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Request-ID": ctx.request_id},
        )
