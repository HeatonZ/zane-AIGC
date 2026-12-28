"""Package-scoped Streamable HTTP MCP router exposing user-facing scene package tools and state resources."""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
import json
import re
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from backend.core.errors import ApiError, redact_error_text, request_id_from
from backend.domains.packages.input_validation import safe_package_error_details
from backend.core.logging import log
from backend.core.security import Principal, RequestContext
from backend.domains.packages.models import (
    CodePackageSummary,
    SelfPackagePrepareRequest,
    StartPackageRunRequest,
)

from .mcp import (
    PROTOCOL_VERSION,
    _jsonrpc_err,
    _jsonrpc_ok,
    _read_message,
    _tool_text_result,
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


_MAX_MCP_UPLOAD_BYTES = 8 * 1024 * 1024
_MAX_MCP_VIEW_IMAGE_BYTES = 4 * 1024 * 1024
_RUN_MEDIA_URL_RE = re.compile(r"^/api/v1/self/runs/([^/]+)/media/([^/?#]+)$")
_ASSET_MEDIA_URL_RE = re.compile(r"^/api/v1/(?:self/)?assets/([^/]+)/versions/(\d+)/media(?:\?.*)?$")


def _ensure_package_mcp_enabled(pkg: CodePackageSummary) -> None:
    mcp_cfg = pkg.mcp if isinstance(pkg.mcp, dict) else {}
    if mcp_cfg.get("enabled") is False:
        raise ApiError(404, "PACKAGE_MCP_DISABLED", f"该场景包未启用 MCP 服务: {pkg.packageId}")


def _run_result_envelope(data: dict[str, Any], rid: str) -> tuple[dict[str, Any], bool]:
    """Map single-run tool payloads to MCP envelopes.

    - Non-cancel business failure (`status == "failed"`): `ok: false`, `isError: true`,
      with top-level `error: {code, message}` and original `data` preserved.
    - Cancelled runs: treated as an explicit cancellation outcome rather than an
      execution exception (`ok: true`, `isError: false`, `cancelled: true`, `error`).
    - `completed` and async accept states (`running`/`queued`) stay `ok: true`, `isError: false`.
    """
    status = data.get("status")
    if "packageRunId" not in data or not isinstance(status, str):
        return {"ok": True, "data": data, "requestId": rid}, False
    snapshot = data.get("snapshot") if isinstance(data.get("snapshot"), dict) else {}
    raw_error = snapshot.get("error") if isinstance(snapshot.get("error"), dict) else {}
    raw_code = raw_error.get("code")
    code = raw_code.strip() if isinstance(raw_code, str) and raw_code.strip() else None
    raw_message = raw_error.get("message")
    message = raw_message if isinstance(raw_message, str) and raw_message.strip() else None

    is_cancelled = (
        status == "cancelled"
        or code == "PACKAGE_RUN_CANCELLED"
        or (
            status == "failed"
            and not raw_error
            and bool(data.get("cancelReason") or snapshot.get("cancelReason"))
        )
    )
    if is_cancelled:
        return (
            {
                "ok": True,
                "cancelled": True,
                "error": {
                    "code": code or "PACKAGE_RUN_CANCELLED",
                    "message": message or "场景包运行已取消",
                },
                "data": data,
                "requestId": rid,
            },
            False,
        )

    if status == "failed":
        return (
            {
                "ok": False,
                "error": {
                    "code": code or "PACKAGE_EXECUTION_FAILED",
                    "message": message or "场景包运行失败",
                    **({"details": safe_package_error_details(code, raw_error.get("details")),
                        "outcome": "failed", "recovery": "check_package_executor"}
                       if code == "PACKAGE_OUTPUT_INVALID" else {}),
                },
                "data": data,
                "requestId": rid,
            },
            True,
        )

    return {"ok": True, "data": data, "requestId": rid}, False


def _tool_run_result(
    data: dict[str, Any],
    extra_content: list[dict[str, Any]],
    rid: str,
) -> dict[str, Any]:
    payload, is_error = _run_result_envelope(data, rid)
    result = _tool_text_result(payload, is_error=is_error)
    if extra_content:
        result["content"].extend(extra_content)
    return result


async def _resolve_default_package_id(
    package_service: CodePackageService, principal: Principal
) -> str | None:
    if principal.role != "admin":
        if len(principal.package_ids) == 1:
            return principal.package_ids[0]
        if not principal.package_ids:
            return None
        own = await package_service.list_self_packages(principal)
        if len(own.packages) == 1:
            return own.packages[0].packageId
        return None
    own = await package_service.list_self_packages(principal)
    if len(own.packages) == 1:
        return own.packages[0].packageId
    return None


async def _list_accessible_mcp_packages(
    package_service: CodePackageService, principal: Principal
) -> list[dict[str, Any]]:
    own = await package_service.list_self_packages(principal)
    items: list[dict[str, Any]] = []
    for pkg in own.packages:
        mcp_cfg = pkg.mcp if isinstance(pkg.mcp, dict) else {}
        if mcp_cfg.get("enabled") is False:
            continue
        actions = _project_package_actions(pkg)
        items.append(
            {
                "packageId": pkg.packageId,
                "title": pkg.title,
                "version": pkg.version,
                "summary": pkg.summary,
                "mcpPath": f"/mcp/packages/{pkg.packageId}",
                "tools": [act.tool_name for act in actions],
            }
        )
    return items


async def _wait_for_package_run(
    *,
    run_id: str,
    timeout_seconds: int,
    expected_package_id: str | None,
    principal: Principal,
    package_service: CodePackageService,
) -> dict[str, Any]:
    timeout_s = max(1, min(30, int(timeout_seconds)))
    deadline = time.monotonic() + timeout_s
    while True:
        detail = await package_service.get_self_run_by_id(principal, run_id)
        if expected_package_id is not None and detail.packageId != expected_package_id:
            raise ApiError(404, "OBJECT_NOT_FOUND", "当前场景包下不存在该运行记录")
        if detail.status not in ("queued", "running"):
            outputs = await package_service.get_self_run_outputs(principal, run_id)
            return {
                **detail.model_dump(mode="json"),
                "timedOut": False,
                "mediaOutputs": [item.model_dump(mode="json") for item in outputs.items],
            }
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            outputs = await package_service.get_self_run_outputs(principal, run_id)
            return {
                **detail.model_dump(mode="json"),
                "timedOut": True,
                "mediaOutputs": [item.model_dump(mode="json") for item in outputs.items],
            }
        await asyncio.sleep(min(1.0, remaining))


async def _read_asset_image_payload(
    *,
    asset_id: str,
    version: int,
    principal: Principal,
    asset_service: AssetService,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    media = await asset_service.read_version_media_bytes(
        asset_id,
        version,
        expected_kind="image",
        principal=principal,
        max_bytes=_MAX_MCP_VIEW_IMAGE_BYTES,
    )
    return (
        {
            "assetId": media.asset_id,
            "version": media.version,
            "filename": media.filename,
            "mimeType": media.mime_type,
            "byteLength": len(media.content),
            "url": f"/api/v1/assets/{media.asset_id}/versions/{media.version}/media",
        },
        [
            {
                "type": "image",
                "data": base64.b64encode(media.content).decode("ascii"),
                "mimeType": media.mime_type,
            }
        ],
    )


async def _read_run_image_payload(
    *,
    run_id: str,
    media_index: int,
    expected_package_id: str | None,
    principal: Principal,
    package_service: CodePackageService,
    run_service: RunService,
    asset_service: AssetService | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    detail = await package_service.get_self_run_by_id(principal, run_id)
    if expected_package_id is not None and detail.packageId != expected_package_id:
        raise ApiError(404, "OBJECT_NOT_FOUND", "当前场景包下不存在该运行记录")
    outputs = await package_service.get_self_run_outputs(principal, run_id)
    image_items = [m for group in outputs.items for m in group.media if m.kind == "image"]
    if not image_items:
        raise ApiError(404, "RUN_IMAGE_NOT_FOUND", "该运行暂无可查看的图片产物")
    if media_index >= len(image_items):
        raise ApiError(
            404,
            "RUN_IMAGE_NOT_FOUND",
            f"图片索引越界（共 {len(image_items)} 张，索引范围 0–{len(image_items) - 1}）",
        )
    target_item = image_items[media_index]
    asset_match = _ASSET_MEDIA_URL_RE.match(target_item.url)
    if asset_match is not None and asset_service is not None:
        meta, blocks = await _read_asset_image_payload(
            asset_id=unquote(asset_match.group(1)),
            version=int(asset_match.group(2)),
            principal=principal,
            asset_service=asset_service,
        )
        return (
            {
                "packageId": detail.packageId,
                "packageRunId": detail.packageRunId,
                "mediaIndex": media_index,
                "totalImages": len(image_items),
                **meta,
            },
            blocks,
        )
    match = _RUN_MEDIA_URL_RE.match(target_item.url)
    if match is None:
        raise ApiError(400, "UNSUPPORTED_MEDIA_URL", "该图片产物不支持直接读取")
    child_run_id = match.group(1)
    filename = unquote(match.group(2))
    op_res = await run_service.read_run_media(
        child_run_id,
        filename,
        owner_scope=None if principal.role == "admin" else principal.user_id,
    )
    raw = op_res.raw_body or b""
    mime_type = str(op_res.media_type or "application/octet-stream")
    if not mime_type.startswith("image/"):
        raise ApiError(400, "NOT_AN_IMAGE", "目标产物不是图片类型")
    if not raw or len(raw) > _MAX_MCP_VIEW_IMAGE_BYTES:
        raise ApiError(
            413,
            "IMAGE_TOO_LARGE",
            "图片超过 4 MiB MCP 预览上限，请使用 mediaOutputs 中的下载链接查看",
        )
    return (
        {
            "packageId": detail.packageId,
            "packageRunId": detail.packageRunId,
            "mediaIndex": media_index,
            "totalImages": len(image_items),
            "url": target_item.url,
            "mimeType": mime_type,
            "byteLength": len(raw),
        },
        [
            {
                "type": "image",
                "data": base64.b64encode(raw).decode("ascii"),
                "mimeType": mime_type,
            }
        ],
    )


async def _upload_mcp_media(
    *,
    arguments: dict[str, Any],
    project: str,
    principal: Principal,
    asset_service: AssetService,
) -> dict[str, Any]:
    file_name = arguments.get("fileName")
    content_b64 = arguments.get("contentBase64")
    if not isinstance(file_name, str) or not file_name.strip():
        raise ApiError(400, "INVALID_REQUEST", "fileName 必须为非空字符串")
    if not isinstance(content_b64, str) or not content_b64.strip():
        raise ApiError(400, "INVALID_REQUEST", "contentBase64 必须为非空字符串")
    kind = str(arguments.get("kind") or "image")
    if kind not in ("image", "audio", "video"):
        raise ApiError(400, "INVALID_REQUEST", "kind 必须为 image / audio / video")
    try:
        raw_bytes = base64.b64decode(content_b64, validate=True)
    except (ValueError, TypeError) as exc:
        raise ApiError(400, "INVALID_REQUEST", "contentBase64 不是合法的 Base64 编码") from exc
    if not raw_bytes or len(raw_bytes) > _MAX_MCP_UPLOAD_BYTES:
        raise ApiError(400, "INVALID_REQUEST", "上传文件为空或超过 8 MiB 限制")
    create_id = arguments.get("createId")
    asset_id = create_id.strip() if isinstance(create_id, str) and create_id.strip() else f"mcp-{uuid.uuid4().hex[:16]}"
    name = arguments.get("name")
    if name is not None and not isinstance(name, str):
        raise ApiError(400, "INVALID_REQUEST", "name 必须为字符串")
    uploaded = await asset_service.upload_asset(
        raw_bytes=raw_bytes,
        raw_filename_header=file_name.strip(),
        asset_id=asset_id,
        name=name.strip() if isinstance(name, str) and name.strip() else file_name.strip(),
        kind=kind,
        project=project,
        owner_user_id=principal.user_id,
        expected_revision=None,
        enforce_quota=principal.role != "admin",
        quota_key=principal.user_id if principal.role != "admin" else None,
    )
    return uploaded.model_dump(mode="json")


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
                "annotations": {"readOnlyHint": act.read_only, "idempotentHint": True},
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


async def _dispatch_tool_call(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    pkg: CodePackageSummary,
    actions_by_name: dict[str, _ProjectedAction],
    principal: Principal,
    package_service: CodePackageService,
    run_service: RunService | None,
    credit_service: CreditService | None,
    asset_service: AssetService | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if tool_name in actions_by_name:
        act = actions_by_name[tool_name]
        allowed_set = set(act.allowed_fields) | {"clientRequestId", "asyncMode"}
        unknown = [k for k in arguments if k not in allowed_set]
        if unknown:
            raise ApiError(400, "INVALID_REQUEST", f"不支持的参数字段: {', '.join(unknown)}")
        # Manifest input contract (required/type/enum/bounds) is enforced once inside
        # PackageService.start_run with enforce_input_contract=True, so MCP and HTTP report
        # the same PACKAGE_INPUT_INVALID envelope; this layer keeps only the tool-scoped
        # unknown-key rejection above.
        client_req_id = arguments.get("clientRequestId")
        if client_req_id is not None and (not isinstance(client_req_id, str) or not client_req_id.strip() or len(client_req_id) > 128):
            raise ApiError(400, "INVALID_REQUEST", "clientRequestId 必须为 1–128 字符的非空字符串")
        async_mode = arguments.get("asyncMode", False)
        if not isinstance(async_mode, bool):
            raise ApiError(400, "INVALID_REQUEST", "asyncMode 必须为布尔值")
        inputs = {k: arguments[k] for k in act.allowed_fields if k in arguments}
        if act.action is not None and any(
            isinstance(f, dict) and f.get("key") == "action" for f in pkg.inputs
        ):
            inputs["action"] = act.action
        req = StartPackageRunRequest(
            packageRunId=client_req_id.strip() if isinstance(client_req_id, str) else "",
            inputs=inputs,
            action=act.action,
            asyncMode=async_mode,
        )
        res = await package_service.start_run(
            pkg.packageId,
            req,
            principal=principal,
            enforce_package_acl=True,
            enforce_input_contract=True,
        )
        return res.model_dump(mode="json"), []

    if tool_name == "get_run_status":
        run_id = arguments.get("packageRunId")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ApiError(400, "INVALID_REQUEST", "缺少参数 packageRunId")
        detail = await package_service.get_self_run_by_id(principal, run_id.strip())
        if detail.packageId != pkg.packageId:
            raise ApiError(404, "OBJECT_NOT_FOUND", "当前场景包下不存在该运行记录")
        outputs = await package_service.get_self_run_outputs(principal, run_id.strip())
        return {
            **detail.model_dump(mode="json"),
            "mediaOutputs": [item.model_dump(mode="json") for item in outputs.items],
        }, []

    if tool_name == "cancel_run":
        run_id = arguments.get("packageRunId")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ApiError(400, "INVALID_REQUEST", "缺少参数 packageRunId")
        reason = arguments.get("reason", "mcp_cancelled")
        if not isinstance(reason, str):
            raise ApiError(400, "INVALID_REQUEST", "reason 必须为字符串")
        cancelled = await package_service.cancel_run(
            pkg.packageId,
            run_id.strip(),
            principal=principal,
            owner_scope=principal.user_id,
            reason=reason,
        )
        return cancelled.model_dump(mode="json"), []

    if tool_name == "wait_run":
        run_id = arguments.get("packageRunId")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ApiError(400, "INVALID_REQUEST", "缺少参数 packageRunId")
        timeout_seconds = arguments.get("timeoutSeconds", 20)
        if not isinstance(timeout_seconds, int) or isinstance(timeout_seconds, bool) or not (1 <= timeout_seconds <= 30):
            raise ApiError(400, "INVALID_REQUEST", "timeoutSeconds 必须为 1–30 的整数")
        return (
            await _wait_for_package_run(
                run_id=run_id.strip(),
                timeout_seconds=timeout_seconds,
                expected_package_id=pkg.packageId,
                principal=principal,
                package_service=package_service,
            ),
            [],
        )

    if tool_name == "view_run_image" and run_service is not None:
        run_id = arguments.get("packageRunId")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ApiError(400, "INVALID_REQUEST", "缺少参数 packageRunId")
        media_index = arguments.get("mediaIndex", 0)
        if not isinstance(media_index, int) or isinstance(media_index, bool) or media_index < 0:
            raise ApiError(400, "INVALID_REQUEST", "mediaIndex 必须为非负整数")
        return await _read_run_image_payload(
            run_id=run_id.strip(),
            media_index=media_index,
            expected_package_id=pkg.packageId,
            principal=principal,
            package_service=package_service,
            run_service=run_service,
            asset_service=asset_service,
        )

    if tool_name == "view_asset_image" and asset_service is not None:
        asset_id = arguments.get("assetId")
        if not isinstance(asset_id, str) or not asset_id.strip():
            raise ApiError(400, "INVALID_REQUEST", "缺少参数 assetId")
        version = arguments.get("version", 1)
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ApiError(400, "INVALID_REQUEST", "version 必须为正整数")
        return await _read_asset_image_payload(
            asset_id=asset_id.strip(),
            version=version,
            principal=principal,
            asset_service=asset_service,
        )

    if tool_name == "list_runs":
        status = arguments.get("status")
        if status is not None and not isinstance(status, str):
            raise ApiError(400, "INVALID_REQUEST", "status 必须为字符串")
        limit = arguments.get("limit", 20)
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise ApiError(400, "INVALID_REQUEST", "limit 必须为整数")
        cursor = arguments.get("cursor")
        if cursor is not None and not isinstance(cursor, str):
            raise ApiError(400, "INVALID_REQUEST", "cursor 必须为字符串")
        page = await package_service.list_runs(
            pkg.packageId,
            principal=principal,
            owner_scope=principal.user_id,
            status=status,
            limit=limit,
            cursor=cursor,
        )
        return page.model_dump(mode="json"), []

    if tool_name == "estimate_cost":
        raw_vals = arguments.get("inputValues")
        if raw_vals is not None and not isinstance(raw_vals, dict):
            raise ApiError(400, "INVALID_REQUEST", "inputValues 必须为对象")
        prep = await package_service.prepare_self_package(
            principal,
            pkg.packageId,
            SelfPackagePrepareRequest(inputValues=raw_vals or {}),
        )
        return prep.model_dump(mode="json"), []

    if tool_name == "get_account_credits" and credit_service is not None:
        bal = await credit_service.balance(principal.user_id)
        if principal.role == "admin":
            bal = bal.model_copy(update={"unlimited": True})
        return bal.model_dump(mode="json"), []

    if tool_name == "upload_media" and asset_service is not None and _package_has_media_inputs(pkg):
        return (
            await _upload_mcp_media(
                arguments=arguments,
                project=f"pkg:{pkg.packageId}",
                principal=principal,
                asset_service=asset_service,
            ),
            [],
        )

    raise ApiError(
        404,
        "TOOL_UNAVAILABLE",
        f"当前场景包未开放该工具: {tool_name}",
        outcome="not_executed",
        recovery="check_tool_catalog",
    )


async def _dispatch_base_tool_call(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    principal: Principal,
    package_service: CodePackageService,
    run_service: RunService | None,
    credit_service: CreditService | None,
    asset_service: AssetService | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if tool_name == "get_current_user":
        return {
            "userId": principal.user_id,
            "username": principal.username,
            "role": principal.role,
            "packageIds": list(principal.package_ids),
        }, []

    if tool_name == "list_packages":
        packages = await _list_accessible_mcp_packages(package_service, principal)
        return {"packages": packages}, []

    if tool_name == "get_run_status":
        run_id = arguments.get("packageRunId")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ApiError(400, "INVALID_REQUEST", "缺少参数 packageRunId")
        detail = await package_service.get_self_run_by_id(principal, run_id.strip())
        outputs = await package_service.get_self_run_outputs(principal, run_id.strip())
        return {
            **detail.model_dump(mode="json"),
            "mediaOutputs": [item.model_dump(mode="json") for item in outputs.items],
        }, []

    if tool_name == "cancel_run":
        run_id = arguments.get("packageRunId")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ApiError(400, "INVALID_REQUEST", "缺少参数 packageRunId")
        reason = arguments.get("reason", "mcp_cancelled")
        if not isinstance(reason, str):
            raise ApiError(400, "INVALID_REQUEST", "reason 必须为字符串")
        detail = await package_service.get_self_run_by_id(principal, run_id.strip())
        cancelled = await package_service.cancel_run(
            detail.packageId,
            run_id.strip(),
            principal=principal,
            owner_scope=principal.user_id,
            reason=reason,
        )
        return cancelled.model_dump(mode="json"), []

    if tool_name == "wait_run":
        run_id = arguments.get("packageRunId")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ApiError(400, "INVALID_REQUEST", "缺少参数 packageRunId")
        timeout_seconds = arguments.get("timeoutSeconds", 20)
        if not isinstance(timeout_seconds, int) or isinstance(timeout_seconds, bool) or not (1 <= timeout_seconds <= 30):
            raise ApiError(400, "INVALID_REQUEST", "timeoutSeconds 必须为 1–30 的整数")
        return (
            await _wait_for_package_run(
                run_id=run_id.strip(),
                timeout_seconds=timeout_seconds,
                expected_package_id=None,
                principal=principal,
                package_service=package_service,
            ),
            [],
        )

    if tool_name == "view_run_image" and run_service is not None:
        run_id = arguments.get("packageRunId")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ApiError(400, "INVALID_REQUEST", "缺少参数 packageRunId")
        media_index = arguments.get("mediaIndex", 0)
        if not isinstance(media_index, int) or isinstance(media_index, bool) or media_index < 0:
            raise ApiError(400, "INVALID_REQUEST", "mediaIndex 必须为非负整数")
        return await _read_run_image_payload(
            run_id=run_id.strip(),
            media_index=media_index,
            expected_package_id=None,
            principal=principal,
            package_service=package_service,
            run_service=run_service,
            asset_service=asset_service,
        )

    if tool_name == "view_asset_image" and asset_service is not None:
        asset_id = arguments.get("assetId")
        if not isinstance(asset_id, str) or not asset_id.strip():
            raise ApiError(400, "INVALID_REQUEST", "缺少参数 assetId")
        version = arguments.get("version", 1)
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ApiError(400, "INVALID_REQUEST", "version 必须为正整数")
        return await _read_asset_image_payload(
            asset_id=asset_id.strip(),
            version=version,
            principal=principal,
            asset_service=asset_service,
        )

    if tool_name == "get_account_credits" and credit_service is not None:
        bal = await credit_service.balance(principal.user_id)
        if principal.role == "admin":
            bal = bal.model_copy(update={"unlimited": True})
        return bal.model_dump(mode="json"), []

    if tool_name == "upload_media" and asset_service is not None:
        return (
            await _upload_mcp_media(
                arguments=arguments,
                project="mcp:base",
                principal=principal,
                asset_service=asset_service,
            ),
            [],
        )

    if tool_name == "list_my_assets" and asset_service is not None:
        kind = arguments.get("kind")
        if kind is not None and not isinstance(kind, str):
            raise ApiError(400, "INVALID_REQUEST", "kind 必须为字符串")
        q = arguments.get("q")
        if q is not None and not isinstance(q, str):
            raise ApiError(400, "INVALID_REQUEST", "q 必须为字符串")
        limit = arguments.get("limit", 20)
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise ApiError(400, "INVALID_REQUEST", "limit 必须为整数")
        cursor = arguments.get("cursor")
        if cursor is not None and not isinstance(cursor, str):
            raise ApiError(400, "INVALID_REQUEST", "cursor 必须为字符串")
        listed = await asset_service.list_assets(
            owner_user_id=principal.user_id,
            kind=kind,
            q=q,
            limit=limit,
            cursor=cursor,
        )
        return listed.model_dump(mode="json"), []

    raise ApiError(
        404,
        "TOOL_UNAVAILABLE",
        f"基础 MCP 未开放该工具: {tool_name}",
        outcome="not_executed",
        recovery="check_tool_catalog",
    )
