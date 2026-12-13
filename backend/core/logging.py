"""Process-wide structured logging: validated events, redaction, bounded async persistence.

Contract summary (see ``docs/design/logging.md``):

* :func:`log` never raises and never blocks on PostgreSQL.
* PostgreSQL ``system_logs`` is authoritative; the in-process ring is only the
  live/pending window and the memory-only fallback.
* Records are redacted and size-bounded *before* they reach the buffer or queue.
* The writer owns its own connection, batches inserts, retries with exponential
  backoff, deduplicates on a per-record UUID, and drops oldest-first with an
  explicit counter instead of silently evicting.
* Sequence numbers commit in order because inserts serialize on a transaction
  scoped advisory lock, so descending keyset pagination cannot skip late commits.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import atexit
import os
import re
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, Iterator
from uuid import uuid4

from backend.core.log_buffer import LEVEL_ORDER, LEVELS, LogBuffer, LogFilter, LogQueryResult, LogRecord
from backend.core.redaction import redact_fields, redact_log_text

if TYPE_CHECKING:
    from backend.core.config import BackendSettings

_DEFAULT_CAPACITY = 2000
_DEFAULT_DB_MAX_ROWS = 200_000
_DEFAULT_RETENTION_DAYS = 14
_DEFAULT_PENDING_MAX = 5_000
_BATCH_MAX = 200
_MIN_BACKOFF = 0.5
_MAX_BACKOFF = 30.0
_PURGE_BATCH = 2_000
_PURGE_BATCHES_PER_CYCLE = 5
_PURGE_INTERVAL_SECONDS = 900.0
_STDERR_LOCK = threading.Lock()
_RUNTIME_LOCK = threading.RLock()
_runtime: "LogRuntime | None" = None
_atexit_registered = False
# Any stable int64 works; this one spells "ZANLOG".
_ADVISORY_LOCK_KEY = 0x5A_41_4E_4C_4F_47

_EVENT_SAFE_RE = re.compile(r"[^A-Za-z0-9_.:-]+")
_CONTEXT: dict[str, ContextVar[str | None]] = {
    "requestId": ContextVar("log_request_id", default=None),
    "runId": ContextVar("log_run_id", default=None),
    "stepId": ContextVar("log_step_id", default=None),
    "sceneId": ContextVar("log_scene_id", default=None),
    "packageRunId": ContextVar("log_package_run_id", default=None),
    "actorId": ContextVar("log_actor_id", default=None),
}
_CONTEXT_ALIASES = {
    "request_id": "requestId",
    "run_id": "runId",
    "step_id": "stepId",
    "scene_id": "sceneId",
    "package_run_id": "packageRunId",
    "actor_id": "actorId",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _normalize_level(value: str | None) -> str:
    level = (value or "").strip().lower()
    return level if level in LEVEL_ORDER else "info"


def normalize_event(event: str) -> str:
    """Bound and sanitize an event name; callers never control the stored shape."""
    text = str(event or "").strip()
    cleaned = _EVENT_SAFE_RE.sub("_", text)[:96]
    if not cleaned or not cleaned[0].isalnum():
        cleaned = "log.invalid_event"
    return cleaned


def _env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if minimum <= value <= maximum else default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


@contextmanager
def bind_context(**fields: str | None) -> Iterator[None]:
    """Bind request/run/step identity for every log emitted inside the block."""
    tokens: list[tuple[ContextVar[str | None], Any]] = []
    try:
        for key, value in fields.items():
            name = _CONTEXT_ALIASES.get(key, key)
            var = _CONTEXT.get(name)
            if var is None:
                continue
            tokens.append((var, var.set(str(value)[:128] if value is not None else None)))
        yield
    finally:
        for var, token in reversed(tokens):
            try:
                var.reset(token)
            except ValueError:
                # A different context/thread finished first; the value is irrelevant now.
                pass


def current_context() -> dict[str, str]:
    """Return the currently bound log context as camelCase fields."""
    out: dict[str, str] = {}
    for name, var in _CONTEXT.items():
        value = var.get()
        if value:
            out[name] = value
    return out


class LogWriter:
    """Daemon batcher writing records into ``system_logs`` with bounded memory and retries."""

    def __init__(
        self,
        dsn: str,
        *,
        max_rows: int,
        retention_days: int,
        release_id: str,
        max_pending: int = _DEFAULT_PENDING_MAX,
    ) -> None:
        self._dsn = dsn
        self._max_rows = max_rows
        self._retention_days = retention_days
        self._release_id = release_id
        self._process_id = str(os.getpid())
        self._max_pending = max(1, max_pending)
        self._pending: deque[LogRecord] = deque()
        self._cond = threading.Condition()
        self._closing = False
        self._drain_deadline = 0.0
        self._inflight = 0
        self._dropped = 0
        self._failed_batches = 0
        self._inserted = 0
        self._last_error = ""
        self._last_error_at = 0.0
        self._degraded = False
        self._thread = threading.Thread(target=self._run, name="zane-log-writer", daemon=True)
        self._thread.start()

    # -- introspection -----------------------------------------------------
    @property
    def dropped(self) -> int:
        with self._cond:
            return self._dropped

    @property
    def inserted(self) -> int:
        with self._cond:
            return self._inserted

    @property
    def pending(self) -> int:
        with self._cond:
            return len(self._pending) + self._inflight

    @property
    def degraded(self) -> bool:
        with self._cond:
            return self._degraded

    @property
    def last_error(self) -> str:
        with self._cond:
            return self._last_error

    @property
    def release_id(self) -> str:
        with self._cond:
            return self._release_id

    def set_release_id(self, release_id: str) -> None:
        """Adopt a new release label without interrupting the writer thread."""
        with self._cond:
            self._release_id = release_id

    # -- producer side -----------------------------------------------------
    def enqueue(self, record: LogRecord) -> None:
        with self._cond:
            if self._closing:
                self._dropped += 1
                return
            while len(self._pending) >= self._max_pending:
                self._pending.popleft()
                self._dropped += 1
            self._pending.append(record)
            self._cond.notify()

    def flush(self, timeout: float = 5.0) -> bool:
        """Block until the queue and the in-flight batch are committed (or timeout)."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._cond:
            while (self._pending or self._inflight) and not self._closing:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
            return not self._pending and self._inflight == 0

    def close(self, timeout: float = 5.0) -> None:
        """Stop after a bounded drain; records that cannot be written are counted as dropped."""
        with self._cond:
            if self._closing:
                already_closing = True
            else:
                already_closing = False
                self._closing = True
                self._drain_deadline = time.monotonic() + max(0.0, timeout)
                self._cond.notify_all()
        if already_closing:
            self._thread.join(max(0.0, timeout))
            return
        self._thread.join(max(0.0, timeout) + 0.5)
        if self._thread.is_alive():
            # Daemon thread: process exit reaps it. Never block shutdown forever.
            self._note_error("log writer still running after close timeout")
        with self._cond:
            abandoned = len(self._pending)
            if abandoned:
                self._pending.clear()
                self._dropped += abandoned

    # -- writer side -------------------------------------------------------
    def _note_error(self, message: str) -> None:
        """Report a writer failure without leaking DSNs, credentials, or payloads."""
        now = time.monotonic()
        safe, _ = redact_log_text(str(message), limit=400)
        with self._cond:
            self._degraded = True
            self._last_error = safe
            throttle = now - self._last_error_at < 30.0
            self._last_error_at = now
        if throttle:
            return
        try:
            print(f"[logging] {safe}", file=sys.stderr, flush=True)
        except Exception:
            pass

    def _connect(self) -> Any:
        import psycopg

        conn = psycopg.connect(
            self._dsn,
            connect_timeout=2,
            autocommit=False,
            application_name="zane-log-writer",
        )
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = '5000ms'")
            cur.execute("SET idle_in_transaction_session_timeout = '10000ms'")
        conn.commit()
        return conn

    @staticmethod
    def _identity(value: Any, limit: int = 128) -> str | None:
        """Bound identity columns so one long field can never poison a whole batch."""
        text = str(value or "").strip()
        return text[:limit] if text else None

    def _insert(self, conn: Any, batch: list[LogRecord]) -> None:
        from psycopg.types.json import Jsonb

        # Snapshot once per batch so one batch never mixes two release labels.
        release_id = self.release_id
        rows = [
            (
                record.event_id or uuid4().hex,
                record.time,
                record.level,
                record.event,
                Jsonb(record.fields),
                self._identity(record.fields.get("requestId")),
                self._identity(record.fields.get("runId")),
                self._identity(record.fields.get("stepId")),
                self._identity(record.fields.get("sceneId")),
                self._identity(record.fields.get("packageRunId")),
                str(record.fields.get("releaseId") or release_id)[:96],
                self._process_id,
                bool(record.truncated),
            )
            for record in batch
        ]
        with conn.cursor() as cur:
            # Serialize insert+commit so identity order equals commit order; without
            # this a late-committing smaller sequence could be skipped by a cursor.
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (_ADVISORY_LOCK_KEY,))
            cur.executemany(
                """
                INSERT INTO system_logs (
                    event_id, occurred_at, level, event, fields_jsonb, request_id,
                    run_id, step_id, scene_id, package_run_id, release_id, process_id, truncated
                ) VALUES (
                    %s::uuid, %s::timestamptz, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (event_id) DO NOTHING
                """,
                rows,
            )
        conn.commit()

    def _purge(self, conn: Any) -> int:
        """Bounded retention/row-cap cleanup; never runs on the read path."""
        deleted_total = 0
        with conn.cursor() as cur:
            for _ in range(_PURGE_BATCHES_PER_CYCLE):
                cur.execute(
                    """
                    DELETE FROM system_logs WHERE sequence IN (
                        SELECT sequence FROM system_logs
                        WHERE occurred_at < clock_timestamp() - make_interval(days => %s)
                        ORDER BY sequence ASC LIMIT %s
                    )
                    """,
                    (self._retention_days, _PURGE_BATCH),
                )
                deleted = max(0, int(cur.rowcount or 0))
                deleted_total += deleted
                if deleted < _PURGE_BATCH:
                    break
            for _ in range(_PURGE_BATCHES_PER_CYCLE):
                cur.execute(
                    """
                    DELETE FROM system_logs WHERE sequence IN (
                        SELECT sequence FROM system_logs
                        ORDER BY sequence DESC OFFSET %s LIMIT %s
                    )
                    """,
                    (self._max_rows, _PURGE_BATCH),
                )
                deleted = max(0, int(cur.rowcount or 0))
                deleted_total += deleted
                if deleted < _PURGE_BATCH:
                    break
            if deleted_total:
                cur.execute(
                    """
                    UPDATE system_log_meta
                    SET purged_count = purged_count + %s, revision = revision + 1, updated_at = clock_timestamp()
                    WHERE id = 1
                    """,
                    (deleted_total,),
                )
        conn.commit()
        return deleted_total

    def _requeue(self, batch: list[LogRecord]) -> None:
        with self._cond:
            for record in reversed(batch):
                if len(self._pending) >= self._max_pending:
                    self._dropped += 1
                    continue
                self._pending.appendleft(record)
            # The batch moved from in-flight back to pending: waiters must re-evaluate
            # instead of sleeping until the flush timeout on a retry that may succeed.
            self._cond.notify_all()

    def _wait_backoff(self, seconds: float) -> None:
        """Sleep between retries, but never past the shutdown drain deadline."""
        with self._cond:
            if self._closing:
                seconds = max(0.0, min(seconds, self._drain_deadline - time.monotonic()))
            self._cond.wait(seconds)

    def _past_drain_deadline(self) -> bool:
        with self._cond:
            return self._closing and time.monotonic() >= self._drain_deadline

    def _run(self) -> None:
        conn: Any = None
        backoff = _MIN_BACKOFF
        next_purge = time.monotonic() + _PURGE_INTERVAL_SECONDS
        while True:
            with self._cond:
                while not self._pending and not self._closing:
                    self._cond.wait(5.0)
                closing = self._closing
                if closing and (not self._pending or time.monotonic() >= self._drain_deadline):
                    if self._pending:
                        abandoned = len(self._pending)
                        self._pending.clear()
                        self._dropped += abandoned
                    break
                batch: list[LogRecord] = []
                while self._pending and len(batch) < _BATCH_MAX:
                    batch.append(self._pending.popleft())
                self._inflight += len(batch)
            try:
                if self._past_drain_deadline():
                    raise TimeoutError("writer drain deadline elapsed")
                if conn is None:
                    conn = self._connect()
                self._insert(conn, batch)
            except Exception as exc:
                self._failed_batches += 1
                self._note_error(f"log insert failed: {type(exc).__name__}: {exc}")
                with self._cond:
                    # Transfer the failed batch atomically: flush must never observe
                    # both an empty queue and zero in-flight before requeue completes.
                    self._inflight -= len(batch)
                    expired = self._past_drain_deadline()
                    if expired:
                        self._dropped += len(batch)
                    else:
                        self._requeue(batch)
                    self._cond.notify_all()
                if expired:
                    break
                if conn is not None:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
                self._wait_backoff(backoff)
                backoff = min(_MAX_BACKOFF, backoff * 2)
                continue
            with self._cond:
                self._inflight = max(0, self._inflight - len(batch))
                self._inserted += len(batch)
                self._degraded = False
                self._cond.notify_all()
            backoff = _MIN_BACKOFF
            if time.monotonic() >= next_purge:
                try:
                    self._purge(conn)
                except Exception as exc:
                    self._note_error(f"log purge failed: {type(exc).__name__}: {exc}")
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
                next_purge = time.monotonic() + _PURGE_INTERVAL_SECONDS
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        with self._cond:
            self._cond.notify_all()


