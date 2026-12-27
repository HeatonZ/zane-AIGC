"""In-process Streamable HTTP /mcp router calling OperationRegistry handlers directly."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from backend.core.errors import ApiError, redact_error_text, request_id_from
from backend.core.logging import log
from backend.core.security import Principal, RequestContext

from .registry import OperationRegistry, OperationResult, enforce_access, path_parameter_names

PROTOCOL_VERSION = "2025-03-26"
MAX_MCP_BODY_BYTES = 32 * 1024 * 1024  # Also bounds requests without Content-Length.


async def _read_message(request: Request) -> Any:
    try:
        length = int(request.headers.get("content-length", "0"))
    except ValueError:
        raise ApiError(400, "INVALID_REQUEST", "Content-Length 无效") from None
    if length > MAX_MCP_BODY_BYTES:
        raise ApiError(413, "PAYLOAD_TOO_LARGE", "MCP 请求体大小超出限制")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_MCP_BODY_BYTES:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "MCP 请求体大小超出限制")
        body.extend(chunk)
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        raise ApiError(400, "INVALID_JSON", "MCP 请求体必须为合法 JSON") from None


def _guide_directory() -> Path:
    return Path(__file__).resolve().parent / "guide"


def list_guide_resources() -> list[dict[str, str]]:
    """List static Markdown guide documents without importing code-embedded strings."""
    guide_dir = _guide_directory()
    if not guide_dir.is_dir():
        return []
    resources: list[dict[str, str]] = []
    for file in sorted(guide_dir.glob("*.md"), key=lambda p: p.name):
        resources.append(
            {
                "uri": f"zane://guide/{file.stem}",
                "name": file.stem,
                "mimeType": "text/markdown",
            }
        )
    return resources


def read_guide_resource(uri: str) -> str:
    """Read a whitelisted guide markdown document by URI."""
    prefix = "zane://guide/"
    if not uri.startswith(prefix):
        raise ApiError(404, "OBJECT_NOT_FOUND", "请求的指南资源不存在")
    stem = uri[len(prefix) :]
    if not stem or not all(ch.isalnum() or ch in ("-", "_") for ch in stem):
        raise ApiError(400, "INVALID_REQUEST", "指南资源标识符无效")
    target = (_guide_directory() / f"{stem}.md").resolve()
    if target.parent != _guide_directory().resolve() or not target.is_file():
        raise ApiError(404, "OBJECT_NOT_FOUND", "请求的指南资源不存在")
    return target.read_text(encoding="utf-8")


def _tool_text_result(payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "structuredContent": payload,
        "isError": is_error,
    }


def _jsonrpc_ok(rpc_id: Any, result: Any, request_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=200,
        content={"jsonrpc": "2.0", "id": rpc_id, "result": result},
        headers={"X-Request-ID": request_id, "Cache-Control": "no-store"},
    )


def _jsonrpc_err(rpc_id: Any, code: int, message: str, request_id: str, *, http_status: int = 200) -> JSONResponse:
    return JSONResponse(
        status_code=http_status,
        content={"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}},
        headers={"X-Request-ID": request_id, "Cache-Control": "no-store"},
    )


def create_mcp_router(
    registry: OperationRegistry,
    resolve_context: Callable[[Request], Awaitable[RequestContext]],
    *,
    release_id: str,
    trusted_origin: str | None = None,
    endpoint: str = "/mcp",
    scoped_tools: Callable[[RequestContext], frozenset[str]] | None = None,
) -> APIRouter:
    """Create stateless Streamable HTTP /mcp router wired directly to in-process operations."""
    router = APIRouter()

    def listed_tools(ctx: RequestContext, allowed: frozenset[str] | None) -> list[dict[str, Any]]:
        tools = registry.mcp_tool_definitions(public_user_only=ctx.public_user_only)
        return [tool for tool in tools if tool["name"] in allowed] if allowed is not None else tools

    async def collect_contract() -> dict[str, list[dict[str, Any]]]:
        # Enumerate the supported operator contexts, not environment keys. The
        # same scoped_tools filter runs for real tools/list and this bound reader.
        principal = Principal("contract-probe", "Contract probe", "admin", True)
        if scoped_tools is None:
            return {"tools": listed_tools(RequestContext(request_id="contract-probe", principal=principal), None)}
        catalogs = {}
        for scope in ("admin_safe", "admin_ops"):
            ctx = RequestContext(request_id="contract-probe", principal=principal, episode_operator_scope=scope)
            catalogs[scope] = listed_tools(ctx, scoped_tools(ctx))
        return catalogs

    @router.api_route(endpoint, methods=["GET", "DELETE"], include_in_schema=False)
    async def mcp_method_not_allowed(request: Request) -> JSONResponse:
        rid = request_id_from(request)
        return JSONResponse(
            status_code=405,
            content={"error": "Streamable HTTP /mcp 仅支持 POST", "code": "METHOD_NOT_ALLOWED", "requestId": rid},
            headers={"Allow": "POST", "X-Request-ID": rid, "Cache-Control": "no-store"},
        )

    mcp_method_not_allowed.__mcp_route__ = True

    @router.post(endpoint, include_in_schema=False)
    async def mcp_post(request: Request) -> JSONResponse:
        rid = request_id_from(request)
        ctx = await resolve_context(request)

        if ctx.principal is None:
            raise ApiError(401, "AUTH_REQUIRED", "访问 /mcp 需要有效凭证")
        if not ctx.principal.enabled:
            raise ApiError(401, "ACCOUNT_DISABLED", "账号已停用")
        if ctx.public_user_only and ctx.principal.role == "admin":
            raise ApiError(403, "PUBLIC_USER_ONLY", "公共用户入口禁止使用管理员凭证")

        allowed = scoped_tools(ctx) if scoped_tools else None
        msg = await _read_message(request)
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return _jsonrpc_err(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid JSON-RPC 2.0 request", rid)

        rpc_id = msg.get("id")
        method = msg["method"]
        params = msg.get("params") or {}
        if not isinstance(params, dict):
            return _jsonrpc_err(rpc_id, -32602, "params must be an object", rid)
        log(
            "info",
            "mcp.request",
            requestId=rid,
            rpcMethod=str(method)[:64],
            tool=str(params.get("name"))[:96] if isinstance(params.get("name"), str) else None,
            actorId=ctx.principal.user_id,
            publicEntry=bool(ctx.public_user_only),
        )

        if method == "initialize":
            return _jsonrpc_ok(
                rpc_id,
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": {"name": "zane-aigc-backend", "version": release_id},
                },
                rid,
            )

        if method == "notifications/initialized":
            return _jsonrpc_ok(rpc_id, {}, rid)

        if method == "tools/list":
            return _jsonrpc_ok(rpc_id, {"tools": listed_tools(ctx, allowed)}, rid)

        if method == "resources/list":
            return _jsonrpc_ok(rpc_id, {"resources": list_guide_resources()}, rid)

        if method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str):
                return _jsonrpc_err(rpc_id, -32602, "uri must be a string", rid)
            try:
                text = read_guide_resource(uri)
            except ApiError as err:
                return _jsonrpc_err(rpc_id, -32004, err.message, rid)
            return _jsonrpc_ok(rpc_id, {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": text}]}, rid)

        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(tool_name, str) or not isinstance(arguments, dict):
                return _jsonrpc_err(rpc_id, -32602, "tools/call requires name and object arguments", rid)
            op = registry.get_by_mcp(tool_name)
            if op is None or (allowed is not None and tool_name not in allowed) or (ctx.public_user_only and op.access == "admin"):
                return _jsonrpc_ok(
                    rpc_id,
                    _tool_text_result(
                        {
                            "ok": False,
                            "error": {
                                "code": "TOOL_UNAVAILABLE",
                                "message": f"未开放或不存在的工具: {tool_name}",
                                "outcome": "not_executed",
                                "recovery": "check_tool_catalog",
                            },
                            "requestId": rid,
                        },
                        is_error=True,
                    ),
                    rid,
                )
            try:
                await enforce_access(op, ctx, trusted_origin=trusted_origin)
                path_names = path_parameter_names(op.path)
                call_args = dict(arguments)
                extracted_params: dict[str, str] = {}
                for pname in path_names:
                    val = call_args.pop(pname, None)
                    if not isinstance(val, str) or not val:
                        raise ApiError(400, "INVALID_REQUEST", f"缺少路径参数 {pname}")
                    extracted_params[pname] = val
                query_items = (
                    tuple(
                        (k, str(v).lower() if isinstance(v, bool) else str(v))
                        for k, v in call_args.items()
                        if v is not None and not isinstance(v, (dict, list))
                    )
                    if op.mcp_input_model is None
                    else ()
                )
                # MCP tools/call is a JSON-RPC invocation and expects a structured
                # result. A transport-level Accept: text/event-stream (standard for
                # MCP Streamable HTTP clients) must not steer an operation into its
                # HTTP SSE branch. Explicit stream requests via format=delta-v1 in
                # arguments are preserved through query_params.
                call_ctx = replace(
                    ctx,
                    method=op.method,
                    path_params=extracted_params,
                    query_params=query_items,
                    accept_header=None,
                )
                if op.mcp_input_model is not None:
                    validated_body = op.mcp_input_model.model_validate(call_args)
                    raw_result = await op.handler(call_ctx, validated_body)
                else:
                    raw_result = await op.handler(call_ctx)
                payload = raw_result.data if isinstance(raw_result, OperationResult) else raw_result
                data = (
                    op.response_model.model_validate(payload).model_dump(mode="json")
                    if not isinstance(payload, op.response_model)
                    else payload.model_dump(mode="json")
                )
                return _jsonrpc_ok(rpc_id, _tool_text_result({"ok": True, "data": data, "requestId": rid}), rid)
            except ApiError as err:
                msg_text = redact_error_text(err.message) if ctx.public_user_only else err.message
                return _jsonrpc_ok(
                    rpc_id,
                    _tool_text_result(
                        {
                            "ok": False,
                            "error": {
                                "code": err.code,
                                "message": msg_text,
                                "outcome": err.outcome or "rejected",
                                "recovery": err.recovery or "fix_and_retry",
                            },
                            "requestId": rid,
                        },
                        is_error=True,
                    ),
                    rid,
                )
            except ValidationError:
                return _jsonrpc_ok(
                    rpc_id,
                    _tool_text_result(
                        {
                            "ok": False,
                            "error": {
                                "code": "INVALID_REQUEST",
                                "message": "工具参数校验失败",
                                "outcome": "not_executed",
                                "recovery": "fix_arguments",
                            },
                            "requestId": rid,
                        },
                        is_error=True,
                    ),
                    rid,
                )

        return _jsonrpc_err(rpc_id, -32601, f"Method not found: {method}", rid)

    mcp_post.__mcp_contract__ = collect_contract
    return router
