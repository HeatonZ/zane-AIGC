"""Package-scoped Streamable HTTP MCP router exposing user-facing scene package tools and state resources."""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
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
from backend.core.logging import log
from backend.core.security import Principal, RequestContext
from backend.domains.credits.units import from_units, to_units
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

if TYPE_CHECKING:
    from backend.domains.assets.service import AssetService
    from backend.domains.credits.service import CreditService
    from backend.domains.packages.service import CodePackageService
    from backend.domains.runs.service import RunService

_TOOL_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")
_MEDIA_INPUT_TYPES = frozenset({"image_list", "audio_list", "video_list"})
_RESERVED_TOOL_NAMES = frozenset(
    {
        "get_run_status",
        "wait_run",
        "cancel_run",
        "list_runs",
        "estimate_cost",
        "get_account_credits",
        "upload_media",
        "view_run_image",
        "view_asset_image",
    }
)
_MAX_MCP_UPLOAD_BYTES = 8 * 1024 * 1024
_MAX_MCP_VIEW_IMAGE_BYTES = 4 * 1024 * 1024
_RUN_MEDIA_URL_RE = re.compile(r"^/api/v1/self/runs/([^/]+)/media/([^/?#]+)$")
_ASSET_MEDIA_URL_RE = re.compile(r"^/api/v1/(?:self/)?assets/([^/]+)/versions/(\d+)/media(?:\?.*)?$")


@dataclass(frozen=True, slots=True)
class _ProjectedAction:
    tool_name: str
    action: str | None
    description: str
    input_schema: dict[str, Any]
    allowed_fields: tuple[str, ...]
    required_fields: tuple[str, ...]
    read_only: bool = False


@dataclass(frozen=True, slots=True)
class _ProjectedResource:
    uri: str
    name: str
    description: str
    mime_type: str
    kind: str  # "info" | "state"
    state_key: str | None = None


def _sanitize_tool_name(raw: str, fallback: str) -> str:
    cleaned = _TOOL_NAME_RE.sub("_", raw.strip()).strip("_")
    if not cleaned:
        cleaned = _TOOL_NAME_RE.sub("_", fallback.strip()).strip("_") or "run_package"
    cleaned = cleaned[:64]
    if cleaned in _RESERVED_TOOL_NAMES:
        cleaned = f"run_{cleaned}"[:64]
    return cleaned


def _planned_credits_float(pricing: dict[str, Any]) -> float:
    if not isinstance(pricing, dict) or not pricing:
        return 0.0
    total_units = 0
    raw_base = pricing.get("base")
    if isinstance(raw_base, (int, float)) and not isinstance(raw_base, bool) and raw_base > 0:
        total_units += to_units(raw_base)
    items = pricing.get("items")
    if isinstance(items, dict):
        for entry in items.values():
            if isinstance(entry, dict):
                raw_cr = entry.get("credits")
                if isinstance(raw_cr, (int, float)) and not isinstance(raw_cr, bool) and raw_cr > 0:
                    total_units += to_units(raw_cr)
    return float(from_units(max(0, total_units)))


def _field_to_json_schema(field: dict[str, Any]) -> dict[str, Any]:
    ftype = str(field.get("type") or "text")
    schema: dict[str, Any] = {}
    if ftype in ("text", "textarea"):
        schema["type"] = "string"
        maximum = field.get("maximum")
        if isinstance(maximum, int) and not isinstance(maximum, bool) and maximum > 0:
            schema["maxLength"] = maximum
    elif ftype == "number":
        schema["type"] = "number"
        minimum = field.get("minimum")
        maximum = field.get("maximum")
        if isinstance(minimum, (int, float)) and not isinstance(minimum, bool):
            schema["minimum"] = minimum
        if isinstance(maximum, (int, float)) and not isinstance(maximum, bool):
            schema["maximum"] = maximum
    elif ftype == "boolean":
        schema["type"] = "boolean"
    elif ftype == "select":
        schema["type"] = "string"
        options = field.get("options")
        if isinstance(options, list):
            str_opts = [opt for opt in options if isinstance(opt, str)]
            if str_opts:
                schema["enum"] = str_opts
    elif ftype in _MEDIA_INPUT_TYPES:
        schema["type"] = "array"
        schema["items"] = {"type": "string", "minLength": 1}
        maximum = field.get("maximum")
        if isinstance(maximum, int) and not isinstance(maximum, bool) and maximum > 0:
            schema["maxItems"] = maximum
    elif ftype == "json":
        schema["type"] = ["object", "array"]
    else:
        schema["type"] = "string"

    parts: list[str] = []
    label = field.get("label")
    if isinstance(label, str) and label.strip():
        parts.append(label.strip())
    placeholder = field.get("placeholder")
    if isinstance(placeholder, str) and placeholder.strip():
        parts.append(placeholder.strip())
    if parts:
        schema["description"] = " — ".join(parts)
    if "defaultValue" in field and field["defaultValue"] is not None:
        schema["default"] = field["defaultValue"]
    return schema


