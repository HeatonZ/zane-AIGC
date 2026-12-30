"""Extension contract for the story_video package."""
from __future__ import annotations

from ..story_video_export import STORY_VIDEO_FILENAME, compose_story_video_export
from .contract import ExtensionContract, InputCompatibilityPolicy

# Legacy fallback labels exclude the newer contribution-only create_story_video action.
LEGACY_ACTION_LABELS: dict[str, str] = {
    "create_series": "建剧",
    "update_series": "更新全局设定",
    "delete_series": "删除系列",
    "ideate_topics": "爆款选题",
    "write_story": "内置编剧",
    "create_story": "故事创作",
    "update_story": "更新故事",
    "delete_story": "删除故事",
    "adapt_source": "长文改编",
    "generate_assets": "视觉定妆",
    "manage_assets": "资产管理",
    "produce_frame": "静帧出图",
    "select_frame_take": "静帧选片",
    "generate_cover": "封面出图",
    "select_cover_take": "封面选片",
    "synthesize_voice": "旁白配音",
    "generate_bgm": "配套音乐",
    "assemble_story": "成片合成",
}

_STORY_VIDEO_INPUT_COMPATIBILITY = InputCompatibilityPolicy(
    default_action="create_story_video",
    json_text_fields=frozenset({"storyboard_frames", "character_names", "prop_names", "vox_spec"}),
    ratio_fields=frozenset({"ratio", "cover_ratio"}),
)

CONTRACTS: tuple[ExtensionContract, ...] = (
    ExtensionContract(
        package_ids=("story_video",),
        user_state=True,
        asset_save=True,
        creation_fence=False,
        export_kinds=("story-video", "story-timeline"),
        export_video_filename=STORY_VIDEO_FILENAME,
        export_strict_video=False,
        presentation_repair=None,
        export_handlers={"story-video": compose_story_video_export},
        action_labels={
            **LEGACY_ACTION_LABELS,
            "produce_frame": "分镜出图",
            "select_frame_take": "分镜选片",
            "create_story_video": "一键直出",
        },
        input_compatibility=_STORY_VIDEO_INPUT_COMPATIBILITY,
    ),
)
