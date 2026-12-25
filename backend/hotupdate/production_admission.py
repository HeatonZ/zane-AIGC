"""Production-only ownership and boot checks for the pause/resume controller."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from backend.hotupdate.admission import AdmissionGate, WriterProofRejected
from backend.migrations.runner import discover_migrations

# Advisory locks with two int keys are scoped to the current PostgreSQL database.
# One connection owns this lease for the entire stable launcher lifetime.
_LOCK_KEYS = (0x5A414E45, 5)


@dataclass(frozen=True, slots=True)
class ProductionWriter:
    db: Any
    pid: int
    started_at: Any

    async def prove(self, cursor: Any) -> None:
        await cursor.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid
                WHERE l.locktype = 'advisory' AND l.mode = 'ExclusiveLock' AND l.granted
                  AND l.classid = %s::oid AND l.objid = %s::oid AND l.objsubid = 2
                  AND l.pid = %s AND a.backend_start = %s
                  AND a.datname = current_database()
            )
            """,
            (*_LOCK_KEYS, self.pid, self.started_at),
        )
        if await cursor.fetchone() != (True,):
            raise WriterProofRejected("production writer ownership cannot be confirmed")

    async def lock_foundation(self, cursor: Any, *, exclusive: bool = False, read_only: bool = False) -> None:
        # The existing required v1 row fences earlier accepted writes even if v5
        # was absent when those ownership-only writers started.
        lock = "" if read_only else " FOR UPDATE" if exclusive else " FOR SHARE"
        await cursor.execute("SELECT version FROM schema_migrations WHERE version = 1" + lock)
        if await cursor.fetchone() != (1,):
            raise WriterProofRejected("the database foundation is not confirmed")

    async def prove_unenrolled(self, cursor: Any, *, read_only: bool) -> None:
        await self.lock_foundation(cursor, read_only=read_only)
        await self.prove(cursor)
        await cursor.execute(
            "SELECT to_regclass('release_work_admission') IS NOT NULL,"
            " EXISTS (SELECT 1 FROM schema_migrations WHERE version = 5)"
        )
        applied = await cursor.fetchone()
        if applied == (False, False):
            return
        if applied != (True, True):
            raise WriterProofRejected("admission schema is unknown")
        await cursor.execute("SELECT phase, epoch, operation_id FROM release_work_admission WHERE singleton")
        if await cursor.fetchone() != ("open", 0, None):
            raise WriterProofRejected("an enrolled database requires the pause-only controller")


@asynccontextmanager
async def hold_production_writer(db: Any) -> AsyncIterator[ProductionWriter]:
    """Refuse competing new launchers; never attempt takeover or lock recovery."""
    async with db._connection() as conn:
        owned = False
        try:
            async with conn.transaction(), conn.cursor() as cursor:
                await cursor.execute(
                    """
                    SELECT pg_try_advisory_lock(%s, %s), pg_backend_pid(), backend_start
                    FROM pg_stat_activity WHERE pid = pg_backend_pid()
                    """,
                    _LOCK_KEYS,
                )
                row = await cursor.fetchone()
                if row is None or row[0] is not True or type(row[1]) is not int or row[2] is None:
                    raise RuntimeError("another production writer is active or ownership is unknown")
            owned = True
            yield ProductionWriter(db, row[1], row[2])
        finally:
            if not owned:
                # The server may have obtained the lock before returning an unknown result.
                await conn.close()
            else:
                try:
                    async with conn.transaction(), conn.cursor() as cursor:
                        await cursor.execute("SELECT pg_advisory_unlock(%s, %s)", _LOCK_KEYS)
                except Exception:
                    await conn.close()


async def prepare_production_admission(
    db: Any,
    writer: ProductionWriter,
    *,
    enabled: bool,
    allow_release_switch: bool = False,
) -> AdmissionGate:
    """Every managed or ordinary PostgreSQL launcher keeps an ownership guard."""
    if writer.db is not db:
        raise RuntimeError("production writer does not belong to the runtime database")
    gate = AdmissionGate(
        db,
        production_writer=writer,
        pause_enabled=enabled,
        allow_release_switch=allow_release_switch,
    )
    async with db.write_tx() as cursor:
        # Wait for transactions admitted under a previous launcher to leave.
        await writer.lock_foundation(cursor, exclusive=True)
        await writer.prove(cursor)
        await cursor.execute(
            "SELECT to_regclass('schema_migrations') IS NOT NULL,"
            " to_regclass('release_work_admission') IS NOT NULL"
        )
        schema = await cursor.fetchone()
        if schema is None or len(schema) != 2 or any(type(flag) is not bool for flag in schema):
            raise WriterProofRejected("admission schema is unknown")
        metadata, table = schema
        version = None
        if metadata:
            await cursor.execute("SELECT name, checksum FROM schema_migrations WHERE version = 5")
            version = await cursor.fetchone()
        if not table and version is None and not enabled:
            await writer.prove_unenrolled(cursor, read_only=False)
            return gate  # established pre-0005 database, with live ownership checks
        migration = next((m for m in discover_migrations() if m.version == 5), None)
        if (not table or migration is None or migration.name != "release_work_admission"
                or version != (migration.name, migration.checksum)):
            raise RuntimeError("verified admission migration 0005 is required")
        await gate.check_production_boot(cursor, enabled=enabled)
    return gate