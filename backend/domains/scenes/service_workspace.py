"""Workspace snapshot, initialization, and merge mixin for SceneService."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from backend.core.errors import ApiError
from backend.core.security import Principal, canonical_sha256

from .models import (
    WorkspaceEnvelopeResponse,
    WorkspaceStatusResponse,
)
from .repo import (
    SceneRepository,
    StoredScene,
    StoredSceneVersion,
    StoredTaskDraft,
    normalize_scene_version_timestamp,
)
from .service_helpers import (
    _normalize_draft_doc,
    _scene_version_entry,
)

_WORKSPACE_VERSION_LIMIT = 10


class _SceneWorkspaceMixin:
    _repo: SceneRepository
    _settings: Any | None
    _workspace_initialized: bool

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
