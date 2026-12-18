"""Pydantic request and response schemas for credits, ledger, and redeem codes."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .units import has_at_most_two_decimals


class CreditBalanceResponse(BaseModel):
    balance: float
    reserved: float
    available: float
    revision: int
    unlimited: bool = False


class CreditEntryItem(BaseModel):
    entryId: str
    userId: str
    delta: float
    balanceAfter: float
    kind: Literal["redeem", "reserve", "settle", "reclaim", "adjust", "signup_grant"]
    refType: str
    refId: str
    idempotencyKey: str
    actorUserId: str | None = None
    note: str
    createdAt: str


class CreditLedgerResponse(BaseModel):
    items: list[CreditEntryItem]
    nextCursor: str | None = None
    hasMore: bool = False


class RedeemCodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=8, max_length=128)

    @field_validator("code")
    @classmethod
    def _strip_code(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 8:
            raise ValueError("兑换码长度不足")
        return cleaned


class RedeemResultResponse(BaseModel):
    redeemed: bool
    alreadyRedeemed: bool
    faceValue: float
    redeemedAt: str
    balance: CreditBalanceResponse
    nextAction: str = "get_own_credits"


class CreateRedeemBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batchId: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=1, max_length=160)
    faceValue: float = Field(ge=0.01, le=1_000_000)
    count: int = Field(ge=1, le=500)
    expiresAt: str | None = None
    packageId: str = Field(min_length=1, max_length=128)

    @field_validator("packageId")
    @classmethod
    def _strip_package_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("请为卡密批次绑定一个服务")
        return cleaned

    @field_validator("faceValue")
    @classmethod
    def _two_decimals(cls, value: float) -> float:
        if not has_at_most_two_decimals(value):
            raise ValueError("面值最多两位小数")
        return value


class RedeemBatchSummary(BaseModel):
    batchId: str
    name: str
    faceValue: float
    codeCount: int
    unused: int = 0
    redeemed: int = 0
    voided: int = 0
    expiresAt: str | None = None
    createdBy: str | None = None
    createdAt: str
    packageId: str | None = None


class CreateRedeemBatchResponse(BaseModel):
    batch: RedeemBatchSummary
    codes: list[str]
    created: bool
    recoverable: bool
    warning: str
    nextAction: str = "list_redeem_codes"


class RedeemBatchListResponse(BaseModel):
    batches: list[RedeemBatchSummary]
    nextAction: str = "create_redeem_batch"


class RedeemCodeDetail(BaseModel):
    codeId: str
    codeHint: str
    status: Literal["active", "redeemed", "voided"]
    faceValue: float
    code: str | None = None
    recoverable: bool = False
    createdAt: str = ""
    redeemedBy: str | None = None
    redeemedAt: str | None = None
    voidedAt: str | None = None
    voidedBy: str | None = None
    reclaimedFaceValue: float = 0.0


class RedeemBatchCodesResponse(BaseModel):
    batch: RedeemBatchSummary
    codes: list[RedeemCodeDetail]
    counts: dict[str, int] = Field(default_factory=lambda: {"unused": 0, "redeemed": 0, "voided": 0})
    recoverable: bool = False


class VoidRedeemCodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reclaim: bool = True


class VoidBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reclaim: bool = True
    includeRedeemed: bool = True


class VoidBatchResponse(BaseModel):
    batchId: str
    voided: int
    reclaimed: float
    shortfall: float
    suspendedUsers: list[str]
    nextAction: str = "list_redeem_codes"


class VoidRedeemCodeResponse(BaseModel):
    codeId: str
    status: Literal["voided"]
    reclaimedFaceValue: float
    reclaimed: float = 0.0
    shortfall: float
    suspendedUsers: list[str]
    warning: str | None = None
    nextAction: str = "list_redeem_batches"


class AdjustUserCreditsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    delta: float = Field(ge=-1_000_000, le=1_000_000)
    note: str = Field(min_length=1, max_length=200)

    @field_validator("delta")
    @classmethod
    def _valid_delta(cls, value: float) -> float:
        if value == 0 or not has_at_most_two_decimals(value):
            raise ValueError("调整积分必须为非零且最多两位小数")
        return value


class AdjustUserCreditsResponse(BaseModel):
    entry: CreditEntryItem
    balance: CreditBalanceResponse
    nextAction: str = "get_user"


class CreditMismatchItem(BaseModel):
    userId: str
    accountBalance: float
    ledgerSum: float


class OverRefundItem(BaseModel):
    runId: str
    reserved: float
    settled: float


class CreditReconciliationResponse(BaseModel):
    healthy: bool
    mismatchedBalances: list[CreditMismatchItem]
    openReserves: float
    overRefunded: list[OverRefundItem]
    totals: dict[str, float | int] = Field(
        default_factory=lambda: {"accounts": 0, "balance": 0.0, "reserved": 0.0, "usersWithReserved": 0}
    )
    accounts: list[dict[str, float | int | str | bool]] = Field(default_factory=list)
    nextAction: str
