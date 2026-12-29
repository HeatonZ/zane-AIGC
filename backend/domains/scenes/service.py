"""Scene draft, immutable publication, diff, option preset, and draft services."""
from __future__ import annotations

from copy import deepcopy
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
from .service_helpers import (
    _diff_section_from_path,
    _diff_values,
    _encode_diff_value,
    _normalize_draft_doc,
    _scene_version_entry,
    _to_preset_response,
    _to_task_draft,
    _to_task_draft_envelope,
    _to_user_draft,
    _to_user_draft_envelope,
    _to_version_detail,
    _to_version_summary,
    validate_and_normalize_workflow,
)
from .service_workspace import _WORKSPACE_VERSION_LIMIT, _SceneWorkspaceMixin


class SceneService(_SceneWorkspaceMixin):
    """Business service enforcing optimistic concurrency, immutable publication, and user draft isolation."""

    def __init__(self, repo: SceneRepository, *, settings_repo: Any | None = None) -> None:
        self._repo = repo
        self._settings = settings_repo
        self._workspace_initialized = False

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
