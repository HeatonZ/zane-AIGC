"""Contract-surface characterization and differential snapshot tests for package MCP.

These tests pin the externally visible MCP contract (tools/list names, order,
descriptions, inputSchema, annotations, JSON-RPC envelopes, error codes, media
blocks, redaction, and platform service call sequences) so pure relocations and
refactors can be proven behavior-preserving.

Pure movement PRs use baseline snapshot equivalence in place of a red test.
"""
from __future__ import annotations

import base64
from dataclasses import asdict
from dataclasses import dataclass
import hashlib
from itertools import product
import json
from pathlib import Path
from types import SimpleNamespace
import time
from typing import Any
import unittest

from fastapi import FastAPI, Request
import httpx
from pydantic import BaseModel

from backend.contracts import package_mcp
from backend.contracts.registry import OperationResult
from backend.core.errors import ApiError, install_error_handlers, redact_error_text
from backend.core.security import Principal, RequestContext
from backend.domains.credits.models import CreditBalanceResponse
from backend.domains.packages.input_validation import (
    resolve_action_required_keys,
    validate_package_inputs,
)
from backend.domains.packages.models import (
    CodePackageListResponse,
    CodePackageRunResponse,
    CodePackageSummary,
    PackageKvReadResponse,
    SelfPackagePrepareResponse,
    SelfPackageRunDetailResponse,
    SelfPackageRunOutputsResponse,
    StartPackageRunRequest,
)

ROOT = Path(__file__).resolve().parents[1]
PACKAGES_ROOT = ROOT / "scene-packages"
FIXED_NOW = "2026-01-01T00:00:00Z"
FIXED_RID = "req-fixed-0001"
RELEASE_ID = "0.0.0-test"
PNG_BYTES = b"\x89PNG\r\n\x1a\nfixed-png-payload"

# Recorded from unmodified package_mcp.py before relocation (sha256 of canonical
# UTF-8 JSON with separators=(",", ":") and sort_keys=False, so both list order
# and dict key insertion order are pinned).
# projected_actions/combined were refreshed when drama_studio retired the
# ideate_topics/create_story/adapt_long_text/design_short_video MCP entries
# (2026-12-28). Only the projected action list and combined digest differ.
# render_voice_tracks adds one drama_studio action schema, so refresh
# projected_actions/combined only.
BASELINE_PURE_DIGESTS: dict[str, str] = {
    # story_video v3.11.0 renames pkg.title to 故事分镜工坊 (embedded in aux_tools descriptions).
    "aux_tools": "6b3cc8377c56cf0c7e0afed9949cd567d323adf5582c5128e2b8af64f1981afb",
    "base_tools": "550cccab459b0bd7cef1879ef011f230c9dbb159aba7e3a584dd7e7f73c815e9",
    # R1/R2/R3: preserve main's story and drama surface while exposing the
    # Concat export contract; regenerate on the combined schema, never pick a side.
    # v3.8.1 (2026-12-28): story_video keeps retired actions for HTTP admission but omits their MCP tools;
    # drama_studio then retired ideate_topics/create_story/adapt_long_text/design_short_video.
    # editing_plan import adds assemble_episode.editing_plan; refresh projected_actions/combined.
    # render_episode adds one drama_studio action schema; refresh projected_actions/combined.
    # tool-only copy rewrites drama_studio summary/description; refresh projected_resources/combined.
    # story_video v3.8.3 (#406) retires auto_story_review/story_logic_review; refresh
    # projected_actions/projected_resources/combined only.
    # story_video v3.9.0 removes strict narrative gate, adds inspect_story, and updates tool-only copy;
    # drama_studio v3.8.4–v3.9.0 exposes require_reviewed/raw_prompt/custom_prompt/prompt_mode,
    # marks generate_storyboard billable, clarifies review_segment audio boundaries, adds neutral preset,
    # nested JSON schemas, review_scope/review_gate, and sets idempotentHint=not billable.
    # drama_studio v3.10.0 adds emit_otio and zero-render export_editing_plan, and
    # clarifies the light-assembly boundary in assemble_episode description;
    # story_video v3.10.0 adds structured storyboard_frames, prop_assets,
    # asset_layout, inherit_prev_frame, per-shot framing/binding inputs, and
    # expanded motion options;
    # story_video v3.11.0 rebrands to 故事分镜工坊, updates defaults (电影级叙事分镜 / cinematic),
    # and refreshes aux_tools/projected_actions/projected_resources/combined.
    # drama_studio v3.11.0 aligns copy to pure composable Agent production tool (removes 全链路 framing
    # and documents export_editing_plan/.otio + neutral preset);
    # drama_studio v3.11.1 sharpens copy strictly around real dynamic video / voice-lock / postproc / .otio features
    # (removes misplaced Remotion reference); refreshes projected_resources/combined only.
    # drama_studio v3.12.0 adds audio_mode=native (H3 native audio) and describes native behavior
    # in produce_segment; refresh projected_actions/combined only.
    # drama_studio v3.13.0 adds Audio-First render_voice_tracks (granularity='segment') /
    # produce_segment locked voice reuse inputs and zero-GPU render_animatic;
    # refresh projected_actions/combined only.
    # auto_trim_voice_tail adds one optional boolean to assemble_episode / export_editing_plan;
    # refresh projected_actions/combined only.
    # lip_sync_mode adds one optional select to produce_segment for H3 forced-audio lip-sync;
    # refresh projected_actions/combined only.
    # integer field projection fixes render_animatic.fps type, and voice_tail_pad_sec is added
    # to assemble_episode / export_editing_plan; refresh projected_actions/combined only.
    # voice_lead_in_sec (default 0.25s) added to render_voice_tracks / produce_segment and
    # voice_tail_pad_sec default updated to 0.35s (0.65s final-shot hold); refresh projected_actions/combined only.
    # room_tone select added to assemble_episode / export_editing_plan; refresh projected_actions/combined only.
    # story_video v3.12.0 adds 3 native Vox presets, export_backend (ffmpeg/vox), export_backend_fallback,
    # bgm_sidechain, vox_narration_pacing, and vox_spec; refresh projected_actions/projected_resources/combined.
    # story_video v3.12.1 adds optional voice_reference_text for VoxCPM2 ultimate_clone;
    # refresh projected_actions/combined only.
    # story_video v3.13.0 adds narrator (说书人) library actions (upsert_narrator / list_narrators /
    # delete_narrator), narrator_id binding across series/story/voice/compose, and story-state resource copy;
    # refresh projected_actions/projected_resources/combined.
    "combined": "a6c1450165a97cfe7bfe964c47571454b37de51af7a5e34f0151ec33c88e3920",
    "media_flags": "a64dcd23f552e59382d6c8286bc26b0991ab4aea67910f3d40544247a427f5f6",
    "projected_actions": "e22e890e9bed07d88111af2be630167f1b052d2cad9736d0ac6bb8760c800f19",
    "projected_resources": "9c7674285c3e7c0222db2a35f0d03132838982ad7f4163c947da44041d020a9c",
    "schema_helpers": "0cbcf60f79023c4983ce58690ef303eb7ab37af5e649b4388cdf9296389f5842",
}
BASELINE_HTTP_DIGESTS: dict[str, str] = {
    # idempotentHint now reflects `not billable` for package action tools;
    # root_and_base_rpc stays unchanged.
    "combined": "ca02c2112aa5795969569116a21016ff4222da709559dde06079c59bfe26a119",
    "package_rpc": "78da80a710f1810e19133811aa868e68712e2c958a6a50b8dd8e47a35b9de6a8",
    "root_and_base_rpc": "bbd28a6e4ab223149312ecf38382247594edaf95ec2553a3db0d106a5678a535",
    "service_combos": "ce420f6b6ec8dbe2d803978fb75e45a5b6e73a2e0b6d4070404db89f8415bd13",
}

BOOL_FLAGS = tuple(product((False, True), repeat=3))


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _make_pkg(
    package_id: str,
    *,
    title: str | None = None,
    summary: str = "摘要",
    description: str = "详细说明",
    version: str = "1.2.3",
    inputs: list[dict[str, Any]] | None = None,
    mcp: dict[str, Any] | None = None,
    pricing: dict[str, Any] | None = None,
    presentation: dict[str, Any] | None = None,
    enabled: bool = True,
) -> CodePackageSummary:
    return CodePackageSummary(
        packageId=package_id,
        title=title or f"标题-{package_id}",
        version=version,
        summary=summary,
        description=description,
        enabled=enabled,
        status="ok" if enabled else "disabled",
        inputs=inputs if inputs is not None else [{"key": "prompt", "type": "text", "required": True}],
        mcp=mcp if mcp is not None else {},
        pricing=pricing if pricing is not None else {},
        presentation=presentation if presentation is not None else {},
        loadedAt=FIXED_NOW,
    )


