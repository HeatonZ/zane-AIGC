"""Procedural articulated mannequin builder and basic keyframe actions.

The rig hierarchy preserves clean parent-child pivots so v2 can swap in
external Mixamo / .blend armatures via `assets_dir` without changing the
upper-level previs JSON schema.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import bpy

from presets import ACTOR_COLORS, FACE_INDICATOR_COLOR


def _add_part(
    name: str,
    location: tuple[float, float, float],
    scale: tuple[float, float, float],
    color: tuple[float, float, float, float],
    parent: Any,
    *,
    shape: str = "cube",
) -> Any:
    if shape == "sphere":
        bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=12, radius=0.5, location=(0, 0, 0))
    else:
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 0))
    obj = bpy.context.active_object
    obj.name = name
    obj.parent = parent
    obj.location = location
    obj.scale = scale
    obj.color = color
    return obj


def _add_pivot(name: str, location: tuple[float, float, float], parent: Any | None = None) -> Any:
    empty = bpy.data.objects.new(name, None)
    empty.empty_display_type = "PLAIN_AXES"
    empty.empty_display_size = 0.1
    empty.location = location
    bpy.context.collection.objects.link(empty)
    if parent is not None:
        empty.parent = parent
    return empty


def build_actor_rig(actor: dict[str, Any], *, assets_dir: Path | None = None) -> dict[str, Any]:
    """Create a scaled mannequin rig and return references to its animated pivots."""
    _ = assets_dir  # Hook reserved for v2 .blend / Mixamo rig imports.
    actor_id = str(actor["id"])
    color_name = str(actor.get("color", "white"))
    color = ACTOR_COLORS.get(color_name, ACTOR_COLORS["white"])
    height = float(actor.get("heightM", 1.72))
    s = height / 1.72

    root = _add_pivot(f"Actor_{actor_id}_Root", (0.0, 0.0, 0.0))
    pelvis = _add_pivot(f"Actor_{actor_id}_Pelvis", (0.0, 0.0, 0.92 * s), parent=root)

    # Torso & pelvis mass
    _add_part(f"Actor_{actor_id}_PelvisMesh", (0.0, 0.0, 0.0), (0.28 * s, 0.18 * s, 0.14 * s), color, pelvis)
    torso = _add_pivot(f"Actor_{actor_id}_TorsoPivot", (0.0, 0.0, 0.08 * s), parent=pelvis)
    _add_part(f"Actor_{actor_id}_TorsoMesh", (0.0, 0.0, 0.24 * s), (0.36 * s, 0.20 * s, 0.44 * s), color, torso)

    # Head + dark visor strip indicating forward (+Y) facing direction
    head = _add_pivot(f"Actor_{actor_id}_HeadPivot", (0.0, 0.0, 0.50 * s), parent=torso)
    _add_part(f"Actor_{actor_id}_HeadMesh", (0.0, 0.0, 0.12 * s), (0.21 * s, 0.23 * s, 0.25 * s), color, head, shape="sphere")
    _add_part(
        f"Actor_{actor_id}_FaceVisor",
        (0.0, 0.105 * s, 0.135 * s),
        (0.14 * s, 0.03 * s, 0.055 * s),
        FACE_INDICATOR_COLOR,
        head,
    )

    # Arms pivoted at shoulders
    l_arm = _add_pivot(f"Actor_{actor_id}_LArm", (-0.23 * s, 0.0, 0.42 * s), parent=torso)
    _add_part(f"Actor_{actor_id}_LArmMesh", (0.0, 0.0, -0.28 * s), (0.09 * s, 0.09 * s, 0.56 * s), color, l_arm)
    r_arm = _add_pivot(f"Actor_{actor_id}_RArm", (0.23 * s, 0.0, 0.42 * s), parent=torso)
    _add_part(f"Actor_{actor_id}_RArmMesh", (0.0, 0.0, -0.28 * s), (0.09 * s, 0.09 * s, 0.56 * s), color, r_arm)

    # Legs pivoted at hips
    l_leg = _add_pivot(f"Actor_{actor_id}_LLeg", (-0.10 * s, 0.0, -0.04 * s), parent=pelvis)
    _add_part(f"Actor_{actor_id}_LLegMesh", (0.0, 0.0, -0.44 * s), (0.12 * s, 0.13 * s, 0.88 * s), color, l_leg)
    r_leg = _add_pivot(f"Actor_{actor_id}_RLeg", (0.10 * s, 0.0, -0.04 * s), parent=pelvis)
    _add_part(f"Actor_{actor_id}_RLegMesh", (0.0, 0.0, -0.44 * s), (0.12 * s, 0.13 * s, 0.88 * s), color, r_leg)

    return {
        "id": actor_id,
        "label": str(actor.get("label", actor_id)),
        "color": color_name,
        "heightM": height,
        "scale": s,
        "root": root,
        "pelvis": pelvis,
        "torso": torso,
        "head": head,
        "l_arm": l_arm,
        "r_arm": r_arm,
        "l_leg": l_leg,
        "r_leg": r_leg,
    }


def _to_vec3(pos: list[Any]) -> tuple[float, float, float]:
    x = float(pos[0])
    y = float(pos[1])
    z = float(pos[2]) if len(pos) > 2 else 0.0
    return (x, y, z)


def _key_rot(obj: Any, frame: int, rx: float = 0.0, ry: float = 0.0, rz: float = 0.0) -> None:
    obj.rotation_euler = (rx, ry, rz)
    obj.keyframe_insert(data_path="rotation_euler", frame=frame)


def animate_actor(rig: dict[str, Any], actor: dict[str, Any], *, fps: int, total_frames: int) -> None:
    root = rig["root"]
    pelvis = rig["pelvis"]
    torso = rig["torso"]
    l_arm = rig["l_arm"]
    r_arm = rig["r_arm"]
    l_leg = rig["l_leg"]
    r_leg = rig["r_leg"]
    s = rig["scale"]

    start_pos = _to_vec3(actor["startPos"])
    end_pos = _to_vec3(actor.get("endPos") or actor["startPos"])
    facing_rad = math.radians(float(actor.get("facingDeg", 0.0)))
    action = str(actor.get("action", "idle"))
    action_start_frame = max(1, int(round(float(actor.get("actionStartSec", 0.0)) * fps)) + 1)

    # Root trajectory
    root.location = start_pos
    root.rotation_euler = (0.0, 0.0, facing_rad)
    root.keyframe_insert(data_path="location", frame=1)
    root.keyframe_insert(data_path="rotation_euler", frame=1)

    if action == "turn":
        root.rotation_euler = (0.0, 0.0, facing_rad + math.pi)
        root.keyframe_insert(data_path="rotation_euler", frame=total_frames)
    else:
        root.location = end_pos
        root.rotation_euler = (0.0, 0.0, facing_rad)
        root.keyframe_insert(data_path="location", frame=total_frames)
        root.keyframe_insert(data_path="rotation_euler", frame=total_frames)

    # Base pose & cyclic motion sampled every 4 frames for smooth interpolation
    step = max(2, fps // 6)
    base_pelvis_z = 0.92 * s
    frames = list(range(1, total_frames + 1, step))
    if frames[-1] != total_frames:
        frames.append(total_frames)

    for frame in frames:
        t = max(0.0, (frame - action_start_frame) / float(fps))
        pelvis_z = base_pelvis_z
        torso_rx = 0.0
        torso_rz = 0.0
        la_rx = 0.0
        ra_rx = 0.0
        ll_rx = 0.0
        rl_rx = 0.0

        if action == "idle":
            bob = math.sin(t * 2.2) * 0.012 * s
            pelvis_z = base_pelvis_z + bob
            la_rx = math.sin(t * 2.2) * 0.04
            ra_rx = -math.sin(t * 2.2) * 0.04
        elif action == "walk":
            phase = t * 5.2
            pelvis_z = base_pelvis_z + abs(math.sin(phase)) * 0.03 * s
            ll_rx = math.sin(phase) * 0.45
            rl_rx = -ll_rx
            la_rx = -ll_rx * 0.75
            ra_rx = ll_rx * 0.75
            torso_rz = math.sin(phase) * 0.08
        elif action == "run":
            phase = t * 9.0
            pelvis_z = base_pelvis_z + abs(math.sin(phase)) * 0.06 * s
            torso_rx = 0.16
            ll_rx = math.sin(phase) * 0.80
            rl_rx = -ll_rx
            la_rx = -ll_rx * 0.90
            ra_rx = ll_rx * 0.90
            torso_rz = math.sin(phase) * 0.12
        elif action == "confront":
            phase = t * 1.8
            pelvis_z = base_pelvis_z - 0.03 * s
            torso_rx = 0.06
            la_rx = -0.35 + math.sin(phase) * 0.06
            ra_rx = -0.35 - math.sin(phase) * 0.06
            ll_rx = 0.12
            rl_rx = -0.12
        elif action == "slash":
            # Anticipation -> strike -> follow-through loop every 1.4s
            cycle = (t % 1.4) / 1.4
            if cycle < 0.35:
                ra_rx = -2.2 * (cycle / 0.35)
                torso_rz = -0.45 * (cycle / 0.35)
            elif cycle < 0.55:
                p = (cycle - 0.35) / 0.20
                ra_rx = -2.2 + 2.75 * p
                torso_rz = -0.45 + 0.95 * p
            else:
                p = (cycle - 0.55) / 0.45
                ra_rx = 0.55 * (1.0 - p)
                torso_rz = 0.50 * (1.0 - p)
            la_rx = -0.35
            torso_rx = 0.12
            ll_rx = 0.18
            rl_rx = -0.18
        elif action == "sit":
            pelvis_z = 0.50 * s
            ll_rx = -1.45
            rl_rx = -1.45
            la_rx = -0.35
            ra_rx = -0.35
        elif action == "kneel":
            pelvis_z = 0.46 * s
            torso_rx = 0.18
            ll_rx = -1.25
            rl_rx = 0.35
            la_rx = -0.25
            ra_rx = -0.25

        pelvis.location = (0.0, 0.0, pelvis_z)
        pelvis.keyframe_insert(data_path="location", frame=frame)
        _key_rot(torso, frame, rx=torso_rx, rz=torso_rz)
        _key_rot(l_arm, frame, rx=la_rx)
        _key_rot(r_arm, frame, rx=ra_rx)
        _key_rot(l_leg, frame, rx=ll_rx)
        _key_rot(r_leg, frame, rx=rl_rx)
