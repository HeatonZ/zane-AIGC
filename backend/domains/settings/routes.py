"""Single-source HTTP (with HEAD, trailing slash, ETag/304) + MCP routes for Qwen3-TTS settings."""
from __future__ import annotations

from backend.contracts.registry import OperationRegistry, OperationResult
from backend.core.errors import ApiError
from backend.core.security import RequestContext

from .models import QwenTtsSettingsResponse, QwenTtsUpdateRequest
from .service import QwenTtsSettingsService, express_weak_etag, is_not_modified, json_wire_bytes


def register_settings_routes(registry: OperationRegistry, service: QwenTtsSettingsService) -> None:
    """Register Qwen3-TTS settings operations onto OperationRegistry."""

    @registry.operation(
        op_id="get_qwen_tts_settings",
        method="GET",
        path="/api/v1/settings/qwen-tts",
        access="admin",
        mcp_tool="get_qwen_tts_settings",
        allow_head=True,
        allow_trailing_slash=True,
        summary="读取 Qwen3-TTS 运行配置（不启动模型）",
        response_model=QwenTtsSettingsResponse,
        tags=("settings",),
    )
    async def get_qwen_tts_settings(ctx: RequestContext) -> OperationResult:
        if ctx.query_params:
            raise ApiError(400, "QWEN_TTS_INVALID_SETTINGS", "Qwen3-TTS 设置不接受查询参数")
        doc = await service.read()
        payload = json_wire_bytes(doc)
        tag = express_weak_etag(payload)
        if is_not_modified(ctx.if_none_match, ctx.cache_control, tag):
            return OperationResult(status_code=304, headers={"ETag": tag})
        headers = {
            "ETag": tag,
            "Content-Type": "application/json; charset=utf-8",
            "Content-Length": str(len(payload)),
        }
        if ctx.method == "HEAD":
            return OperationResult(data=doc, status_code=200, headers=headers, raw_body=b"")
        headers["Vary"] = "Accept-Encoding"
        return OperationResult(data=doc, status_code=200, headers=headers, raw_body=payload)

    @registry.operation(
        op_id="update_qwen_tts_settings",
        method="PATCH",
        path="/api/v1/settings/qwen-tts",
        access="admin",
        mcp_tool="update_qwen_tts_settings",
        idempotency="revision_cas",
        allow_trailing_slash=True,
        summary="按 revision 乐观锁更新 Qwen3-TTS 配置（不检查或启动模型）",
        request_model=QwenTtsUpdateRequest,
        response_model=QwenTtsSettingsResponse,
        tags=("settings",),
    )
    async def update_qwen_tts_settings(ctx: RequestContext, body: QwenTtsUpdateRequest) -> OperationResult:
        if ctx.query_params:
            raise ApiError(400, "QWEN_TTS_INVALID_SETTINGS", "Qwen3-TTS 设置不接受查询参数")
        doc = await service.update(body)
        payload = json_wire_bytes(doc)
        tag = express_weak_etag(payload)
        return OperationResult(
            data=doc,
            status_code=200,
            headers={
                "ETag": tag,
                "Vary": "Accept-Encoding",
                "Content-Type": "application/json; charset=utf-8",
                "Content-Length": str(len(payload)),
            },
            raw_body=payload,
        )
