"""One-shot read-only SQLite -> PostgreSQL 19 offline migration and full reconciliation verifier."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any
from urllib.parse import quote
from uuid import UUID

from backend.core.db import Database
from backend.core.security import canonical_sha256, normalize_legacy_password_hash
from backend.domains.credits.units import to_units
from backend.domains.scenes.service import _normalize_draft_doc
from backend.migrations.runner import apply_migrations

SYSTEM_PROJECT = "@zane-system"

RETIRED_CAPABILITY_IDS: frozenset[str] = frozenset(
    {
        "core.manual",
        "core.condition",
        "comfyui.h3_long_video",
        "comfyui.commerce_pack",
        "comfyui.long_text_video",
        "media.video_concat",
        "data.select",
        "data.zip",
        "media.image_layout",
        "media.select_references",
        "text.template",
    }
)

_REDEEM_STATUS_MAP: dict[str, str] = {
    "unused": "active",
    "active": "active",
    "redeemed": "redeemed",
    "void": "voided",
    "voided": "voided",
}

_CREDIT_ENTRY_KIND_MAP: dict[str, str] = {
    "cdk_redeem": "redeem",
    "redeem": "redeem",
    "cdk_refund": "reclaim",
    "reclaim": "reclaim",
    "admin_grant": "adjust",
    "admin_adjust": "adjust",
    "adjust": "adjust",
    "signup_grant": "signup_grant",
    "run_reserve": "reserve",
    "reserve": "reserve",
    "run_settle": "settle",
    "settle": "settle",
}

_TARGET_EMPTY_CHECK_TABLES: tuple[str, ...] = (
    "users",
    "credentials",
    "audit_logs",
    "credit_accounts",
    "credit_entries",
    "redeem_batches",
    "redeem_codes",
    "scenes",
    "scene_versions",
    "option_presets",
    "user_drafts",
    "task_drafts",
    "runs",
    "assets",
    "clip_selections",
    "run_critiques",
    "system_feedback",
    "code_package_configs",
    "code_package_runs",
    "code_package_kv",
    "legacy_package_archive",
    "system_settings",
)


class MigrationPreflightError(RuntimeError):
    """Raised when preflight safety checks forbid migration."""


class _DryRunRollback(Exception):
    """Internal sentinel used to roll back dry-run transactions cleanly."""


def open_sqlite_readonly(path: Path) -> sqlite3.Connection:
    """Open a legacy SQLite database strictly read-only without mutating WAL or data."""
    resolved = path.resolve()
    if not resolved.is_file():
        raise MigrationPreflightError(f"SQLITE_NOT_FOUND: {resolved}")
    encoded = quote(resolved.as_posix(), safe="/:")
    conn = sqlite3.connect(f"file:{encoded}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    if not _table_exists(conn, table):
        return set()
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _loads(raw: Any, default: Any = None) -> Any:
    if raw is None:
        return deepcopy(default)
    if isinstance(raw, (dict, list)):
        return raw
    return json.loads(str(raw))


def _ts(raw: Any, fallback: str = "1970-01-01T00:00:00Z") -> str:
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return fallback


def _uuid_str(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return str(UUID(raw.strip()))
    except ValueError:
        return None


def _is_retired_run(snapshot: dict[str, Any], submission: dict[str, Any] | None) -> bool:
    for container in (snapshot, submission or {}):
        wf = container.get("workflow") if isinstance(container.get("workflow"), dict) else {}
        steps = wf.get("steps") if isinstance(wf.get("steps"), list) else []
        for step in steps:
            if not isinstance(step, dict):
                continue
            cap_id = step.get("capabilityId") or step.get("capability")
            if isinstance(cap_id, str) and cap_id in RETIRED_CAPABILITY_IDS:
                return True
            comfy = step.get("comfyui") if isinstance(step.get("comfyui"), dict) else None
            if comfy and comfy.get("adapter") in {"commerce_pack", "long_text_video", "h3_long_video", "video_concat"}:
                return True
    return False


def _load_docs(conn: sqlite3.Connection, collection: str) -> list[sqlite3.Row]:
    if not _table_exists(conn, "production_documents"):
        return []
    return list(
        conn.execute(
            "SELECT project_directory, id, revision, snapshot_json, updated_at "
            "FROM production_documents WHERE collection = ? ORDER BY project_directory ASC, id ASC",
            (collection,),
        ).fetchall()
    )


def _read_connections_json(connections_json: Path | None) -> dict[str, Any] | None:
    if connections_json is None or not connections_json.is_file():
        return None
    data = json.loads(connections_json.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise MigrationPreflightError(f"INVALID_CONNECTIONS_JSON: {connections_json}")
    return data


def _extract_source_dataset(
    conn: sqlite3.Connection,
    *,
    connections_json: Path | None = None,
) -> dict[str, Any]:
    users: list[dict[str, Any]] = []
    valid_user_ids: set[str] = set()
    for row in _load_docs(conn, "users"):
        doc = _loads(row["snapshot_json"], {})
        uid = str(doc.get("id") or row["id"])
        valid_user_ids.add(uid)
        users.append(
            {
                "id": uid,
                "username": str(doc.get("username") or "").strip().lower(),
                "display_name": str(doc.get("displayName") or doc.get("username") or uid).strip()[:100] or uid,
                "role": "admin" if doc.get("role") == "admin" else "user",
                "enabled": bool(doc.get("enabled", True)),
                "password_hash": normalize_legacy_password_hash(str(doc.get("passwordHash") or "")),
                "auth_version": max(1, int(doc.get("authVersion") or 1)),
                "revision": max(1, int(doc.get("revision") or row["revision"] or 1)),
                "scene_ids": [str(x) for x in (doc.get("sceneIds") or [])],
                "package_ids": [str(x) for x in (doc.get("packageIds") or [])],
                "created_at": _ts(doc.get("createdAt") or row["updated_at"]),
                "updated_at": _ts(doc.get("updatedAt") or row["updated_at"]),
            }
        )

    credentials: list[dict[str, Any]] = []
    audit_logs: list[dict[str, Any]] = []
    orphan_credentials = 0
    for row in _load_docs(conn, "credentials"):
        doc_id = str(row["id"])
        doc = _loads(row["snapshot_json"], {})
        if doc_id == "audit-log" and isinstance(doc.get("entries"), list):
            for entry in doc["entries"]:
                if not isinstance(entry, dict):
                    continue
                actor = entry.get("actorUserId") if entry.get("actorUserId") is not None else entry.get("actor")
                target_id = str(entry.get("targetId") if entry.get("targetId") is not None else (entry.get("target") or ""))
                if isinstance(entry.get("details"), dict):
                    details = entry["details"]
                else:
                    details = {
                        k: v
                        for k, v in entry.items()
                        if k not in {"at", "createdAt", "action", "actor", "actorUserId", "target", "targetType", "targetId"}
                    }
                audit_logs.append(
                    {
                        "actor_user_id": str(actor) if actor is not None else None,
                        "action": str(entry.get("action") or "legacy.audit")[:128],
                        "target_type": str(entry.get("targetType") or ""),
                        "target_id": target_id,
                        "details": details,
                        "created_at": _ts(entry.get("createdAt") or entry.get("at") or row["updated_at"]),
                    }
                )
            continue
        uid = str(doc.get("userId") or "")
        hash_hex = str(doc.get("hash") or "")
        if uid not in valid_user_ids or len(hash_hex) != 64:
            orphan_credentials += 1
            continue
        kind = "session" if doc.get("kind") == "session" else "api"
        revoked = bool(doc.get("revoked", False))
        credentials.append(
            {
                "id": str(doc.get("id") or doc_id),
                "user_id": uid,
                "kind": kind,
                "token_hash": bytes.fromhex(hash_hex),
                "auth_version": max(1, int(doc.get("authVersion") or 1)),
                "label": str(doc.get("name") or ""),
                "created_at": _ts(doc.get("createdAt") or row["updated_at"]),
                "expires_at": _ts(doc.get("expiresAt"), "2099-01-01T00:00:00Z"),
                "revoked_at": _ts(row["updated_at"]) if revoked else None,
            }
        )

    credit_accounts: list[dict[str, Any]] = []
    if _table_exists(conn, "credit_accounts"):
        for r in conn.execute(
            "SELECT user_id, balance, revision, updated_at FROM credit_accounts ORDER BY user_id ASC"
        ).fetchall():
            uid = str(r["user_id"])
            if uid not in valid_user_ids:
                raise MigrationPreflightError(f"ORPHAN_CREDIT_USER: credit_accounts references missing user {uid}")
            credit_accounts.append(
                {
                    "user_id": uid,
                    "balance": int(r["balance"]),
                    "revision": max(1, int(r["revision"])),
                    "updated_at": _ts(r["updated_at"]),
                }
            )

    credit_entries: list[dict[str, Any]] = []
    if _table_exists(conn, "credit_entries"):
        for r in conn.execute(
            "SELECT entry_id, user_id, delta, balance_after, kind, ref_type, ref_id, "
            "idempotency_key, actor_user_id, note, created_at "
            "FROM credit_entries ORDER BY created_at ASC, entry_id ASC"
        ).fetchall():
            uid = str(r["user_id"])
            if uid not in valid_user_ids:
                raise MigrationPreflightError(f"ORPHAN_CREDIT_USER: credit_entries references missing user {uid}")
            raw_kind = str(r["kind"]).strip()
            mapped_kind = _CREDIT_ENTRY_KIND_MAP.get(raw_kind)
            if mapped_kind is None:
                raise MigrationPreflightError(f"UNKNOWN_CREDIT_ENTRY_KIND: {r['entry_id']} -> {raw_kind}")
            credit_entries.append(
                {
                    "entry_id": str(r["entry_id"]),
                    "user_id": uid,
                    "delta": int(r["delta"]),
                    "balance_after": int(r["balance_after"]),
                    "kind": mapped_kind,
                    "ref_type": str(r["ref_type"] or ""),
                    "ref_id": str(r["ref_id"] or ""),
                    "idempotency_key": str(r["idempotency_key"]),
                    "actor_user_id": str(r["actor_user_id"]) if r["actor_user_id"] else None,
                    "note": str(r["note"] or ""),
                    "created_at": _ts(r["created_at"]),
                }
            )
    valid_entry_ids = {e["entry_id"] for e in credit_entries}

    redeem_batches: list[dict[str, Any]] = []
    if _table_exists(conn, "redeem_batches"):
        b_cols = _table_columns(conn, "redeem_batches")
        pkg_expr = "package_id" if "package_id" in b_cols else "NULL AS package_id"
        for r in conn.execute(
            f"SELECT batch_id, name, face_value, code_count, expires_at, created_by, created_at, {pkg_expr} "
            "FROM redeem_batches ORDER BY created_at ASC, batch_id ASC"
        ).fetchall():
            c_by = str(r["created_by"]) if r["created_by"] in valid_user_ids else None
            redeem_batches.append(
                {
                    "batch_id": str(r["batch_id"]),
                    "name": str(r["name"]),
                    "face_value": int(r["face_value"]),
                    "code_count": int(r["code_count"]),
                    "package_id": str(r["package_id"]) if r["package_id"] else None,
                    "expires_at": _ts(r["expires_at"]) if r["expires_at"] else None,
                    "created_by": c_by,
                    "created_at": _ts(r["created_at"]),
                }
            )

    redeem_codes: list[dict[str, Any]] = []
    if _table_exists(conn, "redeem_codes"):
        c_cols = _table_columns(conn, "redeem_codes")
        opt = {
            name: (name if name in c_cols else f"NULL AS {name}")
            for name in ("code_plain", "voided_by", "voided_at", "refund_entry_id", "reclaimed_face_value")
        }
        sql = (
            "SELECT code_id, batch_id, code_hash, code_hint, status, redeemed_by, redeemed_at, "
            f"{opt['code_plain']}, {opt['voided_by']}, {opt['voided_at']}, "
            f"{opt['refund_entry_id']}, {opt['reclaimed_face_value']}, face_value "
            "FROM redeem_codes ORDER BY code_id ASC"
        )
        for r in conn.execute(sql).fetchall():
            raw_status = str(r["status"]).strip().lower()
            mapped_status = _REDEEM_STATUS_MAP.get(raw_status)
            if mapped_status is None:
                raise MigrationPreflightError(f"UNKNOWN_REDEEM_STATUS: {r['code_id']} -> {raw_status}")
            code_plain = str(r["code_plain"]) if r["code_plain"] else f"UNRECOVERABLE:{r['code_hint']}"
            redeemed_by = str(r["redeemed_by"]) if r["redeemed_by"] in valid_user_ids else None
            voided_by = str(r["voided_by"]) if r["voided_by"] in valid_user_ids else None
            refund_entry_id = str(r["refund_entry_id"]) if r["refund_entry_id"] in valid_entry_ids else None
            redeem_codes.append(
                {
                    "code_id": str(r["code_id"]),
                    "batch_id": str(r["batch_id"]),
                    "code_hash": str(r["code_hash"]),
                    "code_plain": code_plain,
                    "status": mapped_status,
                    "face_value": int(r["face_value"]),
                    "redeemed_by": redeemed_by,
                    "redeemed_at": _ts(r["redeemed_at"]) if r["redeemed_at"] else None,
                    "voided_by": voided_by,
                    "voided_at": _ts(r["voided_at"]) if r["voided_at"] else None,
                    "refund_entry_id": refund_entry_id,
                    "reclaimed_face_value": max(0, int(r["reclaimed_face_value"] or 0)),
                }
            )

    scenes: list[dict[str, Any]] = []
    scene_versions: list[dict[str, Any]] = []
    option_presets: list[dict[str, Any]] = []
    task_drafts: list[dict[str, Any]] = []
    workspace_present = False
    if _table_exists(conn, "workspace"):
        ws_row = conn.execute("SELECT revision, snapshot_json, updated_at FROM workspace WHERE id = 1").fetchone()
        if ws_row is not None:
            workspace_present = True
            ws_updated = _ts(ws_row["updated_at"])
            ws_snap = _loads(ws_row["snapshot_json"], {})
            workflows_map = ws_snap.get("workflows") if isinstance(ws_snap.get("workflows"), dict) else {}
            versions_map = ws_snap.get("sceneVersions") if isinstance(ws_snap.get("sceneVersions"), dict) else {}
            seen_scene_ids: set[str] = set()
            for idx, sc in enumerate(ws_snap.get("scenes") or []):
                if not isinstance(sc, dict) or not sc.get("id"):
                    continue
                sid = str(sc["id"])
                seen_scene_ids.add(sid)
                wf_raw = workflows_map.get(sid) if isinstance(workflows_map.get(sid), dict) else None
                draft_doc = _normalize_draft_doc(sid, sc, wf_raw)
                scenes.append(
                    {
                        "scene_id": sid,
                        "name": str(sc.get("title") or sc.get("name") or sid),
                        "sort_order": idx,
                        "revision": max(1, int(ws_row["revision"] or 1)),
                        "content_hash": canonical_sha256(draft_doc),
                        "draft": draft_doc,
                        "updated_at": ws_updated,
                    }
                )
            for sid, ver_entry in versions_map.items():
                if sid not in seen_scene_ids:
                    continue
                if isinstance(ver_entry, dict) and isinstance(ver_entry.get("versions"), list):
                    ver_items = sorted(
                        ver_entry["versions"],
                        key=lambda v: str(v.get("publishedAt") or "") if isinstance(v, dict) else "",
                    )
                elif isinstance(ver_entry, list):
                    ver_items = ver_entry
                else:
                    ver_items = [ver_entry]
                used_ver_nums: set[int] = set()
                for idx_v, ver in enumerate(ver_items, start=1):
                    if not isinstance(ver, dict):
                        continue
                    raw_ver = ver.get("version")
                    ver_num = int(raw_ver) if str(raw_ver or "").isdigit() and int(raw_ver) > 0 else idx_v
                    while ver_num in used_ver_nums:
                        ver_num += 1
                    used_ver_nums.add(ver_num)
                    pub_id = str(ver.get("id") or ver.get("versionId") or f"{sid}:v{ver_num}")
                    raw_presets = ver.get("optionPresets")
                    if isinstance(raw_presets, list):
                        norm_presets: list[Any] = raw_presets
                    elif isinstance(raw_presets, dict):
                        norm_presets = list(raw_presets.values())
                    else:
                        norm_presets = []
                    snap_doc = {
                        "scene": ver.get("scene") if isinstance(ver.get("scene"), dict) else {},
                        "workflow": ver.get("workflow") if isinstance(ver.get("workflow"), dict) else {},
                        "optionPresets": norm_presets,
                    }
                    c_hash = str(ver.get("contentHash") or canonical_sha256(snap_doc))
                    if len(c_hash) != 64:
                        c_hash = canonical_sha256(snap_doc)
                    scene_versions.append(
                        {
                            "scene_id": sid,
                            "version": ver_num,
                            "publication_id": pub_id,
                            "content_hash": c_hash,
                            "snapshot": snap_doc,
                            "published_by": None,
                            "published_at": _ts(ver.get("publishedAt") or ws_updated),
                        }
                    )
            for preset in ws_snap.get("optionPresets") or []:
                if not isinstance(preset, dict) or not preset.get("id"):
                    continue
                pid = str(preset["id"])
                option_presets.append(
                    {
                        "preset_id": pid,
                        "name": str(preset.get("name") or pid),
                        "revision": 1,
                        "content_hash": canonical_sha256(preset),
                        "payload": preset,
                        "updated_at": _ts(preset.get("updatedAt") or ws_updated),
                    }
                )
            for td in ws_snap.get("drafts") or []:
                if not isinstance(td, dict) or not td.get("id"):
                    continue
                did = str(td["id"])
                task_drafts.append(
                    {
                        "draft_id": did,
                        "revision": max(1, int(td.get("revision") or 1)),
                        "payload": td,
                        "updated_at": _ts(td.get("updatedAt") or ws_updated),
                    }
                )

    user_drafts: list[dict[str, Any]] = []
    for row in _load_docs(conn, "user-drafts"):
        doc = _loads(row["snapshot_json"], {})
        uid = str(doc.get("userId") or "")
        if uid not in valid_user_ids:
            continue
        user_drafts.append(
            {
                "owner_user_id": uid,
                "draft_id": str(doc.get("id") or row["id"]),
                "scene_id": str(doc.get("sceneId") or ""),
                "revision": max(1, int(doc.get("revision") or row["revision"] or 1)),
                "payload": doc,
                "updated_at": _ts(doc.get("updatedAt") or row["updated_at"]),
            }
        )

    runs: list[dict[str, Any]] = []
    run_steps: list[dict[str, Any]] = []
    run_events: list[dict[str, Any]] = []
    legacy_run_archives: dict[str, dict[str, Any]] = {}
    archived_run_ids: set[str] = set()
    active_inflight_runs: list[dict[str, Any]] = []
    unsettled_source_runs: list[dict[str, Any]] = []

    raw_steps_by_run: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    if _table_exists(conn, "run_steps"):
        for r in conn.execute(
            "SELECT project_directory, run_id, step_id, step_index, status, snapshot_json "
            "FROM run_steps ORDER BY run_id ASC, step_index ASC"
        ).fetchall():
            raw_steps_by_run[(str(r["project_directory"]), str(r["run_id"]))].append(
                {
                    "step_id": str(r["step_id"]),
                    "step_index": int(r["step_index"]),
                    "status": str(r["status"]),
                    "snapshot": _loads(r["snapshot_json"], {}),
                }
            )

    raw_events_by_run: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    if _table_exists(conn, "run_events"):
        for r in conn.execute(
            "SELECT project_directory, run_id, sequence, type, created_at, payload_json "
            "FROM run_events ORDER BY run_id ASC, sequence ASC"
        ).fetchall():
            raw_events_by_run[(str(r["project_directory"]), str(r["run_id"]))].append(
                {
                    "sequence": int(r["sequence"]),
                    "event_type": str(r["type"]),
                    "created_at": _ts(r["created_at"]),
                    "payload": _loads(r["payload_json"], {}),
                }
            )

    if _table_exists(conn, "runs"):
        for r in conn.execute(
            "SELECT project_directory, run_id, status, scene_id, created_at, snapshot_json, submission_json, updated_at "
            "FROM runs ORDER BY created_at ASC, run_id ASC"
        ).fetchall():
            proj = str(r["project_directory"])
            raw_run_id = str(r["run_id"])
            status = str(r["status"])
            snap = _loads(r["snapshot_json"], {})
            sub = _loads(r["submission_json"], None)
            sub_obj = sub if isinstance(sub, dict) else {"workflow": snap.get("workflow", {}), "inputValues": snap.get("inputValues", {})}
            owner_id = str(snap["ownerUserId"]) if isinstance(snap.get("ownerUserId"), str) and snap["ownerUserId"] in valid_user_ids else None
            pending_review = snap.get("pendingReview") if isinstance(snap.get("pendingReview"), dict) else {}
            review_id = str(pending_review["id"]) if pending_review.get("id") else None
            if status in ("running", "cancelling"):
                active_inflight_runs.append({"runId": raw_run_id, "status": status})
            if status in ("queued", "running", "cancelling", "waiting"):
                unsettled_source_runs.append(
                    {"runId": raw_run_id, "sourceStatus": status, "reviewId": review_id}
                )
            uuid_id = _uuid_str(raw_run_id)
            retired = _is_retired_run(snap, sub if isinstance(sub, dict) else None)
            steps = raw_steps_by_run[(proj, raw_run_id)]
            events = raw_events_by_run[(proj, raw_run_id)]

            if retired or uuid_id is None:
                archived_run_ids.add(raw_run_id)
                archive_snap = {
                    "runId": raw_run_id,
                    "projectKey": proj,
                    "sceneId": str(r["scene_id"]),
                    "status": "stale" if status in ("running", "cancelling") else status,
                    "snapshot": snap,
                    "submission": sub,
                    "steps": steps,
                    "events": events,
                }
                legacy_run_archives[raw_run_id] = {
                    "kind": "legacy_run",
                    "archive_id": raw_run_id,
                    "owner_user_id": owner_id,
                    "created_at": _ts(r["created_at"]),
                    "snapshot": archive_snap,
                }
                continue

            target_status = "stale" if status in ("running", "cancelling") else status
            pkg_run_id = str(snap["packageRunId"]) if isinstance(snap.get("packageRunId"), str) else None
            resumed_from = _uuid_str(snap.get("resumedFromRunId"))
            rerun_from = _uuid_str(snap.get("rerunFromRunId"))
            raw_sv = snap.get("sceneVersion")
            scene_ver = int(raw_sv) if isinstance(raw_sv, int) and raw_sv > 0 else None
            outputs_val = snap.get("outputs")
            output_count = len(outputs_val) if isinstance(outputs_val, (list, dict)) else 0
            credit_obj = snap.get("credit") if isinstance(snap.get("credit"), dict) else {}
            plan_obj = credit_obj.get("plan") if isinstance(credit_obj.get("plan"), dict) else {}
            settle_obj = credit_obj.get("settlement") if isinstance(credit_obj.get("settlement"), dict) else {}
            if snap.get("maxReservedCreditsUnits") is not None or snap.get("reservedCreditsUnits") is not None:
                reserved = max(0, int(snap.get("maxReservedCreditsUnits") or snap.get("reservedCreditsUnits") or 0))
            elif isinstance(plan_obj.get("total"), (int, float)):
                reserved = max(0, to_units(float(plan_obj["total"])))
            else:
                reserved = 0
            if snap.get("settledCreditsUnits") is not None:
                settled = max(0, int(snap.get("settledCreditsUnits") or 0))
            elif isinstance(settle_obj.get("charged"), (int, float)):
                settled = max(0, to_units(float(settle_obj["charged"])))
            else:
                settled = 0
            rev = max(1, int(snap.get("revision") or 1))
            runs.append(
                {
                    "run_id": uuid_id,
                    "project_key": "default" if not proj else proj,
                    "scene_id": str(r["scene_id"]),
                    "scene_version": scene_ver,
                    "owner_user_id": owner_id,
                    "package_run_id": pkg_run_id,
                    "resumed_from_run_id": resumed_from,
                    "rerun_from_run_id": rerun_from,
                    "status": target_status,
                    "review_id": review_id if target_status == "waiting" else None,
                    "step_count": len(steps),
                    "output_count": output_count,
                    "max_reserved_credits": reserved,
                    "settled_credits": settled,
                    "revision": rev,
                    "submission": sub_obj,
                    "snapshot": snap,
                    "created_at": _ts(r["created_at"]),
                    "updated_at": _ts(r["updated_at"]),
                }
            )
            for st in steps:
                run_steps.append(
                    {
                        "run_id": uuid_id,
                        "step_id": st["step_id"],
                        "step_index": st["step_index"],
                        "status": st["status"],
                        "snapshot": st["snapshot"],
                        "updated_at": _ts(r["updated_at"]),
                    }
                )
            for ev in events:
                run_events.append(
                    {
                        "run_id": uuid_id,
                        "sequence": ev["sequence"],
                        "event_type": ev["event_type"],
                        "payload": ev["payload"],
                        "created_at": ev["created_at"],
                    }
                )

    pending_finalizations: list[dict[str, Any]] = []
    for row in _load_docs(conn, "pendingSceneCreditFinalizations"):
        doc = _loads(row["snapshot_json"], {})
        pending_finalizations.append(
            {
                "id": str(doc.get("runId") or row["id"]),
                "project": str(row["project_directory"]),
                "doc": doc,
                "updated_at": _ts(row["updated_at"]),
            }
        )

    assets: list[dict[str, Any]] = []
    for row in _load_docs(conn, "assets"):
        doc = _loads(row["snapshot_json"], {})
        uid = str(doc["ownerUserId"]) if isinstance(doc.get("ownerUserId"), str) and doc["ownerUserId"] in valid_user_ids else None
        kind_val = str(doc.get("kind") or "other")
        if kind_val not in ("image", "video", "audio", "other"):
            kind_val = "other"
        aid = str(doc.get("id") or row["id"])
        assets.append(
            {
                "asset_id": aid,
                "project": str(doc.get("project") or row["project_directory"] or "default"),
                "owner_user_id": uid,
                "kind": kind_val,
                "archived": bool(doc.get("archivedAt")),
                "blob_relpath": str(doc.get("blobRelpath") or f"assets/{aid}"),
                "metadata": doc,
                "revision": max(1, int(doc.get("revision") or row["revision"] or 1)),
                "created_at": _ts(doc.get("createdAt") or row["updated_at"]),
                "updated_at": _ts(doc.get("updatedAt") or row["updated_at"]),
            }
        )

    clip_selections: list[dict[str, Any]] = []
    for row in _load_docs(conn, "clip-selections"):
        doc = _loads(row["snapshot_json"], {})
        uid = str(doc["ownerUserId"]) if isinstance(doc.get("ownerUserId"), str) and doc["ownerUserId"] in valid_user_ids else None
        clip_selections.append(
            {
                "selection_id": str(doc.get("id") or row["id"]),
                "owner_user_id": uid,
                "revision": max(1, int(doc.get("revision") or row["revision"] or 1)),
                "payload": doc,
                "updated_at": _ts(doc.get("updatedAt") or row["updated_at"]),
            }
        )

    run_critiques: list[dict[str, Any]] = []
    archived_critiques_count = 0
    valid_pg_run_ids = {r["run_id"] for r in runs}
    for row in _load_docs(conn, "run-critiques"):
        doc = _loads(row["snapshot_json"], {})
        raw_target_run = str(doc.get("runId") or "")
        target_uuid = _uuid_str(raw_target_run)
        if target_uuid and target_uuid in valid_pg_run_ids:
            uid = str(doc["authorUserId"]) if isinstance(doc.get("authorUserId"), str) and doc["authorUserId"] in valid_user_ids else None
            run_critiques.append(
                {
                    "critique_id": str(doc.get("id") or row["id"]),
                    "run_id": target_uuid,
                    "author_user_id": uid,
                    "revision": max(1, int(doc.get("revision") or row["revision"] or 1)),
                    "payload": doc,
                    "created_at": _ts(doc.get("createdAt") or row["updated_at"]),
                }
            )
        elif raw_target_run in legacy_run_archives:
            arch = legacy_run_archives[raw_target_run]["snapshot"]
            crit_list = arch.setdefault("_migratedCritiques", [])
            crit_list.append(doc)
            archived_critiques_count += 1

    system_feedback: list[dict[str, Any]] = []
    for row in _load_docs(conn, "system-feedback"):
        doc = _loads(row["snapshot_json"], {})
        uid = str(doc["ownerUserId"]) if isinstance(doc.get("ownerUserId"), str) and doc["ownerUserId"] in valid_user_ids else None
        system_feedback.append(
            {
                "feedback_id": str(doc.get("id") or row["id"]),
                "owner_user_id": uid,
                "revision": max(1, int(doc.get("revision") or row["revision"] or 1)),
                "payload": doc,
                "created_at": _ts(doc.get("createdAt") or row["updated_at"]),
            }
        )

    code_package_configs: list[dict[str, Any]] = []
    for row in _load_docs(conn, "codePackageConfigs"):
        doc = _loads(row["snapshot_json"], {})
        code_package_configs.append(
            {
                "package_id": str(doc.get("packageId") or row["id"]),
                "revision": max(1, int(doc.get("revision") or row["revision"] or 1)),
                "config": doc,
                "updated_at": _ts(doc.get("updatedAt") or row["updated_at"]),
            }
        )

    code_package_runs: list[dict[str, Any]] = []
    for row in _load_docs(conn, "codeScenePackageRuns"):
        doc = _loads(row["snapshot_json"], {})
        uid = str(doc["ownerUserId"]) if isinstance(doc.get("ownerUserId"), str) and doc["ownerUserId"] in valid_user_ids else None
        code_package_runs.append(
            {
                "package_run_id": str(doc.get("id") or row["id"]),
                "package_id": str(doc.get("packageId") or ""),
                "owner_user_id": uid,
                "status": str(doc.get("status") or "completed"),
                "max_reserved_credits": max(0, int(doc.get("maxReservedCreditsUnits") or 0)),
                "settled_credits": max(0, int(doc.get("settledCreditsUnits") or 0)),
                "revision": max(1, int(doc.get("revision") or row["revision"] or 1)),
                "snapshot": doc,
                "created_at": _ts(doc.get("createdAt") or row["updated_at"]),
                "updated_at": _ts(doc.get("updatedAt") or row["updated_at"]),
            }
        )

    code_package_kv: list[dict[str, Any]] = []
    for row in _load_docs(conn, "codeScenePackageStore"):
        doc = _loads(row["snapshot_json"], {})
        raw_id = str(row["id"])
        if isinstance(doc.get("packageId"), str) and isinstance(doc.get("key"), str):
            pkg_id, kv_key = str(doc["packageId"]), str(doc["key"])
        elif "::" in raw_id:
            pkg_id, kv_key = raw_id.split("::", 1)
        elif "/" in raw_id:
            pkg_id, kv_key = raw_id.split("/", 1)
        else:
            pkg_id, kv_key = "default", raw_id
        code_package_kv.append(
            {
                "package_id": pkg_id,
                "kv_key": kv_key,
                "revision": max(1, int(doc.get("revision") or row["revision"] or 1)),
                "value": doc.get("value") if "value" in doc else doc,
                "updated_at": _ts(doc.get("updatedAt") or row["updated_at"]),
            }
        )

    legacy_archive_map: dict[tuple[str, str], dict[str, Any]] = {
        (str(item["kind"]), str(item["archive_id"])): item for item in legacy_run_archives.values()
    }
    for col, kind in (("packages", "package"), ("packageVersions", "package_version"), ("packageRuns", "package_run")):
        for row in _load_docs(conn, col):
            doc = _loads(row["snapshot_json"], {})
            uid = str(doc["ownerUserId"]) if isinstance(doc.get("ownerUserId"), str) and doc["ownerUserId"] in valid_user_ids else None
            if kind == "package_run":
                aid = str(doc.get("packageRunId") or doc.get("id") or row["id"])
            elif kind == "package_version":
                aid = str(doc.get("versionId") or doc.get("id") or row["id"])
            else:
                aid = str(doc.get("id") or row["id"])
            legacy_archive_map[(kind, aid)] = {
                "kind": kind,
                "archive_id": aid,
                "owner_user_id": uid,
                "created_at": _ts(doc.get("createdAt") or doc.get("publishedAt") or row["updated_at"]),
                "snapshot": doc,
            }
    legacy_archives: list[dict[str, Any]] = list(legacy_archive_map.values())

    system_settings: dict[str, dict[str, Any]] = {}
    for row in _load_docs(conn, "settings"):
        doc = _loads(row["snapshot_json"], {})
        skey = str(row["id"])
        system_settings[skey] = {
            "setting_key": skey,
            "revision": max(1, int(doc.get("revision") or row["revision"] or 1)),
            "value": doc,
            "updated_at": _ts(row["updated_at"]),
        }
    if workspace_present:
        system_settings["workspace-initialized"] = {
            "setting_key": "workspace-initialized",
            "revision": 1,
            "value": {"initialized": True},
            "updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
    conn_cfg = _read_connections_json(connections_json)
    if conn_cfg is not None:
        system_settings["connections"] = {
            "setting_key": "connections",
            "revision": 1,
            "value": conn_cfg,
            "updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }

    return {
        "users": users,
        "credentials": credentials,
        "orphan_credentials": orphan_credentials,
        "audit_logs": audit_logs,
        "credit_accounts": credit_accounts,
        "credit_entries": credit_entries,
        "redeem_batches": redeem_batches,
        "redeem_codes": redeem_codes,
        "scenes": scenes,
        "scene_versions": scene_versions,
        "option_presets": option_presets,
        "user_drafts": user_drafts,
        "task_drafts": task_drafts,
        "runs": runs,
        "run_steps": run_steps,
        "run_events": run_events,
        "active_inflight_runs": active_inflight_runs,
        "unsettled_source_runs": unsettled_source_runs,
        "archived_run_ids": archived_run_ids,
        "pending_finalizations": pending_finalizations,
        "assets": assets,
        "clip_selections": clip_selections,
        "run_critiques": run_critiques,
        "archived_critiques_count": archived_critiques_count,
        "system_feedback": system_feedback,
        "code_package_configs": code_package_configs,
        "code_package_runs": code_package_runs,
        "code_package_kv": code_package_kv,
        "legacy_archives": legacy_archives,
        "system_settings": list(system_settings.values()),
    }


def _summarize_dataset(data: dict[str, Any]) -> dict[str, Any]:
    codes_by_status: dict[str, int] = defaultdict(int)
    face_by_status: dict[str, int] = defaultdict(int)
    reclaimed_sum = 0
    for c in data["redeem_codes"]:
        codes_by_status[c["status"]] += 1
        face_by_status[c["status"]] += int(c["face_value"])
        reclaimed_sum += int(c["reclaimed_face_value"])
    archive_by_kind: dict[str, int] = defaultdict(int)
    for item in data["legacy_archives"]:
        archive_by_kind[item["kind"]] += 1
    account_balances = {a["user_id"]: int(a["balance"]) for a in data["credit_accounts"]}
    entry_sums: dict[str, int] = defaultdict(int)
    for e in data["credit_entries"]:
        entry_sums[e["user_id"]] += int(e["delta"])
    return {
        "counts": {
            "users": len(data["users"]),
            "credentials": len(data["credentials"]),
            "audit_logs": len(data["audit_logs"]),
            "credit_accounts": len(data["credit_accounts"]),
            "credit_entries": len(data["credit_entries"]),
            "redeem_batches": len(data["redeem_batches"]),
            "redeem_codes": len(data["redeem_codes"]),
            "scenes": len(data["scenes"]),
            "scene_versions": len(data["scene_versions"]),
            "option_presets": len(data["option_presets"]),
            "user_drafts": len(data["user_drafts"]),
            "task_drafts": len(data["task_drafts"]),
            "runs": len(data["runs"]),
            "run_steps": len(data["run_steps"]),
            "run_events": len(data["run_events"]),
            "assets": len(data["assets"]),
            "clip_selections": len(data["clip_selections"]),
            "run_critiques": len(data["run_critiques"]),
            "system_feedback": len(data["system_feedback"]),
            "code_package_configs": len(data["code_package_configs"]),
            "code_package_runs": len(data["code_package_runs"]),
            "code_package_kv": len(data["code_package_kv"]),
            "legacy_package_archive": dict(archive_by_kind),
            "system_settings": len(data["system_settings"]),
        },
        "credits": {
            "totalBalance": sum(account_balances.values()),
            "totalLedgerDelta": sum(entry_sums.values()),
            "perUserBalance": account_balances,
            "perUserLedgerDelta": dict(entry_sums),
            "redeemCodesByStatus": dict(codes_by_status),
            "redeemFaceValueByStatus": dict(face_by_status),
            "reclaimedFaceValueTotal": reclaimed_sum,
        },
        "activeInflightRuns": data["active_inflight_runs"],
        "unsettledSourceRuns": data["unsettled_source_runs"],
        "pendingCreditFinalizations": len(data["pending_finalizations"]),
        "orphanCredentialsSkipped": data["orphan_credentials"],
        "archivedCritiquesCount": data["archived_critiques_count"],
    }


def inspect_sqlite_source(conn: sqlite3.Connection, *, connections_json: Path | None = None) -> dict[str, Any]:
    """Read-only inspection summary of a legacy SQLite source database."""
    return _summarize_dataset(_extract_source_dataset(conn, connections_json=connections_json))


async def _insert_dataset(cur: Any, data: dict[str, Any]) -> None:
    for tbl in _TARGET_EMPTY_CHECK_TABLES:
        await cur.execute(f"SELECT COUNT(*) FROM {tbl}")
        cnt = int((await cur.fetchone())[0])
        if cnt > 0:
            raise MigrationPreflightError(f"TARGET_NOT_EMPTY: PostgreSQL table {tbl} already contains {cnt} rows")

    for u in data["users"]:
        await cur.execute(
            """
            INSERT INTO users (
                id, username, display_name, role, enabled, password_hash,
                auth_version, revision, scene_ids, package_ids, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::timestamptz, %s::timestamptz)
            """,
            (
                u["id"], u["username"], u["display_name"], u["role"], u["enabled"], u["password_hash"],
                u["auth_version"], u["revision"], u["scene_ids"], u["package_ids"], u["created_at"], u["updated_at"],
            ),
        )

    for c in data["credentials"]:
        await cur.execute(
            """
            INSERT INTO credentials (id, user_id, kind, token_hash, auth_version, label, created_at, expires_at, revoked_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s::timestamptz, %s::timestamptz, %s::timestamptz)
            """,
            (
                c["id"], c["user_id"], c["kind"], c["token_hash"], c["auth_version"],
                c["label"], c["created_at"], c["expires_at"], c["revoked_at"],
            ),
        )

    for log in data["audit_logs"]:
        await cur.execute(
            """
            INSERT INTO audit_logs (actor_user_id, action, target_type, target_id, details_jsonb, created_at)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s::timestamptz)
            """,
            (
                log["actor_user_id"], log["action"], log["target_type"], log["target_id"],
                json.dumps(log["details"], ensure_ascii=False), log["created_at"],
            ),
        )
    for pending in data["pending_finalizations"]:
        await cur.execute(
            """
            INSERT INTO audit_logs (actor_user_id, action, target_type, target_id, details_jsonb, created_at)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s::timestamptz)
            """,
            (
                None,
                "migration.unsettled_credit_finalization",
                "run",
                pending["id"],
                json.dumps(pending["doc"], ensure_ascii=False),
                pending["updated_at"],
            ),
        )

    for acc in data["credit_accounts"]:
        await cur.execute(
            """
            INSERT INTO credit_accounts (user_id, balance, revision, updated_at)
            VALUES (%s, %s, %s, %s::timestamptz)
            """,
            (acc["user_id"], acc["balance"], acc["revision"], acc["updated_at"]),
        )

    for ent in data["credit_entries"]:
        await cur.execute(
            """
            INSERT INTO credit_entries (
                entry_id, user_id, delta, balance_after, kind, ref_type, ref_id,
                idempotency_key, actor_user_id, note, created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::timestamptz)
            """,
            (
                ent["entry_id"], ent["user_id"], ent["delta"], ent["balance_after"],
                ent["kind"], ent["ref_type"], ent["ref_id"], ent["idempotency_key"],
                ent["actor_user_id"], ent["note"], ent["created_at"],
            ),
        )

    for b in data["redeem_batches"]:
        await cur.execute(
            """
            INSERT INTO redeem_batches (batch_id, name, face_value, code_count, package_id, expires_at, created_by, created_at)
            VALUES (%s, %s, %s, %s, %s, %s::timestamptz, %s, %s::timestamptz)
            """,
            (
                b["batch_id"], b["name"], b["face_value"], b["code_count"],
                b["package_id"], b["expires_at"], b["created_by"], b["created_at"],
            ),
        )

    for rc in data["redeem_codes"]:
        await cur.execute(
            """
            INSERT INTO redeem_codes (
                code_id, batch_id, code_hash, code_plain, status,
                redeemed_by, redeemed_at, voided_by, voided_at, refund_entry_id, reclaimed_face_value
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s::timestamptz, %s, %s::timestamptz, %s, %s)
            """,
            (
                rc["code_id"], rc["batch_id"], rc["code_hash"], rc["code_plain"], rc["status"],
                rc["redeemed_by"], rc["redeemed_at"], rc["voided_by"], rc["voided_at"],
                rc["refund_entry_id"], rc["reclaimed_face_value"],
            ),
        )

    for sc in data["scenes"]:
        await cur.execute(
            """
            INSERT INTO scenes (scene_id, name, sort_order, revision, content_hash, draft_jsonb, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::timestamptz)
            """,
            (
                sc["scene_id"], sc["name"], sc["sort_order"], sc["revision"],
                sc["content_hash"], json.dumps(sc["draft"], ensure_ascii=False), sc["updated_at"],
            ),
        )

    for sv in data["scene_versions"]:
        await cur.execute(
            """
            INSERT INTO scene_versions (scene_id, version, publication_id, content_hash, workflow_jsonb, published_by, published_at)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s::timestamptz)
            """,
            (
                sv["scene_id"], sv["version"], sv["publication_id"], sv["content_hash"],
                json.dumps(sv["snapshot"], ensure_ascii=False), sv["published_by"], sv["published_at"],
            ),
        )

    for p in data["option_presets"]:
        await cur.execute(
            """
            INSERT INTO option_presets (preset_id, name, revision, content_hash, payload_jsonb, updated_at)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s::timestamptz)
            """,
            (p["preset_id"], p["name"], p["revision"], p["content_hash"], json.dumps(p["payload"], ensure_ascii=False), p["updated_at"]),
        )

    for ud in data["user_drafts"]:
        await cur.execute(
            """
            INSERT INTO user_drafts (owner_user_id, draft_id, scene_id, revision, payload_jsonb, updated_at)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s::timestamptz)
            """,
            (ud["owner_user_id"], ud["draft_id"], ud["scene_id"], ud["revision"], json.dumps(ud["payload"], ensure_ascii=False), ud["updated_at"]),
        )

    for td in data["task_drafts"]:
        await cur.execute(
            """
            INSERT INTO task_drafts (draft_id, revision, payload_jsonb, updated_at)
            VALUES (%s, %s, %s::jsonb, %s::timestamptz)
            """,
            (td["draft_id"], td["revision"], json.dumps(td["payload"], ensure_ascii=False), td["updated_at"]),
        )

    _BATCH_SIZE = 1000
    runs_sql = """
            INSERT INTO runs (
                run_id, project_key, scene_id, scene_version, owner_user_id, package_run_id,
                resumed_from_run_id, rerun_from_run_id, status, claim_token, lease_until,
                review_id, step_count, output_count, max_reserved_credits, settled_credits,
                revision, submission_jsonb, snapshot_jsonb, created_at, updated_at
            )
            VALUES (
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s, NULL, NULL,
                %s, %s, %s, %s, %s,
                %s, %s::jsonb, %s::jsonb, %s::timestamptz, %s::timestamptz
            )
            """
    runs_params = [
        (
            run["run_id"], run["project_key"], run["scene_id"], run["scene_version"],
            run["owner_user_id"], run["package_run_id"], run["resumed_from_run_id"],
            run["rerun_from_run_id"], run["status"], run["review_id"],
            run["step_count"], run["output_count"], run["max_reserved_credits"],
            run["settled_credits"], run["revision"],
            json.dumps(run["submission"], ensure_ascii=False),
            json.dumps(run["snapshot"], ensure_ascii=False),
            run["created_at"], run["updated_at"],
        )
        for run in data["runs"]
    ]
    for i in range(0, len(runs_params), _BATCH_SIZE):
        await cur.executemany(runs_sql, runs_params[i : i + _BATCH_SIZE])

    steps_sql = """
            INSERT INTO run_steps (run_id, step_id, step_index, status, snapshot_jsonb, updated_at)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s::timestamptz)
            """
    steps_params = [
        (st["run_id"], st["step_id"], st["step_index"], st["status"], json.dumps(st["snapshot"], ensure_ascii=False), st["updated_at"])
        for st in data["run_steps"]
    ]
    for i in range(0, len(steps_params), _BATCH_SIZE):
        await cur.executemany(steps_sql, steps_params[i : i + _BATCH_SIZE])

    events_sql = """
            INSERT INTO run_events (run_id, sequence, event_type, payload_jsonb, created_at)
            VALUES (%s, %s, %s, %s::jsonb, %s::timestamptz)
            """
    events_params = [
        (ev["run_id"], ev["sequence"], ev["event_type"], json.dumps(ev["payload"], ensure_ascii=False), ev["created_at"])
        for ev in data["run_events"]
    ]
    for i in range(0, len(events_params), _BATCH_SIZE):
        await cur.executemany(events_sql, events_params[i : i + _BATCH_SIZE])

    for a in data["assets"]:
        await cur.execute(
            """
            INSERT INTO assets (asset_id, project, owner_user_id, kind, archived, blob_relpath, metadata_jsonb, revision, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s::timestamptz, %s::timestamptz)
            """,
            (
                a["asset_id"], a["project"], a["owner_user_id"], a["kind"], a["archived"],
                a["blob_relpath"], json.dumps(a["metadata"], ensure_ascii=False),
                a["revision"], a["created_at"], a["updated_at"],
            ),
        )

    for cs in data["clip_selections"]:
        await cur.execute(
            """
            INSERT INTO clip_selections (selection_id, owner_user_id, revision, payload_jsonb, updated_at)
            VALUES (%s, %s, %s, %s::jsonb, %s::timestamptz)
            """,
            (cs["selection_id"], cs["owner_user_id"], cs["revision"], json.dumps(cs["payload"], ensure_ascii=False), cs["updated_at"]),
        )

    for rc in data["run_critiques"]:
        await cur.execute(
            """
            INSERT INTO run_critiques (critique_id, run_id, author_user_id, revision, payload_jsonb, created_at)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s::timestamptz)
            """,
            (rc["critique_id"], rc["run_id"], rc["author_user_id"], rc["revision"], json.dumps(rc["payload"], ensure_ascii=False), rc["created_at"]),
        )

    for fb in data["system_feedback"]:
        await cur.execute(
            """
            INSERT INTO system_feedback (feedback_id, owner_user_id, revision, payload_jsonb, created_at)
            VALUES (%s, %s, %s, %s::jsonb, %s::timestamptz)
            """,
            (fb["feedback_id"], fb["owner_user_id"], fb["revision"], json.dumps(fb["payload"], ensure_ascii=False), fb["created_at"]),
        )

    for cfg in data["code_package_configs"]:
        await cur.execute(
            """
            INSERT INTO code_package_configs (package_id, revision, config_jsonb, updated_at)
            VALUES (%s, %s, %s::jsonb, %s::timestamptz)
            """,
            (cfg["package_id"], cfg["revision"], json.dumps(cfg["config"], ensure_ascii=False), cfg["updated_at"]),
        )

    for pr in data["code_package_runs"]:
        await cur.execute(
            """
            INSERT INTO code_package_runs (
                package_run_id, package_id, owner_user_id, status,
                max_reserved_credits, settled_credits, revision, snapshot_jsonb, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::timestamptz, %s::timestamptz)
            """,
            (
                pr["package_run_id"], pr["package_id"], pr["owner_user_id"], pr["status"],
                pr["max_reserved_credits"], pr["settled_credits"], pr["revision"],
                json.dumps(pr["snapshot"], ensure_ascii=False), pr["created_at"], pr["updated_at"],
            ),
        )

    for kv in data["code_package_kv"]:
        await cur.execute(
            """
            INSERT INTO code_package_kv (package_id, kv_key, revision, value_jsonb, updated_at)
            VALUES (%s, %s, %s, %s::jsonb, %s::timestamptz)
            """,
            (kv["package_id"], kv["kv_key"], kv["revision"], json.dumps(kv["value"], ensure_ascii=False), kv["updated_at"]),
        )

    for arch in data["legacy_archives"]:
        await cur.execute(
            """
            INSERT INTO legacy_package_archive (kind, archive_id, owner_user_id, created_at, snapshot_jsonb)
            VALUES (%s, %s, %s, %s::timestamptz, %s::jsonb)
            """,
            (arch["kind"], arch["archive_id"], arch["owner_user_id"], arch["created_at"], json.dumps(arch["snapshot"], ensure_ascii=False)),
        )

    for st in data["system_settings"]:
        await cur.execute(
            """
            INSERT INTO system_settings (setting_key, revision, value_jsonb, updated_at)
            VALUES (%s, %s, %s::jsonb, %s::timestamptz)
            """,
            (st["setting_key"], st["revision"], json.dumps(st["value"], ensure_ascii=False), st["updated_at"]),
        )


async def migrate_sqlite_to_pg(
    sqlite_path: Path,
    dsn: str,
    *,
    allow_stale_inflight: bool = False,
    connections_json: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Migrate a stopped SQLite DB into an empty PostgreSQL 19 DB inside one transaction."""
    conn = open_sqlite_readonly(sqlite_path)
    try:
        data = _extract_source_dataset(conn, connections_json=connections_json)
    finally:
        conn.close()

    if data["pending_finalizations"] and not allow_stale_inflight:
        raise MigrationPreflightError(
            f"UNSETTLED_CREDIT_FINALIZATIONS: found {len(data['pending_finalizations'])} pendingSceneCreditFinalizations; "
            "drain Node server before cutover or pass --allow-stale-inflight"
        )
    if data["active_inflight_runs"] and not allow_stale_inflight:
        raise MigrationPreflightError(
            f"ACTIVE_INFLIGHT_RUNS: found {len(data['active_inflight_runs'])} running/cancelling runs; "
            "drain Node server before cutover or pass --allow-stale-inflight to mark them stale"
        )

    db = Database(
        dsn,
        min_size=1,
        max_size=2,
        statement_timeout_ms=300_000,
        transaction_timeout_ms=900_000,
    )
    await db.open()
    try:
        if not dry_run:
            async with db.write_tx() as cur:
                await apply_migrations(cur)
                await _insert_dataset(cur, data)
        else:
            try:
                async with db.write_tx() as cur:
                    await apply_migrations(cur)
                    await _insert_dataset(cur, data)
                    raise _DryRunRollback()
            except _DryRunRollback:
                pass
    finally:
        await db.close()

    summary = _summarize_dataset(data)
    if not dry_run:
        verification = await verify_migration(
            sqlite_path, dsn, allow_stale_inflight=allow_stale_inflight, connections_json=connections_json
        )
        return {
            "ok": verification["ok"],
            "dryRun": False,
            "transitionedToStale": len(data["active_inflight_runs"]),
            "sourceSummary": summary,
            "verification": verification,
        }
    return {
        "ok": True,
        "dryRun": True,
        "transitionedToStale": len(data["active_inflight_runs"]),
        "sourceSummary": summary,
    }