def _build_action_schema(
    fields_by_key: dict[str, dict[str, Any]],
    input_fields: list[str],
    required_fields: list[str],
) -> tuple[dict[str, Any], tuple[str, ...], tuple[str, ...]]:
    properties: dict[str, Any] = {}
    allowed: list[str] = []
    for key in input_fields:
        meta = fields_by_key.get(key)
        if meta is None or key in properties:
            continue
        properties[key] = _field_to_json_schema(meta)
        allowed.append(key)

    properties["clientRequestId"] = {
        "type": "string",
        "minLength": 1,
        "maxLength": 128,
        "description": "可选幂等请求 ID；同一 ID 重试不会重复提交或重复扣减积分。",
    }
    properties["asyncMode"] = {
        "type": "boolean",
        "default": False,
        "description": "设为 true 时立即返回 packageRunId（status=running），可配合 get_run_status 轮询结果，避免长耗时任务触发客户端超时。",
    }
    req = [k for k in required_fields if k in properties]
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if req:
        schema["required"] = req
    return schema, tuple(allowed), tuple(req)


def _format_billable_desc(base_desc: str, *, billable: bool, planned_credits: float) -> str:
    text = base_desc.strip()
    if billable and planned_credits > 0:
        suffix = f"（参考积分上限：{planned_credits:g} 积分，按上限预扣、失败自动退回）"
        return f"{text}{suffix}" if text else suffix
    return text


