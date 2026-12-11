"""Pydantic v2 contracts for code scene packages, runs, task hooks, KV views, and legacy archive."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ArchiveKind = Literal["package", "package_version", "package_run", "legacy_run"]
TaskHookName = Literal["start", "pause", "tick", "dispose"]


class ExecutorEntryModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    sceneId: str = Field(min_length=1, max_length=128)
    versionId: str = Field(min_length=1, max_length=128)


class CodePackageSummary(BaseModel):
    packageId: str
    title: str
    version: str
    summary: str = ""
    description: str = ""
    enabled: bool = True
    revision: int = 0
    executors: list[ExecutorEntryModel] = Field(default_factory=list)
    inputs: list[dict[str, Any]] = Field(default_factory=list)
    pricing: dict[str, Any] = Field(default_factory=dict)
    presentation: dict[str, Any] = Field(default_factory=dict)
    hasTaskHooks: bool = False
    loadedAt: str


class CodePackageListResponse(BaseModel):
    packages: list[CodePackageSummary]


class UpdatePackageConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    enabled: bool = True
    executors: list[ExecutorEntryModel] | None = None
    pricing: dict[str, Any] | None = None
    presentation: dict[str, Any] | None = None


class StartPackageRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    packageRunId: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    inputs: dict[str, Any] = Field(default_factory=dict)
    maxReservedCreditsUnits: int = Field(default=0, ge=0, le=100_000_000)


class CodePackageRunResponse(BaseModel):
    packageRunId: str
    packageId: str
    ownerUserId: str | None = None
    status: Literal["running", "completed", "failed"]
    billable: bool = False
    maxReservedCreditsUnits: int
    settledCreditsUnits: int
    revision: int
    snapshot: dict[str, Any] = Field(default_factory=dict)
    createdAt: str
    updatedAt: str


class CodePackageRunListResponse(BaseModel):
    items: list[CodePackageRunResponse]
    nextCursor: str | None = None
    hasMore: bool = False


class RunTaskHookRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    inputs: dict[str, Any] = Field(default_factory=dict)
    runId: str = Field(default="", max_length=128)


class RunTaskHookResponse(BaseModel):
    packageId: str
    hook: TaskHookName
    skipped: bool = False
    reason: str | None = None
    result: dict[str, Any] | None = None


class PackageKvReadResponse(BaseModel):
    packageId: str
    key: str
    revision: int
    value: Any = None
    updatedAt: str


class SceneReviewAccessResponse(BaseModel):
    allowed: bool = True
    userId: str
    role: Literal["admin", "user"]
    nextAction: str = "open_scene_review_workbench"


class LegacyArchiveItem(BaseModel):
    kind: ArchiveKind
    archiveId: str
    ownerUserId: str | None = None
    createdAt: str
    snapshot: dict[str, Any] = Field(default_factory=dict)


class LegacyArchiveListResponse(BaseModel):
    items: list[LegacyArchiveItem]
    nextCursor: str | None = None
    hasMore: bool = False


class RetiredConfigPackageRequest(BaseModel):
    model_config = ConfigDict(extra="allow")


class RetiredConfigPackageResponse(BaseModel):
    ok: bool = False


class SelfPackageDetailResponse(BaseModel):
    packageId: str
    versionId: str
    version: str
    title: str
    summary: str = ""
    description: str = ""
    source: Literal["code", "config"] = "code"
    itemCount: int = 0
    fields: list[dict[str, Any]] = Field(default_factory=list)
    inputDefaults: dict[str, Any] = Field(default_factory=dict)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    presentation: dict[str, Any] = Field(default_factory=dict)


class SelfPackageStateResponse(BaseModel):
    key: str
    value: Any = None
    revision: int = 0


class SelfPackagePrepareRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    versionId: str | None = None
    inputValues: dict[str, Any] = Field(default_factory=dict)


class SelfPackagePrepareResponse(BaseModel):
    costPlan: dict[str, float]
    billable: bool = False


class SelfPackageRunSummaryItem(BaseModel):
    packageRunId: str
    packageId: str
    title: str
    status: str
    stage: str
    createdAt: str


class SelfPackageRunListCompatResponse(BaseModel):
    items: list[SelfPackageRunSummaryItem]
    nextCursor: str | None = None
    hasMore: bool = False


class SelfPackageRunDetailResponse(CodePackageRunResponse):
    title: str = ""
    stage: str = "running"
    credit: dict[str, Any] | None = None
