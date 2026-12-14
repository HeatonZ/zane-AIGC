"""Pydantic v2 contracts for normalized media assets and clip selections."""
from __future__ import annotations

import base64
import binascii
import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

AssetKind = Literal["image", "video", "audio", "other"]
MAX_INLINE_ASSET_BYTES = 8 * 1024 * 1024
_MAX_BASE64_CHARS = 4 * ((MAX_INLINE_ASSET_BYTES + 2) // 3)
_AssetId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")]


class AssetMcpUpload(BaseModel):
    """Inline content only. The HTTP operation still consumes an unmodified binary body."""

    model_config = ConfigDict(extra="forbid", strict=True)
    createId: _AssetId | None = Field(None, description="新建：预先保存的唯一 ID，不传 assetId 和 revision")
    assetId: _AssetId | None = Field(None, description="续版：已有本人素材 ID，须同时传当前 revision")
    revision: int | None = Field(None, ge=1)
    fileName: str = Field(min_length=1, max_length=120, description="仅文件名及扩展名，不接受路径、URL")
    contentBase64: bytes = Field(
        repr=False, description="非空文件标准 Base64（解码最多 8 MiB），不带 data: 前缀",
        json_schema_extra={"format": "byte", "contentEncoding": "base64", "maxLength": _MAX_BASE64_CHARS},
    )
    kind: AssetKind | None = None
    project: str | None = Field(None, min_length=1, max_length=128)
    name: str | None = Field(None, min_length=1, max_length=160)
    category: str | None = Field(None, max_length=64)
    group: str | None = Field(None, max_length=128)
    description: str | None = Field(None, max_length=2000)
    tags: list[Annotated[str, Field(min_length=1, max_length=128)]] | None = Field(None, max_length=64)

    @field_validator("contentBase64", mode="before")
    @classmethod
    def decode_file(cls, value: Any) -> bytes:
        if not isinstance(value, str) or not 0 < len(value) <= _MAX_BASE64_CHARS:
            raise ValueError("invalid encoded size")
        try:
            raw = base64.b64decode(value, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("invalid base64") from None
        if not 0 < len(raw) <= MAX_INLINE_ASSET_BYTES or base64.b64encode(raw).decode("ascii") != value:
            raise ValueError("invalid inline content")
        return raw

    @model_validator(mode="after")
    def validate_target(self) -> "AssetMcpUpload":
        creating = self.createId is not None
        if creating == (self.assetId is not None) or creating == (self.revision is not None):
            raise ValueError("provide createId or assetId + revision")
        target = self.createId or self.assetId
        assert target is not None
        if target.endswith(".") or re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", target.split(".")[0], re.I):
            raise ValueError("invalid material ID")
        fields = (self.name, self.project, self.category, self.group, self.description, *(self.tags or []))
        if any(value and "\0" in value for value in fields):
            raise ValueError("invalid metadata")
        if not self.fileName.strip(" .") or any(ch in '/\\:%*?"<>|' or ord(ch) < 32 for ch in self.fileName):
            raise ValueError("expected a plain file name")
        return self


class AssetVersionInfo(BaseModel):
    version: int
    filename: str
    mimeType: str
    sizeBytes: int
    bytes: int = 0
    originalName: str = ""
    sha256: str
    previewUrl: str
    createdAt: str
    parametersOmitted: bool = True
    reference: dict[str, Any] = Field(default_factory=dict)
    source: dict[str, Any] | None = None


class AssetSummary(BaseModel):
    id: str = ""
    assetId: str
    project: str
    ownerUserId: str | None = None
    name: str
    kind: AssetKind
    category: str = "material"
    group: str = ""
    description: str = ""
    archived: bool = False
    archivedAt: str | None = None
    currentVersion: int
    versionCount: int = 1
    versionsOmitted: Literal[True] = True
    revision: int
    tags: list[str] = Field(default_factory=list)
    previewUrl: str
    createdAt: str
    updatedAt: str


class AssetDetailResponse(AssetSummary):
    versions: list[AssetVersionInfo]
    metadata: dict[str, Any] = Field(default_factory=dict)
    asset: AssetSummary | None = None
    reference: dict[str, Any] = Field(default_factory=dict)
    nextAction: str = "save_reference_or_list_asset_versions"


class AssetListResponse(BaseModel):
    schemaVersion: Literal[1] = 1
    catalogRevision: str = "0"
    items: list[AssetSummary]
    assets: list[AssetSummary] = Field(default_factory=list)
    total: int = 0
    nextCursor: str | None = None
    hasMore: bool = False
    nextAction: str = "get_asset"


class AssetVersionPageResponse(BaseModel):
    schemaVersion: Literal[1] = 1
    assetId: str
    revision: int
    versions: list[AssetVersionInfo]
    total: int
    hasMore: bool = False
    nextCursor: str | None = None
    nextAction: str = "get_asset_version"


class AssetVersionEnvelopeResponse(BaseModel):
    assetId: str
    revision: int
    version: AssetVersionInfo
    parameters: dict[str, Any] | None = None
    nextAction: str = "save_reference_or_read_parameters"


class AssetProjectGroup(BaseModel):
    project: str
    assetCount: int
    count: int = 0
    latestUpdatedAt: str


class AssetProjectsResponse(BaseModel):
    projects: list[AssetProjectGroup]


class AssetUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=160)
    archived: bool | None = None
    archivedAt: str | None = None
    tags: list[str] | None = None
    description: str | None = Field(default=None, max_length=2000)
    category: str | None = Field(default=None, max_length=64)
    group: str | None = Field(default=None, max_length=128)
    project: str | None = Field(default=None, min_length=1, max_length=128)


class MediaReadStubResponse(BaseModel):
    """Schema marker for binary/range media download operations."""

    ok: bool = True


class ClipShotEntry(BaseModel):
    model_config = ConfigDict(extra="allow")
    index: int = Field(ge=0, le=360)
    selectionShotId: str | None = Field(default=None, max_length=128)
    shotId: str | None = Field(default=None, max_length=128)
    assetId: str | None = Field(default=None, max_length=128)
    assetVersion: int | None = Field(default=None, ge=1)
    notes: str = Field(default="", max_length=500)
    value: Any = None
    choice: dict[str, Any] | None = None


class ClipSelectionResponse(BaseModel):
    id: str = ""
    selectionId: str
    ownerUserId: str | None = None
    revision: int
    title: str = ""
    name: str = ""
    runId: str | None = None
    sourceRunId: str = ""
    sceneId: str = ""
    generationStepId: str = ""
    outputKey: str = ""
    shots: list[ClipShotEntry] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    createdAt: str = ""
    updatedAt: str
    lastRunId: str | None = None
    selection: dict[str, Any] | None = None


class ClipSelectionListResponse(BaseModel):
    items: list[ClipSelectionResponse]
    selections: list[ClipSelectionResponse] = Field(default_factory=list)
    nextCursor: str | None = None
    hasMore: bool = False


class ClipSelectionCandidatesResponse(BaseModel):
    shots: list[dict[str, Any]] = Field(default_factory=list)


class PatchClipSelectionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    revision: int = Field(ge=0)
    shotId: str | None = None
    source: dict[str, Any] | None = None
    shotOrder: list[str] | None = None
    name: str | None = Field(default=None, max_length=200)


class SaveClipSelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selectionId: str = Field(default="", max_length=128)
    revision: int | None = Field(default=None, ge=0)
    title: str = Field(default="", max_length=200)
    name: str | None = Field(default=None, max_length=200)
    runId: str | None = Field(default=None, max_length=128)
    sourceRunId: str | None = Field(default=None, max_length=128)
    stepId: str | None = Field(default=None, max_length=128)
    outputKey: str | None = Field(default=None, max_length=128)
    shots: list[ClipShotEntry] = Field(default_factory=list, max_length=360)
    metadata: dict[str, Any] = Field(default_factory=dict)


class DeleteClipSelectionResponse(BaseModel):
    selectionId: str
    deleted: bool = True
