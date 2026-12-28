"""Legacy-name MCP compatibility operations for the story25 submit-and-collect loop.

The retired Node/TS server (contract 1.7.31) exposed submit_scene / wait_run /
prepare_own_scene / ... . The current Python backend keeps only submit_run and
submit_own_run. This module re-registers the old names as thin adapters onto the
existing SceneService / RunService / SystemSettingsService so an aigc client that
still speaks the old tool names can submit a published scene and collect results.

Scope is deliberately the working loop, not a byte-for-byte reimplementation of
the deleted Node layer: no field-level input validation, no scene pricing engine,
no cursor+revision paging. Those gaps are documented in the module's report.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
from pathlib import Path
from typing import Any

from backend.contracts.registry import OperationRegistry, OperationResult
from backend.core.errors import ApiError
from backend.core.logging import log
from backend.core.security import RequestContext, resolve_contained_path

from ..runs.models import SubmitRunRequest
from ..runs.service import RunService
from ..scenes.service import SceneService
from .models import (
    GetRunOutputsCompatRequest,
    GetRunOutputsCompatResponse,
    GetStepResultCompatRequest,
    GetStepResultCompatResponse,
    LandRunMediaCompatRequest,
    LandRunMediaCompatResponse,
    PrepareOwnSceneCompatRequest,
    PrepareOwnSceneCompatResponse,
    SubmitOwnSceneCompatRequest,
    SubmitOwnSceneCompatResponse,
    SubmitSceneCompatRequest,
    WaitRunCompatRequest,
    WaitRunCompatResponse,
    WorkbenchCompatResponse,
)

_ACTIVE_RUN_STATUSES = frozenset({"queued", "running", "cancelling"})
_DISABLED_ENV_VALUES = frozenset({"0", "false", "no", "off"})


def is_story25_compat_enabled() -> bool:
    """Return whether the legacy story25 compat layer should be registered.

    Defaults to enabled (True) so existing OpenAPI/MCP contracts and hot-update
    gates remain unchanged while production traffic is observed. Set
    ``ZANE_ENABLE_STORY25_COMPAT=0`` (or ``false``/``no``/``off``) to disable.
    """
    raw = os.environ.get("ZANE_ENABLE_STORY25_COMPAT")
    if raw is None or not raw.strip():
        return True
    return raw.strip().lower() not in _DISABLED_ENV_VALUES


def _record_compat_hit(op_id: str, mcp_tool: str, path: str, ctx: RequestContext) -> None:
    """Emit a structured warning log whenever a legacy story25 compat route is hit."""
    principal = getattr(ctx, "principal", None)
    log(
        "warn",
        "compat.story25.hit",
        opId=op_id,
        mcpTool=mcp_tool,
        path=path,
        method=getattr(ctx, "method", None),
        actorId=getattr(principal, "user_id", None) if principal is not None else None,
        authSource=getattr(ctx, "auth_source", None),
    )


def _is_uuid4(value: str) -> bool:
    import uuid

    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError):
        return False
    return parsed.version == 4 and str(parsed) == value.lower()


async def _resolve_version(scene_service: SceneService, scene_id: str, version_id: str) -> int:
    """Resolve a legacy publicationId string to the integer version used by Python."""
    listing = await scene_service.list_versions(scene_id, limit=100)
    for item in listing.items:
        if item.publicationId == version_id:
            return item.version
    # Fall back: some older drafts store the numeric version as publicationId.
    try:
        candidate = int(version_id)
    except ValueError:
        pass
    else:
        for item in listing.items:
            if item.version == candidate:
                return item.version
    raise ApiError(404, "SCENE_VERSION_NOT_FOUND", "没有找到与 versionId 对应的场景版本")


async def _load_workflow(
    scene_service: SceneService, scene_id: str, version: int
) -> dict[str, Any]:
    """Load the frozen workflow snapshot for a published scene version."""
    detail = await scene_service.get_version(scene_id, version)
    snapshot = detail.snapshot or {}
    workflow = snapshot.get("workflow")
    if not isinstance(workflow, dict) or not workflow:
        raise ApiError(409, "INVALID_SCENE_VERSION", "该场景版本的快照缺少 workflow")
    return workflow


def register_compat_routes(
    registry: OperationRegistry,
    scene_service: SceneService,
    run_service: RunService,
    system_settings_service: Any | None = None,
    *,
    release_id: str,
) -> None:
    """Register legacy-name MCP tools onto the shared OperationRegistry."""

    @registry.operation(
        op_id="compat_get_workbench",
        method="GET",
        path="/api/v1/compat/workbench",
        access="admin",
        mcp_tool="get_workbench",
        summary="读取工作台入口（兼容旧 MCP 契约；提交前确认 contractVersion 与 worker.ready）",
        response_model=WorkbenchCompatResponse,
        tags=("compat",),
    )
    async def get_workbench(ctx: RequestContext) -> WorkbenchCompatResponse:
        _record_compat_hit("compat_get_workbench", "get_workbench", "/api/v1/compat/workbench", ctx)
        return WorkbenchCompatResponse(
            contractVersion="1.7.31",
            # The compat layer is only registered when both services are live and
            # the app has finished assembling, so the listener is ready/accepting.
            worker={"ready": True, "accepting": True, "releaseId": release_id},
            security={"contractVersion": "1.7.31", "entryMode": "full", "errors": "redacted_on_public_or_production"},
            runtimeContext={"releaseId": release_id, "architecture": "python-fastapi-pg-m0"},
            endpoints={"openapi": "/openapi.json"},
            operations=[
                {"name": op.mcp_tool, "method": op.method, "path": op.path, "effect": "read" if op.method in ("GET", "HEAD") else "write"}
                for op in registry.operations
                if op.mcp_tool is not None
            ],
            submissionPolicy={
                "clientRunIdRequiredForAi": True,
                "duplicateRunId": "409_RUN_ALREADY_EXISTS",
                "lostResponse": "query_same_run_id_do_not_resubmit",
                "exactlyOnce": False,
            },
            catalogueSummary={"descriptionsOmitted": True, "omissionReason": "detail=summary"},
        )

    @registry.operation(
        op_id="compat_prepare_own_scene",
        method="POST",
        path="/api/v1/compat/self/prepare-scene",
        access="authenticated",
        mcp_tool="prepare_own_scene",
        summary="校验当前发布版场景并装载快照（兼容旧 MCP 契约的预检）",
        request_model=PrepareOwnSceneCompatRequest,
        response_model=PrepareOwnSceneCompatResponse,
        tags=("compat",),
    )
    async def prepare_own_scene(ctx: RequestContext, body: PrepareOwnSceneCompatRequest) -> PrepareOwnSceneCompatResponse:
        _record_compat_hit("compat_prepare_own_scene", "prepare_own_scene", "/api/v1/compat/self/prepare-scene", ctx)
        assert ctx.principal is not None
        scene_service.authorize_scene(ctx.principal, body.sceneId)
        version = await _resolve_version(scene_service, body.sceneId, body.versionId)
        await _load_workflow(scene_service, body.sceneId, version)
        return PrepareOwnSceneCompatResponse(
            sceneId=body.sceneId,
            versionId=body.versionId,
            version=version,
        )

    @registry.operation(
        op_id="compat_submit_scene",
        method="POST",
        path="/api/v1/compat/scenes/submit",
        access="admin",
        mcp_tool="submit_scene",
        idempotency="client_id",
        summary="按发布快照提交场景运行（兼容旧 MCP 契约；管理员路径，不强制用户并发上限）",
        request_model=SubmitSceneCompatRequest,
        response_model=SubmitOwnSceneCompatResponse,
        tags=("compat",),
    )
    async def submit_scene(ctx: RequestContext, body: SubmitSceneCompatRequest) -> SubmitOwnSceneCompatResponse:
        _record_compat_hit("compat_submit_scene", "submit_scene", "/api/v1/compat/scenes/submit", ctx)
        if not _is_uuid4(body.runId):
            raise ApiError(400, "INVALID_REQUEST", "runId 必须是小写 UUIDv4")
        version = await _resolve_version(scene_service, body.sceneId, body.versionId)
        workflow = await _load_workflow(scene_service, body.sceneId, version)
        submit_req = SubmitRunRequest(
            runId=body.runId,
            sceneId=body.sceneId,
            sceneVersion=version,
            runTitle=body.runTitle,
            workflow=workflow,
            inputValues=body.inputValues,
            maxReservedCreditsUnits=body.maxReservedCreditsUnits,
        )
        # Single-tenant local mode: every submission bills the fixed local owner.
        result = await run_service.submit_run(
            submit_req,
            owner_user_id=ctx.principal.user_id if ctx.principal else None,
            enforce_user_cap=False,
            principal=ctx.principal,
        )
        return SubmitOwnSceneCompatResponse(
            runId=result.runId,
            status=result.status,
            sceneId=result.sceneId,
            versionId=body.versionId,
            version=version,
            createdAt=result.createdAt,
        )

    @registry.operation(
        op_id="compat_submit_own_scene",
        method="POST",
        path="/api/v1/compat/self/scenes/submit",
        access="authenticated",
        mcp_tool="submit_own_scene",
        idempotency="client_id",
        summary="按发布快照提交用户场景运行（兼容旧 MCP 契约；复用 submit_own_run 的预扣与幂等）",
        request_model=SubmitOwnSceneCompatRequest,
        response_model=SubmitOwnSceneCompatResponse,
        tags=("compat",),
    )
    async def submit_own_scene(ctx: RequestContext, body: SubmitOwnSceneCompatRequest) -> SubmitOwnSceneCompatResponse:
        _record_compat_hit("compat_submit_own_scene", "submit_own_scene", "/api/v1/compat/self/scenes/submit", ctx)
        assert ctx.principal is not None
        scene_service.authorize_scene(ctx.principal, body.sceneId)
        if not _is_uuid4(body.runId):
            raise ApiError(400, "INVALID_REQUEST", "runId 必须是小写 UUIDv4")
        version = await _resolve_version(scene_service, body.sceneId, body.versionId)
        workflow = await _load_workflow(scene_service, body.sceneId, version)
        submit_req = SubmitRunRequest(
            runId=body.runId,
            sceneId=body.sceneId,
            sceneVersion=version,
            runTitle=body.runTitle,
            workflow=workflow,
            inputValues=body.inputValues,
            maxReservedCreditsUnits=body.maxReservedCreditsUnits,
        )
        result = await run_service.submit_run(
            submit_req,
            owner_user_id=ctx.principal.user_id,
            enforce_user_cap=True,
            principal=ctx.principal,
        )
        return SubmitOwnSceneCompatResponse(
            runId=result.runId,
            status=result.status,
            sceneId=result.sceneId,
            versionId=body.versionId,
            version=version,
            createdAt=result.createdAt,
        )

    @registry.operation(
        op_id="compat_wait_run",
        method="GET",
        path="/api/v1/compat/runs/wait",
        access="admin",
        mcp_tool="wait_run",
        summary="等待运行离开活动状态后返回摘要（兼容旧 MCP 契约；服务端轮询实现）",
        request_model=WaitRunCompatRequest,
        response_model=WaitRunCompatResponse,
        tags=("compat",),
    )
    async def wait_run(ctx: RequestContext, body: WaitRunCompatRequest) -> WaitRunCompatResponse:
        _record_compat_hit("compat_wait_run", "wait_run", "/api/v1/compat/runs/wait", ctx)
        if not _is_uuid4(body.runId):
            raise ApiError(400, "INVALID_REQUEST", "runId 必须是小写 UUIDv4")
        run_id = body.runId
        detail = await run_service.get_run(run_id)
        deadline_loop = asyncio.get_event_loop().time() + body.timeoutSeconds
        while detail.status in _ACTIVE_RUN_STATUSES and asyncio.get_event_loop().time() < deadline_loop:
            await asyncio.sleep(0.5)
            detail = await run_service.get_run(run_id)
        timed_out = detail.status in _ACTIVE_RUN_STATUSES
        return WaitRunCompatResponse(
            runId=detail.runId,
            status=detail.status,
            sceneId=detail.sceneId,
            timedOut=timed_out,
            stepCount=detail.stepCount,
            outputCount=detail.outputCount,
            error=detail.error,
            pendingReview=detail.pendingReview,
        )

    @registry.operation(
        op_id="compat_get_run_outputs",
        method="GET",
        path="/api/v1/compat/runs/outputs",
        access="admin",
        mcp_tool="get_run_outputs",
        summary="读取运行输出投影（兼容旧 MCP 契约）",
        request_model=GetRunOutputsCompatRequest,
        response_model=GetRunOutputsCompatResponse,
        tags=("compat",),
    )
    async def get_run_outputs(ctx: RequestContext, body: GetRunOutputsCompatRequest) -> GetRunOutputsCompatResponse:
        _record_compat_hit("compat_get_run_outputs", "get_run_outputs", "/api/v1/compat/runs/outputs", ctx)
        detail = await run_service.get_run(body.runId)
        outputs = []
        for entry in detail.outputs:
            if not isinstance(entry, dict):
                continue
            if body.outputKey and entry.get("key") != body.outputKey:
                continue
            outputs.append(entry)
        total = len(outputs)
        page = outputs[: body.limit]
        return GetRunOutputsCompatResponse(
            runId=detail.runId,
            status=detail.status,
            total=total,
            hasMore=total > len(page),
            outputs=page,
        )

    @registry.operation(
        op_id="compat_get_step_result",
        method="GET",
        path="/api/v1/compat/runs/step-result",
        access="admin",
        mcp_tool="get_step_result",
        summary="读取单个步骤的结果投影（兼容旧 MCP 契约）",
        request_model=GetStepResultCompatRequest,
        response_model=GetStepResultCompatResponse,
        tags=("compat",),
    )
    async def get_step_result(ctx: RequestContext, body: GetStepResultCompatRequest) -> GetStepResultCompatResponse:
        _record_compat_hit("compat_get_step_result", "get_step_result", "/api/v1/compat/runs/step-result", ctx)
        detail = await run_service.get_run(body.runId)
        step = None
        for candidate in detail.steps:
            if isinstance(candidate, dict) and candidate.get("stepId") == body.stepId:
                step = candidate
                break
        if step is None:
            raise ApiError(404, "STEP_RESULT_NOT_AVAILABLE", "没有找到该步骤的结果")
        return GetStepResultCompatResponse(
            runId=detail.runId,
            runStatus=detail.status,
            stepId=body.stepId,
            status=str(step.get("status", "")),
            name=str(step.get("name", "")),
            outputs=list(step.get("outputs") or []),
            items=list(step.get("items") or []),
        )

    @registry.operation(
        op_id="compat_land_run_media",
        method="POST",
        path="/api/v1/compat/runs/media-landing",
        access="admin",
        mcp_tool="land_run_media",
        summary="将运行输出媒体保存到 local-export 根目录（兼容旧 MCP 契约；原子写入+路径逃逸防护）",
        request_model=LandRunMediaCompatRequest,
        response_model=LandRunMediaCompatResponse,
        tags=("compat",),
    )
    async def land_run_media(ctx: RequestContext, body: LandRunMediaCompatRequest) -> LandRunMediaCompatResponse:
        _record_compat_hit("compat_land_run_media", "land_run_media", "/api/v1/compat/runs/media-landing", ctx)
        if system_settings_service is None:
            raise ApiError(503, "LOCAL_EXPORT_DISABLED", "未配置 local-export 服务")
        export_cfg = await system_settings_service.get_local_export()
        root_raw = str(export_cfg.get("root") or "")
        if not root_raw:
            raise ApiError(503, "LOCAL_EXPORT_DISABLED", "local-export 根目录未配置")
        root = Path(root_raw).resolve()
        # Reuse the shared containment helper: rejects empty/NUL/absolute/escaping
        # paths via realpath (symlink-aware). Map its code to the legacy contract.
        try:
            candidate = resolve_contained_path(root, body.target)
        except ApiError as exc:
            if exc.code in ("INVALID_PATH", "PATH_OUTSIDE_ROOT"):
                raise ApiError(400, "LOCAL_EXPORT_OUTSIDE_ROOT", "目标路径必须位于 local-export 根目录内") from exc
            raise
        # resolve_contained_path permits target==root; a media file must be a child.
        if candidate == root:
            raise ApiError(400, "LOCAL_EXPORT_OUTSIDE_ROOT", "目标路径必须位于 local-export 根目录内")
        # Re-validate right before any write to narrow the TOCTOU window with
        # directory symlink swaps (full openat containment is out of scope here).
        if not candidate.resolve().is_relative_to(root):
            raise ApiError(400, "LOCAL_EXPORT_OUTSIDE_ROOT", "目标路径必须位于 local-export 根目录内")

        media = await run_service.read_run_output_media(
            body.runId,
            output_key=body.outputKey,
            media_index=body.mediaIndex,
            step_id=body.stepId,
            owner_scope=None,
            method="GET",
        )
        if not isinstance(media, OperationResult) or media.raw_body is None:
            raise ApiError(404, "INVALID_MEDIA_FILE", "输出媒体不存在")
        raw = media.raw_body
        media_type = (media.media_type or "").lower()
        if "image" in media_type:
            media_kind = "image"
        elif "audio" in media_type:
            media_kind = "audio"
        else:
            raise ApiError(400, "INVALID_MEDIA_FILE", "仅支持 image/audio 媒体落地")
        digest = hashlib.sha256(raw).hexdigest()

        candidate.parent.mkdir(parents=True, exist_ok=True)
        response_digest = digest
        response_bytes = len(raw)
        if candidate.exists():
            existing_bytes = candidate.read_bytes()
            existing_digest = hashlib.sha256(existing_bytes).hexdigest()
            if existing_digest == digest:
                status = "skipped_identical"
            elif body.onConflict == "skip":
                status = "skipped_existing"
                # Descriptor must describe the file actually on disk, not the new bytes.
                response_digest = existing_digest
                response_bytes = len(existing_bytes)
            elif body.onConflict == "fail":
                raise ApiError(409, "LOCAL_EXPORT_TARGET_EXISTS", "目标文件已存在")
            else:
                status = "overwritten"
        else:
            status = "written"

        if status in ("written", "overwritten"):
            fd, tmp_name = tempfile.mkstemp(dir=str(candidate.parent), prefix=".zane-land-")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, candidate)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise

        return LandRunMediaCompatResponse(
            status=status,
            runId=body.runId,
            outputKey=body.outputKey,
            path=str(candidate),
            mediaBytes=response_bytes,
            sha256=response_digest,
            mediaKind=media_kind,
        )
