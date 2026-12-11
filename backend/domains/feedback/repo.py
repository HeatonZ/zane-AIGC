"""Repository layer for system_feedback and run_critiques tables."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import threading
from typing import Any, Protocol
from uuid import UUID

from backend.core.db import Database
from backend.core.errors import ApiError


def _iso(v: Any) -> str:
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(v)


def _now_s() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_run_uuid(run_id: str) -> str:
    try:
        return str(UUID(run_id))
    except ValueError as exc:
        raise ApiError(400, "INVALID_RUN_ID", "runId 必须为有效的 UUID") from exc


@dataclass(frozen=True, slots=True)
class StoredFeedback:
    feedback_id: str
    owner_user_id: str | None
    revision: int
    payload: dict[str, Any]
    created_at: str


@dataclass(frozen=True, slots=True)
class StoredCritique:
    critique_id: str
    run_id: str
    author_user_id: str | None
    revision: int
    payload: dict[str, Any]
    created_at: str


class FeedbackRepository(Protocol):
    async def list_feedback(self, *, owner_user_id: str | None, status: str | None) -> list[StoredFeedback]: ...
    async def get_feedback(self, feedback_id: str) -> StoredFeedback | None: ...
    async def create_feedback(self, feedback_id: str, owner_user_id: str, payload: dict[str, Any]) -> StoredFeedback: ...
    async def update_feedback(self, feedback_id: str, expected_revision: int, patch: dict[str, Any]) -> StoredFeedback: ...
    async def list_critiques(self, run_id: str) -> list[StoredCritique]: ...
    async def get_critique(self, critique_id: str) -> StoredCritique | None: ...
    async def create_critique(self, critique_id: str, run_id: str, author_user_id: str | None, payload: dict[str, Any]) -> StoredCritique: ...
    async def update_critique(self, critique_id: str, expected_revision: int, patch: dict[str, Any]) -> StoredCritique: ...


class MemoryFeedbackRepo:
    """In-memory repository for system_feedback and run_critiques."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._feedback: dict[str, StoredFeedback] = {}
        self._critiques: dict[str, StoredCritique] = {}

    async def list_feedback(self, *, owner_user_id: str | None, status: str | None) -> list[StoredFeedback]:
        with self._lock:
            rows = list(self._feedback.values())
            if owner_user_id is not None:
                rows = [r for r in rows if r.owner_user_id == owner_user_id]
            if status:
                rows = [r for r in rows if r.payload.get("status") == status]
            rows.sort(key=lambda r: (str(r.payload.get("updatedAt") or r.created_at), r.feedback_id), reverse=True)
            return [deepcopy(r) for r in rows]

    async def get_feedback(self, feedback_id: str) -> StoredFeedback | None:
        with self._lock:
            row = self._feedback.get(feedback_id)
            return deepcopy(row) if row else None

    async def create_feedback(self, feedback_id: str, owner_user_id: str, payload: dict[str, Any]) -> StoredFeedback:
        with self._lock:
            if feedback_id in self._feedback:
                raise ApiError(409, "FEEDBACK_ALREADY_EXISTS", "反馈 ID 已存在，请按原 ID 读取核对")
            now_s = _now_s()
            doc = {**deepcopy(payload), "id": feedback_id, "revision": 1, "createdAt": now_s, "updatedAt": now_s}
            stored = StoredFeedback(feedback_id, owner_user_id, 1, doc, now_s)
            self._feedback[feedback_id] = stored
            return deepcopy(stored)

    async def update_feedback(self, feedback_id: str, expected_revision: int, patch: dict[str, Any]) -> StoredFeedback:
        with self._lock:
            cur = self._feedback.get(feedback_id)
            if cur is None:
                raise ApiError(404, "FEEDBACK_NOT_FOUND", "反馈记录不存在")
            if cur.revision != expected_revision:
                raise ApiError(409, "FEEDBACK_REVISION_CONFLICT", "反馈版本冲突，请刷新后重试", details={"currentRevision": cur.revision})
            nxt_rev = expected_revision + 1
            now_s = _now_s()
            doc = {**deepcopy(cur.payload), **deepcopy(patch), "revision": nxt_rev, "updatedAt": now_s}
            stored = StoredFeedback(feedback_id, cur.owner_user_id, nxt_rev, doc, cur.created_at)
            self._feedback[feedback_id] = stored
            return deepcopy(stored)

    async def list_critiques(self, run_id: str) -> list[StoredCritique]:
        uid_str = _parse_run_uuid(run_id)
        with self._lock:
            rows = [r for r in self._critiques.values() if r.run_id == uid_str]
            rows.sort(key=lambda r: (r.created_at, r.critique_id), reverse=True)
            return [deepcopy(r) for r in rows]

    async def get_critique(self, critique_id: str) -> StoredCritique | None:
        with self._lock:
            row = self._critiques.get(critique_id)
            return deepcopy(row) if row else None

    async def create_critique(self, critique_id: str, run_id: str, author_user_id: str | None, payload: dict[str, Any]) -> StoredCritique:
        uid_str = _parse_run_uuid(run_id)
        with self._lock:
            if critique_id in self._critiques:
                raise ApiError(409, "RUN_CRITIQUE_ALREADY_EXISTS", "质检意见 ID 已存在")
            now_s = _now_s()
            doc = {**deepcopy(payload), "id": critique_id, "runId": uid_str, "revision": 1, "createdAt": now_s, "updatedAt": now_s}
            stored = StoredCritique(critique_id, uid_str, author_user_id, 1, doc, now_s)
            self._critiques[critique_id] = stored
            return deepcopy(stored)

    async def update_critique(self, critique_id: str, expected_revision: int, patch: dict[str, Any]) -> StoredCritique:
        with self._lock:
            cur = self._critiques.get(critique_id)
            if cur is None:
                raise ApiError(404, "RUN_CRITIQUE_NOT_FOUND", "质检意见不存在")
            if cur.revision != expected_revision:
                raise ApiError(409, "RUN_CRITIQUE_REVISION_CONFLICT", "质检意见版本冲突", details={"currentRevision": cur.revision})
            nxt_rev = expected_revision + 1
            now_s = _now_s()
            doc = {**deepcopy(cur.payload), **deepcopy(patch), "revision": nxt_rev, "updatedAt": now_s}
            stored = StoredCritique(critique_id, cur.run_id, cur.author_user_id, nxt_rev, doc, cur.created_at)
            self._critiques[critique_id] = stored
            return deepcopy(stored)


