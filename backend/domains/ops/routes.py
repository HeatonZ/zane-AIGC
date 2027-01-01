"""Single-source operational, log-query, and client-diagnostic endpoints."""
from __future__ import annotations

from collections import deque
from pathlib import Path
import threading
import time
from typing import Any

from pydantic import BaseModel, Field

from backend.contracts.registry import OperationRegistry
from backend.core.config import BackendSettings
from backend.core.db import Database
from backend.core.errors import ApiError
from backend.core.log_buffer import (
    MAX_QUERY_LENGTH,
    LogCursorError,
    LogCursorStale,
    LogQueryError,
    build_filter,
)
from backend.core.logging import current_context, get_runtime, log, normalize_event
from backend.core.redaction import redact_log_text
from backend.core.security import RequestContext
from backend.domains.ops.log_query import query_system_logs_db
from backend.engine.contracts import CORE_CAPABILITY_IDS

_ALLOWED_OPS_LOG_FILES: tuple[str, ...] = (
    "watchdog.log",
    "watchdog-server.log",
    "server.stdout.log",
    "server.stderr.log",
    "zane-server.stdout.log",
    "zane-server.stderr.log",
)
_OPS_LOG_SCAN_BYTES = 4 * 1024 * 1024
_OPS_LOG_MAX_TAIL = 2000
_OPS_LOG_LINE_MAX_CHARS = 4000
_LOG_PAGE_MAX = 200
_LOG_PAGE_DEFAULT = 100
_CLIENT_EVENT_MAX = 20
_CLIENT_FIELD_MAX_BYTES = 8 * 1024
_CLIENT_PATHS = ("/api/v1/client/logs",)


class HealthResponse(BaseModel):
    ok: bool
    service: str


class ReadyResponse(BaseModel):
    ready: bool
    dbConfigured: bool
    dbVerified: bool
    frontendReady: bool


class RuntimeInfoResponse(BaseModel):
    releaseId: str
    architecture: str
    operationCount: int
    coreCapabilities: list[str]


class RuntimeReleaseResponse(BaseModel):
    releaseId: str
    actorId: str
    role: str


class CapabilityCatalogResponse(BaseModel):
    schemaVersion: int = 1
    revision: str
    selectionPolicy: dict[str, str] = Field(default_factory=lambda: {"sceneDifferences": "configuration-first", "sceneSpecificLogic": "core.code"})
    capabilities: list[dict[str, Any]]
    hasMore: bool = False


class SystemLogPage(BaseModel):
    schemaVersion: int = 1
    source: str = "database"
    revision: str = ""
    entries: list[dict[str, Any]] = Field(default_factory=list)
    total: int = 0
    hasMore: bool = False
    nextCursor: str | None = None
    buffer: dict[str, int] = Field(
        default_factory=lambda: {"capacity": 0, "size": 0, "dropped": 0, "retainedFromSequence": 0}
    )
    levelsAvailable: list[str] = Field(default_factory=lambda: ["info", "warn", "error"])
    nextAction: str = "read_ops_log_or_narrow_filter"
    persisted: bool = False
    pending: int = 0
    dropped: int = 0
    purged: int = 0
    fallback: bool = False
    readFailure: str | None = None


class OpsLogPage(BaseModel):
    schemaVersion: int = 1
    source: str = "ops"
    file: str
    lines: list[dict[str, Any]] = Field(default_factory=list)
    totalLines: int = 0
    tailLines: int = 0
    scannedWholeFile: bool = True
    scannedBytes: int = 0
    complete: bool = True
    available: list[str] = Field(default_factory=lambda: list(_ALLOWED_OPS_LOG_FILES))
    missing: bool = False
    truncated: bool = False
    nextAction: str = "read_process_buffer_or_narrow_filter"


class ClientLogEvent(BaseModel):
    """One browser-reported failure; identity is always taken from the server principal."""

    level: str = "error"
    event: str
    fields: dict[str, Any] = Field(default_factory=dict)


