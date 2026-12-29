"""PostgreSQL repository bound to normalized scene, preset, and draft tables."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import json
from typing import Any

from backend.core.db import Database
from backend.core.errors import ApiError
from backend.core.security import canonical_sha256

from .repo_models import (
    StoredOptionPreset,
    StoredScene,
    StoredSceneVersion,
    StoredTaskDraft,
    StoredUserDraft,
    _iso,
    _loads_obj,
    normalize_scene_version_timestamp,
    referenced_preset_ids_from_draft,
)


class PostgresSceneRepo:
    """PostgreSQL 19 repository bound strictly to 0001_foundation.sql normalized scene/draft tables."""

    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _scene(r: tuple[Any, ...]) -> StoredScene:
        return StoredScene(r[0], r[1], int(r[2]), int(r[3]), str(r[4]).strip(), _loads_obj(r[5]), _iso(r[6]))

    @staticmethod
    def _version(r: tuple[Any, ...]) -> StoredSceneVersion:
        return StoredSceneVersion(r[0], int(r[1]), r[2], str(r[3]).strip(), _loads_obj(r[4]), r[5], _iso(r[6]))

    @staticmethod
    def _preset(r: tuple[Any, ...]) -> StoredOptionPreset:
        return StoredOptionPreset(r[0], r[1], int(r[2]), str(r[3]).strip(), _loads_obj(r[4]), _iso(r[5]))

    async def list_scenes(self, *, limit: int, after_sort_order: int | None, after_scene_id: str | None) -> list[StoredScene]:
        async with self._db.read_only_tx() as cur:
            if after_sort_order is not None and after_scene_id is not None:
                await cur.execute(
                    """
                    SELECT scene_id, name, sort_order, revision, content_hash, draft_jsonb, updated_at
                    FROM scenes
                    WHERE (sort_order, scene_id) > (%s, %s)
                    ORDER BY sort_order ASC, scene_id ASC LIMIT %s
                    """,
                    (after_sort_order, after_scene_id, limit + 1),
                )
            else:
                await cur.execute(
                    """
                    SELECT scene_id, name, sort_order, revision, content_hash, draft_jsonb, updated_at
                    FROM scenes
                    ORDER BY sort_order ASC, scene_id ASC LIMIT %s
                    """,
                    (limit + 1,),
                )
            return [self._scene(r) for r in await cur.fetchall()]

    async def get_scene(self, scene_id: str) -> StoredScene | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT scene_id, name, sort_order, revision, content_hash, draft_jsonb, updated_at FROM scenes WHERE scene_id = %s",
                (scene_id,),
            )
            r = await cur.fetchone()
            return self._scene(r) if r else None

    async def create_scene(self, scene_id: str, name: str, sort_order: int, draft: dict[str, Any]) -> StoredScene:
        content_hash = canonical_sha256(draft)
        payload = json.dumps(draft, ensure_ascii=False)
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                INSERT INTO scenes (scene_id, name, sort_order, revision, content_hash, draft_jsonb)
                VALUES (%s, %s, %s, 1, %s, %s::jsonb)
                ON CONFLICT (scene_id) DO NOTHING
                RETURNING scene_id, name, sort_order, revision, content_hash, draft_jsonb, updated_at
                """,
                (scene_id, name, sort_order, content_hash, payload),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(409, "SCENE_ALREADY_EXISTS", "场景 ID 已存在")
            return self._scene(r)

    async def update_scene(
        self,
        scene_id: str,
        *,
        expected_revision: int,
        name: str | None,
        sort_order: int | None,
        draft: dict[str, Any] | None,
    ) -> StoredScene:
        async with self._db.write_tx() as cur:
            await cur.execute(
                "SELECT scene_id, name, sort_order, revision, content_hash, draft_jsonb, updated_at FROM scenes WHERE scene_id = %s FOR UPDATE",
                (scene_id,),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "SCENE_NOT_FOUND", "没有找到此场景")
            cur_row = self._scene(r)
            if cur_row.revision != expected_revision:
                raise ApiError(
                    409,
                    "SCENE_REVISION_CONFLICT",
                    "场景草稿已被修改，请读取当前对象后重新决策",
                    details={"sceneId": scene_id, "currentRevision": cur_row.revision},
                )
            next_name = name if name is not None else cur_row.name
            next_order = sort_order if sort_order is not None else cur_row.sort_order
            next_draft = draft if draft is not None else cur_row.draft
            next_hash = canonical_sha256(next_draft)
            await cur.execute(
                """
                UPDATE scenes
                SET name = %s, sort_order = %s, revision = revision + 1, content_hash = %s,
                    draft_jsonb = %s::jsonb, updated_at = clock_timestamp()
                WHERE scene_id = %s AND revision = %s
                RETURNING scene_id, name, sort_order, revision, content_hash, draft_jsonb, updated_at
                """,
                (next_name, next_order, next_hash, json.dumps(next_draft, ensure_ascii=False), scene_id, expected_revision),
            )
            updated = await cur.fetchone()
            assert updated is not None
            return self._scene(updated)

    async def delete_scene(self, scene_id: str, *, expected_revision: int) -> None:
        async with self._db.write_tx() as cur:
            await cur.execute("SELECT revision FROM scenes WHERE scene_id = %s FOR UPDATE", (scene_id,))
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "SCENE_NOT_FOUND", "没有找到此场景")
            if int(r[0]) != expected_revision:
                raise ApiError(
                    409,
                    "SCENE_REVISION_CONFLICT",
                    "场景草稿已被修改，请读取当前对象后重新决策",
                    details={"sceneId": scene_id, "currentRevision": int(r[0])},
                )
            await cur.execute("DELETE FROM scenes WHERE scene_id = %s AND revision = %s", (scene_id, expected_revision))

    async def publish_scene(
        self,
        scene_id: str,
        *,
        expected_revision: int,
        publication_id: str,
        published_by: str | None,
        snapshot: dict[str, Any] | None = None,
        published_at: str | None = None,
    ) -> tuple[bool, StoredSceneVersion]:
        async with self._db.write_tx() as cur:
            await cur.execute(
                "SELECT scene_id, version, publication_id, content_hash, workflow_jsonb, published_by, published_at FROM scene_versions WHERE publication_id = %s",
                (publication_id,),
            )
            existing = await cur.fetchone()
            if existing is not None:
                ver = self._version(existing)
                if ver.scene_id != scene_id:
                    raise ApiError(409, "PUBLICATION_ID_CONFLICT", "publicationId 已被其他场景使用")
                return False, ver

            await cur.execute(
                "SELECT scene_id, name, sort_order, revision, content_hash, draft_jsonb, updated_at FROM scenes WHERE scene_id = %s FOR UPDATE",
                (scene_id,),
            )
            sr = await cur.fetchone()
            if sr is None:
                raise ApiError(404, "SCENE_NOT_FOUND", "没有找到此场景")
            scene_row = self._scene(sr)
            if scene_row.revision != expected_revision:
                raise ApiError(
                    409,
                    "SCENE_REVISION_CONFLICT",
                    "场景草稿已被修改，请读取当前对象后重新决策",
                    details={"sceneId": scene_id, "currentRevision": scene_row.revision},
                )

            if snapshot is None:
                req_presets = referenced_preset_ids_from_draft(scene_row.draft)
                presets_payload: list[dict[str, Any]] = []
                if req_presets:
                    await cur.execute(
                        "SELECT preset_id, name, revision, content_hash, payload_jsonb, updated_at FROM option_presets WHERE preset_id = ANY(%s) ORDER BY preset_id ASC FOR SHARE",
                        (req_presets,),
                    )
                    found_map = {p.preset_id: p for p in (self._preset(r) for r in await cur.fetchall())}
                    for pid in req_presets:
                        prow = found_map.get(pid)
                        if prow is None:
                            raise ApiError(400, "MISSING_OPTION_PRESET", f"引用的选项预设不存在: {pid}", details={"presetId": pid})
                        presets_payload.append({"presetId": prow.preset_id, "name": prow.name, "revision": prow.revision, "payload": prow.payload})

                snapshot = {
                    "scene": scene_row.draft.get("scene") if isinstance(scene_row.draft.get("scene"), dict) else {},
                    "workflow": scene_row.draft.get("workflow"),
                    "optionPresets": presets_payload,
                    "draftContentHash": scene_row.content_hash,
                }
            else:
                snapshot = deepcopy(snapshot)
            await cur.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM scene_versions WHERE scene_id = %s", (scene_id,))
            next_ver = int((await cur.fetchone())[0])
            snap_hash = canonical_sha256(snapshot)
            published_at_value = normalize_scene_version_timestamp(published_at) if published_at is not None else None
            published_at_sql = datetime.fromisoformat(published_at_value.replace("Z", "+00:00")) if published_at_value is not None else None
            insert_sql = (
                """
                INSERT INTO scene_versions (scene_id, version, publication_id, content_hash, workflow_jsonb, published_by, published_at)
                VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s::timestamptz)
                ON CONFLICT (publication_id) DO NOTHING
                RETURNING scene_id, version, publication_id, content_hash, workflow_jsonb, published_by, published_at
                """
                if published_at_sql is not None
                else """
                INSERT INTO scene_versions (scene_id, version, publication_id, content_hash, workflow_jsonb, published_by)
                VALUES (%s, %s, %s, %s, %s::jsonb, %s)
                ON CONFLICT (publication_id) DO NOTHING
                RETURNING scene_id, version, publication_id, content_hash, workflow_jsonb, published_by, published_at
                """
            )
            insert_params = (
                (scene_id, next_ver, publication_id, snap_hash, json.dumps(snapshot, ensure_ascii=False), published_by, published_at_sql)
                if published_at_sql is not None
                else (scene_id, next_ver, publication_id, snap_hash, json.dumps(snapshot, ensure_ascii=False), published_by)
            )
            await cur.execute(insert_sql, insert_params)
            inserted = await cur.fetchone()
            if inserted is not None:
                return True, self._version(inserted)
            await cur.execute(
                "SELECT scene_id, version, publication_id, content_hash, workflow_jsonb, published_by, published_at FROM scene_versions WHERE publication_id = %s",
                (publication_id,),
            )
            raced = await cur.fetchone()
            assert raced is not None
            ver = self._version(raced)
            if ver.scene_id != scene_id:
                raise ApiError(409, "PUBLICATION_ID_CONFLICT", "publicationId 已被其他场景使用")
            return False, ver

    async def list_versions(self, scene_id: str, *, limit: int, after_version: int | None) -> list[StoredSceneVersion]:
        async with self._db.read_only_tx() as cur:
            if after_version is not None:
                await cur.execute(
                    """
                    SELECT scene_id, version, publication_id, content_hash, workflow_jsonb, published_by, published_at
                    FROM scene_versions WHERE scene_id = %s AND version < %s ORDER BY version DESC LIMIT %s
                    """,
                    (scene_id, after_version, limit + 1),
                )
            else:
                await cur.execute(
                    """
                    SELECT scene_id, version, publication_id, content_hash, workflow_jsonb, published_by, published_at
                    FROM scene_versions WHERE scene_id = %s ORDER BY version DESC LIMIT %s
                    """,
                    (scene_id, limit + 1),
                )
            return [self._version(r) for r in await cur.fetchall()]

    async def get_version(self, scene_id: str, version: int) -> StoredSceneVersion | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT scene_id, version, publication_id, content_hash, workflow_jsonb, published_by, published_at FROM scene_versions WHERE scene_id = %s AND version = %s",
                (scene_id, version),
            )
            r = await cur.fetchone()
            return self._version(r) if r else None

    async def get_latest_version(self, scene_id: str) -> StoredSceneVersion | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT scene_id, version, publication_id, content_hash, workflow_jsonb, published_by, published_at FROM scene_versions WHERE scene_id = %s ORDER BY version DESC LIMIT 1",
                (scene_id,),
            )
            r = await cur.fetchone()
            return self._version(r) if r else None

    async def list_latest_versions(self, scene_ids: list[str] | None = None) -> dict[str, StoredSceneVersion]:
        async with self._db.read_only_tx() as cur:
            if scene_ids is not None:
                if not scene_ids:
                    return {}
                await cur.execute(
                    """
                    SELECT DISTINCT ON (scene_id) scene_id, version, publication_id, content_hash, workflow_jsonb, published_by, published_at
                    FROM scene_versions WHERE scene_id = ANY(%s) ORDER BY scene_id ASC, version DESC
                    """,
                    (scene_ids,),
                )
            else:
                await cur.execute(
                    """
                    SELECT DISTINCT ON (scene_id) scene_id, version, publication_id, content_hash, workflow_jsonb, published_by, published_at
                    FROM scene_versions ORDER BY scene_id ASC, version DESC
                    """
                )
            return {v.scene_id: v for v in (self._version(r) for r in await cur.fetchall())}

    async def list_presets(self) -> list[StoredOptionPreset]:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT preset_id, name, revision, content_hash, payload_jsonb, updated_at FROM option_presets ORDER BY preset_id ASC"
            )
            return [self._preset(r) for r in await cur.fetchall()]

    async def get_preset(self, preset_id: str) -> StoredOptionPreset | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT preset_id, name, revision, content_hash, payload_jsonb, updated_at FROM option_presets WHERE preset_id = %s",
                (preset_id,),
            )
            r = await cur.fetchone()
            return self._preset(r) if r else None

    async def get_presets_by_ids(self, preset_ids: list[str]) -> list[StoredOptionPreset]:
        if not preset_ids:
            return []
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT preset_id, name, revision, content_hash, payload_jsonb, updated_at FROM option_presets WHERE preset_id = ANY(%s) ORDER BY preset_id ASC",
                (sorted(set(preset_ids)),),
            )
            return [self._preset(r) for r in await cur.fetchall()]

    async def create_preset(self, preset_id: str, name: str, payload: dict[str, Any]) -> StoredOptionPreset:
        chash = canonical_sha256(payload)
        async with self._db.write_tx() as cur:
            await cur.execute(
                """
                INSERT INTO option_presets (preset_id, name, revision, content_hash, payload_jsonb)
                VALUES (%s, %s, 1, %s, %s::jsonb)
                ON CONFLICT (preset_id) DO NOTHING
                RETURNING preset_id, name, revision, content_hash, payload_jsonb, updated_at
                """,
                (preset_id, name, chash, json.dumps(payload, ensure_ascii=False)),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(409, "OPTION_PRESET_ALREADY_EXISTS", "选项预设 ID 已存在")
            return self._preset(r)

    async def update_preset(
        self, preset_id: str, *, expected_revision: int, name: str | None, payload: dict[str, Any] | None
    ) -> StoredOptionPreset:
        async with self._db.write_tx() as cur:
            await cur.execute(
                "SELECT preset_id, name, revision, content_hash, payload_jsonb, updated_at FROM option_presets WHERE preset_id = %s FOR UPDATE",
                (preset_id,),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "OPTION_PRESET_NOT_FOUND", "没有找到此选项预设")
            cur_row = self._preset(r)
            if cur_row.revision != expected_revision:
                raise ApiError(
                    409,
                    "RESOURCE_REVISION_CONFLICT",
                    "此选项预设已被修改，请读取当前对象后重新决策",
                    details={"presetId": preset_id, "currentRevision": cur_row.revision},
                )
            next_name = name if name is not None else cur_row.name
            next_payload = payload if payload is not None else cur_row.payload
            await cur.execute(
                """
                UPDATE option_presets
                SET name = %s, revision = revision + 1, content_hash = %s,
                    payload_jsonb = %s::jsonb, updated_at = clock_timestamp()
                WHERE preset_id = %s AND revision = %s
                RETURNING preset_id, name, revision, content_hash, payload_jsonb, updated_at
                """,
                (next_name, canonical_sha256(next_payload), json.dumps(next_payload, ensure_ascii=False), preset_id, expected_revision),
            )
            updated = await cur.fetchone()
            assert updated is not None
            return self._preset(updated)

    async def delete_preset(self, preset_id: str, *, expected_revision: int) -> None:
        async with self._db.write_tx() as cur:
            await cur.execute("SELECT revision FROM option_presets WHERE preset_id = %s FOR UPDATE", (preset_id,))
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "OPTION_PRESET_NOT_FOUND", "没有找到此选项预设")
            if int(r[0]) != expected_revision:
                raise ApiError(
                    409,
                    "RESOURCE_REVISION_CONFLICT",
                    "此选项预设已被修改，请读取当前对象后重新决策",
                    details={"presetId": preset_id, "currentRevision": int(r[0])},
                )
            await cur.execute("SELECT scene_id, draft_jsonb FROM scenes ORDER BY scene_id ASC FOR SHARE")
            using = [sr[0] for sr in await cur.fetchall() if preset_id in referenced_preset_ids_from_draft(_loads_obj(sr[1]))]
            if using:
                raise ApiError(
                    409,
                    "OPTION_PRESET_IN_USE",
                    "预设仍被场景草稿引用，请先解除引用再删除",
                    details={"presetId": preset_id, "sceneIds": using},
                )
            await cur.execute("DELETE FROM option_presets WHERE preset_id = %s AND revision = %s", (preset_id, expected_revision))

    async def list_user_drafts(
        self, owner_user_id: str, *, limit: int, after_fav: bool | None, after_updated_at: str | None, after_draft_id: str | None
    ) -> list[StoredUserDraft]:
        async with self._db.read_only_tx() as cur:
            if after_fav is not None and after_updated_at is not None and after_draft_id is not None:
                await cur.execute(
                    """
                    SELECT owner_user_id, draft_id, scene_id, revision, payload_jsonb, updated_at
                    FROM user_drafts
                    WHERE owner_user_id = %s
                      AND (COALESCE((payload_jsonb->>'isFavorite')::boolean, FALSE), updated_at, draft_id) < (%s, %s::timestamptz, %s)
                    ORDER BY COALESCE((payload_jsonb->>'isFavorite')::boolean, FALSE) DESC, updated_at DESC, draft_id DESC
                    LIMIT %s
                    """,
                    (owner_user_id, after_fav, after_updated_at, after_draft_id, limit + 1),
                )
            else:
                await cur.execute(
                    """
                    SELECT owner_user_id, draft_id, scene_id, revision, payload_jsonb, updated_at
                    FROM user_drafts
                    WHERE owner_user_id = %s
                    ORDER BY COALESCE((payload_jsonb->>'isFavorite')::boolean, FALSE) DESC, updated_at DESC, draft_id DESC
                    LIMIT %s
                    """,
                    (owner_user_id, limit + 1),
                )
            return [StoredUserDraft(r[0], r[1], r[2], int(r[3]), _loads_obj(r[4]), _iso(r[5])) for r in await cur.fetchall()]

    async def get_user_draft(self, owner_user_id: str, draft_id: str) -> StoredUserDraft | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute(
                "SELECT owner_user_id, draft_id, scene_id, revision, payload_jsonb, updated_at FROM user_drafts WHERE owner_user_id = %s AND draft_id = %s",
                (owner_user_id, draft_id),
            )
            r = await cur.fetchone()
            return StoredUserDraft(r[0], r[1], r[2], int(r[3]), _loads_obj(r[4]), _iso(r[5])) if r else None

    async def save_user_draft(
        self, owner_user_id: str, draft_id: str, *, scene_id: str, expected_revision: int | None, payload: dict[str, Any]
    ) -> StoredUserDraft:
        payload_s = json.dumps(payload, ensure_ascii=False)
        async with self._db.write_tx() as cur:
            await cur.execute(
                "SELECT revision FROM user_drafts WHERE owner_user_id = %s AND draft_id = %s FOR UPDATE",
                (owner_user_id, draft_id),
            )
            r = await cur.fetchone()
            if r is None:
                if expected_revision is not None and expected_revision != 0:
                    raise ApiError(409, "DRAFT_REVISION_CONFLICT", "草稿版本冲突，请重新读取", details={"currentRevision": 0})
                await cur.execute(
                    """
                    INSERT INTO user_drafts (owner_user_id, draft_id, scene_id, revision, payload_jsonb)
                    VALUES (%s, %s, %s, 1, %s::jsonb)
                    ON CONFLICT (owner_user_id, draft_id) DO NOTHING
                    RETURNING owner_user_id, draft_id, scene_id, revision, payload_jsonb, updated_at
                    """,
                    (owner_user_id, draft_id, scene_id, payload_s),
                )
                out = await cur.fetchone()
                if out is None:
                    await cur.execute(
                        "SELECT revision FROM user_drafts WHERE owner_user_id = %s AND draft_id = %s",
                        (owner_user_id, draft_id),
                    )
                    now_row = await cur.fetchone()
                    raise ApiError(409, "DRAFT_REVISION_CONFLICT", "草稿版本冲突，请重新读取", details={"currentRevision": int(now_row[0]) if now_row else 1})
                return StoredUserDraft(out[0], out[1], out[2], int(out[3]), _loads_obj(out[4]), _iso(out[5]))
            else:
                cur_rev = int(r[0])
                if expected_revision is None or cur_rev != expected_revision:
                    raise ApiError(409, "DRAFT_REVISION_CONFLICT", "草稿版本冲突，请重新读取", details={"currentRevision": cur_rev})
                await cur.execute(
                    """
                    UPDATE user_drafts
                    SET scene_id = %s, revision = revision + 1, payload_jsonb = %s::jsonb, updated_at = clock_timestamp()
                    WHERE owner_user_id = %s AND draft_id = %s AND revision = %s
                    RETURNING owner_user_id, draft_id, scene_id, revision, payload_jsonb, updated_at
                    """,
                    (scene_id, payload_s, owner_user_id, draft_id, expected_revision),
                )
                out = await cur.fetchone()
                assert out is not None
                return StoredUserDraft(out[0], out[1], out[2], int(out[3]), _loads_obj(out[4]), _iso(out[5]))

    async def set_user_draft_favorite(
        self, owner_user_id: str, draft_id: str, *, expected_revision: int, is_favorite: bool
    ) -> StoredUserDraft:
        async with self._db.write_tx() as cur:
            await cur.execute(
                "SELECT owner_user_id, draft_id, scene_id, revision, payload_jsonb, updated_at FROM user_drafts WHERE owner_user_id = %s AND draft_id = %s FOR UPDATE",
                (owner_user_id, draft_id),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "OBJECT_NOT_FOUND", "用户草稿不存在")
            cur_row = StoredUserDraft(r[0], r[1], r[2], int(r[3]), _loads_obj(r[4]), _iso(r[5]))
            if cur_row.revision != expected_revision:
                raise ApiError(409, "DRAFT_REVISION_CONFLICT", "草稿版本冲突，请重新读取", details={"currentRevision": cur_row.revision})
            if bool(cur_row.payload.get("isFavorite")) == is_favorite:
                return cur_row
            next_payload = {**cur_row.payload, "isFavorite": is_favorite}
            await cur.execute(
                """
                UPDATE user_drafts SET revision = revision + 1, payload_jsonb = %s::jsonb, updated_at = clock_timestamp()
                WHERE owner_user_id = %s AND draft_id = %s AND revision = %s
                RETURNING owner_user_id, draft_id, scene_id, revision, payload_jsonb, updated_at
                """,
                (json.dumps(next_payload, ensure_ascii=False), owner_user_id, draft_id, expected_revision),
            )
            out = await cur.fetchone()
            assert out is not None
            return StoredUserDraft(out[0], out[1], out[2], int(out[3]), _loads_obj(out[4]), _iso(out[5]))

    async def delete_user_draft(self, owner_user_id: str, draft_id: str, *, expected_revision: int) -> None:
        async with self._db.write_tx() as cur:
            await cur.execute(
                "SELECT revision FROM user_drafts WHERE owner_user_id = %s AND draft_id = %s FOR UPDATE",
                (owner_user_id, draft_id),
            )
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "OBJECT_NOT_FOUND", "用户草稿不存在")
            if int(r[0]) != expected_revision:
                raise ApiError(409, "DRAFT_REVISION_CONFLICT", "草稿版本冲突，请重新读取", details={"currentRevision": int(r[0])})
            await cur.execute(
                "DELETE FROM user_drafts WHERE owner_user_id = %s AND draft_id = %s AND revision = %s",
                (owner_user_id, draft_id, expected_revision),
            )

    async def list_task_drafts(
        self, *, limit: int, after_fav: bool | None, after_updated_at: str | None, after_draft_id: str | None
    ) -> list[StoredTaskDraft]:
        async with self._db.read_only_tx() as cur:
            if after_fav is not None and after_updated_at is not None and after_draft_id is not None:
                await cur.execute(
                    """
                    SELECT draft_id, revision, payload_jsonb, updated_at
                    FROM task_drafts
                    WHERE (COALESCE((payload_jsonb->>'isFavorite')::boolean, FALSE), updated_at, draft_id) < (%s, %s::timestamptz, %s)
                    ORDER BY COALESCE((payload_jsonb->>'isFavorite')::boolean, FALSE) DESC, updated_at DESC, draft_id DESC
                    LIMIT %s
                    """,
                    (after_fav, after_updated_at, after_draft_id, limit + 1),
                )
            else:
                await cur.execute(
                    """
                    SELECT draft_id, revision, payload_jsonb, updated_at
                    FROM task_drafts
                    ORDER BY COALESCE((payload_jsonb->>'isFavorite')::boolean, FALSE) DESC, updated_at DESC, draft_id DESC
                    LIMIT %s
                    """,
                    (limit + 1,),
                )
            return [StoredTaskDraft(r[0], int(r[1]), _loads_obj(r[2]), _iso(r[3])) for r in await cur.fetchall()]

    async def get_task_draft(self, draft_id: str) -> StoredTaskDraft | None:
        async with self._db.read_only_tx() as cur:
            await cur.execute("SELECT draft_id, revision, payload_jsonb, updated_at FROM task_drafts WHERE draft_id = %s", (draft_id,))
            r = await cur.fetchone()
            return StoredTaskDraft(r[0], int(r[1]), _loads_obj(r[2]), _iso(r[3])) if r else None

    async def save_task_draft(
        self, draft_id: str, *, expected_revision: int | None, payload: dict[str, Any]
    ) -> StoredTaskDraft:
        payload_s = json.dumps(payload, ensure_ascii=False)
        async with self._db.write_tx() as cur:
            await cur.execute("SELECT revision FROM task_drafts WHERE draft_id = %s FOR UPDATE", (draft_id,))
            r = await cur.fetchone()
            if r is None:
                if expected_revision is not None and expected_revision != 0:
                    raise ApiError(409, "DRAFT_REVISION_CONFLICT", "任务草稿版本冲突", details={"currentRevision": 0})
                await cur.execute(
                    "INSERT INTO task_drafts (draft_id, revision, payload_jsonb) VALUES (%s, 1, %s::jsonb) ON CONFLICT (draft_id) DO NOTHING RETURNING draft_id, revision, payload_jsonb, updated_at",
                    (draft_id, payload_s),
                )
                out = await cur.fetchone()
                if out is None:
                    await cur.execute("SELECT revision FROM task_drafts WHERE draft_id = %s", (draft_id,))
                    now_row = await cur.fetchone()
                    raise ApiError(409, "DRAFT_REVISION_CONFLICT", "任务草稿版本冲突", details={"currentRevision": int(now_row[0]) if now_row else 1})
                return StoredTaskDraft(out[0], int(out[1]), _loads_obj(out[2]), _iso(out[3]))
            else:
                cur_rev = int(r[0])
                if expected_revision is None or cur_rev != expected_revision:
                    raise ApiError(409, "DRAFT_REVISION_CONFLICT", "任务草稿版本冲突", details={"currentRevision": cur_rev})
                await cur.execute(
                    "UPDATE task_drafts SET revision = revision + 1, payload_jsonb = %s::jsonb, updated_at = clock_timestamp() WHERE draft_id = %s AND revision = %s RETURNING draft_id, revision, payload_jsonb, updated_at",
                    (payload_s, draft_id, expected_revision),
                )
                out = await cur.fetchone()
                assert out is not None
                return StoredTaskDraft(out[0], int(out[1]), _loads_obj(out[2]), _iso(out[3]))

    async def set_task_draft_favorite(
        self, draft_id: str, *, expected_revision: int, is_favorite: bool
    ) -> StoredTaskDraft:
        async with self._db.write_tx() as cur:
            await cur.execute("SELECT draft_id, revision, payload_jsonb, updated_at FROM task_drafts WHERE draft_id = %s FOR UPDATE", (draft_id,))
            r = await cur.fetchone()
            if r is None:
                raise ApiError(404, "OBJECT_NOT_FOUND", "任务草稿不存在")
            cur_row = StoredTaskDraft(r[0], int(r[1]), _loads_obj(r[2]), _iso(r[3]))
            if cur_row.revision != expected_revision:
                raise ApiError(409, "DRAFT_REVISION_CONFLICT", "任务草稿版本冲突", details={"currentRevision": cur_row.revision})
            if bool(cur_row.payload.get("isFavorite")) == is_favorite:
                return cur_row
            next_payload = {**cur_row.payload, "isFavorite": is_favorite}
            await cur.execute(
                "UPDATE task_drafts SET revision = revision + 1, payload_jsonb = %s::jsonb, updated_at = clock_timestamp() WHERE draft_id = %s AND revision = %s RETURNING draft_id, revision, payload_jsonb, updated_at",
                (json.dumps(next_payload, ensure_ascii=False), draft_id, expected_revision),
            )
            out = await cur.fetchone()
            assert out is not None
            return StoredTaskDraft(out[0], int(out[1]), _loads_obj(out[2]), _iso(out[3]))
