"""Single-source HTTP + MCP routes for credits and redeem codes."""
from __future__ import annotations

from backend.contracts.registry import OperationRegistry
from backend.core.errors import ApiError
from backend.core.security import RequestContext

from .models import (
    AdjustUserCreditsRequest,
    AdjustUserCreditsResponse,
    CreateRedeemBatchRequest,
    CreateRedeemBatchResponse,
    CreditBalanceResponse,
    CreditLedgerResponse,
    CreditReconciliationResponse,
    RedeemBatchCodesResponse,
    RedeemBatchListResponse,
    RedeemCodeRequest,
    RedeemResultResponse,
    VoidBatchRequest,
    VoidBatchResponse,
    VoidRedeemCodeRequest,
    VoidRedeemCodeResponse,
)
from .service import CreditService


def register_credit_routes(registry: OperationRegistry, service: CreditService) -> None:
    """Register credits & redeem operations onto the single-source OperationRegistry."""

    @registry.operation(
        op_id="get_own_credits",
        method="GET",
        path="/api/v1/self/credits",
        access="authenticated",
        mcp_tool="get_own_credits",
        summary="查询当前登录用户的积分余额与未结算预扣",
        response_model=CreditBalanceResponse,
        tags=("credits",),
    )
    async def get_own_credits(ctx: RequestContext) -> CreditBalanceResponse:
        assert ctx.principal is not None
        bal = await service.balance(ctx.principal.user_id)
        if ctx.principal.role == "admin":
            return bal.model_copy(update={"unlimited": True})
        return bal

    @registry.operation(
        op_id="list_own_credit_ledger",
        method="GET",
        path="/api/v1/self/credits/ledger",
        access="authenticated",
        mcp_tool="list_own_credit_ledger",
        summary="分页查询当前登录用户的积分流水",
        response_model=CreditLedgerResponse,
        tags=("credits",),
    )
    async def list_own_credit_ledger(ctx: RequestContext) -> CreditLedgerResponse:
        assert ctx.principal is not None
        query = dict(ctx.query_params)
        raw_limit = query.get("limit")
        if raw_limit is not None:
            try:
                limit = int(raw_limit)
            except ValueError as exc:
                raise ApiError(400, "INVALID_REQUEST", "limit 必须为整数") from exc
        else:
            limit = 20
        return await service.list_ledger(ctx.principal.user_id, limit=limit, cursor=query.get("cursor"))

    @registry.operation(
        op_id="redeem_credit_code",
        method="POST",
        path="/api/v1/self/credits/redeem",
        access="authenticated",
        mcp_tool="redeem_credit_code",
        summary="当前登录用户兑换积分卡密",
        request_model=RedeemCodeRequest,
        response_model=RedeemResultResponse,
        tags=("credits",),
    )
    async def redeem_credit_code(ctx: RequestContext, body: RedeemCodeRequest) -> RedeemResultResponse:
        assert ctx.principal is not None
        return await service.redeem(ctx.principal.user_id, body.code)

    @registry.operation(
        op_id="list_redeem_batches",
        method="GET",
        path="/api/v1/redeem-batches",
        access="admin",
        mcp_tool="list_redeem_batches",
        summary="列出全部卡密批次",
        response_model=RedeemBatchListResponse,
        tags=("credits",),
    )
    async def list_redeem_batches(_ctx: RequestContext) -> RedeemBatchListResponse:
        return await service.list_batches()

    @registry.operation(
        op_id="create_redeem_batch",
        method="POST",
        path="/api/v1/redeem-batches",
        access="admin",
        mcp_tool="create_redeem_batch",
        idempotency="client_id",
        summary="按幂等 batchId 创建卡密批次",
        request_model=CreateRedeemBatchRequest,
        response_model=CreateRedeemBatchResponse,
        tags=("credits",),
    )
    async def create_redeem_batch(ctx: RequestContext, body: CreateRedeemBatchRequest) -> CreateRedeemBatchResponse:
        actor = ctx.principal.user_id if ctx.principal else None
        return await service.create_batch(body, actor)

    @registry.operation(
        op_id="list_redeem_codes",
        method="GET",
        path="/api/v1/redeem-batches/{batch_id}/codes",
        access="admin",
        mcp_tool="list_redeem_codes",
        summary="查看指定批次的卡密明细",
        response_model=RedeemBatchCodesResponse,
        tags=("credits",),
    )
    async def list_redeem_codes(ctx: RequestContext) -> RedeemBatchCodesResponse:
        batch_id = ctx.path_params.get("batch_id", "")
        if not batch_id:
            raise ApiError(400, "INVALID_REQUEST", "缺少 batch_id")
        return await service.list_codes(batch_id)

    @registry.operation(
        op_id="void_redeem_code",
        method="POST",
        path="/api/v1/redeem-codes/{code_id}/void",
        access="admin",
        mcp_tool="void_redeem_code",
        summary="作废卡密并按需收回面值与停用无有效卡账号",
        request_model=VoidRedeemCodeRequest,
        response_model=VoidRedeemCodeResponse,
        tags=("credits",),
    )
    async def void_redeem_code(ctx: RequestContext, body: VoidRedeemCodeRequest) -> VoidRedeemCodeResponse:
        code_id = ctx.path_params.get("code_id", "")
        if not code_id:
            raise ApiError(400, "INVALID_REQUEST", "缺少 code_id")
        actor = ctx.principal.user_id if ctx.principal else None
        return await service.void_code(code_id, reclaim=body.reclaim, actor_id=actor)

    @registry.operation(
        op_id="adjust_user_credits",
        method="POST",
        path="/api/v1/users/{user_id}/credits/adjust",
        access="admin",
        idempotency="revision_cas",
        summary="管理员按 revision 乐观锁调整用户积分",
        request_model=AdjustUserCreditsRequest,
        response_model=AdjustUserCreditsResponse,
        tags=("credits",),
    )
    async def adjust_user_credits(ctx: RequestContext, body: AdjustUserCreditsRequest) -> AdjustUserCreditsResponse:
        user_id = ctx.path_params.get("user_id", "")
        if not user_id:
            raise ApiError(400, "INVALID_REQUEST", "缺少 user_id")
        actor = ctx.principal.user_id if ctx.principal else None
        return await service.adjust(user_id, body.revision, body.delta, body.note, actor)

    @registry.operation(
        op_id="get_credit_reconciliation",
        method="GET",
        path="/api/v1/credits/reconciliation",
        access="admin",
        mcp_tool="get_credit_reconciliation",
        summary="只读核对账本与余额及未结算预扣健康度",
        response_model=CreditReconciliationResponse,
        tags=("credits",),
    )
    async def get_credit_reconciliation(_ctx: RequestContext) -> CreditReconciliationResponse:
        return await service.reconciliation()

    @registry.operation(
        op_id="get_settings_credit_reconciliation",
        method="GET",
        path="/api/v1/settings/credits/reconciliation",
        access="admin",
        summary="前端积分对账页面读取入口",
        response_model=CreditReconciliationResponse,
        tags=("credits",),
    )
    async def get_settings_credit_reconciliation(_ctx: RequestContext) -> CreditReconciliationResponse:
        return await service.reconciliation()

    @registry.operation(
        op_id="list_own_credit_entries",
        method="GET",
        path="/api/v1/self/credits/entries",
        access="authenticated",
        summary="用户门户读取积分流水别名入口",
        response_model=CreditLedgerResponse,
        tags=("credits",),
    )
    async def list_own_credit_entries(ctx: RequestContext) -> CreditLedgerResponse:
        return await list_own_credit_ledger(ctx)

    @registry.operation(
        op_id="void_redeem_batch",
        method="POST",
        path="/api/v1/redeem-batches/{batch_id}/void",
        access="admin",
        summary="批量作废卡密批次中的有效或已兑卡密",
        request_model=VoidBatchRequest,
        response_model=VoidBatchResponse,
        tags=("credits",),
    )
    async def void_redeem_batch(ctx: RequestContext, body: VoidBatchRequest) -> VoidBatchResponse:
        batch_id = ctx.path_params.get("batch_id", "")
        if not batch_id:
            raise ApiError(400, "INVALID_REQUEST", "缺少 batch_id")
        actor = ctx.principal.user_id if ctx.principal else None
        return await service.void_batch(
            batch_id,
            reclaim=body.reclaim,
            include_redeemed=body.includeRedeemed,
            actor_id=actor,
        )
