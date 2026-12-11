"""Pydantic v2 contracts for scenes, published versions, option presets, user drafts, and task drafts."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class SceneSummary(BaseModel):
    sceneId: str
    name: str
    sortOrder: int
    revision: int
    contentHash: str
    publishedVersion: int | None = None
    updatedAt: str


class SceneVersionSummary(BaseModel):
    sceneId: str
    version: int
    publicationId: str
    contentHash: str
    publishedBy: str | None = None
    publishedAt: str


class SceneVersionDetailResponse(SceneVersionSummary):
    snapshot: dict[str, Any]


class SceneVersionListResponse(BaseModel):
    items: list[SceneVersionSummary]
    nextCursor: str | None = None
    hasMore: bool = False


class SceneDetailResponse(SceneSummary):
    draft: dict[str, Any]
    referencedPresetIds: list[str]
    missingPresetIds: list[str]
    draftMatchesPublished: bool
    versions: list[SceneVersionSummary]


class SceneListResponse(BaseModel):
    items: list[SceneSummary]
    nextCursor: str | None = None
    hasMore: bool = False


class CreateSceneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sceneId: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    name: str = Field(min_length=1, max_length=200)
    sortOrder: int = Field(default=0, ge=-100000, le=100000)
    scene: dict[str, Any] = Field(default_factory=dict)
    workflow: dict[str, Any] | None = None


class UpdateSceneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    sortOrder: int | None = Field(default=None, ge=-100000, le=100000)
    scene: dict[str, Any] | None = None
    workflow: dict[str, Any] | None = None


class DeleteSceneResponse(BaseModel):
    sceneId: str
    deleted: bool = True


class PublishSceneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    publicationId: str = Field(min_length=1, max_length=128)


class PublishSceneResponse(BaseModel):
    created: bool
    version: SceneVersionDetailResponse


class DiffChange(BaseModel):
    path: str
    kind: Literal["added", "removed", "changed"]
    before: Any = None
    after: Any = None


class SceneDiffResponse(BaseModel):
    sceneId: str
    draftRevision: int
    draftContentHash: str
    targetVersion: int
    targetContentHash: str
    equal: bool
    changes: list[DiffChange]


class SceneDraftDiffValue(BaseModel):
    present: bool
    format: Literal["text", "json"] = "json"
    text: str
    totalChars: int
    offset: int
    nextOffset: int | None = None
    complete: bool


class SceneDraftDiffChange(BaseModel):
    changeId: str
    path: str
    section: Literal["scene", "workflow", "inputs", "steps", "outputs", "optionPresets"]
    objectId: str | None = None
    objectLabel: str
    label: str
    kind: Literal["added", "removed", "changed", "reordered"]
    before: SceneDraftDiffValue
    after: SceneDraftDiffValue


class SceneDraftDiffPageResponse(BaseModel):
    sceneId: str
    revision: str
    draftRevision: str
    contentHash: str
    baseline: dict[str, str] | None = None
    comparisonBasis: Literal["publication-ready"] = "publication-ready"
    preparationWarnings: list[dict[str, str]] = Field(default_factory=list)
    hasChanges: bool
    summary: dict[Literal["added", "removed", "changed", "reordered"], int]
    total: int
    valueBudgetChars: Literal[65536] = 65536
    changes: list[SceneDraftDiffChange]
    hasMore: bool = False
    nextCursor: str | None = None
    nextAction: Literal["read_more_changes", "validate_scene_draft", "get_scene"] = "validate_scene_draft"


class SceneDraftDiffValuePageResponse(BaseModel):
    sceneId: str
    revision: str
    changeId: str
    side: Literal["before", "after"]
    value: SceneDraftDiffValue
    nextAction: Literal["read_more_value", "get_scene_draft_diff"] = "get_scene_draft_diff"


class OptionPresetResponse(BaseModel):
    presetId: str
    name: str
    revision: int
    contentHash: str
    payload: dict[str, Any]
    updatedAt: str


class OptionPresetListResponse(BaseModel):
    items: list[OptionPresetResponse]


class CreateOptionPresetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    presetId: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    name: str = Field(min_length=1, max_length=200)
    payload: dict[str, Any] = Field(default_factory=dict)


class UpdateOptionPresetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    payload: dict[str, Any] | None = None


class DeleteOptionPresetResponse(BaseModel):
    presetId: str
    deleted: bool = True
    preservedPublishedSnapshots: bool = True


class UserDraftItem(BaseModel):
    id: str = ""
    draftId: str
    userId: str = ""
    sceneId: str
    versionId: str = "1"
    revision: int
    title: str
    inputValues: dict[str, Any] = Field(default_factory=dict)
    isFavorite: bool = False
    updatedAt: str


class UserDraftEnvelopeResponse(UserDraftItem):
    draft: dict[str, Any] | None = None


class UserDraftListResponse(BaseModel):
    items: list[UserDraftItem]
    nextCursor: str | None = None
    hasMore: bool = False


class SaveUserDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draftId: str = Field(min_length=1, max_length=128)
    sceneId: str = Field(min_length=1, max_length=128)
    revision: int | None = Field(default=None, ge=0)
    title: str = Field(default="", max_length=200)
    inputValues: dict[str, Any] = Field(default_factory=dict)
    isFavorite: bool = False


class DraftFavoriteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    isFavorite: bool


class DeleteDraftResponse(BaseModel):
    draftId: str
    deleted: bool = True


class TaskDraftItem(BaseModel):
    id: str = ""
    draftId: str
    sceneId: str
    revision: int
    title: str
    summary: str = ""
    status: Literal["draft", "completed", "failed"] = "draft"
    isFavorite: bool = False
    inputValues: dict[str, Any] | None = None
    createdAt: str = ""
    updatedAt: str
    summaryOmitted: bool = False
    inputValuesOmitted: bool = False
    runResultOmitted: bool = True


class TaskDraftEnvelopeResponse(TaskDraftItem):
    draft: dict[str, Any] | None = None
    nextAction: Literal["get_task_draft"] = "get_task_draft"


class TaskDraftListResponse(BaseModel):
    items: list[TaskDraftItem]
    nextCursor: str | None = None
    hasMore: bool = False


class SaveTaskDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draftId: str = Field(min_length=1, max_length=128)
    sceneId: str = Field(min_length=1, max_length=128)
    revision: int | None = Field(default=None, ge=0)
    title: str = Field(default="", max_length=200)
    summary: str = Field(default="", max_length=2000)
    status: Literal["draft", "completed", "failed"] = "draft"
    isFavorite: bool = False
    inputValues: dict[str, Any] = Field(default_factory=dict)


class AvailableSceneSummary(BaseModel):
    sceneId: str
    name: str
    title: str
    summary: str
    version: int
    publicationId: str
    contentHash: str
    publishedAt: str


class AvailableSceneListResponse(BaseModel):
    items: list[AvailableSceneSummary]
    nextCursor: str | None = None
    hasMore: bool = False


class AvailableSceneDetailResponse(AvailableSceneSummary):
    workflow: dict[str, Any]
    optionPresets: list[dict[str, Any]]


class WorkspaceStatusResponse(BaseModel):
    authority: Literal["postgresql"] = "postgresql"
    initialized: bool
    workspaceRevision: int | None = None
    catalogView: Literal["draft"] = "draft"
    executionView: Literal["published"] = "published"


class WorkspaceEnvelopeResponse(BaseModel):
    workspace: dict[str, Any] | None = None


class WorkspaceMergeRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    base: dict[str, Any] = Field(default_factory=dict)
    workspace: dict[str, Any] = Field(default_factory=dict)