def _project_package_actions(pkg: CodePackageSummary) -> list[_ProjectedAction]:
    mcp_cfg = pkg.mcp if isinstance(pkg.mcp, dict) else {}
    fields_by_key = {
        str(item["key"]): item
        for item in pkg.inputs
        if isinstance(item, dict) and isinstance(item.get("key"), str) and item["key"].strip()
    }
    all_keys = [k for k in fields_by_key if k != "action"]
    planned_credits = _planned_credits_float(pkg.pricing)
    actions: list[_ProjectedAction] = []
    used_names: set[str] = set()

    def _register(
        *,
        raw_name: str,
        action_val: str | None,
        desc: str,
        field_keys: list[str],
        req_keys: list[str],
        billable: bool,
        read_only: bool = False,
    ) -> None:
        name = _sanitize_tool_name(raw_name, f"run_{pkg.packageId}")
        if name in used_names:
            idx = 2
            while f"{name}_{idx}" in used_names:
                idx += 1
            name = f"{name}_{idx}"[:64]
        used_names.add(name)
        schema, allowed, required = _build_action_schema(fields_by_key, field_keys, req_keys)
        actions.append(
            _ProjectedAction(
                tool_name=name,
                action=action_val,
                description=_format_billable_desc(desc, billable=billable, planned_credits=planned_credits),
                input_schema=schema,
                allowed_fields=allowed,
                required_fields=required,
                read_only=read_only,
            )
        )

    explicit_actions = mcp_cfg.get("actions")
    if isinstance(explicit_actions, list) and explicit_actions:
        for entry in explicit_actions:
            if not isinstance(entry, dict):
                continue
            action_val = str(entry.get("action") or "").strip() or None
            raw_name = str(entry.get("toolName") or action_val or f"run_{pkg.packageId}")
            desc = str(entry.get("description") or f"{pkg.title}：{raw_name}")
            raw_fields = entry.get("inputFields")
            field_keys = (
                [str(k) for k in raw_fields if isinstance(k, str) and k in fields_by_key]
                if isinstance(raw_fields, list)
                else list(all_keys)
            )
            raw_req = entry.get("requiredFields")
            if isinstance(raw_req, list):
                req_keys = [str(k) for k in raw_req if isinstance(k, str) and k in field_keys]
            else:
                req_keys = [k for k in field_keys if bool(fields_by_key[k].get("required"))]
            billable = bool(entry.get("billable", planned_credits > 0))
            read_only = bool(entry.get("readOnly", False))
            _register(
                raw_name=raw_name,
                action_val=action_val,
                desc=desc,
                field_keys=field_keys,
                req_keys=req_keys,
                billable=billable,
                read_only=read_only,
            )
        if actions:
            return actions

    # Fallback 1: multiTurn.stageActions from presentation
    ws = pkg.presentation.get("workspace") if isinstance(pkg.presentation.get("workspace"), dict) else {}
    mt = ws.get("multiTurn") if isinstance(ws.get("multiTurn"), dict) else {}
    stage_actions = mt.get("stageActions")
    if isinstance(stage_actions, list) and stage_actions:
        id_fields = [str(k) for k in (mt.get("identityFields") or []) if isinstance(k, str) and k in fields_by_key]
        for sa in stage_actions:
            if not isinstance(sa, dict) or not isinstance(sa.get("action"), str):
                continue
            action_val = sa["action"].strip()
            if not action_val:
                continue
            sa_fields = [str(k) for k in (sa.get("inputFields") or []) if isinstance(k, str) and k in fields_by_key]
            merged_fields = list(dict.fromkeys([*id_fields, *sa_fields])) or list(all_keys)
            req_keys = [k for k in merged_fields if bool(fields_by_key[k].get("required"))]
            label = str(sa.get("label") or action_val)
            desc = str(sa.get("description") or f"{pkg.title}：{label}")
            _register(
                raw_name=action_val,
                action_val=action_val,
                desc=desc,
                field_keys=merged_fields,
                req_keys=req_keys,
                billable=planned_credits > 0,
            )
        if actions:
            return actions

    # Fallback 2: select-based action input (e.g. story_video)
    action_field = fields_by_key.get("action")
    if (
        action_field is not None
        and action_field.get("type") == "select"
        and isinstance(action_field.get("options"), list)
        and action_field["options"]
    ):
        req_keys = [k for k in all_keys if bool(fields_by_key[k].get("required"))]
        for opt in action_field["options"]:
            if not isinstance(opt, str) or not opt.strip():
                continue
            act = opt.strip()
            _register(
                raw_name=act,
                action_val=act,
                desc=f"{pkg.title}：执行 {act}",
                field_keys=all_keys,
                req_keys=req_keys,
                billable=planned_credits > 0,
            )
        if actions:
            return actions

    # Fallback 3: single-action package (e.g. ai_image)
    raw_name = str(mcp_cfg.get("toolName") or f"run_{pkg.packageId}")
    desc = str(mcp_cfg.get("description") or pkg.summary or pkg.description or f"运行场景包 {pkg.title}")
    req_keys = [k for k in all_keys if bool(fields_by_key[k].get("required"))]
    _register(
        raw_name=raw_name,
        action_val=None,
        desc=desc,
        field_keys=all_keys,
        req_keys=req_keys,
        billable=planned_credits > 0,
    )
    return actions


def _project_package_resources(pkg: CodePackageSummary) -> list[_ProjectedResource]:
    resources: list[_ProjectedResource] = [
        _ProjectedResource(
            uri=f"pkg://{pkg.packageId}/info",
            name=f"{pkg.title} 使用说明与参数规格",
            description=pkg.summary or pkg.description or f"场景包 {pkg.title} 的元数据、参数与计费说明。",
            mime_type="application/json",
            kind="info",
        )
    ]
    seen_keys: set[str] = set()
    mcp_cfg = pkg.mcp if isinstance(pkg.mcp, dict) else {}
    raw_resources = mcp_cfg.get("resources")
    if isinstance(raw_resources, list):
        for entry in raw_resources:
            if not isinstance(entry, dict):
                continue
            key = str(entry.get("key") or "").strip()
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)
            resources.append(
                _ProjectedResource(
                    uri=f"pkg://{pkg.packageId}/state/{key}",
                    name=str(entry.get("name") or f"{pkg.title} 状态 ({key})"),
                    description=str(entry.get("description") or f"只读读取场景包工程状态键 {key}。"),
                    mime_type="application/json",
                    kind="state",
                    state_key=key,
                )
            )
    ws = pkg.presentation.get("workspace") if isinstance(pkg.presentation.get("workspace"), dict) else {}
    mt = ws.get("multiTurn") if isinstance(ws.get("multiTurn"), dict) else {}
    ss = ws.get("stateSummary") if isinstance(ws.get("stateSummary"), dict) else {}
    for fallback_key in (mt.get("stateKey"), ss.get("stateKey")):
        if isinstance(fallback_key, str) and fallback_key.strip() and fallback_key.strip() not in seen_keys:
            key = fallback_key.strip()
            seen_keys.add(key)
            resources.append(
                _ProjectedResource(
                    uri=f"pkg://{pkg.packageId}/state/{key}",
                    name=f"{pkg.title} 工程状态 ({key})",
                    description=f"只读读取场景包工程状态键 {key}。",
                    mime_type="application/json",
                    kind="state",
                    state_key=key,
                )
            )
    return resources


