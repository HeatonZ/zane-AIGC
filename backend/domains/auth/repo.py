"""Auth repository protocol with PostgreSQL (0001_foundation.sql) and in-memory implementations."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import threading
from typing import Any, Literal, Protocol

from backend.core.db import Database
from backend.core.errors import ApiError


@dataclass(frozen=True, slots=True)
class StoredUser:
    id: str
    username: str
    display_name: str
    role: Literal["admin", "user"]
    enabled: bool
    password_hash: str
    auth_version: int
    revision: int
    scene_ids: tuple[str, ...]
    package_ids: tuple[str, ...]
    created_at: str
    updated_at: str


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
    async def count_admins(self) -> int: ...
    async def get_user_by_id(self, user_id: str) -> StoredUser | None: ...
    async def get_user_by_username(self, username: str) -> StoredUser | None: ...
    async def create_user(self, user: StoredUser) -> StoredUser: ...
    async def update_user(
        self,
        user_id: str,
        *,
        expected_revision: int,
        display_name: str | None = None,
        role: Literal["admin", "user"] | None = None,
        enabled: bool | None = None,
        password_hash: str | None = None,
        scene_ids: tuple[str, ...] | None = None,
        package_ids: tuple[str, ...] | None = None,
    ) -> StoredUser: ...
    async def list_users(self, *, limit: int, after_created_at: str | None, after_id: str | None) -> list[StoredUser]: ...
    async def issue_credential(self, cred: StoredCredential) -> StoredCredential: ...
    async def lookup_credential_and_user(self, token_hash: bytes) -> tuple[StoredCredential, StoredUser] | None: ...
    async def revoke_credential(self, token_hash: bytes) -> bool: ...
    async def list_credentials(self, user_id: str, *, kind: Literal["session", "api"] = "api") -> list[StoredCredential]: ...
    async def revoke_credential_by_id(self, user_id: str, credential_id: str) -> StoredCredential | None: ...
    async def write_audit(self, actor_user_id: str | None, action: str, target_type: str, target_id: str, details: dict[str, Any]) -> None: ...


class MemoryAuthRepo:
    """In-memory repository faithfully reproducing users_bump_auth_version trigger & CAS rules."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._users: dict[str, StoredUser] = {}
        self._by_username: dict[str, str] = {}
        self._creds: dict[bytes, StoredCredential] = {}
        self.audit_logs: list[dict[str, Any]] = []

    async def count_admins(self) -> int:
        with self._lock:
            return sum(1 for u in self._users.values() if u.role == "admin" and u.enabled)

    async def get_user_by_id(self, user_id: str) -> StoredUser | None:
        with self._lock:
            return self._users.get(user_id)

    async def get_user_by_username(self, username: str) -> StoredUser | None:
        with self._lock:
            uid = self._by_username.get(username)
            return self._users.get(uid) if uid else None

    async def create_user(self, user: StoredUser) -> StoredUser:
        with self._lock:
            if user.id in self._users or user.username in self._by_username:
                raise ApiError(409, "USER_ALREADY_EXISTS", "用户名或账号 ID 已存在")
            self._users[user.id] = user
            self._by_username[user.username] = user.id
            return user

    async def update_user(
        self,
        user_id: str,
        *,
        expected_revision: int,
        display_name: str | None = None,
        role: Literal["admin", "user"] | None = None,
        enabled: bool | None = None,
        password_hash: str | None = None,
        scene_ids: tuple[str, ...] | None = None,
        package_ids: tuple[str, ...] | None = None,
    ) -> StoredUser:
        with self._lock:
            cur = self._users.get(user_id)
            if cur is None:
                raise ApiError(404, "OBJECT_NOT_FOUND", "账号不存在")
            if cur.revision != expected_revision:
                raise ApiError(409, "USER_REVISION_CONFLICT", "账号信息已变化，请重新读取", details={"currentRevision": cur.revision})
            new_role = role if role is not None else cur.role
            new_enabled = enabled if enabled is not None else cur.enabled
            new_hash = password_hash if password_hash is not None else cur.password_hash
            bump_auth = (new_role, new_enabled, new_hash) != (cur.role, cur.enabled, cur.password_hash)
            updated = StoredUser(
                id=cur.id,
                username=cur.username,
                display_name=display_name if display_name is not None else cur.display_name,
                role=new_role,
                enabled=new_enabled,
                password_hash=new_hash,
                auth_version=cur.auth_version + (1 if bump_auth else 0),
                revision=cur.revision + 1,
                scene_ids=scene_ids if scene_ids is not None else cur.scene_ids,
                package_ids=package_ids if package_ids is not None else cur.package_ids,
                created_at=cur.created_at,
                updated_at=_now_iso(self._clock),
            )
            self._users[user_id] = updated
            return updated

    async def list_users(self, *, limit: int, after_created_at: str | None, after_id: str | None) -> list[StoredUser]:
        with self._lock:
            rows = sorted(self._users.values(), key=lambda u: (u.created_at, u.id), reverse=True)
            if after_created_at is not None and after_id is not None:
                rows = [u for u in rows if (u.created_at, u.id) < (after_created_at, after_id)]
            return rows[: limit + 1]

    async def issue_credential(self, cred: StoredCredential) -> StoredCredential:
        with self._lock:
            user = self._users.get(cred.user_id)
            if user is None or not user.enabled or user.auth_version != cred.auth_version:
                raise ApiError(401, "ACCOUNT_DISABLED", "账号不可用或状态已变更")
            self._creds[cred.token_hash] = cred
            return cred

    async def lookup_credential_and_user(self, token_hash: bytes) -> tuple[StoredCredential, StoredUser] | None:
        with self._lock:
            cred = self._creds.get(token_hash)
            if cred is None:
                return None
            user = self._users.get(cred.user_id)
            if user is None:
                return None
            return cred, user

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

    async def list_credentials(self, user_id: str, *, kind: Literal["session", "api"] = "api") -> list[StoredCredential]:
        with self._lock:
            items = [c for c in self._creds.values() if c.user_id == user_id and c.kind == kind]
            items.sort(key=lambda c: (c.created_at, c.id), reverse=True)
            return list(items)

    async def revoke_credential_by_id(self, user_id: str, credential_id: str) -> StoredCredential | None:
        with self._lock:
            for th, cred in list(self._creds.items()):
                if cred.user_id == user_id and cred.id == credential_id:
                    if cred.revoked_at is not None:
                        return cred
                    nxt = StoredCredential(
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
                    self._creds[th] = nxt
                    return nxt
            return None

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


def _row_to_user(r: Any) -> StoredUser:
    return StoredUser(
        id=r[0],
        username=r[1],
        display_name=r[2],
        role=r[3],
        enabled=bool(r[4]),
        password_hash=r[5],
        auth_version=int(r[6]),
        revision=int(r[7]),
        scene_ids=tuple(r[8] or ()),
        package_ids=tuple(r[9] or ()),
        created_at=_iso(r[10]),
        updated_at=_iso(r[11]),
    )


class PostgresAuthRepo:
    """PostgreSQL implementation targeting users, credentials, audit_logs, and pin_identity."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def count_admins(self) -> int:
        async with self._db.read_only_tx() as cur:
            await cur.execute("SELECT COUNT(*) FROM users WHERE role = 'admin' AND enabled = TRUE")
            return int((await cur.fetchone())[0])

    async def get_user_by_id(self, user_id: str) -> StoredUser | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT id, username, display_name, role, enabled, password_hash, auth_version, revision, scene_ids, package_ids, created_at, updated_at FROM users WHERE id = %s",
                (user_id,),
            )
            row = await cur.fetchone()
            return _row_to_user(row) if row is not None else None

    async def get_user_by_username(self, username: str) -> StoredUser | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT id, username, display_name, role, enabled, password_hash, auth_version, revision, scene_ids, package_ids, created_at, updated_at FROM users WHERE username = %s",
                (username,),
            )
            row = await cur.fetchone()
            return _row_to_user(row) if row is not None else None

    async def create_user(self, user: StoredUser) -> StoredUser:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                INSERT INTO users (id, username, display_name, role, enabled, password_hash, scene_ids, package_ids)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                RETURNING id, username, display_name, role, enabled, password_hash, auth_version, revision, scene_ids, package_ids, created_at, updated_at
                """,
                (user.id, user.username, user.display_name, user.role, user.enabled, user.password_hash, list(user.scene_ids), list(user.package_ids)),
            )
            row = await cur.fetchone()
            if row is None:
                raise ApiError(409, "USER_ALREADY_EXISTS", "用户名或账号 ID 已存在")
            return _row_to_user(row)

    async def update_user(
        self,
        user_id: str,
        *,
        expected_revision: int,
        display_name: str | None = None,
        role: Literal["admin", "user"] | None = None,
        enabled: bool | None = None,
        password_hash: str | None = None,
        scene_ids: tuple[str, ...] | None = None,
        package_ids: tuple[str, ...] | None = None,
    ) -> StoredUser:
        async with self._db.write_tx() as cur:
            await cur.execute(
                "SELECT id, username, display_name, role, enabled, password_hash, auth_version, revision, scene_ids, package_ids, created_at, updated_at FROM users WHERE id = %s FOR UPDATE",
                (user_id,),
            )
            row = await cur.fetchone()
            if row is None:
                raise ApiError(404, "OBJECT_NOT_FOUND", "账号不存在")
            existing = _row_to_user(row)
            if existing.revision != expected_revision:
                raise ApiError(409, "USER_REVISION_CONFLICT", "账号信息已变化，请重新读取", details={"currentRevision": existing.revision})
            await cur.execute(
                """
                UPDATE users
                SET display_name = %s, role = %s, enabled = %s, password_hash = %s, scene_ids = %s, package_ids = %s
                WHERE id = %s AND revision = %s
                RETURNING id, username, display_name, role, enabled, password_hash, auth_version, revision, scene_ids, package_ids, created_at, updated_at
                """,
                (
                    display_name if display_name is not None else existing.display_name,
                    role if role is not None else existing.role,
                    enabled if enabled is not None else existing.enabled,
                    password_hash if password_hash is not None else existing.password_hash,
                    list(scene_ids if scene_ids is not None else existing.scene_ids),
                    list(package_ids if package_ids is not None else existing.package_ids),
                    user_id,
                    expected_revision,
                ),
            )
            updated_row = await cur.fetchone()
            if updated_row is None:
                raise ApiError(409, "USER_REVISION_CONFLICT", "账号信息已变化，请重新读取")
            return _row_to_user(updated_row)

    async def list_users(self, *, limit: int, after_created_at: str | None, after_id: str | None) -> list[StoredUser]:
        async with self._db.read_only_tx() as cur:
            if after_created_at is not None and after_id is not None:
                await cur.execute(
                    """
                    SELECT id, username, display_name, role, enabled, password_hash, auth_version, revision, scene_ids, package_ids, created_at, updated_at
                    FROM users WHERE (created_at, id) < (%s::timestamptz, %s)
                    ORDER BY created_at DESC, id DESC LIMIT %s
                    """,
                    (after_created_at, after_id, limit + 1),
                )
            else:
                await cur.execute(
                    """
                    SELECT id, username, display_name, role, enabled, password_hash, auth_version, revision, scene_ids, package_ids, created_at, updated_at
                    FROM users ORDER BY created_at DESC, id DESC LIMIT %s
                    """,
                    (limit + 1,),
                )
            return [_row_to_user(r) for r in await cur.fetchall()]

    async def issue_credential(self, cred: StoredCredential) -> StoredCredential:
        async with self._db.write_tx() as cur:
            await cur.execute("SELECT enabled, auth_version FROM users WHERE id = %s FOR SHARE", (cred.user_id,))
            row = await cur.fetchone()
            if row is None or not bool(row[0]) or int(row[1]) != cred.auth_version:
                raise ApiError(401, "ACCOUNT_DISABLED", "账号不可用或状态已变更")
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

    async def lookup_credential_and_user(self, token_hash: bytes) -> tuple[StoredCredential, StoredUser] | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """
                SELECT c.id, c.user_id, c.kind, c.token_hash, c.auth_version, c.label, c.created_at, c.expires_at, c.revoked_at,
                       u.id, u.username, u.display_name, u.role, u.enabled, u.password_hash, u.auth_version, u.revision, u.scene_ids, u.package_ids, u.created_at, u.updated_at
                FROM credentials c JOIN users u ON u.id = c.user_id
                WHERE c.token_hash = %s
                """,
                (token_hash,),
            )
            r = await cur.fetchone()
            if r is None:
                return None
            cred = StoredCredential(
                r[0], r[1], r[2], bytes(r[3]), int(r[4]), r[5], _iso(r[6]), _iso(r[7]), _iso(r[8]) if r[8] else None
            )
            user = _row_to_user(r[9:])
            return cred, user

    async def revoke_credential(self, token_hash: bytes) -> bool:
        async with self._db.write_tx() as cur:
            await cur.execute(
                "UPDATE credentials SET revoked_at = clock_timestamp() WHERE token_hash = %s AND revoked_at IS NULL RETURNING 1",
                (token_hash,),
            )
            return (await cur.fetchone()) is not None

    async def list_credentials(self, user_id: str, *, kind: Literal["session", "api"] = "api") -> list[StoredCredential]:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """
                SELECT id, user_id, kind, token_hash, auth_version, label, created_at, expires_at, revoked_at
                FROM credentials
                WHERE user_id = %s AND kind = %s
                ORDER BY created_at DESC, id DESC
                """,
                (user_id, kind),
            )
            return [
                StoredCredential(r[0], r[1], r[2], bytes(r[3]), int(r[4]), r[5], _iso(r[6]), _iso(r[7]), _iso(r[8]) if r[8] else None)
                for r in await cur.fetchall()
            ]

    async def revoke_credential_by_id(self, user_id: str, credential_id: str) -> StoredCredential | None:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                UPDATE credentials
                SET revoked_at = COALESCE(revoked_at, clock_timestamp())
                WHERE user_id = %s AND id = %s
                RETURNING id, user_id, kind, token_hash, auth_version, label, created_at, expires_at, revoked_at
                """,
                (user_id, credential_id),
            )
            r = await cur.fetchone()
            if r is None:
                return None
            return StoredCredential(r[0], r[1], r[2], bytes(r[3]), int(r[4]), r[5], _iso(r[6]), _iso(r[7]), _iso(r[8]) if r[8] else None)

    async def write_audit(self, actor_user_id: str | None, action: str, target_type: str, target_id: str, details: dict[str, Any]) -> None:
        async with self._db.write_tx() as cur:
            await cur.execute(
                "INSERT INTO audit_logs (actor_user_id, action, target_type, target_id, details_jsonb) VALUES (%s, %s, %s, %s, %s::jsonb)",
                (actor_user_id, action, target_type, target_id, json.dumps(details, ensure_ascii=False)),
            )

    @staticmethod
    async def pin_admin_in_tx(cur: Any, token_hash: bytes, expected_actor: str | None) -> tuple[str, str]:
        """Call public.pin_admin inside an active READ COMMITTED write transaction."""
        await cur.execute("SELECT user_id, decision FROM public.pin_admin(%s, %s)", (token_hash, expected_actor))
        row = await cur.fetchone()
        if row is None:
            return "", "AUTH_REQUIRED"
        return (row[0] or ""), str(row[1])
