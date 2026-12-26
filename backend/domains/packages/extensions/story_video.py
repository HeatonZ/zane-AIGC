"""Extension contract for the story_video package."""
from __future__ import annotations

from ..runtime import _STORY_VIDEO_FILENAME
from .contract import ExtensionContract

CONTRACTS: tuple[ExtensionContract, ...] = (
    ExtensionContract(
        package_ids=("story_video",),
        user_state=True,
        asset_save=True,
        creation_fence=False,
        export_kinds=("story-video", "story-timeline"),
        export_video_filename=_STORY_VIDEO_FILENAME,
        export_strict_video=False,
        presentation_repair=None,
    ),
)