def _real_package_summaries() -> list[CodePackageSummary]:
    out: list[CodePackageSummary] = []
    for pkg_id in ("ai_image", "story_video", "drama_studio"):
        raw = json.loads((PACKAGES_ROOT / pkg_id / "package.json").read_text(encoding="utf-8"))
        spec = raw["zaneScenePackage"]
        out.append(
            CodePackageSummary(
                packageId=pkg_id,
                title=str(spec.get("title") or pkg_id),
                version=str(spec.get("version") or "0.0.0"),
                summary=str(spec.get("summary") or "")[:200],
                description=str(spec.get("description") or "")[:4000],
                inputs=[dict(i) for i in (spec.get("inputs") or []) if isinstance(i, dict)],
                pricing=dict(spec.get("pricing") or {}),
                presentation=json.loads(json.dumps(spec.get("presentation") or {}, ensure_ascii=False)),
                mcp=json.loads(json.dumps(spec.get("mcp") or {}, ensure_ascii=False)),
                loadedAt=FIXED_NOW,
            )
        )
    # presentation_repair variant (legacy presentation missing repaired fields)
    from backend.domains.packages.extensions import get_default_extension_registry

    drama = out[2].model_copy(deep=True)
    legacy_pres = json.loads(json.dumps(drama.presentation, ensure_ascii=False))
    mt = legacy_pres.get("workspace", {}).get("multiTurn", {})
    mt.pop("identityFields", None)
    for sa in mt.get("stageActions") or []:
        if isinstance(sa, dict):
            sa.pop("description", None)
    contract = get_default_extension_registry().for_package("drama_studio")
    if contract is not None and contract.presentation_repair is not None:
        contract.presentation_repair(legacy_pres)
    drama.presentation = legacy_pres
    out.append(drama)

    # stageActions fallback on real packages (strip explicit mcp.actions to force fallback path)
    for real in list(out[:3]):
        fb = real.model_copy(deep=True)
        fb.packageId = f"{real.packageId}_no_explicit_actions"
        fb.mcp = {k: v for k, v in fb.mcp.items() if k != "actions"}
        out.append(fb)
    return out


def _synthetic_package_cases() -> list[CodePackageSummary]:
    base_inputs = [
        {"key": "action", "type": "select", "options": ["run_a", " run_b ", "", 7], "required": True, "label": "动作"},
        {"key": "prompt", "type": "text", "required": True, "maximum": 500, "label": "提示词", "placeholder": "输入内容"},
        {"key": "count", "type": "number", "minimum": 0, "maximum": 10, "defaultValue": 0},
        {"key": "flag", "type": "boolean", "defaultValue": False},
        {"key": "mode", "type": "select", "options": ["x", "y", 3], "defaultValue": "x"},
        {"key": "refs", "type": "image_list", "maximum": 4},
        {"key": "note", "type": "json", "defaultValue": {"a": 1}},
    ]
    long_name = "tool_" + "x" * 80
    cases = [
        _make_pkg(
            "syn_explicit",
            inputs=base_inputs,
            mcp={
                "actions": [
                    {
                        "action": "run_a",
                        "toolName": "do_run_a",
                        "description": "执行 A",
                        "inputFields": ["prompt", "count", "missing_key"],
                        "requiredFields": ["prompt", "missing_key"],
                        "billable": True,
                        "readOnly": True,
                    },
                    {"action": "run_b", "inputFields": ["prompt", "refs"], "billable": False, "readOnly": False},
                    "not-a-dict",
                    {"action": "", "toolName": "", "inputFields": []},
                    {"toolName": "no_action_tool", "inputFields": ["flag", "note"]},
                ],
                "resources": [
                    {"key": "main-state", "name": "主状态", "description": "自定义状态说明"},
                    {"key": "main-state", "name": "重复键忽略"},
                    {"key": "  ", "name": "空键忽略"},
                    {"key": "extra-state"},
                    "bad-entry",
                ],
            },
            pricing={"base": 0.5, "items": {"k": {"credits": 0.25}, "b": {"credits": True}, "neg": {"credits": -3}}},
            presentation={
                "workspace": {
                    "multiTurn": {"stateKey": "main-state", "identityFields": ["prompt"]},
                    "stateSummary": {"stateKey": "summary-state"},
                }
            },
        ),
        _make_pkg(
            "syn_stage_actions",
            inputs=[
                {"key": "series", "type": "text", "required": True},
                {"key": "style", "type": "text", "required": True},
                {"key": "ratio", "type": "select", "options": ["16:9", "9:16"]},
            ],
            mcp={"actions": []},
            pricing={"base": 2},
            presentation={
                "workspace": {
                    "multiTurn": {
                        "identityFields": ["series", "missing", "series"],
                        "stateKey": "ep-state",
                        "stageActions": [
                            {"action": "create", "label": "创建", "inputFields": ["style"], "description": "创建说明"},
                            {"action": "render", "inputFields": ["ratio"]},
                            {"action": "   ", "label": "空白跳过"},
                            {"action": "create"},
                            "bad",
                        ],
                    },
                    "stateSummary": {"stateKey": "ep-state"},
                }
            },
        ),
        _make_pkg("syn_fallback_select", inputs=base_inputs, mcp={"actions": []}, pricing={"base": 1.5}),
        _make_pkg("syn_fallback_toolname", inputs=base_inputs[1:], mcp={"toolName": "my_single", "description": "单动作说明"}, pricing={"base": True, "items": {"a": {"credits": True}}}),
        _make_pkg("syn_fallback_default_name", inputs=base_inputs[1:], mcp={}, summary="", description="仅描述"),
        _make_pkg("syn_fallback_summary_empty_desc_empty", inputs=[], mcp={}, summary="", description=""),
        _make_pkg(
            "syn_names_and_reserved",
            inputs=[{"key": "v", "type": "text"}],
            mcp={
                "actions": [
                    {"action": "get_run_status", "toolName": "get_run_status"},
                    {"action": "a2", "toolName": "dup"},
                    {"action": "a3", "toolName": "dup"},
                    {"action": "a4", "toolName": long_name},
                    {"action": "a5", "toolName": long_name + "_suffix"},
                    {"action": "a6", "toolName": "  --中文工具--  "},
                    {"action": "a7", "toolName": "___"},
                ]
            },
        ),
        _make_pkg("syn_disabled_mcp", mcp={"enabled": False, "toolName": "disabled_tool"}),
        _make_pkg("syn_media_audio_video", inputs=[{"key": "aud", "type": "audio_list"}, {"key": "vid", "type": "video_list", "maximum": True}], mcp={"toolName": "gen_av"}),
        _make_pkg("syn_text_only_media_flag", inputs=[{"key": "t", "type": "textarea", "maximum": True}, {"key": "u", "type": "unknown_type"}], mcp={"toolName": "text_only"}),
    ]
    return cases


def _pure_snapshot() -> dict[str, Any]:
    all_pkgs = _real_package_summaries() + _synthetic_package_cases()
    aux_pkgs = [p for p in all_pkgs if p.packageId in ("ai_image", "story_video", "syn_explicit", "syn_media_audio_video", "syn_text_only_media_flag")]

    base_tools = {f"{int(hc)}{int(ha)}{int(hr)}": package_mcp._base_tool_definitions(has_credits=hc, has_assets=ha, has_runs=hr) for hc, ha, hr in BOOL_FLAGS}
    aux_tools = {
        f"{p.packageId}:{int(hc)}{int(ha)}{int(hr)}": package_mcp._auxiliary_tool_definitions(p, has_credits=hc, has_assets=ha, has_runs=hr)
        for p in aux_pkgs
        for hc, ha, hr in BOOL_FLAGS
    }
    field_cases = [
        {},
        {"type": "text", "maximum": 20},
        {"type": "text", "maximum": True},
        {"type": "textarea", "maximum": 0, "label": " 标签 ", "placeholder": " 提示 "},
        {"type": "number", "minimum": -1.5, "maximum": 9},
        {"type": "number", "minimum": True, "maximum": False},
        {"type": "boolean", "defaultValue": False},
        {"type": "select", "options": ["a", 1, "b"]},
        {"type": "select", "options": []},
        {"type": "image_list", "maximum": 3},
        {"type": "audio_list"},
        {"type": "video_list", "maximum": 2},
        {"type": "json", "defaultValue": [1, 2]},
        {"type": "mystery", "defaultValue": ""},
        {"type": "text", "label": "  ", "placeholder": ""},
    ]
    schema_helpers = {
        "fields": [package_mcp._field_to_json_schema(f) for f in field_cases],
        "action_schemas": [
            list(package_mcp._build_action_schema({"a": field_cases[1], "b": field_cases[6]}, keys, req))
            for keys, req in [(["a", "b", "a", "nope"], ["b", "nope"]), ([], []), (["a"], ["a"])]
        ],
        "credits": [
            package_mcp._planned_credits_float(p)
            for p in [{}, {"base": -1}, {"base": True}, {"base": 0.1, "items": {"x": {"credits": 0.2}, "y": "bad"}}, "not-dict"]
        ],
        "billable_desc": [
            package_mcp._format_billable_desc(d, billable=b, planned_credits=c)
            for d, b, c in [("  基础说明  ", True, 1.5), ("", True, 2.0), ("文本", True, 0.0), ("文本", False, 3.0)]
        ],
        "sanitize": [
            list(package_mcp._sanitize_tool_name(raw, fb))
            for raw, fb in [("get_run_status", "x"), ("", "get_run_status"), (" 中文 ", "fb!@#"), ("a" * 70, "x"), ("--a--", "x")]
        ],
    }
    return {
        "base_tools": base_tools,
        "aux_tools": aux_tools,
        "schema_helpers": schema_helpers,
        "projected_actions": {p.packageId: [asdict(a) for a in package_mcp._project_package_actions(p)] for p in all_pkgs},
        "projected_resources": {p.packageId: [asdict(r) for r in package_mcp._project_package_resources(p)] for p in all_pkgs},
        "media_flags": {p.packageId: package_mcp._package_has_media_inputs(p) for p in all_pkgs},
    }