class ClientLogReportRequest(BaseModel):
    events: list[ClientLogEvent] = Field(default_factory=list, max_length=_CLIENT_EVENT_MAX)


class ClientLogReportResponse(BaseModel):
    accepted: int = 0
    rejected: int = 0


class _ClientReportLimiter:
    """Bounded per-identity sliding window so the public entry cannot be used as a log flood."""

    def __init__(self, *, window_seconds: float = 60.0, max_events: int = 120, clock: Any = time.monotonic) -> None:
        self._window = window_seconds
        self._max_events = max_events
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def consume(self, key: str, count: int) -> int:
        """Return how many events fit the remaining budget (0 means rate limited)."""
        now = self._clock()
        with self._lock:
            bucket = self._buckets.setdefault(key, deque())
            cutoff = now - self._window
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(self._buckets) > 4096:
                for stale_key in [k for k, v in self._buckets.items() if not v or v[-1] <= cutoff][:1024]:
                    self._buckets.pop(stale_key, None)
            budget = max(0, self._max_events - len(bucket))
            granted = min(budget, max(0, count))
            for _ in range(granted):
                bucket.append(now)
            return granted


_CAPABILITY_METADATA: dict[str, dict[str, Any]] = {
    "core.comfyui": {
        "label": "ComfyUI",
        "description": "执行 ComfyUI 工作流，绑定图片、音频与视频端口，支持逐项批量生成。",
        "category": "模型",
        "legacy": {"kind": "comfyui"},
        "editor": {"inputs": "bindings", "outputs": "bindings", "bindings": True},
        "result": {"renderer": "auto"},
    },
    "core.llm": {
        "label": "大语言模型",
        "description": "使用可配置的 OpenAI 兼容或自定义服务生成文本或 JSON 结构化输出。",
        "category": "模型",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "prompt": True},
        "result": {"renderer": "text"},
    },
    "core.http_request": {
        "version": "2",
        "label": "第三方接口请求",
        "description": "向固定公网 HTTP/HTTPS 地址发送 JSON 或 multipart 请求，读取状态码、响应与图片输出。",
        "category": "接口",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "editableInputs": True, "editableOutputs": False},
        "result": {"renderer": "json"},
    },
    "core.mcp_tool": {
        "label": "MCP 工具调用",
        "description": "将系统配置的 Streamable HTTP MCP 工具作为工作流步骤执行，支持异步任务轮询。",
        "category": "接口",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "editableInputs": True, "editableOutputs": False},
        "result": {"renderer": "auto"},
    },
    "core.tela": {
        "label": "Tela H3",
        "description": "通过本机受管 Tela serve 执行图片/有声视频生成（fl2va/ref2va/image）与 RelayVSR x2 视频超分（upscale，静态独占 GPU 锁与算力护栏）。",
        "category": "模型",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "editableInputs": True, "editableOutputs": True},
        "result": {"renderer": "media"},
    },
    "core.audiocpp_tts": {
        "label": "audio.cpp TTS",
        "description": "通过本机 audio.cpp CLI（VoxCPM2 / Ming3）生成声音设计、参考音克隆或语音合成，输出已归档 WAV。",
        "category": "模型", "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "editableInputs": True, "editableOutputs": False},
        "result": {"renderer": "media"},
    },
    "core.audiocpp_asr": {
        "label": "audio.cpp 音频转写 (ASR)",
        "description": "通过本机 audio.cpp CLI 执行本地语音转写/音频分析（支持可选模型家族 family），输出转写文本。",
        "category": "模型", "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "editableInputs": True, "editableOutputs": False},
        "result": {"renderer": "text"},
    },
    "core.music": {
        "label": "ACE-Step 音乐生成",
        "description": "通过本机 audio.cpp CLI 运行 ACE-Step 1.5 生成纯音乐或歌曲，输出已归档 WAV 音频。",
        "category": "模型",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "editableInputs": True, "editableOutputs": False},
        "result": {"renderer": "media"},
    },
    "core.video_interpolate": {
        "label": "视频补帧 (RIFE)",
        "description": "通过本机 RIFE 对视频执行 GPU 独占补帧（可选裁头帧与保留原音轨），纳入全局 GPU 并发限制并在执行前释放 Tela/ComfyUI 显存。",
        "category": "模型",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "editableInputs": True, "editableOutputs": False},
        "result": {"renderer": "media"},
    },
    "core.blender": {
        "label": "Blender 白模预演",
        "description": "通过本机无头 Blender Workbench 按结构化 JSON 渲染 3D 多色灰模预演视频、关键帧与自检拼图。",
        "category": "工具",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "editableInputs": True, "editableOutputs": False},
        "result": {"renderer": "media"},
    },
    "core.code": {
        "label": "自定义代码",
        "description": "在隔离 Bun Worker 沙箱内执行确定性脚本编排、模板拼装与媒体选择计划。",
        "category": "数据",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True},
        "result": {"renderer": "auto"},
    },
    "core.scene": {
        "label": "调用已发布场景",
        "description": "在当前运行内联复用另一个已发布场景，默认跟踪最新已发布版本，也支持固定版本号。",
        "category": "流程",
        "legacy": {"kind": "capability"},
        "editor": {"inputs": "ports", "outputs": "ports", "editablePorts": True, "editableInputs": True, "editableOutputs": True},
        "result": {"renderer": "auto"},
    },
}


