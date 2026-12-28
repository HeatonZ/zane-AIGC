"""Code scene package discovery, single-tx credit runs, Bun worker mediation, and archive read service."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import nullcontext, suppress
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time
from typing import TYPE_CHECKING, Any
import uuid

from backend.contracts.registry import OperationResult
from backend.core.errors import ApiError, redact_error_text
from backend.core.error_text import sanitize_package_error_text
from backend.core.logging import log
from backend.core.pagination import decode_cursor, encode_cursor
from backend.core.security import EpisodeChildAdmission, Principal, resolve_contained_path
from backend.domains.credits.units import from_units, to_units
from backend.js_worker.client import BunJsWorkerClient, WorkerCallbacks

from .models import (
    AdminPackageChildRunSummary,
    AdminPackageRunBadge,
    AdminPackageRunDetailResponse,
    AdminPackageRunField,
    AdminPackageRunListResponse,
    AdminPackageRunSection,
    AdminPackageRunSummary,
    AdminPackageRunView,
    ArchiveKind,
    CodePackageListResponse,
    CodePackageMutationResponse,
    CodePackageRunListResponse,
    CodePackageRunResponse,
    CodePackageSummary,
    ExecutorEntryModel,
    LegacyArchiveItem,
    LegacyArchiveListResponse,
    PackageKvReadResponse,
    RunTaskHookRequest,
    RunTaskHookResponse,
    SelfPackageDetailResponse,
    SelfPackagePrepareRequest,
    SelfPackagePrepareResponse,
    SelfPackageRunDetailResponse,
    SelfPackageRunInputsResponse,
    SelfPackageRunListCompatResponse,
    SelfPackageRunOutputItem,
    SelfPackageRunOutputMedia,
    SelfPackageRunOutputsResponse,
    SelfPackageRunSummaryItem,
    SelfPackageStateResponse,
    StartPackageRunRequest,
    UpdatePackageConfigRequest,
)
from .repo import PackageRepository, StoredLegacyArchive, StoredPackageConfig, StoredPackageKv, StoredPackageRun
from .creation_authorization import CreationAuthorization, SNAPSHOT_KEY
from .extensions import ExtensionRegistry, get_default_extension_registry, get_legacy_action_labels
from .extensions.contract import OutcomeEvidence
from .input_validation import (
    safe_package_error_details,
    resolve_action_required_keys,
    validate_package_inputs,
    validate_package_worker_output,
)

if TYPE_CHECKING:
    from .creation_fence import CreationFence

_PKG_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_KV_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")
_VALID_ARCHIVE_KINDS: frozenset[str] = frozenset({"package", "package_version", "package_run", "legacy_run"})
MAX_STORE_VALUE_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class LoadedPackageManifest:
    package_id: str
    title: str
    version: str
    summary: str
    description: str
    entry_path: Path
    executors: list[dict[str, str]]
    inputs: list[dict[str, Any]]
    pricing: dict[str, Any]
    presentation: dict[str, Any]
    admin_runs: dict[str, Any]
    mcp: dict[str, Any]
    has_task_hooks: bool
    loaded_at: str
    # Manifest-declared result contract; empty for every package that declares none.
    outputs: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PackageExecution:
    package_id: str
    package_run_id: str | None
    principal: Principal | None
    owner_user_id: str | None
    episode_child_admission: EpisodeChildAdmission | None = None
    release_parent_permit: object | None = None
    is_cancel_requested: Callable[[], bool] | None = None


@dataclass(slots=True)
class EpisodeWriteFence:
    """One existing private ledger; revision advances only on this operation's accepted writes."""
    shard: str
    series_shard: str
    episode_key: str
    revision: int
    reauthorize: Callable[[], Awaitable[Principal]]
    retake_segment: str | None = None


def _as_creation_fence(fence: EpisodeWriteFence | CreationFence | None) -> CreationFence | None:
    if fence is None or getattr(fence, "is_creation_fence", None) is not True:
        return None
    return fence  # type: ignore[return-value]


SceneRunBridgeFn = Callable[[dict[str, str], dict[str, Any], PackageExecution], Awaitable[dict[str, Any]]]
AssetSaveBridgeFn = Callable[[Any, Any, PackageExecution], Awaitable[dict[str, Any]]]
PackageExportFn = Callable[[Any, PackageExecution], Awaitable[dict[str, Any]]]
PackageExportReadFn = Callable[..., Awaitable[OperationResult]]
ChildRunsReaderFn = Callable[[str], Awaitable[list[dict[str, Any]]]]

_PACKAGE_TIMEOUT_SECONDS = 2400.0
_HOOK_TIMEOUT_SECONDS = 30.0
# The runner owns the first timeout so abort() and structured cleanup happen in JS;
# the Python-side process timeout must outlive it by a small fixed buffer.
_JS_WORKER_TIMEOUT_BUFFER_SECONDS = 5.0
_LEASE_TTL_SECONDS = 60
_LEASE_HEARTBEAT_SECONDS = 10
_ORPHAN_SWEEP_INTERVAL_SECONDS = 60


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
) -> str:
    snap = snapshot if isinstance(snapshot, dict) else {}
    explicit = str(snap.get("title") or "").strip()
    if explicit and explicit != package_id:
        return explicit[:200]
    inputs = snap.get("inputs") if isinstance(snap.get("inputs"), dict) else {}
    series = str(inputs.get("series") or "").strip()
    episode_no = str(inputs.get("episode_no") or "").strip()
    segment = str(inputs.get("segment") or "").strip()
    action = str(inputs.get("action") or "").strip()
    labels = get_legacy_action_labels() if action_labels is None else action_labels
    action_label = labels.get(action, action)
    if series:
        head = f"{series} 第{episode_no}集" if episode_no else series
        tail_parts = [p for p in (segment, action_label) if p]
        if tail_parts:
            return f"{head} · {' '.join(tail_parts)}"[:200]
        return head[:200]
    if action_label and fallback:
        return f"{fallback} · {action_label}"[:200]
    return (fallback or explicit or package_id)[:200]


