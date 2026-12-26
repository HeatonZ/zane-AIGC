"""Extension contracts for the short-drama packages."""
from __future__ import annotations

from ..runtime import _EPISODE_FILENAME
from .contract import ExtensionContract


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


CONTRACTS: tuple[ExtensionContract, ...] = (
    ExtensionContract(
        package_ids=("drama_studio",),
        user_state=True,
        asset_save=True,
        creation_fence=True,
        export_kinds=("episode-video", "video-keyframes", "split-storyboard-panels", "concat-segment-clips"),
        export_video_filename=_EPISODE_FILENAME,
        export_strict_video=True,
        presentation_repair=_repair_drama_presentation,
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
    ),
)
