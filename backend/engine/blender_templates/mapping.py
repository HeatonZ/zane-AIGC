"""Generate downstream Ref2VA mapping text and meta.json receipt."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from presets import ACTOR_COLOR_LABELS, ENV_PRESET_LABELS


def build_reference_mapping(spec: dict[str, Any]) -> str:
    actor_parts: list[str] = []
    for actor in spec.get("actors", []):
        color = str(actor.get("color", "white"))
        color_zh = ACTOR_COLOR_LABELS.get(color, color)
        label = str(actor.get("label", actor.get("id", "角色")))
        actor_parts.append(f"{color_zh}人偶对应「{label}」")
    env_preset = str((spec.get("environment") or {}).get("preset", "open_ground"))
    env_zh = ENV_PRESET_LABELS.get(env_preset, env_preset)
    actors_text = "，".join(actor_parts)
    colors = {str(actor.get("color", "white")) for actor in spec.get("actors", [])}
    model_kind = "3D白模预演" if colors <= {"white"} else "3D白模预演（含彩色角色标记）"
    return (
        f"参考视频为{model_kind}：{actors_text}，白色几何体为{env_zh}空间。"
        "仅继承参考视频的运镜轨迹、景别切换时机与角色走位动作，"
        "严禁继承白模塑料材质与纯白素模外观。"
    )


def write_meta_json(
    out_dir: Path,
    *,
    spec: dict[str, Any],
    width: int,
    height: int,
    fps: int,
    total_frames: int,
    render_ms: int,
    blender_version: str,
    shots_summary: list[dict[str, Any]],
    keyframes: list[str],
) -> dict[str, Any]:
    meta = {
        "durationSec": float(spec["durationSec"]),
        "fps": fps,
        "totalFrames": total_frames,
        "width": width,
        "height": height,
        "shotCount": len(shots_summary),
        "renderMs": render_ms,
        "blenderVersion": blender_version,
        "referenceMapping": build_reference_mapping(spec),
        "shotsSummary": shots_summary,
        "keyframes": keyframes,
    }
    meta_path = out_dir / "meta.json"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta
