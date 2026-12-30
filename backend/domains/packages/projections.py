"""Pure response projection and media-extraction helpers for CodePackageService."""
from __future__ import annotations
from pathlib import Path
import re
_KV_KEY_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$')
from copy import deepcopy
import json
import re

from collections.abc import Mapping
from typing import Any

from backend.core.errors import ApiError
from backend.core.pagination import decode_cursor
from backend.domains.credits.units import from_units, to_units

from .extensions import ExtensionRegistry, get_default_extension_registry, get_legacy_action_labels
from .models import (
    AdminPackageChildRunSummary,
    AdminPackageRunBadge,
    AdminPackageRunField,
    AdminPackageRunSection,
    AdminPackageRunView,
    ArchiveKind,
    CodePackageRunResponse,
    LegacyArchiveItem,
    SelfPackageRunOutputItem,
    SelfPackageRunOutputMedia,
)
from .repo import StoredLegacyArchive, StoredPackageRun

_VALID_ARCHIVE_KINDS: frozenset[str] = frozenset({"package", "package_version", "package_run", "legacy_run"})


def _is_private_workbench(presentation: dict[str, Any]) -> bool:
    ws = presentation.get("workspace")
    if not isinstance(ws, dict):
        return False
    rw = ws.get("reviewWorkbench")
    return isinstance(rw, dict) and rw.get("private") is True


def _resolve_store_key(*, is_private: bool, owner_user_id: str | None, key: str) -> str:
    if not _KV_KEY_RE.fullmatch(key):
        raise ApiError(400, "INVALID_STORE_KEY", "存储键格式无效")
    if not is_private:
        return key
    if not owner_user_id:
        raise ApiError(403, "PACKAGE_ACCESS_DENIED", "私有场景包存储需要有效用户身份")
    return f"{owner_user_id}/{key}"


def _retake_take_projection(source: dict[str, Any], segment: str) -> tuple[str | None, list[dict[str, Any]]]:
    segments = source.get("segments")
    record = segments.get(segment) if isinstance(segments, dict) else None
    if not isinstance(record, dict) or not isinstance(record.get("takes"), list):
        raise ApiError(409, "EPISODE_REVISION_CHANGED", "未确认本段权威版本信息")
    active_id = record.get("activeTakeId")
    unique: dict[str, dict[str, Any]] = {}
    for take in reversed(record["takes"]):
        take_id = take.get("takeId") if isinstance(take, dict) else None
        if not isinstance(take_id, str) or not take_id or take_id in unique:
            continue
        unique[take_id] = {
            "takeId": take_id, "at": take.get("at") or None,
            "status": take.get("status") or "completed",
            "error": str(take["error"])[:200] if take.get("error") else None,
            "packageRunId": take.get("packageRunId") or None,
        }
    latest = list(unique.values())[:10]
    if active_id is not None:
        if not isinstance(active_id, str) or active_id not in unique:
            raise ApiError(409, "EPISODE_REVISION_CHANGED", "未确认本段已选版本")
        active = unique[active_id]
        if active not in latest:
            latest = [*latest[:9], active]
    return active_id, list(reversed(latest))


def _retake_candidates_only(previous: dict[str, Any], proposed: dict[str, Any], segment: str, *,
                            index_source: dict[str, Any] | None = None) -> dict[str, Any]:
    old_segments = previous.get("segments", {})
    next_segments = proposed.get("segments", {})
    old = old_segments.get(segment) if isinstance(old_segments, dict) else None
    new = next_segments.get(segment) if isinstance(next_segments, dict) else None
    if not isinstance(old_segments, dict) or not isinstance(new, dict) or not isinstance(new.get("takes"), list):
        raise ApiError(409, "EPISODE_REVISION_CHANGED", "未确认本段候选版本")
    if index_source is not None:
        # The compact index can omit a selected old take even before this retake.
        # Build this shot's projection only from the verified authoritative row.
        active_id, takes = _retake_take_projection(index_source, segment)
        old = old if isinstance(old, dict) else {key: val for key, val in new.items() if key != "takes"}
        return {**previous, "segments": {**old_segments, segment: {**old, "activeTakeId": active_id, "takes": takes}}}
    if not isinstance(old, dict):
        raise ApiError(409, "EPISODE_REVISION_CHANGED", "未确认本段原始记录")
    takes = new["takes"]
    active_id = old.get("activeTakeId")
    old_takes = old.get("takes")
    active = None
    if active_id and isinstance(old_takes, list):
        active = next((item for item in old_takes
                       if isinstance(item, dict) and item.get("takeId") == active_id), None)
    if active is not None:
        takes = [active if isinstance(item, dict) and item.get("takeId") == active_id else item for item in takes]
        if active not in takes:
            raise ApiError(409, "EPISODE_REVISION_CHANGED", "不能移除本段已选版本")
    return {**previous, "segments": {**old_segments, segment: {**old, "takes": takes}}}


