"""Asset blob storage, Range/ETag media delivery, upload quota enforcement, and clip selection service."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import mimetypes
import os
from pathlib import Path
import re
from typing import Any, Callable
from urllib.parse import unquote
import uuid

from backend.contracts.registry import OperationResult
from backend.core.errors import ApiError
from backend.core.pagination import decode_cursor, encode_cursor
from backend.core.security import Principal, UploadQuotaLimiter, resolve_contained_path

from .models import (
    AssetDetailResponse,
    AssetKind,
    AssetListResponse,
    AssetProjectGroup,
    AssetProjectsResponse,
    AssetSummary,
    AssetUpdateRequest,
    AssetVersionInfo,
    ClipSelectionListResponse,
    ClipSelectionResponse,
    ClipShotEntry,
    DeleteClipSelectionResponse,
    SaveClipSelectionRequest,
)
from .repo import AssetRepository, StoredAsset, StoredClipSelection

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_FILENAME_CHARS_RE = re.compile(r"[^A-Za-z0-9._-]+")
_VALID_KINDS: frozenset[str] = frozenset({"image", "video", "audio", "other"})
_BYTE_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")

_SECURITY_MEDIA_HEADERS = {
    "Accept-Ranges": "bytes",
    "Cache-Control": "private, no-cache",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
}


def _sanitize_upload_filename(raw_header: str | None) -> str:
    if not raw_header:
        return "media.bin"
    try:
        decoded = unquote(raw_header, errors="strict")
    except Exception as exc:
        raise ApiError(400, "INVALID_ASSET_REQUEST", "文件名编码无效") from exc
    if "\0" in decoded or "/" in decoded or "\\" in decoded or any(ord(ch) < 32 for ch in decoded):
        raise ApiError(400, "INVALID_ASSET_REQUEST", "文件名包含非法路径或控制字符")
    if decoded in ("", ".", ".."):
        return "media.bin"
    cleaned = _SAFE_FILENAME_CHARS_RE.sub("_", decoded).strip("._")
    return cleaned[:120] if cleaned else "media.bin"


def _asset_media_url(asset_id: str, version: int) -> str:
    return f"/api/v1/assets/{asset_id}/versions/{version}/media"


def _to_asset_summary(row: StoredAsset) -> AssetSummary:
    cur_ver = int(row.metadata.get("currentVersion") or 1)
    raw_tags = row.metadata.get("tags")
    tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
    kind: AssetKind = row.kind if row.kind in _VALID_KINDS else "other"  # type: ignore[assignment]
    return AssetSummary(
        assetId=row.asset_id,
        project=row.project,
        ownerUserId=row.owner_user_id,
        name=str(row.metadata.get("name") or row.asset_id),
        kind=kind,
        archived=row.archived,
        currentVersion=cur_ver,
        revision=row.revision,
        tags=tags,
        previewUrl=_asset_media_url(row.asset_id, cur_ver),
        createdAt=row.created_at,
        updatedAt=row.updated_at,
    )


def _to_asset_detail(row: StoredAsset) -> AssetDetailResponse:
    summary = _to_asset_summary(row)
    versions: list[AssetVersionInfo] = []
    for item in row.metadata.get("versions") or []:
        if not isinstance(item, dict):
            continue
        ver_num = int(item.get("version") or 1)
        versions.append(
            AssetVersionInfo(
                version=ver_num,
                filename=str(item.get("filename") or "media.bin"),
                mimeType=str(item.get("mimeType") or "application/octet-stream"),
                sizeBytes=int(item.get("sizeBytes") or 0),
                sha256=str(item.get("sha256") or ""),
                previewUrl=_asset_media_url(row.asset_id, ver_num),
                createdAt=str(item.get("createdAt") or row.updated_at),
            )
        )
    extra_meta = {
        k: deepcopy(v)
        for k, v in row.metadata.items()
        if k not in ("name", "description", "tags", "currentVersion", "versions")
    }
    return AssetDetailResponse(
        **summary.model_dump(),
        description=str(row.metadata.get("description") or ""),
        versions=versions,
        metadata=extra_meta,
    )


def _to_clip_selection(row: StoredClipSelection) -> ClipSelectionResponse:
    shots_raw = row.payload.get("shots") if isinstance(row.payload.get("shots"), list) else []
    shots = [ClipShotEntry.model_validate(s) for s in shots_raw]
    extra = {
        k: deepcopy(v)
        for k, v in row.payload.items()
        if k not in ("title", "runId", "shots")
    }
    return ClipSelectionResponse(
        selectionId=row.selection_id,
        ownerUserId=row.owner_user_id,
        revision=row.revision,
        title=str(row.payload.get("title") or ""),
        runId=row.payload.get("runId") if isinstance(row.payload.get("runId"), str) else None,
        shots=shots,
        metadata=extra,
        updatedAt=row.updated_at,
    )


def _etag_matches(if_none_match: str | None, cache_control: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    if cache_control and "no-store" in cache_control.lower():
        return False
    tokens = [tok.strip() for tok in if_none_match.split(",")]
    return "*" in tokens or etag in tokens


def _parse_single_byte_range(range_header: str, total_size: int) -> tuple[int, int] | None:
    """Parse RFC 9110 single byte range; return None when header is unsatisfiable or invalid."""
    if total_size <= 0 or "," in range_header:
        return None
    m = _BYTE_RANGE_RE.fullmatch(range_header.strip())
    if not m:
        return None
    start_s, end_s = m.group(1), m.group(2)
    if not start_s and not end_s:
        return None
    if not start_s:
        suffix = int(end_s)
        if suffix <= 0:
            return None
        start = max(0, total_size - suffix)
        end = total_size - 1
        return start, end
    start = int(start_s)
    if start >= total_size:
        return None
    end = int(end_s) if end_s else (total_size - 1)
    end = min(end, total_size - 1)
    if end < start:
        return None
    return start, end


class AssetService:
    """Service managing asset metadata, blob containment under data_dir, Range media reads, and clip selections."""

    def __init__(
        self,
        repo: AssetRepository,
        *,
        blob_root: Path,
        upload_quota: UploadQuotaLimiter | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._repo = repo
        self._blob_root = blob_root.resolve()
        self._quota = upload_quota or UploadQuotaLimiter()
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    @staticmethod
    def _parse_limit(limit: int, *, max_val: int = 100) -> int:
        if limit < 1 or limit > max_val:
            raise ApiError(400, "INVALID_REQUEST", f"limit 必须位于 1 到 {max_val} 之间")
        return limit

    async def list_assets(
        self,
        *,
        project: str | None = None,
        owner_user_id: str | None = None,
        archived: bool | None = None,
        kind: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> AssetListResponse:
        lim = self._parse_limit(limit)
        if kind is not None and kind not in _VALID_KINDS:
            raise ApiError(400, "INVALID_ASSET_REQUEST", "kind 必须为 image/video/audio/other")
        fhash = f"assets:{project or ''}:{owner_user_id or ''}:{archived}:{kind or ''}"
        after_at: str | None = None
        after_id: str | None = None
        if cursor is not None:
            cur = decode_cursor(cursor, expected_filter_hash=fhash)
            after_at, after_id = str(cur["at"]), str(cur["id"])
        rows = await self._repo.list_assets(
            project=project,
            owner_user_id=owner_user_id,
            archived=archived,
            kind=kind,
            limit=lim,
            after_updated_at=after_at,
            after_asset_id=after_id,
        )
        has_more = len(rows) > lim
        page = rows[:lim]
        next_cur = (
            encode_cursor({"at": page[-1].updated_at, "id": page[-1].asset_id}, filter_hash=fhash)
            if has_more and page
            else None
        )
        return AssetListResponse(items=[_to_asset_summary(r) for r in page], nextCursor=next_cur, hasMore=has_more)

    async def list_projects(self, *, owner_user_id: str | None = None) -> AssetProjectsResponse:
        groups = await self._repo.list_projects(owner_user_id=owner_user_id)
        return AssetProjectsResponse(
            projects=[
                AssetProjectGroup(project=g.project, assetCount=g.asset_count, latestUpdatedAt=g.latest_updated_at)
                for g in groups
            ]
        )

    async def get_asset(self, asset_id: str, *, owner_scope: str | None = None) -> AssetDetailResponse:
        row = await self._repo.get_asset(asset_id)
        if row is None or (owner_scope is not None and row.owner_user_id != owner_scope):
            raise ApiError(404, "OBJECT_NOT_FOUND", "素材不存在")
        return _to_asset_detail(row)

    async def upload_asset(
        self,
        *,
        raw_bytes: bytes,
        raw_filename_header: str | None,
        asset_id: str | None,
        name: str | None,
        kind: str,
        project: str,
        owner_user_id: str | None,
        expected_revision: int | None,
        enforce_quota: bool,
        quota_key: str | None = None,
    ) -> AssetDetailResponse:
        if not raw_bytes:
            raise ApiError(400, "INVALID_ASSET_REQUEST", "请选择非空媒体文件")
        if kind not in _VALID_KINDS:
            raise ApiError(400, "INVALID_ASSET_REQUEST", "kind 必须为 image/video/audio/other")
        proj = project.strip()
        if not proj or len(proj) > 128:
            raise ApiError(400, "INVALID_ASSET_REQUEST", "project 长度必须为 1 到 128")
        resolved_id = (asset_id or uuid.uuid4().hex[:16]).strip()
        if not _SAFE_ID_RE.fullmatch(resolved_id):
            raise ApiError(400, "INVALID_ASSET_REQUEST", "assetId 格式无效")

        safe_name = _sanitize_upload_filename(raw_filename_header)
        display_name = (name.strip() if name else safe_name)[:160]
        if not display_name:
            raise ApiError(400, "INVALID_ASSET_REQUEST", "素材名称不能为空")

        if enforce_quota and quota_key:
            self._quota.consume(quota_key, len(raw_bytes))

        digest = hashlib.sha256(raw_bytes).hexdigest()
        mime_type = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        relpath = f"{resolved_id}/{uuid.uuid4().hex[:12]}-{safe_name}"
        target = resolve_contained_path(self._blob_root, relpath)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_name(f".tmp-{uuid.uuid4().hex}-{target.name}")
        tmp_path.write_bytes(raw_bytes)
        os.replace(tmp_path, target)

        now_s = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        ver_record = {
            "relpath": relpath,
            "filename": safe_name,
            "mimeType": mime_type,
            "sizeBytes": len(raw_bytes),
            "sha256": digest,
            "createdAt": now_s,
        }
        try:
            saved = await self._repo.upsert_uploaded_asset(
                asset_id=resolved_id,
                project=proj,
                owner_user_id=owner_user_id,
                kind=kind,
                blob_relpath=relpath,
                version_record=ver_record,
                name=display_name,
                expected_revision=expected_revision,
            )
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return _to_asset_detail(saved)

    async def update_asset(
        self, asset_id: str, req: AssetUpdateRequest, *, owner_scope: str | None = None
    ) -> AssetDetailResponse:
        cur = await self._repo.get_asset(asset_id)
        if cur is None or (owner_scope is not None and cur.owner_user_id != owner_scope):
            raise ApiError(404, "OBJECT_NOT_FOUND", "素材不存在")
        next_meta = deepcopy(cur.metadata)
        if req.name is not None:
            next_meta["name"] = req.name.strip()
        if req.tags is not None:
            next_meta["tags"] = [str(t) for t in req.tags]
        if req.description is not None:
            next_meta["description"] = req.description
        updated = await self._repo.update_asset(
            asset_id,
            expected_revision=req.revision,
            archived=req.archived,
            metadata=next_meta,
            owner_scope=owner_scope,
        )
        return _to_asset_detail(updated)

    async def read_version_media(
        self,
        asset_id: str,
        version: int,
        *,
        principal: Principal,
        range_header: str | None,
        if_none_match: str | None,
        cache_control: str | None,
        method: str,
    ) -> OperationResult:
        if version < 1:
            raise ApiError(400, "INVALID_ASSET_REQUEST", "素材版本无效")
        row = await self._repo.get_asset(asset_id)
        if row is None or (principal.role != "admin" and row.owner_user_id != principal.user_id):
            raise ApiError(404, "OBJECT_NOT_FOUND", "素材不存在")

        ver_entry: dict[str, Any] | None = None
        for item in row.metadata.get("versions") or []:
            if isinstance(item, dict) and int(item.get("version") or 0) == version:
                ver_entry = item
                break
        if ver_entry is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "没有找到此素材版本")

        relpath = str(ver_entry.get("relpath") or "")
        mime_type = str(ver_entry.get("mimeType") or "application/octet-stream")
        if relpath:
            target = resolve_contained_path(self._blob_root, relpath)
        else:
            raw_fn = str(ver_entry.get("filename") or "").strip()
            if not raw_fn or raw_fn in (".", "..") or "/" in raw_fn or "\\" in raw_fn:
                raise ApiError(404, "OBJECT_NOT_FOUND", "素材二进制文件不存在")
            cand_blobs = resolve_contained_path(self._blob_root, f"blobs/{raw_fn}")
            cand_direct = resolve_contained_path(self._blob_root, raw_fn)
            target = cand_blobs if cand_blobs.is_file() else cand_direct
        if not target.is_file():
            raise ApiError(404, "OBJECT_NOT_FOUND", "素材二进制文件不存在")

        total_size = target.stat().st_size
        ver_sha = str(ver_entry.get("sha256") or "")
        if not ver_sha:
            ver_sha = hashlib.sha256(target.read_bytes()).hexdigest()
        etag = f'"{ver_sha[:16]}-{total_size}"'

        if _etag_matches(if_none_match, cache_control, etag):
            return OperationResult(
                status_code=304,
                headers={"ETag": etag, **_SECURITY_MEDIA_HEADERS},
            )

        if range_header is not None:
            parsed_range = _parse_single_byte_range(range_header, total_size)
            if parsed_range is None:
                return OperationResult(
                    status_code=416,
                    headers={
                        **_SECURITY_MEDIA_HEADERS,
                        "ETag": etag,
                        "Content-Range": f"bytes */{total_size}",
                        "Content-Length": "0",
                    },
                    raw_body=b"",
                    media_type=mime_type,
                )
            start, end = parsed_range
            chunk_len = (end - start) + 1
            if method == "HEAD":
                chunk = b""
            else:
                with target.open("rb") as fh:
                    fh.seek(start)
                    chunk = fh.read(chunk_len)
            return OperationResult(
                status_code=206,
                headers={
                    **_SECURITY_MEDIA_HEADERS,
                    "ETag": etag,
                    "Content-Range": f"bytes {start}-{end}/{total_size}",
                    "Content-Length": str(chunk_len),
                },
                raw_body=chunk,
                media_type=mime_type,
            )

        full_bytes = b"" if method == "HEAD" else target.read_bytes()
        return OperationResult(
            status_code=200,
            headers={
                **_SECURITY_MEDIA_HEADERS,
                "ETag": etag,
                "Content-Length": str(total_size),
            },
            raw_body=full_bytes,
            media_type=mime_type,
        )

    @staticmethod
    def _validate_shots(shots: list[ClipShotEntry]) -> None:
        if len(shots) > 360:
            raise ApiError(400, "INVALID_CLIP_SELECTION", "选片镜头最多支持 360 个")
        for idx, shot in enumerate(shots):
            if shot.index != idx + 1:
                raise ApiError(
                    400,
                    "INVALID_CLIP_SELECTION",
                    f"选片镜头 index 必须从 1 开始连续递增（第 {idx + 1} 条为 {shot.index}）",
                )

    async def list_clip_selections(
        self, *, owner_scope: str | None, limit: int = 20, cursor: str | None = None
    ) -> ClipSelectionListResponse:
        lim = self._parse_limit(limit)
        fhash = f"clips:{owner_scope or 'all'}"
        after_at: str | None = None
        after_id: str | None = None
        if cursor is not None:
            cur = decode_cursor(cursor, expected_filter_hash=fhash)
            after_at, after_id = str(cur["at"]), str(cur["id"])
        rows = await self._repo.list_clip_selections(
            owner_user_id=owner_scope, limit=lim, after_updated_at=after_at, after_selection_id=after_id
        )
        has_more = len(rows) > lim
        page = rows[:lim]
        next_cur = (
            encode_cursor({"at": page[-1].updated_at, "id": page[-1].selection_id}, filter_hash=fhash)
            if has_more and page
            else None
        )
        return ClipSelectionListResponse(items=[_to_clip_selection(r) for r in page], nextCursor=next_cur, hasMore=has_more)

    async def get_clip_selection(self, selection_id: str, *, owner_scope: str | None = None) -> ClipSelectionResponse:
        row = await self._repo.get_clip_selection(selection_id)
        if row is None or (owner_scope is not None and row.owner_user_id != owner_scope):
            raise ApiError(404, "OBJECT_NOT_FOUND", "选片清单不存在")
        return _to_clip_selection(row)

    async def save_clip_selection(
        self, req: SaveClipSelectionRequest, *, owner_user_id: str | None, require_owner_match: bool
    ) -> ClipSelectionResponse:
        self._validate_shots(req.shots)
        payload = {
            **deepcopy(req.metadata),
            "title": req.title.strip(),
            "runId": req.runId,
            "shots": [s.model_dump(mode="json") for s in req.shots],
        }
        row = await self._repo.save_clip_selection(
            req.selectionId,
            owner_user_id=owner_user_id,
            expected_revision=req.revision,
            payload=payload,
            require_owner_match=require_owner_match,
        )
        return _to_clip_selection(row)

    async def delete_clip_selection(
        self, selection_id: str, *, revision: int, owner_scope: str | None = None
    ) -> DeleteClipSelectionResponse:
        if revision < 1:
            raise ApiError(400, "INVALID_REQUEST", "revision 必须为正整数")
        await self._repo.delete_clip_selection(selection_id, expected_revision=revision, owner_scope=owner_scope)
        return DeleteClipSelectionResponse(selectionId=selection_id, deleted=True)
