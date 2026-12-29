"""Shared models, helpers, and repository protocol for scenes, presets, and drafts."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from typing import Any, Protocol

from backend.core.errors import ApiError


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
