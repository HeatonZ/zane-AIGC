"""Pure workflow validation, response projection, and diff helpers for SceneService."""
from __future__ import annotations

from copy import deepcopy
import json
from typing import Any, Literal

from backend.core.errors import ApiError
from backend.core.security import canonical_sha256

from .models import (
    DiffChange,
    OptionPresetResponse,
    SceneDraftDiffValue,
    SceneVersionDetailResponse,
    SceneVersionSummary,
    TaskDraftEnvelopeResponse,
    TaskDraftItem,
    UserDraftEnvelopeResponse,
    UserDraftItem,
)
from .repo import (
    StoredOptionPreset,
    StoredSceneVersion,
    StoredTaskDraft,
    StoredUserDraft,
    normalize_scene_version_timestamp,
)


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
