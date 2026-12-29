"""In-memory scene repository using independent per-resource locks."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

from backend.core.errors import ApiError
from backend.core.security import canonical_sha256

from .repo_models import (
    StoredOptionPreset,
    StoredScene,
    StoredSceneVersion,
    StoredTaskDraft,
    StoredUserDraft,
    normalize_scene_version_timestamp,
    referenced_preset_ids_from_draft,
)


class MemorySceneRepo:
    """In-memory scene repository using independent per-resource locks (zero workspace lock contention)."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._scenes: dict[str, StoredScene] = {}
        self._versions: dict[str, list[StoredSceneVersion]] = {}
        self._by_publication: dict[str, tuple[str, int]] = {}
        self._presets: dict[str, StoredOptionPreset] = {}
        self._user_drafts: dict[tuple[str, str], StoredUserDraft] = {}
        self._task_drafts: dict[str, StoredTaskDraft] = {}
        self._scene_locks: dict[str, asyncio.Lock] = {}
        self._preset_locks: dict[str, asyncio.Lock] = {}
        self._user_draft_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._task_draft_locks: dict[str, asyncio.Lock] = {}
        self._pub_lock = asyncio.Lock()

    def _now(self) -> str:
        return self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    def _scene_lock(self, scene_id: str) -> asyncio.Lock:
        lock = self._scene_locks.get(scene_id)
        if lock is None:
            lock = asyncio.Lock()
            self._scene_locks[scene_id] = lock
        return lock

    async def list_scenes(self, *, limit: int, after_sort_order: int | None, after_scene_id: str | None) -> list[StoredScene]:
        ordered = sorted(self._scenes.values(), key=lambda s: (s.sort_order, s.scene_id))
        if after_sort_order is not None and after_scene_id is not None:
            ordered = [s for s in ordered if (s.sort_order, s.scene_id) > (after_sort_order, after_scene_id)]
        return [deepcopy(s) for s in ordered[: limit + 1]]

    async def get_scene(self, scene_id: str) -> StoredScene | None:
        row = self._scenes.get(scene_id)
        return deepcopy(row) if row else None

    async def create_scene(self, scene_id: str, name: str, sort_order: int, draft: dict[str, Any]) -> StoredScene:
        async with self._scene_lock(scene_id):
            if scene_id in self._scenes:
                raise ApiError(409, "SCENE_ALREADY_EXISTS", "场景 ID 已存在")
            clean = deepcopy(draft)
            row = StoredScene(
                scene_id=scene_id,
                name=name,
                sort_order=sort_order,
                revision=1,
                content_hash=canonical_sha256(clean),
                draft=clean,
                updated_at=self._now(),
            )
            self._scenes[scene_id] = row
            return deepcopy(row)

    async def update_scene(
        self,
        scene_id: str,
        *,
        expected_revision: int,
        name: str | None,
        sort_order: int | None,
        draft: dict[str, Any] | None,
    ) -> StoredScene:
        async with self._scene_lock(scene_id):
            cur = self._scenes.get(scene_id)
            if cur is None:
                raise ApiError(404, "SCENE_NOT_FOUND", "没有找到此场景")
            if cur.revision != expected_revision:
                raise ApiError(
                    409,
                    "SCENE_REVISION_CONFLICT",
                    "场景草稿已被修改，请读取当前对象后重新决策",
                    details={"sceneId": scene_id, "currentRevision": cur.revision},
                )
            next_draft = deepcopy(draft) if draft is not None else deepcopy(cur.draft)
            next_row = StoredScene(
                scene_id=scene_id,
                name=name if name is not None else cur.name,
                sort_order=sort_order if sort_order is not None else cur.sort_order,
                revision=cur.revision + 1,
                content_hash=canonical_sha256(next_draft),
                draft=next_draft,
                updated_at=self._now(),
            )
            self._scenes[scene_id] = next_row
            return deepcopy(next_row)

    async def delete_scene(self, scene_id: str, *, expected_revision: int) -> None:
        async with self._scene_lock(scene_id):
            cur = self._scenes.get(scene_id)
            if cur is None:
                raise ApiError(404, "SCENE_NOT_FOUND", "没有找到此场景")
            if cur.revision != expected_revision:
                raise ApiError(
                    409,
                    "SCENE_REVISION_CONFLICT",
                    "场景草稿已被修改，请读取当前对象后重新决策",
                    details={"sceneId": scene_id, "currentRevision": cur.revision},
                )
            self._scenes.pop(scene_id, None)
            for ver in self._versions.pop(scene_id, []):
                self._by_publication.pop(ver.publication_id, None)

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
        async with self._pub_lock:
            existing_ref = self._by_publication.get(publication_id)
            if existing_ref is not None:
                ex_sid, ex_ver = existing_ref
                if ex_sid != scene_id:
                    raise ApiError(409, "PUBLICATION_ID_CONFLICT", "publicationId 已被其他场景使用")
                for v in self._versions.get(ex_sid, []):
                    if v.version == ex_ver:
                        return False, deepcopy(v)
            async with self._scene_lock(scene_id):
                scene_row = self._scenes.get(scene_id)
                if scene_row is None:
                    raise ApiError(404, "SCENE_NOT_FOUND", "没有找到此场景")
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
                    for pid in req_presets:
                        prow = self._presets.get(pid)
                        if prow is None:
                            raise ApiError(400, "MISSING_OPTION_PRESET", f"引用的选项预设不存在: {pid}", details={"presetId": pid})
                        presets_payload.append({"presetId": prow.preset_id, "name": prow.name, "revision": prow.revision, "payload": deepcopy(prow.payload)})
                    snapshot = {
                        "scene": deepcopy(scene_row.draft.get("scene") if isinstance(scene_row.draft.get("scene"), dict) else {}),
                        "workflow": deepcopy(scene_row.draft.get("workflow")),
                        "optionPresets": presets_payload,
                        "draftContentHash": scene_row.content_hash,
                    }
                else:
                    snapshot = deepcopy(snapshot)
                ver_list = self._versions.setdefault(scene_id, [])
                next_ver = (ver_list[-1].version + 1) if ver_list else 1
                ver_row = StoredSceneVersion(
                    scene_id=scene_id,
                    version=next_ver,
                    publication_id=publication_id,
                    content_hash=canonical_sha256(snapshot),
                    snapshot=snapshot,
                    published_by=published_by,
                    published_at=normalize_scene_version_timestamp(published_at) if published_at is not None else self._now(),
                )
                ver_list.append(ver_row)
                self._by_publication[publication_id] = (scene_id, next_ver)
                return True, deepcopy(ver_row)

    async def list_versions(self, scene_id: str, *, limit: int, after_version: int | None) -> list[StoredSceneVersion]:
        vers = list(reversed(self._versions.get(scene_id, [])))
        if after_version is not None:
            vers = [v for v in vers if v.version < after_version]
        return [deepcopy(v) for v in vers[: limit + 1]]

    async def get_version(self, scene_id: str, version: int) -> StoredSceneVersion | None:
        for v in self._versions.get(scene_id, []):
            if v.version == version:
                return deepcopy(v)
        return None

    async def get_latest_version(self, scene_id: str) -> StoredSceneVersion | None:
        vers = self._versions.get(scene_id)
        return deepcopy(vers[-1]) if vers else None

    async def list_latest_versions(self, scene_ids: list[str] | None = None) -> dict[str, StoredSceneVersion]:
        out: dict[str, StoredSceneVersion] = {}
        target = set(scene_ids) if scene_ids is not None else None
        for sid, vers in self._versions.items():
            if not vers or (target is not None and sid not in target):
                continue
            out[sid] = deepcopy(vers[-1])
        return out

    async def list_presets(self) -> list[StoredOptionPreset]:
        return [deepcopy(p) for p in sorted(self._presets.values(), key=lambda item: item.preset_id)]

    async def get_preset(self, preset_id: str) -> StoredOptionPreset | None:
        row = self._presets.get(preset_id)
        return deepcopy(row) if row else None

    async def get_presets_by_ids(self, preset_ids: list[str]) -> list[StoredOptionPreset]:
        return [deepcopy(self._presets[pid]) for pid in sorted(set(preset_ids)) if pid in self._presets]

    async def create_preset(self, preset_id: str, name: str, payload: dict[str, Any]) -> StoredOptionPreset:
        lock = self._preset_locks.setdefault(preset_id, asyncio.Lock())
        async with lock:
            if preset_id in self._presets:
                raise ApiError(409, "OPTION_PRESET_ALREADY_EXISTS", "选项预设 ID 已存在")
            clean = deepcopy(payload)
            row = StoredOptionPreset(
                preset_id=preset_id,
                name=name,
                revision=1,
                content_hash=canonical_sha256(clean),
                payload=clean,
                updated_at=self._now(),
            )
            self._presets[preset_id] = row
            return deepcopy(row)

    async def update_preset(
        self, preset_id: str, *, expected_revision: int, name: str | None, payload: dict[str, Any] | None
    ) -> StoredOptionPreset:
        lock = self._preset_locks.setdefault(preset_id, asyncio.Lock())
        async with lock:
            cur = self._presets.get(preset_id)
            if cur is None:
                raise ApiError(404, "OPTION_PRESET_NOT_FOUND", "没有找到此选项预设")
            if cur.revision != expected_revision:
                raise ApiError(
                    409,
                    "RESOURCE_REVISION_CONFLICT",
                    "此选项预设已被修改，请读取当前对象后重新决策",
                    details={"presetId": preset_id, "currentRevision": cur.revision},
                )
            next_payload = deepcopy(payload) if payload is not None else deepcopy(cur.payload)
            next_row = StoredOptionPreset(
                preset_id=preset_id,
                name=name if name is not None else cur.name,
                revision=cur.revision + 1,
                content_hash=canonical_sha256(next_payload),
                payload=next_payload,
                updated_at=self._now(),
            )
            self._presets[preset_id] = next_row
            return deepcopy(next_row)

    async def delete_preset(self, preset_id: str, *, expected_revision: int) -> None:
        lock = self._preset_locks.setdefault(preset_id, asyncio.Lock())
        async with lock:
            cur = self._presets.get(preset_id)
            if cur is None:
                raise ApiError(404, "OPTION_PRESET_NOT_FOUND", "没有找到此选项预设")
            if cur.revision != expected_revision:
                raise ApiError(
                    409,
                    "RESOURCE_REVISION_CONFLICT",
                    "此选项预设已被修改，请读取当前对象后重新决策",
                    details={"presetId": preset_id, "currentRevision": cur.revision},
                )
            using_scenes = [
                sid for sid, sc in sorted(self._scenes.items()) if preset_id in referenced_preset_ids_from_draft(sc.draft)
            ]
            if using_scenes:
                raise ApiError(
                    409,
                    "OPTION_PRESET_IN_USE",
                    "预设仍被场景草稿引用，请先解除引用再删除",
                    details={"presetId": preset_id, "sceneIds": using_scenes},
                )
            self._presets.pop(preset_id, None)

    @staticmethod
    def _draft_sort_key(fav: bool, updated_at: str, draft_id: str) -> tuple[int, str, str]:
        return (1 if fav else 0, updated_at, draft_id)

    async def list_user_drafts(
        self, owner_user_id: str, *, limit: int, after_fav: bool | None, after_updated_at: str | None, after_draft_id: str | None
    ) -> list[StoredUserDraft]:
        mine = [d for d in self._user_drafts.values() if d.owner_user_id == owner_user_id]
        mine.sort(key=lambda d: self._draft_sort_key(bool(d.payload.get("isFavorite")), d.updated_at, d.draft_id), reverse=True)
        if after_fav is not None and after_updated_at is not None and after_draft_id is not None:
            pivot = self._draft_sort_key(after_fav, after_updated_at, after_draft_id)
            mine = [d for d in mine if self._draft_sort_key(bool(d.payload.get("isFavorite")), d.updated_at, d.draft_id) < pivot]
        return [deepcopy(d) for d in mine[: limit + 1]]

    async def get_user_draft(self, owner_user_id: str, draft_id: str) -> StoredUserDraft | None:
        row = self._user_drafts.get((owner_user_id, draft_id))
        return deepcopy(row) if row else None

    async def save_user_draft(
        self, owner_user_id: str, draft_id: str, *, scene_id: str, expected_revision: int | None, payload: dict[str, Any]
    ) -> StoredUserDraft:
        key = (owner_user_id, draft_id)
        async with self._user_draft_locks.setdefault(key, asyncio.Lock()):
            cur = self._user_drafts.get(key)
            if cur is None:
                if expected_revision is not None and expected_revision != 0:
                    raise ApiError(409, "DRAFT_REVISION_CONFLICT", "草稿版本冲突，请重新读取", details={"currentRevision": 0})
                row = StoredUserDraft(owner_user_id, draft_id, scene_id, 1, deepcopy(payload), self._now())
                self._user_drafts[key] = row
                return deepcopy(row)
            if expected_revision is None or cur.revision != expected_revision:
                raise ApiError(409, "DRAFT_REVISION_CONFLICT", "草稿版本冲突，请重新读取", details={"currentRevision": cur.revision})
            row = StoredUserDraft(owner_user_id, draft_id, scene_id, cur.revision + 1, deepcopy(payload), self._now())
            self._user_drafts[key] = row
            return deepcopy(row)

    async def set_user_draft_favorite(
        self, owner_user_id: str, draft_id: str, *, expected_revision: int, is_favorite: bool
    ) -> StoredUserDraft:
        key = (owner_user_id, draft_id)
        async with self._user_draft_locks.setdefault(key, asyncio.Lock()):
            cur = self._user_drafts.get(key)
            if cur is None:
                raise ApiError(404, "OBJECT_NOT_FOUND", "用户草稿不存在")
            if cur.revision != expected_revision:
                raise ApiError(409, "DRAFT_REVISION_CONFLICT", "草稿版本冲突，请重新读取", details={"currentRevision": cur.revision})
            if bool(cur.payload.get("isFavorite")) == is_favorite:
                return deepcopy(cur)
            next_payload = {**deepcopy(cur.payload), "isFavorite": is_favorite}
            row = StoredUserDraft(owner_user_id, draft_id, cur.scene_id, cur.revision + 1, next_payload, self._now())
            self._user_drafts[key] = row
            return deepcopy(row)

    async def delete_user_draft(self, owner_user_id: str, draft_id: str, *, expected_revision: int) -> None:
        key = (owner_user_id, draft_id)
        async with self._user_draft_locks.setdefault(key, asyncio.Lock()):
            cur = self._user_drafts.get(key)
            if cur is None:
                raise ApiError(404, "OBJECT_NOT_FOUND", "用户草稿不存在")
            if cur.revision != expected_revision:
                raise ApiError(409, "DRAFT_REVISION_CONFLICT", "草稿版本冲突，请重新读取", details={"currentRevision": cur.revision})
            self._user_drafts.pop(key, None)

    async def list_task_drafts(
        self, *, limit: int, after_fav: bool | None, after_updated_at: str | None, after_draft_id: str | None
    ) -> list[StoredTaskDraft]:
        all_rows = list(self._task_drafts.values())
        all_rows.sort(key=lambda d: self._draft_sort_key(bool(d.payload.get("isFavorite")), d.updated_at, d.draft_id), reverse=True)
        if after_fav is not None and after_updated_at is not None and after_draft_id is not None:
            pivot = self._draft_sort_key(after_fav, after_updated_at, after_draft_id)
            all_rows = [d for d in all_rows if self._draft_sort_key(bool(d.payload.get("isFavorite")), d.updated_at, d.draft_id) < pivot]
        return [deepcopy(d) for d in all_rows[: limit + 1]]

    async def get_task_draft(self, draft_id: str) -> StoredTaskDraft | None:
        row = self._task_drafts.get(draft_id)
        return deepcopy(row) if row else None

    async def save_task_draft(
        self, draft_id: str, *, expected_revision: int | None, payload: dict[str, Any]
    ) -> StoredTaskDraft:
        async with self._task_draft_locks.setdefault(draft_id, asyncio.Lock()):
            cur = self._task_drafts.get(draft_id)
            if cur is None:
                if expected_revision is not None and expected_revision != 0:
                    raise ApiError(409, "DRAFT_REVISION_CONFLICT", "任务草稿版本冲突", details={"currentRevision": 0})
                row = StoredTaskDraft(draft_id, 1, deepcopy(payload), self._now())
                self._task_drafts[draft_id] = row
                return deepcopy(row)
            if expected_revision is None or cur.revision != expected_revision:
                raise ApiError(409, "DRAFT_REVISION_CONFLICT", "任务草稿版本冲突", details={"currentRevision": cur.revision})
            row = StoredTaskDraft(draft_id, cur.revision + 1, deepcopy(payload), self._now())
            self._task_drafts[draft_id] = row
            return deepcopy(row)

    async def set_task_draft_favorite(
        self, draft_id: str, *, expected_revision: int, is_favorite: bool
    ) -> StoredTaskDraft:
        async with self._task_draft_locks.setdefault(draft_id, asyncio.Lock()):
            cur = self._task_drafts.get(draft_id)
            if cur is None:
                raise ApiError(404, "OBJECT_NOT_FOUND", "任务草稿不存在")
            if cur.revision != expected_revision:
                raise ApiError(409, "DRAFT_REVISION_CONFLICT", "任务草稿版本冲突", details={"currentRevision": cur.revision})
            if bool(cur.payload.get("isFavorite")) == is_favorite:
                return deepcopy(cur)
            next_payload = {**deepcopy(cur.payload), "isFavorite": is_favorite}
            row = StoredTaskDraft(draft_id, cur.revision + 1, next_payload, self._now())
            self._task_drafts[draft_id] = row
            return deepcopy(row)