assert set(_CAPABILITY_METADATA) == set(CORE_CAPABILITY_IDS), "capability metadata must cover exactly the executable core IDs"


def _query_dict(ctx: RequestContext) -> dict[str, str]:
    return {key: value for key, value in ctx.query_params}


def _bounded_tail(path: Path, *, max_bytes: int, max_lines: int) -> tuple[list[str], int, bool, int, bool]:
    """Read at most ``max_bytes`` from the end of ``path`` without loading the whole file.

    Returns ``(lines, scanned_bytes, scanned_whole_file, file_bytes, line_window_truncated)``.
    A partial first line produced by the seek window is dropped so every returned line
    is complete relative to the window; line numbers are window-relative. The line
    window flag is separate from the byte flag: a small file with more than
    ``max_lines`` lines is fully scanned but not fully returned.
    """
    with path.open("rb") as handle:
        handle.seek(0, 2)
        file_bytes = handle.tell()
        start = max(0, file_bytes - max_bytes)
        handle.seek(start)
        raw = handle.read(max_bytes)
    scanned_whole_file = start == 0
    text = raw.decode("utf-8", errors="replace")
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    if not scanned_whole_file and lines:
        # The first line is probably cut in the middle; never present it as complete.
        lines = lines[1:]
    line_window_truncated = len(lines) > max_lines
    if line_window_truncated:
        lines = lines[-max_lines:]
    return lines, len(raw), scanned_whole_file, file_bytes, line_window_truncated


def _clip_line(text: str) -> tuple[str, bool]:
    safe, truncated = redact_log_text(text, limit=_OPS_LOG_LINE_MAX_CHARS)
    return safe, truncated


