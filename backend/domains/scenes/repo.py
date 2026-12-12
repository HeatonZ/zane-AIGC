"""Repository layer for scenes, versions, option presets, user drafts, and task drafts."""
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
from backend.core.security import canonical_sha256


def _iso(val: Any) -> str:
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(val)


def normalize_scene_version_timestamp(value: Any) -> str:
    """Normalize a client-submitted scene version timestamp to an ISO-8601 UTC string."""
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, "INVALID_SCENE_VERSION", "publishedAt 必须为非空 ISO 时间字符串")
    raw = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        raise ApiError(400, "INVALID_SCENE_VERSION", "publishedAt 不是合法的 ISO 时间") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _loads_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    return deepcopy(raw) if isinstance(raw, dict) else {}


def referenced_preset_ids_from_draft(draft: dict[str, Any]) -> list[str]:
    """Extract sorted unique optionPresetId references from a scene draft's workflow."""
    workflow = draft.get("workflow") if isinstance(draft.get("workflow"), dict) else None
    if not isinstance(workflow, dict):
        return []
    ids: set[str] = set()
    for inp in workflow.get("inputs") if isinstance(workflow.get("inputs"), list) else []:
        if isinstance(inp, dict) and isinstance(inp.get("optionPresetId"), str) and inp["optionPresetId"]:
            ids.add(inp["optionPresetId"])
    for step in workflow.get("steps") if isinstance(workflow.get("steps"), list) else []:
        if not isinstance(step, dict):
            continue
        comfy = step.get("comfyui") if isinstance(step.get("comfyui"), dict) else None
        if not isinstance(comfy, dict):
            continue
        for binding in comfy.get("bindings") if isinstance(comfy.get("bindings"), list) else []:
            if not isinstance(binding, dict):
                continue
            fmt = binding.get("sourceInputFormat")
            if isinstance(fmt, dict) and isinstance(fmt.get("optionPresetId"), str) and fmt["optionPresetId"]:
                ids.add(fmt["optionPresetId"])
    return sorted(ids)


@dataclass(frozen=True, slots=True)
class StoredScene:
    scene_id: str
    name: str
    sort_order: int
    revision: int
    content_hash: str
    draft: dict[str, Any]
    updated_at: str


@dataclass(frozen=True, slots=True)
class StoredSceneVersion:
    scene_id: str
    version: int
    publication_id: str
    content_hash: str
    snapshot: dict[str, Any]
    published_by: str | None
    published_at: str


@dataclass(frozen=True, slots=True)
class StoredOptionPreset:
    preset_id: str
    name: str
    revision: int
    content_hash: str
    payload: dict[str, Any]
    updated_at: str


@dataclass(frozen=True, slots=True)
class StoredUserDraft:
    owner_user_id: str
    draft_id: str
    scene_id: str
    revision: int
    payload: dict[str, Any]
    updated_at: str


@dataclass(frozen=True, slots=True)
class StoredTaskDraft:
    draft_id: str
    revision: int
    payload: dict[str, Any]
    updated_at: str


class SceneRepository(Protocol):
    async def list_scenes(self, *, limit: int, after_sort_order: int | None, after_scene_id: str | None) -> list[StoredScene]: ...
    async def get_scene(self, scene_id: str) -> StoredScene | None: ...
    async def create_scene(self, scene_id: str, name: str, sort_order: int, draft: dict[str, Any]) -> StoredScene: ...
    async def update_scene(
        self,
        scene_id: str,
        *,
        expected_revision: int,
        name: str | None,
        sort_order: int | None,
        draft: dict[str, Any] | None,
    ) -> StoredScene: ...
    async def delete_scene(self, scene_id: str, *, expected_revision: int) -> None: ...

    async def publish_scene(
        self,
        scene_id: str,
        *,
        expected_revision: int,
        publication_id: str,
        published_by: str | None,
        snapshot: dict[str, Any] | None = None,
        published_at: str | None = None,
    ) -> tuple[bool, StoredSceneVersion]: ...
    async def list_versions(self, scene_id: str, *, limit: int, after_version: int | None) -> list[StoredSceneVersion]: ...
    async def get_version(self, scene_id: str, version: int) -> StoredSceneVersion | None: ...
    async def get_latest_version(self, scene_id: str) -> StoredSceneVersion | None: ...
    async def list_latest_versions(self, scene_ids: list[str] | None = None) -> dict[str, StoredSceneVersion]: ...

    async def list_presets(self) -> list[StoredOptionPreset]: ...
    async def get_preset(self, preset_id: str) -> StoredOptionPreset | None: ...
    async def get_presets_by_ids(self, preset_ids: list[str]) -> list[StoredOptionPreset]: ...
    async def create_preset(self, preset_id: str, name: str, payload: dict[str, Any]) -> StoredOptionPreset: ...
    async def update_preset(
        self, preset_id: str, *, expected_revision: int, name: str | None, payload: dict[str, Any] | None
    ) -> StoredOptionPreset: ...
    async def delete_preset(self, preset_id: str, *, expected_revision: int) -> None: ...

    async def list_user_drafts(
        self, owner_user_id: str, *, limit: int, after_fav: bool | None, after_updated_at: str | None, after_draft_id: str | None
    ) -> list[StoredUserDraft]: ...
    async def get_user_draft(self, owner_user_id: str, draft_id: str) -> StoredUserDraft | None: ...
    async def save_user_draft(
        self, owner_user_id: str, draft_id: str, *, scene_id: str, expected_revision: int | None, payload: dict[str, Any]
    ) -> StoredUserDraft: ...
    async def set_user_draft_favorite(
        self, owner_user_id: str, draft_id: str, *, expected_revision: int, is_favorite: bool
    ) -> StoredUserDraft: ...
    async def delete_user_draft(self, owner_user_id: str, draft_id: str, *, expected_revision: int) -> None: ...

    async def list_task_drafts(
        self, *, limit: int, after_fav: bool | None, after_updated_at: str | None, after_draft_id: str | None
    ) -> list[StoredTaskDraft]: ...
    async def get_task_draft(self, draft_id: str) -> StoredTaskDraft | None: ...
    async def save_task_draft(
        self, draft_id: str, *, expected_revision: int | None, payload: dict[str, Any]
    ) -> StoredTaskDraft: ...
    async def set_task_draft_favorite(
        self, draft_id: str, *, expected_revision: int, is_favorite: bool
    ) -> StoredTaskDraft: ...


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
