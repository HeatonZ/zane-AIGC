"""Opt-in write repository for ONE private pilot document. No route, credentials, or default writer."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
from typing import TYPE_CHECKING

from .route import ApiError, DOCUMENT_KEY, string_length

if TYPE_CHECKING:
    from psycopg import Connection, Cursor


@dataclass(frozen=True, slots=True)
class ValidatedSettings:
    """Full normalized output of the host's trusted validation, never an HTTP body."""
    revision: int
    enabled: bool
    python_path: str
    runner_path: str
    model_path: str
    device: str
    timeout_seconds: int


@dataclass(frozen=True, slots=True)
class TrustedWrite:
    """Callbacks are bound to the original request. Host-raised ApiError messages must be safe to return."""
    authorize_current: Callable[[], bool]
    validated_settings: Callable[[], ValidatedSettings]
    # Old isolated repository callers may re-run their existing gate. Private HTTP always supplies this pin.
    authorize_in_tx: Callable[[Cursor], bool] | None = None


_KEY = "project_directory = %s AND collection = %s AND id = %s"
_TABLE = "zane_pilot.production_documents"
_LOCK = tuple(int.from_bytes(s, "big") for s in (b"ZANE", b"QWEN"))
_MAX_REVISION = 2**53 - 1
# Characters trimmed by JS String.trim in the existing trusted input schema.
_TRIM = "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"


def _allow(request, cursor=None):
    try:
        granted = False
        if isinstance(request, TrustedWrite):
            if cursor is not None and request.authorize_in_tx is not None:
                granted = callable(request.authorize_in_tx) and request.authorize_in_tx(cursor) is True
            else:
                granted = callable(request.authorize_current) and request.authorize_current() is True
    except ApiError:
        raise
    except Exception:
        raise ApiError(503, "QWEN_TTS_AUTH_UNAVAILABLE", "无法核验当前管理员权限") from None
    if not granted:
        raise ApiError(403, "ADMIN_REQUIRED", "需要管理员权限")


def _prepare(request):
    if not callable(request.validated_settings):
        raise ApiError(400, "QWEN_TTS_INVALID_CONFIG", "Qwen3-TTS 配置无效")
    try:
        value = request.validated_settings()
    except ApiError:
        raise
    except Exception:
        raise RuntimeError("Qwen settings validation unavailable") from None
    return checked_settings(value)


def checked_settings(value) -> ValidatedSettings:
    """Check a normalized full DTO without invoking an authority callback or opening a database."""
    invalid = ApiError(400, "QWEN_TTS_INVALID_CONFIG", "Qwen3-TTS 配置无效")
    if not isinstance(value, ValidatedSettings):
        raise invalid
    def path_ok(path):
        return (string_length(path, 1, 1024) and path.strip(_TRIM) == path and (
            (path.startswith("/") and not path.startswith("//")) or
            (len(path) >= 3 and path[0].isascii() and path[0].isalpha() and path[1] == ":" and path[2] in "/\\"))
            and not any(ord(c) < 32 or ord(c) == 127 for c in path))
    if (type(value.revision) is not int or not 0 <= value.revision <= _MAX_REVISION
            or type(value.enabled) is not bool or not all(path_ok(p) for p in (value.python_path, value.runner_path, value.model_path))
            or not string_length(value.device, 1, 64) or value.device.strip(_TRIM) != value.device or type(value.timeout_seconds) is not int
            or not 1 <= value.timeout_seconds <= 3600):
        raise invalid
    # PostgreSQL JSONB can't represent NUL or unpaired surrogates. Reject before connecting,
    # rather than misreporting this input as a database write with an uncertain outcome.
    for text in (value.python_path, value.runner_path, value.model_path, value.device):
        if "\0" in text:
            raise invalid
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise invalid from None
    return value


def _conflict():
    return ApiError(409, "RESOURCE_REVISION_CONFLICT", "Qwen3-TTS 配置已变化，请重新读取同一配置后核对")


def make_writer(connect: Callable[[], Connection]):
    """Use a fresh, exclusive, default tuple/JSONB connection. No automatic retries.

    The advisory lock serializes even first creation (absence has no row to lock).
    A real tuple is also locked before reauthorizing a queued writer. The UPDATE
    has its own CAS predicate; unexpected concurrent creation never overwrites a row.
    """
    def save(request: TrustedWrite | None) -> dict:
        _allow(request)
        value = _prepare(request)
        revision = value.revision
        stored = {"id": DOCUMENT_KEY[2], "revision": revision + 1, "enabled": value.enabled,
                  "pythonPath": value.python_path, "runnerPath": value.runner_path, "modelPath": value.model_path,
                  "device": value.device, "timeoutSeconds": value.timeout_seconds}
        payload = json.dumps(stored, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
        try:
            conn = connect()
            try:
                if conn.info.transaction_status.name != "IDLE":
                    raise RuntimeError("writer requires a fresh, idle connection")
                with conn.transaction(), conn.cursor() as cur:
                    cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                    cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", _LOCK)
                    cur.execute(f"SELECT 1 FROM {_TABLE} WHERE {_KEY} FOR UPDATE", DOCUMENT_KEY)
                    exists = cur.fetchone() is not None
                    _allow(request, cur)  # after both waits, before any revision decision or write
                    if exists:
                        # Legacy partial objects may omit revision. Never treat an unreadable scalar/array as empty.
                        match = ("jsonb_typeof(snapshot_json) = 'object' AND "
                                 "COALESCE(NULLIF(snapshot_json -> 'revision','null'::jsonb),'0'::jsonb) = to_jsonb(%s::bigint)")
                        if revision == _MAX_REVISION:
                            cur.execute(f"SELECT 1 FROM {_TABLE} WHERE {_KEY} AND {match}", (*DOCUMENT_KEY, revision))
                            if cur.fetchone() is None:
                                raise _conflict()
                            # A revision beyond the read contract is never committed.
                            raise OverflowError("revision cannot safely advance")
                        cur.execute(f"UPDATE {_TABLE} SET snapshot_json = %s::jsonb WHERE {_KEY} AND {match} RETURNING snapshot_json",
                                    (payload, *DOCUMENT_KEY, revision))
                    elif revision == 0:
                        cur.execute(f"INSERT INTO {_TABLE} (project_directory, collection, id, snapshot_json) "
                                    "VALUES (%s, %s, %s, %s::jsonb) ON CONFLICT (project_directory, collection, id) "
                                    "DO NOTHING RETURNING snapshot_json", (*DOCUMENT_KEY, payload))
                    else:
                        raise _conflict()
                    row = cur.fetchone()
                    if row is None:
                        raise _conflict()
                    if row != (stored,):
                        raise RuntimeError("unexpected stored snapshot")
                    return row[0]  # context exits/commits before the result is delivered
            finally:
                conn.close()
        except ApiError:
            raise
        except Exception:
            # Commit acknowledgement can be lost. Do not guess the outcome or retry a write.
            raise RuntimeError("Qwen settings write not confirmed; read current settings before retrying") from None

    return save
