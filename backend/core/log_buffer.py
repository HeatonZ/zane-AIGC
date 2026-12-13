"""Bounded in-process window, validated filters, and append-safe keyset cursors.

PostgreSQL is the authoritative store (see :mod:`backend.core.logging`); this
module holds the shared record/filter/cursor vocabulary plus a bounded ring used
for the live "pending" view and for memory-only test runtimes.
"""
from __future__ import annotations

import base64
from collections import deque
from dataclasses import dataclass, field
import hashlib
import json
import re
import threading
from typing import Any

LEVEL_ORDER: dict[str, int] = {"info": 10, "warn": 20, "error": 30}
LEVELS: tuple[str, ...] = ("info", "warn", "error")
MAX_CURSOR_LENGTH = 512
MAX_EVENT_LENGTH = 96
MAX_QUERY_LENGTH = 200
MAX_IDENTITY_LENGTH = 128
_EVENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$")
_EVENT_PREFIX_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$")
_RUN_ID_FIELDS = ("runId", "sourceRunId", "newRunId", "parentRunId")


class LogQueryError(ValueError):
    """Base class for rejected log queries (maps to HTTP 400)."""

    code = "INVALID_LOG_QUERY"


class LogCursorError(LogQueryError):
    """Cursor malformed, filtered differently, or issued by another store."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"invalid log cursor: {reason}")
        self.reason = reason


class LogCursorStale(LogQueryError):
    """The cursor anchor was purged; the caller must restart from the newest page."""

    code = "LOG_CURSOR_STALE"

    def __init__(self, retained_from_sequence: int, *, current_revision: str = "") -> None:
        super().__init__(f"log cursor expired; retained from sequence {retained_from_sequence}")
        self.retained_from_sequence = retained_from_sequence
        self.current_revision = current_revision


class LogQueryTimeout(LogQueryError):
    """The database did not answer within the read budget."""

    code = "LOG_QUERY_TIMEOUT"


@dataclass(frozen=True, slots=True)
class LogRecord:
    """One structured log entry, already redacted and size-bounded."""

    sequence: int
    time: str
    level: str
    event: str
    fields: dict[str, Any] = field(default_factory=dict)
    truncated: bool = False
    event_id: str = ""


@dataclass(frozen=True, slots=True)
class LogFilter:
    """Validated filter set; its fingerprint is bound into every cursor."""

    level: str | None = None
    event: str | None = None
    exclude_event: str | None = None
    q: str | None = None
    request_id: str | None = None
    run_id: str | None = None
    scene_id: str | None = None
    package_run_id: str | None = None
    release_id: str | None = None
    since: str | None = None
    until: str | None = None

    def normalized(self) -> dict[str, str]:
        return {
            "level": (self.level or "").strip().lower(),
            "event": (self.event or "").strip(),
            "excludeEvent": (self.exclude_event or "").strip(),
            "q": (self.q or "").strip(),
            "requestId": (self.request_id or "").strip(),
            "runId": (self.run_id or "").strip(),
            "sceneId": (self.scene_id or "").strip(),
            "packageRunId": (self.package_run_id or "").strip(),
            "releaseId": (self.release_id or "").strip(),
            "since": (self.since or "").strip(),
            "until": (self.until or "").strip(),
        }

    def fingerprint(self) -> str:
        canonical = json.dumps(self.normalized(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    def matches(self, record: LogRecord) -> bool:
        """Apply the same semantics the SQL predicate implements (memory mode parity)."""
        if self.level and LEVEL_ORDER.get(record.level, 0) < LEVEL_ORDER.get(self.level, 0):
            return False
        if self.event and not record.event.startswith(self.event):
            return False
        if self.exclude_event and record.event.startswith(self.exclude_event):
            return False
        if self.request_id and str(record.fields.get("requestId") or "") != self.request_id:
            return False
        if self.run_id and not any(str(record.fields.get(key) or "") == self.run_id for key in _RUN_ID_FIELDS):
            return False
        if self.scene_id and str(record.fields.get("sceneId") or "") != self.scene_id:
            return False
        if self.package_run_id and str(record.fields.get("packageRunId") or "") != self.package_run_id:
            return False
        if self.release_id and str(record.fields.get("releaseId") or "") != self.release_id:
            return False
        if self.since and record.time < self.since:
            return False
        if self.until and record.time > self.until:
            return False
        if self.q:
            needle = self.q.casefold()
            if needle not in record.event.casefold():
                haystack = json.dumps(record.fields, ensure_ascii=False, default=str, separators=(",", ":"))
                if needle not in haystack.casefold():
                    return False
        return True


@dataclass(frozen=True, slots=True)
class LogCursor:
    sequence: int
    fingerprint: str
    epoch: str


@dataclass(frozen=True, slots=True)
class LogQueryResult:
    entries: list[LogRecord]
    total: int
    has_more: bool
    next_cursor: str | None
    capacity: int
    size: int
    dropped: int
    purged: int
    retained_from_sequence: int
    levels_available: list[str]
    revision: str
    persisted: bool


def encode_cursor(sequence: int, fingerprint: str, epoch: str) -> str:
    """Encode a keyset anchor without padding so it is URL-safe."""
    payload = json.dumps(
        {"seq": int(sequence), "fp": fingerprint, "epoch": epoch},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> LogCursor:
    """Decode a cursor, raising :class:`LogCursorError` for malformed input."""
    if len(cursor) > MAX_CURSOR_LENGTH:
        raise LogCursorError("too long")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not an object")
        sequence = int(data["seq"])
        fingerprint = str(data["fp"])
        epoch = str(data["epoch"])
    except (ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
        raise LogCursorError("malformed") from exc
    if sequence < 0 or not re.fullmatch(r"[0-9a-f]{8,32}", fingerprint) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", epoch):
        raise LogCursorError("malformed")
    return LogCursor(sequence=sequence, fingerprint=fingerprint, epoch=epoch)


def validate_level(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    level = value.strip().lower()
    if level not in LEVEL_ORDER:
        raise LogQueryError("level must be one of info, warn, error")
    return level


def _validate_event(value: str | None, *, field_name: str) -> str | None:
    if value is None or not value.strip():
        return None
    event = value.strip()
    if not _EVENT_PREFIX_RE.fullmatch(event):
        raise LogQueryError(f"{field_name} must match {_EVENT_PREFIX_RE.pattern}")
    return event


def _validate_text(value: str | None, *, field_name: str, limit: int = MAX_IDENTITY_LENGTH) -> str | None:
    if value is None or not value.strip():
        return None
    text = value.strip()
    if len(text) > limit or any(ch in text for ch in "\r\n\0"):
        raise LogQueryError(f"{field_name} is invalid")
    return text


def _validate_time(value: str | None, *, field_name: str) -> str | None:
    if value is None or not value.strip():
        return None
    from datetime import datetime, timezone

    text = value.strip()
    if len(text) > 40:
        raise LogQueryError(f"{field_name} is invalid")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise LogQueryError(f"{field_name} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise LogQueryError(f"{field_name} must include a timezone")
    # Normalize to UTC with the same millisecond shape as LogRecord.time so the
    # memory-mode string comparison and the SQL timestamptz comparison agree.
    return parsed.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def build_filter(params: dict[str, str]) -> LogFilter:
    """Build and validate a filter from raw query parameters (unknown keys ignored)."""
    query = params.get("q")
    if query is not None and len(query) > MAX_QUERY_LENGTH:
        raise LogQueryError(f"q must be at most {MAX_QUERY_LENGTH} characters")
    since = _validate_time(params.get("since"), field_name="since")
    until = _validate_time(params.get("until"), field_name="until")
    if since is not None and until is not None and since > until:
        raise LogQueryError("since must be earlier than or equal to until")
    return LogFilter(
        level=validate_level(params.get("level")),
        event=_validate_event(params.get("event"), field_name="event"),
        exclude_event=_validate_event(params.get("excludeEvent"), field_name="excludeEvent"),
        q=query.strip() if query else None,
        request_id=_validate_text(params.get("requestId"), field_name="requestId"),
        run_id=_validate_text(params.get("runId"), field_name="runId"),
        scene_id=_validate_text(params.get("sceneId"), field_name="sceneId"),
        package_run_id=_validate_text(params.get("packageRunId"), field_name="packageRunId"),
        release_id=_validate_text(params.get("releaseId"), field_name="releaseId"),
        since=since,
        until=until,
    )


def _ordered_levels(levels: set[str]) -> list[str]:
    return [level for level in LEVELS if level in levels]


class LogBuffer:
    """Thread-safe bounded ring with sequence-based pagination."""

    def __init__(self, capacity: int = 2000, *, epoch: str = "") -> None:
        if capacity < 1:
            raise ValueError("capacity must be positive")
        self._items: deque[LogRecord] = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self._sequence = 0
        self._dropped = 0
        self.capacity = capacity
        self.epoch = epoch or hashlib.sha256(str(id(self)).encode()).hexdigest()[:12]

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._items)

    @property
    def dropped(self) -> int:
        with self._lock:
            return self._dropped

    @property
    def retained_from_sequence(self) -> int:
        with self._lock:
            return self._items[0].sequence if self._items else 0

    def append(self, *, time: str, level: str, event: str, fields: dict[str, Any], truncated: bool = False, event_id: str = "") -> LogRecord:
        """Assign the next sequence and append atomically; returns the stored record."""
        with self._lock:
            if self._items.maxlen is not None and len(self._items) == self._items.maxlen:
                self._dropped += 1
            self._sequence += 1
            record = LogRecord(
                sequence=self._sequence,
                time=time,
                level=level,
                event=event,
                fields=fields,
                truncated=truncated,
                event_id=event_id,
            )
            self._items.append(record)
            return record

    def query(self, filter_spec: LogFilter, *, limit: int, cursor: str | None = None) -> LogQueryResult:
        """Return newest-first entries for one filter, with append-safe pagination."""
        decoded: LogCursor | None = None
        if cursor:
            decoded = decode_cursor(cursor)
            if decoded.fingerprint != filter_spec.fingerprint():
                raise LogCursorError("filter")
            if decoded.epoch != self.epoch:
                raise LogCursorError("epoch")
        with self._lock:
            snapshot = list(self._items)
            dropped = self._dropped
        retained = snapshot[0].sequence if snapshot else 0
        if decoded is not None and decoded.sequence < retained:
            raise LogCursorStale(retained, current_revision=self.epoch)
        matching = [record for record in reversed(snapshot) if filter_spec.matches(record)]
        total = len(matching)
        if decoded is not None:
            matching = [record for record in matching if record.sequence < decoded.sequence]
        page = matching[:limit]
        has_more = len(matching) > limit
        next_cursor = (
            encode_cursor(page[-1].sequence, filter_spec.fingerprint(), self.epoch) if has_more and page else None
        )
        return LogQueryResult(
            entries=page,
            total=total,
            has_more=has_more,
            next_cursor=next_cursor,
            capacity=self.capacity,
            size=len(snapshot),
            dropped=dropped,
            purged=max(0, self._sequence - len(snapshot)),
            retained_from_sequence=retained,
            levels_available=_ordered_levels({record.level for record in snapshot}),
            revision=self.epoch,
            persisted=False,
        )
