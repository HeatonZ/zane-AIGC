"""Extension contract for the ugc_commerce package (AI真人UGC带货)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..episode_video_export import _EPISODE_FILENAME, compose_episode_video_export
from ..segment_audio import export_segment_audio
from .contract import ExtensionContract, InputCompatibilityPolicy

UGC_ACTION_LABELS: dict[str, str] = {
    "upsert_creator": "保存达人档案",
    "generate_creator_anchor": "生成达人锚点",
    "select_creator_anchor": "切换达人锚点",
    "delete_creator": "删除达人",
    "list_creators": "达人库列表",
    "upsert_product": "保存商品档案",
    "delete_product": "删除商品",
    "list_products": "商品库列表",
    "inspect_product": "查看商品矩阵",
    "create_video": "新建带货视频",
    "update_video": "更新带货视频",
    "delete_video": "删除带货视频",
    "inspect_video": "查看视频进度",
    "generate_keyframe": "生成首帧",
    "generate_keyframes": "批量生成首帧",
    "select_keyframe_take": "首帧选版",
    "produce_clip": "单镜出片",
    "render_video": "整条出片",
    "select_take": "视频选版",
    "upscale_clip": "超分增强",
    "upscale_video": "整条超分补帧",
    "synthesize_voice": "生成音色/配音",
    "generate_bgm": "生成配乐",
    "assemble_video": "合成成片",
    "export_editing_plan": "导出剪辑工程",
}

_UGC_INPUT_COMPATIBILITY = InputCompatibilityPolicy(
    default_action="produce_clip",
    numeric_text_fields=frozenset({
        "target_seconds",
        "duration_seconds",
        "target_fps",
        "trim_frames",
        "dialogue_max_retries",
    }),
    json_text_fields=frozenset({"clips", "overlays", "selling_points"}),
    ratio_fields=frozenset({"ratio"}),
    empty_select_defaults={"export_backend": "concat"},
)


def _project_ugc_title(inputs: Mapping[str, Any], action_label: str) -> str | None:
    """UGC commerce run title stitching."""
    product = str(inputs.get("product") or inputs.get("product_id") or "").strip()
    video_no = str(inputs.get("video_no") or "").strip()
    clip_id = str(inputs.get("clip_id") or "").strip()
    creator = str(inputs.get("creator") or inputs.get("creator_id") or "").strip()

    if product:
        head = f"{product} · {video_no}" if video_no else product
        tail = " ".join(part for part in (clip_id, action_label) if part)
        return f"{head} · {tail}" if tail else head
    if creator:
        return f"达人 {creator} · {action_label}" if action_label else f"达人 {creator}"
    return None


CONTRACTS: tuple[ExtensionContract, ...] = (
    ExtensionContract(
        package_ids=("ugc_commerce",),
        user_state=True,
        asset_save=True,
        creation_fence=False,
        export_kinds=("episode-video", "video-keyframes", "segment-audio"),
        export_video_filename=_EPISODE_FILENAME,
        export_strict_video=False,
        presentation_repair=None,
        export_handlers={
            "episode-video": compose_episode_video_export,
            "segment-audio": export_segment_audio,
        },
        action_labels=UGC_ACTION_LABELS,
        title_projection=_project_ugc_title,
        input_compatibility=_UGC_INPUT_COMPATIBILITY,
    ),
)
