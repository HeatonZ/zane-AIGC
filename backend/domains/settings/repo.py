"""System settings repository protocol with PostgreSQL (system_settings) and in-memory implementations."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import threading
from typing import Any, Protocol

from backend.core.db import Database
from backend.core.errors import ApiError


RELEASE_HOOK_SETTING_PREFIX = "internal:release-hook:"


def _visible_setting(key: str) -> bool:
    return not key.startswith(RELEASE_HOOK_SETTING_PREFIX)


def _reject_internal_setting(key: str) -> None:
    if not _visible_setting(key):
        raise ApiError(404, "OBJECT_NOT_FOUND", "未找到配置")


@dataclass(frozen=True, slots=True)
class StoredSetting:
    key: str
    revision: int
    value: dict[str, Any]
    updated_at: str


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(value)


class SettingsRepository(Protocol):
    async def get(self, key: str) -> StoredSetting | None: ...
    async def put_checked(self, key: str, expected_revision: int, value: dict[str, Any]) -> StoredSetting: ...
    async def list_prefix(self, prefix: str) -> list[StoredSetting]: ...
    async def delete_checked(self, key: str, expected_revision: int) -> bool: ...


class MemorySettingsRepo:
    """In-memory repository enforcing CAS revision checks per setting key."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[str, StoredSetting] = {}

    async def get(self, key: str) -> StoredSetting | None:
        if not _visible_setting(key):
            return None
        with self._lock:
            row = self._rows.get(key)
            if row is None:
                return None
            return StoredSetting(key=row.key, revision=row.revision, value=dict(row.value), updated_at=row.updated_at)

    async def put_checked(self, key: str, expected_revision: int, value: dict[str, Any]) -> StoredSetting:
        _reject_internal_setting(key)
        with self._lock:
            cur = self._rows.get(key)
            cur_rev = cur.revision if cur else 0
            if cur_rev != expected_revision:
                raise ApiError(
                    409,
                    "RESOURCE_REVISION_CONFLICT",
                    "配置已变化，请重新读取同一配置后核对",
                    details={"currentRevision": cur_rev},
                )
            now_s = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            stored = StoredSetting(key=key, revision=expected_revision + 1, value=dict(value), updated_at=now_s)
            self._rows[key] = stored
            return stored

    async def list_prefix(self, prefix: str) -> list[StoredSetting]:
        with self._lock:
            return [
                StoredSetting(key=r.key, revision=r.revision, value=dict(r.value), updated_at=r.updated_at)
                for k, r in sorted(self._rows.items(), key=lambda kv: kv[0])
                if k.startswith(prefix) and _visible_setting(k)
            ]

    async def delete_checked(self, key: str, expected_revision: int) -> bool:
        _reject_internal_setting(key)
        with self._lock:
            cur = self._rows.get(key)
            if cur is None:
                return False
            if cur.revision != expected_revision:
                raise ApiError(
                    409,
                    "RESOURCE_REVISION_CONFLICT",
                    "配置已变化，请重新读取同一配置后核对",
                    details={"currentRevision": cur.revision},
                )
            del self._rows[key]
            return True


class PostgresSettingsRepo:
    """PostgreSQL implementation targeting system_settings(setting_key, revision, value_jsonb, updated_at)."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def get(self, key: str) -> StoredSetting | None:
        if not _visible_setting(key):
            return None
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT setting_key, revision, value_jsonb, updated_at FROM system_settings WHERE setting_key = %s",
                (key,),
            )
            row = await cur.fetchone()
            if row is None:
                return None
            val = row[2] if isinstance(row[2], dict) else json.loads(row[2])
            return StoredSetting(key=row[0], revision=int(row[1]), value=dict(val), updated_at=_iso(row[3]))

    async def put_checked(self, key: str, expected_revision: int, value: dict[str, Any]) -> StoredSetting:
        _reject_internal_setting(key)
        payload = json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
        async with self._db.write_tx() as cur:
            await cur.execute("SELECT revision FROM system_settings WHERE setting_key = %s FOR UPDATE", (key,))
            row = await cur.fetchone()
            cur_rev = int(row[0]) if row is not None else 0
            if cur_rev != expected_revision:
                raise ApiError(
                    409,
                    "RESOURCE_REVISION_CONFLICT",
                    "配置已变化，请重新读取同一配置后核对",
                    details={"currentRevision": cur_rev},
                )
            if row is None:
                await cur.execute(
                    """
                    INSERT INTO system_settings (setting_key, revision, value_jsonb)
                    VALUES (%s, %s, %s::jsonb)
                    RETURNING updated_at
                    """,
                    (key, expected_revision + 1, payload),
                )
            else:
                await cur.execute(
                    """
                    UPDATE system_settings
                    SET revision = %s, value_jsonb = %s::jsonb, updated_at = clock_timestamp()
                    WHERE setting_key = %s AND revision = %s
                    RETURNING updated_at
                    """,
                    (expected_revision + 1, payload, key, expected_revision),
                )
            updated_row = await cur.fetchone()
            if updated_row is None:
                raise ApiError(409, "RESOURCE_REVISION_CONFLICT", "配置已变化，请重新读取同一配置后核对")
            return StoredSetting(key=key, revision=expected_revision + 1, value=dict(value), updated_at=_iso(updated_row[0]))

    async def list_prefix(self, prefix: str) -> list[StoredSetting]:
        async with self._db.read_only_tx() as cur:
            escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            await cur.execute(
                "SELECT setting_key, revision, value_jsonb, updated_at FROM system_settings "
                "WHERE setting_key LIKE %s ESCAPE '\\' AND NOT starts_with(setting_key, %s) ORDER BY setting_key ASC",
                (escaped, RELEASE_HOOK_SETTING_PREFIX),
            )
            out: list[StoredSetting] = []
            for row in await cur.fetchall():
                val = row[2] if isinstance(row[2], dict) else json.loads(row[2])
                out.append(StoredSetting(key=row[0], revision=int(row[1]), value=dict(val), updated_at=_iso(row[3])))
            return out

    async def delete_checked(self, key: str, expected_revision: int) -> bool:
        _reject_internal_setting(key)
        async with self._db.write_tx() as cur:
            await cur.execute("SELECT revision FROM system_settings WHERE setting_key = %s FOR UPDATE", (key,))
            row = await cur.fetchone()
            if row is None:
                return False
            cur_rev = int(row[0])
            if cur_rev != expected_revision:
                raise ApiError(
                    409,
                    "RESOURCE_REVISION_CONFLICT",
                    "配置已变化，请重新读取同一配置后核对",
                    details={"currentRevision": cur_rev},
                )
            await cur.execute("DELETE FROM system_settings WHERE setting_key = %s AND revision = %s", (key, expected_revision))
            return True