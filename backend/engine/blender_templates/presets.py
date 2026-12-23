"""Presets, color palette, camera framing tables, and Workbench settings."""

from __future__ import annotations

from typing import Any

ASPECT_RESOLUTIONS: dict[str, tuple[int, int]] = {
    "9:16": (768, 1344),
    "16:9": (1344, 768),
    "1:1": (960, 960),
}

ACTOR_COLORS: dict[str, tuple[float, float, float, float]] = {
    "white": (0.92, 0.92, 0.94, 1.0),
    "blue": (0.18, 0.48, 0.92, 1.0),
    "orange": (0.94, 0.48, 0.16, 1.0),
    "green": (0.20, 0.72, 0.42, 1.0),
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

ENV_FLOOR_COLOR = (0.36, 0.37, 0.39, 1.0)
ENV_GRID_COLOR = (0.25, 0.26, 0.28, 1.0)
ENV_WALL_COLOR = (0.50, 0.52, 0.55, 1.0)
ENV_PROP_COLOR = (0.42, 0.44, 0.47, 1.0)
FACE_INDICATOR_COLOR = (0.14, 0.15, 0.18, 1.0)
# (distance_m, cam_height_ratio_of_actor, target_height_ratio)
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
    shading.color_type = "OBJECT"
    shading.show_shadows = True
    shading.shadow_intensity = 0.55
    shading.show_cavity = True
    if hasattr(shading, "cavity_type"):
        shading.cavity_type = "BOTH"
    if hasattr(shading, "cavity_ridge_factor"):
        shading.cavity_ridge_factor = 1.2
    if hasattr(shading, "cavity_valley_factor"):
        shading.cavity_valley_factor = 1.0
    if hasattr(shading, "show_object_outline"):
        shading.show_object_outline = True
        shading.object_outline_color = (0.08, 0.08, 0.10)

    # Neutral light-grey world background to maximize contrast with dark outlines & white/blue actors.
    if scene.world is not None:
        scene.world.color = (0.62, 0.64, 0.67)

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