def _package_has_media_inputs(pkg: CodePackageSummary) -> bool:
    return any(
        isinstance(item, dict) and str(item.get("type") or "") in _MEDIA_INPUT_TYPES
        for item in pkg.inputs
    )
def _auxiliary_tool_definitions(
    pkg: CodePackageSummary,
    *,
    has_credits: bool,
    has_assets: bool,
    has_runs: bool,
) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {
            "name": "get_run_status",
            "description": f"查询当前账号在「{pkg.title}」中的单次运行状态、产出媒体链接与积分结算。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "packageRunId": {"type": "string", "minLength": 1, "description": "提交运行返回的 packageRunId"},
                },
                "required": ["packageRunId"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "wait_run",
            "description": f"有限等待「{pkg.title}」中的异步运行结束（默认 20 秒、最多 30 秒）；返回 timedOut=true 仅代表本次等待窗口耗尽，不是任务失败。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "packageRunId": {"type": "string", "minLength": 1, "description": "提交运行返回的 packageRunId"},
                    "timeoutSeconds": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 30,
                        "default": 20,
                        "description": "最大等待秒数（1–30，默认 20）",
                    },
                },
                "required": ["packageRunId"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "cancel_run",
            "description": f"取消当前账号在「{pkg.title}」中仍在运行的任务并退回未结算预扣积分。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "packageRunId": {"type": "string", "minLength": 1, "description": "要取消的 packageRunId"},
                    "reason": {"type": "string", "maxLength": 200, "description": "可选取消原因"},
                },
                "required": ["packageRunId"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": False, "idempotentHint": True},
        },
        {
            "name": "list_runs",
            "description": f"分页查询当前账号在「{pkg.title}」中的历史运行记录。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["running", "completed", "failed"]},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                    "cursor": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "estimate_cost",
            "description": f"只读预检「{pkg.title}」单次运行的积分预扣上限，不会执行生成或扣费。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "inputValues": {"type": "object", "description": "可选待提交参数快照"},
                },
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
    ]
    if has_credits:
        tools.append(
            {
                "name": "get_account_credits",
                "description": "查询当前账号的可用积分余额与未结算预扣额度。",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
                "annotations": {"readOnlyHint": True, "idempotentHint": True},
            }
        )
    if has_assets and _package_has_media_inputs(pkg):
        tools.append(
            {
                "name": "upload_media",
                "description": (
                    f"上传参考图片/音频/视频供「{pkg.title}」输入参数使用（Base64 解码上限 8 MiB），"
                    "返回可直接填入参考图/参考音频参数的 previewUrl 与素材引用。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "fileName": {"type": "string", "minLength": 1, "maxLength": 200, "description": "纯文件名，例如 ref.png"},
                        "contentBase64": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 11_500_000,
                            "description": "标准 Base64 编码内容（不含 data: 前缀，解码后不超过 8 MiB）",
                        },
                        "kind": {"type": "string", "enum": ["image", "audio", "video"], "default": "image"},
                        "createId": {"type": "string", "minLength": 1, "maxLength": 128, "description": "可选幂等素材 ID"},
                        "name": {"type": "string", "maxLength": 160, "description": "可选素材显示名称"},
                    },
                    "required": ["fileName", "contentBase64"],
                    "additionalProperties": False,
                },
                "annotations": {"readOnlyHint": False, "idempotentHint": True},
            }
        )
    if has_runs:
        tools.append(
            {
                "name": "view_run_image",
                "description": (
                    f"查看「{pkg.title}」运行生成的图片产物（支持运行媒体与资产引用链接），返回标准 MCP image 内容块"
                    "供支持多模态视觉的客户端直接审图（单张上限 4 MiB）。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "packageRunId": {"type": "string", "minLength": 1, "description": "提交运行返回的 packageRunId"},
                        "mediaIndex": {
                            "type": "integer",
                            "minimum": 0,
                            "default": 0,
                            "description": "图片产物序号（按 0 起算，仅计入图片类产物）",
                        },
                    },
                    "required": ["packageRunId"],
                    "additionalProperties": False,
                },
                "annotations": {"readOnlyHint": True, "idempotentHint": True},
            }
        )
    if has_assets:
        tools.append(
            {
                "name": "view_asset_image",
                "description": (
                    f"按 assetId 与 version 直接查看「{pkg.title}」关联的角色定妆图、场景图、道具图、分镜图或联系表，"
                    "返回标准 MCP image 内容块供多模态审图（单张上限 4 MiB）。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "assetId": {"type": "string", "minLength": 1, "description": "资产 ID（来自 inspect_episode 或运行结果）"},
                        "version": {"type": "integer", "minimum": 1, "default": 1, "description": "资产版本号（默认 1）"},
                    },
                    "required": ["assetId"],
                    "additionalProperties": False,
                },
                "annotations": {"readOnlyHint": True, "idempotentHint": True},
            }
        )
    return tools