def _compute_pure_digests() -> dict[str, str]:
    snap = _pure_snapshot()
    digests = {k: _digest(v) for k, v in snap.items()}
    digests["combined"] = _digest(snap)
    return digests


class _RunListOut(BaseModel):
    items: list[dict[str, Any]]
    nextCursor: str | None = None
    hasMore: bool = False
    echo: dict[str, Any]


class _AssetOut(BaseModel):
    assetId: str
    name: str
    kind: str
    project: str
    byteLength: int
    ownerUserId: str | None
    enforceQuota: bool
    quotaKey: str | None


class _AssetListOut(BaseModel):
    items: list[dict[str, Any]]
    nextCursor: str | None = None
    hasMore: bool = False
    echo: dict[str, Any]


def _run_detail(
    run_id: str,
    package_id: str,
    *,
    status: str = "completed",
    snapshot: dict[str, Any] | None = None,
) -> SelfPackageRunDetailResponse:
    return SelfPackageRunDetailResponse(
        packageRunId=run_id,
        packageId=package_id,
        ownerUserId="u-fixed",
        status=status,  # type: ignore[arg-type]
        billable=False,
        maxReservedCreditsUnits=0,
        settledCreditsUnits=0,
        revision=1,
        snapshot=snapshot or {},
        createdAt=FIXED_NOW,
        updatedAt=FIXED_NOW,
        title="固定运行",
        stage="done" if status != "running" else "running",
    )


def _run_outputs(run_id: str, package_id: str, urls: list[tuple[str, str]]) -> SelfPackageRunOutputsResponse:
    return SelfPackageRunOutputsResponse(
        packageId=package_id,
        packageRunId=run_id,
        items=[{"index": 0, "media": [{"url": u, "kind": k} for u, k in urls]}],
    )


class _FakePackageService:
    def __init__(self, packages: list[CodePackageSummary]) -> None:
        self.packages = {p.packageId: p for p in packages}
        self.kv: dict[tuple[str, str], PackageKvReadResponse] = {}
        self.kv_errors: dict[tuple[str, str], ApiError] = {}
        self.runs: dict[str, SelfPackageRunDetailResponse] = {}
        self.outputs: dict[str, SelfPackageRunOutputsResponse] = {}
        self.start_error: ApiError | None = None
        self.validation_error_on_start: bool = False
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def list_self_packages(self, principal: Principal) -> CodePackageListResponse:
        self.calls.append(("list_self_packages", (principal.user_id,)))
        items = [
            self.packages[pid]
            for pid in sorted(self.packages)
            if (principal.role == "admin" or pid in principal.package_ids) and self.packages[pid].enabled
        ]
        return CodePackageListResponse(packages=items, codePackages=items)

    async def get_authorized_package_summary(self, principal: Principal, package_id: str) -> CodePackageSummary:
        self.calls.append(("get_authorized_package_summary", (principal.user_id, package_id)))
        if principal.role != "admin" and package_id not in principal.package_ids:
            raise ApiError(403, "PACKAGE_ACCESS_DENIED", "当前账号未被授权使用该场景包")
        pkg = self.packages.get(package_id)
        if pkg is None or not pkg.enabled:
            raise ApiError(404, "PACKAGE_NOT_FOUND", f"场景包未启用或不存在: {package_id}")
        return pkg.model_copy(deep=True)

    async def read_self_store(self, principal: Principal, package_id: str, kv_key: str) -> PackageKvReadResponse:
        self.calls.append(("read_self_store", (principal.user_id, package_id, kv_key)))
        if (package_id, kv_key) in self.kv_errors:
            raise self.kv_errors[(package_id, kv_key)]
        item = self.kv.get((package_id, kv_key))
        if item is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "状态键尚未初始化")
        return item.model_copy(deep=True)

    async def get_self_run_by_id(self, principal: Principal, package_run_id: str) -> SelfPackageRunDetailResponse:
        self.calls.append(("get_self_run_by_id", (principal.user_id, package_run_id)))
        item = self.runs.get(package_run_id)
        if item is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "运行记录不存在")
        return item.model_copy(deep=True)

    async def get_self_run_outputs(self, principal: Principal, package_run_id: str) -> SelfPackageRunOutputsResponse:
        self.calls.append(("get_self_run_outputs", (principal.user_id, package_run_id)))
        out = self.outputs.get(package_run_id) or _run_outputs(package_run_id, "unknown", [])
        return out.model_copy(deep=True)

    async def start_run(
        self,
        package_id: str,
        req: StartPackageRunRequest,
        *,
        principal: Principal,
        enforce_package_acl: bool,
        enforce_input_contract: bool = False,
    ) -> SelfPackageRunDetailResponse:
        self.calls.append(("start_run", (package_id, req.packageRunId, req.action, req.asyncMode,
                                         principal.user_id, enforce_package_acl, enforce_input_contract)))
        if self.start_error is not None:
            raise self.start_error
        if self.validation_error_on_start:
            StartPackageRunRequest.model_validate({"packageRunId": "x" * 200})
        if enforce_input_contract:
            # The real service owns the manifest input contract; this double mirrors it so the
            # dispatch contract can still assert what a bad payload returns.
            from backend.domains.packages.extensions import get_default_extension_registry

            pkg = self.packages[package_id]
            contract = get_default_extension_registry().for_package(package_id)
            policy = contract.input_compatibility if contract is not None else None
            merged = dict(req.inputs)
            if req.action and "action" not in merged:
                merged["action"] = req.action
            validate_package_inputs(
                package_id,
                pkg.inputs,
                merged,
                required_keys=resolve_action_required_keys(pkg, req.action, policy=policy),
                policy=policy,
            )
        rid = req.packageRunId or "auto-run-fixed"
        detail = _run_detail(
            rid,
            package_id,
            status="running" if req.asyncMode else "completed",
            snapshot={"inputs": req.inputs, "action": req.action, "enforceAcl": enforce_package_acl},
        )
        return detail

    async def cancel_run(
        self,
        package_id: str,
        package_run_id: str,
        *,
        principal: Principal,
        owner_scope: str | None,
        reason: str,
    ) -> CodePackageRunResponse:
        self.calls.append(("cancel_run", (package_id, package_run_id, owner_scope, reason)))
        return CodePackageRunResponse(
            packageRunId=package_run_id,
            packageId=package_id,
            ownerUserId=principal.user_id,
            status="failed",
            billable=False,
            maxReservedCreditsUnits=0,
            settledCreditsUnits=0,
            revision=2,
            snapshot={"cancelReason": reason, "ownerScope": owner_scope},
            createdAt=FIXED_NOW,
            updatedAt=FIXED_NOW,
        )

    async def list_runs(
        self,
        package_id: str,
        *,
        principal: Principal,
        owner_scope: str | None,
        status: str | None,
        limit: int,
        cursor: str | None,
    ) -> _RunListOut:
        self.calls.append(("list_runs", (package_id, owner_scope, status, limit, cursor)))
        return _RunListOut(
            items=[],
            nextCursor=None,
            hasMore=False,
            echo={"packageId": package_id, "ownerScope": owner_scope, "status": status, "limit": limit, "cursor": cursor},
        )

    async def prepare_self_package(self, principal: Principal, package_id: str, req: Any) -> SelfPackagePrepareResponse:
        self.calls.append(("prepare_self_package", (principal.user_id, package_id, sorted(req.inputValues.keys()))))
        return SelfPackagePrepareResponse(costPlan={"planned": float(len(req.inputValues))}, billable=True)


class _FakeCreditService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def balance(self, user_id: str) -> CreditBalanceResponse:
        self.calls.append(("balance", (user_id,)))
        return CreditBalanceResponse(balance=12.5, reserved=1.25, available=12.5, revision=4, unlimited=False)


