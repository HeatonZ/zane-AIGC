"""MCP tool call dispatchers for package actions and platform base tools."""
from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.packages.models import (
    CodePackageSummary,
    SelfPackagePrepareRequest,
    StartPackageRunRequest,
)

from .mcp import _tool_text_result
from .package_mcp_helpers import (
    _ensure_package_mcp_enabled,
    _list_accessible_mcp_packages,
    _read_asset_image_payload,
    _read_run_image_payload,
    _resolve_default_package_id,
    _tool_run_result,
    _upload_mcp_media,
    _wait_for_package_run,
)
from .package_mcp_projection import (
    _ProjectedAction,
    _project_package_actions,
)
from .package_mcp_tools import _package_has_media_inputs

if TYPE_CHECKING:
    from backend.domains.assets.service import AssetService
    from backend.domains.credits.service import CreditService
    from backend.domains.packages.service import CodePackageService
    from backend.domains.runs.service import RunService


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
