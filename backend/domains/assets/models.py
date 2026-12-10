"""Pydantic v2 contracts for normalized media assets and clip selections."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

AssetKind = Literal["image", "video", "audio", "other"]


class AssetVersionInfo(BaseModel):
    version: int
    filename: str
    mimeType: str
    sizeBytes: int
    sha256: str
    previewUrl: str
    createdAt: str


class AssetSummary(BaseModel):
    assetId: str
    project: str
    ownerUserId: str | None = None
    name: str
    kind: AssetKind
    archived: bool = False
    currentVersion: int
    revision: int
    tags: list[str] = Field(default_factory=list)
    previewUrl: str
    createdAt: str
    updatedAt: str


class AssetDetailResponse(AssetSummary):
    description: str = ""
    versions: list[AssetVersionInfo]
    metadata: dict[str, Any] = Field(default_factory=dict)


class AssetListResponse(BaseModel):
    items: list[AssetSummary]
    nextCursor: str | None = None
    hasMore: bool = False


class AssetProjectGroup(BaseModel):
    project: str
    assetCount: int
    latestUpdatedAt: str


class AssetProjectsResponse(BaseModel):
    projects: list[AssetProjectGroup]


class AssetUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=160)
    archived: bool | None = None
    tags: list[str] | None = None
    description: str | None = Field(default=None, max_length=2000)


class MediaReadStubResponse(BaseModel):
    """Schema marker for binary/range media download operations."""

    ok: bool = True


class ClipShotEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int = Field(ge=1, le=360)
    selectionShotId: str = Field(min_length=1, max_length=128)
    assetId: str | None = Field(default=None, max_length=128)
    assetVersion: int | None = Field(default=None, ge=1)
    notes: str = Field(default="", max_length=500)


class ClipSelectionResponse(BaseModel):
    selectionId: str
    ownerUserId: str | None = None
    revision: int
    title: str = ""
    runId: str | None = None
    shots: list[ClipShotEntry] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    updatedAt: str


class ClipSelectionListResponse(BaseModel):
    items: list[ClipSelectionResponse]
    nextCursor: str | None = None
    hasMore: bool = False


class SaveClipSelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selectionId: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    revision: int | None = Field(default=None, ge=0)
    title: str = Field(default="", max_length=200)
    runId: str | None = Field(default=None, max_length=128)
    shots: list[ClipShotEntry] = Field(default_factory=list, max_length=360)
    metadata: dict[str, Any] = Field(default_factory=dict)


class DeleteClipSelectionResponse(BaseModel):
    selectionId: str
    deleted: bool = True