class PostgresFeedbackRepo:
    """PostgreSQL implementation targeting system_feedback and run_critiques tables."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def list_feedback(self, *, owner_user_id: str | None, status: str | None) -> list[StoredFeedback]:
        clauses: list[str] = []
        params: list[Any] = []
        if owner_user_id is not None:
            clauses.append("owner_user_id = %s")
            params.append(owner_user_id)
        if status:
            clauses.append("payload_jsonb->>'status' = %s")
            params.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                f"SELECT feedback_id, owner_user_id, revision, payload_jsonb, created_at FROM system_feedback {where} ORDER BY created_at DESC, feedback_id DESC",
                tuple(params),
            )
            out: list[StoredFeedback] = []
            for r in await cur.fetchall():
                val = r[3] if isinstance(r[3], dict) else json.loads(r[3])
                out.append(StoredFeedback(r[0], r[1], int(r[2]), dict(val), _iso(r[4])))
            return out

    async def get_feedback(self, feedback_id: str) -> StoredFeedback | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT feedback_id, owner_user_id, revision, payload_jsonb, created_at FROM system_feedback WHERE feedback_id = %s",
                (feedback_id,),
            )
            r = await cur.fetchone()
            if r is None:
                return None
            val = r[3] if isinstance(r[3], dict) else json.loads(r[3])
            return StoredFeedback(r[0], r[1], int(r[2]), dict(val), _iso(r[4]))

    async def create_feedback(self, feedback_id: str, owner_user_id: str, payload: dict[str, Any]) -> StoredFeedback:
        now_s = _now_s()
        doc = {**deepcopy(payload), "id": feedback_id, "revision": 1, "createdAt": now_s, "updatedAt": now_s}
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                INSERT INTO system_feedback (feedback_id, owner_user_id, revision, payload_jsonb)
                VALUES (%s, %s, 1, %s::jsonb)
                ON CONFLICT (feedback_id) DO NOTHING
                RETURNING created_at
                """,
                (feedback_id, owner_user_id, json.dumps(doc, ensure_ascii=False)),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(409, "FEEDBACK_ALREADY_EXISTS", "反馈 ID 已存在，请按原 ID 读取核对")
            return StoredFeedback(feedback_id, owner_user_id, 1, doc, _iso(r[0]))

    async def update_feedback(self, feedback_id: str, expected_revision: int, patch: dict[str, Any]) -> StoredFeedback:
        async with self._db.write_tx() as cur:
            await cur.execute(
                "SELECT owner_user_id, revision, payload_jsonb, created_at FROM system_feedback WHERE feedback_id = %s FOR UPDATE",
                (feedback_id,),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "FEEDBACK_NOT_FOUND", "反馈记录不存在")
            cur_rev = int(r[1])
            if cur_rev != expected_revision:
                raise ApiError(409, "FEEDBACK_REVISION_CONFLICT", "反馈版本冲突，请刷新后重试", details={"currentRevision": cur_rev})
            old_val = r[2] if isinstance(r[2], dict) else json.loads(r[2])
            nxt_rev = expected_revision + 1
            now_s = _now_s()
            doc = {**dict(old_val), **deepcopy(patch), "revision": nxt_rev, "updatedAt": now_s}
            await cur.execute(
                "UPDATE system_feedback SET revision = %s, payload_jsonb = %s::jsonb WHERE feedback_id = %s AND revision = %s",
                (nxt_rev, json.dumps(doc, ensure_ascii=False), feedback_id, expected_revision),
            )
            return StoredFeedback(feedback_id, r[0], nxt_rev, doc, _iso(r[3]))

    async def list_critiques(self, run_id: str) -> list[StoredCritique]:
        uid_str = _parse_run_uuid(run_id)
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT critique_id, run_id::text, author_user_id, revision, payload_jsonb, created_at FROM run_critiques WHERE run_id = %s ORDER BY created_at DESC, critique_id DESC",
                (uid_str,),
            )
            out: list[StoredCritique] = []
            for r in await cur.fetchall():
                val = r[4] if isinstance(r[4], dict) else json.loads(r[4])
                out.append(StoredCritique(r[0], r[1], r[2], int(r[3]), dict(val), _iso(r[5])))
            return out

    async def get_critique(self, critique_id: str) -> StoredCritique | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT critique_id, run_id::text, author_user_id, revision, payload_jsonb, created_at FROM run_critiques WHERE critique_id = %s",
                (critique_id,),
            )
            r = await cur.fetchone()
            if r is None:
                return None
            val = r[4] if isinstance(r[4], dict) else json.loads(r[4])
            return StoredCritique(r[0], r[1], r[2], int(r[3]), dict(val), _iso(r[5]))

    async def create_critique(self, critique_id: str, run_id: str, author_user_id: str | None, payload: dict[str, Any]) -> StoredCritique:
        uid_str = _parse_run_uuid(run_id)
        now_s = _now_s()
        doc = {**deepcopy(payload), "id": critique_id, "runId": uid_str, "revision": 1, "createdAt": now_s, "updatedAt": now_s}
        async with self._db.write_tx() as cur:
            await cur.execute("SELECT 1 FROM runs WHERE run_id = %s", (uid_str,))
            if await cur.fetchone() is None:
                raise ApiError(404, "RUN_NOT_FOUND", "关联运行不存在")
            await cur.execute(
                """
                INSERT INTO run_critiques (critique_id, run_id, author_user_id, revision, payload_jsonb)
                VALUES (%s, %s, %s, 1, %s::jsonb)
                ON CONFLICT (critique_id) DO NOTHING
                RETURNING created_at
                """,
                (critique_id, uid_str, author_user_id, json.dumps(doc, ensure_ascii=False)),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(409, "RUN_CRITIQUE_ALREADY_EXISTS", "质检意见 ID 已存在")
            return StoredCritique(critique_id, uid_str, author_user_id, 1, doc, _iso(r[0]))

    async def update_critique(self, critique_id: str, expected_revision: int, patch: dict[str, Any]) -> StoredCritique:
        async with self._db.write_tx() as cur:
            await cur.execute(
                "SELECT run_id::text, author_user_id, revision, payload_jsonb, created_at FROM run_critiques WHERE critique_id = %s FOR UPDATE",
                (critique_id,),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "RUN_CRITIQUE_NOT_FOUND", "质检意见不存在")
            cur_rev = int(r[2])
            if cur_rev != expected_revision:
                raise ApiError(409, "RUN_CRITIQUE_REVISION_CONFLICT", "质检意见版本冲突", details={"currentRevision": cur_rev})
            old_val = r[3] if isinstance(r[3], dict) else json.loads(r[3])
            nxt_rev = expected_revision + 1
            now_s = _now_s()
            doc = {**dict(old_val), **deepcopy(patch), "revision": nxt_rev, "updatedAt": now_s}
            await cur.execute(
                "UPDATE run_critiques SET revision = %s, payload_jsonb = %s::jsonb WHERE critique_id = %s AND revision = %s",
                (nxt_rev, json.dumps(doc, ensure_ascii=False), critique_id, expected_revision),
            )
            return StoredCritique(critique_id, r[0], r[1], nxt_rev, doc, _iso(r[4]))