async def verify_migration(
    sqlite_path: Path,
    dsn: str,
    *,
    allow_stale_inflight: bool = False,
    connections_json: Path | None = None,
) -> dict[str, Any]:
    """Reconcile PostgreSQL rows, credit balances, redeem codes, and unsettled runs against SQLite."""
    conn = open_sqlite_readonly(sqlite_path)
    try:
        data = _extract_source_dataset(conn, connections_json=connections_json)
    finally:
        conn.close()
    expected = _summarize_dataset(data)
    mismatches: list[dict[str, Any]] = []

    db = Database(
        dsn,
        min_size=1,
        max_size=2,
        statement_timeout_ms=300_000,
        transaction_timeout_ms=900_000,
    )
    await db.open()
    try:
        async with db.read_only_tx() as cur:
            pg_counts: dict[str, Any] = {}
            direct_tables = (
                "users", "credentials", "credit_accounts", "credit_entries",
                "redeem_batches", "redeem_codes", "scenes", "scene_versions",
                "option_presets", "user_drafts", "task_drafts", "runs",
                "run_steps", "run_events", "assets", "clip_selections",
                "run_critiques", "system_feedback", "code_package_configs",
                "code_package_runs", "code_package_kv", "system_settings",
            )
            for tbl in direct_tables:
                await cur.execute(f"SELECT COUNT(*) FROM {tbl}")
                actual = int((await cur.fetchone())[0])
                pg_counts[tbl] = actual
                exp = expected["counts"][tbl]
                if actual != exp:
                    mismatches.append({"domain": "count", "table": tbl, "expected": exp, "actual": actual})

            # Audit logs include legacy entries + migrated pending finalizations
            await cur.execute("SELECT COUNT(*) FROM audit_logs")
            pg_audit = int((await cur.fetchone())[0])
            pg_counts["audit_logs"] = pg_audit
            exp_audit = expected["counts"]["audit_logs"] + expected["pendingCreditFinalizations"]
            if pg_audit != exp_audit:
                mismatches.append({"domain": "count", "table": "audit_logs", "expected": exp_audit, "actual": pg_audit})

            # Legacy archive per kind + archived critiques count
            await cur.execute("SELECT kind, COUNT(*) FROM legacy_package_archive GROUP BY kind")
            pg_arch = {str(r[0]): int(r[1]) for r in await cur.fetchall()}
            pg_counts["legacy_package_archive"] = pg_arch
            if pg_arch != expected["counts"]["legacy_package_archive"]:
                mismatches.append(
                    {
                        "domain": "count",
                        "table": "legacy_package_archive",
                        "expected": expected["counts"]["legacy_package_archive"],
                        "actual": pg_arch,
                    }
                )
            await cur.execute(
                """
                SELECT COALESCE(SUM(jsonb_array_length(snapshot_jsonb->'_migratedCritiques')), 0)
                FROM legacy_package_archive
                WHERE kind = 'legacy_run' AND jsonb_typeof(snapshot_jsonb->'_migratedCritiques') = 'array'
                """
            )
            pg_arch_crit = int((await cur.fetchone())[0])
            pg_counts["archived_critiques"] = pg_arch_crit
            if pg_arch_crit != expected["archivedCritiquesCount"]:
                mismatches.append(
                    {
                        "domain": "count",
                        "table": "archived_critiques",
                        "expected": expected["archivedCritiquesCount"],
                        "actual": pg_arch_crit,
                    }
                )

            # Credit balances & ledger sums (global + per-user)
            await cur.execute("SELECT user_id, balance FROM credit_accounts ORDER BY user_id ASC")
            pg_acc = {str(r[0]): int(r[1]) for r in await cur.fetchall()}
            if pg_acc != expected["credits"]["perUserBalance"]:
                mismatches.append(
                    {
                        "domain": "credit_balances",
                        "expected": expected["credits"]["perUserBalance"],
                        "actual": pg_acc,
                    }
                )
            await cur.execute("SELECT user_id, COALESCE(SUM(delta), 0) FROM credit_entries GROUP BY user_id ORDER BY user_id ASC")
            pg_deltas = {str(r[0]): int(r[1]) for r in await cur.fetchall()}
            if pg_deltas != expected["credits"]["perUserLedgerDelta"]:
                mismatches.append(
                    {
                        "domain": "credit_ledger_deltas",
                        "expected": expected["credits"]["perUserLedgerDelta"],
                        "actual": pg_deltas,
                    }
                )

            # Redeem codes, face value sums, & reclaimed face value sums
            await cur.execute(
                """
                SELECT c.status, COUNT(*), COALESCE(SUM(c.reclaimed_face_value), 0), COALESCE(SUM(b.face_value), 0)
                FROM redeem_codes c
                JOIN redeem_batches b ON b.batch_id = c.batch_id
                GROUP BY c.status
                """
            )
            pg_codes_by_status: dict[str, int] = {}
            pg_face_by_status: dict[str, int] = {}
            pg_reclaimed_total = 0
            for st_name, cnt, rec, fv in await cur.fetchall():
                pg_codes_by_status[str(st_name)] = int(cnt)
                pg_reclaimed_total += int(rec)
                pg_face_by_status[str(st_name)] = int(fv)
            if pg_codes_by_status != expected["credits"]["redeemCodesByStatus"]:
                mismatches.append(
                    {
                        "domain": "redeem_codes_status",
                        "expected": expected["credits"]["redeemCodesByStatus"],
                        "actual": pg_codes_by_status,
                    }
                )
            if pg_face_by_status != expected["credits"]["redeemFaceValueByStatus"]:
                mismatches.append(
                    {
                        "domain": "redeem_face_value_by_status",
                        "expected": expected["credits"]["redeemFaceValueByStatus"],
                        "actual": pg_face_by_status,
                    }
                )
            if pg_reclaimed_total != expected["credits"]["reclaimedFaceValueTotal"]:
                mismatches.append(
                    {
                        "domain": "redeem_reclaimed_face_value",
                        "expected": expected["credits"]["reclaimedFaceValueTotal"],
                        "actual": pg_reclaimed_total,
                    }
                )

            # Unsettled run state reconciliation
            for item in data["unsettled_source_runs"]:
                rid = item["runId"]
                src_status = item["sourceStatus"]
                exp_status = "stale" if src_status in ("running", "cancelling") else src_status
                if rid in data["archived_run_ids"]:
                    await cur.execute(
                        "SELECT snapshot_jsonb->>'status' FROM legacy_package_archive WHERE kind = 'legacy_run' AND archive_id = %s",
                        (rid,),
                    )
                    r_arch = await cur.fetchone()
                    if r_arch is None or str(r_arch[0]) != exp_status:
                        mismatches.append(
                            {
                                "domain": "unsettled_archived_run",
                                "runId": rid,
                                "expected": exp_status,
                                "actual": str(r_arch[0]) if r_arch else None,
                            }
                        )
                    continue
                if src_status in ("running", "cancelling") and not allow_stale_inflight:
                    mismatches.append({"domain": "unsettled_run_unexpected_inflight", "runId": rid, "status": src_status})
                await cur.execute(
                    "SELECT status, review_id, claim_token, lease_until FROM runs WHERE run_id = %s",
                    (rid,),
                )
                r_pg = await cur.fetchone()
                if r_pg is None:
                    mismatches.append({"domain": "unsettled_run_missing", "runId": rid})
                    continue
                actual_st, actual_rev, actual_claim, actual_lease = str(r_pg[0]), r_pg[1], r_pg[2], r_pg[3]
                if actual_st != exp_status or actual_claim is not None or actual_lease is not None:
                    mismatches.append(
                        {
                            "domain": "unsettled_run_state",
                            "runId": rid,
                            "expectedStatus": exp_status,
                            "actualStatus": actual_st,
                            "claimToken": str(actual_claim) if actual_claim else None,
                        }
                    )
                if exp_status == "waiting" and actual_rev != item["reviewId"]:
                    mismatches.append(
                        {
                            "domain": "unsettled_run_review_id",
                            "runId": rid,
                            "expectedReviewId": item["reviewId"],
                            "actualReviewId": actual_rev,
                        }
                    )
    finally:
        await db.close()

    return {
        "ok": len(mismatches) == 0,
        "counts": {"expected": expected["counts"], "actual": pg_counts},
        "credits": {
            "totalBalance": expected["credits"]["totalBalance"],
            "totalLedgerDelta": expected["credits"]["totalLedgerDelta"],
            "reclaimedFaceValueTotal": expected["credits"]["reclaimedFaceValueTotal"],
            "redeemCodesByStatus": expected["credits"]["redeemCodesByStatus"],
        },
        "unsettledRunsChecked": len(data["unsettled_source_runs"]),
        "mismatches": mismatches,
    }
