"""Extension contract for the story_video package."""
from __future__ import annotations

from ..story_video_export import STORY_VIDEO_FILENAME, compose_story_video_export
from .contract import ExtensionContract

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
        action_labels={"create_story_video": "一键直出"},
    ),
)
