"""Extension contracts for the short-drama packages."""
from __future__ import annotations

from typing import Any

from ..operator_episode import (
    BASE,
    TOOLS,
    EpisodeOperator,
    operator_tools,
    register_episode_operator,
    resolve_scope,
)
from ..runtime import _EPISODE_FILENAME
from ..segment_audio import export_segment_audio
from .contract import AdminMcpContribution, ExtensionContract, InputCompatibilityPolicy


# Original platform title labels; keep these values distinct from admin-view copy.
LEGACY_ACTION_LABELS: dict[str, str] = {
    "create_series": "建剧",
    "update_series": "更新全局设定",
    "delete_series": "删除系列",
    "ideate_topics": "爆款选题",
    "create_story": "故事创作",
    "adapt_source": "长文改编",
    "adapt_long_text": "长文改编",
    "create_episode": "建集",
    "design_plan": "短视频策划",
    "design_short_video": "短视频策划",
    "generate_assets": "视觉定妆",
    "manage_assets": "资产管理",
    "design_visual_assets": "视觉定妆",
    "generate_storyboard": "分镜设计",
    "run_segment": "分段出片",
    "select_take": "选片",
    "upscale_segment": "超分增强",
    "rebuild_episode": "整集拼片",
    "assemble_episode": "整集拼片",
}


def _register_drama_operator(registry: Any, package_service: Any, auth_service: Any) -> None:
    register_episode_operator(registry, EpisodeOperator(package_service, auth_service))


_DRAMA_ADMIN_MCP = AdminMcpContribution(
    endpoint="/mcp/admin/drama-episodes",
    path_prefixes=(BASE + "/",),
    tool_names=TOOLS,
    scoped_tools=operator_tools,
    resolve_key=resolve_scope,
    key_header="x-zane-episode-key",
    doc_source="operator_episode.TOOLS",
    doc_note=" 运营分集工具；要求 admin 角色与分集操作凭据 |",
    register_operations=_register_drama_operator,
)


def _repair_drama_presentation(pres: dict) -> None:
    """Repair older saved drama_studio layouts in place on the summary projection."""
    workspace = pres.get("workspace")
    mt = workspace.get("multiTurn") if isinstance(workspace, dict) else None
    if isinstance(mt, dict):
        keys = mt.get("seriesFields")
        if isinstance(keys, list) and keys:
            mt["seriesFields"] = [k for k in ("series", "series_bible") if k not in keys] + keys
        stages = mt.get("stageActions")
        for stage in stages if isinstance(stages, list) else []:
            if isinstance(stage, dict) and stage.get("action") == "assemble_episode":
                keys = stage.get("inputFields")
                if keys is None or isinstance(keys, list):
                    keys = list(keys or [])
                    if "auto_subtitles" not in keys:
                        keys.append("auto_subtitles")
                    stage["inputFields"] = keys
                    stage.setdefault("showInputFields", True)


_DRAMA_INPUT_COMPATIBILITY = InputCompatibilityPolicy(
    default_action="run_segment",
    action_aliases={
        "rebuild_episode": "assemble_episode",
        "adapt_source": "adapt_long_text",
        "audit_story": "review_story",
        "design_plan": "design_short_video",
        "generate_assets": "design_visual_assets",
        "produce_segment": "run_segment",
    },
    numeric_text_fields=frozenset({"target_seconds"}),
    json_text_fields=frozenset({"dialogue"}),
    ratio_fields=frozenset({"ratio"}),
)


CONTRACTS: tuple[ExtensionContract, ...] = (
    ExtensionContract(
        package_ids=("drama_studio",),
        user_state=True,
        asset_save=True,
        creation_fence=True,
        export_kinds=("episode-video", "video-keyframes", "split-storyboard-panels", "concat-segment-clips", "segment-audio"),
        export_handlers={"segment-audio": export_segment_audio},
        export_video_filename=_EPISODE_FILENAME,
        export_strict_video=True,
        presentation_repair=_repair_drama_presentation,
        admin_mcp=_DRAMA_ADMIN_MCP,
        action_labels=dict(LEGACY_ACTION_LABELS),
        input_compatibility=_DRAMA_INPUT_COMPATIBILITY,
    ),
    ExtensionContract(
        package_ids=("drama_episode",),
        user_state=True,
        asset_save=True,
        creation_fence=False,
        export_kinds=("episode-video", "video-keyframes", "split-storyboard-panels", "concat-segment-clips"),
        export_video_filename=_EPISODE_FILENAME,
        export_strict_video=True,
        presentation_repair=None,
        action_labels=dict(LEGACY_ACTION_LABELS),
    ),
)