class LogRuntime:
    """One process-wide logger: ring buffer + optional PostgreSQL writer + stderr."""

    def __init__(
        self,
        *,
        capacity: int,
        level_floor: str,
        dsn: str | None,
        db_enabled: bool,
        max_rows: int,
        retention_days: int,
        release_id: str,
        stderr: bool,
        signature: tuple[Any, ...] = (),
    ) -> None:
        self.epoch = uuid4().hex[:12]
        self.buffer = LogBuffer(capacity, epoch=self.epoch)
        self.level_floor = _normalize_level(level_floor)
        self.release_id = release_id
        self.signature = signature
        self.max_rows = max_rows
        self.retention_days = retention_days
        self.db_configured = bool(dsn and db_enabled)
        self._stderr = stderr
        self.writer: LogWriter | None = None
        if dsn and db_enabled:
            self.writer = LogWriter(
                dsn,
                max_rows=max_rows,
                retention_days=retention_days,
                release_id=release_id,
            )

    @property
    def persistence(self) -> dict[str, Any]:
        """Expose honest persistence state for the admin page and health checks."""
        writer = self.writer
        if writer is None:
            return {"configured": False, "pending": 0, "dropped": 0, "inserted": 0, "degraded": False, "lastError": ""}
        return {
            "configured": True,
            "pending": writer.pending,
            "dropped": writer.dropped,
            "inserted": writer.inserted,
            "degraded": writer.degraded,
            "lastError": writer.last_error,
        }

    def set_release_id(self, release_id: str) -> None:
        """Relabel in place so a hot update keeps writing to the same table."""
        if not release_id or release_id == self.release_id:
            return
        self.release_id = release_id
        if self.writer is not None:
            self.writer.set_release_id(release_id)

    def log(self, level: str, event: str, fields: dict[str, Any]) -> None:
        normalized = _normalize_level(level)
        if LEVEL_ORDER[normalized] < LEVEL_ORDER[self.level_floor]:
            return
        merged: dict[str, Any] = {"releaseId": self.release_id}
        merged.update(current_context())
        for key, value in fields.items():
            if value is not None:
                merged[key] = value
        redacted, truncated = redact_fields(merged)
        record = self.buffer.append(
            time=_now_iso(),
            level=normalized,
            event=normalize_event(event),
            fields=redacted,
            truncated=truncated,
            event_id=str(uuid4()),
        )
        if self.writer is not None:
            self.writer.enqueue(record)
        if self._stderr:
            self._emit_stderr(record)

    def _emit_stderr(self, record: LogRecord) -> None:
        try:
            parts: list[str] = []
            for key, value in record.fields.items():
                if isinstance(value, str):
                    parts.append(f"{key}={value}")
                else:
                    import json

                    parts.append(f"{key}={json.dumps(value, ensure_ascii=False, default=str)}")
            line = f"{record.time[11:23]} {record.level.upper():5s} {record.event}"
            if parts:
                line += " " + " ".join(parts)
            if record.truncated:
                line += " truncated=true"
            safe, _ = redact_log_text(line, limit=4000)
            with _STDERR_LOCK:
                print(safe, file=sys.stderr, flush=False)
        except Exception:
            pass

    def query(self, filter_spec: LogFilter, *, limit: int, cursor: str | None = None) -> LogQueryResult:
        return self.buffer.query(filter_spec, limit=limit, cursor=cursor)

    def flush(self, timeout: float = 5.0) -> bool:
        if self.writer is None:
            return True
        return self.writer.flush(timeout)

    def close(self, timeout: float = 5.0) -> None:
        if self.writer is not None:
            self.writer.close(timeout)


def get_runtime() -> LogRuntime:
    """Return the process logger, creating a buffer-only default when unconfigured."""
    global _runtime
    if _runtime is None:
        with _RUNTIME_LOCK:
            if _runtime is None:
                _runtime = LogRuntime(
                    capacity=_DEFAULT_CAPACITY,
                    level_floor=os.environ.get("ZANE_LOG_LEVEL", "info"),
                    dsn=None,
                    db_enabled=False,
                    max_rows=_DEFAULT_DB_MAX_ROWS,
                    retention_days=_DEFAULT_RETENTION_DAYS,
                    release_id=os.environ.get("ZANE_RELEASE_ID", "dev"),
                    stderr=True,
                    signature=("default",),
                )
    return _runtime


def configure_logging(
    settings: "BackendSettings | None" = None,
    *,
    dsn: str | None = None,
    capacity: int | None = None,
    level: str | None = None,
    db_enabled: bool | None = None,
    max_rows: int | None = None,
    retention_days: int | None = None,
    stderr: bool | None = None,
    force: bool = False,
) -> LogRuntime:
    """Install the process logger once; admin, public, and hot-update reuse it.

    Repeated calls with the same effective configuration return the existing
    runtime instead of closing its writer, so one listener cannot silently stop
    persistence for the other.

    ``release_id`` is deliberately *not* part of the reuse signature: a hot update
    activates a new generation with a new release label while the process, the
    connection pool, and the writer thread stay alive. Changing only the release
    relabels the existing runtime in place; rebuilding the writer would drop the
    pending window and open a second connection for no reason.
    """
    global _runtime, _atexit_registered
    resolved_dsn = dsn if dsn is not None else (settings.database_dsn if settings is not None else None)
    resolved_release = (
        settings.release_id if settings is not None and settings.release_id else os.environ.get("ZANE_RELEASE_ID", "dev")
    )
    resolved_capacity = capacity if capacity is not None else _env_int(
        "ZANE_LOG_BUFFER_ENTRIES", _DEFAULT_CAPACITY, minimum=100, maximum=20_000
    )
    resolved_max_rows = max_rows if max_rows is not None else _env_int(
        "ZANE_LOG_DB_MAX_ROWS", _DEFAULT_DB_MAX_ROWS, minimum=1_000, maximum=2_000_000
    )
    resolved_retention = retention_days if retention_days is not None else _env_int(
        "ZANE_LOG_RETENTION_DAYS", _DEFAULT_RETENTION_DAYS, minimum=1, maximum=365
    )
    resolved_db_enabled = db_enabled if db_enabled is not None else _env_bool("ZANE_LOG_DB_ENABLED", True)
    resolved_stderr = stderr if stderr is not None else _env_bool("ZANE_LOG_STDERR", True)
    resolved_level = level if level is not None else os.environ.get("ZANE_LOG_LEVEL", "info")
    signature = (
        resolved_dsn or "",
        resolved_capacity,
        resolved_level,
        bool(resolved_db_enabled),
        resolved_max_rows,
        resolved_retention,
        bool(resolved_stderr),
    )
    with _RUNTIME_LOCK:
        existing = _runtime
        if existing is not None and not force and existing.signature == signature:
            existing.set_release_id(resolved_release)
            return existing
        _runtime = LogRuntime(
            capacity=resolved_capacity,
            level_floor=resolved_level,
            dsn=resolved_dsn,
            db_enabled=resolved_db_enabled,
            max_rows=resolved_max_rows,
            retention_days=resolved_retention,
            release_id=resolved_release,
            stderr=resolved_stderr,
            signature=signature,
        )
        runtime = _runtime
        if not _atexit_registered:
            atexit.register(_shutdown_at_exit)
            _atexit_registered = True
    if existing is not None:
        existing.close(timeout=2.0)
    log(
        "info",
        "server.logging_configured",
        capacity=resolved_capacity,
        levelFloor=LEVEL_ORDER.get(_normalize_level(resolved_level), 10),
        dbEnabled=bool(resolved_dsn and resolved_db_enabled),
        maxRows=resolved_max_rows,
        retentionDays=resolved_retention,
    )
    return runtime


def _shutdown_at_exit() -> None:
    try:
        shutdown_logging()
    except Exception:
        pass


def shutdown_logging(timeout: float = 5.0) -> None:
    """Flush and stop the process logger. Called on normal process shutdown."""
    global _runtime
    with _RUNTIME_LOCK:
        runtime = _runtime
        _runtime = None
    if runtime is not None:
        runtime.close(timeout=timeout)


def reset_logging_for_tests() -> None:
    """Drop the runtime between tests without leaving a writer thread behind."""
    shutdown_logging(timeout=1.0)


def log(level: str, event: str, /, **fields: Any) -> None:
    """Emit one structured record; never raises into the caller."""
    try:
        get_runtime().log(level, event, fields)
    except Exception:
        try:
            print(f"[logging] failed to emit {level} {normalize_event(event)}", file=sys.stderr)
        except Exception:
            pass
