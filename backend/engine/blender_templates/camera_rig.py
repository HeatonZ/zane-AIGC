"""Multi-camera rig builder with TRACK_TO framing, OTS placement, and marker cuts."""

from __future__ import annotations

import math
from typing import Any

import bpy
from mathutils import Vector

from presets import FRAMING_PARAMS


def _actor_pos_at_frame(rig: dict[str, Any], scene: Any, frame: int) -> Vector:
    scene.frame_set(frame)
    return rig["root"].matrix_world.translation.copy()


def _create_target_empty(name: str, target_actor: dict[str, Any], height_ratio: float) -> Any:
    empty = bpy.data.objects.new(name, None)
    empty.empty_display_type = "SPHERE"
    empty.empty_display_size = 0.12
    bpy.context.collection.objects.link(empty)

    # Copy root world position with height offset via simple keyframed updates per shot.
    empty.location = (0.0, 0.0, target_actor["heightM"] * height_ratio)
    return empty


def build_cameras_and_markers(
    scene: Any,
    shots: list[dict[str, Any]],
    rigs: dict[str, dict[str, Any]],
    *,
    fps: int,
    total_frames: int,
) -> list[dict[str, Any]]:
    shots_summary: list[dict[str, Any]] = []

    for idx, shot in enumerate(shots, start=1):
        start_sec = float(shot["startSec"])
        end_sec = float(shot["endSec"])
        start_frame = max(1, int(round(start_sec * fps)) + 1)
        end_frame = min(total_frames, max(start_frame, int(round(end_sec * fps))))

        framing = str(shot.get("framing", "medium"))
        move = str(shot.get("cameraMove", "static"))
        angle_rad = math.radians(float(shot.get("angleDeg", 0.0)))
        lens_mm = float(shot.get("lensMm", 35.0))
        target_id = str(shot["targetActorId"])
        secondary_id = shot.get("secondaryActorId")

        target_rig = rigs[target_id]
        distance, cam_h_ratio, tgt_h_ratio = FRAMING_PARAMS.get(framing, FRAMING_PARAMS["medium"])
        actor_h = target_rig["heightM"]

        cam_data = bpy.data.cameras.new(name=f"Cam_Shot_{idx:02d}")
        cam_data.lens = lens_mm
        cam_data.clip_start = 0.1
        cam_data.clip_end = 100.0
        cam_obj = bpy.data.objects.new(name=f"Cam_Shot_{idx:02d}", object_data=cam_data)
        bpy.context.collection.objects.link(cam_obj)

        target_empty = _create_target_empty(f"Target_Shot_{idx:02d}", target_rig, tgt_h_ratio)

        track = cam_obj.constraints.new(type="TRACK_TO")
        track.target = target_empty
        track.track_axis = "TRACK_NEGATIVE_Z"
        track.up_axis = "UP_Y"

        # Sample shot motion across start/mid/end frames so moving targets stay framed.
        sample_frames = sorted(set([start_frame, (start_frame + end_frame) // 2, end_frame]))
        for frame in sample_frames:
            u = 0.0 if end_frame == start_frame else (frame - start_frame) / float(end_frame - start_frame)
            tgt_base = _actor_pos_at_frame(target_rig, scene, frame)
            tgt_pt = Vector((tgt_base.x, tgt_base.y, tgt_base.z + actor_h * tgt_h_ratio))
            target_empty.location = tgt_pt
            target_empty.keyframe_insert(data_path="location", frame=frame)

            if framing == "ots" and secondary_id and secondary_id in rigs:
                sec_base = _actor_pos_at_frame(rigs[secondary_id], scene, frame)
                dir_vec = sec_base - tgt_base
                dir_vec.z = 0.0
                if dir_vec.length < 0.05:
                    dir_vec = Vector((0.0, -1.0, 0.0))
                dir_vec.normalize()
                right_vec = Vector((dir_vec.y, -dir_vec.x, 0.0))
                cam_pt = sec_base + dir_vec * 0.65 + right_vec * 0.42
                cam_pt.z = sec_base.z + rigs[secondary_id]["heightM"] * 0.88
                base_offset = cam_pt - tgt_pt
            else:
                # Default front-right camera angle relative to world -Y looking toward +Y.
                base_offset = Vector((
                    math.sin(angle_rad) * distance,
                    -math.cos(angle_rad) * distance,
                    actor_h * (cam_h_ratio - tgt_h_ratio),
                ))

            if move == "dolly_in":
                offset = base_offset * (1.18 - 0.36 * u)
            elif move == "dolly_out":
                offset = base_offset * (0.82 + 0.36 * u)
            elif move == "orbit_left":
                theta = math.radians(-26.0 * u)
                offset = Vector((
                    base_offset.x * math.cos(theta) - base_offset.y * math.sin(theta),
                    base_offset.x * math.sin(theta) + base_offset.y * math.cos(theta),
                    base_offset.z,
                ))
            elif move == "orbit_right":
                theta = math.radians(26.0 * u)
                offset = Vector((
                    base_offset.x * math.cos(theta) - base_offset.y * math.sin(theta),
                    base_offset.x * math.sin(theta) + base_offset.y * math.cos(theta),
                    base_offset.z,
                ))
            elif move == "pan":
                pan_shift = Vector((0.9 * (u - 0.5), 0.0, 0.0))
                target_empty.location = tgt_pt + pan_shift
                target_empty.keyframe_insert(data_path="location", frame=frame)
                offset = base_offset
            else:
                # static or track (track naturally follows moving target_empty)
                offset = base_offset

            cam_obj.location = tgt_pt + offset
            cam_obj.keyframe_insert(data_path="location", frame=frame)

        marker = scene.timeline_markers.new(name=f"shot_{idx:02d}", frame=start_frame)
        marker.camera = cam_obj
        if idx == 1:
            scene.camera = cam_obj

        shots_summary.append({
            "index": idx,
            "rangeSec": [round(start_sec, 3), round(end_sec, 3)],
            "startFrame": start_frame,
            "endFrame": end_frame,
            "framing": framing,
            "move": move,
            "targetActorId": target_id,
            "secondaryActorId": secondary_id,
            "lensMm": lens_mm,
        })

    scene.frame_set(1)
    return shots_summary
