"""Headless Blender CLI entry point for zane aigc previs_video rendering.

Usage:
  blender --background --factory-startup --python-exit-code 1 \
    --python backend/engine/blender_templates/render_previs.py -- \
    --spec path/to/spec.json --out-dir path/to/out [--assets-dir path/to/assets]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

# Ensure sibling template modules are importable under Blender's embedded Python.
_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import bpy  # noqa: E402

from actors import animate_actor, build_actor_rig  # noqa: E402
from camera_rig import build_cameras_and_markers  # noqa: E402
from environments import build_environment  # noqa: E402
from mapping import write_meta_json  # noqa: E402
from presets import (  # noqa: E402
    configure_mp4_output,
    configure_png_output,
    configure_workbench,
    resolve_resolution,
)


def _parse_args() -> argparse.Namespace:
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1 :]
    else:
        argv = []
    parser = argparse.ArgumentParser(description="Render 3D greybox previs MP4 via Blender Workbench.")
    parser.add_argument("--spec", required=True, help="Path to validated previs spec JSON file.")
    parser.add_argument("--out-dir", required=True, help="Directory to write previs.mp4, keyframes, and meta.json.")
    parser.add_argument("--assets-dir", default="", help="Optional assets directory reserved for v2 armature rigs.")
    return parser.parse_args(argv)


def _clear_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def _validate_minimal(spec: dict[str, Any]) -> None:
    duration = float(spec.get("durationSec", 0))
    if not (2.0 <= duration <= 15.0):
        raise ValueError(f"durationSec must be between 2 and 15, got {duration}")
    actors = spec.get("actors")
    if not isinstance(actors, list) or not actors:
        raise ValueError("actors must be a non-empty list")
    actor_ids = {str(a.get("id")) for a in actors}
    shots = spec.get("shots")
    if not isinstance(shots, list) or not shots:
        raise ValueError("shots must be a non-empty list")
    for shot in shots:
        if str(shot.get("targetActorId")) not in actor_ids:
            raise ValueError(f"Unknown targetActorId: {shot.get('targetActorId')}")


def _render_keyframes(scene: Any, out_dir: Path, shots_summary: list[dict[str, Any]]) -> list[str]:
    kf_dir = out_dir / "keyframes"
    kf_dir.mkdir(parents=True, exist_ok=True)
    saved: list[str] = []
    for shot in shots_summary:
        idx = int(shot["index"])
        frame = int(shot["startFrame"])
        filename = f"shot_{idx:02d}.png"
        filepath = kf_dir / filename
        scene.frame_set(frame)
        # Switch active camera explicitly to match the timeline marker at start_frame.
        for marker in scene.timeline_markers:
            if marker.name == f"shot_{idx:02d}" and marker.camera is not None:
                scene.camera = marker.camera
                break
        configure_png_output(scene, str(filepath))
        bpy.ops.render.render(write_still=True)
        saved.append(f"keyframes/{filename}")
    return saved


def main() -> None:
    args = _parse_args()
    spec_path = Path(args.spec).resolve()
    out_dir = Path(args.out_dir).resolve()
    assets_dir = Path(args.assets_dir).resolve() if args.assets_dir else None

    out_dir.mkdir(parents=True, exist_ok=True)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    _validate_minimal(spec)

    aspect_ratio = str(spec.get("aspectRatio", "9:16"))
    width, height = resolve_resolution(aspect_ratio)
    fps = int(spec.get("fps", 24))
    duration_sec = float(spec["durationSec"])
    total_frames = max(1, int(round(duration_sec * fps)))

    t0 = time.perf_counter()
    _clear_scene()
    scene = bpy.context.scene
    configure_workbench(scene, width=width, height=height, fps=fps, end_frame=total_frames)

    build_environment(spec.get("environment") or {})

    rigs: dict[str, dict[str, Any]] = {}
    for actor in spec["actors"]:
        rig = build_actor_rig(actor, assets_dir=assets_dir)
        animate_actor(rig, actor, fps=fps, total_frames=total_frames)
        rigs[rig["id"]] = rig

    shots_summary = build_cameras_and_markers(scene, spec["shots"], rigs, fps=fps, total_frames=total_frames)
    keyframes = _render_keyframes(scene, out_dir, shots_summary)

    # Restore first shot camera before full animation render.
    scene.frame_set(1)
    mp4_path = out_dir / "previs.mp4"
    configure_mp4_output(scene, str(mp4_path))
    bpy.ops.render.render(animation=True)

    render_ms = int(round((time.perf_counter() - t0) * 1000))
    write_meta_json(
        out_dir,
        spec=spec,
        width=width,
        height=height,
        fps=fps,
        total_frames=total_frames,
        render_ms=render_ms,
        blender_version=bpy.app.version_string,
        shots_summary=shots_summary,
        keyframes=keyframes,
    )


if __name__ == "__main__":
    main()
