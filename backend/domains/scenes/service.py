"""Scene draft, immutable publication, diff, option preset, and draft services."""
from __future__ import annotations

from copy import deepcopy
import json
from typing import Any, Literal

from backend.core.errors import ApiError
from backend.core.pagination import decode_cursor, encode_cursor
from backend.core.security import Principal, canonical_sha256

from .models import (
    AvailableSceneDetailResponse,
    AvailableSceneListResponse,
    AvailableSceneSummary,
    CreateOptionPresetRequest,
    CreateSceneRequest,
    DeleteDraftResponse,
    DeleteOptionPresetResponse,
    DeleteSceneResponse,
    DiffChange,
    DraftFavoriteRequest,
    OptionPresetListResponse,
    OptionPresetResponse,
    PublishSceneRequest,
    PublishSceneResponse,
    SaveTaskDraftRequest,
    SaveUserDraftRequest,
    SceneDetailResponse,
    SceneDiffResponse,
    SceneDraftDiffChange,
    SceneDraftDiffPageResponse,
    SceneDraftDiffValue,
    SceneDraftDiffValuePageResponse,
    SceneListResponse,
    SceneSummary,
    SceneVersionDetailResponse,
    SceneVersionListResponse,
    SceneVersionSummary,
    TaskDraftEnvelopeResponse,
    TaskDraftItem,
    TaskDraftListResponse,
    UpdateOptionPresetRequest,
    UpdateSceneRequest,
    UserDraftEnvelopeResponse,
    UserDraftItem,
    UserDraftListResponse,
    WorkspaceEnvelopeResponse,
    WorkspaceStatusResponse,
)
from .repo import (
    SceneRepository,
    StoredOptionPreset,
    StoredScene,
    StoredSceneVersion,
    StoredTaskDraft,
    StoredUserDraft,
    normalize_scene_version_timestamp,
    referenced_preset_ids_from_draft,
)

_WORKSPACE_VERSION_LIMIT = 10


def validate_and_normalize_workflow(scene_id: str, workflow: dict[str, Any] | None) -> dict[str, Any] | None:
    """Validate workflow structure and bounds without mutating caller inputs."""
    if workflow is None:
        return None
    if not isinstance(workflow, dict):
        raise ApiError(400, "INVALID_SCENE_DRAFT", "workflow 必须为对象")
    if "publishedScene" in workflow and workflow["publishedScene"] is not None:
        raise ApiError(400, "INVALID_SCENE_DRAFT", "草稿不能自行设置 publishedScene 来源标记")
    if workflow.get("sceneId") is not None and workflow.get("sceneId") != scene_id:
        raise ApiError(400, "SCENE_ID_MISMATCH", "workflow.sceneId 必须与目标场景一致")

    steps = workflow.get("steps", [])
    inputs = workflow.get("inputs", [])
    outputs = workflow.get("outputs", [])
    if not isinstance(steps, list) or not isinstance(inputs, list) or not isinstance(outputs, list):
        raise ApiError(400, "INVALID_WORKFLOW", "workflow.steps / inputs / outputs 必须为数组")
    if len(steps) > 100 or len(inputs) > 200:
        raise ApiError(400, "INVALID_WORKFLOW", "工作流规模超出限制（最多 100 步 / 200 输入）")

    seen_step_ids: set[str] = set()
    for step in steps:
        if not isinstance(step, dict):
            raise ApiError(400, "INVALID_WORKFLOW", "工作流步骤必须为对象")
        sid = step.get("id")
        sname = step.get("name")
        skind = step.get("kind")
        if not isinstance(sid, str) or not sid or not isinstance(sname, str) or not sname or not isinstance(skind, str) or not skind:
            raise ApiError(400, "INVALID_WORKFLOW", "步骤必须包含非空 id、name 与 kind")
        if sid in seen_step_ids:
            raise ApiError(400, "INVALID_WORKFLOW", f"工作流步骤 id 重复: {sid}")
        seen_step_ids.add(sid)

    normalized = deepcopy(workflow)
    normalized["sceneId"] = scene_id
    return normalized


def _normalize_draft_doc(scene_id: str, scene_meta: dict[str, Any], workflow: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "scene": deepcopy(scene_meta),
        "workflow": validate_and_normalize_workflow(scene_id, workflow),
    }


def _scene_version_entry(entry: Any, scene_id: str) -> tuple[dict[str, Any], str, str]:
    """Validate one workspace SceneVersion and build its immutable repository snapshot."""
    if not isinstance(entry, dict):
        raise ApiError(400, "INVALID_SCENE_VERSION", "sceneVersion 条目必须为对象")
    publication_id = entry.get("id")
    version_label = entry.get("version")
    if not isinstance(publication_id, str) or not publication_id.strip():
        raise ApiError(400, "INVALID_SCENE_VERSION", "sceneVersion.id 必须为非空字符串")
    if not isinstance(version_label, str) or not version_label.strip():
        raise ApiError(400, "INVALID_SCENE_VERSION", "sceneVersion.version 必须为非空字符串")
    if not isinstance(entry.get("scene"), dict):
        raise ApiError(400, "INVALID_SCENE_VERSION", "sceneVersion.scene 必须为对象")
    if not isinstance(entry.get("workflow"), dict):
        raise ApiError(400, "INVALID_SCENE_VERSION", "sceneVersion.workflow 必须为对象")
    if not isinstance(entry.get("optionPresets"), list):
        raise ApiError(400, "INVALID_SCENE_VERSION", "sceneVersion.optionPresets 必须为数组")
    publication = entry.get("publication")
    if publication is not None and not isinstance(publication, dict):
        raise ApiError(400, "INVALID_SCENE_VERSION", "sceneVersion.publication 必须为对象")
    published_at = normalize_scene_version_timestamp(entry.get("publishedAt"))
    snapshot: dict[str, Any] = {
        "scene": deepcopy(entry["scene"]),
        "workflow": deepcopy(entry["workflow"]),
        "optionPresets": deepcopy(entry["optionPresets"]),
        "version": version_label.strip(),
        "publishedAt": published_at,
    }
    if isinstance(publication, dict):
        snapshot["publication"] = deepcopy(publication)
    return snapshot, publication_id.strip(), published_at


def _diff_values(prefix: str, before: Any, after: Any, out: list[DiffChange]) -> None:
    if before == after:
        return
    if isinstance(before, dict) and isinstance(after, dict):
        all_keys = sorted(set(before.keys()) | set(after.keys()))
        for key in all_keys:
            child_path = f"{prefix}.{key}" if prefix else key
            if key not in before:
                out.append(DiffChange(path=child_path, kind="added", after=after[key]))
            elif key not in after:
                out.append(DiffChange(path=child_path, kind="removed", before=before[key]))
            else:
                _diff_values(child_path, before[key], after[key], out)
        return
    out.append(DiffChange(path=prefix or "$", kind="changed", before=before, after=after))


