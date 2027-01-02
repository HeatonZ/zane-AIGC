"""Read-only query, archive, admin-run projection, and self-portal methods for CodePackageService."""
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from .service import LoadedPackageManifest
from .projections import _derive_package_run_title
from .projections import _is_private_workbench
from .projections import _planned_pricing_units
from .projections import _resolve_store_key
from copy import deepcopy
from backend.domains.credits.units import from_units
import json
from backend.core.errors import redact_error_text

import asyncio
from pathlib import Path
from typing import Any

from backend.contracts.registry import OperationResult
from backend.core.errors import ApiError
from backend.core.logging import log
from backend.core.media import SECURITY_MEDIA_HEADERS, detect_media_mime_type, serve_media_file
from backend.core.pagination import decode_cursor, encode_cursor
from backend.core.security import Principal, resolve_contained_path

from .models import (
    AdminPackageRunDetailResponse,
    AdminPackageRunListResponse,
    AdminPackageRunSummary,
    AdminPackageRunView,
    ArchiveKind,
    CodePackageRunListResponse,
    CodePackageRunResponse,
    LegacyArchiveItem,
    LegacyArchiveListResponse,
    PackageKvReadResponse,
    SelfPackageDetailResponse,
    SelfPackagePrepareRequest,
    SelfPackagePrepareResponse,
    SelfPackageRunDetailResponse,
    SelfPackageRunInputsResponse,
    SelfPackageRunListCompatResponse,
    SelfPackageRunOutputItem,
    SelfPackageRunOutputsResponse,
    SelfPackageRunSummaryItem,
    SelfPackageStateResponse,
)

MAX_STORE_VALUE_BYTES = 4 * 1024 * 1024
from .projections import (
    _coerce_admin_run_view,
    _default_admin_run_view,
    _extract_cursor_pair,
    _extract_self_output_media,
    _merge_action_labels,
    _retake_candidates_only,
    _retake_take_projection,
    _to_admin_child_run,
    _to_archive_item,
    _to_run_response,
)
from .repo import StoredPackageRun

_VALID_ARCHIVE_KINDS: frozenset[str] = frozenset({"package", "package_version", "package_run", "legacy_run"})
_KV_KEY_RE_STR = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$"


class PackageQueriesMixin:
    """Read-only queries, admin run projections, archive listing, and self-portal reads."""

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
            items=[_to_run_response(r, billable=r.max_reserved_credits > 0, action_labels=self._action_labels, extensions=self._extensions) for r in page],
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
        return _to_run_response(row, billable=row.max_reserved_credits > 0, action_labels=self._action_labels, extensions=self._extensions)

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
                        row.snapshot, package_id=row.package_id, fallback=man.title,
                        action_labels=self._action_labels, extensions=self._extensions,
                    )
                    views.append(
                        _coerce_admin_run_view(raw_v, fallback_title=fallback_title)
                        if isinstance(raw_v, dict)
                        else _default_admin_run_view(
                            row, fallback_title=man.title,
                            action_labels=self._action_labels, extensions=self._extensions,
                        )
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
        return False, [_default_admin_run_view(
            r, fallback_title=man.title, action_labels=self._action_labels, extensions=self._extensions
        ) for r in rows]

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
                extensions=self._extensions,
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
            extensions=self._extensions,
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
        base = _to_run_response(row, billable=row.max_reserved_credits > 0, action_labels=self._action_labels, extensions=self._extensions)
        snap = row.snapshot if isinstance(row.snapshot, dict) else {}
        raw_error = snap.get("error") if isinstance(snap.get("error"), dict) else None
        error_code = str(raw_error.get("code") or "").strip() if raw_error else ""
        error_message = str(raw_error.get("message") or "").strip() if raw_error else ""
        error_run_id = str(raw_error.get("runId") or "").strip() if raw_error else ""
        return SelfPackageRunDetailResponse(
            **base.model_dump(),
            title=title,
            stage=stage,
            credit=credit_info,
            # 失败可诊断：只下发结构化的原因码 + 子运行 ID + 经过脱敏的文案。
            error=(error_message or None) if row.status == "failed" else None,
            errorCode=(error_code or None) if row.status == "failed" else None,
            errorRunId=(error_run_id or None) if row.status == "failed" else None,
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
