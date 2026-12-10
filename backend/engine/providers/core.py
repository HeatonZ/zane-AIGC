"""Adapters for the 7 canonical CORE_CAPABILITY_IDS sharing unified SafeHttpClient & ResourceScheduler."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from backend.core.errors import ApiError
from backend.engine.contracts import (
    ExternalReceiptState,
    GpuMode,
    ProviderContext,
    ProviderOutcome,
    ProviderRegistry,
)
from backend.engine.http_client import ExternalTransportError, SafeHttpClient


def _handle_existing_receipt(ctx: ProviderContext, hit_outputs: dict[str, Any]) -> ProviderOutcome | None:
    """Guard all HTTP providers against re-POSTing when an external receipt already exists."""
    if ctx.existing_receipt is None:
        return None
    if ctx.existing_receipt.external_id:
        return ProviderOutcome(
            status="completed",
            outputs=hit_outputs,
            external_id=ctx.existing_receipt.external_id,
            receipt_state=ExternalReceiptState.COMPLETED,
        )
    return ProviderOutcome(
        status="failed",
        outcome_unknown=True,
        error_code="EXTERNAL_OUTCOME_UNKNOWN",
        error_message="存在未确认的外部提交回执且缺少外部任务 ID，禁止盲目重发",
        receipt_state=ExternalReceiptState.UNKNOWN,
    )


class ComfyUiProvider:
    capability_id = "core.comfyui"
    gpu_mode: GpuMode = "shared"
    external_receipt_required = True

    def __init__(self, http_client: SafeHttpClient | None = None) -> None:
        self._http = http_client

    async def validate_config(self, config: dict[str, Any]) -> None:
        url = config.get("baseUrl")
        if url is not None and not isinstance(url, str):
            raise ApiError(400, "INVALID_CAPABILITY_CONFIG", "baseUrl 必须为字符串")

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        if ctx.existing_receipt is not None:
            guarded = _handle_existing_receipt(
                ctx,
                {"promptId": ctx.existing_receipt.external_id, "polled": True},
            )
            assert guarded is not None
            return guarded
        base_url = str(ctx.config.get("baseUrl") or "").rstrip("/")
        if self._http is not None and base_url:
            try:
                resp = await self._http.request(
                    "POST",
                    f"{base_url}/prompt",
                    json_body={"inputs": ctx.inputs, "runId": str(ctx.run_id)},
                    cancel_event=ctx.cancel_event,
                    allow_loopback=bool(ctx.config.get("allowLoopback", False)),
                    idempotent_retries=0,
                )
                data = resp.json()
                ext_id = str(data.get("prompt_id") or "")
                return ProviderOutcome(status="completed", outputs=data, external_id=ext_id or None)
            except ExternalTransportError as err:
                return ProviderOutcome(
                    status="failed",
                    outcome_unknown=err.outcome_unknown,
                    error_code=err.code,
                    error_message=err.message,
                    receipt_state=ExternalReceiptState.UNKNOWN if err.outcome_unknown else ExternalReceiptState.FAILED,
                )
        return ProviderOutcome(status="completed", outputs={"media": f"comfy:{ctx.step_id}:{ctx.item_key}"})


class DirectLlmProvider:
    capability_id = "core.llm"
    gpu_mode: GpuMode = "none"
    external_receipt_required = True

    def __init__(self, http_client: SafeHttpClient | None = None) -> None:
        self._http = http_client

    async def validate_config(self, config: dict[str, Any]) -> None:
        pass

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        if ctx.existing_receipt is not None:
            guarded = _handle_existing_receipt(
                ctx,
                {"text": "polled-response", "externalId": ctx.existing_receipt.external_id},
            )
            assert guarded is not None
            return guarded
        endpoint = str(ctx.config.get("endpoint") or "")
        if self._http is not None and endpoint:
            try:
                resp = await self._http.request(
                    "POST",
                    endpoint,
                    json_body={"inputs": ctx.inputs},
                    cancel_event=ctx.cancel_event,
                    allow_loopback=bool(ctx.config.get("allowLoopback", False)),
                )
                data = resp.json()
                return ProviderOutcome(status="completed", outputs=data, external_id=data.get("id"))
            except ExternalTransportError as err:
                return ProviderOutcome(
                    status="failed",
                    outcome_unknown=err.outcome_unknown,
                    error_code=err.code,
                    error_message=err.message,
                    receipt_state=ExternalReceiptState.UNKNOWN if err.outcome_unknown else ExternalReceiptState.FAILED,
                )
        return ProviderOutcome(status="completed", outputs={"text": f"llm:{ctx.inputs.get('prompt', '')}"})


class HttpRequestProvider:
    capability_id = "core.http_request"
    gpu_mode: GpuMode = "none"
    external_receipt_required = True

    def __init__(self, http_client: SafeHttpClient | None = None) -> None:
        self._http = http_client

    async def validate_config(self, config: dict[str, Any]) -> None:
        url = config.get("url")
        if url is not None and not isinstance(url, str):
            raise ApiError(400, "INVALID_CAPABILITY_CONFIG", "url 必须为字符串")

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        if ctx.existing_receipt is not None:
            guarded = _handle_existing_receipt(
                ctx,
                {"polled": True, "externalId": ctx.existing_receipt.external_id},
            )
            assert guarded is not None
            return guarded
        url = str(ctx.config.get("url") or "")
        method = str(ctx.config.get("method") or "POST").upper()
        if self._http is not None and url:
            try:
                resp = await self._http.request(
                    method,
                    url,
                    json_body=ctx.inputs if method != "GET" else None,
                    cancel_event=ctx.cancel_event,
                    allow_loopback=bool(ctx.config.get("allowLoopback", False)),
                )
                return ProviderOutcome(status="completed", outputs={"statusCode": resp.status_code, "body": resp.text})
            except ExternalTransportError as err:
                return ProviderOutcome(
                    status="failed",
                    outcome_unknown=err.outcome_unknown,
                    error_code=err.code,
                    error_message=err.message,
                    receipt_state=ExternalReceiptState.UNKNOWN if err.outcome_unknown else ExternalReceiptState.FAILED,
                )
        return ProviderOutcome(status="completed", outputs={"statusCode": 200, "body": "ok"})


class McpToolProvider:
    capability_id = "core.mcp_tool"
    gpu_mode: GpuMode = "none"
    external_receipt_required = True

    async def validate_config(self, config: dict[str, Any]) -> None:
        pass

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        return ProviderOutcome(status="completed", outputs={"toolResult": ctx.inputs})


class TelaProvider:
    capability_id = "core.tela"
    gpu_mode: GpuMode = "exclusive"
    external_receipt_required = True

    async def validate_config(self, config: dict[str, Any]) -> None:
        pass

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        return ProviderOutcome(status="completed", outputs={"video": f"tela:{ctx.step_id}:{ctx.item_key}"})


class QwenTtsProvider:
    capability_id = "core.qwen_tts"
    gpu_mode: GpuMode = "exclusive"
    external_receipt_required = False

    async def validate_config(self, config: dict[str, Any]) -> None:
        pass

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        return ProviderOutcome(status="completed", outputs={"audio": f"qwen_tts:{ctx.step_id}:{ctx.item_key}"})


class CodeWorkerProvider:
    """Adapter hosting inline code execution via isolated restricted Bun JS Worker."""

    capability_id = "core.code"
    gpu_mode: GpuMode = "none"
    external_receipt_required = False

    def __init__(
        self,
        runner: Callable[[ProviderContext], Awaitable[ProviderOutcome]] | None = None,
        *,
        js_worker: Any | None = None,
    ) -> None:
        self._runner = runner
        self._js_worker = js_worker

    async def validate_config(self, config: dict[str, Any]) -> None:
        if self._js_worker is not None:
            code = config.get("code")
            if not isinstance(code, str) or not code.strip():
                raise ApiError(400, "INVALID_CODE_CONFIG", "core.code 必须提供非空 JavaScript 代码体")

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        if self._runner is not None:
            return await self._runner(ctx)
        if self._js_worker is not None and isinstance(ctx.config.get("code"), str):
            from backend.js_worker.client import JsWorkerError

            fa_cfg = ctx.config.get("fileAccess") if isinstance(ctx.config.get("fileAccess"), dict) else {}
            le_cfg = ctx.config.get("localExport") if isinstance(ctx.config.get("localExport"), dict) else {}
            raw_timeout = int(ctx.config.get("timeoutMs") or 5000)
            clamped_ms = max(200, min(60000, raw_timeout))
            try:
                res = await self._js_worker.invoke(
                    "eval_code",
                    {
                        "code": ctx.config["code"],
                        "inputs": ctx.inputs,
                        "timeoutMs": clamped_ms,
                        "fileAccessEnabled": bool(fa_cfg.get("enabled")),
                        "localExportEnabled": bool(le_cfg.get("enabled")),
                        "localExportPlanKey": str(le_cfg.get("planKey") or "exportPlan"),
                    },
                    timeout_seconds=(clamped_ms / 1000.0) + 3.0,
                    cancel_event=ctx.cancel_event,
                )
                return ProviderOutcome(status="completed", outputs=dict(res.get("outputs") or {}))
            except JsWorkerError as werr:
                return ProviderOutcome(
                    status="failed",
                    outcome_unknown=False,
                    error_code=werr.code,
                    error_message=werr.message,
                )
        return ProviderOutcome(status="completed", outputs={"result": ctx.inputs})


def build_default_provider_registry(
    http_client: SafeHttpClient | None = None,
    *,
    js_worker: Any | None = None,
) -> ProviderRegistry:
    """Register all 7 canonical core capabilities into a ProviderRegistry."""
    reg = ProviderRegistry()
    reg.register(ComfyUiProvider(http_client))
    reg.register(DirectLlmProvider(http_client))
    reg.register(HttpRequestProvider(http_client))
    reg.register(McpToolProvider())
    reg.register(TelaProvider())
    reg.register(QwenTtsProvider())
    reg.register(CodeWorkerProvider(js_worker=js_worker))
    return reg
