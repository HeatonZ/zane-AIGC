"""Package-scoped Streamable HTTP MCP router exposing user-facing scene package tools and state resources."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
import json
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from backend.core.errors import ApiError, redact_error_text, request_id_from
from backend.core.logging import log
from backend.core.security import Principal, RequestContext
from backend.domains.packages.input_validation import safe_package_error_details
from backend.domains.packages.models import CodePackageSummary

from .mcp import (
    PROTOCOL_VERSION,
    _jsonrpc_err,
    _jsonrpc_ok,
    _read_message,
    _tool_text_result,
)
from .package_mcp_dispatch import (
    _dispatch_base_tool_call,
    _dispatch_tool_call,
)
from .package_mcp_helpers import (
    _ASSET_MEDIA_URL_RE,
    _MAX_MCP_UPLOAD_BYTES,
    _MAX_MCP_VIEW_IMAGE_BYTES,
    _RUN_MEDIA_URL_RE,
    _ensure_package_mcp_enabled,
    _list_accessible_mcp_packages,
    _read_asset_image_payload,
    _read_run_image_payload,
    _resolve_default_package_id,
    _run_result_envelope,
    _tool_run_result,
    _upload_mcp_media,
    _wait_for_package_run,
)
from .package_mcp_projection import (
    _ProjectedAction,
    _ProjectedResource,
    _RESERVED_TOOL_NAMES,
    _TOOL_NAME_RE,
    _project_package_actions,
    _project_package_resources,
    _sanitize_tool_name,
)
from .package_mcp_tools import (
    _MEDIA_INPUT_TYPES,
    _auxiliary_tool_definitions,
    _base_tool_definitions,
    _build_action_schema,
    _field_to_json_schema,
    _format_billable_desc,
    _package_has_media_inputs,
    _planned_credits_float,
)

if TYPE_CHECKING:
    from backend.domains.assets.service import AssetService
    from backend.domains.credits.service import CreditService
    from backend.domains.packages.service import CodePackageService
    from backend.domains.runs.service import RunService


def create_package_mcp_router(
    package_service: CodePackageService,
    resolve_context: Callable[[Request], Awaitable[RequestContext]],
    *,
    run_service: RunService | None = None,
    credit_service: CreditService | None = None,
    asset_service: AssetService | None = None,
    release_id: str = "1.0.0",
    mount_root_mcp: bool = False,
) -> APIRouter:
    """Create base + package-scoped Streamable HTTP MCP router for end-users and external agents."""
    router = APIRouter()

    def base_tools() -> list[dict[str, Any]]:
        return _base_tool_definitions(
            has_credits=credit_service is not None,
            has_assets=asset_service is not None,
            has_runs=run_service is not None,
        )

    def package_tools(pkg: CodePackageSummary, actions: list[_ProjectedAction] | None = None) -> list[dict[str, Any]]:
        action_tools = [
            {
                "name": act.tool_name,
                "description": act.description,
                "inputSchema": act.input_schema,
                "annotations": {"readOnlyHint": act.read_only, "idempotentHint": not act.billable},
            }
            for act in (actions if actions is not None else _project_package_actions(pkg))
        ]
        return [*action_tools, *_auxiliary_tool_definitions(
            pkg,
            has_credits=credit_service is not None,
            has_assets=asset_service is not None,
            has_runs=run_service is not None,
        )]

    async def collect_package_contract() -> dict[str, list[dict[str, Any]]]:
        # The injected service owns this generation's loaded manifests and effective
        # summaries (including presentation repair/config). Never re-read the live
        # source checkout or import the globally current projection in the host.
        packages = (await package_service.list_admin_packages()).packages
        catalogs: dict[str, list[dict[str, Any]]] = {}
        for pkg in packages:
            key = f"package:{pkg.packageId}"
            if key in catalogs:
                raise ValueError("duplicate package in MCP contract catalog")
            # Pin even disabled packages: enabling one later must not reveal drift.
            catalogs[key] = package_tools(pkg)
        return catalogs

    async def collect_root_contract() -> dict[str, list[dict[str, Any]]]:
        # Root can resolve to base or any sole accessible package. Empty package
        # lists must still check the base tools and optional service wiring.
        return {"base": base_tools(), **await collect_package_contract()}

    async def _handle_base_mcp(request: Request, ctx: RequestContext, rid: str) -> JSONResponse:
        assert ctx.principal is not None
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
            "base_mcp.request",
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
                    "serverInfo": {"name": "zane-base-mcp", "version": release_id},
                },
                rid,
            )

        if method == "notifications/initialized":
            return _jsonrpc_ok(rpc_id, {}, rid)

        if method == "tools/list":
            return _jsonrpc_ok(
                rpc_id,
                {
                    "tools": base_tools()
                },
                rid,
            )

        if method == "resources/list":
            return _jsonrpc_ok(
                rpc_id,
                {
                    "resources": [
                        {
                            "uri": "zane://packages",
                            "name": "可用场景包目录",
                            "description": "列出当前账号已授权的场景包及其专属 MCP 接入路径（/mcp/packages/{package_id}）。",
                            "mimeType": "application/json",
                        }
                    ]
                },
                rid,
            )

        if method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str):
                return _jsonrpc_err(rpc_id, -32602, "uri must be a string", rid)
            if uri != "zane://packages":
                return _jsonrpc_err(rpc_id, -32004, f"请求的资源不存在: {uri}", rid)
            packages = await _list_accessible_mcp_packages(package_service, ctx.principal)
            return _jsonrpc_ok(
                rpc_id,
                {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "application/json",
                            "text": json.dumps({"packages": packages}, ensure_ascii=False, indent=2),
                        }
                    ]
                },
                rid,
            )

        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(tool_name, str) or not isinstance(arguments, dict):
                return _jsonrpc_err(rpc_id, -32602, "tools/call requires name and object arguments", rid)
            try:
                data, extra_content = await _dispatch_base_tool_call(
                    tool_name=tool_name,
                    arguments=arguments,
                    principal=ctx.principal,
                    package_service=package_service,
                    run_service=run_service,
                    credit_service=credit_service,
                    asset_service=asset_service,
                )
                result = _tool_run_result(data, extra_content, rid)
                return _jsonrpc_ok(rpc_id, result, rid)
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
                                **({"details": safe_package_error_details(err.code, err.details)}
                                   if safe_package_error_details(err.code, err.details) else {}),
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

    async def _handle_package_mcp(request: Request, explicit_package_id: str | None) -> JSONResponse:
        rid = request_id_from(request)
        ctx = await resolve_context(request)

        if ctx.principal is None:
            raise ApiError(401, "AUTH_REQUIRED", "访问场景包 MCP 需要有效凭证")
        if not ctx.principal.enabled:
            raise ApiError(401, "ACCOUNT_DISABLED", "账号已停用")
        if ctx.public_user_only and ctx.principal.role == "admin":
            raise ApiError(403, "PUBLIC_USER_ONLY", "公共用户入口禁止使用管理员凭证")

        if explicit_package_id is None:
            default_pkg_id = await _resolve_default_package_id(package_service, ctx.principal)
            if default_pkg_id is None:
                return await _handle_base_mcp(request, ctx, rid)
            package_id = default_pkg_id
        else:
            package_id = explicit_package_id
        pkg = await package_service.get_authorized_package_summary(ctx.principal, package_id)
        _ensure_package_mcp_enabled(pkg)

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
            "package_mcp.request",
            requestId=rid,
            packageId=pkg.packageId,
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
                    "serverInfo": {
                        "name": f"zane-package-{pkg.packageId}",
                        "version": pkg.version,
                    },
                },
                rid,
            )

        if method == "notifications/initialized":
            return _jsonrpc_ok(rpc_id, {}, rid)

        actions = _project_package_actions(pkg)
        dispatch_actions = _project_package_actions(pkg, include_retired=True)
        actions_by_name = {a.tool_name: a for a in dispatch_actions}
        resources = _project_package_resources(pkg)
        resources_by_uri = {r.uri: r for r in resources}
        if method == "tools/list":
            return _jsonrpc_ok(rpc_id, {"tools": package_tools(pkg, actions)}, rid)

        if method == "resources/list":
            return _jsonrpc_ok(
                rpc_id,
                {
                    "resources": [
                        {
                            "uri": r.uri,
                            "name": r.name,
                            "description": r.description,
                            "mimeType": r.mime_type,
                        }
                        for r in resources
                    ]
                },
                rid,
            )

        if method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str):
                return _jsonrpc_err(rpc_id, -32602, "uri must be a string", rid)
            res = resources_by_uri.get(uri)
            if res is None:
                return _jsonrpc_err(rpc_id, -32004, f"请求的场景包资源不存在: {uri}", rid)
            if res.kind == "info":
                info_doc = {
                    "packageId": pkg.packageId,
                    "title": pkg.title,
                    "version": pkg.version,
                    "summary": pkg.summary,
                    "description": pkg.description,
                    "pricing": pkg.pricing,
                    "tools": [a.tool_name for a in actions],
                    "inputs": pkg.inputs,
                }
                text = json.dumps(info_doc, ensure_ascii=False, indent=2)
                return _jsonrpc_ok(
                    rpc_id,
                    {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]},
                    rid,
                )
            assert res.state_key is not None
            try:
                kv = await package_service.read_self_store(ctx.principal, pkg.packageId, res.state_key)
                state_doc = {
                    "packageId": pkg.packageId,
                    "key": kv.key,
                    "initialized": True,
                    "revision": kv.revision,
                    "updatedAt": kv.updatedAt,
                    "value": kv.value,
                }
            except ApiError as err:
                if err.status_code == 404:
                    state_doc = {
                        "packageId": pkg.packageId,
                        "key": res.state_key,
                        "initialized": False,
                        "revision": 0,
                        "value": None,
                    }
                else:
                    return _jsonrpc_err(rpc_id, -32000, err.message, rid)
            return _jsonrpc_ok(
                rpc_id,
                {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "application/json",
                            "text": json.dumps(state_doc, ensure_ascii=False, indent=2),
                        }
                    ]
                },
                rid,
            )

        if method == "tools/call":
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(tool_name, str) or not isinstance(arguments, dict):
                return _jsonrpc_err(rpc_id, -32602, "tools/call requires name and object arguments", rid)
            try:
                data, extra_content = await _dispatch_tool_call(
                    tool_name=tool_name,
                    arguments=arguments,
                    pkg=pkg,
                    actions_by_name=actions_by_name,
                    principal=ctx.principal,
                    package_service=package_service,
                    run_service=run_service,
                    credit_service=credit_service,
                    asset_service=asset_service,
                )
                result = _tool_run_result(data, extra_content, rid)
                return _jsonrpc_ok(rpc_id, result, rid)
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
                                **({"details": safe_package_error_details(err.code, err.details)}
                                   if safe_package_error_details(err.code, err.details) else {}),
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

    @router.api_route("/mcp/packages/{package_id}", methods=["GET", "DELETE"], include_in_schema=False)
    async def package_mcp_method_not_allowed(request: Request, package_id: str) -> JSONResponse:
        rid = request_id_from(request)
        return JSONResponse(
            status_code=405,
            content={
                "error": f"Streamable HTTP /mcp/packages/{package_id} 仅支持 POST",
                "code": "METHOD_NOT_ALLOWED",
                "requestId": rid,
            },
            headers={"Allow": "POST", "X-Request-ID": rid, "Cache-Control": "no-store"},
        )

    package_mcp_method_not_allowed.__mcp_route__ = True

    @router.post("/mcp/packages/{package_id}", include_in_schema=False)
    async def package_mcp_post(request: Request, package_id: str) -> JSONResponse:
        return await _handle_package_mcp(request, package_id)

    package_mcp_post.__mcp_contract__ = collect_package_contract

    if mount_root_mcp:

        @router.api_route("/mcp", methods=["GET", "DELETE"], include_in_schema=False)
        async def root_package_mcp_method_not_allowed(request: Request) -> JSONResponse:
            rid = request_id_from(request)
            return JSONResponse(
                status_code=405,
                content={"error": "Streamable HTTP /mcp 仅支持 POST", "code": "METHOD_NOT_ALLOWED", "requestId": rid},
                headers={"Allow": "POST", "X-Request-ID": rid, "Cache-Control": "no-store"},
            )

        root_package_mcp_method_not_allowed.__mcp_route__ = True

        @router.post("/mcp", include_in_schema=False)
        async def root_package_mcp_post(request: Request) -> JSONResponse:
            return await _handle_package_mcp(request, None)

        root_package_mcp_post.__mcp_contract__ = collect_root_contract

    return router
