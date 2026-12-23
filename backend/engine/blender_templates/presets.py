"""Presets, color palette, camera framing tables, and Workbench settings."""

from __future__ import annotations

from typing import Any

ASPECT_RESOLUTIONS: dict[str, tuple[int, int]] = {
    "9:16": (768, 1344),
    "16:9": (1344, 768),
    "1:1": (960, 960),
}

ACTOR_COLORS: dict[str, tuple[float, float, float, float]] = {
    "white": (0.95, 0.95, 0.96, 1.0),
    "blue": (0.22, 0.50, 0.90, 1.0),
    "orange": (0.92, 0.50, 0.20, 1.0),
    "green": (0.24, 0.72, 0.45, 1.0),
}

ACTOR_COLOR_LABELS: dict[str, str] = {
    "white": "白色",
    "blue": "蓝色",
    "orange": "橙色",
    "green": "绿色",
}

ENV_PRESET_LABELS: dict[str, str] = {
    "open_ground": "开阔地面",
    "corridor": "走廊",
    "street": "街道",
    "room": "室内房间",
    "bridge": "石桥",
    "stairs": "台阶",
}

ENV_FLOOR_COLOR = (0.90, 0.90, 0.91, 1.0)
ENV_GRID_COLOR = (0.74, 0.75, 0.77, 1.0)
ENV_WALL_COLOR = (0.95, 0.95, 0.96, 1.0)
ENV_PROP_COLOR = (0.86, 0.87, 0.89, 1.0)
FACE_INDICATOR_COLOR = (0.35, 0.36, 0.38, 1.0)
FRAMING_PARAMS: dict[str, tuple[float, float, float]] = {
    "wide": (5.2, 1.05, 0.55),
    "medium": (3.2, 0.88, 0.72),
    "close_up": (1.55, 0.92, 0.86),
    "ots": (2.2, 0.90, 0.82),
    "low_angle": (3.4, 0.42, 0.78),
    "high_angle": (4.6, 2.25, 0.62),
}


def resolve_resolution(aspect_ratio: str) -> tuple[int, int]:
    return ASPECT_RESOLUTIONS.get(aspect_ratio, ASPECT_RESOLUTIONS["9:16"])


def configure_workbench(scene: Any, *, width: int, height: int, fps: int, end_frame: int) -> None:
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    scene.render.fps = fps
    scene.render.fps_base = 1.0
    scene.frame_start = 1
    scene.frame_end = end_frame
    scene.frame_set(1)

    display = scene.display
    shading = display.shading
    shading.light = "STUDIO"
    shading.show_shadows = True
    shading.shadow_intensity = 0.45
    shading.show_cavity = True
    if hasattr(shading, "cavity_type"):
        shading.cavity_type = "BOTH"
    if hasattr(shading, "cavity_ridge_factor"):
        shading.cavity_ridge_factor = 1.0
    if hasattr(shading, "cavity_valley_factor"):
        shading.cavity_valley_factor = 1.1
    if hasattr(shading, "show_object_outline"):
        shading.show_object_outline = True
        shading.object_outline_color = (0.28, 0.29, 0.32)

    # Clean white-clay studio background for white-model (白模) previsualization.
    if scene.world is not None:
        scene.world.color = (0.96, 0.96, 0.97)
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"

def configure_mp4_output(scene: Any, output_path: str) -> None:
    scene.render.filepath = output_path
    img = scene.render.image_settings
    if hasattr(img, "media_type"):
        img.media_type = "VIDEO"
    img.file_format = "FFMPEG"
    ffmpeg = scene.render.ffmpeg
    ffmpeg.format = "MPEG4"
    ffmpeg.codec = "H264"
    ffmpeg.constant_rate_factor = "HIGH"
    ffmpeg.ffmpeg_preset = "GOOD"
    if hasattr(ffmpeg, "video_bitrate"):
        ffmpeg.video_bitrate = 4000
    if hasattr(ffmpeg, "gopsize"):
        ffmpeg.gopsize = 24
    ffmpeg.audio_codec = "NONE"


def configure_png_output(scene: Any, output_path: str) -> None:
    scene.render.filepath = output_path
    img = scene.render.image_settings
    if hasattr(img, "media_type"):
        img.media_type = "IMAGE"
    img.file_format = "PNG"
    img.color_mode = "RGB"