def register_ops_routes(
    registry: OperationRegistry,
    settings: BackendSettings,
    *,
    db: Database | None = None,
    frontend_ready: bool = False,
    frontend_release_id: str | None = None,
    log_max_rows: int = 200_000,
) -> OperationRegistry:
    """Register operational endpoints onto the unified single-source OperationRegistry."""
    client_limiter = _ClientReportLimiter()

    @registry.operation(
        op_id="health_check",
        method="GET",
        path="/api/health",
        access="public",
        summary="基础存活探针",
        response_model=HealthResponse,
        tags=("ops",),
    )
    async def health_check(_ctx: RequestContext) -> HealthResponse:
        return HealthResponse(ok=True, service="zane-aigc-backend")

    @registry.operation(
        op_id="ready_check",
        method="GET",
        path="/api/ready",
        access="public",
        summary="服务与依赖就绪状态（区分监听就绪与数据库校验状态）",
        response_model=ReadyResponse,
        tags=("ops",),
    )
    async def ready_check(_ctx: RequestContext) -> ReadyResponse:
        configured = db is not None and db.is_configured
        verified = db is not None and db.is_open
        return ReadyResponse(
            ready=True,
            dbConfigured=configured,
            dbVerified=verified,
            frontendReady=frontend_ready,
        )

    @registry.operation(
        op_id="get_runtime_info",
        method="GET",
        path="/api/v1/system/runtime-info",
        access="admin",
        mcp_tool="get_runtime_info",
        summary="读取管理员运行架构与核心能力清单",
        response_model=RuntimeInfoResponse,
        tags=("ops",),
    )
    async def get_runtime_info(_ctx: RequestContext) -> RuntimeInfoResponse:
        return RuntimeInfoResponse(
            releaseId=settings.release_id,
            architecture="python-fastapi-pg-m0",
            operationCount=len(registry.operations),
            coreCapabilities=list(CORE_CAPABILITY_IDS),
        )

    @registry.operation(
        op_id="get_runtime_release",
        method="GET",
        path="/api/v1/self/runtime-release",
        access="authenticated",
        mcp_tool="get_runtime_release",
        summary="读取当前已认证身份可见的源码发布版本",
        response_model=RuntimeReleaseResponse,
        tags=("ops",),
    )
    async def get_runtime_release(ctx: RequestContext) -> RuntimeReleaseResponse:
        assert ctx.principal is not None
        return RuntimeReleaseResponse(
            releaseId=frontend_release_id or settings.release_id,
            actorId=ctx.principal.user_id,
            role=ctx.principal.role,
        )

    @registry.operation(
        op_id="list_capabilities",
        method="GET",
        path="/api/v1/capabilities",
        access="admin",
        summary="只读列出 7 大核心能力目录（供工作台设计器加载）",
        response_model=CapabilityCatalogResponse,
        tags=("ops",),
    )
    async def list_capabilities(_ctx: RequestContext) -> CapabilityCatalogResponse:
        catalog = []
        for cap_id in CORE_CAPABILITY_IDS:
            meta = _CAPABILITY_METADATA.get(cap_id, {})
            catalog.append(
                {
                    "id": cap_id,
                    "version": meta.get("version", "1"),
                    "label": meta.get("label", cap_id),
                    "description": meta.get("description", cap_id),
                    "category": meta.get("category", "核心能力"),
                    "legacy": meta.get("legacy", {"kind": "capability"}),
                    "inputs": [],
                    "outputs": [],
                    "config": [],
                    "editor": meta.get("editor", {"inputs": "ports", "outputs": "ports", "editablePorts": True}),
                    "result": meta.get("result", {"renderer": "auto"}),
                }
            )
        return CapabilityCatalogResponse(revision=settings.release_id, capabilities=catalog)

    @registry.operation(
        op_id="get_maintenance_logs",
        method="GET",
        path="/api/v1/maintenance/logs",
        access="admin",
        mcp_tool="get_maintenance_logs",
        summary="读取 PostgreSQL 持久化系统日志（管理员排障）",
        response_model=SystemLogPage,
        tags=("ops",),
    )
    async def get_maintenance_logs(ctx: RequestContext) -> SystemLogPage:
        params = _query_dict(ctx)
        try:
            filter_spec = build_filter(params)
        except LogQueryError as exc:
            raise ApiError(400, exc.code, str(exc)) from exc
        raw_limit = params.get("limit") or str(_LOG_PAGE_DEFAULT)
        try:
            limit = int(raw_limit)
        except ValueError as exc:
            raise ApiError(400, "INVALID_LOG_QUERY", "limit 必须为整数") from exc
        if limit < 1 or limit > _LOG_PAGE_MAX:
            raise ApiError(400, "INVALID_LOG_QUERY", f"limit 必须在 1 到 {_LOG_PAGE_MAX} 之间")
        cursor = params.get("cursor") or None
        if cursor is not None and len(cursor) > 512:
            raise ApiError(400, "INVALID_LOG_QUERY", "cursor 无效")

        runtime = get_runtime()
        persistence = runtime.persistence
        # The database is authoritative whenever it is reachable. ``persistence["configured"]``
        # only says whether *this* process owns a writer; a listener that never configured one
        # (or a second worker) must still read the durable rows instead of the local ring.
        if db is not None and db.is_open:
            try:
                page = await query_system_logs_db(db, filter_spec, limit=limit, cursor=cursor, max_rows=log_max_rows)
            except LogCursorStale as exc:
                raise ApiError(
                    409,
                    "LOG_CURSOR_STALE",
                    "游标对应的日志已被保留策略清理，请从第一页重新读取",
                    details={"retainedFromSequence": exc.retained_from_sequence, "revision": exc.current_revision},
                ) from exc
            except LogCursorError as exc:
                raise ApiError(400, "INVALID_LOG_CURSOR", f"日志游标无效：{exc.reason}") from exc
            except LogQueryError as exc:
                raise ApiError(400, exc.code, str(exc)) from exc
            except Exception as exc:
                # A read failure must not look like "no logs": fall back to the live
                # window and say so explicitly.
                log("warn", "log.query_failed", errorType=type(exc).__name__)
                return _buffer_page(runtime, filter_spec, limit, cursor, read_failure=f"{type(exc).__name__}")
            page["pending"] = persistence["pending"]
            page["dropped"] = persistence["dropped"]
            page["fallback"] = persistence["degraded"]
            page["readFailure"] = None
            return SystemLogPage(**page)
        return _buffer_page(
            runtime,
            filter_spec,
            limit,
            cursor,
            read_failure="database_not_configured" if db is None else "database_closed",
        )

    def _buffer_page(runtime: Any, filter_spec: Any, limit: int, cursor: str | None, *, read_failure: str | None) -> SystemLogPage:
        """Live window fallback; explicitly marked as not persisted."""
        try:
            result = runtime.query(filter_spec, limit=limit, cursor=cursor)
        except LogCursorStale as exc:
            raise ApiError(
                409,
                "LOG_CURSOR_STALE",
                "游标对应的日志已被窗口淘汰，请从第一页重新读取",
                details={"retainedFromSequence": exc.retained_from_sequence},
            ) from exc
        except LogCursorError as exc:
            raise ApiError(400, "INVALID_LOG_CURSOR", f"日志游标无效：{exc.reason}") from exc
        persistence = runtime.persistence
        return SystemLogPage(
            source="process",
            revision=runtime.epoch,
            entries=[
                {
                    "sequence": record.sequence,
                    "time": record.time,
                    "level": record.level,
                    "event": record.event,
                    "fields": record.fields,
                    "truncated": record.truncated,
                }
                for record in result.entries
            ],
            total=result.total,
            hasMore=result.has_more,
            nextCursor=result.next_cursor,
            buffer={
                "capacity": result.capacity,
                "size": result.size,
                "dropped": result.dropped,
                "retainedFromSequence": result.retained_from_sequence,
            },
            levelsAvailable=result.levels_available,
            persisted=False,
            pending=persistence["pending"],
            dropped=persistence["dropped"],
            purged=result.purged,
            fallback=True,
            readFailure=read_failure,
        )

    @registry.operation(
        op_id="get_maintenance_ops_logs",
        method="GET",
        path="/api/v1/maintenance/logs/ops",
        access="admin",
        summary="读取受限白名单内运维日志文件的有界尾部窗口",
        response_model=OpsLogPage,
        tags=("ops",),
    )
    async def get_maintenance_ops_logs(ctx: RequestContext) -> OpsLogPage:
        q = _query_dict(ctx)
        req_file = q.get("file") or "watchdog-server.log"
        if req_file not in _ALLOWED_OPS_LOG_FILES:
            raise ApiError(400, "INVALID_LOG_FILE", "不支持读取该运维日志文件")
        try:
            tail = int(q.get("tailLines") or q.get("limit") or "200")
        except ValueError as exc:
            raise ApiError(400, "INVALID_REQUEST", "tailLines 必须为整数") from exc
        if tail < 1 or tail > _OPS_LOG_MAX_TAIL:
            raise ApiError(400, "INVALID_REQUEST", f"tailLines 必须在 1 到 {_OPS_LOG_MAX_TAIL} 之间")
        data_root = Path(settings.data_dir).resolve()
        candidate = (data_root / req_file).resolve()
        available = [name for name in _ALLOWED_OPS_LOG_FILES if (data_root / name).resolve().parent == data_root and (data_root / name).is_file()]
        if candidate.parent != data_root or not candidate.is_file():
            return OpsLogPage(file=req_file, tailLines=tail, missing=True, available=available)
        try:
            raw_lines, scanned_bytes, whole_file, file_bytes, line_window_truncated = _bounded_tail(
                candidate, max_bytes=_OPS_LOG_SCAN_BYTES, max_lines=_OPS_LOG_MAX_TAIL
            )
        except OSError as exc:
            raise ApiError(503, "LOG_FILE_UNREADABLE", "运维日志文件当前不可读") from exc
        selected = raw_lines[-tail:]
        start_num = max(1, len(raw_lines) - len(selected) + 1)
        items: list[dict[str, Any]] = []
        line_truncated = False
        for idx, line in enumerate(selected):
            text, clipped = _clip_line(line)
            line_truncated = line_truncated or clipped
            items.append({"lineNumber": start_num + idx, "text": text, "truncated": clipped})
        return OpsLogPage(
            file=req_file,
            lines=items,
            totalLines=len(raw_lines),
            tailLines=len(items),
            scannedWholeFile=whole_file,
            scannedBytes=scanned_bytes,
            # `complete` means the returned lines are the whole file. A fully
            # scanned file can still have a truncated line window.
            complete=whole_file and not line_window_truncated and file_bytes == scanned_bytes,
            available=available,
            missing=False,
            truncated=line_truncated or not whole_file or line_window_truncated,
        )

    @registry.operation(
        op_id="report_client_logs",
        method="POST",
        path="/api/v1/client/logs",
        access="authenticated",
        summary="浏览器端异常上报（身份取自服务端会话，不接收正文）",
        response_model=ClientLogReportResponse,
        request_model=ClientLogReportRequest,
        max_body_bytes=64 * 1024,
        tags=("ops",),
    )
    async def report_client_logs(ctx: RequestContext, body: ClientLogReportRequest) -> ClientLogReportResponse:
        assert ctx.principal is not None
        identity = f"{ctx.principal.user_id}:{ctx.client_ip or 'unknown'}"
        granted = client_limiter.consume(identity, len(body.events))
        accepted = 0
        rejected = 0
        for index, event in enumerate(body.events):
            if index >= granted:
                rejected += 1
                continue
            level = event.level.strip().lower()
            if level not in ("info", "warn", "error"):
                level = "error"
            event_name = normalize_event(event.event)
            fields: dict[str, Any] = {}
            for key, value in event.fields.items():
                if len(fields) >= 16:
                    break
                key_text = str(key)[:64]
                if key_text in ("userId", "actorId", "requestId", "runId", "sceneId", "packageRunId"):
                    # Correlation comes from the server context, never from the browser.
                    continue
                fields[key_text] = value
            try:
                import json

                if len(json.dumps(fields, ensure_ascii=False, default=str)) > _CLIENT_FIELD_MAX_BYTES:
                    fields = {"omitted": "oversize"}
            except (TypeError, ValueError):
                fields = {"omitted": "unserializable"}
            log(
                level,
                event_name if event_name.startswith("client.") else f"client.{event_name}",
                source="browser",
                actorId=ctx.principal.user_id,
                requestId=ctx.request_id,
                clientRequestId=current_context().get("requestId"),
                **fields,
            )
            accepted += 1
        if rejected:
            log("warn", "client.log_rate_limited", actorId=ctx.principal.user_id, rejected=rejected)
        return ClientLogReportResponse(accepted=accepted, rejected=rejected)

    return registry
