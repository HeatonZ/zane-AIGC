"""Card-session credential repository with PostgreSQL and in-memory implementations."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import threading
from typing import Any, Literal, Protocol

from backend.core.db import Database


@dataclass(frozen=True, slots=True)
class StoredCredential:
    id: str
    user_id: str
    kind: Literal["session", "api"]
    token_hash: bytes
    auth_version: int
    label: str
    created_at: str
    expires_at: str
    revoked_at: str | None


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(value)


def _now_iso(clock: Callable[[], datetime]) -> str:
    return clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class AuthRepository(Protocol):
    async def issue_credential(self, cred: StoredCredential) -> StoredCredential: ...
    async def lookup_credential(self, token_hash: bytes) -> StoredCredential | None: ...
    async def revoke_credential(self, token_hash: bytes) -> bool: ...
    async def revoke_credentials_for_owner(self, owner_id: str) -> int: ...
    async def write_audit(self, actor_user_id: str | None, action: str, target_type: str, target_id: str, details: dict[str, Any]) -> None: ...


class MemoryAuthRepo:
    """In-memory repository for card sessions and audit logs."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._creds: dict[bytes, StoredCredential] = {}
        self.audit_logs: list[dict[str, Any]] = []

    async def issue_credential(self, cred: StoredCredential) -> StoredCredential:
        with self._lock:
            self._creds[cred.token_hash] = cred
            return cred

    async def lookup_credential(self, token_hash: bytes) -> StoredCredential | None:
        with self._lock:
            return self._creds.get(token_hash)

    async def revoke_credential(self, token_hash: bytes) -> bool:
        with self._lock:
            cred = self._creds.get(token_hash)
            if cred is None or cred.revoked_at is not None:
                return False
            self._creds[token_hash] = StoredCredential(
                id=cred.id,
                user_id=cred.user_id,
                kind=cred.kind,
                token_hash=cred.token_hash,
                auth_version=cred.auth_version,
                label=cred.label,
                created_at=cred.created_at,
                expires_at=cred.expires_at,
                revoked_at=_now_iso(self._clock),
            )
            return True

    async def revoke_credentials_for_owner(self, owner_id: str) -> int:
        with self._lock:
            now_s = _now_iso(self._clock)
            revoked = 0
            for th, cred in list(self._creds.items()):
                if cred.user_id == owner_id and cred.revoked_at is None:
                    self._creds[th] = StoredCredential(
                        id=cred.id,
                        user_id=cred.user_id,
                        kind=cred.kind,
                        token_hash=cred.token_hash,
                        auth_version=cred.auth_version,
                        label=cred.label,
                        created_at=cred.created_at,
                        expires_at=cred.expires_at,
                        revoked_at=now_s,
                    )
                    revoked += 1
            return revoked

    async def write_audit(self, actor_user_id: str | None, action: str, target_type: str, target_id: str, details: dict[str, Any]) -> None:
        with self._lock:
            self.audit_logs.append(
                {
                    "at": _now_iso(self._clock),
                    "actorUserId": actor_user_id,
                    "action": action,
                    "targetType": target_type,
                    "targetId": target_id,
                    "details": details,
                }
            )


class PostgresAuthRepo:
    """PostgreSQL implementation targeting credentials and audit_logs (no users table)."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def issue_credential(self, cred: StoredCredential) -> StoredCredential:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                INSERT INTO credentials (id, user_id, kind, token_hash, auth_version, label, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING created_at
                """,
                (cred.id, cred.user_id, cred.kind, cred.token_hash, cred.auth_version, cred.label, cred.expires_at),
            )
            created_at = (await cur.fetchone())[0]
            return StoredCredential(
                cred.id, cred.user_id, cred.kind, cred.token_hash, cred.auth_version, cred.label,
                _iso(created_at), cred.expires_at, None,
            )

    async def lookup_credential(self, token_hash: bytes) -> StoredCredential | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """
                SELECT id, user_id, kind, token_hash, auth_version, label, created_at, expires_at, revoked_at
                FROM credentials
                WHERE token_hash = %s
                """,
                (token_hash,),
            )
            r = await cur.fetchone()
            if r is None:
                return None
            return StoredCredential(
                r[0], r[1], r[2], bytes(r[3]), int(r[4]), r[5], _iso(r[6]), _iso(r[7]), _iso(r[8]) if r[8] else None
            )

    async def revoke_credential(self, token_hash: bytes) -> bool:
        async with self._db.write_tx() as cur:
            await cur.execute(
                "UPDATE credentials SET revoked_at = clock_timestamp() WHERE token_hash = %s AND revoked_at IS NULL RETURNING 1",
                (token_hash,),
            )
            return (await cur.fetchone()) is not None

    async def revoke_credentials_for_owner(self, owner_id: str) -> int:
        async with self._db.write_tx() as cur:
            await cur.execute(
                "UPDATE credentials SET revoked_at = clock_timestamp() WHERE user_id = %s AND revoked_at IS NULL",
                (owner_id,),
            )
            return int(cur.rowcount or 0)

    async def write_audit(self, actor_user_id: str | None, action: str, target_type: str, target_id: str, details: dict[str, Any]) -> None:
        async with self._db.write_tx() as cur:
            await cur.execute(
                "INSERT INTO audit_logs (actor_user_id, action, target_type, target_id, details_jsonb) VALUES (%s, %s, %s, %s, %s::jsonb)",
                (actor_user_id, action, target_type, target_id, json.dumps(details, ensure_ascii=False)),
            )
