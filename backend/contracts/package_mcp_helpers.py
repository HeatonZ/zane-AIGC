"""Runtime envelope, media I/O, and package resolution helpers for package_mcp."""
from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote
import uuid

from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.packages.input_validation import safe_package_error_details
from backend.domains.packages.models import CodePackageSummary

from .mcp import _tool_text_result
from .package_mcp_projection import _project_package_actions

if TYPE_CHECKING:
    from backend.domains.assets.service import AssetService
    from backend.domains.packages.service import CodePackageService
    from backend.domains.runs.service import RunService


# Base64 expands payloads by 4/3, so 20 MiB raw fits safely inside MAX_MCP_BODY_BYTES (32 MiB)
# while allowing full ~2-3 min 48 kHz mono PCM WAV narration uploads.
_MAX_MCP_UPLOAD_BYTES = 20 * 1024 * 1024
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
        raise ApiError(400, "INVALID_REQUEST", "上传文件为空或超过 20 MiB 限制")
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