def _to_version_summary(v: StoredSceneVersion) -> SceneVersionSummary:
    return SceneVersionSummary(
        sceneId=v.scene_id,
        version=v.version,
        publicationId=v.publication_id,
        contentHash=v.content_hash,
        publishedBy=v.published_by,
        publishedAt=v.published_at,
    )


def _to_version_detail(v: StoredSceneVersion) -> SceneVersionDetailResponse:
    return SceneVersionDetailResponse(
        sceneId=v.scene_id,
        version=v.version,
        publicationId=v.publication_id,
        contentHash=v.content_hash,
        publishedBy=v.published_by,
        publishedAt=v.published_at,
        snapshot=deepcopy(v.snapshot),
    )


def _to_preset_response(p: StoredOptionPreset) -> OptionPresetResponse:
    return OptionPresetResponse(
        presetId=p.preset_id,
        name=p.name,
        revision=p.revision,
        contentHash=p.content_hash,
        payload=deepcopy(p.payload),
        updatedAt=p.updated_at,
    )


def _to_user_draft(d: StoredUserDraft) -> UserDraftItem:
    ver_id = str(d.payload.get("versionId") or "1")
    return UserDraftItem(
        id=d.draft_id,
        draftId=d.draft_id,
        userId=d.owner_user_id,
        sceneId=d.scene_id,
        versionId=ver_id,
        revision=max(1, d.revision),
        title=str(d.payload.get("title") or ""),
        inputValues=deepcopy(d.payload.get("inputValues")) if isinstance(d.payload.get("inputValues"), dict) else {},
        isFavorite=bool(d.payload.get("isFavorite")),
        updatedAt=d.updated_at,
    )


def _to_user_draft_envelope(d: StoredUserDraft) -> UserDraftEnvelopeResponse:
    item = _to_user_draft(d)
    return UserDraftEnvelopeResponse(**item.model_dump(), draft=item.model_dump(mode="json"))


def _to_task_draft(d: StoredTaskDraft, *, include_values: bool) -> TaskDraftItem:
    raw_status = d.payload.get("status")
    status = raw_status if raw_status in ("draft", "completed", "failed") else "draft"
    raw_inputs = d.payload.get("inputValues")
    has_inputs = isinstance(raw_inputs, dict)
    summary_text = str(d.payload.get("summary") or "") if include_values else ""
    return TaskDraftItem(
        id=d.draft_id,
        draftId=d.draft_id,
        sceneId=str(d.payload.get("sceneId") or ""),
        revision=max(1, d.revision),
        title=str(d.payload.get("title") or ""),
        summary=summary_text,
        status=status,
        isFavorite=bool(d.payload.get("isFavorite")),
        inputValues=deepcopy(raw_inputs) if include_values and has_inputs else None,
        createdAt=str(d.payload.get("createdAt") or d.updated_at),
        updatedAt=d.updated_at,
        summaryOmitted=not include_values,
        inputValuesOmitted=not include_values,
        runResultOmitted=True,
    )


def _to_task_draft_envelope(d: StoredTaskDraft, *, include_values: bool) -> TaskDraftEnvelopeResponse:
    item = _to_task_draft(d, include_values=include_values)
    return TaskDraftEnvelopeResponse(
        **item.model_dump(),
        draft=item.model_dump(mode="json"),
        nextAction="get_task_draft",
    )


def _diff_section_from_path(path: str) -> Literal["scene", "workflow", "inputs", "steps", "outputs", "optionPresets"]:
    if path.startswith("optionPresets"):
        return "optionPresets"
    if path.startswith("workflow.inputs"):
        return "inputs"
    if path.startswith("workflow.steps"):
        return "steps"
    if path.startswith("workflow.outputs"):
        return "outputs"
    if path.startswith("workflow"):
        return "workflow"
    return "scene"


def _encode_diff_value(present: bool, raw: Any, *, offset: int = 0, limit: int = 16384) -> SceneDraftDiffValue:
    if not present:
        return SceneDraftDiffValue(
            present=False,
            format="json",
            text="",
            totalChars=0,
            offset=0,
            nextOffset=None,
            complete=True,
        )
    text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, indent=2)
    fmt: Literal["text", "json"] = "text" if isinstance(raw, str) else "json"
    total_chars = len(text)
    off = max(0, min(offset, total_chars))
    lim = max(1, min(limit, 65536))
    slice_text = text[off : off + lim]
    next_off = off + len(slice_text) if (off + len(slice_text)) < total_chars else None
    return SceneDraftDiffValue(
        present=True,
        format=fmt,
        text=slice_text,
        totalChars=total_chars,
        offset=off,
        nextOffset=next_off,
        complete=off == 0 and next_off is None,
    )


