"""Read-only PostgreSQL queries behind the admin log viewer.

``system_logs`` (migration 0003) is authoritative. Cursors are keyset anchors on
``sequence``; the writer serializes insert+commit on a transaction advisory lock,
so sequence order equals commit order and descending pagination cannot skip a
late commit. A cursor only fails when the retention purge removed its anchor.
"""
from __future__ import annotations

from datetime import datetime
import json
from typing import Any

from backend.core.db import Database
from backend.core.log_buffer import (
    LEVELS,
    LogCursorError,
    LogCursorStale,
    LogFilter,
    decode_cursor,
    encode_cursor,
)

_RUN_ID_FIELDS = ("sourceRunId", "newRunId", "parentRunId")
_MAX_LIMIT = 200


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return str(value)


def _like_prefix(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"{escaped}%"


def _where(filter_spec: LogFilter, *, cursor_sequence: int | None = None) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if filter_spec.level:
        allowed = [name for name, rank in (("info", 10), ("warn", 20), ("error", 30)) if rank >= {"info": 10, "warn": 20, "error": 30}[filter_spec.level]]
        clauses.append("level = ANY(%s)")
        params.append(allowed)
    if filter_spec.event:
        clauses.append("event LIKE %s")
        params.append(_like_prefix(filter_spec.event))
    if filter_spec.exclude_event:
        clauses.append("event NOT LIKE %s")
        params.append(_like_prefix(filter_spec.exclude_event))
    if filter_spec.request_id:
        clauses.append("request_id = %s")
        params.append(filter_spec.request_id)
    if filter_spec.run_id:
        ancestors = " OR ".join(f"fields_jsonb ->> '{field}' = %s" for field in _RUN_ID_FIELDS)
        clauses.append(f"(run_id = %s OR {ancestors})")
        params.extend([filter_spec.run_id] * (1 + len(_RUN_ID_FIELDS)))
    if filter_spec.scene_id:
        clauses.append("scene_id = %s")
        params.append(filter_spec.scene_id)
    if filter_spec.package_run_id:
        clauses.append("package_run_id = %s")
        params.append(filter_spec.package_run_id)
    if filter_spec.release_id:
        clauses.append("release_id = %s")
        params.append(filter_spec.release_id)
    if filter_spec.since:
        clauses.append("occurred_at >= %s::timestamptz")
        params.append(filter_spec.since)
    if filter_spec.until:
        clauses.append("occurred_at <= %s::timestamptz")
        params.append(filter_spec.until)
    if filter_spec.q:
        needle = f"%{filter_spec.q.replace(chr(92), chr(92) * 2).replace('%', chr(92) + '%').replace('_', chr(92) + '_')}%"
        clauses.append("(event ILIKE %s OR fields_jsonb::text ILIKE %s)")
        params.extend([needle, needle])
    if cursor_sequence is not None:
        clauses.append("sequence < %s")
        params.append(cursor_sequence)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params


async def query_system_logs_db(
    db: Database,
    filter_spec: LogFilter,
    *,
    limit: int,
    cursor: str | None,
    max_rows: int,
) -> dict[str, Any]:
    """Return one page of durable logs in the ``SystemLogPage`` shape."""
    if limit < 1 or limit > _MAX_LIMIT:
        raise ValueError("limit out of range")
    decoded = decode_cursor(cursor) if cursor else None
    if decoded is not None and decoded.fingerprint != filter_spec.fingerprint():
        raise LogCursorError("filter")

    async with db.read_only_tx() as cur:
        # One consistent snapshot for meta, stats, count and the page. Without this,
        # a concurrent retention purge could make `retainedFromSequence`, `total` and
        # the returned rows describe different moments.
        await cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        await cur.execute("SELECT store_id::text, purged_count, revision FROM system_log_meta WHERE id = 1")
        meta = await cur.fetchone()
        if meta is None:
            raise RuntimeError("system_log_meta row missing; run migrations")
        epoch = str(meta[0])
        purged = int(meta[1])
        revision = int(meta[2])
        if decoded is not None and decoded.epoch != epoch:
            raise LogCursorError("epoch")

        await cur.execute("SELECT MIN(sequence), COUNT(*) FROM system_logs")
        stats = await cur.fetchone()
        retained = int(stats[0]) if stats and stats[0] is not None else 0
        size = int(stats[1]) if stats and stats[1] is not None else 0
        if decoded is not None and decoded.sequence < retained:
            raise LogCursorStale(retained, current_revision=epoch)

        await cur.execute("SELECT DISTINCT level FROM system_logs")
        levels = {str(row[0]) for row in await cur.fetchall()}
        levels_available = [name for name in LEVELS if name in levels]

        where, params = _where(filter_spec)
        await cur.execute(f"SELECT COUNT(*) FROM system_logs{where}", params)
        total_row = await cur.fetchone()
        total = int(total_row[0]) if total_row else 0

        where_page, page_params = _where(
            filter_spec, cursor_sequence=decoded.sequence if decoded is not None else None
        )
        await cur.execute(
            f"""
            SELECT sequence, occurred_at, level, event, fields_jsonb, truncated
            FROM system_logs{where_page}
            ORDER BY sequence DESC
            LIMIT %s
            """,
            [*page_params, limit + 1],
        )
        rows = await cur.fetchall()

    has_more = len(rows) > limit
    rows = rows[:limit]
    entries: list[dict[str, Any]] = []
    for row in rows:
        fields = row[4]
        if isinstance(fields, str):
            try:
                fields = json.loads(fields)
            except ValueError:
                fields = {}
        entries.append(
            {
                "sequence": int(row[0]),
                "time": _iso(row[1]),
                "level": str(row[2]),
                "event": str(row[3]),
                "fields": fields if isinstance(fields, dict) else {},
                "truncated": bool(row[5]),
            }
        )
    next_cursor = (
        encode_cursor(entries[-1]["sequence"], filter_spec.fingerprint(), epoch) if has_more and entries else None
    )
    return {
        "schemaVersion": 1,
        "source": "database",
        "revision": f"{epoch}:{revision}",
        "entries": entries,
        "total": total,
        "hasMore": has_more,
        "nextCursor": next_cursor,
        "buffer": {
            "capacity": max_rows,
            "size": size,
            "dropped": 0,
            "retainedFromSequence": retained,
        },
        "levelsAvailable": levels_available,
        "nextAction": "read_ops_log_or_narrow_filter",
        "persisted": True,
        "purged": purged,
    }
