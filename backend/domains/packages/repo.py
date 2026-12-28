"""Repository layer for code_package_configs, code_package_runs, code_package_kv, and legacy_package_archive."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
from typing import Any, Literal, Protocol
from uuid import uuid4

from backend.core.db import Database
from backend.core.errors import ApiError
from backend.domains.auth.service import card_code_id_from_owner
from backend.domains.credits.units import from_units
from .creation_authorization import CreationAuthorization, CreationAuthorizationError, SNAPSHOT_KEY


def _iso(val: Any) -> str:
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(val)


def _loads_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    return deepcopy(raw) if isinstance(raw, dict) else {}


def _loads_val(raw: Any) -> Any:
    if isinstance(raw, str):
        return json.loads(raw)
    return deepcopy(raw)


@dataclass(frozen=True, slots=True)
class StoredPackageConfig:
    package_id: str
    revision: int
    config: dict[str, Any]
    updated_at: str


@dataclass(frozen=True, slots=True)
class StoredPackageRun:
    package_run_id: str
    package_id: str
    owner_user_id: str | None
    status: Literal["running", "completed", "failed"]
    max_reserved_credits: int
    settled_credits: int
    revision: int
    snapshot: dict[str, Any]
    created_at: str
    updated_at: str
    lease_owner: str | None = None
    lease_expires_at: str | None = None
    heartbeat_at: str | None = None
    cancel_requested_at: str | None = None
    cancel_reason: str | None = None
    generation_id: str | None = None


@dataclass(frozen=True, slots=True)
class StoredPackageKv:
    package_id: str
    kv_key: str
    revision: int
    value: Any
    updated_at: str


@dataclass(frozen=True, slots=True)
class StoredLegacyArchive:
    kind: str
    archive_id: str
    owner_user_id: str | None
    created_at: str
    snapshot: dict[str, Any]


class PackageRepository(Protocol):
    async def get_config(self, package_id: str) -> StoredPackageConfig | None: ...
    async def list_configs(self) -> dict[str, StoredPackageConfig]: ...
    async def upsert_config(self, package_id: str, *, expected_revision: int, config: dict[str, Any]) -> StoredPackageConfig: ...

    async def create_package_run(
        self,
        *,
        package_run_id: str,
        package_id: str,
        owner_user_id: str | None,
        billable: bool,
        max_reserved_credits: int,
        snapshot: dict[str, Any],
        lease_owner: str | None = None,
        lease_ttl_seconds: int = 60,
        generation_id: str | None = None,
    ) -> StoredPackageRun: ...
    async def renew_package_run_leases(
        self, *, lease_owner: str, package_run_ids: Sequence[str], lease_ttl_seconds: int
    ) -> int: ...
    async def request_package_run_cancel(self, package_run_id: str, reason: str) -> StoredPackageRun | None: ...
    async def list_cancel_requested_package_runs(
        self, *, lease_owner: str, package_run_ids: Sequence[str]
    ) -> list[StoredPackageRun]: ...
    async def list_expired_package_runs(
        self, *, limit: int, after_created_at: str | None = None, after_package_run_id: str | None = None
    ) -> list[StoredPackageRun]: ...
    async def get_package_run(self, package_run_id: str) -> StoredPackageRun | None: ...
    async def hold_package_run(self, package_run_id: str, evidence: dict[str, Any]) -> StoredPackageRun: ...
    async def list_package_runs(
        self,
        *,
        package_id: str | None,
        owner_user_id: str | None,
        status: str | None,
        limit: int,
        after_created_at: str | None,
        after_run_id: str | None,
    ) -> list[StoredPackageRun]: ...
    async def finalize_package_run(
        self,
        package_run_id: str,
        *,
        status: Literal["completed", "failed"],
        billable: bool,
        actual_charged_credits: int,
        snapshot: dict[str, Any],
    ) -> StoredPackageRun: ...

    async def kv_get(self, package_id: str, kv_key: str) -> StoredPackageKv | None: ...
    async def kv_set(
        self, package_id: str, kv_key: str, *, value: Any, expected_revision: int | None
    ) -> StoredPackageKv: ...

    async def create_private_ledger(
        self, package_id: str, *, owner_id: str, run_id: str, completion: dict[str, Any],
        target_key: str, target_value: dict[str, Any],
        index_key: str, index_revision: int, index_value: dict[str, Any],
        guard_key: str | None = None, guard_revision: int | None = None,
    ) -> StoredPackageRun: ...

    async def put_archive(
        self, *, kind: str, archive_id: str, owner_user_id: str | None, created_at: str, snapshot: dict[str, Any]
    ) -> StoredLegacyArchive: ...
    async def list_archive(
        self, *, kind: str | None, owner_user_id: str | None, limit: int, after_created_at: str | None, after_archive_id: str | None
    ) -> list[StoredLegacyArchive]: ...
    async def get_archive(self, kind: str, archive_id: str) -> StoredLegacyArchive | None: ...


def _creation_checks(target_key: str, index_key: str, index_revision: int,
                     guard_key: str | None, guard_revision: int | None) -> dict[str, int]:
    if (target_key == index_key or type(index_revision) is not int or index_revision < 0
            or (guard_key is None) != (guard_revision is None)):
        raise ValueError("invalid private ledger creation")
    checks = {target_key: 0, index_key: index_revision}
    if guard_key is not None:
        if guard_key in checks or type(guard_revision) is not int or guard_revision < 1:
            raise ValueError("invalid private ledger anchor")
        checks[guard_key] = guard_revision
    return checks


def _validated_creation_authorization(
    package_id: str, owner_user_id: str | None, billable: bool,
    max_reserved_credits: int, snapshot: dict[str, Any],
) -> None:
    if SNAPSHOT_KEY not in snapshot:
        return
    try:
        authorization = CreationAuthorization.from_snapshot(snapshot[SNAPSHOT_KEY])
    except CreationAuthorizationError as exc:
        raise ApiError(400, "INVALID_REQUEST", "创建授权描述符无效") from exc
    audit = snapshot.get("operatorAction")
    inputs = snapshot.get("inputs")
    if (authorization.package_id != package_id or authorization.owner_id != owner_user_id
            or authorization.free is not True or billable or max_reserved_credits != 0
            or not isinstance(audit, dict) or audit.get("targetOwnerId") != authorization.owner_id
            or audit.get("action") != authorization.action
            or not isinstance(inputs, dict) or inputs.get("action") != authorization.action):
        raise ApiError(400, "INVALID_REQUEST", "创建授权描述符无效")


def _check_creation_run(run: StoredPackageRun | None, package_id: str, owner_id: str,
                        run_id: str, target_key: str, target_value: dict[str, Any],
                        index_key: str, index_revision: int, guard_key: str | None,
                        guard_revision: int | None, completion: dict[str, Any]) -> StoredPackageRun:
    audit = completion.get("operatorAction")
    if (run is None or run.package_id != package_id or run.owner_user_id != owner_id
            or run.package_run_id != run_id or run.status != "running"
            or run.max_reserved_credits != 0 or run.settled_credits != 0
            or not isinstance(audit, dict) or audit != run.snapshot.get("operatorAction")
            or audit.get("targetOwnerId") != owner_id
            or completion.get(SNAPSHOT_KEY) != run.snapshot.get(SNAPSHOT_KEY)
            or completion.get("creationCommitted") != {"targetKey": target_key, "runId": run_id}):
        raise _creation_conflict()
    try:
        authorization = CreationAuthorization.from_snapshot(run.snapshot.get(SNAPSHOT_KEY))
    except CreationAuthorizationError as exc:
        raise _creation_conflict() from exc
    if (authorization.package_id != package_id or authorization.owner_id != owner_id
            or authorization.action != audit.get("action")
            or authorization.target_key != target_key or authorization.index_key != index_key
            or authorization.index_revision != index_revision
            or authorization.guard_key != guard_key or authorization.guard_revision != guard_revision
            or authorization.free is not True
            or target_value.get(authorization.provenance_field) != run_id):
        raise _creation_conflict()
    return run


async def _require_card_package_lock(cur: Any, owner_id: str, package_id: str, *, require_card: bool = False) -> None:
    code_id = card_code_id_from_owner(owner_id)
    if code_id is None and not require_card:
        return
    if code_id is not None:
        await cur.execute("""
            SELECT 1 FROM redeem_codes c JOIN redeem_batches b ON b.batch_id = c.batch_id
            WHERE c.code_id = %s AND c.status <> 'voided' AND b.package_id = %s
            AND (b.expires_at IS NULL OR b.expires_at > clock_timestamp()) FOR SHARE OF c,b
        """, (code_id, package_id))
        if await cur.fetchone():
            return
    # The installed PostgreSQL schema is card-first; no other ordinary owner
    # can prove an active package grant inside this transaction.
    raise ApiError(403, "EPISODE_OWNER_AUTH_CHANGED", "分集归属者的授权已失效")


def _creation_conflict() -> ApiError:
    return ApiError(409, "PACKAGE_KV_CONFLICT", "新建档案、剧集设定或目录已变更；请核对后再处理")


def _billing_actor(owner: str | None, snapshot: dict[str, Any]) -> str | None:
    action = snapshot.get("operatorAction")
    return action["actorUserId"] if isinstance(action, dict) and isinstance(action.get("actorUserId"), str) else owner


class MemoryPackageRepo:
    """Thread/async-safe in-memory package repository enforcing single-tx reserve/settle and CAS."""

    def __init__(self, *, credit_repo: Any | None = None, clock: Callable[[], datetime] | None = None) -> None:
        self._credit_repo = credit_repo
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = asyncio.Lock()
        self._configs: dict[str, StoredPackageConfig] = {}
        self._runs: dict[str, StoredPackageRun] = {}
        self._kv: dict[tuple[str, str], StoredPackageKv] = {}
        self._archive: dict[tuple[str, str], StoredLegacyArchive] = {}

    def _now(self) -> str:
        return self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    @staticmethod
    def _parse_ts(value: str) -> datetime:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))

    async def get_config(self, package_id: str) -> StoredPackageConfig | None:
        row = self._configs.get(package_id)
        return deepcopy(row) if row else None

    async def list_configs(self) -> dict[str, StoredPackageConfig]:
        return {k: deepcopy(v) for k, v in self._configs.items()}

    async def upsert_config(self, package_id: str, *, expected_revision: int, config: dict[str, Any]) -> StoredPackageConfig:
        async with self._lock:
            cur = self._configs.get(package_id)
            cur_rev = cur.revision if cur else 0
            if cur_rev != expected_revision:
                raise ApiError(409, "PACKAGE_CONFIG_CONFLICT", "场景包配置已变化，请重新读取", details={"currentRevision": cur_rev})
            row = StoredPackageConfig(package_id, cur_rev + 1, deepcopy(config), self._now())
            self._configs[package_id] = row
            return deepcopy(row)

    async def create_package_run(
        self,
        *,
        package_run_id: str,
        package_id: str,
        owner_user_id: str | None,
        billable: bool,
        max_reserved_credits: int,
        snapshot: dict[str, Any],
        lease_owner: str | None = None,
        lease_ttl_seconds: int = 60,
        generation_id: str | None = None,
    ) -> StoredPackageRun:
        _validated_creation_authorization(package_id, owner_user_id, billable, max_reserved_credits, snapshot)
        async with self._lock:
            if package_run_id in self._runs:
                raise ApiError(409, "PACKAGE_RUN_ALREADY_EXISTS", "场景包运行 ID 已存在，请直接查询结果")
            if "operatorAction" in snapshot and owner_user_id is not None:
                code_id = card_code_id_from_owner(owner_user_id)
                if code_id is not None and (self._credit_repo is None or
                    await self._credit_repo.active_package_for_code_id(code_id, self._now()) != package_id):
                    raise ApiError(403, "EPISODE_OWNER_AUTH_CHANGED", "分集归属者的授权已失效")
            if billable and max_reserved_credits > 0 and owner_user_id is not None and self._credit_repo is not None:
                cur_bal, _, _ = await self._credit_repo.get_balance_summary(owner_user_id)
                if cur_bal < max_reserved_credits:
                    raise ApiError(
                        402,
                        "CREDIT_INSUFFICIENT",
                        "积分余额不足，无法启动场景包",
                        details={"shortfall": from_units(max_reserved_credits - cur_bal)},
                    )
                ok, _, _ = await self._credit_repo.apply_delta(
                    user_id=owner_user_id,
                    delta_units=-max_reserved_credits,
                    kind="reserve",
                    ref_type="package_run",
                    ref_id=package_run_id,
                    idempotency_key=f"pkg_reserve:{package_run_id}",
                    actor_user_id=_billing_actor(owner_user_id, snapshot),
                    note=f"预扣场景包 {package_id}:{package_run_id}",
                )
                if not ok:
                    raise ApiError(402, "CREDIT_INSUFFICIENT", "积分余额不足，无法启动场景包")
            now_dt = self._clock().astimezone(timezone.utc)
            now_s = now_dt.isoformat().replace("+00:00", "Z")
            expires_s = (
                (now_dt + timedelta(seconds=lease_ttl_seconds)).isoformat().replace("+00:00", "Z")
                if lease_owner is not None else None
            )
            row = StoredPackageRun(
                package_run_id=package_run_id,
                package_id=package_id,
                owner_user_id=owner_user_id,
                status="running",
                max_reserved_credits=max_reserved_credits if billable else 0,
                settled_credits=0,
                revision=1,
                snapshot=deepcopy(snapshot),
                created_at=now_s,
                updated_at=now_s,
                lease_owner=lease_owner,
                lease_expires_at=expires_s,
                heartbeat_at=now_s if lease_owner is not None else None,
                generation_id=generation_id,
            )
            self._runs[package_run_id] = row
            return deepcopy(row)

    async def request_package_run_cancel(self, package_run_id: str, reason: str) -> StoredPackageRun | None:
        async with self._lock:
            cur = self._runs.get(package_run_id)
            if cur is None or cur.status != "running":
                return None
            now_s = self._now()
            nxt = replace(
                cur,
                cancel_requested_at=cur.cancel_requested_at if cur.cancel_requested_at is not None else now_s,
                cancel_reason=cur.cancel_reason if cur.cancel_reason is not None else reason,
                updated_at=now_s,
            )
            self._runs[package_run_id] = nxt
            return deepcopy(nxt)

    async def list_cancel_requested_package_runs(
        self, *, lease_owner: str, package_run_ids: Sequence[str]
    ) -> list[StoredPackageRun]:
        wanted = set(package_run_ids)
        async with self._lock:
            rows = [
                r for r in self._runs.values()
                if r.package_run_id in wanted and r.lease_owner == lease_owner
                and r.status == "running" and r.cancel_requested_at is not None
            ]
            rows.sort(key=lambda r: (self._parse_ts(r.created_at), r.package_run_id))
            return [deepcopy(r) for r in rows]

    async def renew_package_run_leases(
        self, *, lease_owner: str, package_run_ids: Sequence[str], lease_ttl_seconds: int
    ) -> int:
        wanted = set(package_run_ids)
        async with self._lock:
            now_dt = self._clock().astimezone(timezone.utc)
            now_s = now_dt.isoformat().replace("+00:00", "Z")
            expires_s = (now_dt + timedelta(seconds=lease_ttl_seconds)).isoformat().replace("+00:00", "Z")
            renewed = 0
            for run_id in wanted:
                cur = self._runs.get(run_id)
                if cur is None or cur.status != "running" or cur.lease_owner != lease_owner:
                    continue
                self._runs[run_id] = replace(
                    cur, heartbeat_at=now_s, lease_expires_at=expires_s, updated_at=now_s
                )
                renewed += 1
            return renewed

    async def list_expired_package_runs(
        self, *, limit: int, after_created_at: str | None = None, after_package_run_id: str | None = None
    ) -> list[StoredPackageRun]:
        now_dt = self._clock().astimezone(timezone.utc)
        async with self._lock:
            rows = [
                r for r in self._runs.values()
                if r.status == "running"
                and (r.lease_expires_at is None or self._parse_ts(r.lease_expires_at) < now_dt)
            ]
            rows.sort(key=lambda r: (self._parse_ts(r.created_at), r.package_run_id))
            if after_created_at is not None and after_package_run_id is not None:
                after_key = (self._parse_ts(after_created_at), after_package_run_id)
                rows = [r for r in rows if (self._parse_ts(r.created_at), r.package_run_id) > after_key]
            return [deepcopy(r) for r in rows[:limit]]

    async def get_package_run(self, package_run_id: str) -> StoredPackageRun | None:
        row = self._runs.get(package_run_id)
        return deepcopy(row) if row else None

    async def list_package_runs(
        self,
        *,
        package_id: str | None,
        owner_user_id: str | None,
        status: str | None,
        limit: int,
        after_created_at: str | None,
        after_run_id: str | None,
    ) -> list[StoredPackageRun]:
        rows = list(self._runs.values())
        if package_id is not None:
            rows = [r for r in rows if r.package_id == package_id]
        if owner_user_id is not None:
            rows = [r for r in rows if r.owner_user_id == owner_user_id]
        if status is not None:
            rows = [r for r in rows if r.status == status]
        rows.sort(key=lambda r: (r.created_at, r.package_run_id), reverse=True)
        if after_created_at is not None and after_run_id is not None:
            rows = [r for r in rows if (r.created_at, r.package_run_id) < (after_created_at, after_run_id)]
        return [deepcopy(r) for r in rows[: limit + 1]]

    async def hold_package_run(self, package_run_id: str, evidence: dict[str, Any]) -> StoredPackageRun:
        async with self._lock:
            current = self._runs.get(package_run_id)
            if current is None or current.status != "running" or current.snapshot.get("releaseAdmissionGuard") is not True:
                raise ApiError(409, "PACKAGE_HOLD_CONFLICT", "原父运行不再接受保留标记")
            updated = replace(current, revision=current.revision + 1, updated_at=self._now(),
                              snapshot={**current.snapshot, "admissionHold": deepcopy(evidence)})
            self._runs[package_run_id] = updated
            return deepcopy(updated)


    async def finalize_package_run(
        self,
        package_run_id: str,
        *,
        status: Literal["completed", "failed"],
        billable: bool,
        actual_charged_credits: int,
        snapshot: dict[str, Any],
    ) -> StoredPackageRun:
        async with self._lock:
            cur = self._runs.get(package_run_id)
            if cur is None:
                raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行不存在")
            if cur.status != "running":
                return deepcopy(cur)
            charged = min(max(0, actual_charged_credits), cur.max_reserved_credits) if (billable and cur.max_reserved_credits > 0) else 0
            if billable and cur.max_reserved_credits > 0 and cur.owner_user_id is not None and self._credit_repo is not None:
                refund = cur.max_reserved_credits - charged
                await self._credit_repo.apply_delta(
                    user_id=cur.owner_user_id,
                    delta_units=refund,
                    kind="settle",
                    ref_type="package_run",
                    ref_id=package_run_id,
                    idempotency_key=f"pkg_settle:{package_run_id}",
                    actor_user_id=_billing_actor(cur.owner_user_id, cur.snapshot),
                    note=f"结算场景包 {cur.package_id}:{package_run_id}",
                )
            nxt = replace(
                cur,
                status=status,
                settled_credits=charged,
                revision=cur.revision + 1,
                snapshot=deepcopy(snapshot),
                updated_at=self._now(),
                lease_owner=None,
                lease_expires_at=None,
            )
            self._runs[package_run_id] = nxt
            return deepcopy(nxt)

    async def kv_get(self, package_id: str, kv_key: str) -> StoredPackageKv | None:
        row = self._kv.get((package_id, kv_key))
        return deepcopy(row) if row else None

    async def kv_set(
        self, package_id: str, kv_key: str, *, value: Any, expected_revision: int | None
    ) -> StoredPackageKv:
        async with self._lock:
            cur = self._kv.get((package_id, kv_key))
            if cur is None:
                if expected_revision is not None and expected_revision != 0:
                    raise ApiError(409, "PACKAGE_KV_CONFLICT", "存储键版本冲突", details={"currentRevision": 0})
                row = StoredPackageKv(package_id, kv_key, 1, deepcopy(value), self._now())
                self._kv[(package_id, kv_key)] = row
                return deepcopy(row)
            if expected_revision is not None and cur.revision != expected_revision:
                raise ApiError(409, "PACKAGE_KV_CONFLICT", "存储键版本冲突", details={"currentRevision": cur.revision})
            row = StoredPackageKv(package_id, kv_key, cur.revision + 1, deepcopy(value), self._now())
            self._kv[(package_id, kv_key)] = row
            return deepcopy(row)

    async def create_private_ledger(
        self, package_id: str, *, owner_id: str, run_id: str, completion: dict[str, Any],
        target_key: str, target_value: dict[str, Any],
        index_key: str, index_revision: int, index_value: dict[str, Any],
        guard_key: str | None = None, guard_revision: int | None = None,
    ) -> StoredPackageRun:
        checks = _creation_checks(target_key, index_key, index_revision, guard_key, guard_revision)
        async with self._lock:
            code_id = card_code_id_from_owner(owner_id)
            if code_id is None or self._credit_repo is None or (
                    await self._credit_repo.active_package_for_code_id(code_id, self._now()) != package_id):
                raise ApiError(403, "EPISODE_OWNER_AUTH_CHANGED", "分集归属者的授权已失效")
            run = _check_creation_run(self._runs.get(run_id), package_id, owner_id, run_id, target_key,
                                      target_value, index_key, index_revision, guard_key, guard_revision,
                                      completion)
            for key, expected in checks.items():
                current = self._kv.get((package_id, key))
                if (current.revision if current else 0) != expected:
                    raise _creation_conflict()
            target = StoredPackageKv(package_id, target_key, 1, deepcopy(target_value), self._now())
            index = StoredPackageKv(package_id, index_key, index_revision + 1, deepcopy(index_value), self._now())
            completed = replace(run, status="completed", revision=run.revision + 1,
                                snapshot=deepcopy(completion), updated_at=self._now(),
                                lease_owner=None, lease_expires_at=None)
            self._kv[(package_id, target_key)] = target
            self._kv[(package_id, index_key)] = index
            self._runs[run_id] = completed
            return deepcopy(completed)


    async def put_archive(
        self, *, kind: str, archive_id: str, owner_user_id: str | None, created_at: str, snapshot: dict[str, Any]
    ) -> StoredLegacyArchive:
        async with self._lock:
            row = StoredLegacyArchive(kind, archive_id, owner_user_id, created_at, deepcopy(snapshot))
            self._archive[(kind, archive_id)] = row
            return deepcopy(row)

    async def list_archive(
        self, *, kind: str | None, owner_user_id: str | None, limit: int, after_created_at: str | None, after_archive_id: str | None
    ) -> list[StoredLegacyArchive]:
        rows = list(self._archive.values())
        if kind is not None:
            rows = [r for r in rows if r.kind == kind]
        if owner_user_id is not None:
            rows = [r for r in rows if r.owner_user_id == owner_user_id]
        rows.sort(key=lambda r: (r.created_at, r.archive_id), reverse=True)
        if after_created_at is not None and after_archive_id is not None:
            rows = [r for r in rows if (r.created_at, r.archive_id) < (after_created_at, after_archive_id)]
        return [deepcopy(r) for r in rows[: limit + 1]]

    async def get_archive(self, kind: str, archive_id: str) -> StoredLegacyArchive | None:
        row = self._archive.get((kind, archive_id))
        return deepcopy(row) if row else None


_RUN_COLUMNS = (
    "package_run_id, package_id, owner_user_id, status, max_reserved_credits, settled_credits, "
    "revision, snapshot_jsonb, created_at, updated_at, lease_owner, lease_expires_at, heartbeat_at, "
    "cancel_requested_at, cancel_reason, generation_id"
)


class PostgresPackageRepo:
    """PostgreSQL 19 repository targeting 0001_foundation.sql Section 7 tables."""

    def __init__(self, db: Database, *, admission_gate: Any | None = None) -> None:
        self._db = db
        self.admission_gate = admission_gate

    @staticmethod
    def _cfg(r: tuple[Any, ...]) -> StoredPackageConfig:
        return StoredPackageConfig(r[0], int(r[1]), _loads_obj(r[2]), _iso(r[3]))

    @staticmethod
    def _run(r: tuple[Any, ...]) -> StoredPackageRun:
        return StoredPackageRun(
            r[0], r[1], r[2], r[3], int(r[4]), int(r[5]), int(r[6]), _loads_obj(r[7]), _iso(r[8]), _iso(r[9]),
            lease_owner=r[10] if len(r) > 10 else None,
            lease_expires_at=_iso(r[11]) if len(r) > 11 and r[11] is not None else None,
            heartbeat_at=_iso(r[12]) if len(r) > 12 and r[12] is not None else None,
            cancel_requested_at=_iso(r[13]) if len(r) > 13 and r[13] is not None else None,
            cancel_reason=r[14] if len(r) > 14 else None,
            generation_id=r[15] if len(r) > 15 else None,
        )

    async def get_config(self, package_id: str) -> StoredPackageConfig | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute("SELECT package_id, revision, config_jsonb, updated_at FROM code_package_configs WHERE package_id = %s", (package_id,))
            r = await cur.fetchone()
            return self._cfg(r) if r else None

    async def list_configs(self) -> dict[str, StoredPackageConfig]:
        async with self._db.read_only_tx() as cur:
            await cur.execute("SELECT package_id, revision, config_jsonb, updated_at FROM code_package_configs ORDER BY package_id ASC")
            return {r[0]: self._cfg(r) for r in await cur.fetchall()}

    async def upsert_config(self, package_id: str, *, expected_revision: int, config: dict[str, Any]) -> StoredPackageConfig:
        payload = json.dumps(config, ensure_ascii=False)
        async with self._db.write_tx() as cur:
            await cur.execute("SELECT revision FROM code_package_configs WHERE package_id = %s FOR UPDATE", (package_id,))
            r = await cur.fetchone()
            cur_rev = int(r[0]) if r is not None else 0
            if cur_rev != expected_revision:
                raise ApiError(409, "PACKAGE_CONFIG_CONFLICT", "场景包配置已变化，请重新读取", details={"currentRevision": cur_rev})
            if r is None:
                await cur.execute(
                    """
                    INSERT INTO code_package_configs (package_id, revision, config_jsonb)
                    VALUES (%s, 1, %s::jsonb)
                    ON CONFLICT (package_id) DO NOTHING
                    RETURNING package_id, revision, config_jsonb, updated_at
                    """,
                    (package_id, payload),
                )
                out = await cur.fetchone()
                if out is None:
                    await cur.execute("SELECT revision FROM code_package_configs WHERE package_id = %s", (package_id,))
                    now_r = await cur.fetchone()
                    raise ApiError(409, "PACKAGE_CONFIG_CONFLICT", "场景包配置已变化，请重新读取", details={"currentRevision": int(now_r[0]) if now_r else 1})
                return self._cfg(out)
            await cur.execute(
                """
                UPDATE code_package_configs
                SET revision = revision + 1, config_jsonb = %s::jsonb, updated_at = clock_timestamp()
                WHERE package_id = %s AND revision = %s
                RETURNING package_id, revision, config_jsonb, updated_at
                """,
                (payload, package_id, expected_revision),
            )
            out = await cur.fetchone()
            assert out is not None
            return self._cfg(out)

    async def create_package_run(
        self,
        *,
        package_run_id: str,
        package_id: str,
        owner_user_id: str | None,
        billable: bool,
        max_reserved_credits: int,
        snapshot: dict[str, Any],
        lease_owner: str | None = None,
        lease_ttl_seconds: int = 60,
        generation_id: str | None = None,
    ) -> StoredPackageRun:
        _validated_creation_authorization(package_id, owner_user_id, billable, max_reserved_credits, snapshot)
        reserved = max_reserved_credits if billable else 0
        async with self._db.write_tx() as cur:
            if self.admission_gate is not None:
                await self.admission_gate.require_submission(cur)
            if "operatorAction" in snapshot and owner_user_id is not None:
                # Reuse the admission-time lock for the creation commit too.
                await _require_card_package_lock(cur, owner_user_id, package_id)
            # Insert code_package_runs first with ON CONFLICT DO NOTHING so concurrent duplicates
            # serialize on the package_run_id PK lock before touching credit_accounts/credit_entries.
            await cur.execute(
                f"""
                INSERT INTO code_package_runs (
                    package_run_id, package_id, owner_user_id, status, max_reserved_credits, settled_credits,
                    revision, snapshot_jsonb, lease_owner, lease_expires_at, heartbeat_at, generation_id
                )
                VALUES (
                    %s, %s, %s, 'running', %s, 0, 1, %s::jsonb,
                    %s,
                    CASE WHEN %s::text IS NULL THEN NULL ELSE clock_timestamp() + (%s * interval '1 second') END,
                    CASE WHEN %s::text IS NULL THEN NULL ELSE clock_timestamp() END,
                    %s
                )
                ON CONFLICT (package_run_id) DO NOTHING
                RETURNING {_RUN_COLUMNS}
                """,
                (
                    package_run_id, package_id, owner_user_id, reserved, json.dumps(snapshot, ensure_ascii=False),
                    lease_owner, lease_owner, lease_ttl_seconds, lease_owner, generation_id,
                ),
            )
            out = await cur.fetchone()
            if out is None:
                raise ApiError(409, "PACKAGE_RUN_ALREADY_EXISTS", "场景包运行 ID 已存在，请直接查询结果")
            if billable and reserved > 0 and owner_user_id is not None:
                await cur.execute("SELECT balance, revision FROM credit_accounts WHERE user_id = %s FOR UPDATE", (owner_user_id,))
                acc = await cur.fetchone()
                cur_bal = int(acc[0]) if acc is not None else 0
                cur_rev = int(acc[1]) if acc is not None else 0
                if cur_bal < reserved:
                    raise ApiError(402, "CREDIT_INSUFFICIENT", "积分余额不足，无法启动场景包", details={"shortfall": from_units(reserved - cur_bal)})
                assert acc is not None
                next_bal = cur_bal - reserved
                await cur.execute(
                    "UPDATE credit_accounts SET balance = %s, revision = %s, updated_at = clock_timestamp() WHERE user_id = %s AND revision = %s",
                    (next_bal, cur_rev + 1, owner_user_id, cur_rev),
                )
                await cur.execute(
                    """
                    INSERT INTO credit_entries (entry_id, user_id, delta, balance_after, kind, ref_type, ref_id, idempotency_key, actor_user_id, note)
                    VALUES (%s, %s, %s, %s, 'reserve', 'package_run', %s, %s, %s, %s)
                    ON CONFLICT (idempotency_key) DO NOTHING
                    """,
                    (str(uuid4()), owner_user_id, -reserved, next_bal, package_run_id, f"pkg_reserve:{package_run_id}", _billing_actor(owner_user_id, snapshot), f"预扣场景包 {package_id}:{package_run_id}"),
                )
            return self._run(out)

    async def renew_package_run_leases(
        self, *, lease_owner: str, package_run_ids: Sequence[str], lease_ttl_seconds: int
    ) -> int:
        if not package_run_ids:
            return 0
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                UPDATE code_package_runs
                SET heartbeat_at = clock_timestamp(),
                    lease_expires_at = clock_timestamp() + (%s * interval '1 second'),
                    updated_at = clock_timestamp()
                WHERE lease_owner = %s AND package_run_id = ANY(%s) AND status = 'running'
                """,
                (lease_ttl_seconds, lease_owner, list(package_run_ids)),
            )
            return int(cur.rowcount or 0)

    async def request_package_run_cancel(self, package_run_id: str, reason: str) -> StoredPackageRun | None:
        async with self._db.write_tx() as cur:
            await cur.execute(
                f"""
                UPDATE code_package_runs
                SET cancel_requested_at = COALESCE(cancel_requested_at, clock_timestamp()),
                    cancel_reason = COALESCE(cancel_reason, %s),
                    updated_at = clock_timestamp()
                WHERE package_run_id = %s AND status = 'running'
                RETURNING {_RUN_COLUMNS}
                """,
                (reason, package_run_id),
            )
            row = await cur.fetchone()
            return self._run(row) if row is not None else None

    async def list_cancel_requested_package_runs(
        self, *, lease_owner: str, package_run_ids: Sequence[str]
    ) -> list[StoredPackageRun]:
        if not package_run_ids:
            return []
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                f"""
                SELECT {_RUN_COLUMNS}
                FROM code_package_runs
                WHERE lease_owner = %s AND package_run_id = ANY(%s)
                  AND status = 'running' AND cancel_requested_at IS NOT NULL
                ORDER BY created_at ASC, package_run_id ASC
                """,
                (lease_owner, list(package_run_ids)),
            )
            return [self._run(row) for row in await cur.fetchall()]

    async def list_expired_package_runs(
        self, *, limit: int, after_created_at: str | None = None, after_package_run_id: str | None = None
    ) -> list[StoredPackageRun]:
        clauses = ["status = 'running'", "(lease_expires_at IS NULL OR lease_expires_at < clock_timestamp())"]
        params: list[Any] = []
        if after_created_at is not None and after_package_run_id is not None:
            clauses.append("(created_at, package_run_id) > (%s::timestamptz, %s)")
            params.extend([after_created_at, after_package_run_id])
        params.append(limit)
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                f"""
                SELECT {_RUN_COLUMNS}
                FROM code_package_runs
                WHERE {' AND '.join(clauses)}
                ORDER BY created_at ASC, package_run_id ASC LIMIT %s
                """,
                tuple(params),
            )
            return [self._run(r) for r in await cur.fetchall()]

    async def get_package_run(self, package_run_id: str) -> StoredPackageRun | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                f"SELECT {_RUN_COLUMNS} FROM code_package_runs WHERE package_run_id = %s",
                (package_run_id,),
            )
            r = await cur.fetchone()
            return self._run(r) if r else None

    async def list_package_runs(
        self,
        *,
        package_id: str | None,
        owner_user_id: str | None,
        status: str | None,
        limit: int,
        after_created_at: str | None,
        after_run_id: str | None,
    ) -> list[StoredPackageRun]:
        clauses: list[str] = []
        params: list[Any] = []
        if package_id is not None:
            clauses.append("package_id = %s")
            params.append(package_id)
        if owner_user_id is not None:
            clauses.append("owner_user_id = %s")
            params.append(owner_user_id)
        if status is not None:
            clauses.append("status = %s")
            params.append(status)
        if after_created_at is not None and after_run_id is not None:
            clauses.append("(created_at, package_run_id) < (%s::timestamptz, %s)")
            params.extend([after_created_at, after_run_id])
        params.append(limit + 1)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                f"""
                SELECT {_RUN_COLUMNS}
                FROM code_package_runs {where} ORDER BY created_at DESC, package_run_id DESC LIMIT %s
                """,
                tuple(params),
            )
            return [self._run(r) for r in await cur.fetchall()]

    async def hold_package_run(self, package_run_id: str, evidence: dict[str, Any]) -> StoredPackageRun:
        async with self._db.write_tx() as cur:
            await cur.execute(
                f"""
                UPDATE code_package_runs SET snapshot_jsonb = snapshot_jsonb || %s::jsonb,
                    revision = revision + 1, updated_at = clock_timestamp()
                WHERE package_run_id = %s AND status = 'running'
                  AND snapshot_jsonb->'releaseAdmissionGuard' = 'true'::jsonb
                RETURNING {_RUN_COLUMNS}
                """,
                (json.dumps({"admissionHold": evidence}), package_run_id),
            )
            row = await cur.fetchone()
            if row is None:
                raise ApiError(409, "PACKAGE_HOLD_CONFLICT", "原父运行不再接受保留标记")
            return self._run(row)


    async def finalize_package_run(
        self,
        package_run_id: str,
        *,
        status: Literal["completed", "failed"],
        billable: bool,
        actual_charged_credits: int,
        snapshot: dict[str, Any],
    ) -> StoredPackageRun:
        async with self._db.write_tx() as cur:
            await cur.execute(
                f"SELECT {_RUN_COLUMNS} FROM code_package_runs WHERE package_run_id = %s FOR UPDATE",
                (package_run_id,),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行不存在")
            cur_row = self._run(r)
            if cur_row.status != "running":
                return cur_row
            charged = min(max(0, actual_charged_credits), cur_row.max_reserved_credits) if (billable and cur_row.max_reserved_credits > 0) else 0
            if billable and cur_row.max_reserved_credits > 0 and cur_row.owner_user_id is not None:
                idemp = f"pkg_settle:{package_run_id}"
                await cur.execute("SELECT 1 FROM credit_entries WHERE idempotency_key = %s", (idemp,))
                if await cur.fetchone() is None:
                    refund = cur_row.max_reserved_credits - charged
                    await cur.execute("SELECT balance, revision FROM credit_accounts WHERE user_id = %s FOR UPDATE", (cur_row.owner_user_id,))
                    acc = await cur.fetchone()
                    cur_bal = int(acc[0]) if acc is not None else 0
                    cur_rev = int(acc[1]) if acc is not None else 0
                    next_bal = cur_bal + refund
                    assert acc is not None
                    await cur.execute(
                        "UPDATE credit_accounts SET balance = %s, revision = %s, updated_at = clock_timestamp() WHERE user_id = %s AND revision = %s",
                        (next_bal, cur_rev + 1, cur_row.owner_user_id, cur_rev),
                    )
                    await cur.execute(
                        """
                        INSERT INTO credit_entries (entry_id, user_id, delta, balance_after, kind, ref_type, ref_id, idempotency_key, actor_user_id, note)
                        VALUES (%s, %s, %s, %s, 'settle', 'package_run', %s, %s, %s, %s)
                        ON CONFLICT (idempotency_key) DO NOTHING
                        """,
                        (str(uuid4()), cur_row.owner_user_id, refund, next_bal, package_run_id, idemp, _billing_actor(cur_row.owner_user_id, cur_row.snapshot), f"结算场景包 {cur_row.package_id}:{package_run_id}"),
                    )
            await cur.execute(
                f"""
                UPDATE code_package_runs
                SET status = %s, settled_credits = %s, revision = revision + 1, snapshot_jsonb = %s::jsonb,
                    updated_at = clock_timestamp(), lease_owner = NULL, lease_expires_at = NULL
                WHERE package_run_id = %s
                RETURNING {_RUN_COLUMNS}
                """,
                (status, charged, json.dumps(snapshot, ensure_ascii=False), package_run_id),
            )
            out = await cur.fetchone()
            assert out is not None
            return self._run(out)

    async def kv_get(self, package_id: str, kv_key: str) -> StoredPackageKv | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute("SELECT package_id, kv_key, revision, value_jsonb, updated_at FROM code_package_kv WHERE package_id = %s AND kv_key = %s", (package_id, kv_key))
            r = await cur.fetchone()
            return StoredPackageKv(r[0], r[1], int(r[2]), _loads_val(r[3]), _iso(r[4])) if r else None

    async def kv_set(
        self, package_id: str, kv_key: str, *, value: Any, expected_revision: int | None
    ) -> StoredPackageKv:
        payload = json.dumps(value, ensure_ascii=False)
        async with self._db.write_tx() as cur:
            await cur.execute("SELECT revision FROM code_package_kv WHERE package_id = %s AND kv_key = %s FOR UPDATE", (package_id, kv_key))
            r = await cur.fetchone()
            if r is None:
                if expected_revision is not None and expected_revision != 0:
                    raise ApiError(409, "PACKAGE_KV_CONFLICT", "存储键版本冲突", details={"currentRevision": 0})
                await cur.execute(
                    """
                    INSERT INTO code_package_kv (package_id, kv_key, revision, value_jsonb)
                    VALUES (%s, %s, 1, %s::jsonb)
                    ON CONFLICT (package_id, kv_key) DO NOTHING
                    RETURNING package_id, kv_key, revision, value_jsonb, updated_at
                    """,
                    (package_id, kv_key, payload),
                )
                out = await cur.fetchone()
                if out is None:
                    await cur.execute("SELECT revision FROM code_package_kv WHERE package_id = %s AND kv_key = %s", (package_id, kv_key))
                    nr = await cur.fetchone()
                    raise ApiError(409, "PACKAGE_KV_CONFLICT", "存储键版本冲突", details={"currentRevision": int(nr[0]) if nr else 1})
                return StoredPackageKv(out[0], out[1], int(out[2]), _loads_val(out[3]), _iso(out[4]))
            cur_rev = int(r[0])
            if expected_revision is not None and cur_rev != expected_revision:
                raise ApiError(409, "PACKAGE_KV_CONFLICT", "存储键版本冲突", details={"currentRevision": cur_rev})
            await cur.execute(
                """
                UPDATE code_package_kv SET revision = revision + 1, value_jsonb = %s::jsonb, updated_at = clock_timestamp()
                WHERE package_id = %s AND kv_key = %s
                RETURNING package_id, kv_key, revision, value_jsonb, updated_at
                """,
                (payload, package_id, kv_key),
            )
            out = await cur.fetchone()
            assert out is not None
            return StoredPackageKv(out[0], out[1], int(out[2]), _loads_val(out[3]), _iso(out[4]))

    async def create_private_ledger(
        self, package_id: str, *, owner_id: str, run_id: str, completion: dict[str, Any],
        target_key: str, target_value: dict[str, Any],
        index_key: str, index_revision: int, index_value: dict[str, Any],
        guard_key: str | None = None, guard_revision: int | None = None,
    ) -> StoredPackageRun:
        # One transaction for current owner grant, absence, immutable series revision,
        # catalog CAS, and the exact existing free run's completion receipt.
        checks = _creation_checks(target_key, index_key, index_revision, guard_key, guard_revision)
        writes = ((target_key, 0, json.dumps(target_value, ensure_ascii=False)),
                  (index_key, index_revision, json.dumps(index_value, ensure_ascii=False)))
        async with self._db.write_tx() as cur:
            await _require_card_package_lock(cur, owner_id, package_id, require_card=True)
            await cur.execute(f"""
                SELECT {_RUN_COLUMNS}
                FROM code_package_runs WHERE package_run_id = %s FOR UPDATE
            """, (run_id,))
            row = await cur.fetchone()
            _check_creation_run(self._run(row) if row is not None else None, package_id, owner_id, run_id,
                                target_key, target_value, index_key, index_revision, guard_key,
                                guard_revision, completion)
            for key, expected in sorted(checks.items()):
                await cur.execute(
                    "SELECT revision FROM code_package_kv WHERE package_id = %s AND kv_key = %s FOR UPDATE",
                    (package_id, key),
                )
                row = await cur.fetchone()
                if (int(row[0]) if row else 0) != expected:
                    raise _creation_conflict()
            for key, expected, payload in writes:
                if expected == 0:
                    await cur.execute(
                        """INSERT INTO code_package_kv (package_id, kv_key, revision, value_jsonb)
                           VALUES (%s, %s, 1, %s::jsonb)
                           ON CONFLICT (package_id, kv_key) DO NOTHING RETURNING revision""",
                        (package_id, key, payload),
                    )
                else:
                    await cur.execute(
                        """UPDATE code_package_kv SET revision = revision + 1, value_jsonb = %s::jsonb,
                               updated_at = clock_timestamp()
                           WHERE package_id = %s AND kv_key = %s AND revision = %s RETURNING revision""",
                        (payload, package_id, key, expected),
                    )
                saved = await cur.fetchone()
                if saved is None or int(saved[0]) != expected + 1:
                    raise _creation_conflict()
            await cur.execute(f"""
                UPDATE code_package_runs
                SET status = 'completed', revision = revision + 1, snapshot_jsonb = %s::jsonb,
                    updated_at = clock_timestamp(), lease_owner = NULL, lease_expires_at = NULL
                WHERE package_run_id = %s AND status = 'running'
                RETURNING {_RUN_COLUMNS}
            """, (json.dumps(completion, ensure_ascii=False), run_id))
            row = await cur.fetchone()
            if row is None:
                raise _creation_conflict()
            return self._run(row)


    async def put_archive(
        self, *, kind: str, archive_id: str, owner_user_id: str | None, created_at: str, snapshot: dict[str, Any]
    ) -> StoredLegacyArchive:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                INSERT INTO legacy_package_archive (kind, archive_id, owner_user_id, created_at, snapshot_jsonb)
                VALUES (%s, %s, %s, %s::timestamptz, %s::jsonb)
                ON CONFLICT (kind, archive_id) DO UPDATE
                SET owner_user_id = EXCLUDED.owner_user_id, snapshot_jsonb = EXCLUDED.snapshot_jsonb
                RETURNING kind, archive_id, owner_user_id, created_at, snapshot_jsonb
                """,
                (kind, archive_id, owner_user_id, created_at, json.dumps(snapshot, ensure_ascii=False)),
            )
            r = await cur.fetchone()
            assert r is not None
            return StoredLegacyArchive(r[0], r[1], r[2], _iso(r[3]), _loads_obj(r[4]))

    async def list_archive(
        self, *, kind: str | None, owner_user_id: str | None, limit: int, after_created_at: str | None, after_archive_id: str | None
    ) -> list[StoredLegacyArchive]:
        clauses: list[str] = []
        params: list[Any] = []
        if kind is not None:
            clauses.append("kind = %s")
            params.append(kind)
        if owner_user_id is not None:
            clauses.append("owner_user_id = %s")
            params.append(owner_user_id)
        if after_created_at is not None and after_archive_id is not None:
            clauses.append("(created_at, archive_id) < (%s::timestamptz, %s)")
            params.extend([after_created_at, after_archive_id])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit + 1)
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                f"""
                SELECT kind, archive_id, owner_user_id, created_at, snapshot_jsonb
                FROM legacy_package_archive {where}
                ORDER BY created_at DESC, archive_id DESC LIMIT %s
                """,
                tuple(params),
            )
            return [StoredLegacyArchive(r[0], r[1], r[2], _iso(r[3]), _loads_obj(r[4])) for r in await cur.fetchall()]

    async def get_archive(self, kind: str, archive_id: str) -> StoredLegacyArchive | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute("SELECT kind, archive_id, owner_user_id, created_at, snapshot_jsonb FROM legacy_package_archive WHERE kind = %s AND archive_id = %s", (kind, archive_id))
            r = await cur.fetchone()
            return StoredLegacyArchive(r[0], r[1], r[2], _iso(r[3]), _loads_obj(r[4])) if r else None
