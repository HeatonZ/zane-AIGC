"""Parameterized greybox environment presets and common prop placement."""

from __future__ import annotations

import math
from typing import Any

import bpy

from presets import ENV_FLOOR_COLOR, ENV_GRID_COLOR, ENV_PROP_COLOR, ENV_WALL_COLOR


def _add_box(
    name: str,
    location: tuple[float, float, float],
    scale: tuple[float, float, float],
    color: tuple[float, float, float, float],
    *,
    yaw_deg: float = 0.0,
) -> Any:
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=location)
    obj = bpy.context.active_object
    obj.name = name
    obj.scale = scale
    obj.rotation_euler = (0.0, 0.0, math.radians(yaw_deg))
    obj.color = color
    return obj


def _add_ground_grid(size_m: float = 24.0, step_m: float = 1.0) -> None:
    _add_box(
        "Env_Ground",
        (0.0, 0.0, -0.05),
        (size_m, size_m, 0.1),
        ENV_FLOOR_COLOR,
    )
    half = size_m / 2.0
    line_thickness = 0.03
    idx = 0
    pos = -half
    while pos <= half + 1e-6:
        _add_box(
            f"Env_GridX_{idx}",
            (pos, 0.0, 0.002),
            (line_thickness, size_m, 0.004),
            ENV_GRID_COLOR,
        )
        _add_box(
            f"Env_GridY_{idx}",
            (0.0, pos, 0.002),
            (size_m, line_thickness, 0.004),
            ENV_GRID_COLOR,
        )
        pos += step_m
        idx += 1


def _build_corridor() -> None:
    _add_ground_grid(20.0, 1.0)
    # Left and right corridor walls (width = 4.6m, length = 18m, height = 3.4m)
    _add_box("Env_Wall_Left", (-2.4, 0.0, 1.7), (0.2, 18.0, 3.4), ENV_WALL_COLOR)
    _add_box("Env_Wall_Right", (2.4, 0.0, 1.7), (0.2, 18.0, 3.4), ENV_WALL_COLOR)
    _add_box("Env_Wall_Back", (0.0, 9.0, 1.7), (5.0, 0.2, 3.4), ENV_WALL_COLOR)
    # Subtle side beams for depth cues without blocking overhead cameras completely.
    for y in (-6.0, -2.0, 2.0, 6.0):
        _add_box(f"Env_Pilaster_L_{y}", (-2.22, y, 1.7), (0.22, 0.35, 3.4), ENV_PROP_COLOR)
        _add_box(f"Env_Pilaster_R_{y}", (2.22, y, 1.7), (0.22, 0.35, 3.4), ENV_PROP_COLOR)


def _build_room() -> None:
    _add_ground_grid(14.0, 1.0)
    _add_box("Env_Room_Back", (0.0, 5.0, 1.6), (10.0, 0.2, 3.2), ENV_WALL_COLOR)
    _add_box("Env_Room_Left", (-5.0, 0.0, 1.6), (0.2, 10.0, 3.2), ENV_WALL_COLOR)
    _add_box("Env_Room_Right", (5.0, 0.0, 1.6), (0.2, 10.0, 3.2), ENV_WALL_COLOR)
    # Simple doorway cutout cue on the back wall.
    _add_box("Env_Door_Frame", (0.0, 4.86, 1.1), (1.1, 0.12, 2.2), ENV_PROP_COLOR)


def _build_street() -> None:
    _add_ground_grid(28.0, 2.0)
    # Sidewalks
    _add_box("Env_Sidewalk_L", (-4.8, 0.0, 0.08), (2.4, 26.0, 0.16), ENV_WALL_COLOR)
    _add_box("Env_Sidewalk_R", (4.8, 0.0, 0.08), (2.4, 26.0, 0.16), ENV_WALL_COLOR)
    # Low building blocks framing depth
    for idx, y in enumerate((-8.0, -1.5, 5.0)):
        _add_box(f"Env_Bldg_L_{idx}", (-7.5, y, 3.0 + (idx % 2) * 1.2), (3.0, 5.2, 6.0 + (idx % 2) * 2.4), ENV_WALL_COLOR)
        _add_box(f"Env_Bldg_R_{idx}", (7.5, y, 3.6 - (idx % 2) * 0.8), (3.0, 5.2, 7.2 - (idx % 2) * 1.6), ENV_WALL_COLOR)


