"""Asset blob storage, Range/ETag media delivery, upload quota enforcement, and clip selection service."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Callable
from urllib.parse import unquote
import uuid
from uuid import UUID

from backend.contracts.registry import OperationResult
from backend.core.errors import ApiError
from backend.core.media import detect_media_mime_type, serve_media_file
from backend.core.pagination import decode_cursor, encode_cursor
from backend.core.security import Principal, UploadQuotaLimiter, resolve_contained_path
from backend.engine.queue import RunStore

from .models import (
    AssetDetailResponse,
    AssetKind,
    AssetListResponse,
    AssetProjectGroup,
    AssetProjectsResponse,
    AssetSummary,
    AssetUpdateRequest,
    AssetVersionEnvelopeResponse,
    AssetVersionInfo,
    AssetVersionPageResponse,
    ClipSelectionCandidatesResponse,
    ClipSelectionListResponse,
    ClipSelectionResponse,
    ClipShotEntry,
    DeleteClipSelectionResponse,
    PatchClipSelectionRequest,
    SaveClipSelectionRequest,
)
from .repo import AssetRepository, StoredAsset, StoredClipSelection
from .version_bytes import AssetVersionBytes

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_FILENAME_CHARS_RE = re.compile(r"[^A-Za-z0-9._-]+")
_VALID_KINDS: frozenset[str] = frozenset({"image", "video", "audio", "other"})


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
    # A non-ASCII stem such as 风景 used to turn 风景.png into "png", losing its MIME hint.
    stem, ext = os.path.splitext(decoded)
    if ext and not _SAFE_FILENAME_CHARS_RE.sub("", stem).strip("._"):
        decoded = "media" + ext
    cleaned = _SAFE_FILENAME_CHARS_RE.sub("_", decoded).strip("._")
    return cleaned[:120] if cleaned else "media.bin"


def _asset_media_url(asset_id: str, version: int) -> str:
    return f"/api/v1/assets/{asset_id}/versions/{version}/media"


MAX_REFERENCE_IMAGE_BYTES = 20 * 1024 * 1024


def _find_version_entry(row: StoredAsset, version: int) -> dict[str, Any] | None:
    for item in row.metadata.get("versions") or []:
        if not isinstance(item, dict):
            continue
        raw = item.get("version")
        if isinstance(raw, bool) or not isinstance(raw, int):
            continue
        if raw == version:
            return item
    return None


def _version_blob_target(blob_root: Path, row: StoredAsset, version_entry: dict[str, Any]) -> Path:
    relpath = str(version_entry.get("relpath") or "")
    if relpath:
        return resolve_contained_path(blob_root, relpath)
    raw_fn = str(version_entry.get("filename") or "").strip()
    if not raw_fn or raw_fn in (".", "..") or "/" in raw_fn or "\\" in raw_fn:
        raise ApiError(404, "OBJECT_NOT_FOUND", "素材二进制文件不存在")
    cand_blobs = resolve_contained_path(blob_root, f"blobs/{raw_fn}")
    cand_direct = resolve_contained_path(blob_root, raw_fn)
    return cand_blobs if cand_blobs.is_file() else cand_direct


def _looks_like_image_bytes(data: bytes) -> bool:
    signatures = (
        b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a",
        b"BM", b"II*\x00", b"MM\x00*",
    )
    if any(data.startswith(signature) for signature in signatures):
        return True
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in {
        b"avif", b"avis", b"mif1", b"msf1",
    }


def _to_asset_summary(row: StoredAsset) -> AssetSummary:
    cur_ver = max(1, int(row.metadata.get("currentVersion") or 1))
    versions_raw = row.metadata.get("versions") if isinstance(row.metadata.get("versions"), list) else []
    ver_count = max(1, len(versions_raw), cur_ver)
    raw_tags = row.metadata.get("tags")
    tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
    kind: AssetKind = row.kind if row.kind in _VALID_KINDS else "other"  # type: ignore[assignment]
    name = str(row.metadata.get("name") or row.asset_id)
    archived_at = row.metadata.get("archivedAt")
    if archived_at is not None:
        archived_at = str(archived_at)
    elif row.archived:
        archived_at = row.updated_at
    return AssetSummary(
        id=row.asset_id,
        assetId=row.asset_id,
        project=row.project,
        ownerUserId=row.owner_user_id,
        name=name,
        kind=kind,
        category=str(row.metadata.get("category") or "material"),
        group=str(row.metadata.get("group") or ""),
        description=str(row.metadata.get("description") or ""),
        archived=row.archived,
        archivedAt=archived_at,
        currentVersion=cur_ver,
        versionCount=ver_count,
        versionsOmitted=True,
        revision=max(1, row.revision),
        tags=tags,
        previewUrl=_asset_media_url(row.asset_id, cur_ver),
        createdAt=row.created_at,
        updatedAt=row.updated_at,
    )


def _to_version_info(row: StoredAsset, item: dict[str, Any], *, asset_name: str) -> AssetVersionInfo:
    ver_num = max(1, int(item.get("version") or 1))
    filename = str(item.get("filename") or "media.bin")
    orig_name = str(item.get("originalName") or filename)
    size_bytes = int(item.get("sizeBytes") or item.get("bytes") or 0)
    mime_type = detect_media_mime_type(item.get("mimeType"), orig_name, filename)
    preview_url = _asset_media_url(row.asset_id, ver_num)
    return AssetVersionInfo(
        version=ver_num,
        filename=filename,
        mimeType=mime_type,
        sizeBytes=size_bytes,
        bytes=size_bytes,
        originalName=orig_name,
        sha256=str(item.get("sha256") or ""),
        previewUrl=preview_url,
        createdAt=str(item.get("createdAt") or row.updated_at),
        parametersOmitted="parameters" in item and bool(item.get("parameters")),
        reference={
            "assetId": row.asset_id,
            "assetVersion": ver_num,
            "previewUrl": preview_url,
            "assetName": asset_name,
        },
        source=deepcopy(item["source"]) if isinstance(item.get("source"), dict) else None,
    )


def _to_asset_detail(row: StoredAsset) -> AssetDetailResponse:
    summary = _to_asset_summary(row)
    versions: list[AssetVersionInfo] = []
    for item in row.metadata.get("versions") or []:
        if isinstance(item, dict):
            versions.append(_to_version_info(row, item, asset_name=summary.name))
    extra_meta = {
        k: deepcopy(v)
        for k, v in row.metadata.items()
        if k not in ("name", "description", "category", "group", "tags", "archivedAt", "currentVersion", "versions")
    }
    reference = {
        "assetId": summary.assetId,
        "assetVersion": summary.currentVersion,
        "previewUrl": summary.previewUrl,
        "assetName": summary.name,
    }
    return AssetDetailResponse(
        **summary.model_dump(),
        versions=versions,
        metadata=extra_meta,
        asset=summary,
        reference=reference,
        nextAction="save_reference_or_list_asset_versions",
    )


def _resolve_shot_id(shot: dict[str, Any], idx: int) -> str:
    sid = shot.get("selectionShotId") or shot.get("shotId")
    if not sid and isinstance(shot.get("choice"), dict):
        sid = shot["choice"].get("shotId")
    return str(sid) if sid else f"shot-{idx + 1}"


def _to_clip_selection(row: StoredClipSelection) -> ClipSelectionResponse:
    shots_raw = row.payload.get("shots") if isinstance(row.payload.get("shots"), list) else []
    shots: list[ClipShotEntry] = []
    for idx, s in enumerate(shots_raw):
        if not isinstance(s, dict):
            continue
        norm = deepcopy(s)
        if "index" not in norm:
            norm["index"] = idx + 1
        sid = _resolve_shot_id(norm, idx)
        norm.setdefault("selectionShotId", sid)
        norm.setdefault("shotId", sid)
        shots.append(ClipShotEntry.model_validate(norm))
    extra = {
        k: deepcopy(v)
        for k, v in row.payload.items()
        if k not in ("title", "runId", "shots")
    }
    title = str(row.payload.get("title") or row.payload.get("name") or "")
    name = str(row.payload.get("name") or title or row.selection_id)
    run_id = row.payload.get("runId") if isinstance(row.payload.get("runId"), str) else None
    src_run = str(row.payload.get("sourceRunId") or run_id or "")
    scene_id = str(row.payload.get("sceneId") or "")
    gen_step = str(row.payload.get("generationStepId") or row.payload.get("stepId") or "")
    out_key = str(row.payload.get("outputKey") or "")
    created_at = str(row.payload.get("createdAt") or row.updated_at)
    last_run = row.payload.get("lastRunId") if isinstance(row.payload.get("lastRunId"), str) else None
    model = ClipSelectionResponse(
        id=row.selection_id,
        selectionId=row.selection_id,
        ownerUserId=row.owner_user_id,
        revision=row.revision,
        title=title,
        name=name,
        runId=run_id,
        sourceRunId=src_run,
        sceneId=scene_id,
        generationStepId=gen_step,
        outputKey=out_key,
        shots=shots,
        metadata=extra,
        createdAt=created_at,
        updatedAt=row.updated_at,
        lastRunId=last_run,
    )
    model.selection = model.model_dump(mode="json", exclude={"selection"})
    return model


class AssetService:
    """Service managing asset metadata, blob containment under data_dir, Range media reads, and clip selections."""

    def __init__(
        self,
        repo: AssetRepository,
        *,
        blob_root: Path,
        upload_quota: UploadQuotaLimiter | None = None,
        clock: Callable[[], datetime] | None = None,
        run_store: RunStore | None = None,
    ) -> None:
        self._repo = repo
        self._blob_root = blob_root.resolve()
        self._quota = upload_quota or UploadQuotaLimiter()
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._run_store = run_store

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
        q: str | None = None,
        category: str | None = None,
        group: str | None = None,
        tag: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> AssetListResponse:
        lim = self._parse_limit(limit)
        if kind is not None and kind not in _VALID_KINDS:
            raise ApiError(400, "INVALID_ASSET_REQUEST", "kind 必须为 image/video/audio/other")
        fhash = f"assets:{project or ''}:{owner_user_id or ''}:{archived}:{kind or ''}:{q or ''}:{category or ''}:{group or ''}:{tag or ''}"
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
            q=q,
            category=category,
            group=group,
            tag=tag,
            limit=lim,
            after_updated_at=after_at,
            after_asset_id=after_id,
        )
        total_count = await self._repo.count_assets(
            project=project,
            owner_user_id=owner_user_id,
            archived=archived,
            kind=kind,
            q=q,
            category=category,
            group=group,
            tag=tag,
        )
        has_more = len(rows) > lim
        page = rows[:lim]
        next_cur = (
            encode_cursor({"at": page[-1].updated_at, "id": page[-1].asset_id}, filter_hash=fhash)
            if has_more and page
            else None
        )
        summaries = [_to_asset_summary(r) for r in page]
        cat_rev = page[0].updated_at if page else "0"
        return AssetListResponse(
            schemaVersion=1,
            catalogRevision=cat_rev,
            items=summaries,
            assets=summaries,
            total=max(len(summaries), total_count),
            nextCursor=next_cur,
            hasMore=has_more,
            nextAction="get_asset",
        )

    async def list_projects(self, *, owner_user_id: str | None = None) -> AssetProjectsResponse:
        groups = await self._repo.list_projects(owner_user_id=owner_user_id)
        return AssetProjectsResponse(
            projects=[
                AssetProjectGroup(
                    project=g.project,
                    assetCount=g.asset_count,
                    count=g.asset_count,
                    latestUpdatedAt=g.latest_updated_at,
                )
                for g in groups
            ]
        )

    async def find_owned_summary(self, asset_id: str, *, owner_user_id: str) -> AssetSummary | None:
        """Preflight inline writes without exposing another user's record or expanding version history."""
        row = await self._repo.get_asset(asset_id)
        if row is None or row.owner_user_id != owner_user_id:
            return None
        return _to_asset_summary(row)

    async def get_asset(self, asset_id: str, *, owner_scope: str | None = None) -> AssetDetailResponse:
        row = await self._repo.get_asset(asset_id)
        if row is None or (owner_scope is not None and row.owner_user_id != owner_scope):
            raise ApiError(404, "OBJECT_NOT_FOUND", "素材不存在")
        return _to_asset_detail(row)

    async def list_asset_versions(
        self, asset_id: str, *, limit: int = 20, cursor: str | None = None, owner_scope: str | None = None
    ) -> AssetVersionPageResponse:
        lim = self._parse_limit(limit)
        row = await self._repo.get_asset(asset_id)
        if row is None or (owner_scope is not None and row.owner_user_id != owner_scope):
            raise ApiError(404, "OBJECT_NOT_FOUND", "素材不存在")
        summary = _to_asset_summary(row)
        raw_versions = [v for v in (row.metadata.get("versions") or []) if isinstance(v, dict)]
        infos = [_to_version_info(row, item, asset_name=summary.name) for item in raw_versions]
        infos.sort(key=lambda v: v.version, reverse=True)
        offset = 0
        if cursor is not None:
            cur = decode_cursor(cursor, expected_filter_hash=f"asset_vers:{asset_id}")
            offset = max(0, int(cur.get("offset") or 0))
        sliced = infos[offset : offset + lim + 1]
        has_more = len(sliced) > lim
        page = sliced[:lim]
        next_cur = encode_cursor({"offset": offset + lim}, filter_hash=f"asset_vers:{asset_id}") if has_more else None
        return AssetVersionPageResponse(
            schemaVersion=1,
            assetId=asset_id,
            revision=max(1, row.revision),
            versions=page,
            total=len(infos),
            hasMore=has_more,
            nextCursor=next_cur,
            nextAction="get_asset_version",
        )

    async def get_asset_version(
        self,
        asset_id: str,
        version: int,
        *,
        include_parameters: bool = False,
        parameters_offset: int = 0,
        parameters_limit: int = 16384,
        owner_scope: str | None = None,
    ) -> AssetVersionEnvelopeResponse:
        if version < 1:
            raise ApiError(400, "INVALID_ASSET_REQUEST", "素材版本无效")
        row = await self._repo.get_asset(asset_id)
        if row is None or (owner_scope is not None and row.owner_user_id != owner_scope):
            raise ApiError(404, "OBJECT_NOT_FOUND", "素材不存在")
        ver_entry: dict[str, Any] | None = None
        for item in row.metadata.get("versions") or []:
            if isinstance(item, dict) and int(item.get("version") or 0) == version:
                ver_entry = item
                break
        if ver_entry is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "没有找到此素材版本")
        asset_name = str(row.metadata.get("name") or row.asset_id)
        ver_info = _to_version_info(row, ver_entry, asset_name=asset_name)
        params_payload: dict[str, Any] | None = None
        if include_parameters and isinstance(ver_entry.get("parameters"), dict):
            raw_text = json.dumps(ver_entry["parameters"], ensure_ascii=False)
            total_chars = len(raw_text)
            off = max(0, min(parameters_offset, total_chars))
            lim = max(1, min(parameters_limit, 65536))
            chunk = raw_text[off : off + lim]
            has_more = (off + len(chunk)) < total_chars
            params_payload = {
                "encoding": "json",
                "totalChars": total_chars,
                "offset": off,
                "text": chunk,
                "hasMore": has_more,
                **({"nextOffset": off + len(chunk)} if has_more else {}),
            }
        return AssetVersionEnvelopeResponse(
            assetId=asset_id,
            revision=max(1, row.revision),
            version=ver_info,
            parameters=params_payload,
            nextAction="save_reference_or_read_parameters",
        )

    async def read_version_image_bytes(
        self, asset_id: str, version: int, *, principal: Principal
    ) -> AssetVersionBytes:
        """Read exact image bytes under the submitter's authority for run-reference materialization."""
        return await self.read_version_media_bytes(
            asset_id, version, expected_kind="image", principal=principal
        )

    async def read_version_media_bytes(
        self,
        asset_id: str,
        version: int,
        *,
        expected_kind: str,
        principal: Principal,
        max_bytes: int | None = None,
    ) -> AssetVersionBytes:
        """Read exact image/audio/video bytes under the submitter's authority."""
        if expected_kind not in ("image", "audio", "video"):
            raise ApiError(400, "INVALID_ASSET_REQUEST", "仅支持读取图片、音频或视频素材")
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise ApiError(400, "INVALID_ASSET_REQUEST", "素材版本无效")
        if not isinstance(asset_id, str) or not _SAFE_ID_RE.fullmatch(asset_id):
            raise ApiError(400, "INVALID_ASSET_REQUEST", "assetId 格式无效")
        if principal is None:
            raise ApiError(403, "ASSET_ACCESS_DENIED", "缺少提交用户身份，无法读取素材")
        row = await self._repo.get_asset(asset_id)
        if row is None or (principal.role != "admin" and row.owner_user_id != principal.user_id):
            raise ApiError(404, "OBJECT_NOT_FOUND", "素材不存在")
        kind_label = {"image": "图片", "audio": "音频", "video": "视频"}[expected_kind]
        if row.kind != expected_kind:
            raise ApiError(400, "INVALID_ASSET_MEDIA", f"参考素材不是{kind_label}")
        version_entry = _find_version_entry(row, version)
        if version_entry is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "没有找到此素材版本")
        target = _version_blob_target(self._blob_root, row, version_entry)
        if not target.is_file():
            raise ApiError(404, "OBJECT_NOT_FOUND", "素材二进制文件不存在")
        try:
            content = target.read_bytes()
        except OSError as exc:
            raise ApiError(502, "ASSET_MEDIA_UNREADABLE", "素材字节不可读") from exc
        if not content:
            raise ApiError(502, "ASSET_MEDIA_UNREADABLE", "素材字节为空")
        default_limits = {
            "image": MAX_REFERENCE_IMAGE_BYTES,
            "audio": 64 * 1024 * 1024,
            "video": 256 * 1024 * 1024,
        }
        limit = max_bytes if max_bytes is not None else default_limits[expected_kind]
        if len(content) > limit:
            mb = max(1, limit // (1024 * 1024))
            raise ApiError(413, "ASSET_MEDIA_TOO_LARGE", f"参考{kind_label}超过 {mb}MB")
        mime_type = detect_media_mime_type(
            str(version_entry.get("mimeType") or ""),
            str(version_entry.get("originalName") or ""),
            str(version_entry.get("filename") or ""),
            target.name,
        )
        if expected_kind == "image":
            if not mime_type.startswith("image/") and not _looks_like_image_bytes(content):
                raise ApiError(400, "INVALID_ASSET_MEDIA", "参考素材不是图片")
        elif expected_kind == "audio":
            if not mime_type.startswith("audio/"):
                raise ApiError(400, "INVALID_ASSET_MEDIA", "参考素材不是音频")
        elif not mime_type.startswith("video/") and b"ftyp" not in content[:16]:
            raise ApiError(400, "INVALID_ASSET_MEDIA", "参考素材不是视频")
        digest = hashlib.sha256(content).hexdigest()
        expected = str(version_entry.get("sha256") or "").strip().lower()
        if expected and expected != digest:
            raise ApiError(502, "ASSET_MEDIA_CORRUPT", "素材字节校验失败")
        filename = str(
            version_entry.get("originalName")
            or version_entry.get("filename")
            or row.metadata.get("name")
            or asset_id
        )
        return AssetVersionBytes(
            asset_id=asset_id,
            version=version,
            filename=filename,
            mime_type=mime_type,
            sha256=digest,
            content=content,
        )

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
        category: str | None = None,
        group: str | None = None,
        description: str | None = None,
        tags: list[str] | None = None,
        package_attempt: dict[str, str] | None = None,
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
        mime_type = detect_media_mime_type(None, safe_name)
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
            "originalName": safe_name,
            "mimeType": mime_type,
            "sizeBytes": len(raw_bytes),
            "bytes": len(raw_bytes),
            "sha256": digest,
            "createdAt": now_s,
        }
        if package_attempt is not None:
            # Internal-only upload context, deliberately absent from HTTP/MCP requests
            # and material labels. It travels with the immutable first version.
            ver_record["packageAttempt"] = deepcopy(package_attempt)
        extra_meta: dict[str, Any] = {}
        if category is not None:
            extra_meta["category"] = category
        if group is not None:
            extra_meta["group"] = group
        if description is not None:
            extra_meta["description"] = description
        if tags is not None:
            extra_meta["tags"] = tags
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
                extra_metadata=extra_meta or None,
            )
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return _to_asset_detail(saved)

    async def discard_package_upload(
        self,
        asset_id: str,
        *,
        package_run_id: str,
        owner_user_id: str | None,
        project: str,
        expected_sha256: str,
        attempt: str,
    ) -> None:
        row = await self._repo.get_asset(asset_id)
        if row is None or row.owner_user_id != owner_user_id or row.project != project or row.revision != 1:
            raise ApiError(409, "ASSET_SOURCE_UNVERIFIED", "本次上传不可回收")
        version = next((item for item in row.metadata.get("versions") or []
                       if isinstance(item, dict) and item.get("version") == 1), None)
        digest = str((version or {}).get("sha256") or "").strip().lower()
        context = (version or {}).get("packageAttempt")
        if (not digest or digest != expected_sha256.strip().lower()
                or not isinstance(context, dict) or context.get("packageRunId") != package_run_id
                or not attempt or context.get("token") != attempt):
            raise ApiError(409, "ASSET_SOURCE_UNVERIFIED", "本次上传不可回收")
        target = resolve_contained_path(self._blob_root, row.blob_relpath)
        quarantine = target.with_name(f".discard-{uuid.uuid4().hex}-{target.name}")
        quarantined = False
        original_bytes: bytes | None = None
        if target.exists():
            try:
                os.replace(target, quarantine)
            except OSError as exc:
                raise ApiError(409, "ASSET_CLEANUP_BLOCKED", "本次上传文件正被占用，素材记录保留") from exc
            quarantined = True
            try:
                original_bytes = quarantine.read_bytes()
                quarantine.unlink(missing_ok=True)
            except OSError as exc:
                self._restore_quarantined_blob(quarantine, target)
                raise ApiError(409, "ASSET_CLEANUP_BLOCKED", "本次上传文件暂不可回收，素材记录保留") from exc
        try:
            deleted = await self._repo.delete_package_upload(
                asset_id, owner_user_id=owner_user_id, project=project, blob_relpath=row.blob_relpath
            )
        except BaseException:
            if quarantined:
                self._restore_quarantined_blob(quarantine, target, original_bytes)
            raise
        if not deleted:
            if quarantined:
                self._restore_quarantined_blob(quarantine, target, original_bytes)
            raise ApiError(409, "ASSET_SOURCE_UNVERIFIED", "本次上传不可回收")

    @staticmethod
    def _restore_quarantined_blob(quarantine: Path, target: Path, original_bytes: bytes | None = None) -> None:
        if not quarantine.exists() and original_bytes is not None:
            with quarantine.open("xb") as handle:
                handle.write(original_bytes)
        if quarantine.exists() and not target.exists():
            try:
                os.replace(quarantine, target)
            except OSError:
                return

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
        if req.category is not None:
            next_meta["category"] = req.category
        if req.group is not None:
            next_meta["group"] = req.group
        archived = req.archived
        if req.archivedAt is not None:
            if req.archivedAt == "":
                next_meta.pop("archivedAt", None)
                if archived is None:
                    archived = False
            else:
                next_meta["archivedAt"] = req.archivedAt
                if archived is None:
                    archived = True
        updated = await self._repo.update_asset(
            asset_id,
            expected_revision=req.revision,
            archived=archived,
            metadata=next_meta,
            project=req.project.strip() if req.project is not None else None,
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
        preview_width: int | None = None,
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

        return serve_media_file(
            target,
            declared_mime=str(ver_entry.get("mimeType") or ""),
            filename_hints=(
                str(ver_entry.get("originalName") or ""),
                str(ver_entry.get("filename") or ""),
                str(row.metadata.get("name") or ""),
            ),
            sha256_hint=str(ver_entry.get("sha256") or "") or None,
            range_header=range_header,
            if_none_match=if_none_match,
            cache_control=cache_control,
            method=method,
            preview_width=preview_width,
            immutable_cache=True,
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
        self, *, owner_scope: str | None, run_id: str | None = None, limit: int = 20, cursor: str | None = None
    ) -> ClipSelectionListResponse:
        lim = self._parse_limit(limit)
        fhash = f"clips:{owner_scope or 'all'}:{run_id or ''}"
        after_at: str | None = None
        after_id: str | None = None
        if cursor is not None:
            cur = decode_cursor(cursor, expected_filter_hash=fhash)
            after_at, after_id = str(cur["at"]), str(cur["id"])
        rows = await self._repo.list_clip_selections(
            owner_user_id=owner_scope, run_id=run_id, limit=lim, after_updated_at=after_at, after_selection_id=after_id
        )
        has_more = len(rows) > lim
        page = rows[:lim]
        next_cur = (
            encode_cursor({"at": page[-1].updated_at, "id": page[-1].selection_id}, filter_hash=fhash)
            if has_more and page
            else None
        )
        items = [_to_clip_selection(r) for r in page]
        return ClipSelectionListResponse(items=items, selections=items, nextCursor=next_cur, hasMore=has_more)

    async def get_clip_selection(self, selection_id: str, *, owner_scope: str | None = None) -> ClipSelectionResponse:
        row = await self._repo.get_clip_selection(selection_id)
        if row is None or (owner_scope is not None and row.owner_user_id != owner_scope):
            raise ApiError(404, "OBJECT_NOT_FOUND", "选片清单不存在")
        return _to_clip_selection(row)

    async def _derive_shots_from_source_run(
        self, run_id: str, step_id: str, output_key: str, *, owner_user_id: str | None, allow_cross_owner: bool
    ) -> list[dict[str, Any]]:
        if not run_id or not step_id or not output_key:
            return []
        try:
            parsed = UUID(run_id)
        except (ValueError, AttributeError):
            return []
        source_run = await self._run_store.get_run(parsed)
        if source_run is None:
            return []
        if not allow_cross_owner and owner_user_id is not None and source_run.owner_user_id not in (None, owner_user_id):
            raise ApiError(404, "OBJECT_NOT_FOUND", "来源运行记录不存在")
        wf = source_run.snapshot.get("workflow") if isinstance(source_run.snapshot, dict) else {}
        step = next(
            (s for s in (wf.get("steps") or []) if isinstance(s, dict) and str(s.get("id")) == step_id),
            None,
        )
        if not step:
            return []
        execution = step.get("execution") if isinstance(step.get("execution"), dict) else {}
        source_ref = str(execution.get("sourceRef") or "")
        if not source_ref.startswith("input."):
            return []
        key = source_ref.split(".", 1)[1]
        submission = source_run.submission if isinstance(source_run.submission, dict) else {}
        items = submission.get("inputValues")
        items = items.get(key) if isinstance(items, dict) else None
        if not isinstance(items, list) or not items or len(items) > 360:
            return []
        shots: list[dict[str, Any]] = []
        for index, value in enumerate(items):
            sid = f"shot-{index + 1}"
            shots.append({"index": index + 1, "selectionShotId": sid, "shotId": sid, "value": deepcopy(value)})
        return shots

    async def save_clip_selection(
        self, req: SaveClipSelectionRequest, *, owner_user_id: str | None, require_owner_match: bool
    ) -> ClipSelectionResponse:
        sel_id = req.selectionId.strip() or uuid.uuid4().hex
        if not _SAFE_ID_RE.fullmatch(sel_id):
            raise ApiError(400, "INVALID_ASSET_REQUEST", "selectionId 格式无效")
        self._validate_shots(req.shots)
        title = (req.title or req.name or "").strip()
        source_run_id = req.sourceRunId or req.runId or ""
        shots: list[dict[str, Any]] = []
        if req.shots:
            for idx, shot in enumerate(req.shots):
                entry = shot.model_dump(mode="json")
                sid = _resolve_shot_id(entry, idx)
                entry.setdefault("selectionShotId", sid)
                entry.setdefault("shotId", sid)
                shots.append(entry)
        else:
            derived = await self._derive_shots_from_source_run(
                source_run_id,
                str(req.stepId or ""),
                str(req.outputKey or ""),
                owner_user_id=owner_user_id,
                allow_cross_owner=not require_owner_match,
            )
            shots = derived
        payload = {
            **deepcopy(req.metadata),
            "title": title,
            "name": req.name or title,
            "runId": req.runId or req.sourceRunId,
            "sourceRunId": source_run_id,
            **({"generationStepId": req.stepId} if req.stepId else {}),
            **({"outputKey": req.outputKey} if req.outputKey else {}),
            "shots": shots,
        }
        row = await self._repo.save_clip_selection(
            sel_id,
            owner_user_id=owner_user_id,
            expected_revision=req.revision,
            payload=payload,
            require_owner_match=require_owner_match,
        )
        return _to_clip_selection(row)

    async def patch_clip_selection(
        self,
        selection_id: str,
        req: PatchClipSelectionRequest,
        *,
        owner_scope: str | None = None,
    ) -> ClipSelectionResponse:
        cur = await self._repo.get_clip_selection(selection_id)
        if cur is None or (owner_scope is not None and cur.owner_user_id != owner_scope):
            raise ApiError(404, "OBJECT_NOT_FOUND", "选片清单不存在")
        next_payload = deepcopy(cur.payload)
        if req.name is not None:
            next_payload["name"] = req.name.strip()
            next_payload["title"] = req.name.strip()
        shots = [deepcopy(s) for s in (next_payload.get("shots") or []) if isinstance(s, dict)]
        if req.shotId is not None:
            for s in shots:
                if s.get("shotId") == req.shotId or s.get("selectionShotId") == req.shotId:
                    if req.source is None:
                        s.pop("choice", None)
                    else:
                        s["choice"] = {"shotId": req.shotId, "source": deepcopy(req.source)}
                    break
        if req.shotOrder is not None:
            by_id = {str(s.get("shotId") or s.get("selectionShotId") or ""): s for s in shots}
            reordered = [by_id[sid] for sid in req.shotOrder if sid in by_id]
            for s in shots:
                sid = str(s.get("shotId") or s.get("selectionShotId") or "")
                if sid not in req.shotOrder:
                    reordered.append(s)
            shots = reordered
        next_payload["shots"] = shots
        saved = await self._repo.save_clip_selection(
            selection_id,
            owner_user_id=cur.owner_user_id,
            expected_revision=req.revision,
            payload=next_payload,
            require_owner_match=owner_scope is not None,
        )
        return _to_clip_selection(saved)

    async def get_clip_candidates(
        self, selection_id: str, *, owner_scope: str | None = None
    ) -> ClipSelectionCandidatesResponse:
        row = await self._repo.get_clip_selection(selection_id)
        if row is None or (owner_scope is not None and row.owner_user_id != owner_scope):
            raise ApiError(404, "OBJECT_NOT_FOUND", "选片清单不存在")
        shots_out: list[dict[str, Any]] = []
        for idx, s in enumerate(row.payload.get("shots") or []):
            if not isinstance(s, dict):
                continue
            sid = _resolve_shot_id(s, idx)
            choice = s.get("choice") if isinstance(s.get("choice"), dict) else None
            cands: list[dict[str, Any]] = []
            if choice and isinstance(choice.get("source"), dict):
                src = choice["source"]
                aid = choice.get("assetId")
                aver = choice.get("assetVersion")
                purl = _asset_media_url(str(aid), int(aver)) if aid and aver else ""
                cands.append({"source": src, "previewUrl": purl, "runTitle": "", "createdAt": row.updated_at})
            shots_out.append({"shotId": sid, "candidates": cands})
        return ClipSelectionCandidatesResponse(shots=shots_out)

    async def delete_clip_selection(
        self, selection_id: str, *, revision: int, owner_scope: str | None = None
    ) -> DeleteClipSelectionResponse:
        if revision < 1:
            raise ApiError(400, "INVALID_REQUEST", "revision 必须为正整数")
        await self._repo.delete_clip_selection(selection_id, expected_revision=revision, owner_scope=owner_scope)
        return DeleteClipSelectionResponse(selectionId=selection_id, deleted=True)