class _FakeAssetService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def read_version_media_bytes(
        self,
        asset_id: str,
        version: int,
        *,
        expected_kind: str,
        principal: Principal,
        max_bytes: int | None = None,
    ) -> Any:
        self.calls.append(("read_version_media_bytes", (asset_id, version, expected_kind, principal.user_id, max_bytes)))
        return SimpleNamespace(
            asset_id=asset_id,
            version=version,
            filename=f"{asset_id}-v{version}.png",
            mime_type="image/png",
            content=PNG_BYTES,
        )

    async def upload_asset(
        self,
        *,
        raw_bytes: bytes,
        raw_filename_header: str | None,
        asset_id: str | None,
        name: str | None,
        kind: str,
        project: str,
        owner_user_id: str | None,
        expected_revision: int | None,
        enforce_quota: bool,
        quota_key: str | None = None,
    ) -> _AssetOut:
        self.calls.append(("upload_asset", (asset_id, kind, project, owner_user_id, enforce_quota, quota_key, raw_filename_header)))
        return _AssetOut(
            assetId=asset_id or "fallback-id",
            name=name or "",
            kind=kind,
            project=project,
            byteLength=len(raw_bytes),
            ownerUserId=owner_user_id,
            enforceQuota=enforce_quota,
            quotaKey=quota_key,
        )

    async def list_assets(
        self,
        *,
        owner_user_id: str | None,
        kind: str | None,
        q: str | None,
        limit: int,
        cursor: str | None,
    ) -> _AssetListOut:
        self.calls.append(("list_assets", (owner_user_id, kind, q, limit, cursor)))
        return _AssetListOut(items=[], nextCursor=None, hasMore=False, echo={"kind": kind, "q": q, "limit": limit, "cursor": cursor})


class _FakeRunService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.files: dict[tuple[str, str], tuple[bytes, str]] = {
            ("child-1", "out.png"): (PNG_BYTES, "image/png"),
            ("child-1", "doc.txt"): (b"not-image", "text/plain"),
            ("child-big", "huge.png"): (b"x" * (4 * 1024 * 1024 + 8), "image/png"),
        }

    async def read_run_media(self, run_id: str, filename: str, *, owner_scope: str | None = None) -> OperationResult:
        self.calls.append(("read_run_media", (run_id, filename, owner_scope)))
        item = self.files.get((run_id, filename))
        if item is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "子任务媒体不存在")
        raw, mime = item
        return OperationResult(status_code=200, raw_body=raw, media_type=mime)


@dataclass
class _Env:
    app: FastAPI
    router: Any
    pkg_service: _FakePackageService
    credit_service: _FakeCreditService | None
    asset_service: _FakeAssetService | None
    run_service: _FakeRunService | None


def _build_env(
    packages: list[CodePackageSummary],
    principal: Principal | None,
    *,
    has_credits: bool = True,
    has_assets: bool = True,
    has_runs: bool = True,
    public_user_only: bool = False,
    mount_root_mcp: bool = True,
) -> _Env:
    pkg_service = _FakePackageService(packages)
    credit_service = _FakeCreditService() if has_credits else None
    asset_service = _FakeAssetService() if has_assets else None
    run_service = _FakeRunService() if has_runs else None

    app = FastAPI()

    @app.middleware("http")
    async def _fixed_rid(request: Request, call_next: Any) -> Any:
        request.state.request_id = FIXED_RID
        request.state.log_started_at = time.perf_counter()
        return await call_next(request)

    install_error_handlers(app, redact_errors=False)

    async def resolve_context(_request: Request) -> RequestContext:
        return RequestContext(
            request_id=FIXED_RID,
            public_user_only=public_user_only,
            is_public_entry=public_user_only,
            principal=principal,
        )

    router = package_mcp.create_package_mcp_router(
        pkg_service,  # type: ignore[arg-type]
        resolve_context,
        run_service=run_service,  # type: ignore[arg-type]
        credit_service=credit_service,  # type: ignore[arg-type]
        asset_service=asset_service,  # type: ignore[arg-type]
        release_id=RELEASE_ID,
        mount_root_mcp=mount_root_mcp,
    )
    app.include_router(router)
    return _Env(app, router, pkg_service, credit_service, asset_service, run_service)


async def _http_surface_snapshot() -> dict[str, Any]:
    """Deterministic HTTP matrix over package/base MCP (fresh env per scenario)."""
    records: dict[str, list[Any]] = {"package_rpc": [], "root_and_base_rpc": [], "service_combos": []}
    fixed_pkgs = [
        _synthetic_package_cases()[0].model_copy(deep=True, update={"packageId": "syn_explicit"}),
        _synthetic_package_cases()[2].model_copy(deep=True, update={"packageId": "syn_fallback_select"}),
        _synthetic_package_cases()[7].model_copy(deep=True, update={"packageId": "syn_disabled_mcp"}),
    ]
    user = Principal("u-one", "One", "user", True, package_ids=("syn_explicit",))
    multi_user = Principal("u-multi", "Multi", "user", True, package_ids=("syn_explicit", "syn_fallback_select"))

    env = _build_env(fixed_pkgs, user)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://mcp.test") as client:
        for method, params in [
            ("initialize", {}),
            ("notifications/initialized", {}),
            ("tools/list", {}),
            ("resources/list", {}),
            ("resources/read", {"uri": "pkg://syn_explicit/info"}),
            ("resources/read", {"uri": "pkg://syn_explicit/state/main-state"}),
            ("resources/read", {"uri": "pkg://syn_explicit/state/extra-state"}),
            ("resources/read", {"uri": "pkg://syn_explicit/state/nope"}),
        ]:
            r = await client.post("/mcp/packages/syn_explicit", json={"jsonrpc": "2.0", "id": 7, "method": method, "params": params})
            records["package_rpc"].append([method, params.get("uri"), r.status_code, r.headers.get("cache-control"), r.json()])
        env.pkg_service.kv[("syn_explicit", "extra-state")] = PackageKvReadResponse(
            packageId="syn_explicit", key="extra-state", revision=3, value={"a": [1, 2]}, updatedAt=FIXED_NOW
        )
        r = await client.post(
            "/mcp/packages/syn_explicit",
            json={"jsonrpc": "2.0", "id": 8, "method": "resources/read", "params": {"uri": "pkg://syn_explicit/state/extra-state"}},
        )
        records["package_rpc"].append(["state_initialized", r.status_code, r.json()])

    env_base = _build_env(fixed_pkgs, multi_user)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_base.app), base_url="http://mcp.test") as client:
        for method, params in [
            ("initialize", {}),
            ("tools/list", {}),
            ("resources/list", {}),
            ("resources/read", {"uri": "zane://packages"}),
        ]:
            r = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 9, "method": method, "params": params})
            records["root_and_base_rpc"].append([method, r.status_code, r.json()])

    for hc, ha, hr in BOOL_FLAGS:
        env_c = _build_env(fixed_pkgs, user, has_credits=hc, has_assets=ha, has_runs=hr)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_c.app), base_url="http://mcp.test") as client:
            r = await client.post(
                "/mcp/packages/syn_explicit",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            )
            tools = r.json()["result"]["tools"]
            records["service_combos"].append([int(hc), int(ha), int(hr), tools])
    return records


async def _compute_http_digests() -> dict[str, str]:
    snap = await _http_surface_snapshot()
    return {k: _digest(v) for k, v in snap.items()} | {"combined": _digest(snap)}


