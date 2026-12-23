"""Credits repository protocol with PostgreSQL and in-memory implementations."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import threading
from typing import Any, Literal, Protocol
import uuid

from backend.core.db import Database
from backend.core.errors import ApiError

CreditKind = Literal["redeem", "reserve", "settle", "reclaim", "adjust", "signup_grant"]
CodeStatus = Literal["active", "redeemed", "voided"]
CARD_OWNER_PREFIX = "card:"


def card_owner_id(code_id: str) -> str:
    return f"{CARD_OWNER_PREFIX}{code_id}"


@dataclass(frozen=True, slots=True)
class StoredAccount:
    user_id: str
    balance_units: int
    revision: int
    updated_at: str


@dataclass(frozen=True, slots=True)
class StoredEntry:
    entry_id: str
    user_id: str
    delta_units: int
    balance_after_units: int
    kind: CreditKind
    ref_type: str
    ref_id: str
    idempotency_key: str
    actor_user_id: str | None
    note: str
    created_at: str


@dataclass(frozen=True, slots=True)
class StoredBatch:
    batch_id: str
    name: str
    face_value_units: int
    code_count: int
    package_id: str | None
    expires_at: str | None
    created_by: str | None
    created_at: str
    unused: int = 0
    redeemed: int = 0
    voided: int = 0


@dataclass(frozen=True, slots=True)
class StoredCode:
    code_id: str
    batch_id: str
    code_hash: str
    code_plain: str
    face_value_units: int
    expires_at: str | None
    package_id: str | None
    status: CodeStatus
    redeemed_by: str | None
    redeemed_at: str | None
    voided_by: str | None
    voided_at: str | None
    refund_entry_id: str | None
    reclaimed_units: int


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(value)


def _now_iso(clock: Callable[[], datetime]) -> str:
    return clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class CreditRepository(Protocol):
    async def get_balance_summary(self, user_id: str) -> tuple[int, int, int]: ...
    async def apply_delta(
        self,
        *,
        user_id: str,
        delta_units: int,
        kind: CreditKind,
        ref_type: str,
        ref_id: str,
        idempotency_key: str,
        actor_user_id: str | None,
        note: str,
        expected_revision: int | None = None,
    ) -> tuple[bool, StoredEntry | None, int]: ...
    async def list_ledger(
        self, user_id: str, *, limit: int, after_created_at: str | None, after_entry_id: str | None
    ) -> list[StoredEntry]: ...
    async def create_batch(
        self, batch: StoredBatch, codes: list[tuple[str, str, str]]
    ) -> tuple[bool, StoredBatch, list[StoredCode]]: ...
    async def list_batches(self) -> list[StoredBatch]: ...
    async def get_batch_codes(self, batch_id: str) -> tuple[StoredBatch, list[StoredCode]] | None: ...
    async def get_code_by_hash(self, code_hash: str) -> StoredCode | None: ...
    async def active_package_for_code_id(self, code_id: str, now_s: str) -> str | None: ...
    async def get_code_by_id(self, code_id: str) -> StoredCode | None: ...
    async def redeem_code(self, code_hash: str, user_id: str, now: datetime) -> tuple[str, StoredCode | None]: ...
    async def void_code(self, code_id: str, *, reclaim: bool, actor_user_id: str | None, now: datetime) -> tuple[StoredCode, int, int]: ...
    async def has_active_redeemed_code(self, user_id: str) -> bool: ...
    async def get_code_by_id(self, code_id: str) -> StoredCode | None: ...
    async def ensure_card_wallet(self, code: StoredCode) -> None: ...
    async def redeem_code(self, code_hash: str, user_id: str, now: datetime) -> tuple[str, StoredCode | None]: ...


class MemoryCreditRepo:
    """Thread-safe in-memory repository preserving PostgreSQL ledger & CAS invariants."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._accounts: dict[str, StoredAccount] = {}
        self._entries: list[StoredEntry] = []
        self._by_idempotency: dict[str, StoredEntry] = {}
        self._batches: dict[str, StoredBatch] = {}
        self._codes_by_id: dict[str, StoredCode] = {}
        self._codes_by_hash: dict[str, str] = {}

    def _reserved_units_locked(self, user_id: str) -> int:
        reserves: dict[str, int] = {}
        settled: set[str] = set()
        for entry in self._entries:
            if entry.user_id != user_id or entry.ref_type != "run":
                continue
            if entry.kind == "reserve":
                reserves[entry.ref_id] = -entry.delta_units
            elif entry.kind == "settle":
                settled.add(entry.ref_id)
        return sum(amount for rid, amount in reserves.items() if rid not in settled)

    def _apply_delta_locked(
        self,
        *,
        user_id: str,
        delta_units: int,
        kind: CreditKind,
        ref_type: str,
        ref_id: str,
        idempotency_key: str,
        actor_user_id: str | None,
        note: str,
        expected_revision: int | None = None,
    ) -> tuple[bool, StoredEntry | None, int]:
        existing = self._by_idempotency.get(idempotency_key)
        if existing is not None:
            cur_rev = self._accounts[user_id].revision if user_id in self._accounts else 0
            return False, existing, cur_rev
        acc = self._accounts.get(user_id)
        current_balance = acc.balance_units if acc else 0
        current_rev = acc.revision if acc else 0
        if expected_revision is not None and current_rev != expected_revision:
            raise ApiError(
                409,
                "CREDIT_REVISION_CONFLICT",
                "积分账户已变化，请重新读取",
                details={"currentRevision": current_rev},
            )
        next_balance = current_balance + delta_units
        if next_balance < 0:
            return False, None, current_rev
        now_s = _now_iso(self._clock)
        next_rev = current_rev + 1
        self._accounts[user_id] = StoredAccount(user_id=user_id, balance_units=next_balance, revision=next_rev, updated_at=now_s)
        entry = StoredEntry(
            entry_id=str(uuid.uuid4()),
            user_id=user_id,
            delta_units=delta_units,
            balance_after_units=next_balance,
            kind=kind,
            ref_type=ref_type,
            ref_id=ref_id,
            idempotency_key=idempotency_key,
            actor_user_id=actor_user_id,
            note=note,
            created_at=now_s,
        )
        self._entries.append(entry)
        self._by_idempotency[idempotency_key] = entry
        return True, entry, next_rev

    async def get_balance_summary(self, user_id: str) -> tuple[int, int, int]:
        with self._lock:
            acc = self._accounts.get(user_id)
            balance = acc.balance_units if acc else 0
            rev = acc.revision if acc else 0
            return balance, self._reserved_units_locked(user_id), rev

    async def apply_delta(
        self,
        *,
        user_id: str,
        delta_units: int,
        kind: CreditKind,
        ref_type: str,
        ref_id: str,
        idempotency_key: str,
        actor_user_id: str | None,
        note: str,
        expected_revision: int | None = None,
    ) -> tuple[bool, StoredEntry | None, int]:
        with self._lock:
            return self._apply_delta_locked(
                user_id=user_id,
                delta_units=delta_units,
                kind=kind,
                ref_type=ref_type,
                ref_id=ref_id,
                idempotency_key=idempotency_key,
                actor_user_id=actor_user_id,
                note=note,
                expected_revision=expected_revision,
            )

    async def list_ledger(
        self, user_id: str, *, limit: int, after_created_at: str | None, after_entry_id: str | None
    ) -> list[StoredEntry]:
        with self._lock:
            rows = [e for e in self._entries if e.user_id == user_id]
            rows.sort(key=lambda e: (e.created_at, e.entry_id), reverse=True)
            if after_created_at is not None and after_entry_id is not None:
                rows = [e for e in rows if (e.created_at, e.entry_id) < (after_created_at, after_entry_id)]
            return rows[: limit + 1]

    async def create_batch(
        self, batch: StoredBatch, codes: list[tuple[str, str, str]]
    ) -> tuple[bool, StoredBatch, list[StoredCode]]:
        with self._lock:
            existing = self._batches.get(batch.batch_id)
            if existing is not None:
                existing_codes = sorted(
                    (c for c in self._codes_by_id.values() if c.batch_id == existing.batch_id),
                    key=lambda c: c.code_id,
                )
                return False, existing, existing_codes
            self._batches[batch.batch_id] = batch
            created_codes: list[StoredCode] = []
            for code_id, code_hash, code_plain in codes:
                item = StoredCode(
                    code_id=code_id,
                    batch_id=batch.batch_id,
                    code_hash=code_hash,
                    code_plain=code_plain,
                    face_value_units=batch.face_value_units,
                    expires_at=batch.expires_at,
                    package_id=batch.package_id,
                    status="active",
                    redeemed_by=None,
                    redeemed_at=None,
                    voided_by=None,
                    voided_at=None,
                    refund_entry_id=None,
                    reclaimed_units=0,
                )
                self._codes_by_id[code_id] = item
                self._codes_by_id[code_id] = item
                self._codes_by_hash[code_hash] = code_id
                created_codes.append(item)
                owner = card_owner_id(code_id)
                if owner not in self._accounts:
                    if batch.face_value_units > 0:
                        self._apply_delta_locked(
                            user_id=owner,
                            delta_units=batch.face_value_units,
                            kind="redeem",
                            ref_type="redeem_code",
                            ref_id=code_id,
                            idempotency_key=f"card-init:{code_id}",
                            actor_user_id=batch.created_by,
                            note=f"卡密初始面额 {code_plain[-4:]}",
                        )
                    else:
                        self._accounts[owner] = StoredAccount(owner, 0, 1, _now_iso(self._clock))
            return True, batch, created_codes
    async def list_batches(self) -> list[StoredBatch]:
        with self._lock:
            counts: dict[str, list[int]] = {}
            for c in self._codes_by_id.values():
                bucket = counts.setdefault(c.batch_id, [0, 0, 0])
                if c.status == "active":
                    bucket[0] += 1
                elif c.status == "redeemed":
                    bucket[1] += 1
                elif c.status == "voided":
                    bucket[2] += 1
            out: list[StoredBatch] = []
            for b in sorted(self._batches.values(), key=lambda x: (x.created_at, x.batch_id), reverse=True):
                u, rd, v = counts.get(b.batch_id, [0, 0, 0])
                out.append(
                    StoredBatch(
                        b.batch_id,
                        b.name,
                        b.face_value_units,
                        b.code_count,
                        b.package_id,
                        b.expires_at,
                        b.created_by,
                        b.created_at,
                        unused=u,
                        redeemed=rd,
                        voided=v,
                    )
                )
            return out

    async def get_batch_codes(self, batch_id: str) -> tuple[StoredBatch, list[StoredCode]] | None:
        with self._lock:
            batch = self._batches.get(batch_id)
            if batch is None:
                return None
            codes = sorted((c for c in self._codes_by_id.values() if c.batch_id == batch_id), key=lambda c: c.code_id)
            u = sum(1 for c in codes if c.status == "active")
            rd = sum(1 for c in codes if c.status == "redeemed")
            v = sum(1 for c in codes if c.status == "voided")
            enriched = StoredBatch(
                batch.batch_id,
                batch.name,
                batch.face_value_units,
                batch.code_count,
                batch.package_id,
                batch.expires_at,
                batch.created_by,
                batch.created_at,
                unused=u,
                redeemed=rd,
                voided=v,
            )
            return enriched, codes

    async def active_package_for_code_id(self, code_id: str, now_s: str) -> str | None:
        with self._lock:
            row = self._codes_by_id.get(code_id)
            return row.package_id if row and row.status != "voided" and (not row.expires_at or row.expires_at > now_s) else None

    async def get_code_by_hash(self, code_hash: str) -> StoredCode | None:
        with self._lock:
            cid = self._codes_by_hash.get(code_hash)
            return self._codes_by_id.get(cid) if cid else None

    async def get_code_by_id(self, code_id: str) -> StoredCode | None:
        with self._lock:
            return self._codes_by_id.get(code_id)

    async def ensure_card_wallet(self, code: StoredCode) -> None:
        with self._lock:
            owner = card_owner_id(code.code_id)
            if owner in self._accounts:
                return
            if code.face_value_units > 0:
                self._apply_delta_locked(
                    user_id=owner,
                    delta_units=code.face_value_units,
                    kind="redeem",
                    ref_type="redeem_code",
                    ref_id=code.code_id,
                    idempotency_key=f"card-init:{code.code_id}",
                    actor_user_id=None,
                    note=f"卡密初始面额 {code.code_plain[-4:]}",
                )
            else:
                self._accounts[owner] = StoredAccount(owner, 0, 1, _now_iso(self._clock))
    async def redeem_code(self, code_hash: str, user_id: str, now: datetime) -> tuple[str, StoredCode | None]:
        with self._lock:
            cid = self._codes_by_hash.get(code_hash)
            if cid is None:
                return "not_found", None
            code = self._codes_by_id[cid]
            if code.status == "voided":
                return "not_found", None
            if code.status == "redeemed":
                return "already", code
            if code.expires_at is not None and code.expires_at <= now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"):
                return "expired", code
            now_s = now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            updated = StoredCode(
                code_id=code.code_id,
                batch_id=code.batch_id,
                code_hash=code.code_hash,
                code_plain=code.code_plain,
                face_value_units=code.face_value_units,
                expires_at=code.expires_at,
                package_id=code.package_id,
                status="redeemed",
                redeemed_by=user_id,
                redeemed_at=now_s,
                voided_by=None,
                voided_at=None,
                refund_entry_id=None,
                reclaimed_units=0,
            )
            self._codes_by_id[cid] = updated
            self._apply_delta_locked(
                user_id=user_id,
                delta_units=code.face_value_units,
                kind="redeem",
                ref_type="redeem_code",
                ref_id=code.code_id,
                idempotency_key=f"redeem:{code.code_id}",
                actor_user_id=user_id,
                note=f"兑换卡密 {code.code_plain[-4:]}",
            )
            return "redeemed", updated

    async def void_code(self, code_id: str, *, reclaim: bool, actor_user_id: str | None, now: datetime) -> tuple[StoredCode, int, int]:
        with self._lock:
            code = self._codes_by_id.get(code_id)
            if code is None:
                raise ApiError(404, "REDEEM_CODE_NOT_FOUND", "卡密不存在")
            if code.status == "voided":
                return code, code.reclaimed_units, 0
            now_s = now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            reclaimed = 0
            shortfall = 0
            refund_entry_id: str | None = None
            if reclaim:
                owner = card_owner_id(code.code_id)
                acc = self._accounts.get(owner)
                if acc is None and code.redeemed_by:
                    owner = code.redeemed_by
                    acc = self._accounts.get(owner)
                if acc is not None:
                    avail = acc.balance_units
                    reclaimed = min(avail, code.face_value_units)
                    shortfall = code.face_value_units - reclaimed
                    if reclaimed > 0:
                        _, entry, _ = self._apply_delta_locked(
                            user_id=owner,
                            delta_units=-reclaimed,
                            kind="reclaim",
                            ref_type="redeem_code",
                            ref_id=code.code_id,
                            idempotency_key=f"reclaim:{code.code_id}",
                            actor_user_id=actor_user_id,
                            note=f"作废卡密回收 {code.code_plain[-4:]}",
                        )
                        refund_entry_id = entry.entry_id if entry else None
            updated = StoredCode(
                code_id=code.code_id,
                batch_id=code.batch_id,
                code_hash=code.code_hash,
                code_plain=code.code_plain,
                face_value_units=code.face_value_units,
                expires_at=code.expires_at,
                package_id=code.package_id,
                status="voided",
                redeemed_by=code.redeemed_by,
                redeemed_at=code.redeemed_at,
                voided_by=actor_user_id,
                voided_at=now_s,
                refund_entry_id=refund_entry_id,
                reclaimed_units=reclaimed,
            )
            self._codes_by_id[code_id] = updated
            return updated, reclaimed, shortfall

    async def has_active_redeemed_code(self, user_id: str) -> bool:
        with self._lock:
            now_s = _now_iso(self._clock)
            return any(
                c.status == "redeemed"
                and c.redeemed_by == user_id
                and (c.expires_at is None or c.expires_at > now_s)
                for c in self._codes_by_id.values()
            )

    async def reconciliation(self) -> tuple[list[tuple[str, int, int]], int, list[tuple[str, int, int]]]:
        with self._lock:
            sums: dict[str, int] = {}
            reserves: dict[str, int] = {}
            settles: dict[str, int] = {}
            for entry in self._entries:
                sums[entry.user_id] = sums.get(entry.user_id, 0) + entry.delta_units
                if entry.ref_type == "run":
                    if entry.kind == "reserve":
                        reserves[entry.ref_id] = reserves.get(entry.ref_id, 0) + (-entry.delta_units)
                    elif entry.kind == "settle":
                        settles[entry.ref_id] = settles.get(entry.ref_id, 0) + entry.delta_units
            mismatched = [
                (uid, acc.balance_units, sums.get(uid, 0))
                for uid, acc in sorted(self._accounts.items())
                if acc.balance_units != sums.get(uid, 0)
            ]
            open_reserves = sum(amt for rid, amt in reserves.items() if rid not in settles)
            over_refunded = [
                (rid, reserves.get(rid, 0), amt)
                for rid, amt in sorted(settles.items())
                if amt > reserves.get(rid, 0)
            ]
            return mismatched, open_reserves, over_refunded

    async def list_account_reconciliations(self) -> list[tuple[str, int, int, int]]:
        with self._lock:
            sums: dict[str, int] = {}
            for entry in self._entries:
                sums[entry.user_id] = sums.get(entry.user_id, 0) + entry.delta_units
            out: list[tuple[str, int, int, int]] = []
            for uid, acc in sorted(self._accounts.items()):
                res_u = self._reserved_units_locked(uid)
                out.append((uid, acc.balance_units, sums.get(uid, 0), res_u))
            return out