def _planned_pricing_units(pricing: dict[str, Any]) -> int:
    if not isinstance(pricing, dict) or not pricing:
        return 0
    total = 0
    raw_base = pricing.get("base")
    if isinstance(raw_base, (int, float)) and not isinstance(raw_base, bool) and raw_base > 0:
        total += to_units(raw_base)
    items = pricing.get("items")
    if isinstance(items, dict):
        for entry in items.values():
            if isinstance(entry, dict):
                raw_cr = entry.get("credits")
                if isinstance(raw_cr, (int, float)) and not isinstance(raw_cr, bool) and raw_cr > 0:
                    total += to_units(raw_cr)
    return max(0, total)


def _extract_cursor_pair(cursor: str, *, expected_filter_hash: str) -> tuple[str, str]:
    cur = decode_cursor(cursor, expected_filter_hash=expected_filter_hash)
    at = cur.get("at")
    cid = cur.get("id")
    if not isinstance(at, str) or not at or not isinstance(cid, str) or not cid:
        raise ApiError(400, "INVALID_CURSOR", "分页游标缺少必要定位字段")
    return at, cid


def _merge_action_labels(registry: ExtensionRegistry) -> dict[str, str]:
    """Keep legacy labels as the base without letting built-ins erase earlier custom labels.

    Built-in contracts now declare the migrated values themselves. A custom
    contribution that precedes them in registry order must still win, as it did
    before those values lived in contributions; only contributions that merely
    repeat the legacy value are treated as base fallback.
    """
    legacy = get_legacy_action_labels()
    builtin_contracts = get_default_extension_registry().contracts()
    labels = dict(legacy)
    for contract in registry.contracts():
        is_builtin = any(
            contract.package_ids == builtin.package_ids and dict(contract.action_labels) == dict(builtin.action_labels)
            for builtin in builtin_contracts
        )
        for action, label in contract.action_labels.items():
            if is_builtin and action in legacy and label == legacy[action]:
                continue
            labels[action] = label
    return labels


def _derive_package_run_title(
    snapshot: dict[str, Any] | None,
    *,
    package_id: str,
    fallback: str = "",
    action_labels: Mapping[str, str] | None = None,
    extensions: ExtensionRegistry | None = None,
) -> str:
    """Explicit snapshot title wins; a declared extension projection owns the rest.

    The platform only owns precedence, the 200-character cap and the generic
    action-label fallback. Inputs are handed to the package's declared projection
    and never interpreted here, so unknown packages cannot inherit short-drama fields.
    """
    snap = snapshot if isinstance(snapshot, dict) else {}
    explicit = str(snap.get("title") or "").strip()
    if explicit and explicit != package_id:
        return explicit[:200]
    inputs = snap.get("inputs") if isinstance(snap.get("inputs"), dict) else {}
    action = str(inputs.get("action") or "").strip()
    labels = get_legacy_action_labels() if action_labels is None else action_labels
    action_label = labels.get(action, action)
    registry = extensions if extensions is not None else get_default_extension_registry()
    contract = registry.for_package(package_id)
    projection = contract.title_projection if contract is not None else None
    if projection is not None:
        try:
            projected = projection(inputs, action_label)
        except Exception:
            projected = None
        if isinstance(projected, str) and projected.strip():
            return projected[:200]
    if action_label and fallback:
        return f"{fallback} · {action_label}"[:200]
    return (fallback or explicit or package_id)[:200]


def _to_run_response(
    r: StoredPackageRun, *, billable: bool, title: str = "",
    action_labels: Mapping[str, str] | None = None,
    extensions: ExtensionRegistry | None = None,
) -> CodePackageRunResponse:
    stage = r.status if r.status in ("completed", "failed") else "running"
    resolved_title = _derive_package_run_title(
        r.snapshot,
        package_id=r.package_id,
        fallback=title or r.package_id,
        action_labels=action_labels,
        extensions=extensions,
    )
    proj = {
        "packageRunId": r.package_run_id,
        "packageId": r.package_id,
        "title": resolved_title,
        "status": r.status,
        "stage": stage,
        "createdAt": r.created_at,
    }
    return CodePackageRunResponse(
        packageRunId=r.package_run_id,
        packageId=r.package_id,
        ownerUserId=r.owner_user_id,
        status=r.status,
        billable=billable,
        maxReservedCreditsUnits=r.max_reserved_credits,
        settledCreditsUnits=r.settled_credits,
        revision=r.revision,
        snapshot=deepcopy(r.snapshot),
        createdAt=r.created_at,
        updatedAt=r.updated_at,
        generationId=r.generation_id,
        cancelRequestedAt=r.cancel_requested_at,
        cancelReason=r.cancel_reason,
        packageRun=proj,
    )