class PackageMcpContractSurfaceTest(unittest.IsolatedAsyncioTestCase):
    def test_pure_function_baseline_digests(self) -> None:
        self.assertTrue(BASELINE_PURE_DIGESTS, "baseline digests must be recorded")
        self.assertEqual(_compute_pure_digests(), BASELINE_PURE_DIGESTS)

        # Explicit non-digest sanity assertions for diagnosability
        base_full = package_mcp._base_tool_definitions(has_credits=True, has_assets=True, has_runs=True)
        self.assertEqual(
            [t["name"] for t in base_full],
            [
                "get_current_user",
                "list_packages",
                "get_run_status",
                "wait_run",
                "cancel_run",
                "view_run_image",
                "get_account_credits",
                "view_asset_image",
                "upload_media",
                "list_my_assets",
            ],
        )
        base_none = package_mcp._base_tool_definitions(has_credits=False, has_assets=False, has_runs=False)
        self.assertEqual([t["name"] for t in base_none], ["get_current_user", "list_packages", "get_run_status", "wait_run", "cancel_run"])
        base_bool_credits = package_mcp._project_package_actions(
            _make_pkg("p_bool", pricing={"base": True, "items": {"x": {"credits": True}}}, mcp={"toolName": "t"})
        )
        self.assertNotIn("参考积分上限", base_bool_credits[0].description)
        drama = next(package for package in _real_package_summaries() if package.packageId == "drama_studio")
        assemble = next(action for action in package_mcp._project_package_actions(drama) if action.action == "assemble_episode")
        properties = assemble.input_schema["properties"]
        self.assertEqual(properties["export_backend"]["type"], "string")
        self.assertEqual(properties["export_backend"]["enum"], ["ffmpeg", "concat"])
        self.assertEqual(properties["export_backend"]["default"], "concat")
        self.assertEqual(properties["export_backend_fallback"]["type"], "boolean")
        self.assertIs(properties["export_backend_fallback"]["default"], True)
        self.assertEqual(properties["auto_j_cut_sec"]["type"], "number")
        self.assertEqual(properties["auto_j_cut_sec"]["default"], 0)
        self.assertEqual(list(assemble.required_fields), ["series", "episode_no"])

    async def test_http_surface_baseline_digests(self) -> None:
        self.assertTrue(BASELINE_HTTP_DIGESTS, "HTTP baseline digests must be recorded")
        self.assertEqual(await _compute_http_digests(), BASELINE_HTTP_DIGESTS)

    async def test_initialize_notifications_and_405_methods(self) -> None:
        pkgs = [_synthetic_package_cases()[0]]
        user = Principal("u1", "U1", "user", True, package_ids=("syn_explicit",))
        env = _build_env(pkgs, user)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://mcp.test") as client:
            for path, expected_server in [
                ("/mcp/packages/syn_explicit", {"name": "zane-package-syn_explicit", "version": "1.2.3"}),
                ("/mcp", {"name": "zane-package-syn_explicit", "version": "1.2.3"}),
            ]:
                r = await client.post(path, json={"jsonrpc": "2.0", "id": "init-1", "method": "initialize", "params": {}})
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.headers.get("x-request-id"), FIXED_RID)
                self.assertEqual(r.headers.get("cache-control"), "no-store")
                self.assertEqual(
                    r.json()["result"],
                    {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}, "resources": {}}, "serverInfo": expected_server},
                )
                rn = await client.post(path, json={"jsonrpc": "2.0", "id": "n-1", "method": "notifications/initialized"})
                self.assertEqual(rn.json()["result"], {})

            for path, label in [("/mcp", "/mcp"), ("/mcp/packages/syn_explicit", "/mcp/packages/syn_explicit")]:
                for http_method in ("GET", "DELETE"):
                    resp = await client.request(http_method, path)
                    self.assertEqual(resp.status_code, 405)
                    self.assertEqual(resp.headers.get("allow"), "POST")
                    self.assertEqual(resp.headers.get("cache-control"), "no-store")
                    self.assertEqual(
                        resp.json(),
                        {
                            "error": f"Streamable HTTP {label} 仅支持 POST",
                            "code": "METHOD_NOT_ALLOWED",
                            "requestId": FIXED_RID,
                        },
                    )

        env_no_root = _build_env(pkgs, user, mount_root_mcp=False)
        paths = {getattr(r, "path", None) for r in env_no_root.router.routes}
        self.assertIn("/mcp/packages/{package_id}", paths)
        self.assertNotIn("/mcp", paths)
        mcp_routes = [r for r in env_no_root.router.routes if str(getattr(r, "path", "")).startswith("/mcp")]
        self.assertEqual(len(mcp_routes), 2)
        for route in mcp_routes:
            self.assertFalse(route.include_in_schema)
        env_with_root = _build_env(pkgs, user, mount_root_mcp=True)
        root_mcp_routes = [r for r in env_with_root.router.routes if str(getattr(r, "path", "")).startswith("/mcp")]
        self.assertEqual(len(root_mcp_routes), 4)
        for route in root_mcp_routes:
            self.assertFalse(route.include_in_schema)

    async def test_jsonrpc_protocol_error_branches(self) -> None:
        pkgs = [_synthetic_package_cases()[0]]
        user = Principal("u1", "U1", "user", True, package_ids=("syn_explicit",))
        env = _build_env(pkgs, user)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://mcp.test") as client:
            path = "/mcp/packages/syn_explicit"
            for payload, code in [
                ([1, 2], -32600),
                ({"jsonrpc": "1.0", "id": 1, "method": "tools/list"}, -32600),
                ({"jsonrpc": "2.0", "id": 1}, -32600),
                ({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": [1]}, -32602),
                ({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": 123}}, -32602),
                ({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "estimate_cost", "arguments": [1]}}, -32602),
                ({"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": 123}}, -32602),
            ]:
                r = await client.post(path, json=payload)
                self.assertEqual(r.status_code, 200)
                body = r.json()
                self.assertNotIn("result", body)
                self.assertEqual(body["error"]["code"], code, body)

            # Falsy non-dict params/arguments collapse to {} via `or {}` — pin exact behavior
            r_falsy = await client.post(path, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": []})
            self.assertIn("result", r_falsy.json())
            r_falsy_args = await client.post(
                path,
                json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "estimate_cost", "arguments": []}},
            )
            self.assertFalse(r_falsy_args.json()["result"]["isError"])

            r_nf = await client.post(path, json={"jsonrpc": "2.0", "id": 4, "method": "does/not/exist"})
            self.assertEqual(r_nf.json()["error"], {"code": -32601, "message": "Method not found: does/not/exist"})

            r_uri = await client.post(path, json={"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "pkg://x/missing"}})
            self.assertEqual(r_uri.json()["error"]["code"], -32004)

            # Base MCP protocol guards via root multi-package binding
            multi = Principal("u-m", "M", "user", True, package_ids=("syn_explicit", "syn_fallback_select"))
            env_b = _build_env(pkgs + [_synthetic_package_cases()[2]], multi)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_b.app), base_url="http://mcp.test") as bc:
                rb = await bc.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": "bad"})
                self.assertEqual(rb.json()["error"]["code"], -32602)
                rb2 = await bc.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "nope"})
                self.assertEqual(rb2.json()["error"]["code"], -32601)
                rb3 = await bc.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": "zane://nope"}})
                self.assertEqual(rb3.json()["error"]["code"], -32004)

            # Invalid JSON -> HTTP 400 INVALID_JSON; oversized Content-Length -> HTTP 413 PAYLOAD_TOO_LARGE
            bad_json = await client.post(path, content=b"{not-json", headers={"Content-Type": "application/json"})
            self.assertEqual(bad_json.status_code, 400)
            self.assertEqual(bad_json.json()["code"], "INVALID_JSON")

            req = client.build_request("POST", path, content=b"{}")
            req.headers["Content-Length"] = str(33 * 1024 * 1024)
            big = await client.send(req)
            self.assertEqual(big.status_code, 413)
            self.assertEqual(big.json()["code"], "PAYLOAD_TOO_LARGE")

    async def test_auth_acl_and_disabled_mcp_guards(self) -> None:
        pkgs = [_synthetic_package_cases()[0], _synthetic_package_cases()[2], _synthetic_package_cases()[7]]

        # Anonymous
        env_anon = _build_env(pkgs, None)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_anon.app), base_url="http://mcp.test") as c:
            r = await c.post("/mcp/packages/syn_explicit", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(r.status_code, 401)
            self.assertEqual(r.json()["code"], "AUTH_REQUIRED")

        # Disabled account
        env_off = _build_env(pkgs, Principal("u-off", "Off", "user", False, package_ids=("syn_explicit",)))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_off.app), base_url="http://mcp.test") as c:
            r = await c.post("/mcp/packages/syn_explicit", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(r.status_code, 401)
            self.assertEqual(r.json()["code"], "ACCOUNT_DISABLED")

        # public_user_only admin guard
        env_pub_admin = _build_env(pkgs, Principal("a1", "A", "admin", True), public_user_only=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_pub_admin.app), base_url="http://mcp.test") as c:
            r = await c.post("/mcp/packages/syn_explicit", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(r.status_code, 403)
            self.assertEqual(r.json()["code"], "PUBLIC_USER_ONLY")

        # Cross-package ACL and unknown package
        user = Principal("u1", "U", "user", True, package_ids=("syn_explicit",))
        env = _build_env(pkgs, user)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://mcp.test") as c:
            r_acl = await c.post("/mcp/packages/syn_fallback_select", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(r_acl.status_code, 403)
            self.assertEqual(r_acl.json()["code"], "PACKAGE_ACCESS_DENIED")
            # ACL is checked before manifest lookup: unauthorized unknown id -> 403
            r_nf_unauth = await c.post("/mcp/packages/does_not_exist", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(r_nf_unauth.status_code, 403)
            self.assertEqual(r_nf_unauth.json()["code"], "PACKAGE_ACCESS_DENIED")
            # Authorized id (in package_ids) that is not in manifests -> 404 PACKAGE_NOT_FOUND
            u_ghost = Principal("u-g", "G", "user", True, package_ids=("syn_explicit", "ghost_pkg"))
            env_g = _build_env(pkgs, u_ghost)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_g.app), base_url="http://mcp.test") as cg:
                r_nf = await cg.post("/mcp/packages/ghost_pkg", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                self.assertEqual(r_nf.status_code, 404)
                self.assertEqual(r_nf.json()["code"], "PACKAGE_NOT_FOUND")

        # mcp.enabled=False -> 404 PACKAGE_MCP_DISABLED (checked before reading JSON body)
        admin = Principal("a1", "A", "admin", True)
        env_dis = _build_env(pkgs, admin)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_dis.app), base_url="http://mcp.test") as c:
            r_dis = await c.post("/mcp/packages/syn_disabled_mcp", content=b"not-json", headers={"Content-Type": "application/json"})
            self.assertEqual(r_dis.status_code, 404)
            self.assertEqual(r_dis.json()["code"], "PACKAGE_MCP_DISABLED")
            self.assertEqual(r_dis.json()["error"], "该场景包未启用 MCP 服务: syn_disabled_mcp")
            # Disabled MCP package excluded from list_packages and zane://packages
            lp = await c.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_packages", "arguments": {}}},
            )
            listed_ids = [p["packageId"] for p in lp.json()["result"]["structuredContent"]["data"]["packages"]]
            self.assertEqual(listed_ids, ["syn_explicit", "syn_fallback_select"])
            zr = await c.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": "zane://packages"}},
            )
            zdoc = json.loads(zr.json()["result"]["contents"][0]["text"])
            self.assertEqual([p["packageId"] for p in zdoc["packages"]], ["syn_explicit", "syn_fallback_select"])

        # Single-package user bound to an mcp.enabled=False package via /mcp also gets PACKAGE_MCP_DISABLED
        u_dis = Principal("u-d", "D", "user", True, package_ids=("syn_disabled_mcp",))
        env_ud = _build_env(pkgs, u_dis)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_ud.app), base_url="http://mcp.test") as c:
            r_ud = await c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(r_ud.status_code, 404)
            self.assertEqual(r_ud.json()["code"], "PACKAGE_MCP_DISABLED")

    async def test_root_mcp_resolution_matrix(self) -> None:
        p1 = _synthetic_package_cases()[0].model_copy(deep=True, update={"packageId": "p1"})
        p2 = _synthetic_package_cases()[0].model_copy(deep=True, update={"packageId": "p2"})

        cases = [
            (Principal("u1", "U1", "user", True, package_ids=("p1",)), [p1, p2], "p1"),
            (Principal("u2", "U2", "user", True, package_ids=("p1", "p2")), [p1, p2], "base"),
            (Principal("u3", "U3", "user", True, package_ids=()), [p1], "base"),
            # Non-admin with 2 package_ids but only 1 visible in list_self_packages resolves to that 1 package
            (Principal("u4", "U4", "user", True, package_ids=("p1", "p_missing")), [p1], "p1"),
            (Principal("a1", "A", "admin", True), [p1], "p1"),
            (Principal("a2", "A", "admin", True), [p1, p2], "base"),
        ]
        for principal, pkgs, expected in cases:
            env = _build_env(pkgs, principal)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://mcp.test") as c:
                r = await c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
                name = r.json()["result"]["serverInfo"]["name"]
                expected_name = "zane-base-mcp" if expected == "base" else f"zane-package-{expected}"
                self.assertEqual(name, expected_name, principal)

    async def test_resources_state_and_kv_error_envelopes(self) -> None:
        pkg = _synthetic_package_cases()[0]
        admin = Principal("a1", "A", "admin", True)
        env = _build_env([pkg], admin)
        env.pkg_service.kv_errors[("syn_explicit", "extra-state")] = ApiError(503, "KV_UNAVAILABLE", "kv down at C:\\secret\\kv.db token=abc123")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://mcp.test") as c:
            path = "/mcp/packages/syn_explicit"
            r_un = await c.post(path, json={"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": "pkg://syn_explicit/state/main-state"}})
            doc_un = json.loads(r_un.json()["result"]["contents"][0]["text"])
            self.assertEqual(
                doc_un,
                {"packageId": "syn_explicit", "key": "main-state", "initialized": False, "revision": 0, "value": None},
            )
            self.assertNotIn("updatedAt", doc_un)

            env.pkg_service.kv[("syn_explicit", "main-state")] = PackageKvReadResponse(
                packageId="syn_explicit", key="main-state", revision=5, value={"x": True}, updatedAt=FIXED_NOW
            )
            r_in = await c.post(path, json={"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": "pkg://syn_explicit/state/main-state"}})
            doc_in = json.loads(r_in.json()["result"]["contents"][0]["text"])
            self.assertEqual(doc_in, {"packageId": "syn_explicit", "key": "main-state", "initialized": True, "revision": 5, "updatedAt": FIXED_NOW, "value": {"x": True}})

            # Non-404 ApiError -> JSON-RPC -32000 over HTTP 200, message not redacted even on public_user_only path
            u_pub = Principal("u1", "U", "user", True, package_ids=("syn_explicit",))
            env_pub2 = _build_env([pkg], u_pub, public_user_only=True)
            env_pub2.pkg_service.kv_errors[("syn_explicit", "main-state")] = env.pkg_service.kv_errors[("syn_explicit", "extra-state")]
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_pub2.app), base_url="http://mcp.test") as cp:
                rp = await cp.post(path, json={"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": "pkg://syn_explicit/state/main-state"}})
                self.assertEqual(rp.status_code, 200)
                self.assertEqual(rp.json()["error"]["code"], -32000)
                self.assertEqual(rp.json()["error"]["message"], "kv down at C:\\secret\\kv.db token=abc123")

            r_info = await c.post(path, json={"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": "pkg://syn_explicit/info"}})
            info_doc = json.loads(r_info.json()["result"]["contents"][0]["text"])
            self.assertEqual(
                set(info_doc.keys()),
                {"packageId", "title", "version", "summary", "description", "pricing", "tools", "inputs"},
            )
            self.assertEqual(info_doc["packageId"], "syn_explicit")

    async def test_service_call_sequences_and_aux_tools(self) -> None:
        pkgs = [
            _synthetic_package_cases()[0].model_copy(deep=True),
            _synthetic_package_cases()[2].model_copy(deep=True),
            _synthetic_package_cases()[9].model_copy(deep=True),  # syn_text_only_media_flag
        ]
        admin = Principal("a1", "A", "admin", True)
        user = Principal("u1", "U", "user", True, package_ids=("syn_explicit", "syn_fallback_select"))
        env = _build_env(pkgs, admin)
        ps = env.pkg_service
        ps.runs["run-a"] = _run_detail("run-a", "syn_explicit", status="completed")
        ps.outputs["run-a"] = _run_outputs("run-a", "syn_explicit", [("/api/v1/self/runs/child-1/media/out.png", "image")])
        ps.runs["run-other"] = _run_detail("run-other", "syn_fallback_select", status="completed")

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://mcp.test") as c:
            pkg_path = "/mcp/packages/syn_explicit"

            async def call(path: str, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[str, tuple[Any, ...]]]]:
                before = len(ps.calls)
                r = await c.post(path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
                self.assertEqual(r.status_code, 200, r.text)
                res = r.json()["result"]
                # Strip router-level preamble (package authorization / root package resolution)
                # so `calls` captures tool-dispatch service calls in exact order.
                dispatch_calls = [c for c in ps.calls[before:] if c[0] not in ("get_authorized_package_summary", "list_self_packages")]
                return res["structuredContent"], dispatch_calls

            # get_run_status cross-package: 404, no outputs read
            sc, calls = await call(pkg_path, "get_run_status", {"packageRunId": "run-other"})
            self.assertFalse(sc["ok"])
            self.assertEqual(sc["error"]["code"], "OBJECT_NOT_FOUND")
            self.assertEqual(sc["error"]["outcome"], "rejected")
            self.assertEqual(sc["error"]["recovery"], "fix_and_retry")
            self.assertEqual([x[0] for x in calls], ["get_self_run_by_id"])

            # base get_run_status does NOT filter by packageId
            sc_b, calls_b = await call("/mcp", "get_run_status", {"packageRunId": "run-other"})
            self.assertTrue(sc_b["ok"])
            self.assertEqual(sc_b["data"]["packageId"], "syn_fallback_select")
            self.assertEqual([x[0] for x in calls_b], ["get_self_run_by_id", "get_self_run_outputs"])

            # cancel_run: package path calls cancel_run directly; base prefetches get_self_run_by_id first
            sc_c, calls_c = await call(pkg_path, "cancel_run", {"packageRunId": "run-a"})
            self.assertTrue(sc_c["ok"])
            self.assertEqual(calls_c, [("cancel_run", ("syn_explicit", "run-a", "a1", "mcp_cancelled"))])
            sc_cb, calls_cb = await call("/mcp", "cancel_run", {"packageRunId": "run-a", "reason": "用户取消"})
            self.assertTrue(sc_cb["ok"])
            self.assertEqual(
                [x[0] for x in calls_cb],
                ["get_self_run_by_id", "cancel_run"],
            )
            self.assertEqual(calls_cb[1], ("cancel_run", ("syn_explicit", "run-a", "a1", "用户取消")))

            # get_account_credits: admin unlimited=True
            sc_cr, _ = await call(pkg_path, "get_account_credits", {})
            self.assertTrue(sc_cr["data"]["unlimited"])
            self.assertEqual(sc_cr["data"]["balance"], 12.5)

            # list_runs and estimate_cost validation
            for bad_args in [{"status": 123}, {"limit": True}, {"cursor": 5}]:
                sc_lr, _ = await call(pkg_path, "list_runs", bad_args)
                self.assertEqual(sc_lr["error"]["code"], "INVALID_REQUEST")
            sc_est_bad, _ = await call(pkg_path, "estimate_cost", {"inputValues": "not-dict"})
            self.assertEqual(sc_est_bad["error"]["code"], "INVALID_REQUEST")
            sc_est_ok, _ = await call(pkg_path, "estimate_cost", {"inputValues": {"a": 1, "b": 2}})
            self.assertTrue(sc_est_ok["ok"])
            self.assertEqual(sc_est_ok["data"]["costPlan"], {"planned": 2.0})

            # TOOL_UNAVAILABLE exact message/outcome/recovery on package vs base
            sc_u1, _ = await call(pkg_path, "not_a_real_tool", {})
            self.assertEqual(
                sc_u1["error"],
                {
                    "code": "TOOL_UNAVAILABLE",
                    "message": "当前场景包未开放该工具: not_a_real_tool",
                    "outcome": "not_executed",
                    "recovery": "check_tool_catalog",
                },
            )
            sc_u2, _ = await call("/mcp", "not_a_real_tool", {})
            self.assertEqual(sc_u2["error"]["message"], "基础 MCP 未开放该工具: not_a_real_tool")
            self.assertEqual(sc_u2["error"]["outcome"], "not_executed")
            self.assertEqual(sc_u2["error"]["recovery"], "check_tool_catalog")

            # upload_media on text-only package: TOOL_UNAVAILABLE on package, succeeds on base with mcp:base project
            text_pkg_path = "/mcp/packages/syn_text_only_media_flag"
            sc_up_pkg, _ = await call(text_pkg_path, "upload_media", {"fileName": "a.png", "contentBase64": base64.b64encode(PNG_BYTES).decode()})
            self.assertEqual(sc_up_pkg["error"]["code"], "TOOL_UNAVAILABLE")
            sc_up_base, _ = await call("/mcp", "upload_media", {"fileName": "a.png", "contentBase64": base64.b64encode(PNG_BYTES).decode(), "createId": "fixed-asset-1"})
            self.assertTrue(sc_up_base["ok"])
            self.assertEqual(sc_up_base["data"]["project"], "mcp:base")

            # upload_media input validation on media-enabled package
            for bad_up in [
                {"fileName": "", "contentBase64": "eA=="},
                {"fileName": "a.png", "contentBase64": "!!!not-base64!!!"},
                {"fileName": "a.png", "contentBase64": "", "kind": "doc"},
                {"fileName": "a.png", "contentBase64": base64.b64encode(PNG_BYTES).decode(), "kind": "doc"},
                {"fileName": "a.png", "contentBase64": base64.b64encode(PNG_BYTES).decode(), "name": 123},
            ]:
                sc_up_err, _ = await call(pkg_path, "upload_media", bad_up)
                self.assertEqual(sc_up_err["error"]["code"], "INVALID_REQUEST", bad_up)
            sc_up_ok, _ = await call(pkg_path, "upload_media", {"fileName": "a.png", "contentBase64": base64.b64encode(PNG_BYTES).decode(), "createId": "fixed-asset-2"})
            self.assertTrue(sc_up_ok["ok"])
            self.assertEqual(sc_up_ok["data"]["project"], "pkg:syn_explicit")
            self.assertEqual(sc_up_ok["data"]["enforceQuota"], False)  # admin enforce_quota=False

            # Omitted createId falls back to mcp-<16 hex chars>
            import re as _re

            sc_up_rand, _ = await call(pkg_path, "upload_media", {"fileName": "a.png", "contentBase64": base64.b64encode(PNG_BYTES).decode()})
            self.assertTrue(sc_up_rand["ok"])
            self.assertIsNotNone(_re.fullmatch(r"mcp-[0-9a-f]{16}", sc_up_rand["data"]["assetId"]))

            # view_asset_image validation & image block
            sc_va_bad, _ = await call(pkg_path, "view_asset_image", {"assetId": "a1", "version": True})
            self.assertEqual(sc_va_bad["error"]["code"], "INVALID_REQUEST")
            r_img = await c.post(
                pkg_path,
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "view_asset_image", "arguments": {"assetId": "asset-9", "version": 2}}},
            )
            img_res = r_img.json()["result"]
            self.assertEqual(len(img_res["content"]), 2)
            self.assertEqual(img_res["content"][1], {"type": "image", "data": base64.b64encode(PNG_BYTES).decode("ascii"), "mimeType": "image/png"})
            self.assertEqual(img_res["structuredContent"]["data"]["assetId"], "asset-9")

            # view_run_image branches: run media URL, asset URL, unsupported URL, non-image mime, oversized, bad index
            ps.runs["run-img"] = _run_detail("run-img", "syn_explicit")
            ps.outputs["run-img"] = _run_outputs(
                "run-img",
                "syn_explicit",
                [
                    ("/api/v1/self/runs/child-1/media/out.png", "image"),
                    ("/api/v1/assets/asset-77/versions/3/media", "image"),
                    ("https://example.com/pic.png", "image"),
                    ("/api/v1/self/runs/child-1/media/doc.txt", "image"),
                ],
            )
            r_ri0 = await c.post(pkg_path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "view_run_image", "arguments": {"packageRunId": "run-img", "mediaIndex": 0}}})
            self.assertFalse(r_ri0.json()["result"]["isError"])
            self.assertEqual(env.run_service.calls[-1][0], "read_run_media")
            self.assertIsNone(env.run_service.calls[-1][1][2])  # admin owner_scope=None

            # non-admin owner_scope passed to run_service and cross-package list_packages
            env_u = _build_env(pkgs, user)
            env_u.pkg_service.runs["run-img"] = ps.runs["run-img"].model_copy(deep=True)
            env_u.pkg_service.outputs["run-img"] = ps.outputs["run-img"].model_copy(deep=True)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_u.app), base_url="http://mcp.test") as cu:
                ru = await cu.post(pkg_path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "view_run_image", "arguments": {"packageRunId": "run-img", "mediaIndex": 0}}})
                self.assertFalse(ru.json()["result"]["isError"])
                self.assertEqual(env_u.run_service.calls[-1][1][2], "u1")

            for idx, expected_code in [
                (1, None),  # asset URL branch
                (2, "UNSUPPORTED_MEDIA_URL"),
                (3, "NOT_AN_IMAGE"),
                (4, "RUN_IMAGE_NOT_FOUND"),
                (-1, "INVALID_REQUEST"),
                (True, "INVALID_REQUEST"),
            ]:
                rr = await c.post(pkg_path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "view_run_image", "arguments": {"packageRunId": "run-img", "mediaIndex": idx}}})
                sc_r = rr.json()["result"]["structuredContent"]
                if expected_code is None:
                    self.assertTrue(sc_r["ok"], sc_r)
                    self.assertEqual(sc_r["data"]["assetId"], "asset-77")
                    self.assertEqual(sc_r["data"]["version"], 3)
                else:
                    self.assertEqual(sc_r["error"]["code"], expected_code, (idx, sc_r))

    async def test_wait_run_timeout_and_bounds(self) -> None:
        pkg = _synthetic_package_cases()[0]
        user = Principal("u1", "U", "user", True, package_ids=("syn_explicit",))
        env = _build_env([pkg], user)
        env.pkg_service.runs["run-done"] = _run_detail("run-done", "syn_explicit", status="completed")
        env.pkg_service.runs["run-slow"] = _run_detail("run-slow", "syn_explicit", status="running")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://mcp.test") as c:
            path = "/mcp/packages/syn_explicit"
            for bad_t in [0, 31, True, 1.5, "5"]:
                r = await c.post(path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "wait_run", "arguments": {"packageRunId": "run-done", "timeoutSeconds": bad_t}}})
                self.assertEqual(r.json()["result"]["structuredContent"]["error"]["code"], "INVALID_REQUEST")

            r_done = await c.post(path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "wait_run", "arguments": {"packageRunId": "run-done", "timeoutSeconds": 1}}})
            data_done = r_done.json()["result"]["structuredContent"]["data"]
            self.assertFalse(data_done["timedOut"])

            r_slow = await c.post(path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "wait_run", "arguments": {"packageRunId": "run-slow", "timeoutSeconds": 1}}})
            data_slow = r_slow.json()["result"]["structuredContent"]["data"]
            self.assertTrue(data_slow["timedOut"])
            self.assertEqual(data_slow["status"], "running")

    async def test_tools_list_trimming_when_services_missing(self) -> None:
        pkg = _synthetic_package_cases()[0]  # has image_list media input
        user = Principal("u1", "U", "user", True, package_ids=("syn_explicit",))
        for hc, ha, hr in [(False, False, False), (True, False, True), (False, True, False)]:
            env = _build_env([pkg], user, has_credits=hc, has_assets=ha, has_runs=hr)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://mcp.test") as c:
                r = await c.post("/mcp/packages/syn_explicit", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                names = [t["name"] for t in r.json()["result"]["tools"]]
                self.assertEqual("get_account_credits" in names, hc)
                self.assertEqual("upload_media" in names, ha)  # pkg has media inputs
                self.assertEqual("view_asset_image" in names, ha)
                self.assertEqual("view_run_image" in names, hr)

                for tool_name, enabled in [
                    ("get_account_credits", hc),
                    ("view_asset_image", ha),
                    ("view_run_image", hr),
                ]:
                    rc = await c.post(
                        "/mcp/packages/syn_explicit",
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": {}}},
                    )
                    sc = rc.json()["result"]["structuredContent"]
                    if not enabled:
                        self.assertEqual(sc["error"]["code"], "TOOL_UNAVAILABLE", tool_name)

    async def test_action_tool_dispatch_and_argument_validation(self) -> None:
        # Case 1: action tools with explicit action + package inputs containing an "action" field
        p_sel = _synthetic_package_cases()[2].model_copy(deep=True, update={"packageId": "p_sel"})
        # Case 2: explicit action but package inputs WITHOUT an "action" field
        p_noact = _make_pkg(
            "p_noact",
            inputs=[{"key": "prompt", "type": "text", "required": True}],
            mcp={"actions": [{"action": "real_action", "toolName": "aliased_tool", "inputFields": ["prompt"], "requiredFields": ["prompt"]}]},
        )
        # Case 3: Fallback 3 single-action (act.action is None)
        p_single = _make_pkg(
            "p_single",
            inputs=[{"key": "prompt", "type": "text", "required": True}],
            mcp={"toolName": "gen_one"},
        )
        pkgs = [p_sel, p_noact, p_single]
        admin = Principal("a1", "A", "admin", True)
        env = _build_env(pkgs, admin)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://mcp.test") as c:
            async def call(path: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
                r = await c.post(path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
                return r.json()["result"]

            # Fallback 2 select options (whitespace stripped; "action" excluded from properties)
            r_sel_tools = await c.post("/mcp/packages/p_sel", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            sel_tool_names = [t["name"] for t in r_sel_tools.json()["result"]["tools"]]
            self.assertIn("run_a", sel_tool_names)
            self.assertIn("run_b", sel_tool_names)
            r_sel = await call("/mcp/packages/p_sel", "run_a", {"prompt": "hi", "clientRequestId": "req-sel-1"})
            self.assertFalse(r_sel["isError"], r_sel)
            snap_sel = r_sel["structuredContent"]["data"]["snapshot"]
            self.assertEqual(snap_sel["action"], "run_a")
            self.assertEqual(snap_sel["inputs"]["action"], "run_a")
            self.assertEqual(snap_sel["inputs"]["prompt"], "hi")

            # Aliased tool: toolName != action, package has no "action" input field -> inputs["action"] NOT injected
            r_al = await call("/mcp/packages/p_noact", "aliased_tool", {"prompt": "hello", "asyncMode": True, "clientRequestId": "req-al-1"})
            self.assertFalse(r_al["isError"], r_al)
            data_al = r_al["structuredContent"]["data"]
            self.assertEqual(data_al["packageRunId"], "req-al-1")
            self.assertEqual(data_al["status"], "running")
            self.assertEqual(data_al["snapshot"]["action"], "real_action")
            self.assertEqual(data_al["snapshot"]["inputs"], {"prompt": "hello"})

            # Fallback 3 act.action is None -> req.action None, inputs["action"] not injected
            r_s3 = await call("/mcp/packages/p_single", "gen_one", {"prompt": "single"})
            self.assertFalse(r_s3["isError"], r_s3)
            self.assertIsNone(r_s3["structuredContent"]["data"]["snapshot"]["action"])
            self.assertNotIn("action", r_s3["structuredContent"]["data"]["snapshot"]["inputs"])

            # Validation failures split by owner: the tool surface owns undeclared/invalid
            # transport arguments, the manifest input contract owns declared-field failures.
            path_noact = "/mcp/packages/p_noact"
            for bad_args in [
                {"prompt": "ok", "extra_field": 1},
                {"prompt": "ok", "clientRequestId": ""},
                {"prompt": "ok", "clientRequestId": "x" * 129},
                {"prompt": "ok", "clientRequestId": 123},
                {"prompt": "ok", "asyncMode": "true"},
            ]:
                r_bad = await call(path_noact, "aliased_tool", bad_args)
                self.assertTrue(r_bad["isError"], bad_args)
                self.assertEqual(r_bad["structuredContent"]["error"]["code"], "INVALID_REQUEST", bad_args)
                # ApiError(400, INVALID_REQUEST, ...) carries outcome=None -> router defaults
                self.assertEqual(r_bad["structuredContent"]["error"]["outcome"], "rejected")
                self.assertEqual(r_bad["structuredContent"]["error"]["recovery"], "fix_and_retry")
                self.assertNotIn("details", r_bad["structuredContent"]["error"])

            for bad_args, actual_type in [
                ({}, "missing"),  # absent required prompt
                ({"prompt": "   "}, "string"),  # whitespace-only required
                ({"prompt": None}, "null"),  # explicit null remains distinct from absence
            ]:
                r_bad = await call(path_noact, "aliased_tool", bad_args)
                self.assertTrue(r_bad["isError"], bad_args)
                error_bad = r_bad["structuredContent"]["error"]
                self.assertEqual(error_bad["code"], "PACKAGE_INPUT_INVALID", bad_args)
                self.assertEqual(error_bad["details"]["fieldPath"], "inputs.prompt", bad_args)
                self.assertEqual(error_bad["details"]["actualType"], actual_type, bad_args)
                # Input contract failures stop before execution, so the caller can fix and retry.
                self.assertEqual(error_bad["outcome"], "not_executed")
                self.assertEqual(error_bad["recovery"], "fix_arguments")

            # except ValidationError branch inside tools/call wrapper
            env_val = _build_env([p_noact], admin)
            env_val.pkg_service.validation_error_on_start = True
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_val.app), base_url="http://mcp.test") as cv:
                rv = await cv.post(
                    path_noact,
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "aliased_tool", "arguments": {"prompt": "ok"}}},
                )
                err_v = rv.json()["result"]["structuredContent"]["error"]
                self.assertEqual(
                    err_v,
                    {
                        "code": "INVALID_REQUEST",
                        "message": "工具参数校验失败",
                        "outcome": "not_executed",
                        "recovery": "fix_arguments",
                    },
                )

    async def test_public_user_only_error_redaction_and_outcome_defaults(self) -> None:
        sensitive_msg = "upstream failed token=sk-secret123 at C:\\Users\\Bob\\secret.txt via https://user:pw@example.com/cb"
        original = ApiError(400, "UPSTREAM_FAILED", sensitive_msg, outcome=None, recovery=None)

        p_simple = _make_pkg(
            "p_simple",
            inputs=[{"key": "prompt", "type": "text", "required": True}],
            mcp={"actions": [{"action": "go", "toolName": "go_tool", "inputFields": ["prompt"], "requiredFields": ["prompt"]}]},
        )
        env_priv2 = _build_env([p_simple], Principal("u1", "U", "user", True, package_ids=("p_simple",)), public_user_only=False)
        env_priv2.pkg_service.start_error = original
        env_pub2 = _build_env([p_simple], Principal("u1", "U", "user", True, package_ids=("p_simple",)), public_user_only=True)
        env_pub2.pkg_service.start_error = original

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_priv2.app), base_url="http://mcp.test") as cp_priv:
            r1 = await cp_priv.post(
                "/mcp/packages/p_simple",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "go_tool", "arguments": {"prompt": "hi"}}},
            )
            err1 = r1.json()["result"]["structuredContent"]["error"]
            self.assertEqual(err1, {"code": "UPSTREAM_FAILED", "message": sensitive_msg, "outcome": "rejected", "recovery": "fix_and_retry"})
            self.assertEqual(r1.json()["result"]["content"][0]["text"], json.dumps(r1.json()["result"]["structuredContent"], ensure_ascii=False))

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_pub2.app), base_url="http://mcp.test") as cp_pub:
            r2 = await cp_pub.post(
                "/mcp/packages/p_simple",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "go_tool", "arguments": {"prompt": "hi"}}},
            )
            err2 = r2.json()["result"]["structuredContent"]["error"]
            self.assertEqual(err2["message"], redact_error_text(sensitive_msg))
            self.assertNotEqual(err2["message"], sensitive_msg)
            self.assertEqual(err2["code"], "UPSTREAM_FAILED")
            self.assertEqual(err2["outcome"], "rejected")

        # Custom outcome/recovery preserved
        custom_err = ApiError(409, "CONFLICT_X", "conflict", outcome="already_applied", recovery="refresh_state")
        env_priv2.pkg_service.start_error = custom_err
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env_priv2.app), base_url="http://mcp.test") as cp_c:
            rc = await cp_c.post(
                "/mcp/packages/p_simple",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "go_tool", "arguments": {"prompt": "hi"}}},
            )
            err_c = rc.json()["result"]["structuredContent"]["error"]
            self.assertEqual(err_c["outcome"], "already_applied")
            self.assertEqual(err_c["recovery"], "refresh_state")


if __name__ == "__main__":
    unittest.main()
