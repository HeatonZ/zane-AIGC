"""Repository layer for normalized assets and clip_selections tables."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from typing import Any, Protocol

from backend.core.db import Database
from backend.core.errors import ApiError


def _iso(val: Any) -> str:
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(val)


def _loads_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    return deepcopy(raw) if isinstance(raw, dict) else {}


@dataclass(frozen=True, slots=True)
class StoredAsset:
    asset_id: str
    project: str
    owner_user_id: str | None
    kind: str
    archived: bool
    blob_relpath: str
    metadata: dict[str, Any]
    revision: int
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class StoredProjectGroup:
    project: str
    asset_count: int
    latest_updated_at: str


@dataclass(frozen=True, slots=True)
class StoredClipSelection:
    selection_id: str
    owner_user_id: str | None
    revision: int
    payload: dict[str, Any]
    updated_at: str


class AssetRepository(Protocol):
    async def list_assets(
        self,
        *,
        project: str | None,
        owner_user_id: str | None,
        archived: bool | None,
        kind: str | None,
        q: str | None = None,
        category: str | None = None,
        group: str | None = None,
        tag: str | None = None,
        limit: int,
        after_updated_at: str | None,
        after_asset_id: str | None,
    ) -> list[StoredAsset]: ...
    async def count_assets(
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
    ) -> int: ...
    async def list_projects(self, *, owner_user_id: str | None) -> list[StoredProjectGroup]: ...
    async def get_asset(self, asset_id: str) -> StoredAsset | None: ...
    async def upsert_uploaded_asset(
        self,
        *,
        asset_id: str,
        project: str,
        owner_user_id: str | None,
        kind: str,
        blob_relpath: str,
        version_record: dict[str, Any],
        name: str,
        expected_revision: int | None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> StoredAsset: ...
    async def delete_package_upload(
        self, asset_id: str, *, owner_user_id: str | None, project: str,
        blob_relpath: str,
    ) -> bool: ...
    async def update_asset(
        self,
        asset_id: str,
        *,
        expected_revision: int,
        archived: bool | None,
        metadata: dict[str, Any] | None,
        project: str | None = None,
        owner_scope: str | None = None,
    ) -> StoredAsset: ...

    async def list_clip_selections(
        self,
        *,
        owner_user_id: str | None,
        run_id: str | None = None,
        limit: int,
        after_updated_at: str | None,
        after_selection_id: str | None,
    ) -> list[StoredClipSelection]: ...
    async def get_clip_selection(self, selection_id: str) -> StoredClipSelection | None: ...
    async def save_clip_selection(
        self,
        selection_id: str,
        *,
        owner_user_id: str | None,
        expected_revision: int | None,
        payload: dict[str, Any],
        require_owner_match: bool = False,
    ) -> StoredClipSelection: ...
    async def delete_clip_selection(
        self,
        selection_id: str,
        *,
        expected_revision: int,
        owner_scope: str | None = None,
    ) -> None: ...


class MemoryAssetRepo:
    """In-memory asset & clip_selection repository with per-record locking."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._assets: dict[str, StoredAsset] = {}
        self._selections: dict[str, StoredClipSelection] = {}
        self._asset_locks: dict[str, asyncio.Lock] = {}
        self._sel_locks: dict[str, asyncio.Lock] = {}

    def _now(self) -> str:
        return self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    def _filter_assets(
        self,
        *,
        project: str | None,
        owner_user_id: str | None,
        archived: bool | None,
        kind: str | None,
        q: str | None,
        category: str | None,
        group: str | None,
        tag: str | None,
    ) -> list[StoredAsset]:
        rows = list(self._assets.values())
        if project is not None:
            rows = [r for r in rows if r.project == project]
        if owner_user_id is not None:
            rows = [r for r in rows if r.owner_user_id == owner_user_id]
        if archived is not None:
            rows = [r for r in rows if r.archived == archived]
        if kind is not None:
            rows = [r for r in rows if r.kind == kind]
        if category is not None and category.strip():
            cat = category.strip()
            rows = [r for r in rows if str(r.metadata.get("category") or "material") == cat]
        if group is not None and group.strip():
            grp = group.strip()
            rows = [r for r in rows if str(r.metadata.get("group") or "") == grp]
        if tag is not None and tag.strip():
            tg = tag.strip()
            rows = [r for r in rows if tg in [str(t) for t in (r.metadata.get("tags") or [])]]
        if q is not None and q.strip():
            ql = q.strip().lower()
            rows = [
                r
                for r in rows
                if ql in r.asset_id.lower()
                or ql in str(r.metadata.get("name") or "").lower()
                or ql in str(r.metadata.get("description") or "").lower()
                or ql in r.project.lower()
            ]
        return rows

    async def count_assets(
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
    ) -> int:
        return len(
            self._filter_assets(
                project=project,
                owner_user_id=owner_user_id,
                archived=archived,
                kind=kind,
                q=q,
                category=category,
                group=group,
                tag=tag,
            )
        )

    async def list_assets(
        self,
        *,
        project: str | None,
        owner_user_id: str | None,
        archived: bool | None,
        kind: str | None,
        q: str | None = None,
        category: str | None = None,
        group: str | None = None,
        tag: str | None = None,
        limit: int,
        after_updated_at: str | None,
        after_asset_id: str | None,
    ) -> list[StoredAsset]:
        rows = self._filter_assets(
            project=project,
            owner_user_id=owner_user_id,
            archived=archived,
            kind=kind,
            q=q,
            category=category,
            group=group,
            tag=tag,
        )
        rows.sort(key=lambda r: (r.updated_at, r.asset_id), reverse=True)
        if after_updated_at is not None and after_asset_id is not None:
            rows = [r for r in rows if (r.updated_at, r.asset_id) < (after_updated_at, after_asset_id)]
        return [deepcopy(r) for r in rows[: limit + 1]]

    async def list_projects(self, *, owner_user_id: str | None) -> list[StoredProjectGroup]:
        grouped: dict[str, list[StoredAsset]] = {}
        for row in self._assets.values():
            if row.archived:
                continue
            if owner_user_id is not None and row.owner_user_id != owner_user_id:
                continue
            grouped.setdefault(row.project, []).append(row)
        out = [
            StoredProjectGroup(project=proj, asset_count=len(items), latest_updated_at=max(i.updated_at for i in items))
            for proj, items in grouped.items()
        ]
        out.sort(key=lambda g: (g.latest_updated_at, g.project), reverse=True)
        return out

    async def get_asset(self, asset_id: str) -> StoredAsset | None:
        row = self._assets.get(asset_id)
        return deepcopy(row) if row else None

    async def upsert_uploaded_asset(
        self,
        *,
        asset_id: str,
        project: str,
        owner_user_id: str | None,
        kind: str,
        blob_relpath: str,
        version_record: dict[str, Any],
        name: str,
        expected_revision: int | None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> StoredAsset:
        async with self._asset_locks.setdefault(asset_id, asyncio.Lock()):
            cur = self._assets.get(asset_id)
            now = self._now()
            extra = deepcopy(extra_metadata or {})
            if cur is None:
                if expected_revision is not None and expected_revision != 0:
                    raise ApiError(409, "ASSET_REVISION_CONFLICT", "素材已被修改，请刷新后重试", details={"currentRevision": 0})
                ver = deepcopy(version_record)
                ver["version"] = 1
                meta = {
                    "name": name,
                    "description": str(extra.get("description") or ""),
                    "category": str(extra.get("category") or "material"),
                    "group": str(extra.get("group") or ""),
                    "tags": list(extra.get("tags") or []),
                    "currentVersion": 1,
                    "versions": [ver],
                }
                row = StoredAsset(asset_id, project, owner_user_id, kind, False, blob_relpath, meta, 1, now, now)
                self._assets[asset_id] = row
                return deepcopy(row)
            if owner_user_id is not None and cur.owner_user_id != owner_user_id:
                raise ApiError(409, "ASSET_ALREADY_EXISTS", "素材 ID 已被占用")
            if expected_revision is None or cur.revision != expected_revision:
                raise ApiError(409, "ASSET_REVISION_CONFLICT", "素材已被修改，请刷新后重试", details={"currentRevision": cur.revision})
            versions = list(cur.metadata.get("versions") or [])
            next_ver_num = int(cur.metadata.get("currentVersion") or len(versions) or 0) + 1
            ver = deepcopy(version_record)
            ver["version"] = next_ver_num
            versions.append(ver)
            next_meta = {**deepcopy(cur.metadata), **extra, "name": name, "currentVersion": next_ver_num, "versions": versions}
            row = StoredAsset(
                asset_id,
                cur.project,
                cur.owner_user_id,
                cur.kind,
                cur.archived,
                blob_relpath,
                next_meta,
                cur.revision + 1,
                cur.created_at,
                now,
            )
            self._assets[asset_id] = row
            return deepcopy(row)

    async def delete_package_upload(
        self,
        asset_id: str,
        *,
        owner_user_id: str | None,
        project: str,
        blob_relpath: str,
    ) -> bool:
        async with self._asset_locks.setdefault(asset_id, asyncio.Lock()):
            cur = self._assets.get(asset_id)
            if (cur is None or cur.owner_user_id != owner_user_id or cur.project != project
                    or cur.blob_relpath != blob_relpath or cur.revision != 1):
                return False
            self._assets.pop(asset_id, None)
            return True

    async def update_asset(
        self,
        asset_id: str,
        *,
        expected_revision: int,
        archived: bool | None,
        metadata: dict[str, Any] | None,
        project: str | None = None,
        owner_scope: str | None = None,
    ) -> StoredAsset:
        async with self._asset_locks.setdefault(asset_id, asyncio.Lock()):
            cur = self._assets.get(asset_id)
            if cur is None or (owner_scope is not None and cur.owner_user_id != owner_scope):
                raise ApiError(404, "OBJECT_NOT_FOUND", "素材不存在")
            if cur.revision != expected_revision:
                raise ApiError(409, "ASSET_REVISION_CONFLICT", "素材已被修改，请刷新后重试", details={"currentRevision": cur.revision})
            row = StoredAsset(
                cur.asset_id,
                project if project is not None else cur.project,
                cur.owner_user_id,
                cur.kind,
                archived if archived is not None else cur.archived,
                cur.blob_relpath,
                deepcopy(metadata) if metadata is not None else deepcopy(cur.metadata),
                cur.revision + 1,
                cur.created_at,
                self._now(),
            )
            self._assets[asset_id] = row
            return deepcopy(row)

    async def list_clip_selections(
        self,
        *,
        owner_user_id: str | None,
        run_id: str | None = None,
        limit: int,
        after_updated_at: str | None,
        after_selection_id: str | None,
    ) -> list[StoredClipSelection]:
        rows = list(self._selections.values())
        if owner_user_id is not None:
            rows = [r for r in rows if r.owner_user_id == owner_user_id]
        if run_id is not None and run_id.strip():
            rid = run_id.strip()
            rows = [r for r in rows if r.payload.get("runId") == rid or r.payload.get("sourceRunId") == rid]
        rows.sort(key=lambda r: (r.updated_at, r.selection_id), reverse=True)
        if after_updated_at is not None and after_selection_id is not None:
            rows = [r for r in rows if (r.updated_at, r.selection_id) < (after_updated_at, after_selection_id)]
        return [deepcopy(r) for r in rows[: limit + 1]]

    async def get_clip_selection(self, selection_id: str) -> StoredClipSelection | None:
        row = self._selections.get(selection_id)
        return deepcopy(row) if row else None

    async def save_clip_selection(
        self,
        selection_id: str,
        *,
        owner_user_id: str | None,
        expected_revision: int | None,
        payload: dict[str, Any],
        require_owner_match: bool = False,
    ) -> StoredClipSelection:
        async with self._sel_locks.setdefault(selection_id, asyncio.Lock()):
            cur = self._selections.get(selection_id)
            now = self._now()
            if cur is None:
                if expected_revision is not None and expected_revision != 0:
                    raise ApiError(409, "CLIP_SELECTION_REVISION_CONFLICT", "选片清单版本冲突", details={"currentRevision": 0})
                row = StoredClipSelection(selection_id, owner_user_id, 1, deepcopy(payload), now)
                self._selections[selection_id] = row
                return deepcopy(row)
            if require_owner_match and cur.owner_user_id != owner_user_id:
                raise ApiError(404, "OBJECT_NOT_FOUND", "选片清单不存在")
            if expected_revision is None or cur.revision != expected_revision:
                raise ApiError(409, "CLIP_SELECTION_REVISION_CONFLICT", "选片清单版本冲突", details={"currentRevision": cur.revision})
            row = StoredClipSelection(selection_id, cur.owner_user_id, cur.revision + 1, deepcopy(payload), now)
            self._selections[selection_id] = row
            return deepcopy(row)

    async def delete_clip_selection(
        self,
        selection_id: str,
        *,
        expected_revision: int,
        owner_scope: str | None = None,
    ) -> None:
        async with self._sel_locks.setdefault(selection_id, asyncio.Lock()):
            cur = self._selections.get(selection_id)
            if cur is None or (owner_scope is not None and cur.owner_user_id != owner_scope):
                raise ApiError(404, "OBJECT_NOT_FOUND", "选片清单不存在")
            if cur.revision != expected_revision:
                raise ApiError(409, "CLIP_SELECTION_REVISION_CONFLICT", "选片清单版本冲突", details={"currentRevision": cur.revision})
            self._selections.pop(selection_id, None)


class PostgresAssetRepo:
    """PostgreSQL 19 repository matching 0001_foundation.sql assets and clip_selections tables."""

    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _asset(r: tuple[Any, ...]) -> StoredAsset:
        return StoredAsset(r[0], r[1], r[2], r[3], bool(r[4]), r[5], _loads_obj(r[6]), int(r[7]), _iso(r[8]), _iso(r[9]))

    @staticmethod
    def _pg_asset_clauses(
        *,
        project: str | None,
        owner_user_id: str | None,
        archived: bool | None,
        kind: str | None,
        q: str | None,
        category: str | None,
        group: str | None,
        tag: str | None,
    ) -> tuple[list[str], list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if project is not None:
            clauses.append("project = %s")
            params.append(project)
        if owner_user_id is not None:
            clauses.append("owner_user_id = %s")
            params.append(owner_user_id)
        if archived is not None:
            clauses.append("archived = %s")
            params.append(archived)
        if kind is not None:
            clauses.append("kind = %s")
            params.append(kind)
        if category is not None and category.strip():
            clauses.append("COALESCE(metadata_jsonb->>'category', 'material') = %s")
            params.append(category.strip())
        if group is not None and group.strip():
            clauses.append("COALESCE(metadata_jsonb->>'group', '') = %s")
            params.append(group.strip())
        if tag is not None and tag.strip():
            clauses.append("COALESCE(metadata_jsonb->'tags', '[]'::jsonb) @> %s::jsonb")
            params.append(json.dumps([tag.strip()]))
        if q is not None and q.strip():
            like = f"%{q.strip()}%"
            clauses.append(
                "(asset_id ILIKE %s OR project ILIKE %s OR COALESCE(metadata_jsonb->>'name', '') ILIKE %s OR COALESCE(metadata_jsonb->>'description', '') ILIKE %s)"
            )
            params.extend([like, like, like, like])
        return clauses, params

    async def count_assets(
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
    ) -> int:
        clauses, params = self._pg_asset_clauses(
            project=project,
            owner_user_id=owner_user_id,
            archived=archived,
            kind=kind,
            q=q,
            category=category,
            group=group,
            tag=tag,
        )
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        async with self._db.read_only_tx() as cur:
            await cur.execute(f"SELECT COUNT(*)::bigint FROM assets {where}", tuple(params))
            return int((await cur.fetchone())[0])

    async def list_assets(
        self,
        *,
        project: str | None,
        owner_user_id: str | None,
        archived: bool | None,
        kind: str | None,
        q: str | None = None,
        category: str | None = None,
        group: str | None = None,
        tag: str | None = None,
        limit: int,
        after_updated_at: str | None,
        after_asset_id: str | None,
    ) -> list[StoredAsset]:
        clauses, params = self._pg_asset_clauses(
            project=project,
            owner_user_id=owner_user_id,
            archived=archived,
            kind=kind,
            q=q,
            category=category,
            group=group,
            tag=tag,
        )
        if after_updated_at is not None and after_asset_id is not None:
            clauses.append("(updated_at, asset_id) < (%s::timestamptz, %s)")
            params.extend([after_updated_at, after_asset_id])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit + 1)
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                f"""
                SELECT asset_id, project, owner_user_id, kind, archived, blob_relpath,
                       metadata_jsonb, revision, created_at, updated_at
                FROM assets
                {where}
                ORDER BY updated_at DESC, asset_id DESC
                LIMIT %s
                """,
                tuple(params),
            )
            return [self._asset(r) for r in await cur.fetchall()]

    async def list_projects(self, *, owner_user_id: str | None) -> list[StoredProjectGroup]:
        async with self._db.read_only_tx() as cur:
            if owner_user_id is not None:
                await cur.execute(
                    """
                    SELECT project, COUNT(*)::bigint, MAX(updated_at)
                    FROM assets WHERE archived = FALSE AND owner_user_id = %s
                    GROUP BY project ORDER BY MAX(updated_at) DESC, project DESC
                    """,
                    (owner_user_id,),
                )
            else:
                await cur.execute(
                    """
                    SELECT project, COUNT(*)::bigint, MAX(updated_at)
                    FROM assets WHERE archived = FALSE
                    GROUP BY project ORDER BY MAX(updated_at) DESC, project DESC
                    """
                )
            return [StoredProjectGroup(r[0], int(r[1]), _iso(r[2])) for r in await cur.fetchall()]

    async def get_asset(self, asset_id: str) -> StoredAsset | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                """
                SELECT asset_id, project, owner_user_id, kind, archived, blob_relpath,
                       metadata_jsonb, revision, created_at, updated_at
                FROM assets WHERE asset_id = %s
                """,
                (asset_id,),
            )
            r = await cur.fetchone()
            return self._asset(r) if r else None

    async def upsert_uploaded_asset(
        self,
        *,
        asset_id: str,
        project: str,
        owner_user_id: str | None,
        kind: str,
        blob_relpath: str,
        version_record: dict[str, Any],
        name: str,
        expected_revision: int | None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> StoredAsset:
        extra = deepcopy(extra_metadata or {})
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                SELECT asset_id, project, owner_user_id, kind, archived, blob_relpath,
                       metadata_jsonb, revision, created_at, updated_at
                FROM assets WHERE asset_id = %s FOR UPDATE
                """,
                (asset_id,),
            )
            r = await cur.fetchone()
            if r is None:
                if expected_revision is not None and expected_revision != 0:
                    raise ApiError(409, "ASSET_REVISION_CONFLICT", "素材已被修改，请刷新后重试", details={"currentRevision": 0})
                ver = deepcopy(version_record)
                ver["version"] = 1
                meta = {
                    "name": name,
                    "description": str(extra.get("description") or ""),
                    "category": str(extra.get("category") or "material"),
                    "group": str(extra.get("group") or ""),
                    "tags": list(extra.get("tags") or []),
                    "currentVersion": 1,
                    "versions": [ver],
                }
                await cur.execute(
                    """
                    INSERT INTO assets (asset_id, project, owner_user_id, kind, archived, blob_relpath, metadata_jsonb, revision)
                    VALUES (%s, %s, %s, %s, FALSE, %s, %s::jsonb, 1)
                    ON CONFLICT (asset_id) DO NOTHING
                    RETURNING asset_id, project, owner_user_id, kind, archived, blob_relpath,
                              metadata_jsonb, revision, created_at, updated_at
                    """,
                    (asset_id, project, owner_user_id, kind, blob_relpath, json.dumps(meta, ensure_ascii=False)),
                )
                out = await cur.fetchone()
                if out is None:
                    await cur.execute("SELECT owner_user_id, revision FROM assets WHERE asset_id = %s", (asset_id,))
                    now_row = await cur.fetchone()
                    if now_row and owner_user_id is not None and now_row[0] != owner_user_id:
                        raise ApiError(409, "ASSET_ALREADY_EXISTS", "素材 ID 已被占用")
                    raise ApiError(409, "ASSET_REVISION_CONFLICT", "素材已被修改，请刷新后重试", details={"currentRevision": int(now_row[1]) if now_row else 1})
                return self._asset(out)
            else:
                cur_row = self._asset(r)
                if owner_user_id is not None and cur_row.owner_user_id != owner_user_id:
                    raise ApiError(409, "ASSET_ALREADY_EXISTS", "素材 ID 已被占用")
                if expected_revision is None or cur_row.revision != expected_revision:
                    raise ApiError(409, "ASSET_REVISION_CONFLICT", "素材已被修改，请刷新后重试", details={"currentRevision": cur_row.revision})
                versions = list(cur_row.metadata.get("versions") or [])
                next_ver_num = int(cur_row.metadata.get("currentVersion") or len(versions) or 0) + 1
                ver = deepcopy(version_record)
                ver["version"] = next_ver_num
                versions.append(ver)
                next_meta = {**cur_row.metadata, **extra, "name": name, "currentVersion": next_ver_num, "versions": versions}
                await cur.execute(
                    """
                    UPDATE assets
                    SET blob_relpath = %s, metadata_jsonb = %s::jsonb, revision = revision + 1, updated_at = clock_timestamp()
                    WHERE asset_id = %s AND revision = %s
                    RETURNING asset_id, project, owner_user_id, kind, archived, blob_relpath,
                              metadata_jsonb, revision, created_at, updated_at
                    """,
                    (blob_relpath, json.dumps(next_meta, ensure_ascii=False), asset_id, expected_revision),
                )
                out = await cur.fetchone()
                assert out is not None
                return self._asset(out)

    async def delete_package_upload(
        self,
        asset_id: str,
        *,
        owner_user_id: str | None,
        project: str,
        blob_relpath: str,
    ) -> bool:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """DELETE FROM assets WHERE asset_id = %s AND owner_user_id IS NOT DISTINCT FROM %s
                   AND project = %s AND blob_relpath = %s AND revision = 1 RETURNING asset_id""",
                (asset_id, owner_user_id, project, blob_relpath),
            )
            return await cur.fetchone() is not None

    async def update_asset(
        self,
        asset_id: str,
        *,
        expected_revision: int,
        archived: bool | None,
        metadata: dict[str, Any] | None,
        project: str | None = None,
        owner_scope: str | None = None,
    ) -> StoredAsset:
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                SELECT asset_id, project, owner_user_id, kind, archived, blob_relpath,
                       metadata_jsonb, revision, created_at, updated_at
                FROM assets WHERE asset_id = %s FOR UPDATE
                """,
                (asset_id,),
            )
            r = await cur.fetchone()
            if r is None or (owner_scope is not None and r[2] != owner_scope):
                raise ApiError(404, "OBJECT_NOT_FOUND", "素材不存在")
            cur_row = self._asset(r)
            if cur_row.revision != expected_revision:
                raise ApiError(409, "ASSET_REVISION_CONFLICT", "素材已被修改，请刷新后重试", details={"currentRevision": cur_row.revision})
            next_archived = archived if archived is not None else cur_row.archived
            next_meta = metadata if metadata is not None else cur_row.metadata
            next_project = project if project is not None else cur_row.project
            await cur.execute(
                """
                UPDATE assets
                SET project = %s, archived = %s, metadata_jsonb = %s::jsonb, revision = revision + 1, updated_at = clock_timestamp()
                WHERE asset_id = %s AND revision = %s
                RETURNING asset_id, project, owner_user_id, kind, archived, blob_relpath,
                          metadata_jsonb, revision, created_at, updated_at
                """,
                (next_project, next_archived, json.dumps(next_meta, ensure_ascii=False), asset_id, expected_revision),
            )
            out = await cur.fetchone()
            assert out is not None
            return self._asset(out)

    async def list_clip_selections(
        self,
        *,
        owner_user_id: str | None,
        run_id: str | None = None,
        limit: int,
        after_updated_at: str | None,
        after_selection_id: str | None,
    ) -> list[StoredClipSelection]:
        clauses: list[str] = []
        params: list[Any] = []
        if owner_user_id is not None:
            clauses.append("owner_user_id = %s")
            params.append(owner_user_id)
        if run_id is not None and run_id.strip():
            clauses.append("(payload_jsonb->>'runId' = %s OR payload_jsonb->>'sourceRunId' = %s)")
            params.extend([run_id.strip(), run_id.strip()])
        if after_updated_at is not None and after_selection_id is not None:
            clauses.append("(updated_at, selection_id) < (%s::timestamptz, %s)")
            params.extend([after_updated_at, after_selection_id])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit + 1)
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                f"""
                SELECT selection_id, owner_user_id, revision, payload_jsonb, updated_at
                FROM clip_selections
                {where}
                ORDER BY updated_at DESC, selection_id DESC
                LIMIT %s
                """,
                tuple(params),
            )
            return [StoredClipSelection(r[0], r[1], int(r[2]), _loads_obj(r[3]), _iso(r[4])) for r in await cur.fetchall()]

    async def get_clip_selection(self, selection_id: str) -> StoredClipSelection | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT selection_id, owner_user_id, revision, payload_jsonb, updated_at FROM clip_selections WHERE selection_id = %s",
                (selection_id,),
            )
            r = await cur.fetchone()
            return StoredClipSelection(r[0], r[1], int(r[2]), _loads_obj(r[3]), _iso(r[4])) if r else None

    async def save_clip_selection(
        self,
        selection_id: str,
        *,
        owner_user_id: str | None,
        expected_revision: int | None,
        payload: dict[str, Any],
        require_owner_match: bool = False,
    ) -> StoredClipSelection:
        payload_s = json.dumps(payload, ensure_ascii=False)
        async with self._db.write_tx() as cur:
            await cur.execute("SELECT owner_user_id, revision FROM clip_selections WHERE selection_id = %s FOR UPDATE", (selection_id,))
            r = await cur.fetchone()
            if r is None:
                if expected_revision is not None and expected_revision != 0:
                    raise ApiError(409, "CLIP_SELECTION_REVISION_CONFLICT", "选片清单版本冲突", details={"currentRevision": 0})
                await cur.execute(
                    """
                    INSERT INTO clip_selections (selection_id, owner_user_id, revision, payload_jsonb)
                    VALUES (%s, %s, 1, %s::jsonb)
                    ON CONFLICT (selection_id) DO NOTHING
                    RETURNING selection_id, owner_user_id, revision, payload_jsonb, updated_at
                    """,
                    (selection_id, owner_user_id, payload_s),
                )
                out = await cur.fetchone()
                if out is None:
                    await cur.execute("SELECT owner_user_id, revision FROM clip_selections WHERE selection_id = %s", (selection_id,))
                    now_row = await cur.fetchone()
                    if require_owner_match and now_row and now_row[0] != owner_user_id:
                        raise ApiError(404, "OBJECT_NOT_FOUND", "选片清单不存在")
                    raise ApiError(409, "CLIP_SELECTION_REVISION_CONFLICT", "选片清单版本冲突", details={"currentRevision": int(now_row[1]) if now_row else 1})
                return StoredClipSelection(out[0], out[1], int(out[2]), _loads_obj(out[3]), _iso(out[4]))
            else:
                if require_owner_match and r[0] != owner_user_id:
                    raise ApiError(404, "OBJECT_NOT_FOUND", "选片清单不存在")
                cur_rev = int(r[1])
                if expected_revision is None or cur_rev != expected_revision:
                    raise ApiError(409, "CLIP_SELECTION_REVISION_CONFLICT", "选片清单版本冲突", details={"currentRevision": cur_rev})
                await cur.execute(
                    """
                    UPDATE clip_selections
                    SET revision = revision + 1, payload_jsonb = %s::jsonb, updated_at = clock_timestamp()
                    WHERE selection_id = %s AND revision = %s
                    RETURNING selection_id, owner_user_id, revision, payload_jsonb, updated_at
                    """,
                    (payload_s, selection_id, expected_revision),
                )
                out = await cur.fetchone()
                assert out is not None
                return StoredClipSelection(out[0], out[1], int(out[2]), _loads_obj(out[3]), _iso(out[4]))

    async def delete_clip_selection(
        self,
        selection_id: str,
        *,
        expected_revision: int,
        owner_scope: str | None = None,
    ) -> None:
        async with self._db.write_tx() as cur:
            await cur.execute("SELECT owner_user_id, revision FROM clip_selections WHERE selection_id = %s FOR UPDATE", (selection_id,))
            r = await cur.fetchone()
            if r is None or (owner_scope is not None and r[0] != owner_scope):
                raise ApiError(404, "OBJECT_NOT_FOUND", "选片清单不存在")
            if int(r[1]) != expected_revision:
                raise ApiError(409, "CLIP_SELECTION_REVISION_CONFLICT", "选片清单版本冲突", details={"currentRevision": int(r[1])})
            await cur.execute("DELETE FROM clip_selections WHERE selection_id = %s AND revision = %s", (selection_id, expected_revision))