def _coerce_admin_run_view(raw: Any, *, fallback_title: str) -> AdminPackageRunView:
    if not isinstance(raw, dict):
        return AdminPackageRunView(title=fallback_title)
    title = str(raw.get("title") or "").strip()[:200] or fallback_title
    subtitle = str(raw.get("subtitle") or "").strip()[:300]
    valid_tones = {"neutral", "accent", "ok", "warn", "error"}
    badges: list[AdminPackageRunBadge] = []
    for item in (raw.get("badges") or [])[:12]:
        if isinstance(item, dict):
            lbl = str(item.get("label") or "").strip()[:60]
            tone = str(item.get("tone") or "neutral").strip()
            if lbl:
                badges.append(AdminPackageRunBadge(label=lbl, tone=tone if tone in valid_tones else "neutral"))  # type: ignore[arg-type]
    summary_fields: list[AdminPackageRunField] = []
    for item in (raw.get("summaryFields") or [])[:16]:
        if isinstance(item, dict):
            lbl = str(item.get("label") or "").strip()[:80]
            val = str(item.get("value") if item.get("value") is not None else "").strip()[:400]
            if lbl and val:
                summary_fields.append(AdminPackageRunField(label=lbl, value=val))
    sections: list[AdminPackageRunSection] = []
    valid_kinds = {"kv", "text", "json"}
    for sec in (raw.get("sections") or [])[:12]:
        if not isinstance(sec, dict):
            continue
        sec_title = str(sec.get("title") or "").strip()[:120]
        if not sec_title:
            continue
        kind = str(sec.get("kind") or "kv").strip()
        if kind not in valid_kinds:
            kind = "kv"
        sec_items: list[AdminPackageRunField] = []
        for fi in (sec.get("items") or [])[:32]:
            if isinstance(fi, dict):
                fl = str(fi.get("label") or "").strip()[:80]
                fv = str(fi.get("value") if fi.get("value") is not None else "").strip()[:2000]
                if fl:
                    sec_items.append(AdminPackageRunField(label=fl, value=fv))
        sec_text = str(sec.get("text"))[:8000] if sec.get("text") is not None else None
        sections.append(
            AdminPackageRunSection(
                title=sec_title,
                kind=kind,  # type: ignore[arg-type]
                items=sec_items,
                text=sec_text,
                data=sec.get("data") if kind == "json" else None,
            )
        )
    return AdminPackageRunView(
        title=title,
        subtitle=subtitle,
        badges=badges,
        summaryFields=summary_fields,
        sections=sections,
    )


def _default_admin_run_view(
    row: StoredPackageRun, *, fallback_title: str,
    action_labels: Mapping[str, str] | None = None,
    extensions: ExtensionRegistry | None = None,
) -> AdminPackageRunView:
    snap = row.snapshot if isinstance(row.snapshot, dict) else {}
    inputs = snap.get("inputs") if isinstance(snap.get("inputs"), dict) else {}
    title = _derive_package_run_title(
        snap, package_id=row.package_id, fallback=fallback_title,
        action_labels=action_labels, extensions=extensions,
    )
    summary_fields: list[AdminPackageRunField] = []
    for k, v in list(inputs.items())[:6]:
        if v is None or v == "":
            continue
        text = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        summary_fields.append(AdminPackageRunField(label=str(k)[:80], value=text[:200]))
    return AdminPackageRunView(title=title, subtitle=row.package_run_id, summaryFields=summary_fields)


def _to_admin_child_run(item: dict[str, Any]) -> AdminPackageChildRunSummary:
    steps = item.get("steps") if isinstance(item.get("steps"), list) else []
    outputs = item.get("outputs") if isinstance(item.get("outputs"), list) else []
    raw_err = item.get("error")
    err_str: str | None = None
    if isinstance(raw_err, str) and raw_err.strip():
        err_str = raw_err.strip()[:500]
    elif isinstance(raw_err, dict):
        err_str = str(raw_err.get("message") or raw_err.get("code") or "")[:500] or None
    return AdminPackageChildRunSummary(
        runId=str(item.get("runId") or ""),
        sceneId=str(item.get("sceneId") or ""),
        status=str(item.get("status") or ""),
        runTitle=str(item.get("runTitle") or ""),
        workflowName=str(item.get("workflowName") or ""),
        stepCount=int(item.get("stepCount") if item.get("stepCount") is not None else len(steps)),
        outputCount=int(item.get("outputCount") if item.get("outputCount") is not None else len(outputs)),
        durationMs=item.get("durationMs") if isinstance(item.get("durationMs"), int) else None,
        startedAt=str(item.get("startedAt") or item.get("createdAt") or ""),
        error=err_str,
    )