class PostgresCreditRepo:
    """PostgreSQL implementation targeting credit_accounts, credit_entries, redeem_batches, redeem_codes."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def get_balance_summary(self, user_id: str) -> tuple[int, int, int]:
        async with self._db.read_only_tx() as cur:
            await cur.execute("SELECT balance, revision FROM credit_accounts WHERE user_id = %s", (user_id,))
            acc = await cur.fetchone()
            await cur.execute(
                """
                SELECT COALESCE(SUM(-delta), 0)
                FROM credit_entries r
                WHERE r.user_id = %s AND r.ref_type = 'run' AND r.kind = 'reserve'
                  AND NOT EXISTS (
                    SELECT 1 FROM credit_entries s
                    WHERE s.ref_type = 'run' AND s.ref_id = r.ref_id AND s.kind = 'settle'
                  )
                """,
                (user_id,),
            )
            res_row = await cur.fetchone()
            return (int(acc[0]) if acc else 0, int(res_row[0]) if res_row else 0, int(acc[1]) if acc else 0)

    async def apply_delta(
        self,
        *,
        user_id: str,
        delta_units: int,
        kind: CreditKind,
        ref_type: str,
        ref_id: str,
        idempotency_key: str,
        actor_user_id: str | None,
        note: str,
        expected_revision: int | None = None,
    ) -> tuple[bool, StoredEntry | None, int]:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                SELECT entry_id, user_id, delta, balance_after, kind, ref_type, ref_id,
                       idempotency_key, actor_user_id, note, created_at
                FROM credit_entries WHERE idempotency_key = %s
                """,
                (idempotency_key,),
            )
            dup = await cur.fetchone()
            if dup is not None:
                await cur.execute("SELECT revision FROM credit_accounts WHERE user_id = %s", (user_id,))
                rev_row = await cur.fetchone()
                return (
                    False,
                    StoredEntry(dup[0], dup[1], int(dup[2]), int(dup[3]), dup[4], dup[5], dup[6], dup[7], dup[8], dup[9], _iso(dup[10])),
                    int(rev_row[0]) if rev_row else 0,
                )
            await cur.execute("SELECT balance, revision FROM credit_accounts WHERE user_id = %s FOR UPDATE", (user_id,))
            acc = await cur.fetchone()
            cur_balance = int(acc[0]) if acc is not None else 0
            cur_rev = int(acc[1]) if acc is not None else 0
            if expected_revision is not None and cur_rev != expected_revision:
                raise ApiError(409, "CREDIT_REVISION_CONFLICT", "积分账户已变化，请重新读取", details={"currentRevision": cur_rev})
            next_balance = cur_balance + delta_units
            if next_balance < 0:
                return False, None, cur_rev
            next_rev = cur_rev + 1
            if acc is None:
                await cur.execute(
                    "INSERT INTO credit_accounts (user_id, balance, revision) VALUES (%s, %s, 1) ON CONFLICT (user_id) DO NOTHING RETURNING revision",
                    (user_id, next_balance),
                )
                inserted = await cur.fetchone()
                if inserted is None:
                    await cur.execute("SELECT revision FROM credit_accounts WHERE user_id = %s", (user_id,))
                    row_now = await cur.fetchone()
                    actual_rev = int(row_now[0]) if row_now is not None else 0
                    raise ApiError(409, "CREDIT_REVISION_CONFLICT", "积分账户已变化，请重新读取", details={"currentRevision": actual_rev})
            else:
                await cur.execute(
                    "UPDATE credit_accounts SET balance = %s, revision = %s, updated_at = clock_timestamp() WHERE user_id = %s AND revision = %s",
                    (next_balance, next_rev, user_id, cur_rev),
                )
            entry_id = str(uuid.uuid4())
            await cur.execute(
                """
                INSERT INTO credit_entries
                  (entry_id, user_id, delta, balance_after, kind, ref_type, ref_id, idempotency_key, actor_user_id, note)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING created_at
                """,
                (entry_id, user_id, delta_units, next_balance, kind, ref_type, ref_id, idempotency_key, actor_user_id, note),
            )
            created_row = await cur.fetchone()
            return (
                True,
                StoredEntry(
                    entry_id, user_id, delta_units, next_balance, kind, ref_type, ref_id,
                    idempotency_key, actor_user_id, note, _iso(created_row[0]),
                ),
                next_rev,
            )

    async def list_ledger(
        self, user_id: str, *, limit: int, after_created_at: str | None, after_entry_id: str | None
    ) -> list[StoredEntry]:
        async with self._db.read_only_tx() as cur:
            if after_created_at is not None and after_entry_id is not None:
                await cur.execute(
                    """
                    SELECT entry_id, user_id, delta, balance_after, kind, ref_type, ref_id,
                           idempotency_key, actor_user_id, note, created_at
                    FROM credit_entries
                    WHERE user_id = %s AND (created_at, entry_id) < (%s::timestamptz, %s)
                    ORDER BY created_at DESC, entry_id DESC
                    LIMIT %s
                    """,
                    (user_id, after_created_at, after_entry_id, limit + 1),
                )
            else:
                await cur.execute(
                    """
                    SELECT entry_id, user_id, delta, balance_after, kind, ref_type, ref_id,
                           idempotency_key, actor_user_id, note, created_at
                    FROM credit_entries
                    WHERE user_id = %s
                    ORDER BY created_at DESC, entry_id DESC
                    LIMIT %s
                    """,
                    (user_id, limit + 1),
                )
            rows = await cur.fetchall()
            return [
                StoredEntry(r[0], r[1], int(r[2]), int(r[3]), r[4], r[5], r[6], r[7], r[8], r[9], _iso(r[10]))
                for r in rows
            ]

    async def create_batch(
        self, batch: StoredBatch, codes: list[tuple[str, str, str]]
    ) -> tuple[bool, StoredBatch, list[StoredCode]]:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                INSERT INTO redeem_batches (batch_id, name, face_value, code_count, package_id, expires_at, created_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (batch_id) DO NOTHING
                RETURNING created_at
                """,
                (batch.batch_id, batch.name, batch.face_value_units, batch.code_count, batch.package_id, batch.expires_at, batch.created_by),
            )
            inserted = await cur.fetchone()
            if inserted is not None:
                    await cur.execute(
                        """
                        INSERT INTO redeem_codes (code_id, batch_id, code_hash, code_plain, status)
                        VALUES (%s, %s, %s, %s, 'active')
                        """,
                        (code_id, batch.batch_id, code_hash, code_plain),
                    )
                    owner = card_owner_id(code_id)
                    await cur.execute(
                        "INSERT INTO credit_accounts (user_id, balance, revision) VALUES (%s, %s, 1) ON CONFLICT DO NOTHING",
                        (owner, batch.face_value_units),
                    )
                    if batch.face_value_units > 0:
                        await cur.execute(
                            """
                            INSERT INTO credit_entries (entry_id, user_id, delta, balance_after, kind, ref_type, ref_id, idempotency_key, actor_user_id, note)
                            VALUES (%s, %s, %s, %s, 'redeem', 'redeem_code', %s, %s, %s, %s)
                            ON CONFLICT (idempotency_key) DO NOTHING
                            """,
                            (
                                f"card-init-{code_id}"[:128],
                                owner,
                                batch.face_value_units,
                                batch.face_value_units,
                                code_id,
                                f"card-init:{code_id}",
                                batch.created_by,
                                f"卡密初始面额 {code_plain[-4:]}",
                            ),
                        )
            await cur.execute(
                "SELECT batch_id, name, face_value, code_count, package_id, expires_at, created_by, created_at FROM redeem_batches WHERE batch_id = %s",
                (batch.batch_id,),
            )
            b = await cur.fetchone()
            stored_batch = StoredBatch(b[0], b[1], int(b[2]), int(b[3]), b[4], _iso(b[5]) if b[5] else None, b[6], _iso(b[7]))
            await cur.execute(
                """
                SELECT code_id, batch_id, code_hash, code_plain, status, redeemed_by, redeemed_at,
                       voided_by, voided_at, refund_entry_id, reclaimed_face_value
                FROM redeem_codes WHERE batch_id = %s ORDER BY code_id ASC
                """,
                (batch.batch_id,),
            )
            code_rows = await cur.fetchall()
            stored_codes = [
                StoredCode(
                    r[0], r[1], r[2], r[3], stored_batch.face_value_units, stored_batch.expires_at,
                    stored_batch.package_id, r[4], r[5], _iso(r[6]) if r[6] else None,
                    r[7], _iso(r[8]) if r[8] else None, r[9], int(r[10]),
                )
                for r in code_rows
            ]
            return inserted is not None, stored_batch, stored_codes

    async def list_batches(self) -> list[StoredBatch]:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """
                SELECT b.batch_id, b.name, b.face_value, b.code_count, b.package_id, b.expires_at, b.created_by, b.created_at,
                       COALESCE(SUM(CASE WHEN c.status = 'active' THEN 1 ELSE 0 END), 0)::bigint,
                       COALESCE(SUM(CASE WHEN c.status = 'redeemed' THEN 1 ELSE 0 END), 0)::bigint,
                       COALESCE(SUM(CASE WHEN c.status = 'voided' THEN 1 ELSE 0 END), 0)::bigint
                FROM redeem_batches b
                LEFT JOIN redeem_codes c ON c.batch_id = b.batch_id
                GROUP BY b.batch_id, b.name, b.face_value, b.code_count, b.package_id, b.expires_at, b.created_by, b.created_at
                ORDER BY b.created_at DESC, b.batch_id DESC
                """
            )
            rows = await cur.fetchall()
            return [
                StoredBatch(
                    r[0],
                    r[1],
                    int(r[2]),
                    int(r[3]),
                    r[4],
                    _iso(r[5]) if r[5] else None,
                    r[6],
                    _iso(r[7]),
                    unused=int(r[8]),
                    redeemed=int(r[9]),
                    voided=int(r[10]),
                )
                for r in rows
            ]

    async def get_batch_codes(self, batch_id: str) -> tuple[StoredBatch, list[StoredCode]] | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT batch_id, name, face_value, code_count, package_id, expires_at, created_by, created_at FROM redeem_batches WHERE batch_id = %s",
                (batch_id,),
            )
            b = await cur.fetchone()
            if b is None:
                return None
            await cur.execute(
                """
                SELECT code_id, batch_id, code_hash, code_plain, status, redeemed_by, redeemed_at,
                       voided_by, voided_at, refund_entry_id, reclaimed_face_value
                FROM redeem_codes WHERE batch_id = %s ORDER BY code_id ASC
                """,
                (batch_id,),
            )
            rows = await cur.fetchall()
            expires = _iso(b[5]) if b[5] else None
            codes = [
                StoredCode(
                    r[0], r[1], r[2], r[3], int(b[2]), expires, b[4],
                    r[4], r[5], _iso(r[6]) if r[6] else None, r[7], _iso(r[8]) if r[8] else None, r[9], int(r[10]),
                )
                for r in rows
            ]
            u = sum(1 for c in codes if c.status == "active")
            rd = sum(1 for c in codes if c.status == "redeemed")
            v = sum(1 for c in codes if c.status == "voided")
            batch = StoredBatch(
                b[0], b[1], int(b[2]), int(b[3]), b[4], expires, b[6], _iso(b[7]), unused=u, redeemed=rd, voided=v
            )
            return batch, codes

    async def get_code_by_hash(self, code_hash: str) -> StoredCode | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """
                SELECT c.code_id, c.batch_id, c.code_hash, c.code_plain, b.face_value, b.expires_at, b.package_id,
                       c.status, c.redeemed_by, c.redeemed_at, c.voided_by, c.voided_at, c.refund_entry_id, c.reclaimed_face_value
                FROM redeem_codes c JOIN redeem_batches b ON b.batch_id = c.batch_id
                WHERE c.code_hash = %s
                """,
                (code_hash,),
            )
            r = await cur.fetchone()
            if r is None:
                return None
            return StoredCode(
                r[0], r[1], r[2], r[3], int(r[4]), _iso(r[5]) if r[5] else None, r[6],
                r[7], r[8], _iso(r[9]) if r[9] else None, r[10], _iso(r[11]) if r[11] else None, r[12], int(r[13]),
            )

    async def active_package_for_code_id(self, code_id: str, now_s: str) -> str | None:
        # Only the active package binding: never fetch card secrets, wallet or holders.
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """SELECT b.package_id FROM redeem_codes c
                   JOIN redeem_batches b ON b.batch_id = c.batch_id
                   WHERE c.code_id = %s AND c.status <> 'voided'
                   AND (b.expires_at IS NULL OR b.expires_at > %s::timestamptz)""", (code_id, now_s))
            row = await cur.fetchone()
            return row[0] if row else None

    async def get_code_by_id(self, code_id: str) -> StoredCode | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """
                SELECT c.code_id, c.batch_id, c.code_hash, c.code_plain, b.face_value, b.expires_at, b.package_id,
                       c.status, c.redeemed_by, c.redeemed_at, c.voided_by, c.voided_at, c.refund_entry_id, c.reclaimed_face_value
                FROM redeem_codes c JOIN redeem_batches b ON b.batch_id = c.batch_id
                WHERE c.code_id = %s
                """,
                (code_id,),
            )
            r = await cur.fetchone()
            return StoredCode(
                r[0], r[1], r[2], r[3], int(r[4]), _iso(r[5]) if r[5] else None, r[6],
                r[7], r[8], _iso(r[9]) if r[9] else None, r[10], _iso(r[11]) if r[11] else None, r[12], int(r[13]),
            )

    async def ensure_card_wallet(self, code: StoredCode) -> None:
        owner = card_owner_id(code.code_id)
        async with self._db.write_tx() as cur:
            await cur.execute(
                "INSERT INTO credit_accounts (user_id, balance, revision) VALUES (%s, %s, 1) ON CONFLICT DO NOTHING RETURNING 1",
                (owner, code.face_value_units),
            )
            inserted = await cur.fetchone()
            if inserted is not None and code.face_value_units > 0:
                await cur.execute(
                    """
                    INSERT INTO credit_entries (entry_id, user_id, delta, balance_after, kind, ref_type, ref_id, idempotency_key, actor_user_id, note)
                    VALUES (%s, %s, %s, %s, 'redeem', 'redeem_code', %s, %s, %s, %s)
                    ON CONFLICT (idempotency_key) DO NOTHING
                    """,
                    (
                        f"card-init-{code.code_id}"[:128],
                        owner,
                        code.face_value_units,
                        code.face_value_units,
                        code.code_id,
                        f"card-init:{code.code_id}",
                        None,
                        f"卡密初始面额 {code.code_plain[-4:]}",
                    ),
                )

    async def redeem_code(self, code_hash: str, user_id: str, now: datetime) -> tuple[str, StoredCode | None]:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                SELECT c.code_id, c.batch_id, c.code_hash, c.code_plain, b.face_value, b.expires_at, b.package_id,
                       c.status, c.redeemed_by, c.redeemed_at, c.voided_by, c.voided_at, c.refund_entry_id, c.reclaimed_face_value
                FROM redeem_codes c JOIN redeem_batches b ON b.batch_id = c.batch_id
                WHERE c.code_hash = %s FOR UPDATE OF c
                """,
                (code_hash,),
            )
            r = await cur.fetchone()
            if r is None or r[7] == "voided":
                return "not_found", None
            cur_code = StoredCode(
                r[0], r[1], r[2], r[3], int(r[4]), _iso(r[5]) if r[5] else None, r[6],
                r[7], r[8], _iso(r[9]) if r[9] else None, r[10], _iso(r[11]) if r[11] else None, r[12], int(r[13]),
            )
            if cur_code.status == "redeemed":
                return "already", cur_code
            if r[5] is not None and r[5] <= now:
                return "expired", cur_code
            await cur.execute(
                "UPDATE redeem_codes SET status = 'redeemed', redeemed_by = %s, redeemed_at = clock_timestamp() WHERE code_id = %s RETURNING redeemed_at",
                (user_id, cur_code.code_id),
            )
            red_at = (await cur.fetchone())[0]
            await cur.execute("INSERT INTO credit_accounts (user_id, balance, revision) VALUES (%s, 0, 1) ON CONFLICT DO NOTHING", (user_id,))
            await cur.execute("SELECT balance, revision FROM credit_accounts WHERE user_id = %s FOR UPDATE", (user_id,))
            acc = await cur.fetchone()
            next_bal = int(acc[0]) + cur_code.face_value_units
            await cur.execute("UPDATE credit_accounts SET balance = %s, revision = %s, updated_at = clock_timestamp() WHERE user_id = %s", (next_bal, int(acc[1]) + 1, user_id))
            await cur.execute(
                """
                INSERT INTO credit_entries (entry_id, user_id, delta, balance_after, kind, ref_type, ref_id, idempotency_key, actor_user_id, note)
                VALUES (%s, %s, %s, %s, 'redeem', 'redeem_code', %s, %s, %s, %s)
                ON CONFLICT (idempotency_key) DO NOTHING
                """,
                (str(uuid.uuid4()), user_id, cur_code.face_value_units, next_bal, cur_code.code_id, f"redeem:{cur_code.code_id}", user_id, f"兑换卡密 {cur_code.code_plain[-4:]}"),
            )
            updated = StoredCode(
                cur_code.code_id, cur_code.batch_id, cur_code.code_hash, cur_code.code_plain, cur_code.face_value_units,
                cur_code.expires_at, cur_code.package_id, "redeemed", user_id, _iso(red_at), None, None, None, 0,
            )
            return "redeemed", updated

    async def void_code(self, code_id: str, *, reclaim: bool, actor_user_id: str | None, now: datetime) -> tuple[StoredCode, int, int]:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                SELECT c.code_id, c.batch_id, c.code_hash, c.code_plain, b.face_value, b.expires_at, b.package_id,
                       c.status, c.redeemed_by, c.redeemed_at, c.voided_by, c.voided_at, c.refund_entry_id, c.reclaimed_face_value
                FROM redeem_codes c JOIN redeem_batches b ON b.batch_id = c.batch_id
                WHERE c.code_id = %s FOR UPDATE OF c
                """,
                (code_id,),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "REDEEM_CODE_NOT_FOUND", "卡密不存在")
            cur_code = StoredCode(
                r[0], r[1], r[2], r[3], int(r[4]), _iso(r[5]) if r[5] else None, r[6],
                r[7], r[8], _iso(r[9]) if r[9] else None, r[10], _iso(r[11]) if r[11] else None, r[12], int(r[13]),
            )
            if cur_code.status == "voided":
                return cur_code, cur_code.reclaimed_units, 0
            reclaimed = 0
            shortfall = 0
            refund_entry_id: str | None = None
            if reclaim:
                owner = card_owner_id(cur_code.code_id)
                await cur.execute("SELECT balance, revision FROM credit_accounts WHERE user_id = %s FOR UPDATE", (owner,))
                acc = await cur.fetchone()
                if acc is None and cur_code.redeemed_by:
                    owner = cur_code.redeemed_by
                    await cur.execute("SELECT balance, revision FROM credit_accounts WHERE user_id = %s FOR UPDATE", (owner,))
                    acc = await cur.fetchone()
                if acc is not None:
                    avail = int(acc[0])
                    reclaimed = min(avail, cur_code.face_value_units)
                    shortfall = cur_code.face_value_units - reclaimed
                    if reclaimed > 0:
                        next_bal = avail - reclaimed
                        await cur.execute("UPDATE credit_accounts SET balance = %s, revision = %s, updated_at = clock_timestamp() WHERE user_id = %s", (next_bal, int(acc[1]) + 1, owner))
                        refund_entry_id = str(uuid.uuid4())
                        await cur.execute(
                            """
                            INSERT INTO credit_entries (entry_id, user_id, delta, balance_after, kind, ref_type, ref_id, idempotency_key, actor_user_id, note)
                            VALUES (%s, %s, %s, %s, 'reclaim', 'redeem_code', %s, %s, %s, %s)
                            ON CONFLICT (idempotency_key) DO NOTHING
                            """,
                            (refund_entry_id, owner, -reclaimed, next_bal, cur_code.code_id, f"reclaim:{cur_code.code_id}", actor_user_id, f"作废卡密回收 {cur_code.code_plain[-4:]}"),
                        )
            await cur.execute(
                """
                UPDATE redeem_codes SET status = 'voided', voided_by = %s, voided_at = clock_timestamp(),
                    refund_entry_id = %s, reclaimed_face_value = %s
                WHERE code_id = %s RETURNING voided_at
                """,
                (actor_user_id, refund_entry_id, reclaimed, cur_code.code_id),
            )
            voided_at = (await cur.fetchone())[0]
            updated = StoredCode(
                cur_code.code_id, cur_code.batch_id, cur_code.code_hash, cur_code.code_plain, cur_code.face_value_units,
                cur_code.expires_at, cur_code.package_id, "voided", cur_code.redeemed_by, cur_code.redeemed_at,
                actor_user_id, _iso(voided_at), refund_entry_id, reclaimed,
            )
            return updated, reclaimed, shortfall

    async def has_active_redeemed_code(self, user_id: str) -> bool:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """
                SELECT EXISTS (
                    SELECT 1 FROM redeem_codes c JOIN redeem_batches b ON b.batch_id = c.batch_id
                    WHERE c.status = 'redeemed' AND c.redeemed_by = %s
                      AND (b.expires_at IS NULL OR b.expires_at > clock_timestamp())
                )
                """,
                (user_id,),
            )
            return bool((await cur.fetchone())[0])

    async def reconciliation(self) -> tuple[list[tuple[str, int, int]], int, list[tuple[str, int, int]]]:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """
                SELECT a.user_id, a.balance, COALESCE(SUM(e.delta), 0) AS ledger_sum
                FROM credit_accounts a LEFT JOIN credit_entries e ON e.user_id = a.user_id
                GROUP BY a.user_id, a.balance
                HAVING a.balance <> COALESCE(SUM(e.delta), 0)
                ORDER BY a.user_id
                """
            )
            mismatched = [(r[0], int(r[1]), int(r[2])) for r in await cur.fetchall()]
            await cur.execute(
                """
                SELECT COALESCE(SUM(-r.delta), 0)
                FROM credit_entries r
                WHERE r.ref_type = 'run' AND r.kind = 'reserve'
                  AND NOT EXISTS (
                    SELECT 1 FROM credit_entries s WHERE s.ref_type = 'run' AND s.ref_id = r.ref_id AND s.kind = 'settle'
                  )
                """
            )
            open_reserves = int((await cur.fetchone())[0])
            await cur.execute(
                """
                SELECT s.ref_id, COALESCE(r.reserved, 0), s.settled
                FROM (SELECT ref_id, SUM(delta) AS settled FROM credit_entries WHERE ref_type = 'run' AND kind = 'settle' GROUP BY ref_id) s
                LEFT JOIN (SELECT ref_id, SUM(-delta) AS reserved FROM credit_entries WHERE ref_type = 'run' AND kind = 'reserve' GROUP BY ref_id) r
                  ON r.ref_id = s.ref_id
                WHERE s.settled > COALESCE(r.reserved, 0)
                ORDER BY s.ref_id
                """
            )
            over_refunded = [(r[0], int(r[1]), int(r[2])) for r in await cur.fetchall()]
            return mismatched, open_reserves, over_refunded

    async def list_account_reconciliations(self) -> list[tuple[str, int, int, int]]:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """
                WITH ledger AS (
                    SELECT user_id, COALESCE(SUM(delta), 0)::bigint AS ledger_sum
                    FROM credit_entries
                    GROUP BY user_id
                ),
                open_res AS (
                    SELECT r.user_id, COALESCE(SUM(-r.delta), 0)::bigint AS reserved_sum
                    FROM credit_entries r
                    WHERE r.ref_type = 'run' AND r.kind = 'reserve'
                      AND NOT EXISTS (
                          SELECT 1 FROM credit_entries s
                          WHERE s.ref_type = 'run' AND s.ref_id = r.ref_id AND s.kind = 'settle'
                      )
                    GROUP BY r.user_id
                )
                SELECT a.user_id, a.balance, COALESCE(l.ledger_sum, 0), COALESCE(o.reserved_sum, 0)
                FROM credit_accounts a
                LEFT JOIN ledger l ON l.user_id = a.user_id
                LEFT JOIN open_res o ON o.user_id = a.user_id
                ORDER BY a.user_id ASC
                """
            )
            return [(str(r[0]), int(r[1]), int(r[2]), int(r[3])) for r in await cur.fetchall()]