def _ensure_package_mcp_enabled(pkg: CodePackageSummary) -> None:
    mcp_cfg = pkg.mcp if isinstance(pkg.mcp, dict) else {}
    if mcp_cfg.get("enabled") is False:
        raise ApiError(404, "PACKAGE_MCP_DISABLED", f"该场景包未启用 MCP 服务: {pkg.packageId}")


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


def _base_tool_definitions(
    *,
    has_credits: bool,
    has_assets: bool,
    has_runs: bool,
) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {
            "name": "get_current_user",
            "description": "查询当前凭证对应的账号身份与已授权的场景包 ID 列表。",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "list_packages",
            "description": "列出当前账号可用且已启用 MCP 的场景包，以及各自的专属接入路径 /mcp/packages/{package_id} 与工具列表。",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "get_run_status",
            "description": "按 packageRunId 查询当前账号的单次场景包运行状态、媒体产出链接与积分结算。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "packageRunId": {"type": "string", "minLength": 1, "description": "提交运行返回的 packageRunId"},
                },
                "required": ["packageRunId"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "wait_run",
            "description": "有限等待异步场景包运行结束（默认 20 秒、最多 30 秒）；返回 timedOut=true 仅代表本次等待窗口耗尽，不是任务失败。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "packageRunId": {"type": "string", "minLength": 1, "description": "提交运行返回的 packageRunId"},
                    "timeoutSeconds": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 30,
                        "default": 20,
                        "description": "最大等待秒数（1–30，默认 20）",
                    },
                },
                "required": ["packageRunId"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "idempotentHint": True},
        },
        {
            "name": "cancel_run",
            "description": "按 packageRunId 取消当前账号运行中的场景包任务并退回未结算预扣积分。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "packageRunId": {"type": "string", "minLength": 1, "description": "要取消的 packageRunId"},
                    "reason": {"type": "string", "maxLength": 200, "description": "可选取消原因"},
                },
                "required": ["packageRunId"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": False, "idempotentHint": True},
        },
    ]
    if has_runs:
        tools.append(
            {
                "name": "view_run_image",
                "description": "按 packageRunId 查看本人运行生成的图片产物，返回标准 MCP image 多模态内容块（单张上限 4 MiB）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "packageRunId": {"type": "string", "minLength": 1, "description": "提交运行返回的 packageRunId"},
                        "mediaIndex": {
                            "type": "integer",
                            "minimum": 0,
                            "default": 0,
                            "description": "图片产物序号（按 0 起算，仅计入图片类产物）",
                        },
                    },
                    "required": ["packageRunId"],
                    "additionalProperties": False,
                },
                "annotations": {"readOnlyHint": True, "idempotentHint": True},
            }
        )
    if has_credits:
        tools.append(
            {
                "name": "get_account_credits",
                "description": "查询当前账号的可用积分余额与未结算预扣额度。",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
                "annotations": {"readOnlyHint": True, "idempotentHint": True},
            }
        )
    if has_assets:
        tools.append(
            {
                "name": "view_asset_image",
                "description": "按 assetId 与 version 直接查看本人名下图片资产（定妆图、分镜图、联系表等），返回标准 MCP image 内容块（单张上限 4 MiB）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "assetId": {"type": "string", "minLength": 1, "description": "资产 ID"},
                        "version": {"type": "integer", "minimum": 1, "default": 1, "description": "资产版本号（默认 1）"},
                    },
                    "required": ["assetId"],
                    "additionalProperties": False,
                },
                "annotations": {"readOnlyHint": True, "idempotentHint": True},
            }
        )
        tools.append(
            {
                "name": "upload_media",
                "description": "上传参考图片/音频/视频供场景包参数使用（Base64 解码上限 8 MiB），返回 previewUrl 与素材引用。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "fileName": {"type": "string", "minLength": 1, "maxLength": 200, "description": "纯文件名，例如 ref.png"},
                        "contentBase64": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 11_500_000,
                            "description": "标准 Base64 编码内容（不含 data: 前缀，解码后不超过 8 MiB）",
                        },
                        "kind": {"type": "string", "enum": ["image", "audio", "video"], "default": "image"},
                        "createId": {"type": "string", "minLength": 1, "maxLength": 128, "description": "可选幂等素材 ID"},
                        "name": {"type": "string", "maxLength": 160, "description": "可选素材显示名称"},
                    },
                    "required": ["fileName", "contentBase64"],
                    "additionalProperties": False,
                },
                "annotations": {"readOnlyHint": False, "idempotentHint": True},
            }
        )
        tools.append(
            {
                "name": "list_my_assets",
                "description": "分页查询当前账号已上传的参考素材列表。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": ["image", "audio", "video", "other"]},
                        "q": {"type": "string", "maxLength": 120, "description": "按名称关键词筛选"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                        "cursor": {"type": "string", "minLength": 1},
                    },
                    "additionalProperties": False,
                },
                "annotations": {"readOnlyHint": True, "idempotentHint": True},
            }
        )
    return tools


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
                    "tools": _base_tool_definitions(
                        has_credits=credit_service is not None,
                        has_assets=asset_service is not None,
                        has_runs=run_service is not None,
                    )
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
                result = _tool_text_result({"ok": True, "data": data, "requestId": rid})
                if extra_content:
                    result["content"].extend(extra_content)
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
        actions_by_name = {a.tool_name: a for a in actions}
        resources = _project_package_resources(pkg)
        resources_by_uri = {r.uri: r for r in resources}
        has_credits = credit_service is not None
        has_assets = asset_service is not None
        has_runs = run_service is not None

        if method == "tools/list":
            action_tools = [
                {
                    "name": act.tool_name,
                    "description": act.description,
                    "inputSchema": act.input_schema,
                    "annotations": {"readOnlyHint": act.read_only, "idempotentHint": True},
                }
                for act in actions
            ]
            aux_tools = _auxiliary_tool_definitions(
                pkg,
                has_credits=has_credits,
                has_assets=has_assets,
                has_runs=has_runs,
            )
            return _jsonrpc_ok(rpc_id, {"tools": [*action_tools, *aux_tools]}, rid)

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
                result = _tool_text_result({"ok": True, "data": data, "requestId": rid})
                if extra_content:
                    result["content"].extend(extra_content)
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

    @router.post("/mcp/packages/{package_id}", include_in_schema=False)
    async def package_mcp_post(request: Request, package_id: str) -> JSONResponse:
        return await _handle_package_mcp(request, package_id)

    if mount_root_mcp:

        @router.api_route("/mcp", methods=["GET", "DELETE"], include_in_schema=False)
        async def root_package_mcp_method_not_allowed(request: Request) -> JSONResponse:
            rid = request_id_from(request)
            return JSONResponse(
                status_code=405,
                content={"error": "Streamable HTTP /mcp 仅支持 POST", "code": "METHOD_NOT_ALLOWED", "requestId": rid},
                headers={"Allow": "POST", "X-Request-ID": rid, "Cache-Control": "no-store"},
            )

        @router.post("/mcp", include_in_schema=False)
        async def root_package_mcp_post(request: Request) -> JSONResponse:
            return await _handle_package_mcp(request, None)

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
        missing = [
            k
            for k in act.required_fields
            if k not in arguments
            or arguments[k] is None
            or (isinstance(arguments[k], str) and not arguments[k].strip())
        ]
        if missing:
            raise ApiError(400, "INVALID_REQUEST", f"缺少必填参数: {', '.join(missing)}")
        client_req_id = arguments.get("clientRequestId")
        if client_req_id is not None and (not isinstance(client_req_id, str) or not client_req_id.strip() or len(client_req_id) > 128):
            raise ApiError(400, "INVALID_REQUEST", "clientRequestId 必须为 1–128 字符的非空字符串")
        async_mode = arguments.get("asyncMode", False)
        if not isinstance(async_mode, bool):
            raise ApiError(400, "INVALID_REQUEST", "asyncMode 必须为布尔值")
        inputs = {k: arguments[k] for k in act.allowed_fields if k in arguments and arguments[k] is not None}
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