def _to_run_response(
    r: StoredPackageRun, *, billable: bool, title: str = "", action_labels: Mapping[str, str] | None = None
) -> CodePackageRunResponse:
    stage = r.status if r.status in ("completed", "failed") else "running"
    resolved_title = _derive_package_run_title(
        r.snapshot,
        package_id=r.package_id,
        fallback=title or r.package_id,
        action_labels=action_labels,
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
    row: StoredPackageRun, *, fallback_title: str, action_labels: Mapping[str, str] | None = None
) -> AdminPackageRunView:
    snap = row.snapshot if isinstance(row.snapshot, dict) else {}
    inputs = snap.get("inputs") if isinstance(snap.get("inputs"), dict) else {}
    title = _derive_package_run_title(
        snap, package_id=row.package_id, fallback=fallback_title, action_labels=action_labels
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


class CodePackageService:
    """Manages disk code scene packages executed in isolated Bun JS Workers."""

    def __init__(
        self,
        repo: PackageRepository,
        *,
        packages_root: Path | None = None,
        js_worker: BunJsWorkerClient | None = None,
        scene_runner: SceneRunBridgeFn | None = None,
        asset_saver: AssetSaveBridgeFn | None = None,
        export_writer: PackageExportFn | None = None,
        export_reader: PackageExportReadFn | None = None,
        child_runs_reader: ChildRunsReaderFn | None = None,
        clock: Callable[[], datetime] | None = None,
        admission_gate: Any | None = None,
        generation_id: str | None = None,
        extensions: ExtensionRegistry | None = None,
    ) -> None:
        self._repo = repo
        self._extensions = extensions if extensions is not None else get_default_extension_registry()
        self._action_labels: dict[str, str] = _merge_action_labels(self._extensions)
        self._packages_root = packages_root.resolve() if packages_root is not None else None
        self._worker = js_worker or BunJsWorkerClient()
        self._scene_runner = scene_runner
        self._asset_saver = asset_saver
        self._export_writer = export_writer
        self._export_reader = export_reader
        self._child_runs_reader = child_runs_reader
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._manifests: dict[str, LoadedPackageManifest] = {}
        self._active_tasks: dict[str, asyncio.Task[CodePackageRunResponse]] = {}
        self._cancel_reasons: dict[str, str] = {}
        self._lease_owner = f"pkg-{uuid.uuid4().hex}"
        self._generation_id = generation_id
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._last_orphan_sweep = 0.0
        self._orphan_lock = asyncio.Lock()
        self._admission_gate = admission_gate
        if self._packages_root is not None:
            self.reload_all()

    async def recover_orphaned_runs(self) -> int:
        """Fail and refund `running` runs whose DB lease has expired (or has no lease) and are not local tasks."""
        recovered = 0
        after_at: str | None = None
        after_id: str | None = None
        while True:
            rows = await self._repo.list_expired_package_runs(
                limit=100, after_created_at=after_at, after_package_run_id=after_id
            )
            if not rows:
                break
            page = rows[:100]
            after_at = page[-1].created_at
            after_id = page[-1].package_run_id
            for row in page:
                if row.package_run_id in self._active_tasks:
                    continue
                # A fenced parent may have an ambiguous child receipt after shutdown. Only
                # reconcile that original run; generic restart cleanup must not refund it.
                if row.snapshot.get("releaseAdmissionGuard") is True:
                    continue
                snap = deepcopy(row.snapshot) if isinstance(row.snapshot, dict) else {}
                cancelled = row.cancel_requested_at is not None
                reason = row.cancel_reason or "user_cancelled"
                snap["error"] = (
                    {"code": "PACKAGE_RUN_CANCELLED", "message": reason}
                    if cancelled
                    else {
                        "code": "PACKAGE_INTERRUPTED_ON_RESTART",
                        "message": "服务重启导致场景包运行中断，预扣积分已退回，可重新发起。",
                    }
                )
                fin = await self._repo.finalize_package_run(
                    row.package_run_id,
                    status="failed",
                    billable=row.max_reserved_credits > 0,
                    actual_charged_credits=0,
                    snapshot=snap,
                )
                if fin.status != "failed":
                    continue
                recovered += 1
                log(
                    "warn",
                    "package.run.cancelled" if cancelled else "package.run.orphan_recovered",
                    packageId=row.package_id,
                    packageRunId=row.package_run_id,
                    reason=reason if cancelled else None,
                    refundedCredits=row.max_reserved_credits,
                )
            if len(page) < 100:
                break
        return recovered

    async def _ensure_orphans_recovered(self) -> None:
        now = time.monotonic()
        if self._last_orphan_sweep != 0.0 and (now - self._last_orphan_sweep) < _ORPHAN_SWEEP_INTERVAL_SECONDS:
            return
        async with self._orphan_lock:
            now = time.monotonic()
            if self._last_orphan_sweep != 0.0 and (now - self._last_orphan_sweep) < _ORPHAN_SWEEP_INTERVAL_SECONDS:
                return
            await self.recover_orphaned_runs()
            self._last_orphan_sweep = time.monotonic()

    async def _heartbeat_once(self) -> int:
        ids = [
            run_id for run_id, task in list(self._active_tasks.items())
            if not task.done()
        ]
        if not ids:
            return 0
        renewed = await self._repo.renew_package_run_leases(
            lease_owner=self._lease_owner,
            package_run_ids=ids,
            lease_ttl_seconds=_LEASE_TTL_SECONDS,
        )
        requested = await self._repo.list_cancel_requested_package_runs(
            lease_owner=self._lease_owner,
            package_run_ids=ids,
        )
        for row in requested:
            run_id = row.package_run_id
            task = self._active_tasks.get(run_id)
            if task is None or task.done() or run_id in self._cancel_reasons:
                continue
            self._cancel_reasons[run_id] = row.cancel_reason or "user_cancelled"
            task.cancel()
        return renewed

    async def _lease_heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(_LEASE_HEARTBEAT_SECONDS)
            try:
                await self._heartbeat_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log("warn", "package.lease.renew_failed", errorType=type(exc).__name__, error=str(exc)[:300])

    def _ensure_heartbeat_task(self) -> None:
        if self._heartbeat_task is not None and not self._heartbeat_task.done():
            return
        self._heartbeat_task = asyncio.create_task(self._lease_heartbeat_loop(), name="pkg-lease-heartbeat")

    def in_flight_run_count(self) -> int:
        """Count live package tasks owned by this generation (asyncMode and shielded sync share the registry)."""
        return sum(1 for task in tuple(self._active_tasks.values()) if not task.done())

    async def shutdown(self) -> None:
        """Stop the lease heartbeat loop; idempotent and safe when it never started."""
        task = self._heartbeat_task
        self._heartbeat_task = None
        if task is None or task.done():
            return
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    def _now_iso(self) -> str:
        return self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    @property
    def packages_root(self) -> Path | None:
        return self._packages_root

    def _load_manifest_from_root(self, root: Path, pkg_id: str) -> LoadedPackageManifest | None:
        if not _PKG_ID_RE.fullmatch(pkg_id):
            raise ApiError(400, "INVALID_PACKAGE_ID", "场景包 ID 格式无效")
        pkg_dir = resolve_contained_path(root, pkg_id)
        pkg_json_path = pkg_dir / "package.json"
        if not pkg_json_path.is_file():
            return None
        raw_doc = json.loads(pkg_json_path.read_text(encoding="utf-8"))
        spec = raw_doc.get("zaneScenePackage") if isinstance(raw_doc, dict) else None
        if not isinstance(spec, dict):
            return None
        title = str(spec.get("title") or pkg_id).strip()
        version = str(spec.get("version") or "0.0.0").strip()
        entry_rel = str(spec.get("entry") or "index.mjs").strip()
        entry_path = resolve_contained_path(pkg_dir, entry_rel)
        if not entry_path.is_file():
            raise ApiError(500, "PACKAGE_ENTRY_MISSING", f"场景包入口文件不存在: {entry_rel}")

        executors: list[dict[str, str]] = []
        raw_execs = spec.get("executors")
        if isinstance(raw_execs, list):
            for idx, item in enumerate(raw_execs):
                if isinstance(item, dict) and item.get("sceneId") and item.get("versionId"):
                    executors.append(
                        {
                            "key": str(item.get("key") or f"scene_{idx}"),
                            "sceneId": str(item["sceneId"]),
                            "versionId": str(item["versionId"]),
                        }
                    )
        elif isinstance(spec.get("executor"), dict):
            ex = spec["executor"]
            if ex.get("sceneId") and ex.get("versionId"):
                executors.append({"key": "default", "sceneId": str(ex["sceneId"]), "versionId": str(ex["versionId"])})

        inputs = [deepcopy(i) for i in (spec.get("inputs") or []) if isinstance(i, dict)]
        outputs = [deepcopy(o) for o in (spec.get("outputs") or []) if isinstance(o, dict)]
        pricing = deepcopy(spec.get("pricing")) if isinstance(spec.get("pricing"), dict) else {}
        presentation = deepcopy(spec.get("presentation")) if isinstance(spec.get("presentation"), dict) else {}
        admin_runs = deepcopy(spec.get("adminRuns")) if isinstance(spec.get("adminRuns"), dict) else {}
        mcp = deepcopy(spec.get("mcp")) if isinstance(spec.get("mcp"), dict) else {}
        return LoadedPackageManifest(
            package_id=pkg_id,
            title=title,
            version=version,
            summary=str(spec.get("summary") or "")[:200],
            description=str(spec.get("description") or "")[:4000],
            entry_path=entry_path,
            executors=executors,
            inputs=inputs,
            pricing=pricing,
            presentation=presentation,
            admin_runs=admin_runs,
            mcp=mcp,
            has_task_hooks=bool(spec.get("executionPolicy")),
            loaded_at=self._now_iso(),
            outputs=outputs,
        )

    def _load_one_manifest(self, pkg_id: str) -> LoadedPackageManifest | None:
        if self._packages_root is None or not self._packages_root.is_dir():
            return None
        return self._load_manifest_from_root(self._packages_root, pkg_id)

    def validate_packages_root(self, new_root: Path) -> dict[str, LoadedPackageManifest]:
        """Validate all scene package manifests under ``new_root`` without mutating live state."""
        resolved = new_root.resolve()
        if not resolved.is_dir():
            raise ApiError(400, "PACKAGES_ROOT_MISSING", f"场景包目录不存在: {resolved}")
        loaded: dict[str, LoadedPackageManifest] = {}
        for child in sorted(resolved.iterdir(), key=lambda p: p.name):
            if not child.is_dir() or not _PKG_ID_RE.fullmatch(child.name):
                continue
            man = self._load_manifest_from_root(resolved, child.name)
            if man is not None:
                loaded[child.name] = man
        return loaded

    def swap_packages_root(
        self,
        new_root: Path,
        *,
        manifests: dict[str, LoadedPackageManifest] | None = None,
    ) -> list[LoadedPackageManifest]:
        """Atomically switch ``_packages_root`` and ``_manifests`` to a validated root."""
        resolved = new_root.resolve()
        loaded = manifests if manifests is not None else self.validate_packages_root(resolved)
        self._packages_root = resolved
        self._manifests = loaded
        setter = getattr(self._worker, "set_file_access_root", None)
        if callable(setter):
            setter(resolved)
        return list(loaded.values())

    def reload_all(self) -> list[LoadedPackageManifest]:
        if self._packages_root is None or not self._packages_root.is_dir():
            self._manifests.clear()
            return []
        loaded = self.validate_packages_root(self._packages_root)
        self._manifests = loaded
        return list(loaded.values())

    def _uses_user_state(self, package_id: str) -> bool:
        contract = self._extensions.for_package(package_id)
        return contract is not None and contract.user_state

    def _effective_summary(self, man: LoadedPackageManifest, cfg: StoredPackageConfig | None) -> CodePackageSummary:
        ov = cfg.config if cfg is not None else {}
        enabled = bool(ov.get("enabled", True))
        if isinstance(ov.get("executors"), list):
            saved_execs = list(ov["executors"])
            saved_keys = {str(e.get("key") or "") for e in saved_execs if isinstance(e, dict)}
            missing_manifest = [deepcopy(e) for e in man.executors if str(e.get("key") or "") not in saved_keys]
            raw_execs = saved_execs + missing_manifest
        else:
            raw_execs = man.executors
        execs = [ExecutorEntryModel.model_validate(e) for e in raw_execs]
        pricing = deepcopy(ov["pricing"]) if isinstance(ov.get("pricing"), dict) else deepcopy(man.pricing)
        pres = deepcopy(ov["presentation"]) if isinstance(ov.get("presentation"), dict) else deepcopy(man.presentation)
        # Older saved layouts fully replace the shipped layout. Repair only missing
        # fields on the projection; do not rewrite the operator's custom settings.
        contract = self._extensions.for_package(man.package_id)
        if (contract is not None and contract.presentation_repair is not None
                and isinstance(ov.get("presentation"), dict)):
            contract.presentation_repair(pres)
        rev = cfg.revision if cfg is not None else 0
        single_exec = (
            {"sceneId": execs[0].sceneId, "versionId": execs[0].versionId}
            if len(execs) == 1
            else (
                {"sceneId": str(ov["executor"]["sceneId"]), "versionId": str(ov["executor"]["versionId"])}
                if isinstance(ov.get("executor"), dict) and ov["executor"].get("sceneId") and ov["executor"].get("versionId")
                else None
            )
        )
        man_executor = (
            {"sceneId": man.executors[0]["sceneId"], "versionId": man.executors[0]["versionId"]}
            if len(man.executors) == 1
            else None
        )
        manifest_view: dict[str, Any] = {
            "title": man.title,
            "version": man.version,
            "entry": man.entry_path.name,
            "inputs": deepcopy(man.inputs),
            "executors": deepcopy(man.executors),
            **({"executor": man_executor} if man_executor is not None else {}),
            **({"adminRuns": deepcopy(man.admin_runs)} if man.admin_runs else {}),
            **({"mcp": deepcopy(man.mcp)} if man.mcp else {}),
        }
        config_view: dict[str, Any] = {
            "revision": rev,
            "enabled": enabled,
            "executor": single_exec,
            "executors": [e.model_dump(mode="json") for e in execs],
            "inputs": deepcopy(ov.get("inputs") or []),
            "presentation": pres,
            "pricing": pricing,
        }
        return CodePackageSummary(
            packageId=man.package_id,
            title=man.title,
            version=man.version,
            summary=man.summary,
            description=man.description,
            enabled=enabled,
            status="ok" if enabled else "disabled",
            directory=man.package_id,
            entryPath=man.entry_path.name,
            revision=rev,
            executor=single_exec,
            executors=execs,
            inputs=deepcopy(man.inputs),
            pricing=pricing,
            presentation=pres,
            adminRuns=deepcopy(man.admin_runs),
            mcp=deepcopy(man.mcp),
            manifest=manifest_view,
            config=config_view,
            hasTaskHooks=man.has_task_hooks,
            loadedAt=man.loaded_at,
        )

    def _require_manifest(self, package_id: str) -> LoadedPackageManifest:
        man = self._manifests.get(package_id)
        if man is None:
            man = self._load_one_manifest(package_id)
            if man is not None:
                self._manifests[package_id] = man
        if man is None:
            raise ApiError(404, "PACKAGE_NOT_FOUND", f"场景包不存在: {package_id}")
        return man

    @staticmethod
    def _authorize_package(principal: Principal | None, package_id: str) -> None:
        if principal is not None and principal.role != "admin" and package_id not in principal.package_ids:
            raise ApiError(403, "PACKAGE_ACCESS_DENIED", "当前账号未被授权使用该场景包")

    def loaded_package_ids(self) -> list[str]:
        return sorted(self._manifests.keys())
    async def require_bindable_package(self, package_id: str) -> None:
        man = self._require_manifest(package_id)
        cfg = await self._repo.get_config(package_id)
        summ = self._effective_summary(man, cfg)
        if not summ.enabled:
            raise ApiError(409, "PACKAGE_DISABLED", f"该场景包已禁用，无法绑定卡密: {package_id}")

    async def list_admin_packages(self) -> CodePackageListResponse:
        configs = await self._repo.list_configs()
        items = [
            self._effective_summary(man, configs.get(pid))
            for pid, man in sorted(self._manifests.items())
        ]
        return CodePackageListResponse(packages=items, codePackages=items)

    async def get_authorized_package_summary(self, principal: Principal, package_id: str) -> CodePackageSummary:
        self._authorize_package(principal, package_id)
        man = self._require_manifest(package_id)
        cfg = await self._repo.get_config(package_id)
        summ = self._effective_summary(man, cfg)
        if not summ.enabled:
            raise ApiError(404, "PACKAGE_NOT_FOUND", f"场景包未启用或不存在: {package_id}")
        return summ

    async def list_self_packages(self, principal: Principal) -> CodePackageListResponse:
        configs = await self._repo.list_configs()
        items: list[CodePackageSummary] = []
        for pid, man in sorted(self._manifests.items()):
            if principal.role != "admin" and pid not in principal.package_ids:
                continue
            summ = self._effective_summary(man, configs.get(pid))
            if summ.enabled:
                items.append(summ)
        return CodePackageListResponse(packages=items, codePackages=items)

    async def update_config(self, package_id: str, req: UpdatePackageConfigRequest) -> CodePackageMutationResponse:
        man = self._require_manifest(package_id)
        existing = await self._repo.get_config(package_id)
        prev = existing.config if existing is not None else {}
        cfg_payload: dict[str, Any] = deepcopy(prev)
        cfg_payload["enabled"] = req.enabled
        if req.executors is not None:
            cfg_payload["executors"] = [e.model_dump(mode="json") for e in req.executors]
        elif isinstance(req.executor, dict) and req.executor.get("sceneId") and req.executor.get("versionId"):
            entry = ExecutorEntryModel(
                key="default",
                sceneId=str(req.executor["sceneId"]),
                versionId=str(req.executor["versionId"]),
            )
            cfg_payload["executors"] = [entry.model_dump(mode="json")]
        if req.executor is None and "executor" in req.model_fields_set:
            cfg_payload["executor"] = None
        elif isinstance(req.executor, dict):
            cfg_payload["executor"] = deepcopy(req.executor)
        if req.inputs is not None:
            cfg_payload["inputs"] = deepcopy(req.inputs)
        if req.pricing is not None:
            cfg_payload["pricing"] = deepcopy(req.pricing)
        if req.presentation is not None:
            cfg_payload["presentation"] = deepcopy(req.presentation)
        saved = await self._repo.upsert_config(package_id, expected_revision=req.revision, config=cfg_payload)
        summ = self._effective_summary(man, saved)
        return CodePackageMutationResponse(**summ.model_dump(), package=summ)

    async def reload_package(self, package_id: str) -> CodePackageMutationResponse:
        man = self._load_one_manifest(package_id)
        if man is None:
            raise ApiError(404, "PACKAGE_NOT_FOUND", f"场景包不存在: {package_id}")
        self._manifests[package_id] = man
        cfg = await self._repo.get_config(package_id)
        summ = self._effective_summary(man, cfg)
        return CodePackageMutationResponse(**summ.model_dump(), package=summ)

    def _build_worker_callbacks(
        self,
        *,
        package_id: str,
        executors: list[dict[str, str]],
        execution: PackageExecution,
        is_private_workbench: bool,
        pricing: dict[str, Any],
        logs: list[dict[str, Any]],
        charged_acc: list[int],
        episode_fence: EpisodeWriteFence | CreationFence | None = None,
    ) -> WorkerCallbacks:
        exec_by_key = {e["key"]: e for e in executors}
        creation = _as_creation_fence(episode_fence)
        contract = self._extensions.for_package(package_id)
        if creation and (not (contract and contract.creation_fence) or creation.owner_id != execution.owner_user_id):
            raise ApiError(403, "EPISODE_SCOPE_REQUIRED", "新建目标归属错误")

        async def scene_run(payload: dict[str, Any]) -> dict[str, Any]:
            if creation:
                raise ApiError(403, "EPISODE_SCOPE_REQUIRED", "新建档案不得执行生成、素材或导出")
            key = str(payload.get("scene") or (executors[0]["key"] if executors else ""))
            entry = exec_by_key.get(key)
            if entry is None:
                raise ApiError(400, "PACKAGE_SCENE_NOT_DECLARED", f"场景键未在包中声明: {key}")
            if self._scene_runner is None:
                raise ApiError(503, "SCENE_HOST_UNAVAILABLE", "场景运行宿主未装配")
            if episode_fence:
                await checked_row(episode_fence.shard)
            res = await self._scene_runner(entry, payload, execution)
            if res.get("status") == "completed":
                charged_acc[0] = _planned_pricing_units(pricing)
            return res

        async def asset_save(name_or_input: Any, media_val: Any) -> dict[str, Any]:
            if creation:
                raise ApiError(403, "EPISODE_SCOPE_REQUIRED", "新建档案不得执行生成、素材或导出")
            if self._asset_saver is None:
                raise ApiError(503, "ASSET_HOST_UNAVAILABLE", "素材保存宿主未装配")
            if episode_fence:
                await checked_row(episode_fence.shard)
            return await self._asset_saver(name_or_input, media_val, execution)

        async def export_plan(plan: Any) -> dict[str, Any]:
            if creation:
                raise ApiError(403, "EPISODE_SCOPE_REQUIRED", "新建档案不得执行生成、素材或导出")
            if self._export_writer is None:
                raise ApiError(503, "LOCAL_EXPORT_DISABLED", "场景包导出宿主未装配")
            if episode_fence:
                await checked_row(episode_fence.shard)
            return await self._export_writer(plan, execution)

        async def checked_row(key: str) -> StoredPackageKv | None:
            if episode_fence:
                # Admission does not permanently grant a queued job access to a revoked card.
                await episode_fence.reauthorize()
            if episode_fence and key not in (episode_fence.shard, episode_fence.series_shard, "episode-state"):
                raise ApiError(403, "EPISODE_SCOPE_REQUIRED", "该操作只能访问所选分集")
            storage_key = _resolve_store_key(
                is_private=is_private_workbench,
                owner_user_id=execution.owner_user_id,
                key=key,
            )
            row = await self._repo.kv_get(package_id, storage_key)
            if episode_fence and key == episode_fence.shard:
                if (not row or row.revision != episode_fence.revision or not isinstance(row.value, dict)
                    or row.value.get("deleted") or row.value.get("key") != episode_fence.episode_key):
                    raise ApiError(409, "EPISODE_REVISION_CHANGED", "目标分集已变更")
            return row

        async def store_get(key: str) -> dict[str, Any] | None:
            if creation:
                return await creation.get(key)
            row = await checked_row(key)
            return {"value": row.value, "revision": row.revision} if row else None

        async def store_set(key: str, value: Any, opts: dict[str, Any]) -> dict[str, Any]:
            if creation:
                return await creation.set(key, value, opts)
            if episode_fence:
                if key not in (episode_fence.shard, "episode-state"):
                    raise ApiError(403, "EPISODE_SCOPE_REQUIRED", "不可改动其他分集或剧集")
                row = await checked_row(key)
                if not row or opts.get("expectedRevision") != row.revision:
                    raise ApiError(409, "EPISODE_REVISION_CHANGED", "分集或目录已变更")
                if key == "episode-state":
                    authoritative = await checked_row(episode_fence.shard)
                    existing = row.value.get("episodes", {}) if isinstance(row.value, dict) else {}
                    updated = value.get("episodes", {}) if isinstance(value, dict) else {}
                    target = episode_fence.episode_key
                    if target not in existing or not isinstance(updated.get(target), dict) or updated[target].get("key") != target:
                        raise ApiError(409, "EPISODE_REVISION_CHANGED", "分集目录已变更")
                    value = {**row.value, "episodes": {**existing, target: updated[target]}}
                elif not isinstance(value, dict) or value.get("key") != episode_fence.episode_key or value.get("deleted"):
                    raise ApiError(409, "EPISODE_REVISION_CHANGED", "不能新建或删除目标分集")
                if episode_fence.retake_segment is not None:
                    # Native state compaction is broader than one shot. A retake
                    # may only add the candidate list to the chosen segment.
                    if key == "episode-state":
                        current_entry = existing[target]
                        if not isinstance(current_entry, dict) or authoritative is None:
                            raise ApiError(409, "EPISODE_REVISION_CHANGED", "未确认原分集目录")
                        value = {**row.value, "episodes": {**existing, target: _retake_candidates_only(
                            current_entry, updated[target], episode_fence.retake_segment, index_source=authoritative.value,
                        )}}
                    else:
                        value = _retake_candidates_only(row.value, value, episode_fence.retake_segment)
            storage_key = _resolve_store_key(
                is_private=is_private_workbench,
                owner_user_id=execution.owner_user_id,
                key=key,
            )
            serialized = json.dumps(value, ensure_ascii=False)
            if len(serialized.encode("utf-8")) > MAX_STORE_VALUE_BYTES:
                raise ApiError(400, "PACKAGE_STORE_TOO_LARGE", "存储值超过 4 MiB 限制")
            exp = opts.get("expectedRevision")
            saved = await self._repo.kv_set(
                package_id,
                storage_key,
                value=value,
                expected_revision=int(exp) if exp is not None else None,
            )
            if episode_fence and key == episode_fence.shard:
                episode_fence.revision = saved.revision
            return {"revision": saved.revision}

        async def on_log(level: str, message: str, fields: dict[str, Any]) -> None:
            if len(logs) < 200:
                logs.append({"level": level, "message": message[:2048], "fields": deepcopy(fields)})

        return WorkerCallbacks(
            scene_run=scene_run,
            asset_save=asset_save,
            store_get=store_get,
            store_set=store_set,
            log=on_log,
            local_export=export_plan,
        )

    async def start_run(
        self,
        package_id: str,
        req: StartPackageRunRequest,
        *,
        principal: Principal | None,
        enforce_package_acl: bool,
        operator_audit: dict[str, str] | None = None,
        episode_fence: EpisodeWriteFence | CreationFence | None = None,
        enforce_input_contract: bool = False,
    ) -> CodePackageRunResponse:
        """Start one package run.

        `enforce_input_contract=True` is set by the two external entry paths only (user/admin
        HTTP start routes and the package MCP `tools/call` dispatch), so both reject the same
        payload with the same `PACKAGE_INPUT_INVALID` envelope. Internal callers that build
        inputs from an owned ledger (operator flows, worker harnesses, tests) stay as they are;
        see backend/domains/packages/input_validation.py for what the contract checks.
        """
        preparation = self._admission_gate.preparation() if self._admission_gate is not None else nullcontext()
        async with preparation:
            return await self._start_run(
                package_id, req, principal=principal, enforce_package_acl=enforce_package_acl,
                operator_audit=operator_audit, episode_fence=episode_fence,
                enforce_input_contract=enforce_input_contract,
            )

    async def _start_run(
        self, package_id: str, req: StartPackageRunRequest, *,
        principal: Principal | None, enforce_package_acl: bool,
        operator_audit: dict[str, str] | None, episode_fence: EpisodeWriteFence | CreationFence | None,
        enforce_input_contract: bool = False,
    ) -> CodePackageRunResponse:
        man = self._require_manifest(package_id)
        if enforce_package_acl:
            self._authorize_package(principal, package_id)
        cfg = await self._repo.get_config(package_id)
        summ = self._effective_summary(man, cfg)
        if not summ.enabled:
            raise ApiError(409, "PACKAGE_DISABLED", "该场景包已禁用")

        audit_fields = {"operatorAction": deepcopy(operator_audit)} if operator_audit is not None else {}
        if (episode_fence is None) != (operator_audit is None):
            raise ApiError(400, "EPISODE_SCOPE_REQUIRED", "缺少明确的管理操作目标")
        if episode_fence is not None and not package_id:
            raise ApiError(403, "EPISODE_SCOPE_REQUIRED", "缺少声明的业务包 id")
        pkg_run_id = req.packageRunId.strip() or uuid.uuid4().hex
        if not _PKG_ID_RE.fullmatch(pkg_run_id):
            raise ApiError(400, "INVALID_REQUEST", "packageRunId 格式无效")
        merged_inputs = deepcopy(req.inputValues) if isinstance(req.inputValues, dict) else {}
        merged_inputs.update(deepcopy(req.inputs))
        if req.action and "action" not in merged_inputs:
            merged_inputs["action"] = req.action
        if enforce_input_contract:
            # Reject before anything is created: no run row, no credit reservation, no worker.
            # Required is action-scoped so an action that never accepts a form field is not
            # forced to send it (manifest `required` is form-level, the action catalog decides).
            contract = self._extensions.for_package(package_id)
            policy = contract.input_compatibility if contract is not None else None
            required_keys = resolve_action_required_keys(summ, merged_inputs.get("action"), policy=policy)
            merged_inputs = validate_package_inputs(
                package_id, man.inputs, merged_inputs, required_keys=required_keys, policy=policy
            )

        # Orphan recovery can finalize/refund DB rows; even this maintenance write
        # must follow external input admission.
        await self._ensure_orphans_recovered()

        # Admins (including the fixed local-owner in single-tenant local mode) have
        # unlimited credits and are exempt from package billing/reservation.
        billable = principal is not None and getattr(principal, "role", None) != "admin"
        creation = _as_creation_fence(episode_fence)
        creation_authorization: CreationAuthorization | None = None
        if creation is not None:
            # This fence denies every asset, child, export and other write.
            contract = self._extensions.for_package(package_id)
            creation_authorization = creation.authorization_descriptor()
            if (not isinstance(creation_authorization, CreationAuthorization)
                    or not (contract and contract.creation_fence)
                    or principal is None or principal.user_id != creation.owner_id
                    or creation_authorization.package_id != package_id
                    or creation_authorization.owner_id != creation.owner_id
                    or creation_authorization.action != creation.action
                    or not operator_audit
                    or operator_audit.get("action") != creation_authorization.action
                    or merged_inputs.get("action") != creation_authorization.action
                    or creation_authorization.free is not True):
                raise ApiError(403, "EPISODE_SCOPE_REQUIRED", "免费新建操作必须明确限定归属及动作")
            billable = False
        owner_id = principal.user_id if principal is not None else None
        is_private = self._uses_user_state(package_id) or _is_private_workbench(summ.presentation)
        planned_units = _planned_pricing_units(summ.pricing)
        reserved_units = max(req.maxReservedCreditsUnits, planned_units) if billable else 0
        executors = [e.model_dump(mode="json") for e in summ.executors]

        run_title = _derive_package_run_title(
            {"inputs": merged_inputs},
            package_id=package_id,
            fallback=man.title or package_id,
            action_labels=self._action_labels,
        )
        if episode_fence:
            await episode_fence.reauthorize()
        admission = self._admission_gate
        created = await self._repo.create_package_run(
            package_run_id=pkg_run_id,
            package_id=package_id,
            owner_user_id=owner_id,
            billable=billable,
            max_reserved_credits=reserved_units,
            snapshot={
                **audit_fields, "title": run_title, "inputs": deepcopy(merged_inputs), "logs": [],
                **({SNAPSHOT_KEY: creation_authorization.to_snapshot()}
                   if creation_authorization is not None else {}),
                # Persist before starting the worker: a successor may boot after our writer session is lost.
                **({"releaseAdmissionGuard": True} if admission is not None else {}),
            },
            lease_owner=self._lease_owner,
            lease_ttl_seconds=_LEASE_TTL_SECONDS,
            generation_id=self._generation_id,
        )
        self._ensure_heartbeat_task()
        logs: list[dict[str, Any]] = []
        charged_acc = [0]
        log(
            "info",
            "package.run.started",
            packageId=package_id,
            packageRunId=pkg_run_id,
            billable=billable,
            asyncMode=bool(req.asyncMode),
            executorCount=len(executors),
            reservedCredits=reserved_units,
        )
        permit = admission.register_parent(pkg_run_id, owner_id) if admission is not None else None
        try:
            cb = self._build_worker_callbacks(
                package_id=package_id,
                executors=executors,
                execution=PackageExecution(package_id, pkg_run_id, principal, owner_id,
                    EpisodeChildAdmission(
                        owner_id, pkg_run_id, operator_audit["episodeRef"], operator_audit["actorUserId"],
                        episode_fence.reauthorize, package_id,
                    ) if episode_fence and operator_audit and owner_id else None,
                    release_parent_permit=permit,
                    is_cancel_requested=lambda: pkg_run_id in self._cancel_reasons,
                ),
                is_private_workbench=is_private,
                pricing=summ.pricing,
                logs=logs,
                charged_acc=charged_acc,
                episode_fence=episode_fence,
            )
        except BaseException:
            if admission is not None:
                admission.release_parent(permit)
            raise

        initial_episode_revision = episode_fence.revision if episode_fence is not None else 0

        async def _execute_background() -> CodePackageRunResponse:
            try:
                if episode_fence:
                    await episode_fence.reauthorize()
                out = await self._worker.invoke(
                    "run_package",
                    {
                        "packageId": package_id,
                        "packageRunId": pkg_run_id,
                        "entryPath": str(man.entry_path),
                        "executors": executors,
                        "inputs": deepcopy(merged_inputs),
                        "timeoutMs": int(_PACKAGE_TIMEOUT_SECONDS * 1000),
                    },
                    timeout_seconds=_PACKAGE_TIMEOUT_SECONDS + _JS_WORKER_TIMEOUT_BUFFER_SECONDS,
                    callbacks=cb,
                )
                # run_package must return a JSON-serializable {result: object};
                # declared outputs are strict and never use input conversions.
                validate_package_worker_output(out, man.outputs)
                completion = {
                    **audit_fields, "title": run_title, "inputs": deepcopy(merged_inputs),
                    "result": out.get("result"), "logs": logs,
                    **({SNAPSHOT_KEY: creation_authorization.to_snapshot()}
                       if creation_authorization is not None else {}),
                }
                if creation is not None:
                    fin = await creation.commit(self._repo, pkg_run_id, merged_inputs,
                                                out.get("result"), completion)
                elif episode_fence is not None and operator_audit is not None:
                    # Some legacy native paths log a final storage conflict and still return a movie.
                    # Platform owns reauthorization, authoritative read and the revision gate; the
                    # business extension confirms THIS ledger recorded THIS action before receipt.
                    persisted = await cb.store_get(episode_fence.shard)
                    ledger = (persisted or {}).get("value") or {}
                    contract = self._extensions.for_package(package_id)
                    confirm = contract.confirm_outcome if contract is not None else None
                    if confirm is None:
                        raise ApiError(409, "EPISODE_OUTCOME_UNCONFIRMED", "未在该分集确认操作结果；请核对原回执，不要重发")
                    result = out.get("result")
                    outputs = result.get("outputs") if isinstance(result, dict) else None
                    reported_file = outputs.get("file") if isinstance(outputs, dict) else None
                    if not isinstance(reported_file, str) or not reported_file:
                        reported_file = None
                    action = operator_audit.get("action")
                    evidence = OutcomeEvidence(
                        package_id=package_id,
                        action=action if isinstance(action, str) else "",
                        package_run_id=pkg_run_id,
                        inputs=merged_inputs,
                        ledger=ledger if isinstance(ledger, dict) else {},
                        reported_file=reported_file,
                    )
                    confirmed = confirm(evidence) is True
                    if episode_fence.revision <= initial_episode_revision or not confirmed:
                        raise ApiError(409, "EPISODE_OUTCOME_UNCONFIRMED", "未在该分集确认操作结果；请核对原回执，不要重发")
                if creation is None:
                    # Close the window between a DB cancel request and local task notification:
                    # a completion only wins if no cancel request was persisted before it settled.
                    latest = await self._repo.get_package_run(pkg_run_id)
                    if latest is not None and latest.status == "running" and latest.cancel_requested_at is not None:
                        self._cancel_reasons.setdefault(pkg_run_id, latest.cancel_reason or "user_cancelled")
                        raise asyncio.CancelledError()
                    fin = await self._repo.finalize_package_run(
                        pkg_run_id, status="completed", billable=billable,
                        actual_charged_credits=charged_acc[0], snapshot=completion,
                    )
                log(
                    "info",
                    "package.run.completed",
                    packageId=package_id,
                    packageRunId=pkg_run_id,
                    chargedUnits=charged_acc[0],
                    workerLogCount=len(logs),
                )
                return _to_run_response(fin, billable=billable, title=man.title, action_labels=self._action_labels)
            except BaseException as exc:
                # Keep the delivered-cancel marker until _cleanup_task: slow finalize/hold below
                # must not receive a second task.cancel() from repeated heartbeats or HTTP cancels.
                cancel_reason = self._cancel_reasons.get(pkg_run_id)
                is_cancelled = isinstance(exc, asyncio.CancelledError)
                if admission is not None and admission.hold_required(exc, permit, explicit_cancel=cancel_reason is not None):
                    hold = admission.parent_wait(permit)
                    try:
                        row = await self._repo.hold_package_run(pkg_run_id, hold)
                    except Exception as store_error:
                        # The durable parent guard already exists even if this detailed receipt cannot be recorded.
                        log("error", "package.run.admission_hold_unrecorded",
                            packageRunId=pkg_run_id, errorType=type(store_error).__name__)
                        row = created
                    log("warn", "package.run.admission_held", packageRunId=pkg_run_id)
                    return _to_run_response(row, billable=billable, title=man.title, action_labels=self._action_labels)
                if not isinstance(exc, (Exception, asyncio.CancelledError)):
                    raise
                creation_unknown = creation is not None and creation.commit_uncertain
                err_code = "EPISODE_OUTCOME_UNCONFIRMED" if creation_unknown else (
                    "PACKAGE_RUN_CANCELLED" if is_cancelled else getattr(exc, "code", "PACKAGE_EXECUTION_FAILED"))
                if creation_unknown:
                    err_msg, err_truncated = "新建提交回执未知；只核对原请求及目标，不要重发", False
                elif is_cancelled:
                    err_msg, err_truncated = sanitize_package_error_text(cancel_reason or "场景包运行已取消")
                else:
                    err_msg, err_truncated = sanitize_package_error_text(str(exc))
                if creation_unknown:
                    try:
                        observed = await self._repo.get_package_run(pkg_run_id)
                    except Exception:
                        observed = None
                    if (observed is not None and observed.status == "completed"
                            and observed.snapshot.get("operatorAction") == operator_audit
                            and creation_authorization is not None
                            and observed.snapshot.get("creationCommitted") == {
                                "targetKey": creation_authorization.target_key,
                                "runId": pkg_run_id,
                            }):
                        return _to_run_response(observed, billable=False, title=man.title, action_labels=self._action_labels)
                fin = await self._repo.finalize_package_run(
                    pkg_run_id,
                    status="failed",
                    billable=billable,
                    actual_charged_credits=0 if is_cancelled else charged_acc[0],
                    snapshot={
                        **audit_fields,
                        "title": run_title,
                        "inputs": deepcopy(merged_inputs),
                        "error": {
                            "code": err_code,
                            "message": err_msg,
                            **({"details": safe_package_error_details(err_code, exc.details),
                                "outcome": exc.outcome, "recovery": exc.recovery}
                               if isinstance(exc, ApiError) and err_code == "PACKAGE_OUTPUT_INVALID" else {}),
                            **({"truncated": True} if err_truncated else {}),
                        },
                        "logs": logs,
                    },
                )
                # A lost ACK after atomic creation must return the already-committed
                # receipt rather than rewriting it as a failed or cancelled run.
                if creation_unknown and fin.status == "completed":
                    return _to_run_response(fin, billable=False, title=man.title, action_labels=self._action_labels)
                log(
                    "error",
                    "package.run.failed",
                    packageId=package_id,
                    packageRunId=pkg_run_id,
                    errorType=type(exc).__name__,
                    code=err_code,
                    chargedUnits=0 if is_cancelled else charged_acc[0],
                )
                return _to_run_response(fin, billable=billable, title=man.title, action_labels=self._action_labels)

        background = _execute_background()
        try:
            task = asyncio.create_task(background, name=f"pkg-run:{pkg_run_id}")
        except BaseException:
            background.close()
            if admission is not None:
                admission.release_parent(permit)
            raise
        self._active_tasks[pkg_run_id] = task

        def _cleanup_task(_t: asyncio.Task[CodePackageRunResponse]) -> None:
            self._active_tasks.pop(pkg_run_id, None)
            self._cancel_reasons.pop(pkg_run_id, None)
            if admission is not None:
                admission.release_parent(permit)

        task.add_done_callback(_cleanup_task)
        if req.asyncMode:
            return _to_run_response(created, billable=billable, title=man.title, action_labels=self._action_labels)
        # 使用 shield 保护后台任务：即使 HTTP/MCP 客户端在 300s 超时断连，后台任务仍会完整落库并结算积分
        return await asyncio.shield(task)

    async def cancel_run(
        self,
        package_id: str,
        package_run_id: str,
        *,
        principal: Principal | None,
        owner_scope: str | None,
        reason: str = "user_cancelled",
    ) -> CodePackageRunResponse:
        if owner_scope is not None:
            self._authorize_package(principal, package_id)
        row = await self._repo.get_package_run(package_run_id)
        if row is None or row.package_id != package_id or (owner_scope is not None and row.owner_user_id != owner_scope):
            raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行记录不存在")
        man = self._manifests.get(package_id)
        title = man.title if man else package_id
        if row.status != "running":
            return _to_run_response(row, billable=row.max_reserved_credits > 0, title=title, action_labels=self._action_labels)

        # Do not settle orphans inline here: persist the cancel request first so an
        # expired/lease-less row settles as PACKAGE_RUN_CANCELLED via orphan recovery.
        task = self._active_tasks.get(package_run_id)
        local_live = task is not None and not task.done()
        clean_reason = (reason or "user_cancelled").strip()[:200] or "user_cancelled"
        snapshot = row.snapshot if isinstance(row.snapshot, dict) else {}
        if not local_live and snapshot.get("releaseAdmissionGuard") is True:
            # Cross-generation delivery is safe only when this host's shared AdmissionGate
            # still holds a live permit for the run (another generation is executing it) and
            # that permit is not in a reconciliation hold. Permits disappear when the task
            # finishes, even if lease expiry has not elapsed and the hold note failed to save.
            # Topology boundary: this assumes co-located generations sharing one in-process
            # AdmissionGate (current single-process hot-update model). In a multi-process
            # topology peer permits are invisible here and guard rows conservatively require
            # manual reconciliation (409) rather than risking an unnotified cross-process cancel.
            requestable = getattr(self._admission_gate, "cancel_requestable_parent", None)
            if not (callable(requestable) and requestable(package_run_id)):
                raise ApiError(409, "PACKAGE_ADMISSION_RECONCILIATION_REQUIRED",
                               "父运行不再在线或存在未确认子任务回执，请先核对原有回执；不会自动重发或结算")

        requested = await self._repo.request_package_run_cancel(package_run_id, clean_reason)
        if requested is None:
            # Terminal race (completed/failed or reclaimed): never cancel a finished task or re-settle.
            actual = await self._repo.get_package_run(package_run_id)
            if actual is None:
                raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行记录不存在")
            return _to_run_response(actual, billable=actual.max_reserved_credits > 0, title=title, action_labels=self._action_labels)

        stored_reason = requested.cancel_reason or clean_reason
        if task is not None and not task.done():
            if package_run_id not in self._cancel_reasons:
                self._cancel_reasons[package_run_id] = stored_reason
                task.cancel()
            try:
                return await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
            except (TimeoutError, asyncio.CancelledError):
                current = await self._repo.get_package_run(package_run_id)
                return _to_run_response(
                    current if current is not None else requested,
                    billable=row.max_reserved_credits > 0,
                    title=title,
                    action_labels=self._action_labels,
                )

        # Persisted for a peer owner or an expired lease; never settle another generation's task here.
        log(
            "info",
            "package.run.cancel_requested",
            packageId=package_id,
            packageRunId=package_run_id,
            reason=stored_reason,
        )
        return _to_run_response(requested, billable=requested.max_reserved_credits > 0, title=title, action_labels=self._action_labels)

    async def run_task_hook(self, package_id: str, hook: str, req: RunTaskHookRequest) -> RunTaskHookResponse:
        # Hooks can write package state without creating a persisted package run.
        preparation = self._admission_gate.preparation() if self._admission_gate is not None else nullcontext()
        async with preparation:
            return await self._run_task_hook(package_id, hook, req)

    async def _run_task_hook(self, package_id: str, hook: str, req: RunTaskHookRequest) -> RunTaskHookResponse:
        man = self._require_manifest(package_id)
        if hook not in ("start", "pause", "tick", "dispose"):
            raise ApiError(400, "INVALID_REQUEST", "任务钩子必须为 start / pause / tick / dispose")
        cfg = await self._repo.get_config(package_id)
        summ = self._effective_summary(man, cfg)
        if not summ.enabled:
            raise ApiError(409, "PACKAGE_DISABLED", "该场景包已禁用")
        is_private = self._uses_user_state(package_id) or _is_private_workbench(summ.presentation)
        executors = [e.model_dump(mode="json") for e in summ.executors]
        logs: list[dict[str, Any]] = []
        charged_acc = [0]
        cb = self._build_worker_callbacks(
            package_id=package_id,
            executors=executors,
            execution=PackageExecution(package_id, None, None, None),
            is_private_workbench=is_private,
            pricing={},
            logs=logs,
            charged_acc=charged_acc,
        )
        hook_receipt = self._admission_gate.durable_hook() if self._admission_gate is not None else nullcontext()
        async with hook_receipt:
            res = await self._worker.invoke(
                "run_package_hook",
                {
                    "packageId": package_id,
                    "hook": hook,
                    "runId": req.runId,
                    "entryPath": str(man.entry_path),
                    "executors": executors,
                    "inputs": deepcopy(req.inputs),
                    "timeoutMs": int(_HOOK_TIMEOUT_SECONDS * 1000),
                },
                timeout_seconds=_HOOK_TIMEOUT_SECONDS + _JS_WORKER_TIMEOUT_BUFFER_SECONDS,
                callbacks=cb,
            )
        return RunTaskHookResponse(
            packageId=package_id,
            hook=hook,  # type: ignore[arg-type]
            skipped=bool(res.get("skipped")),
            reason=res.get("reason"),
            result=res.get("result") if isinstance(res.get("result"), dict) else None,
        )

    async def list_runs(
        self,
        package_id: str,
        *,
        principal: Principal | None,
        owner_scope: str | None,
        status: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> CodePackageRunListResponse:
        await self._ensure_orphans_recovered()
        self._require_manifest(package_id)
        if owner_scope is not None:
            self._authorize_package(principal, package_id)
        if status is not None and status not in ("running", "completed", "failed"):
            raise ApiError(400, "INVALID_PACKAGE_RUN_STATUS", "运行状态筛选无效")
        if limit < 1 or limit > 100:
            raise ApiError(400, "INVALID_REQUEST", "limit 必须位于 1 到 100 之间")
        fhash = f"pkgruns:{package_id}:{owner_scope or ''}:{status or ''}"
        after_at: str | None = None
        after_id: str | None = None
        if cursor is not None:
            after_at, after_id = _extract_cursor_pair(cursor, expected_filter_hash=fhash)
        rows = await self._repo.list_package_runs(
            package_id=package_id,
            owner_user_id=owner_scope,
            status=status,
            limit=limit,
            after_created_at=after_at,
            after_run_id=after_id,
        )
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cur = (
            encode_cursor({"at": page[-1].created_at, "id": page[-1].package_run_id}, filter_hash=fhash)
            if has_more and page
            else None
        )
        return CodePackageRunListResponse(
            items=[_to_run_response(r, billable=r.max_reserved_credits > 0, action_labels=self._action_labels) for r in page],
            nextCursor=next_cur,
            hasMore=has_more,
        )

    async def get_run(
        self, package_id: str, package_run_id: str, *, principal: Principal | None, owner_scope: str | None
    ) -> CodePackageRunResponse:
        await self._ensure_orphans_recovered()
        if owner_scope is not None:
            self._authorize_package(principal, package_id)
        row = await self._repo.get_package_run(package_run_id)
        if row is None or row.package_id != package_id or (owner_scope is not None and row.owner_user_id != owner_scope):
            raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行记录不存在")
        return _to_run_response(row, billable=row.max_reserved_credits > 0, action_labels=self._action_labels)

    async def _project_admin_runs(
        self,
        man: LoadedPackageManifest,
        rows: list[StoredPackageRun],
        *,
        child_runs_by_id: dict[str, list[dict[str, Any]]] | None = None,
    ) -> tuple[bool, list[AdminPackageRunView]]:
        if not rows:
            return False, []
        payload_runs = [
            {
                "packageRunId": r.package_run_id,
                "packageId": r.package_id,
                "ownerUserId": r.owner_user_id,
                "status": r.status,
                "createdAt": r.created_at,
                "updatedAt": r.updated_at,
                "snapshot": deepcopy(r.snapshot),
            }
            for r in rows
        ]
        try:
            out = await self._worker.invoke(
                "present_admin_runs",
                {
                    "packageId": man.package_id,
                    "entryPath": str(man.entry_path),
                    "executors": deepcopy(man.executors),
                    "runs": payload_runs,
                    "childRunsByPackageRunId": child_runs_by_id or {},
                },
                timeout_seconds=15.0,
            )
            if isinstance(out, dict) and out.get("supported") is True and isinstance(out.get("views"), list):
                raw_views = out["views"]
                views: list[AdminPackageRunView] = []
                for idx, row in enumerate(rows):
                    raw_v = raw_views[idx] if idx < len(raw_views) else None
                    fallback_title = _derive_package_run_title(
                        row.snapshot, package_id=row.package_id, fallback=man.title, action_labels=self._action_labels
                    )
                    views.append(
                        _coerce_admin_run_view(raw_v, fallback_title=fallback_title)
                        if isinstance(raw_v, dict)
                        else _default_admin_run_view(row, fallback_title=man.title, action_labels=self._action_labels)
                    )
                return True, views
        except Exception as exc:
            log(
                "warn",
                "package.admin_runs.present_failed",
                packageId=man.package_id,
                errorType=type(exc).__name__,
                message=redact_error_text(str(exc)[:300]),
            )
        return False, [_default_admin_run_view(r, fallback_title=man.title, action_labels=self._action_labels) for r in rows]

    async def list_admin_runs(
        self,
        package_id: str,
        *,
        status: str | None = None,
        limit: int = 30,
        cursor: str | None = None,
    ) -> AdminPackageRunListResponse:
        await self._ensure_orphans_recovered()
        man = self._require_manifest(package_id)
        if status is not None and status not in ("running", "completed", "failed"):
            raise ApiError(400, "INVALID_PACKAGE_RUN_STATUS", "运行状态筛选无效")
        if limit < 1 or limit > 100:
            raise ApiError(400, "INVALID_REQUEST", "limit 必须位于 1 到 100 之间")
        fhash = f"adminpkgruns:{package_id}:{status or ''}"
        after_at: str | None = None
        after_id: str | None = None
        if cursor is not None:
            after_at, after_id = _extract_cursor_pair(cursor, expected_filter_hash=fhash)
        rows = await self._repo.list_package_runs(
            package_id=package_id,
            owner_user_id=None,
            status=status,
            limit=limit,
            after_created_at=after_at,
            after_run_id=after_id,
        )
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cur = (
            encode_cursor({"at": page[-1].created_at, "id": page[-1].package_run_id}, filter_hash=fhash)
            if has_more and page
            else None
        )
        projected, views = await self._project_admin_runs(man, page)
        items = [
            AdminPackageRunSummary(
                packageRunId=r.package_run_id,
                packageId=r.package_id,
                ownerUserId=r.owner_user_id,
                status=r.status,
                billable=r.max_reserved_credits > 0,
                maxReservedCreditsUnits=r.max_reserved_credits,
                settledCreditsUnits=r.settled_credits,
                createdAt=r.created_at,
                updatedAt=r.updated_at,
                view=views[idx],
            )
            for idx, r in enumerate(page)
        ]
        return AdminPackageRunListResponse(
            packageId=man.package_id,
            packageTitle=man.title,
            adminRuns=deepcopy(man.admin_runs),
            projectedByPackage=projected,
            items=items,
            nextCursor=next_cur,
            hasMore=has_more,
        )

    async def get_admin_run(self, package_id: str, package_run_id: str) -> AdminPackageRunDetailResponse:
        await self._ensure_orphans_recovered()
        man = self._require_manifest(package_id)
        row = await self._repo.get_package_run(package_run_id)
        if row is None or row.package_id != package_id:
            raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行记录不存在")
        raw_children: list[dict[str, Any]] = []
        if self._child_runs_reader is not None:
            try:
                raw_children = await self._child_runs_reader(package_run_id)
            except Exception as exc:
                log(
                    "warn",
                    "package.admin_runs.child_runs_failed",
                    packageId=package_id,
                    packageRunId=package_run_id,
                    message=redact_error_text(str(exc)[:300]),
                )
        child_summaries = [_to_admin_child_run(item) for item in raw_children if isinstance(item, dict)]
        projected, views = await self._project_admin_runs(
            man,
            [row],
            child_runs_by_id={package_run_id: [c.model_dump(mode="json") for c in child_summaries]},
        )
        snap = row.snapshot if isinstance(row.snapshot, dict) else {}
        inputs = deepcopy(snap.get("inputs")) if isinstance(snap.get("inputs"), dict) else {}
        logs_list = [deepcopy(item) for item in (snap.get("logs") or []) if isinstance(item, dict)]
        err = deepcopy(snap.get("error")) if isinstance(snap.get("error"), dict) else None
        return AdminPackageRunDetailResponse(
            packageRunId=row.package_run_id,
            packageId=row.package_id,
            packageTitle=man.title,
            ownerUserId=row.owner_user_id,
            status=row.status,
            billable=row.max_reserved_credits > 0,
            maxReservedCreditsUnits=row.max_reserved_credits,
            settledCreditsUnits=row.settled_credits,
            createdAt=row.created_at,
            updatedAt=row.updated_at,
            projectedByPackage=projected,
            view=views[0],
            inputs=inputs,
            result=deepcopy(snap.get("result")),
            error=err,
            logs=logs_list,
            childRuns=child_summaries,
        )
    async def read_admin_ui_asset(
        self,
        package_id: str,
        asset_path: str,
        *,
        method: str = "GET",
    ) -> OperationResult:
        man = self._require_manifest(package_id)
        admin_runs = man.admin_runs if isinstance(man.admin_runs, dict) else {}
        ui_entry = str(admin_runs.get("uiEntry") or "").strip().replace("\\", "/")
        if not admin_runs.get("enabled") or not ui_entry:
            raise ApiError(404, "ADMIN_UI_NOT_FOUND", "该场景包未注册独立管理端页面")
        pkg_dir = man.entry_path.parent
        try:
            entry_file = resolve_contained_path(pkg_dir, ui_entry)
        except ValueError as exc:
            raise ApiError(404, "ADMIN_UI_NOT_FOUND", "场景包管理端页面入口无效") from exc
        ui_root = entry_file.parent
        if ui_root.resolve() == pkg_dir.resolve():
            raise ApiError(403, "ADMIN_UI_FORBIDDEN", "场景包管理端页面必须位于独立子目录中")
        rel = asset_path.strip().replace("\\", "/").lstrip("/")
        if not rel:
            rel = entry_file.name
        if "\x00" in rel or ".." in rel.split("/"):
            raise ApiError(403, "ADMIN_UI_FORBIDDEN", "非法的资源路径")
        try:
            target = resolve_contained_path(ui_root, rel)
        except ValueError as exc:
            raise ApiError(403, "ADMIN_UI_FORBIDDEN", "资源路径越界") from exc
        if not target.is_file():
            raise ApiError(404, "ADMIN_UI_NOT_FOUND", "场景包管理端静态资源不存在")
        mime_map = {
            ".html": "text/html; charset=utf-8",
            ".htm": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".mjs": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
            ".woff": "font/woff",
            ".woff2": "font/woff2",
            ".ico": "image/x-icon",
        }
        mime = mime_map.get(target.suffix.lower())
        if mime is None:
            raise ApiError(403, "ADMIN_UI_FORBIDDEN", "不支持的管理端静态资源类型")
        body = b"" if method.upper() == "HEAD" else target.read_bytes()
        return OperationResult(
            raw_body=body,
            media_type=mime,
            headers={
                "Cache-Control": "no-cache",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "SAMEORIGIN",
            },
        )

    async def read_export(
        self,
        principal: Principal,
        package_id: str,
        package_run_id: str,
        *,
        range_header: str | None = None,
        if_none_match: str | None = None,
        cache_control: str | None = None,
        method: str = "GET",
        file: str | None = None,
    ) -> OperationResult:
        self._authorize_package(principal, package_id)
        if self._export_reader is None:
            raise ApiError(503, "LOCAL_EXPORT_DISABLED", "场景包导出宿主未装配")
        return await self._export_reader(
            package_id,
            package_run_id,
            principal,
            range_header=range_header,
            if_none_match=if_none_match,
            cache_control=cache_control,
            method=method,
            file=file,
        )

    async def read_self_store(self, principal: Principal, package_id: str, kv_key: str) -> PackageKvReadResponse:
        self._authorize_package(principal, package_id)
        man = self._require_manifest(package_id)
        cfg = await self._repo.get_config(package_id)
        summ = self._effective_summary(man, cfg)
        storage_key = _resolve_store_key(
            is_private=self._uses_user_state(package_id) or _is_private_workbench(summ.presentation),
            owner_user_id=principal.user_id,
            key=kv_key,
        )
        row = await self._repo.kv_get(package_id, storage_key)
        if row is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "存储键不存在")
        raw = json.dumps(row.value, ensure_ascii=False)
        if len(raw.encode("utf-8")) > MAX_STORE_VALUE_BYTES:
            raise ApiError(400, "PACKAGE_STORE_TOO_LARGE", "存储值超过 4 MiB 限制")
        return PackageKvReadResponse(
            packageId=row.package_id,
            key=kv_key,
            revision=row.revision,
            value=row.value,
            updatedAt=row.updated_at,
        )

    async def list_archive(
        self, *, kind: str | None = None, owner_scope: str | None = None, limit: int = 20, cursor: str | None = None
    ) -> LegacyArchiveListResponse:
        if kind is not None and kind not in _VALID_ARCHIVE_KINDS:
            raise ApiError(400, "INVALID_REQUEST", "归档类型无效")
        if limit < 1 or limit > 100:
            raise ApiError(400, "INVALID_REQUEST", "limit 必须位于 1 到 100 之间")
        fhash = f"archive:{kind or ''}:{owner_scope or ''}"
        after_at: str | None = None
        after_id: str | None = None
        if cursor is not None:
            after_at, after_id = _extract_cursor_pair(cursor, expected_filter_hash=fhash)
        rows = await self._repo.list_archive(
            kind=kind,
            owner_user_id=owner_scope,
            limit=limit,
            after_created_at=after_at,
            after_archive_id=after_id,
        )
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cur = (
            encode_cursor({"at": page[-1].created_at, "id": page[-1].archive_id}, filter_hash=fhash)
            if has_more and page
            else None
        )
        return LegacyArchiveListResponse(items=[_to_archive_item(r) for r in page], nextCursor=next_cur, hasMore=has_more)

    async def get_archive(self, kind: str, archive_id: str, *, owner_scope: str | None = None) -> LegacyArchiveItem:
        if kind not in _VALID_ARCHIVE_KINDS:
            raise ApiError(400, "INVALID_REQUEST", "归档类型无效")
        row = await self._repo.get_archive(kind, archive_id)
        if row is None or (owner_scope is not None and row.owner_user_id != owner_scope):
            raise ApiError(404, "OBJECT_NOT_FOUND", "历史归档记录不存在")
        return _to_archive_item(row)

    async def get_self_package_detail(self, principal: Principal, package_id: str) -> SelfPackageDetailResponse:
        self._authorize_package(principal, package_id)
        man = self._require_manifest(package_id)
        cfg = await self._repo.get_config(package_id)
        summ = self._effective_summary(man, cfg)
        if not summ.enabled:
            raise ApiError(404, "PACKAGE_NOT_FOUND", f"场景包未启用或不存在: {package_id}")
        fields: list[dict[str, Any]] = []
        defaults: dict[str, Any] = {}
        for raw in summ.inputs:
            if not isinstance(raw, dict):
                continue
            key = str(raw.get("key") or raw.get("id") or "").strip()
            if not key:
                continue
            entry = {
                **deepcopy(raw),
                "key": key,
                "label": str(raw.get("label") or key),
                "type": str(raw.get("type") or "text"),
                "required": bool(raw.get("required", False)),
                "hidden": bool(raw.get("hidden", False)),
            }
            fields.append(entry)
            if "defaultValue" in raw:
                defaults[key] = deepcopy(raw["defaultValue"])
        steps = [{"itemId": e.key, "name": e.key} for e in summ.executors]
        return SelfPackageDetailResponse(
            packageId=summ.packageId,
            versionId=summ.version,
            version=summ.version,
            title=summ.title,
            summary=summ.summary,
            description=summ.description,
            source="code",
            itemCount=len(summ.executors),
            fields=fields,
            inputDefaults=defaults,
            steps=steps,
            presentation=deepcopy(summ.presentation),
        )

    async def read_self_state(self, principal: Principal, package_id: str, key: str | None = None) -> SelfPackageStateResponse:
        self._authorize_package(principal, package_id)
        resolved_key = key.strip() if key and key.strip() else ""
        if not resolved_key:
            man = self._require_manifest(package_id)
            cfg = await self._repo.get_config(package_id)
            summ = self._effective_summary(man, cfg)
            ws = summ.presentation.get("workspace") if isinstance(summ.presentation.get("workspace"), dict) else {}
            mt = ws.get("multiTurn") if isinstance(ws.get("multiTurn"), dict) else {}
            ss = ws.get("stateSummary") if isinstance(ws.get("stateSummary"), dict) else {}
            resolved_key = str(mt.get("stateKey") or ss.get("stateKey") or "state")
        kv = await self.read_self_store(principal, package_id, resolved_key)
        return SelfPackageStateResponse(key=kv.key, value=kv.value, revision=kv.revision)

    async def prepare_self_package(
        self, principal: Principal, package_id: str, _req: SelfPackagePrepareRequest
    ) -> SelfPackagePrepareResponse:
        self._authorize_package(principal, package_id)
        man = self._require_manifest(package_id)
        cfg = await self._repo.get_config(package_id)
        summ = self._effective_summary(man, cfg)
        if not summ.enabled:
            raise ApiError(404, "PACKAGE_NOT_FOUND", f"场景包未启用或不存在: {package_id}")
        units = 0 if getattr(principal, "role", None) == "admin" else _planned_pricing_units(summ.pricing)
        return SelfPackagePrepareResponse(costPlan={"total": float(from_units(units))}, billable=units > 0)

    async def list_self_runs_all(
        self,
        principal: Principal,
        *,
        package_id: str | None = None,
        status: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> SelfPackageRunListCompatResponse:
        await self._ensure_orphans_recovered()
        if package_id is not None:
            self._authorize_package(principal, package_id)
        if status is not None and status not in ("running", "completed", "failed"):
            raise ApiError(400, "INVALID_PACKAGE_RUN_STATUS", "运行状态筛选无效")
        if limit < 1 or limit > 100:
            raise ApiError(400, "INVALID_REQUEST", "limit 必须位于 1 到 100 之间")
        fhash = f"selfruns:{principal.user_id}:{package_id or ''}:{status or ''}"
        after_at: str | None = None
        after_id: str | None = None
        if cursor is not None:
            after_at, after_id = _extract_cursor_pair(cursor, expected_filter_hash=fhash)
        rows = await self._repo.list_package_runs(
            package_id=package_id,
            owner_user_id=principal.user_id,
            status=status,
            limit=limit,
            after_created_at=after_at,
            after_run_id=after_id,
        )
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cur = (
            encode_cursor({"at": page[-1].created_at, "id": page[-1].package_run_id}, filter_hash=fhash)
            if has_more and page
            else None
        )
        items: list[SelfPackageRunSummaryItem] = []
        for r in page:
            man = self._manifests.get(r.package_id)
            title = _derive_package_run_title(
                r.snapshot,
                package_id=r.package_id,
                fallback=man.title if man else r.package_id,
                action_labels=self._action_labels,
            )
            stage = r.status if r.status in ("completed", "failed") else "running"
            items.append(
                SelfPackageRunSummaryItem(
                    packageRunId=r.package_run_id,
                    packageId=r.package_id,
                    title=title,
                    status=r.status,
                    stage=stage,
                    createdAt=r.created_at,
                )
            )
        return SelfPackageRunListCompatResponse(items=items, nextCursor=next_cur, hasMore=has_more)

    async def get_self_run_by_id(self, principal: Principal, package_run_id: str) -> SelfPackageRunDetailResponse:
        await self._ensure_orphans_recovered()
        row = await self._repo.get_package_run(package_run_id)
        if row is None or row.owner_user_id != principal.user_id:
            raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行记录不存在")
        self._authorize_package(principal, row.package_id)
        man = self._manifests.get(row.package_id)
        title = _derive_package_run_title(
            row.snapshot,
            package_id=row.package_id,
            fallback=man.title if man else row.package_id,
            action_labels=self._action_labels,
        )
        stage = row.status if row.status in ("completed", "failed") else "running"
        credit_info = (
            {
                "total": float(from_units(row.max_reserved_credits)),
                "settlement": {
                    "charged": float(from_units(row.settled_credits)),
                    "refunded": float(from_units(max(0, row.max_reserved_credits - row.settled_credits))),
                },
            }
            if row.max_reserved_credits > 0
            else None
        )
        base = _to_run_response(row, billable=row.max_reserved_credits > 0, action_labels=self._action_labels)
        return SelfPackageRunDetailResponse(
            **base.model_dump(),
            title=title,
            stage=stage,
            credit=credit_info,
        )

    async def get_self_run_inputs(self, principal: Principal, package_run_id: str) -> SelfPackageRunInputsResponse:
        row = await self._repo.get_package_run(package_run_id)
        if row is None or row.owner_user_id != principal.user_id:
            raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行记录不存在")
        self._authorize_package(principal, row.package_id)
        man = self._manifests.get(row.package_id)
        raw_inputs = row.snapshot.get("inputValues")
        if not isinstance(raw_inputs, dict):
            raw_inputs = row.snapshot.get("inputs") if isinstance(row.snapshot.get("inputs"), dict) else {}
        field_meta: dict[str, dict[str, Any]] = {}
        if man is not None:
            for item in man.inputs:
                if isinstance(item, dict) and item.get("key"):
                    field_meta[str(item["key"])] = item
        all_keys = list(dict.fromkeys([*field_meta.keys(), *raw_inputs.keys()]))
        projected: list[dict[str, Any]] = []
        for k in all_keys:
            meta = field_meta.get(k, {})
            present = k in raw_inputs
            val = deepcopy(raw_inputs[k]) if present else None
            val_bytes = len(json.dumps(val, ensure_ascii=False).encode("utf-8")) if present else 0
            projected.append(
                {
                    "key": k,
                    "label": str(meta.get("label") or k),
                    "type": str(meta.get("type") or "text"),
                    "required": bool(meta.get("required", False)),
                    "present": present,
                    **({"value": val} if present else {}),
                    "valueOmitted": False,
                    "valueBytes": val_bytes,
                    "valuePage": {
                        "kind": "full",
                        "total": 1 if present else 0,
                        "offset": 0,
                        "count": 1 if present else 0,
                        "pageSize": 2000,
                        "complete": True,
                        "hasMore": False,
                    },
                }
            )
        return SelfPackageRunInputsResponse(
            packageId=row.package_id,
            packageRunId=row.package_run_id,
            versionId=man.version if man else "",
            runId=row.package_run_id,
            revision=str(row.revision),
            inputs=projected,
            total=len(projected),
            hasMore=False,
        )
    async def get_self_run_outputs(self, principal: Principal, package_run_id: str) -> SelfPackageRunOutputsResponse:
        row = await self._repo.get_package_run(package_run_id)
        if row is None or row.owner_user_id != principal.user_id:
            raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行记录不存在")
        self._authorize_package(principal, row.package_id)
        media = _extract_self_output_media(row.snapshot)
        items = [SelfPackageRunOutputItem(index=0, media=media)] if media else []
        return SelfPackageRunOutputsResponse(
            packageId=row.package_id,
            packageRunId=row.package_run_id,
            items=items,
        )


_SELF_MEDIA_URL_RE = re.compile(r"^/api/(?:v1/(?:self/)?|workflows/)runs/([^/]+)/media/([^/?#]+)$")
_SELF_EXPORT_URL_RE = re.compile(r"^/api/v1/self/packages/[^/]+/runs/[^/]+/export(?:\?.*)?$")
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".tif", ".tiff"}
_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".m4v"}
_AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac", ".opus"}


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


def _normalize_self_media_url(raw: str) -> str | None:
    match = _SELF_MEDIA_URL_RE.match(raw)
    if match is not None:
        return f"/api/v1/self/runs/{match.group(1)}/media/{match.group(2)}"
    if _SELF_EXPORT_URL_RE.match(raw):
        return raw
    return None


def _extract_self_output_media(snapshot: dict[str, Any]) -> list[SelfPackageRunOutputMedia]:
    result = snapshot.get("result")
    root = result.get("outputs") if isinstance(result, dict) and "outputs" in result else snapshot.get("outputs")
    if root is None:
        return []
    found: list[SelfPackageRunOutputMedia] = []
    seen: set[str] = set()

    def _add(raw_url: Any, hint: Any = None) -> None:
        if not isinstance(raw_url, str):
            return
        normalized = _normalize_self_media_url(raw_url.strip())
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
            locator = value.get("locator")
            if isinstance(locator, dict) and locator.get("type") == "url" and isinstance(locator.get("value"), str):
                _add(locator["value"], next_hint)
            for key, child in value.items():
                if key in ("url", "locator"):
                    continue
                _walk(child, next_hint if key in ("value", "items", "media") else None)

    _walk(root)
    return found
