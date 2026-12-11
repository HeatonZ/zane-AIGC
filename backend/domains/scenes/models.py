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
    draftId: str
    sceneId: str
    revision: int
    title: str
    inputValues: dict[str, Any] = Field(default_factory=dict)
    isFavorite: bool = False
    updatedAt: str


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
    draftId: str
    sceneId: str
    revision: int
    title: str
    summary: str = ""
    status: Literal["draft", "completed", "failed"] = "draft"
    isFavorite: bool = False
    inputValues: dict[str, Any] | None = None
    updatedAt: str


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

