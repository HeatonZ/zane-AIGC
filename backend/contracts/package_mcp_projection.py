"""Manifest-to-MCP tool and resource projection helpers for package MCP."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import TYPE_CHECKING, Any

from .package_mcp_tools import (
    _build_action_schema,
    _format_billable_desc,
    _planned_credits_float,
)

if TYPE_CHECKING:
    from backend.domains.packages.models import CodePackageSummary


_TOOL_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")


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


@dataclass(frozen=True, slots=True)
class _ProjectedAction:
    tool_name: str
    action: str | None
    description: str
    input_schema: dict[str, Any]
    allowed_fields: tuple[str, ...]
    required_fields: tuple[str, ...]
    read_only: bool = False
    billable: bool = False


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


def _project_package_actions(
    pkg: CodePackageSummary, *, include_retired: bool = False
) -> list[_ProjectedAction]:
    """Project manifest actions into MCP tools.

    ``tools/list`` uses the default view and omits entries marked
    ``retired: true``.  Dispatch builds a second view with
    ``include_retired=True`` so an old client that still calls the tool by
    name reaches the package handler and receives its explicit retired error
    instead of a generic tool-unavailable verdict.
    """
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
                billable=billable,
            )
        )

    explicit_actions = mcp_cfg.get("actions")
    if isinstance(explicit_actions, list) and explicit_actions:
        for entry in explicit_actions:
            if not isinstance(entry, dict):
                continue
            if entry.get("retired") is True and not include_retired:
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

    # Fallback 2: select-based action input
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

    # Fallback 3: single-action package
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
