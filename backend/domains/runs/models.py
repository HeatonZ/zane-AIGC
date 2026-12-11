"""Pydantic v2 contracts for runs, reviews, partial reruns, events, and wake subscriptions."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

RunStatusLiteral = Literal["queued", "running", "cancelling", "waiting", "completed", "failed", "cancelled", "stale"]


class RunDetailResponse(BaseModel):
    runId: str
    projectKey: str
    sceneId: str
    sceneVersion: int | None = None
    ownerUserId: str | None = None
    packageRunId: str | None = None
    resumedFromRunId: str | None = None
    rerunFromRunId: str | None = None
    status: RunStatusLiteral
    reviewId: str | None = None
    stepCount: int
    outputCount: int
    maxReservedCreditsUnits: int
    settledCreditsUnits: int
    revision: int
    submission: dict[str, Any] = Field(default_factory=dict)
    snapshot: dict[str, Any] = Field(default_factory=dict)
    createdAt: str
    updatedAt: str
    # Additive frontend WorkflowRunRecord / WorkflowRunHistoryItem parity fields
    workflowName: str = ""
    runTitle: str | None = None
    startedAt: str = ""
    finishedAt: str | None = None
    durationMs: int | None = None
    error: str | None = None
    steps: list[dict[str, Any]] = Field(default_factory=list)
    outputs: list[dict[str, Any]] = Field(default_factory=list)
    inputValues: dict[str, Any] = Field(default_factory=dict)
    workflow: dict[str, Any] | None = None
    artifacts: dict[str, Any] = Field(default_factory=dict)
    submitter: dict[str, Any] | None = None
    pendingReview: dict[str, Any] | None = None
    reviewHistory: list[dict[str, Any]] = Field(default_factory=list)
    feedbackHistory: list[dict[str, Any]] = Field(default_factory=list)
    items: list[dict[str, Any]] | None = None


class RunListResponse(BaseModel):
    items: list[RunDetailResponse]
    runs: list[RunDetailResponse] = Field(default_factory=list)
    projectDirectory: str = ""
    nextCursor: str | None = None
    hasMore: bool = False


class SubmitRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    runId: str = Field(default="", max_length=36)
    projectKey: str = Field(default="default", min_length=1, max_length=128)
    sceneId: str = Field(default="", max_length=128)
    sceneVersion: int | None = Field(default=None, ge=1)
    runTitle: str | None = Field(default=None, max_length=200)
    resumeFromRunId: str | None = Field(default=None, max_length=36)
    workflow: dict[str, Any] = Field(default_factory=dict)
    inputValues: dict[str, Any] = Field(default_factory=dict)
    maxReservedCreditsUnits: int = Field(default=0, ge=0, le=100_000_000)


class CancelRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(default="cancelled_by_user", min_length=1, max_length=200)


class ReviewDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reviewId: str = Field(min_length=1, max_length=128)
    decision: Literal["approve", "reject"] | None = None
    action: Literal["approve", "redo"] | None = None
    note: str = Field(default="", max_length=1000)
    overrides: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, Any] | None = None
    stepChanges: dict[str, Any] | None = None


class RerunPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    targetStepIds: list[str] = Field(default_factory=list)
    replacedOutputs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    changedInputKeys: list[str] = Field(default_factory=list)
    changes: dict[str, Any] | None = None


class ExecuteRerunRequest(RerunPlanRequest):
    runId: str = Field(default="", max_length=36)
    runTitle: str | None = Field(default=None, max_length=200)
    inputValues: dict[str, Any] | None = None
    maxReservedCreditsUnits: int = Field(default=0, ge=0, le=100_000_000)


class RerunDecisionItem(BaseModel):
    stepId: str
    action: Literal["reuse", "run", "replace"]
    reason: str
    billable: bool


class RerunPlanResponse(BaseModel):
    sourceRunId: str
    decisions: list[RerunDecisionItem]
    reusedStepIds: list[str]
    rerunStepIds: list[str]
    estimatedBillableStepCount: int
    steps: list[dict[str, Any]] = Field(default_factory=list)
    changedInputKeys: list[str] = Field(default_factory=list)


class RunEventItem(BaseModel):
    sequence: int
    eventType: str
    payload: dict[str, Any] = Field(default_factory=dict)
    createdAt: str


class RunEventListResponse(BaseModel):
    runId: str
    events: list[RunEventItem]


class CreateSubscriptionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subscriptionId: str = Field(min_length=1, max_length=128)
    projectKey: str = Field(default="default", min_length=1, max_length=128)
    runKind: str = Field(default="scene", min_length=1, max_length=64)
    runId: str = Field(min_length=1, max_length=128)
    statuses: list[RunStatusLiteral] = Field(min_length=1)
    context: dict[str, Any] = Field(default_factory=dict)


class RunSubscriptionResponse(BaseModel):
    subscriptionId: str
    ownerUserId: str
    projectKey: str
    runKind: str
    runId: str
    statuses: list[str]
    context: dict[str, Any] = Field(default_factory=dict)
    revision: int
    status: Literal["active", "delivered", "cancelled"]
    createdAt: str
    updatedAt: str


class CreateSubscriptionEnvelope(BaseModel):
    created: bool
    subscription: RunSubscriptionResponse


class SubscriptionListResponse(BaseModel):
    items: list[RunSubscriptionResponse]
