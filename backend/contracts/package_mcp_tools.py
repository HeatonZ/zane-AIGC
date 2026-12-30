"""Pure tool definition and JSON Schema helpers for package MCP."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from backend.domains.credits.units import from_units, to_units

if TYPE_CHECKING:
    from backend.domains.packages.models import CodePackageSummary


_MEDIA_INPUT_TYPES = frozenset({"image_list", "audio_list", "video_list"})


def _project_nested_schema(spec: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    raw_type = spec.get("type")
    if isinstance(raw_type, str) and raw_type.strip():
        out["type"] = raw_type.strip()
    elif isinstance(raw_type, list) and raw_type and all(isinstance(t, str) and t.strip() for t in raw_type):
        out["type"] = [t.strip() for t in raw_type]
    if isinstance(spec.get("description"), str) and spec["description"].strip():
        out["description"] = spec["description"].strip()
    if isinstance(spec.get("enum"), list):
        out["enum"] = list(spec["enum"])
    if "default" in spec and spec["default"] is not None:
        out["default"] = spec["default"]
    for bound_key in ("minimum", "maximum"):
        val = spec.get(bound_key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            out[bound_key] = val
    for int_key in ("minLength", "maxLength", "minItems", "maxItems"):
        val = spec.get(int_key)
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            out[int_key] = val
    if isinstance(spec.get("additionalProperties"), bool):
        out["additionalProperties"] = spec["additionalProperties"]
    if isinstance(spec.get("properties"), dict):
        props = {
            k: _project_nested_schema(v)
            for k, v in spec["properties"].items()
            if isinstance(k, str) and isinstance(v, dict)
        }
        if props:
            out["properties"] = props
    if isinstance(spec.get("required"), list):
        req = [k for k in spec["required"] if isinstance(k, str) and k.strip()]
        if req:
            out["required"] = req
    if isinstance(spec.get("items"), dict):
        out["items"] = _project_nested_schema(spec["items"])
    if isinstance(spec.get("anyOf"), list):
        branches = [_project_nested_schema(b) for b in spec["anyOf"] if isinstance(b, dict)]
        if branches:
            out["anyOf"] = branches
    return out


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
    elif ftype == "integer":
        schema["type"] = "integer"
        minimum = field.get("minimum")
        maximum = field.get("maximum")
        if isinstance(minimum, int) and not isinstance(minimum, bool):
            schema["minimum"] = minimum
        if isinstance(maximum, int) and not isinstance(maximum, bool):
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
        has_items = isinstance(field.get("items"), dict)
        has_props = isinstance(field.get("properties"), dict)
        if has_items and not has_props:
            schema["type"] = "array"
            schema["items"] = _project_nested_schema(field["items"])
            for int_key in ("minItems", "maxItems"):
                val = field.get(int_key)
                if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                    schema[int_key] = val
        elif has_props and not has_items:
            schema["type"] = "object"
            schema["properties"] = {
                k: _project_nested_schema(v)
                for k, v in field["properties"].items()
                if isinstance(k, str) and isinstance(v, dict)
            }
            if isinstance(field.get("required"), list):
                req = [k for k in field["required"] if isinstance(k, str) and k.strip()]
                if req:
                    schema["required"] = req
            if isinstance(field.get("additionalProperties"), bool):
                schema["additionalProperties"] = field["additionalProperties"]
        elif isinstance(field.get("anyOf"), list):
            schema["anyOf"] = [_project_nested_schema(b) for b in field["anyOf"] if isinstance(b, dict)]
        else:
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
