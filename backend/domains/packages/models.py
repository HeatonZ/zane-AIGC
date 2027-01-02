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
    status: Literal["ok", "error", "disabled"] = "ok"
    directory: str = ""
    entryPath: str = ""
    revision: int = 0
    executor: dict[str, str] | None = None
    executors: list[ExecutorEntryModel] = Field(default_factory=list)
    inputs: list[dict[str, Any]] = Field(default_factory=list)
    pricing: dict[str, Any] = Field(default_factory=dict)
    presentation: dict[str, Any] = Field(default_factory=dict)
    adminRuns: dict[str, Any] = Field(default_factory=dict)
    mcp: dict[str, Any] = Field(default_factory=dict)
    manifest: dict[str, Any] = Field(default_factory=dict)
    config: dict[str, Any] = Field(default_factory=dict)
    hasTaskHooks: bool = False
    loadedAt: str


class CodePackageMutationResponse(CodePackageSummary):
    package: CodePackageSummary | None = None


class CodePackageListResponse(BaseModel):
    packages: list[CodePackageSummary]
    codePackages: list[CodePackageSummary] = Field(default_factory=list)


class UpdatePackageConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    enabled: bool = True
    executor: dict[str, Any] | None = None
    executors: list[ExecutorEntryModel] | None = None
    inputs: list[dict[str, Any]] | None = None
    pricing: dict[str, Any] | None = None
    presentation: dict[str, Any] | None = None


class StartPackageRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    packageRunId: str = Field(default="", max_length=128)
    inputs: dict[str, Any] = Field(default_factory=dict)
    inputValues: dict[str, Any] | None = None
    versionId: str | None = None
    action: str | None = None
    maxReservedCreditsUnits: int = Field(default=0, ge=0, le=100_000_000)
    asyncMode: bool = False


class CancelPackageRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(default="user_cancelled", max_length=200)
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
    generationId: str | None = None
    cancelRequestedAt: str | None = None
    cancelReason: str | None = None
    packageRun: dict[str, Any] | None = None

class CodePackageRunListResponse(BaseModel):
    items: list[CodePackageRunResponse]
    nextCursor: str | None = None
    hasMore: bool = False


class AdminPackageRunBadge(BaseModel):
    label: str
    tone: Literal["neutral", "accent", "ok", "warn", "error"] = "neutral"


class AdminPackageRunField(BaseModel):
    label: str
    value: str


class AdminPackageRunSection(BaseModel):
    title: str
    kind: Literal["kv", "text", "json"] = "kv"
    items: list[AdminPackageRunField] = Field(default_factory=list)
    text: str | None = None
    data: Any = None


class AdminPackageRunView(BaseModel):
    title: str
    subtitle: str = ""
    badges: list[AdminPackageRunBadge] = Field(default_factory=list)
    summaryFields: list[AdminPackageRunField] = Field(default_factory=list)
    sections: list[AdminPackageRunSection] = Field(default_factory=list)


class AdminPackageChildRunSummary(BaseModel):
    runId: str
    sceneId: str
    status: str
    runTitle: str = ""
    workflowName: str = ""
    stepCount: int = 0
    outputCount: int = 0
    durationMs: int | None = None
    startedAt: str = ""
    error: str | None = None


class AdminPackageRunSummary(BaseModel):
    packageRunId: str
    packageId: str
    ownerUserId: str | None = None
    status: Literal["running", "completed", "failed"]
    billable: bool = False
    maxReservedCreditsUnits: int = 0
    settledCreditsUnits: int = 0
    createdAt: str
    updatedAt: str
    view: AdminPackageRunView


class AdminPackageRunListResponse(BaseModel):
    packageId: str
    packageTitle: str
    adminRuns: dict[str, Any] = Field(default_factory=dict)
    projectedByPackage: bool = False
    items: list[AdminPackageRunSummary]
    nextCursor: str | None = None
    hasMore: bool = False


class AdminPackageRunDetailResponse(AdminPackageRunSummary):
    packageTitle: str
    projectedByPackage: bool = False
    inputs: dict[str, Any] = Field(default_factory=dict)
    result: Any = None
    error: dict[str, Any] | None = None
    logs: list[dict[str, Any]] = Field(default_factory=list)
    childRuns: list[AdminPackageChildRunSummary] = Field(default_factory=list)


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
    # 失败可诊断：只下发「失败原因码 + 子运行 ID + 可读文案」，不含内部堆栈或组件名。
    # 以前这里没有字段，前端只能渲染「运行未成功（失败不扣费）」，用户无从定位。
    error: str | None = None
    errorCode: str | None = None
    errorRunId: str | None = None


class SelfPackageRunInputsResponse(BaseModel):
    packageId: str
    packageRunId: str
    versionId: str = ""
    runId: str = ""
    revision: str = "1"
    inputs: list[dict[str, Any]] = Field(default_factory=list)
    total: int = 0
    hasMore: bool = False
class SelfPackageRunOutputMedia(BaseModel):
    url: str
    kind: Literal["image", "video", "audio"]


class SelfPackageRunOutputItem(BaseModel):
    index: int
    media: list[SelfPackageRunOutputMedia] = Field(default_factory=list)


class SelfPackageRunOutputsResponse(BaseModel):
    packageId: str
    packageRunId: str
    items: list[SelfPackageRunOutputItem] = Field(default_factory=list)