def _build_bridge() -> None:
    _add_ground_grid(24.0, 2.0)
    # Raised deck with stone parapets
    _add_box("Env_Bridge_Deck", (0.0, 0.0, 0.12), (4.2, 18.0, 0.24), ENV_WALL_COLOR)
    _add_box("Env_Bridge_Rail_L", (-2.0, 0.0, 0.68), (0.28, 18.0, 0.90), ENV_PROP_COLOR)
    _add_box("Env_Bridge_Rail_R", (2.0, 0.0, 0.68), (0.28, 18.0, 0.90), ENV_PROP_COLOR)
    for y in (-7.0, -3.5, 0.0, 3.5, 7.0):
        _add_box(f"Env_Post_L_{y}", (-2.0, y, 0.82), (0.38, 0.38, 1.18), ENV_WALL_COLOR)
        _add_box(f"Env_Post_R_{y}", (2.0, y, 0.82), (0.38, 0.38, 1.18), ENV_WALL_COLOR)


def _build_stairs() -> None:
    _add_ground_grid(18.0, 1.0)
    # Ascending flight in +Y direction
    for i in range(8):
        z = (i + 1) * 0.20
        y = 1.0 + i * 0.55
        _add_box(f"Env_Step_{i}", (0.0, y, z / 2.0), (4.0, 0.55, z), ENV_WALL_COLOR)
    _add_box("Env_Landing", (0.0, 6.2, 0.80), (4.0, 2.2, 1.60), ENV_WALL_COLOR)
    _add_box("Env_Stair_Rail_L", (-2.05, 3.5, 1.35), (0.18, 7.4, 1.2), ENV_PROP_COLOR)
    _add_box("Env_Stair_Rail_R", (2.05, 3.5, 1.35), (0.18, 7.4, 1.2), ENV_PROP_COLOR)


def _place_prop(idx: int, prop: dict[str, Any]) -> None:
    prop_type = str(prop.get("type", "box"))
    pos = prop.get("pos", [0.0, 0.0, 0.0])
    px, py, pz = float(pos[0]), float(pos[1]), float(pos[2]) if len(pos) > 2 else 0.0
    default_sizes = {
        "box": (0.8, 0.8, 0.8),
        "pillar": (0.5, 0.5, 3.2),
        "table": (1.6, 0.8, 0.76),
        "wall": (3.0, 0.25, 2.6),
        "car": (1.9, 4.2, 1.45),
    }
    raw_size = prop.get("size")
    if isinstance(raw_size, list) and len(raw_size) == 3:
        sx, sy, sz = float(raw_size[0]), float(raw_size[1]), float(raw_size[2])
    else:
        sx, sy, sz = default_sizes.get(prop_type, (0.8, 0.8, 0.8))
    yaw_deg = float(prop.get("yawDeg", 0.0))

    if prop_type == "pillar":
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=16,
            radius=max(sx, sy) / 2.0,
            depth=sz,
            location=(px, py, pz + sz / 2.0),
        )
        obj = bpy.context.active_object
        obj.name = f"Prop_Pillar_{idx}"
        obj.rotation_euler = (0.0, 0.0, math.radians(yaw_deg))
        obj.color = ENV_PROP_COLOR
        return

    _add_box(
        f"Prop_{prop_type}_{idx}",
        (px, py, pz + sz / 2.0),
        (sx, sy, sz),
        ENV_PROP_COLOR,
        yaw_deg=yaw_deg,
    )


def build_environment(env_spec: dict[str, Any]) -> None:
    preset = str(env_spec.get("preset", "open_ground"))
    builders = {
        "open_ground": lambda: _add_ground_grid(24.0, 1.0),
        "corridor": _build_corridor,
        "room": _build_room,
        "street": _build_street,
        "bridge": _build_bridge,
        "stairs": _build_stairs,
    }
    builder = builders.get(preset, builders["open_ground"])
    builder()

    props = env_spec.get("props") or []
    for idx, prop in enumerate(props):
        if isinstance(prop, dict):
            _place_prop(idx, prop)
