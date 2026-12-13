"""Pydantic v2 response contracts for the legacy-name MCP compatibility layer.

These shapes intentionally stay small: they cover the story25 submit-and-collect
loop and do not try to byte-match the retired Node/TS 1.7.31 contract. The compat
operations are registered in ``backend/domains/compat/routes.py``.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CompatEnvelope(BaseModel):
    """Common envelope so callers can distinguish success from a typed failure."""

    ok: bool = True
    nextAction: str = ""
    data: dict[str, Any] = Field(default_factory=dict)


class WorkbenchCompatResponse(BaseModel):
    name: str = "zane-workbench"
    contractVersion: str = "1.7.31"
    mode: str = "admin"
    detail: str = "summary"
    # Filled so strict clients that expect the full 1.7.31 shape can parse the
    # response. Values are minimal but structurally compatible.
    security: dict[str, Any] = Field(default_factory=dict)
    runtimeContext: dict[str, Any] = Field(default_factory=dict)
    endpoints: dict[str, Any] = Field(default_factory=dict)
    projectConfigured: bool = True
    projectDirectory: str = ""
    worker: dict[str, Any] = Field(default_factory=dict)
    features: list[dict[str, Any]] = Field(default_factory=list)
    operations: list[dict[str, Any]] = Field(default_factory=list)
    submissionPolicy: dict[str, Any] = Field(default_factory=dict)
    catalogueSummary: dict[str, Any] = Field(default_factory=dict)


class PrepareOwnSceneCompatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sceneId: str = Field(min_length=1, max_length=200)
    versionId: str = Field(min_length=1, max_length=200)
    inputValues: dict[str, Any] = Field(default_factory=dict)


class PrepareOwnSceneCompatResponse(BaseModel):
    valid: bool = True
    sceneId: str
    versionId: str
    version: int
    externalServicesChecked: bool = False
    nextAction: str = "confirm_then_submit_own_scene"


class SubmitOwnSceneCompatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sceneId: str = Field(min_length=1, max_length=200)
    versionId: str = Field(min_length=1, max_length=200)
    inputValues: dict[str, Any] = Field(default_factory=dict)
    runId: str = Field(min_length=1, max_length=36)
    runTitle: str | None = Field(default=None, max_length=120)
    maxReservedCreditsUnits: int = Field(default=0, ge=0, le=100_000_000)


class SubmitSceneCompatRequest(BaseModel):
    """Admin submit path: same shape as own, admin does not enforce the user run cap."""

    model_config = ConfigDict(extra="forbid")

    sceneId: str = Field(min_length=1, max_length=200)
    versionId: str = Field(min_length=1, max_length=200)
    inputValues: dict[str, Any] = Field(default_factory=dict)
    runId: str = Field(min_length=1, max_length=36)
    runTitle: str | None = Field(default=None, max_length=120)
    maxReservedCreditsUnits: int = Field(default=0, ge=0, le=100_000_000)


class SubmitOwnSceneCompatResponse(BaseModel):
    ok: bool = True
    runId: str
    status: str
    sceneId: str
    versionId: str
    version: int
    createdAt: str
    nextAction: str = "wait_run"


class WaitRunCompatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runId: str = Field(min_length=1, max_length=36)
    timeoutSeconds: int = Field(default=20, ge=0, le=30)


class WaitRunCompatResponse(BaseModel):
    runId: str
    status: str
    sceneId: str
    timedOut: bool = False
    stepCount: int = 0
    outputCount: int = 0
    error: str | None = None
    pendingReview: dict[str, Any] | None = None
    nextAction: str = "get_run_outputs"


class GetRunOutputsCompatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runId: str = Field(min_length=1, max_length=36)
    outputKey: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=20, ge=1, le=100)


class GetRunOutputsCompatResponse(BaseModel):
    runId: str
    status: str
    total: int = 0
    hasMore: bool = False
    outputs: list[dict[str, Any]] = Field(default_factory=list)
    nextAction: str = "inspect_outputs"


class GetStepResultCompatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runId: str = Field(min_length=1, max_length=36)
    stepId: str = Field(min_length=1, max_length=200)


class GetStepResultCompatResponse(BaseModel):
    runId: str
    runStatus: str
    stepId: str
    status: str = ""
    name: str = ""
    outputs: list[dict[str, Any]] = Field(default_factory=list)
    items: list[dict[str, Any]] = Field(default_factory=list)
    nextAction: str = "inspect_outputs"


class LandRunMediaCompatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runId: str = Field(min_length=1, max_length=36)
    outputKey: str = Field(min_length=1, max_length=128)
    stepId: str | None = Field(default=None, max_length=128)
    mediaIndex: int = Field(default=0, ge=0, le=143)
    target: str = Field(min_length=1, max_length=1024)
    onConflict: str = Field(default="skip", pattern="^(overwrite|skip|fail)$")


class LandRunMediaCompatResponse(BaseModel):
    schemaVersion: int = 1
    ok: bool = True
    status: str
    runId: str
    outputKey: str
    path: str
    mediaBytes: int
    sha256: str
    mediaKind: str
    nextAction: str = "verify_saved_file"