def _to_archive_item(r: StoredLegacyArchive) -> LegacyArchiveItem:
    kind: ArchiveKind = r.kind if r.kind in _VALID_ARCHIVE_KINDS else "legacy_run"  # type: ignore[assignment]
    return LegacyArchiveItem(
        kind=kind,
        archiveId=r.archive_id,
        ownerUserId=r.owner_user_id,
        createdAt=r.created_at,
        snapshot=deepcopy(r.snapshot),
    )




_SELF_MEDIA_URL_RE = re.compile(r"^/api/(?:v1/(?:self/)?|workflows/)runs/([^/]+)/media/([^/?#]+)$")
_SELF_EXPORT_URL_RE = re.compile(r"^/api/v1/self/packages/[^/]+/runs/[^/]+/export(?:\?.*)?$")
_ASSET_MEDIA_URL_RE = re.compile(r"^/api/v1/(?:self/)?assets/([^/?#]+)/versions/(\d+)/media(?:\?.*)?$")
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".tif", ".tiff"}
_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".m4v"}
_AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac", ".opus"}
_VIDEO_OUTPUT_ACTIONS = frozenset(
    {"run_segment", "produce_segment", "upscale_segment", "trim_take", "assemble_episode", "render_animatic"}
)
_VIDEO_HINT_KEYS = frozenset({"mixedRef", "rawRef", "animatic", "video"})


def _infer_media_kind(url: str, hint: Any = None) -> str | None:
    if hint in ("image", "video", "audio"):
        return str(hint)
    if _SELF_EXPORT_URL_RE.match(url):
        return "video"
    ext = Path(url.split("?", 1)[0]).suffix.lower()
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _VIDEO_EXTS:
        return "video"
    if ext in _AUDIO_EXTS:
        return "audio"
    return None


def _normalize_self_media_url(raw: str, *, allow_asset: bool = False) -> str | None:
    match = _SELF_MEDIA_URL_RE.match(raw)
    if match is not None:
        return f"/api/v1/self/runs/{match.group(1)}/media/{match.group(2)}"
    if _SELF_EXPORT_URL_RE.match(raw):
        return raw
    if allow_asset:
        asset_match = _ASSET_MEDIA_URL_RE.match(raw)
        if asset_match is not None and int(asset_match.group(2)) > 0:
            return f"/api/v1/assets/{asset_match.group(1)}/versions/{int(asset_match.group(2))}/media"
    return None


def _extract_self_output_media(snapshot: dict[str, Any]) -> list[SelfPackageRunOutputMedia]:
    result = snapshot.get("result")
    root = result.get("outputs") if isinstance(result, dict) and "outputs" in result else snapshot.get("outputs")
    if root is None:
        return []
    action = str(root.get("action") or "") if isinstance(root, dict) else ""
    result_is_video = action in _VIDEO_OUTPUT_ACTIONS
    found: list[SelfPackageRunOutputMedia] = []
    seen: set[str] = set()

    def _add(raw_url: Any, hint: Any = None) -> None:
        if not isinstance(raw_url, str):
            return
        has_explicit_hint = hint in ("image", "video", "audio")
        normalized = _normalize_self_media_url(raw_url.strip(), allow_asset=has_explicit_hint)
        if not normalized or normalized in seen:
            return
        kind = _infer_media_kind(normalized, hint)
        if kind not in ("image", "video", "audio"):
            return
        seen.add(normalized)
        found.append(SelfPackageRunOutputMedia(url=normalized, kind=kind))  # type: ignore[arg-type]

    def _walk(value: Any, hint: Any = None) -> None:
        if isinstance(value, str):
            _add(value, hint)
        elif isinstance(value, list):
            for entry in value:
                _walk(entry, hint)
        elif isinstance(value, dict):
            next_hint = value.get("kind") or value.get("type") or hint
            if isinstance(value.get("url"), str):
                _add(value["url"], next_hint)
            if hint in ("image", "video", "audio") and isinstance(value.get("previewUrl"), str):
                _add(value["previewUrl"], hint)
            locator = value.get("locator")
            if isinstance(locator, dict) and locator.get("type") == "url" and isinstance(locator.get("value"), str):
                _add(locator["value"], next_hint)
            for key, child in value.items():
                if key in ("url", "previewUrl", "locator"):
                    continue
                if key in _VIDEO_HINT_KEYS:
                    child_hint = "video"
                elif key == "result" and result_is_video:
                    child_hint = "video"
                elif key in ("value", "items", "media"):
                    child_hint = next_hint
                else:
                    child_hint = None
                _walk(child, child_hint)

    _walk(root)
    return found
