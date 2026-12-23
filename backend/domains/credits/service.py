"""Credits business logic: reserve/settle-refund-only, redeem batches, voiding, and reconciliation."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any, Protocol
import uuid

from backend.core.errors import ApiError
from backend.core.pagination import decode_cursor, encode_cursor

from .models import (
    AdjustUserCreditsResponse,
    CreateRedeemBatchRequest,
    CreateRedeemBatchResponse,
    CreditBalanceResponse,
    CreditEntryItem,
    CreditLedgerResponse,
    CreditMismatchItem,
    CreditReconciliationResponse,
    OverRefundItem,
    RedeemBatchCodesResponse,
    RedeemBatchListResponse,
    RedeemBatchSummary,
    RedeemCodeDetail,
    RedeemResultResponse,
    VoidBatchRequest,
    VoidBatchResponse,
    VoidRedeemCodeResponse,
)
from .repo import CreditRepository, StoredBatch, StoredCode, StoredEntry, card_owner_id
from .units import format_points, from_units, generate_redeem_code, hash_redeem_code, normalize_redeem_code, to_units


class IdentityHook(Protocol):
    async def revoke_card_sessions(self, owner_id: str) -> int: ...

def _to_entry_item(entry: StoredEntry) -> CreditEntryItem:
    return CreditEntryItem(
        entryId=entry.entry_id,
        userId=entry.user_id,
        delta=from_units(entry.delta_units),
        balanceAfter=from_units(entry.balance_after_units),
        kind=entry.kind,
        refType=entry.ref_type,
        refId=entry.ref_id,
        idempotencyKey=entry.idempotency_key,
        actorUserId=entry.actor_user_id,
        note=entry.note,
        createdAt=entry.created_at,
    )


def _to_batch_summary(batch: StoredBatch) -> RedeemBatchSummary:
    return RedeemBatchSummary(
        batchId=batch.batch_id,
        name=batch.name,
        faceValue=from_units(batch.face_value_units),
        codeCount=batch.code_count,
        unused=batch.unused,
        redeemed=batch.redeemed,
        voided=batch.voided,
        expiresAt=batch.expires_at,
        createdBy=batch.created_by,
        createdAt=batch.created_at,
        packageId=batch.package_id,
    )


class CreditService:
    """Single source of credit ledger, CDK redemption, and reconciliation semantics."""

    def __init__(
        self,
        repo: CreditRepository,
        *,
        identity_hook: IdentityHook | None = None,
        package_validator: Callable[[str], Awaitable[None]] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._repo = repo
        self._identity = identity_hook
        self._package_validator = package_validator
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def bind_identity(self, identity_hook: IdentityHook) -> None:
        self._identity = identity_hook

    def bind_package_validator(self, validator: Callable[[str], Awaitable[None]]) -> None:
        self._package_validator = validator

    async def balance(self, user_id: str) -> CreditBalanceResponse:
        bal_u, res_u, rev = await self._repo.get_balance_summary(user_id)
        bal = from_units(bal_u)
        return CreditBalanceResponse(
            balance=bal,
            reserved=from_units(res_u),
            available=bal,  # Reserve already debited balance; never subtract reserved twice.
            revision=rev,
        )

    async def reserve(self, user_id: str, run_id: str, max_points: float) -> tuple[float, CreditBalanceResponse]:
        units = to_units(max_points)
        if units <= 0:
            return 0.0, await self.balance(user_id)
        applied, _entry, _rev = await self._repo.apply_delta(
            user_id=user_id,
            delta_units=-units,
            kind="reserve",
            ref_type="run",
            ref_id=run_id,
            idempotency_key=f"run_reserve:{run_id}",
            actor_user_id=user_id,
            note=f"运行预扣上限 {format_points(max_points)} 分",
        )
        current = await self.balance(user_id)
        if not applied and _entry is None:
            shortfall = from_units(max(0, units - to_units(current.available)))
            raise ApiError(
                402,
                "CREDIT_INSUFFICIENT",
                f"积分不足：本次最多需要 {format_points(max_points)} 分，当前可用 {format_points(current.available)} 分",
                details={
                    "required": from_units(units),
                    "balance": current.balance,
                    "reserved": current.reserved,
                    "available": current.available,
                    "shortfall": shortfall,
                    "nextAction": "redeem_code",
                },
            )
        return from_units(units), current

    async def settle(self, user_id: str, run_id: str, reserved_points: float, actual_points: float) -> tuple[float, CreditBalanceResponse]:
        """Refund unused reserve only; never charge extra beyond reserved_points."""
        reserved_u = max(0, to_units(reserved_points))
        actual_u = max(0, min(reserved_u, to_units(actual_points)))
        refund_u = reserved_u - actual_u
        await self._repo.apply_delta(
            user_id=user_id,
            delta_units=refund_u,
            kind="settle",
            ref_type="run",
            ref_id=run_id,
            idempotency_key=f"run_settle:{run_id}",
            actor_user_id=user_id,
            note=f"运行结算退还 {format_points(from_units(refund_u))} 分",
        )
        return from_units(actual_u), await self.balance(user_id)

    async def adjust(self, user_id: str, revision: int, delta: float, note: str, actor_id: str | None) -> AdjustUserCreditsResponse:
        delta_u = to_units(delta)
        applied, entry, _rev = await self._repo.apply_delta(
            user_id=user_id,
            delta_units=delta_u,
            kind="adjust",
            ref_type="user",
            ref_id=user_id,
            idempotency_key=f"admin_adjust:{uuid.uuid4().hex}",
            actor_user_id=actor_id,
            note=note,
            expected_revision=revision,
        )
        if not applied or entry is None:
            cur = await self.balance(user_id)
            raise ApiError(409, "CREDIT_INSUFFICIENT", "调整后余额不能为负", details={"balance": cur.balance})
        return AdjustUserCreditsResponse(entry=_to_entry_item(entry), balance=await self.balance(user_id))

    async def list_ledger(self, user_id: str, *, limit: int = 20, cursor: str | None = None) -> CreditLedgerResponse:
        if limit < 1 or limit > 100:
            raise ApiError(400, "INVALID_REQUEST", "分页条数必须在 1..100 之间")
        after_at: str | None = None
        after_id: str | None = None
        if cursor is not None:
            parsed = decode_cursor(cursor, expected_filter_hash=user_id)
            if not isinstance(parsed.get("at"), str) or not isinstance(parsed.get("id"), str):
                raise ApiError(400, "INVALID_CURSOR", "流水游标格式无效")
            after_at, after_id = parsed["at"], parsed["id"]
        rows = await self._repo.list_ledger(user_id, limit=limit, after_created_at=after_at, after_entry_id=after_id)
        has_more = len(rows) > limit
        page_rows = rows[:limit]
        next_cursor = (
            encode_cursor({"at": page_rows[-1].created_at, "id": page_rows[-1].entry_id}, filter_hash=user_id)
            if has_more and page_rows
            else None
        )
        return CreditLedgerResponse(items=[_to_entry_item(r) for r in page_rows], nextCursor=next_cursor, hasMore=has_more)

    async def create_batch(self, req: CreateRedeemBatchRequest, actor_id: str | None) -> CreateRedeemBatchResponse:
        package_id = req.packageId.strip()
        if not package_id:
            raise ApiError(400, "INVALID_REQUEST", "请为卡密批次绑定一个服务")
        if self._package_validator is not None:
            await self._package_validator(package_id)
        if req.expiresAt is not None:
            try:
                exp_dt = datetime.fromisoformat(req.expiresAt.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ApiError(400, "INVALID_REDEEM_EXPIRY", "有效期时间格式无效") from exc
            if exp_dt.tzinfo is None:
                raise ApiError(400, "INVALID_REDEEM_EXPIRY", "有效期必须包含时区偏移")
            if exp_dt <= self._clock():
                raise ApiError(400, "INVALID_REDEEM_EXPIRY", "有效期必须晚于当前时间")
        now_s = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        face_u = to_units(req.faceValue)
        candidate = StoredBatch(
            batch_id=req.batchId,
            name=req.name.strip(),
            face_value_units=face_u,
            code_count=req.count,
            package_id=package_id,
            expires_at=req.expiresAt,
            created_by=actor_id,
            created_at=now_s,
        )
        raw_codes: list[tuple[str, str, str]] = []
        for idx in range(req.count):
            plain = generate_redeem_code()
            raw_codes.append((f"{req.batchId}-{idx + 1:04d}", hash_redeem_code(plain), plain))

        created, stored_batch, stored_codes = await self._repo.create_batch(candidate, raw_codes)
        summary = _to_batch_summary(stored_batch)
        plains = [c.code_plain for c in stored_codes if c.code_plain]
        recoverable = len(plains) == stored_batch.code_count
        if created:
            warning = "卡密明文已保存，可随时在批次明细中回读；仍建议创建后立即留存。"
        else:
            diffs = []
            if stored_batch.name != req.name.strip():
                diffs.append("名称")
            if stored_batch.code_count != req.count:
                diffs.append("数量")
            if stored_batch.package_id != package_id:
                diffs.append("绑定服务")
            if stored_batch.code_count != req.count:
                diffs.append("数量")
            warning = f"批次 {stored_batch.batch_id} 已存在，返回原批次结果（未新建）。" + (
                f"本次提交的{'、'.join(diffs)}与既有批次不同，仍以原批次为准。" if diffs else ""
            )
        return CreateRedeemBatchResponse(
            batch=summary,
            codes=plains,
            created=created,
            recoverable=recoverable,
            warning=warning,
        )

    async def list_batches(self) -> RedeemBatchListResponse:
        rows = await self._repo.list_batches()
        return RedeemBatchListResponse(batches=[_to_batch_summary(b) for b in rows])

    async def list_codes(self, batch_id: str) -> RedeemBatchCodesResponse:
        found = await self._repo.get_batch_codes(batch_id)
        if found is None:
            raise ApiError(404, "REDEEM_BATCH_NOT_FOUND", "卡密批次不存在")
        batch, codes = found
        details = [
            RedeemCodeDetail(
                codeId=c.code_id,
                codeHint=c.code_plain[-4:] if c.code_plain else "",
                status=c.status,
                faceValue=from_units(c.face_value_units),
                code=c.code_plain or None,
                recoverable=bool(c.code_plain),
                createdAt=batch.created_at,
                redeemedBy=c.redeemed_by,
                redeemedAt=c.redeemed_at,
                voidedAt=c.voided_at,
                voidedBy=c.voided_by,
                reclaimedFaceValue=from_units(c.reclaimed_units),
            )
            for c in codes
        ]
        counts = {"unused": batch.unused, "redeemed": batch.redeemed, "voided": batch.voided}
        recoverable = bool(details) and any(d.recoverable for d in details)
        return RedeemBatchCodesResponse(
            batch=_to_batch_summary(batch),
            codes=details,
            counts=counts,
            recoverable=recoverable,
        )

    async def inspect_code_for_cdk(self, raw_code: str) -> tuple[StoredCode, bool]:
        normalized = normalize_redeem_code(raw_code)
        if not normalized:
            raise ApiError(400, "INVALID_REDEEM_CODE", "请输入卡密")
        code = await self._repo.get_code_by_hash(hash_redeem_code(normalized))
        if code is None or code.status == "voided":
            raise ApiError(404, "REDEEM_CODE_INVALID", "卡密无效")
        now_s = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        if code.expires_at is not None and code.expires_at <= now_s:
            raise ApiError(409, "REDEEM_CODE_EXPIRED", "卡密已过期")
        return code, True

    async def active_package_for_code_id(self, code_id: str) -> str | None:
        now_s = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        return await self._repo.active_package_for_code_id(code_id, now_s)

    async def get_card_for_session(self, code_id: str) -> StoredCode | None:
        code = await self._repo.get_code_by_id(code_id)
        if code is None or code.status == "voided" or not code.package_id:
            return None
        now_s = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        if code.expires_at is not None and code.expires_at <= now_s:
            return None
        return code

    async def ensure_card_wallet(self, code: StoredCode) -> None:
        await self._repo.ensure_card_wallet(code)

    async def claim_code_for_cdk(self, raw_code: str, user_id: str) -> tuple[str, StoredCode]:
        normalized = normalize_redeem_code(raw_code)
        if not normalized:
            raise ApiError(400, "INVALID_REDEEM_CODE", "请输入卡密")
        status, code = await self._repo.redeem_code(hash_redeem_code(normalized), user_id, self._clock())
        if status == "not_found" or code is None:
            raise ApiError(404, "REDEEM_CODE_INVALID", "卡密无效")
        if status == "expired":
            raise ApiError(409, "REDEEM_CODE_EXPIRED", "卡密已过期")
        return status, code

    async def redeem(self, user_id: str, raw_code: str) -> RedeemResultResponse:
        normalized = normalize_redeem_code(raw_code)
        if not normalized:
            raise ApiError(400, "INVALID_REDEEM_CODE", "请输入兑换码")
        status, code = await self._repo.redeem_code(hash_redeem_code(normalized), user_id, self._clock())
        if status == "not_found" or code is None:
            raise ApiError(404, "REDEEM_CODE_INVALID", "兑换码无效")
        if status == "expired":
            raise ApiError(409, "REDEEM_CODE_EXPIRED", "兑换码已过期")
        if status == "already":
            if code.redeemed_by != user_id:
                raise ApiError(409, "REDEEM_CODE_USED", "兑换码已被使用")
            return RedeemResultResponse(
                redeemed=False,
                alreadyRedeemed=True,
                faceValue=from_units(code.face_value_units),
                redeemedAt=code.redeemed_at or "",
                balance=await self.balance(user_id),
            )
        if self._identity is not None:
            await self._identity.reactivate_for_card(user_id)
        return RedeemResultResponse(
            redeemed=True,
            alreadyRedeemed=False,
            faceValue=from_units(code.face_value_units),
            redeemedAt=code.redeemed_at or "",
            balance=await self.balance(user_id),
        )

    async def void_code(self, code_id: str, *, reclaim: bool, actor_id: str | None) -> VoidRedeemCodeResponse:
        updated, reclaimed_u, shortfall_u = await self._repo.void_code(
            code_id, reclaim=reclaim, actor_user_id=actor_id, now=self._clock()
        )
        revoked_owners: list[str] = []
        if self._identity is not None:
            owner = card_owner_id(updated.code_id)
            if await self._identity.revoke_card_sessions(owner) > 0:
                revoked_owners.append(owner)
        shortfall = from_units(shortfall_u)
        warning = (
            f"卡密剩余余额不足以全额收回，已扣至余额为 0；已消费 {format_points(shortfall)} 分"
            if shortfall_u > 0
            else None
        )
        reclaimed_pts = from_units(reclaimed_u)
        return VoidRedeemCodeResponse(
            codeId=updated.code_id,
            status="voided",
            reclaimedFaceValue=reclaimed_pts,
            reclaimed=reclaimed_pts,
            shortfall=shortfall,
            suspendedUsers=revoked_owners,
            warning=warning,
        )
    async def void_batch(
        self, batch_id: str, *, reclaim: bool, include_redeemed: bool, actor_id: str | None
    ) -> VoidBatchResponse:
        codes_resp = await self.list_codes(batch_id)
        voided_count = 0
        reclaimed_total = 0.0
        shortfall_total = 0.0
        suspended_all: list[str] = []
        for item in codes_resp.codes:
            if item.status == "voided":
                continue
            if item.status == "redeemed" and not include_redeemed:
                continue
            res = await self.void_code(item.codeId, reclaim=reclaim, actor_id=actor_id)
            voided_count += 1
            reclaimed_total += res.reclaimedFaceValue
            shortfall_total += res.shortfall
            for u in res.suspendedUsers:
                if u not in suspended_all:
                    suspended_all.append(u)
        return VoidBatchResponse(
            batchId=batch_id,
            voided=voided_count,
            reclaimed=round(reclaimed_total, 2),
            shortfall=round(shortfall_total, 2),
            suspendedUsers=suspended_all,
        )

    async def has_active_redeemed_code(self, user_id: str) -> bool:
        return await self._repo.has_active_redeemed_code(user_id)

    async def reconciliation(self) -> CreditReconciliationResponse:
        mismatched, open_res_u, over_ref = await self._repo.reconciliation()
        acct_rows = await self._repo.list_account_reconciliations()
        accounts: list[dict[str, float | int | str | bool]] = []
        total_bal_u = 0
        total_res_u = 0
        users_with_reserved = 0
        for uid, bal_u, ledger_u, res_u in acct_rows:
            total_bal_u += bal_u
            total_res_u += res_u
            if res_u > 0:
                users_with_reserved += 1
            accounts.append(
                {
                    "userId": uid,
                    "balance": from_units(bal_u),
                    "ledgerTotal": from_units(ledger_u),
                    "reserved": from_units(res_u),
                    "available": from_units(bal_u),
                    "balanceMatchesLedger": bal_u == ledger_u,
                }
            )
        healthy = len(mismatched) == 0 and len(over_ref) == 0
        return CreditReconciliationResponse(
            healthy=healthy,
            mismatchedBalances=[
                CreditMismatchItem(userId=u, accountBalance=from_units(b), ledgerSum=from_units(s))
                for u, b, s in mismatched
            ],
            openReserves=from_units(open_res_u),
            overRefunded=[
                OverRefundItem(runId=rid, reserved=from_units(r), settled=from_units(s))
                for rid, r, s in over_ref
            ],
            totals={
                "accounts": len(accounts),
                "balance": from_units(total_bal_u),
                "reserved": from_units(total_res_u),
                "usersWithReserved": users_with_reserved,
            },
            accounts=accounts,
            nextAction="inspect_credit_ledger" if not healthy else "get_own_credits",
        )