class SceneService:
    """Business service for normalized scenes, immutable versions, option presets, and drafts."""

    def __init__(self, repo: SceneRepository, *, settings_repo: Any | None = None) -> None:
        self._repo = repo
        self._settings = settings_repo
        self._workspace_initialized = False

    async def _list_all_scenes(self) -> list[StoredScene]:
        out: list[StoredScene] = []
        after_order: int | None = None
        after_id: str | None = None
        while True:
            page = await self._repo.list_scenes(limit=100, after_sort_order=after_order, after_scene_id=after_id)
            if not page:
                break
            chunk = page[:100]
            out.extend(chunk)
            if len(page) <= 100:
                break
            after_order = chunk[-1].sort_order
            after_id = chunk[-1].scene_id
        return out

    async def _list_all_task_drafts(self) -> list[StoredTaskDraft]:
        out: list[StoredTaskDraft] = []
        after_fav: bool | None = None
        after_at: str | None = None
        after_id: str | None = None
        while True:
            page = await self._repo.list_task_drafts(
                limit=100, after_fav=after_fav, after_updated_at=after_at, after_draft_id=after_id
            )
            if not page:
                break
            chunk = page[:100]
            out.extend(chunk)
            if len(page) <= 100:
                break
            after_fav = bool(chunk[-1].payload.get("isFavorite"))
            after_at = chunk[-1].updated_at
            after_id = chunk[-1].draft_id
        return out

    async def _is_workspace_initialized(self) -> bool:
        if self._workspace_initialized:
            return True
        if self._settings is not None:
            saved = await self._settings.get("workspace-initialized")
            if saved is not None and bool(saved.value.get("initialized")):
                self._workspace_initialized = True
                return True
        return False

    async def _mark_workspace_initialized(self) -> None:
        self._workspace_initialized = True
        if self._settings is not None:
            saved = await self._settings.get("workspace-initialized")
            if saved is None or not bool(saved.value.get("initialized")):
                try:
                    await self._settings.put_checked(
                        "workspace-initialized",
                        saved.revision if saved is not None else 0,
                        {"initialized": True},
                    )
                except ApiError as exc:
                    if exc.code != "RESOURCE_REVISION_CONFLICT":
                        raise

    async def workspace_status(self) -> WorkspaceStatusResponse:
        rows = await self._list_all_scenes()
        presets = await self._repo.list_presets()
        drafts = await self._list_all_task_drafts()
        initialized = bool(rows or presets or drafts) or await self._is_workspace_initialized()
        latest = await self._repo.list_latest_versions([r.scene_id for r in rows]) if rows else {}
        version_sum = sum(v.version for v in latest.values())
        rev = max(1, sum(r.revision for r in rows) + sum(p.revision for p in presets) + sum(d.revision for d in drafts) + version_sum) if initialized else None
        return WorkspaceStatusResponse(initialized=initialized, workspaceRevision=rev)

    async def workspace_snapshot(self, *, auto_initialize: bool = False) -> WorkspaceEnvelopeResponse:
        if auto_initialize:
            await self._mark_workspace_initialized()
        rows = await self._list_all_scenes()
        presets = await self._repo.list_presets()
        drafts = await self._list_all_task_drafts()
        initialized = bool(rows or presets or drafts) or await self._is_workspace_initialized()
        if not initialized:
            return WorkspaceEnvelopeResponse(workspace=None)
        latest = await self._repo.list_latest_versions([r.scene_id for r in rows]) if rows else {}
        scenes_list: list[dict[str, Any]] = []
        workflows_map: dict[str, Any] = {}
        versions_map: dict[str, Any] = {}
        for r in rows:
            sc_meta = deepcopy(r.draft.get("scene")) if isinstance(r.draft.get("scene"), dict) else {}
            sc_meta.setdefault("id", r.scene_id)
            sc_meta.setdefault("title", r.name)
            sc_meta.setdefault("shortTitle", r.name)
            sc_meta.setdefault("summary", "")
            sc_meta.setdefault("description", "")
            sc_meta.setdefault("cover", "/basic-image-layout.svg")
            sc_meta.setdefault("accent", "green")
            sc_meta.setdefault("stages", [])
            scenes_list.append(sc_meta)
            wf = deepcopy(r.draft.get("workflow")) if isinstance(r.draft.get("workflow"), dict) else {"id": r.scene_id, "sceneId": r.scene_id, "name": r.name, "inputs": [], "outputs": [], "steps": []}
            workflows_map[r.scene_id] = wf
            stored_versions = await self._repo.list_versions(r.scene_id, limit=_WORKSPACE_VERSION_LIMIT, after_version=None)
            if stored_versions:
                versions_asc: list[dict[str, Any]] = []
                for v in reversed(stored_versions):
                    raw_presets = v.snapshot.get("optionPresets")
                    norm_presets: list[dict[str, Any]] = []
                    if isinstance(raw_presets, list):
                        for item in raw_presets:
                            if not isinstance(item, dict):
                                continue
                            if isinstance(item.get("id"), str):
                                norm_presets.append(deepcopy(item))
                            elif isinstance(item.get("presetId"), str):
                                payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
                                norm_presets.append(
                                    deepcopy(payload)
                                    | {
                                        "id": item["presetId"],
                                        "name": str(item.get("name") or item["presetId"]),
                                    }
                                )
                    entry: dict[str, Any] = {
                        "id": v.publication_id,
                        "version": str(v.snapshot.get("version") or v.version),
                        "publishedAt": v.published_at,
                        "scene": deepcopy(v.snapshot.get("scene") or sc_meta),
                        "workflow": deepcopy(v.snapshot.get("workflow") or wf),
                        "optionPresets": norm_presets,
                    }
                    if isinstance(v.snapshot.get("publication"), dict):
                        entry["publication"] = deepcopy(v.snapshot["publication"])
                    versions_asc.append(entry)
                versions_asc = versions_asc[-_WORKSPACE_VERSION_LIMIT:]
                versions_map[r.scene_id] = {
                    "publishedVersionId": versions_asc[-1]["id"],
                    "versions": versions_asc,
                }
        version_sum = sum(v.version for v in latest.values())
        rev = max(1, sum(r.revision for r in rows) + sum(p.revision for p in presets) + sum(d.revision for d in drafts) + version_sum)
        return WorkspaceEnvelopeResponse(
            workspace={
                "format": "zane-studio.workspace/v1",
                "revision": rev,
                "scenes": scenes_list,
                "workflows": workflows_map,
                "optionPresets": [deepcopy(p.payload) | {"id": p.preset_id, "name": p.name} for p in presets],
                "drafts": [deepcopy(d.payload) | {"id": d.draft_id, "revision": d.revision} for d in drafts],
                "sceneVersions": versions_map,
            }
        )

    @staticmethod
    def _parse_limit(limit: int, *, default: int = 20, max_val: int = 100) -> int:
        if limit < 1 or limit > max_val:
            raise ApiError(400, "INVALID_REQUEST", f"limit 必须位于 1 到 {max_val} 之间")
        return limit

    async def list_scenes(self, *, limit: int = 20, cursor: str | None = None) -> SceneListResponse:
        lim = self._parse_limit(limit)
        after_sort: int | None = None
        after_id: str | None = None
        if cursor is not None:
            cur = decode_cursor(cursor, expected_filter_hash="scenes")
            after_sort, after_id = int(cur["s"]), str(cur["id"])
        rows = await self._repo.list_scenes(limit=lim, after_sort_order=after_sort, after_scene_id=after_id)
        has_more = len(rows) > lim
        page = rows[:lim]
        latest = await self._repo.list_latest_versions([r.scene_id for r in page]) if page else {}
        next_cur = (
            encode_cursor({"s": page[-1].sort_order, "id": page[-1].scene_id}, filter_hash="scenes")
            if has_more and page
            else None
        )
        return SceneListResponse(
            items=[
                SceneSummary(
                    sceneId=r.scene_id,
                    name=r.name,
                    sortOrder=r.sort_order,
                    revision=r.revision,
                    contentHash=r.content_hash,
                    publishedVersion=latest[r.scene_id].version if r.scene_id in latest else None,
                    updatedAt=r.updated_at,
                )
                for r in page
            ],
            nextCursor=next_cur,
            hasMore=has_more,
        )

    async def _build_draft_snapshot_view(self, scene_row: StoredScene) -> tuple[dict[str, Any], list[str], list[str]]:
        ref_ids = referenced_preset_ids_from_draft(scene_row.draft)
        presets = await self._repo.get_presets_by_ids(ref_ids)
        found_map = {p.preset_id: p for p in presets}
        missing = [pid for pid in ref_ids if pid not in found_map]
        preset_payloads = [
            {
                "presetId": found_map[pid].preset_id,
                "name": found_map[pid].name,
                "revision": found_map[pid].revision,
                "payload": deepcopy(found_map[pid].payload),
            }
            for pid in ref_ids
            if pid in found_map
        ]
        snap = {
            "scene": deepcopy(scene_row.draft.get("scene") if isinstance(scene_row.draft.get("scene"), dict) else {}),
            "workflow": deepcopy(scene_row.draft.get("workflow")),
            "optionPresets": preset_payloads,
            "draftContentHash": scene_row.content_hash,
        }
        return snap, ref_ids, missing

    async def get_scene(self, scene_id: str) -> SceneDetailResponse:
        row = await self._repo.get_scene(scene_id)
        if row is None:
            raise ApiError(404, "SCENE_NOT_FOUND", "没有找到此场景")
        vers = await self._repo.list_versions(scene_id, limit=50, after_version=None)
        latest = vers[0] if vers else None
        draft_snap, ref_ids, missing = await self._build_draft_snapshot_view(row)
        matches_pub = bool(latest is not None and canonical_sha256(draft_snap) == latest.content_hash)
        return SceneDetailResponse(
            sceneId=row.scene_id,
            name=row.name,
            sortOrder=row.sort_order,
            revision=row.revision,
            contentHash=row.content_hash,
            publishedVersion=latest.version if latest else None,
            updatedAt=row.updated_at,
            draft=deepcopy(row.draft),
            referencedPresetIds=ref_ids,
            missingPresetIds=missing,
            draftMatchesPublished=matches_pub,
            versions=[_to_version_summary(v) for v in vers],
        )

    async def create_scene(self, req: CreateSceneRequest) -> SceneDetailResponse:
        draft_doc = _normalize_draft_doc(req.sceneId, req.scene, req.workflow)
        await self._repo.create_scene(req.sceneId, req.name.strip(), req.sortOrder, draft_doc)
        return await self.get_scene(req.sceneId)

    async def update_scene(self, scene_id: str, req: UpdateSceneRequest) -> SceneDetailResponse:
        existing = await self._repo.get_scene(scene_id)
        if existing is None:
            raise ApiError(404, "SCENE_NOT_FOUND", "没有找到此场景")
        next_draft: dict[str, Any] | None = None
        if req.scene is not None or req.workflow is not None:
            scene_meta = req.scene if req.scene is not None else (existing.draft.get("scene") if isinstance(existing.draft.get("scene"), dict) else {})
            wf = req.workflow if req.workflow is not None else existing.draft.get("workflow")
            next_draft = _normalize_draft_doc(scene_id, scene_meta, wf)
        await self._repo.update_scene(
            scene_id,
            expected_revision=req.revision,
            name=req.name.strip() if req.name is not None else None,
            sort_order=req.sortOrder,
            draft=next_draft,
        )
        return await self.get_scene(scene_id)

    async def delete_scene(self, scene_id: str, *, revision: int) -> DeleteSceneResponse:
        if revision < 1:
            raise ApiError(400, "INVALID_REQUEST", "revision 必须为正整数")
        await self._repo.delete_scene(scene_id, expected_revision=revision)
        return DeleteSceneResponse(sceneId=scene_id, deleted=True)

    async def publish_scene(self, scene_id: str, req: PublishSceneRequest, *, actor_id: str | None) -> PublishSceneResponse:
        created, ver = await self._repo.publish_scene(
            scene_id,
            expected_revision=req.revision,
            publication_id=req.publicationId.strip(),
            published_by=actor_id,
        )
        return PublishSceneResponse(created=created, version=_to_version_detail(ver))

    async def list_versions(self, scene_id: str, *, limit: int = 20, cursor: str | None = None) -> SceneVersionListResponse:
        if await self._repo.get_scene(scene_id) is None:
            raise ApiError(404, "SCENE_NOT_FOUND", "没有找到此场景")
        lim = self._parse_limit(limit)
        after_ver: int | None = None
        if cursor is not None:
            cur = decode_cursor(cursor, expected_filter_hash=f"vers:{scene_id}")
            after_ver = int(cur["v"])
        rows = await self._repo.list_versions(scene_id, limit=lim, after_version=after_ver)
        has_more = len(rows) > lim
        page = rows[:lim]
        next_cur = encode_cursor({"v": page[-1].version}, filter_hash=f"vers:{scene_id}") if has_more and page else None
        return SceneVersionListResponse(items=[_to_version_summary(v) for v in page], nextCursor=next_cur, hasMore=has_more)

    async def get_version(self, scene_id: str, version: int) -> SceneVersionDetailResponse:
        if version < 1:
            raise ApiError(400, "INVALID_REQUEST", "版本号无效")
        ver = await self._repo.get_version(scene_id, version)
        if ver is None:
            raise ApiError(404, "SCENE_VERSION_NOT_FOUND", "没有找到指定场景版本")
        return _to_version_detail(ver)

    async def diff_scene(self, scene_id: str, *, target_version: int | None = None) -> SceneDiffResponse:
        scene_row = await self._repo.get_scene(scene_id)
        if scene_row is None:
            raise ApiError(404, "SCENE_NOT_FOUND", "没有找到此场景")
        ver = (
            await self._repo.get_version(scene_id, target_version)
            if target_version is not None
            else await self._repo.get_latest_version(scene_id)
        )
        if ver is None:
            raise ApiError(404, "SCENE_VERSION_NOT_FOUND", "场景尚未发布或目标版本不存在")
        draft_snap, _, _ = await self._build_draft_snapshot_view(scene_row)
        draft_cmp = {k: draft_snap[k] for k in ("scene", "workflow", "optionPresets")}
        target_cmp = {k: ver.snapshot.get(k) for k in ("scene", "workflow", "optionPresets")}
        changes: list[DiffChange] = []
        _diff_values("", target_cmp, draft_cmp, changes)
        return SceneDiffResponse(
            sceneId=scene_id,
            draftRevision=scene_row.revision,
            draftContentHash=canonical_sha256(draft_snap),
            targetVersion=ver.version,
            targetContentHash=ver.content_hash,
            equal=len(changes) == 0,
            changes=changes,
        )

    async def _compute_draft_diff_entries(
        self, scene_id: str
    ) -> tuple[StoredScene, StoredSceneVersion | None, str, str, list[DiffChange]]:
        scene_row = await self._repo.get_scene(scene_id)
        if scene_row is None:
            raise ApiError(404, "SCENE_NOT_FOUND", "没有找到此场景")
        ver = await self._repo.get_latest_version(scene_id)
        draft_snap, _, _ = await self._build_draft_snapshot_view(scene_row)
        draft_hash = canonical_sha256(draft_snap)
        rev_hash = canonical_sha256({"revision": scene_row.revision, "draftContentHash": draft_hash})
        draft_cmp = {k: draft_snap[k] for k in ("scene", "workflow", "optionPresets")}
        target_cmp = (
            {k: ver.snapshot.get(k) for k in ("scene", "workflow", "optionPresets")}
            if ver is not None
            else {"scene": {}, "workflow": None, "optionPresets": []}
        )
        changes: list[DiffChange] = []
        _diff_values("", target_cmp, draft_cmp, changes)
        return scene_row, ver, rev_hash, draft_hash, changes

    async def diff_scene_draft_page(
        self,
        scene_id: str,
        *,
        cursor: str | None = None,
        limit: int = 50,
        value_limit: int = 4096,
    ) -> SceneDraftDiffPageResponse:
        _, ver, rev_hash, draft_hash, raw_changes = await self._compute_draft_diff_entries(scene_id)
        lim = max(1, min(limit, 200))
        vlim = max(64, min(value_limit, 65536))
        offset = 0
        if cursor is not None:
            cur = decode_cursor(cursor, expected_filter_hash=f"sdiff:{scene_id}:{rev_hash}")
            offset = max(0, int(cur.get("offset") or 0))
        summary = {"added": 0, "removed": 0, "changed": 0, "reordered": 0}
        for ch in raw_changes:
            summary[ch.kind] = summary.get(ch.kind, 0) + 1
        sliced = raw_changes[offset : offset + lim + 1]
        has_more = len(sliced) > lim
        page = sliced[:lim]
        next_cur = (
            encode_cursor({"offset": offset + lim}, filter_hash=f"sdiff:{scene_id}:{rev_hash}") if has_more else None
        )
        rendered: list[SceneDraftDiffChange] = []
        for ch in page:
            cid = canonical_sha256({"path": ch.path, "kind": ch.kind})[:24]
            section = _diff_section_from_path(ch.path)
            rendered.append(
                SceneDraftDiffChange(
                    changeId=cid,
                    path=ch.path,
                    section=section,
                    objectId=None,
                    objectLabel=section,
                    label=ch.path,
                    kind=ch.kind,
                    before=_encode_diff_value(ch.kind != "added", ch.before, limit=vlim),
                    after=_encode_diff_value(ch.kind != "removed", ch.after, limit=vlim),
                )
            )
        baseline = (
            {"versionId": ver.publication_id, "version": str(ver.version), "publishedAt": ver.published_at}
            if ver is not None
            else None
        )
        next_action: Literal["read_more_changes", "validate_scene_draft", "get_scene"] = (
            "read_more_changes" if has_more else ("validate_scene_draft" if raw_changes else "get_scene")
        )
        return SceneDraftDiffPageResponse(
            sceneId=scene_id,
            revision=rev_hash,
            draftRevision=rev_hash,
            contentHash=draft_hash,
            baseline=baseline,
            comparisonBasis="publication-ready",
            preparationWarnings=[],
            hasChanges=len(raw_changes) > 0,
            summary=summary,  # type: ignore[arg-type]
            total=len(raw_changes),
            valueBudgetChars=65536,
            changes=rendered,
            hasMore=has_more,
            nextCursor=next_cur,
            nextAction=next_action,
        )

    async def diff_scene_draft_value(
        self,
        scene_id: str,
        *,
        revision: str,
        change_id: str,
        side: Literal["before", "after"],
        offset: int = 0,
        limit: int = 16384,
    ) -> SceneDraftDiffValuePageResponse:
        _, _, rev_hash, _, raw_changes = await self._compute_draft_diff_entries(scene_id)
        if revision != rev_hash:
            raise ApiError(409, "SCENE_DIFF_REVISION_MISMATCH", "场景草稿已变化，请重新读取差异")
        for ch in raw_changes:
            cid = canonical_sha256({"path": ch.path, "kind": ch.kind})[:24]
            if cid == change_id:
                present = ch.kind != "added" if side == "before" else ch.kind != "removed"
                raw_val = ch.before if side == "before" else ch.after
                val = _encode_diff_value(present, raw_val, offset=offset, limit=limit)
                return SceneDraftDiffValuePageResponse(
                    sceneId=scene_id,
                    revision=rev_hash,
                    changeId=change_id,
                    side=side,
                    value=val,
                    nextAction="get_scene_draft_diff" if val.nextOffset is None else "read_more_value",
                )
        raise ApiError(404, "OBJECT_NOT_FOUND", "未找到指定差异项")

    async def list_presets(self) -> OptionPresetListResponse:
        return OptionPresetListResponse(items=[_to_preset_response(p) for p in await self._repo.list_presets()])

    async def get_preset(self, preset_id: str) -> OptionPresetResponse:
        row = await self._repo.get_preset(preset_id)
        if row is None:
            raise ApiError(404, "OPTION_PRESET_NOT_FOUND", "没有找到此选项预设")
        return _to_preset_response(row)

    async def create_preset(self, req: CreateOptionPresetRequest) -> OptionPresetResponse:
        row = await self._repo.create_preset(req.presetId, req.name.strip(), req.payload)
        return _to_preset_response(row)

    async def update_preset(self, preset_id: str, req: UpdateOptionPresetRequest) -> OptionPresetResponse:
        row = await self._repo.update_preset(
            preset_id,
            expected_revision=req.revision,
            name=req.name.strip() if req.name is not None else None,
            payload=req.payload,
        )
        return _to_preset_response(row)

    async def delete_preset(self, preset_id: str, *, revision: int) -> DeleteOptionPresetResponse:
        if revision < 1:
            raise ApiError(400, "INVALID_REQUEST", "revision 必须为正整数")
        await self._repo.delete_preset(preset_id, expected_revision=revision)
        return DeleteOptionPresetResponse(presetId=preset_id, deleted=True, preservedPublishedSnapshots=True)

    @staticmethod
    def authorize_scene(principal: Principal, scene_id: str) -> None:
        if principal.role != "admin" and scene_id not in principal.scene_ids:
            raise ApiError(403, "SCENE_ACCESS_DENIED", "当前账号未被授权使用该场景")

    async def list_available_scenes(
        self, principal: Principal, *, limit: int = 20, cursor: str | None = None
    ) -> AvailableSceneListResponse:
        lim = self._parse_limit(limit)
        after_sort: int | None = None
        after_id: str | None = None
        fhash = f"avail:{principal.user_id}:{canonical_sha256(list(principal.scene_ids))}"
        if cursor is not None:
            cur = decode_cursor(cursor, expected_filter_hash=fhash)
            after_sort, after_id = int(cur["s"]), str(cur["id"])
        all_scenes = await self._repo.list_scenes(limit=1000, after_sort_order=after_sort, after_scene_id=after_id)
        allowed = [
            s
            for s in all_scenes
            if principal.role == "admin" or s.scene_id in principal.scene_ids
        ]
        latest = await self._repo.list_latest_versions([s.scene_id for s in allowed]) if allowed else {}
        published: list[tuple[StoredScene, StoredSceneVersion]] = [
            (s, latest[s.scene_id]) for s in allowed if s.scene_id in latest
        ]
        has_more = len(published) > lim
        page = published[:lim]
        next_cur = (
            encode_cursor({"s": page[-1][0].sort_order, "id": page[-1][0].scene_id}, filter_hash=fhash)
            if has_more and page
            else None
        )
        items: list[AvailableSceneSummary] = []
        for s, ver in page:
            meta = ver.snapshot.get("scene") if isinstance(ver.snapshot.get("scene"), dict) else {}
            items.append(
                AvailableSceneSummary(
                    sceneId=s.scene_id,
                    name=s.name,
                    title=str(meta.get("title") or s.name),
                    summary=str(meta.get("summary") or ""),
                    version=ver.version,
                    publicationId=ver.publication_id,
                    contentHash=ver.content_hash,
                    publishedAt=ver.published_at,
                )
            )
        return AvailableSceneListResponse(items=items, nextCursor=next_cur, hasMore=has_more)

    async def get_available_scene(self, principal: Principal, scene_id: str) -> AvailableSceneDetailResponse:
        self.authorize_scene(principal, scene_id)
        scene_row = await self._repo.get_scene(scene_id)
        ver = await self._repo.get_latest_version(scene_id)
        if scene_row is None or ver is None:
            raise ApiError(404, "SCENE_NOT_FOUND", "该场景尚未发布或不存在")
        meta = ver.snapshot.get("scene") if isinstance(ver.snapshot.get("scene"), dict) else {}
        wf = ver.snapshot.get("workflow") if isinstance(ver.snapshot.get("workflow"), dict) else {}
        presets = ver.snapshot.get("optionPresets") if isinstance(ver.snapshot.get("optionPresets"), list) else []
        return AvailableSceneDetailResponse(
            sceneId=scene_row.scene_id,
            name=scene_row.name,
            title=str(meta.get("title") or scene_row.name),
            summary=str(meta.get("summary") or ""),
            version=ver.version,
            publicationId=ver.publication_id,
            contentHash=ver.content_hash,
            publishedAt=ver.published_at,
            workflow=deepcopy(wf),
            optionPresets=deepcopy(presets),
        )

    async def list_user_drafts(
        self, principal: Principal, *, limit: int = 20, cursor: str | None = None
    ) -> UserDraftListResponse:
        lim = self._parse_limit(limit)
        after_fav: bool | None = None
        after_at: str | None = None
        after_id: str | None = None
        if cursor is not None:
            cur = decode_cursor(cursor, expected_filter_hash=f"udrafts:{principal.user_id}")
            after_fav, after_at, after_id = bool(cur["f"]), str(cur["at"]), str(cur["id"])
        rows = await self._repo.list_user_drafts(
            principal.user_id, limit=lim, after_fav=after_fav, after_updated_at=after_at, after_draft_id=after_id
        )
        has_more = len(rows) > lim
        page = rows[:lim]
        next_cur = (
            encode_cursor(
                {"f": bool(page[-1].payload.get("isFavorite")), "at": page[-1].updated_at, "id": page[-1].draft_id},
                filter_hash=f"udrafts:{principal.user_id}",
            )
            if has_more and page
            else None
        )
        return UserDraftListResponse(items=[_to_user_draft(d) for d in page], nextCursor=next_cur, hasMore=has_more)

    async def get_user_draft(self, principal: Principal, draft_id: str) -> UserDraftEnvelopeResponse:
        row = await self._repo.get_user_draft(principal.user_id, draft_id)
        if row is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "用户草稿不存在")
        return _to_user_draft_envelope(row)

    async def save_user_draft(self, principal: Principal, req: SaveUserDraftRequest) -> UserDraftEnvelopeResponse:
        self.authorize_scene(principal, req.sceneId)
        payload = {
            "title": req.title.strip(),
            "inputValues": deepcopy(req.inputValues),
            "isFavorite": req.isFavorite,
        }
        row = await self._repo.save_user_draft(
            principal.user_id, req.draftId, scene_id=req.sceneId, expected_revision=req.revision, payload=payload
        )
        return _to_user_draft_envelope(row)

    async def set_user_draft_favorite(
        self, principal: Principal, draft_id: str, req: DraftFavoriteRequest
    ) -> UserDraftEnvelopeResponse:
        row = await self._repo.set_user_draft_favorite(
            principal.user_id, draft_id, expected_revision=req.revision, is_favorite=req.isFavorite
        )
        return _to_user_draft_envelope(row)

    async def delete_user_draft(self, principal: Principal, draft_id: str, *, revision: int) -> DeleteDraftResponse:
        if revision < 1:
            raise ApiError(400, "INVALID_REQUEST", "revision 必须为正整数")
        await self._repo.delete_user_draft(principal.user_id, draft_id, expected_revision=revision)
        return DeleteDraftResponse(draftId=draft_id, deleted=True)

    async def list_task_drafts(self, *, limit: int = 20, cursor: str | None = None) -> TaskDraftListResponse:
        lim = self._parse_limit(limit)
        after_fav: bool | None = None
        after_at: str | None = None
        after_id: str | None = None
        if cursor is not None:
            cur = decode_cursor(cursor, expected_filter_hash="tdrafts")
            after_fav, after_at, after_id = bool(cur["f"]), str(cur["at"]), str(cur["id"])
        rows = await self._repo.list_task_drafts(limit=lim, after_fav=after_fav, after_updated_at=after_at, after_draft_id=after_id)
        has_more = len(rows) > lim
        page = rows[:lim]
        next_cur = (
            encode_cursor(
                {"f": bool(page[-1].payload.get("isFavorite")), "at": page[-1].updated_at, "id": page[-1].draft_id},
                filter_hash="tdrafts",
            )
            if has_more and page
            else None
        )
        return TaskDraftListResponse(items=[_to_task_draft(d, include_values=False) for d in page], nextCursor=next_cur, hasMore=has_more)

    async def get_task_draft(self, draft_id: str) -> TaskDraftEnvelopeResponse:
        row = await self._repo.get_task_draft(draft_id)
        if row is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "任务草稿不存在")
        return _to_task_draft_envelope(row, include_values=True)

    async def save_task_draft(self, req: SaveTaskDraftRequest) -> TaskDraftEnvelopeResponse:
        payload = {
            "sceneId": req.sceneId,
            "title": req.title.strip(),
            "summary": req.summary,
            "status": req.status,
            "isFavorite": req.isFavorite,
            "inputValues": deepcopy(req.inputValues),
        }
        row = await self._repo.save_task_draft(req.draftId, expected_revision=req.revision, payload=payload)
        return _to_task_draft_envelope(row, include_values=True)

    async def set_task_draft_favorite(self, draft_id: str, req: DraftFavoriteRequest) -> TaskDraftEnvelopeResponse:
        row = await self._repo.set_task_draft_favorite(draft_id, expected_revision=req.revision, is_favorite=req.isFavorite)
        return _to_task_draft_envelope(row, include_values=True)

    async def _plan_scene_version_merges(
        self,
        base_doc: dict[str, Any],
        desired_doc: dict[str, Any],
        current_scenes: dict[str, StoredScene],
    ) -> list[tuple[str, dict[str, Any], str, str]]:
        """Validate sceneVersion records before writes and plan new publications.

        The backend models the current publication as the newest immutable row. Restoring an older
        draft creates a new publication in the frontend, so an explicit pointer to an older existing
        row is rejected instead of being silently ignored.
        """
        existing_by_scene: dict[str, list[StoredSceneVersion]] = {}
        existing_by_publication: dict[str, tuple[str, int]] = {}
        for scene_id in current_scenes:
            rows = await self._repo.list_versions(scene_id, limit=_WORKSPACE_VERSION_LIMIT, after_version=None)
            existing_by_scene[scene_id] = rows
            for row in rows:
                existing_by_publication[row.publication_id] = (scene_id, row.version)

        base_records = base_doc.get("sceneVersions") if isinstance(base_doc.get("sceneVersions"), dict) else {}
        desired_records = desired_doc.get("sceneVersions") if isinstance(desired_doc.get("sceneVersions"), dict) else {}
        seen_publications: dict[str, str] = {}
        plans: list[tuple[str, dict[str, Any], str, str]] = []

        for scene_id, record in desired_records.items():
            sid = str(scene_id)
            if not isinstance(record, dict) or base_records.get(scene_id) == record:
                continue
            raw_versions = record.get("versions")
            if raw_versions is None:
                raw_versions = []
            if not isinstance(raw_versions, list):
                raise ApiError(400, "INVALID_SCENE_VERSION", "sceneVersions.versions 必须为数组")
            if len(raw_versions) > _WORKSPACE_VERSION_LIMIT:
                raise ApiError(400, "INVALID_SCENE_VERSION", f"单个场景最多保留 {_WORKSPACE_VERSION_LIMIT} 个版本")
            if not raw_versions:
                if record.get("publishedVersionId") not in (None, ""):
                    raise ApiError(400, "INVALID_SCENE_VERSION", "没有版本记录时 publishedVersionId 必须为空")
                continue

            prepared = [_scene_version_entry(entry, sid) for entry in raw_versions]
            prepared.sort(key=lambda item: item[2])
            publication_id = record.get("publishedVersionId")
            if publication_id is None:
                raise ApiError(400, "INVALID_SCENE_VERSION", "存在版本记录时 publishedVersionId 不能为空")
            if not isinstance(publication_id, str) or not publication_id.strip():
                raise ApiError(400, "INVALID_SCENE_VERSION", "sceneVersions.publishedVersionId 必须为非空字符串")
            publication_id = publication_id.strip()
            published_ids = [item[1] for item in prepared]
            if len(set(published_ids)) != len(published_ids):
                raise ApiError(400, "INVALID_SCENE_VERSION", "同一场景的 publicationId 重复")
            if published_ids[-1] != publication_id:
                raise ApiError(400, "UNSUPPORTED_PUBLICATION_POINTER", "publishedVersionId 必须指向最新发布的版本；恢复草稿后请重新发布")

            for snapshot, version_id, published_at in prepared:
                owner = seen_publications.get(version_id)
                if owner is not None and owner != sid:
                    raise ApiError(409, "PUBLICATION_ID_CONFLICT", "publicationId 已被另一场景使用")
                seen_publications[version_id] = sid
                existing = existing_by_publication.get(version_id)
                if existing is not None:
                    owner_sid, owner_ver = existing
                    if owner_sid != sid:
                        raise ApiError(409, "PUBLICATION_ID_CONFLICT", "publicationId 已被其他场景使用")
                    latest = existing_by_scene.get(sid) or []
                    if version_id == publication_id and latest and latest[0].version != owner_ver:
                        raise ApiError(
                            400,
                            "UNSUPPORTED_PUBLICATION_POINTER",
                            "不能把已发布指针回退到旧版本；恢复草稿后请重新发布",
                        )
                    continue
                plans.append((sid, snapshot, version_id, published_at))
        return plans

    async def merge_workspace(self, base: dict[str, Any], workspace: dict[str, Any]) -> WorkspaceEnvelopeResponse:
        """Apply a 3-way workspace snapshot diff into normalized scene/preset/task_draft tables."""
        await self._mark_workspace_initialized()
        base_doc = base if isinstance(base, dict) else {}
        desired_doc = workspace if isinstance(workspace, dict) else {}

        base_scenes_list = [s for s in (base_doc.get("scenes") or []) if isinstance(s, dict) and isinstance(s.get("id"), str) and s["id"]]
        desired_scenes_list = [s for s in (desired_doc.get("scenes") or []) if isinstance(s, dict) and isinstance(s.get("id"), str) and s["id"]]
        base_workflows = base_doc.get("workflows") if isinstance(base_doc.get("workflows"), dict) else {}
        desired_workflows = desired_doc.get("workflows") if isinstance(desired_doc.get("workflows"), dict) else {}

        base_scenes_by_id = {str(s["id"]): (idx, s) for idx, s in enumerate(base_scenes_list)}
        desired_scene_ids = {str(s["id"]) for s in desired_scenes_list}
        current_scenes = {r.scene_id: r for r in await self._list_all_scenes()}
        version_plans = await self._plan_scene_version_merges(base_doc, desired_doc, current_scenes)
        scenes_reordered = (
            not base_doc
            or len(base_scenes_list) != len(desired_scenes_list)
            or [str(s["id"]) for s in base_scenes_list] != [str(s["id"]) for s in desired_scenes_list]
        )

        for sid, (_, _) in base_scenes_by_id.items():
            if sid not in desired_scene_ids and sid in current_scenes:
                await self._repo.delete_scene(sid, expected_revision=current_scenes[sid].revision)
                current_scenes.pop(sid, None)

        for idx, s_meta in enumerate(desired_scenes_list):
            sid = str(s_meta["id"]).strip()
            cur = current_scenes.get(sid)
            if isinstance(desired_workflows.get(sid), dict):
                wf: dict[str, Any] | None = desired_workflows[sid]
            elif cur is not None and isinstance(cur.draft.get("workflow"), dict):
                wf = deepcopy(cur.draft["workflow"])
            else:
                wf = None
            name = str(s_meta.get("title") or s_meta.get("shortTitle") or (wf.get("name") if isinstance(wf, dict) else None) or sid).strip() or sid
            draft_doc = _normalize_draft_doc(sid, s_meta, wf)
            base_entry = base_scenes_by_id.get(sid)
            target_sort = idx if (scenes_reordered or cur is None) else cur.sort_order
            was_modified = (
                not base_doc
                or base_entry is None
                or (scenes_reordered and base_entry[0] != idx)
                or base_entry[1] != s_meta
                or (sid in desired_workflows and base_workflows.get(sid) != desired_workflows.get(sid))
            )
            if not was_modified and cur is not None:
                continue
            if cur is None:
                created = await self._repo.create_scene(sid, name, target_sort, draft_doc)
                current_scenes[sid] = created
            elif cur.name != name or cur.sort_order != target_sort or canonical_sha256(cur.draft) != canonical_sha256(draft_doc):
                updated = await self._repo.update_scene(
                    sid,
                    expected_revision=cur.revision,
                    name=name,
                    sort_order=target_sort,
                    draft=draft_doc,
                )
                current_scenes[sid] = updated

        # Handle workflow-only diffs sent by diffWorkspaceForMerge (when scenes[] is empty/unchanged).
        for sid, wf in desired_workflows.items():
            if sid in desired_scene_ids or not isinstance(wf, dict):
                continue
            cur = current_scenes.get(sid)
            if cur is None:
                continue
            if base_doc and base_workflows.get(sid) == wf:
                continue
            sc_meta = deepcopy(cur.draft.get("scene")) if isinstance(cur.draft.get("scene"), dict) else {"id": sid, "title": cur.name}
            draft_doc = _normalize_draft_doc(sid, sc_meta, wf)
            if canonical_sha256(cur.draft) != canonical_sha256(draft_doc):
                updated = await self._repo.update_scene(
                    sid,
                    expected_revision=cur.revision,
                    name=cur.name,
                    sort_order=cur.sort_order,
                    draft=draft_doc,
                )
                current_scenes[sid] = updated

        base_presets = {str(p["id"]): p for p in (base_doc.get("optionPresets") or []) if isinstance(p, dict) and isinstance(p.get("id"), str) and p["id"]}
        desired_presets = {str(p["id"]): p for p in (desired_doc.get("optionPresets") or []) if isinstance(p, dict) and isinstance(p.get("id"), str) and p["id"]}
        current_presets = {p.preset_id: p for p in await self._repo.list_presets()}

        for pid in base_presets:
            if pid not in desired_presets and pid in current_presets:
                await self._repo.delete_preset(pid, expected_revision=current_presets[pid].revision)

        for pid, p_item in desired_presets.items():
            if base_doc and pid in base_presets and base_presets[pid] == p_item and pid in current_presets:
                continue
            pname = str(p_item.get("name") or pid).strip() or pid
            payload = {k: deepcopy(v) for k, v in p_item.items() if k not in {"id", "name", "revision", "contentHash", "updatedAt"}}
            if not payload:
                payload = deepcopy(p_item)
            cur_p = current_presets.get(pid)
            if cur_p is None:
                await self._repo.create_preset(pid, pname, payload)
            elif cur_p.name != pname or canonical_sha256(cur_p.payload) != canonical_sha256(payload):
                await self._repo.update_preset(pid, expected_revision=cur_p.revision, name=pname, payload=payload)

        # Persist scene versions from the submitted workspace record, including their snapshot
        # and original publication label/timestamp. Plans were validated before any writes.
        for sid, snapshot, publication_id, published_at in version_plans:
            cur = current_scenes.get(sid)
            if cur is None:
                continue
            await self._repo.publish_scene(
                sid,
                expected_revision=cur.revision,
                publication_id=publication_id,
                published_by=None,
                snapshot=snapshot,
                published_at=published_at,
            )
        base_drafts = {str(d["id"]): d for d in (base_doc.get("drafts") or []) if isinstance(d, dict) and isinstance(d.get("id"), str) and d["id"]}
        desired_drafts = {str(d["id"]): d for d in (desired_doc.get("drafts") or []) if isinstance(d, dict) and isinstance(d.get("id"), str) and d["id"]}
        current_drafts = {d.draft_id: d for d in await self._list_all_task_drafts()}

        for did, d_item in desired_drafts.items():
            if base_doc and did in base_drafts and base_drafts[did] == d_item and did in current_drafts:
                continue
            cur_d = current_drafts.get(did)
            raw_status = str(d_item.get("status") or "draft")
            payload = {
                "sceneId": str(d_item.get("sceneId") or ""),
                "title": str(d_item.get("title") or did).strip() or did,
                "summary": str(d_item.get("summary") or ""),
                "status": raw_status if raw_status in {"draft", "archived"} else "draft",
                "isFavorite": bool(d_item.get("isFavorite")),
                "inputValues": deepcopy(d_item.get("inputValues")) if isinstance(d_item.get("inputValues"), dict) else {},
            }
            if cur_d is None or cur_d.payload != payload:
                await self._repo.save_task_draft(did, expected_revision=cur_d.revision if cur_d else None, payload=payload)

        return await self.workspace_snapshot(auto_initialize=False)
