"""Extension contracts for the short-drama packages."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..operator_episode import (
    BASE,
    TOOLS,
    EpisodeOperator,
    operator_tools,
    register_episode_operator,
    resolve_scope,
)
from ..animatic_export import compose_animatic_export
from ..episode_video_export import _EPISODE_FILENAME, compose_episode_video_export
from ..segment_audio import export_segment_audio
from .contract import AdminMcpContribution, ExtensionContract, InputCompatibilityPolicy, OutcomeEvidence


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
    auto_j_cut_fields=frozenset({"auto_j_cut_sec"}),
    empty_select_defaults={"export_backend": "concat"},
)


def _project_drama_title(inputs: Mapping[str, Any], action_label: str) -> str | None:
    """Short-drama run title stitching, owned by the drama extension."""
    series = str(inputs.get("series") or "").strip()
    if not series:
        return None
    episode_no = str(inputs.get("episode_no") or "").strip()
    segment = str(inputs.get("segment") or "").strip()
    head = f"{series} 第{episode_no}集" if episode_no else series
    tail_parts = [part for part in (segment, action_label) if part]
    return f"{head} · {' '.join(tail_parts)}" if tail_parts else head


def _drama_segment(ledger: Mapping[str, Any], segment: Any) -> dict[str, Any] | None:
    if not isinstance(segment, str) or not segment:
        return None
    segments = ledger.get("segments")
    if not isinstance(segments, Mapping):
        return None
    record = segments.get(segment)
    return record if isinstance(record, dict) else None


def _confirm_drama_outcome(evidence: OutcomeEvidence) -> bool:
    ledger = evidence.ledger if isinstance(evidence.ledger, Mapping) else {}
    inputs = evidence.inputs if isinstance(evidence.inputs, Mapping) else {}
    if evidence.action == "select_take":
        take_id = inputs.get("take_id")
        segment = _drama_segment(ledger, inputs.get("segment"))
        return (
            isinstance(take_id, str)
            and bool(take_id)
            and segment is not None
            and segment.get("activeTakeId") == take_id
        )
    if evidence.action == "produce_segment":
        segment = _drama_segment(ledger, inputs.get("segment"))
        run_id = evidence.package_run_id
        if segment is None or not isinstance(run_id, str) or not run_id:
            return False
        takes = segment.get("takes")
        if not isinstance(takes, list):
            return False
        return any(
            isinstance(take, dict)
            and take.get("packageRunId") == run_id
            and take.get("status") == "completed"
            and bool(take.get("files"))
            for take in takes
        )
    if evidence.action == "assemble_episode":
        file = evidence.reported_file
        return isinstance(file, str) and bool(file) and ledger.get("mergedFile") == file
    return False


CONTRACTS: tuple[ExtensionContract, ...] = (
    ExtensionContract(
        package_ids=("drama_studio",),
        user_state=True,
        asset_save=True,
        creation_fence=True,
        export_kinds=("episode-video", "video-keyframes", "split-storyboard-panels", "concat-segment-clips", "segment-audio", "animatic-video"),
        export_handlers={"episode-video": compose_episode_video_export, "segment-audio": export_segment_audio, "animatic-video": compose_animatic_export},
        export_video_filename=_EPISODE_FILENAME,
        export_strict_video=True,
        presentation_repair=_repair_drama_presentation,
        admin_mcp=_DRAMA_ADMIN_MCP,
        action_labels={**LEGACY_ACTION_LABELS, "render_animatic": "静态预演"},
        title_projection=_project_drama_title,
        input_compatibility=_DRAMA_INPUT_COMPATIBILITY,
        confirm_outcome=_confirm_drama_outcome,
    ),
    ExtensionContract(
        package_ids=("drama_episode",),
        user_state=True,
        asset_save=True,
        creation_fence=False,
        export_kinds=("episode-video", "video-keyframes", "split-storyboard-panels", "concat-segment-clips"),
        export_handlers={"episode-video": compose_episode_video_export},
        export_video_filename=_EPISODE_FILENAME,
        export_strict_video=True,
        presentation_repair=None,
        action_labels=dict(LEGACY_ACTION_LABELS),
        title_projection=_project_drama_title,
        confirm_outcome=_confirm_drama_outcome,
    ),
)
