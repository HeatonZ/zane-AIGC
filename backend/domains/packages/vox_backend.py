"""Native Remotion-based Vox story video rendering backend for ``story_video``.

Owns:
- Canonical template discovery & content-hash sync (``vox_templates/`` -> Remotion dir).
- Auto-building eye-friendly v4.11 Vox specs from storyboard frames, props, cues, and audio timings.
- Resolving logical asset references (``frame:f01``, ``prop:name``, ``full/``, ``depth/``, ``sfx/``).
- Isolated per-run ``--public-dir`` + ``--props`` Remotion rendering + sidechain audio master mix.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any
from uuid import uuid4

from backend.core.errors import ApiError
from backend.engine.providers.video_postproc import run_process

from .vox_assets import extract_alpha_cutout, make_depth_pair, make_grain_tile, prepare_full_frame
from .vox_audio import generate_vox_sfx_pack, mix_vox_master_audio, prepare_vox_narration

VOX_TEMPLATE_VERSION = "4.12.1"
_VOX_RENDER_TIMEOUT_SECONDS = 900
_TEMPLATE_DIR = Path(__file__).resolve().parent / "vox_templates"
_TEMPLATE_FILES = ("VoxKit.tsx", "VoxStoryEngine.tsx", "VoxRoot.tsx", "vox_entry.ts", "vox_chrome.ts")
_DEFAULT_REMOTION_CANDIDATES = (
    Path("E:/Data/hermes/tools/vox_remotion"),
    Path("F:/temp/hermes/2026-12-29/vox_remotion"),
)
_FONT_CANDIDATES = (
    Path("F:/temp/hermes/2026-12-29/vox_remotion/public/fonts/NotoSansSC.ttf"),
    Path("E:/Data/hermes/tools/vox_remotion/public/fonts/NotoSansSC.ttf"),
    Path("C:/Windows/Fonts/msyhbd.ttc"),
    Path("C:/Windows/Fonts/msyh.ttc"),
)
_CAMERA_MOVES = ("push_in", "pan_left", "pull_out", "pan_right", "tilt_up", "parallax", "static")
_TRANSITIONS = ("paper_slide", "whip_left", "tear", "whip_up", "flash")
# layerMotion / tilt3d only render on the parallax stage kinds; elsewhere they are silently ignored.
_LAYER_MOTION_KINDS = ("hook_25d", "depth_title")


def _remotion_bin(remotion_dir: Path) -> Path | None:
    bin_dir = remotion_dir / "node_modules" / ".bin"
    for name in ("remotion.cmd", "remotion.exe", "remotion"):
        cand = bin_dir / name
        if cand.is_file():
            return cand
    return None


def resolve_vox_remotion_dir() -> Path | None:
    """Locate a usable Remotion workspace directory containing ``node_modules/.bin/remotion``."""
    env_dir = os.environ.get("VOX_REMOTION_DIR", "").strip()
    candidates: list[Path] = []
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.extend(_DEFAULT_REMOTION_CANDIDATES)
    for cand in candidates:
        if cand.is_dir() and _remotion_bin(cand) is not None:
            return cand
    return None


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sync_vox_templates(remotion_dir: Path) -> list[str]:
    """Copy canonical backend vox templates into ``remotion_dir/src/`` only when content changes."""
    src_dir = remotion_dir / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    updated: list[str] = []
    for name in _TEMPLATE_FILES:
        src = _TEMPLATE_DIR / name
        if not src.is_file():
            raise ApiError(500, "VOX_TEMPLATE_MISSING", f"缺少 Vox 模板文件：{name}")
        content = src.read_bytes()
        dst = src_dir / name
        if dst.is_file() and _sha256_bytes(dst.read_bytes()) == _sha256_bytes(content):
            continue
        tmp = dst.with_name(dst.name + ".tmp")
        tmp.write_bytes(content)
        os.replace(tmp, dst)
        updated.append(name)
    return updated


def _ensure_font_in_public(public_dir: Path, remotion_dir: Path) -> None:
    fonts_dir = public_dir / "fonts"
    fonts_dir.mkdir(parents=True, exist_ok=True)
    target = fonts_dir / "NotoSansSC.ttf"
    if target.is_file() and target.stat().st_size > 1000:
        return
    candidates = [remotion_dir / "public" / "fonts" / "NotoSansSC.ttf", *_FONT_CANDIDATES]
    for cand in candidates:
        if cand.is_file() and cand.stat().st_size > 1000:
            shutil.copy2(cand, target)
            return


def _split_two_lines(text: str, max_line: int = 12) -> str:
    clean = re.sub(r"\s+", "", str(text or "").strip())
    if not clean or "\n" in text:
        return str(text or "").strip()
    if len(clean) <= max_line:
        return clean
    parts = [p.strip() for p in re.split(r"[，,、；;]", str(text).strip()) if p.strip()]
    if len(parts) >= 2:
        half = len(clean) / 2.0
        left: list[str] = []
        acc = 0
        for p in parts:
            if left and abs((acc + len(p)) - half) > abs(acc - half):
                break
            left.append(p)
            acc += len(p)
        right = parts[len(left) :]
        if left and right:
            return f"{'，'.join(left)}\n{'，'.join(right)}"
    mid = len(clean) // 2
    return f"{clean[:mid]}\n{clean[mid:]}"


def _pick_header_label(title: str, style_preset: str, idx: int, total: int) -> str:
    base = str(title or "").strip() or str(style_preset or "").strip() or "深度拆解"
    if idx == 0:
        return f"开场 · {base[:10]}"
    if idx == total - 1:
        return f"结语 · {base[:10]}"
    return f"拆局 · {base[:10]}"


def _safe_slug(name: str, fallback: str) -> str:
    raw = str(name or "").strip()
    ascii_only = re.sub(r"[^a-zA-Z0-9_-]+", "_", raw).strip("_").lower()
    if raw and re.fullmatch(r"[a-zA-Z0-9_-]+", raw):
        return ascii_only
    if not raw:
        return fallback
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    return f"{ascii_only}_{digest}" if ascii_only else f"{fallback}_{digest}"


def _extract_caption_entries(
    cue_texts: list[str],
    total_frames: int,
    timings: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    texts = [str(t).strip() for t in cue_texts if str(t).strip()]
    if not texts:
        return []
    segs = (timings or {}).get("segments") or []
    captions: list[dict[str, Any]] = []
    if len(segs) == len(texts):
        for idx, (text, seg) in enumerate(zip(texts, segs)):
            f0 = max(0, min(total_frames - 1, int(seg.get("startFrame", 0))))
            next_f0 = int(segs[idx + 1].get("startFrame", total_frames)) if idx + 1 < len(segs) else total_frames
            dur = max(12, min(total_frames - f0, next_f0 - f0))
            formatted = _split_two_lines(text)
            entry: dict[str, Any] = {"from": f0, "dur": dur, "text": formatted, "highlights": []}
            if "\n" in formatted and dur >= 32:
                entry["line2At"] = max(10, min(dur - 12, int(round(dur * 0.44))))
            captions.append(entry)
        return captions

    # Proportional distribution by character count
    weights = [max(4, len(re.sub(r"\s+", "", t))) for t in texts]
    w_sum = float(sum(weights))
    cursor = 0
    for idx, (text, w) in enumerate(zip(texts, weights)):
        is_last = idx == len(texts) - 1
        dur = (total_frames - cursor) if is_last else max(15, int(round(total_frames * (w / w_sum))))
        if cursor >= total_frames:
            break
        dur = max(1, min(total_frames - cursor, dur))
        formatted = _split_two_lines(text)
        entry = {"from": cursor, "dur": dur, "text": formatted, "highlights": []}
        if "\n" in formatted and dur >= 32:
            entry["line2At"] = max(10, min(dur - 12, int(round(dur * 0.44))))
        captions.append(entry)
        cursor += dur
    return captions


def build_auto_vox_spec(
    *,
    title: str,
    fps: int,
    total_frames: int,
    width: int,
    height: int,
    frame_ids: list[str],
    frame_texts: list[str],
    prop_names: list[str],
    cue_texts: list[str],
    has_bgm: bool,
    bgm_volume: float,
    bgm_sidechain: bool,
    style_preset: str,
    timings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a complete, eye-friendly v4.11 VoxStorySpec without jitter/confetti."""
    n = max(1, len(frame_ids))
    safe_total = max(25 * n, int(total_frames)) if total_frames > 0 else max(75, n * 75)
    # Use actual total_frames when provided (even shorter for unit tests)
    if total_frames > 0:
        safe_total = max(n, int(total_frames))
    per = safe_total // n
    shots: list[dict[str, Any]] = []
    sfx: list[dict[str, Any]] = []
    cursor = 0
    climax_idx = n // 2 if n >= 3 else -1

    for idx, fid in enumerate(frame_ids):
        dur = (safe_total - cursor) if idx == n - 1 else max(1, per)
        label = _pick_header_label(title, style_preset, idx, n)
        excerpt = (frame_texts[idx] if idx < len(frame_texts) else "") or title or f"第 {idx + 1} 镜"
        short_excerpt = re.sub(r"[，。！？；：、\s]+", " ", excerpt).strip()[:12]
        mv = _CAMERA_MOVES[idx % len(_CAMERA_MOVES)]
        tr = _TRANSITIONS[idx % len(_TRANSITIONS)] if idx > 0 else None

        if idx == 0:
            shot: dict[str, Any] = {
                "id": f"s{idx + 1:02d}_hook",
                "kind": "hook_25d",
                "from": cursor,
                "dur": dur,
                "headerLabel": label,
                "accentColor": "#FFE44D",
                "bgSrc": f"depth/{fid}_bg.png",
                "fgSrc": f"depth/{fid}_fg.png",
                "popInFg": True,
                "cameraMove": "push_in",
                "starburst": {"cx": width // 2, "cy": int(height * 0.36), "color": "#FFE44D", "opacity": 0.11, "rays": 22},
                "topShade": 0.34,
                "bottomShade": 0.56,
                "bigTop": (title or "关键真相")[:6],
                "bigMain": short_excerpt[:6] or "现场拆解",
                "bigTopSize": 132,
                "bigMainSize": 82,
                "bigLeftPx": 52,
                "bigTopPx": 116,
            }
            sfx.append({"src": "sfx/stamp_thud.wav", "at": min(3, max(0, dur - 1)), "volume": 0.32})
        elif idx == climax_idx:
            shot = {
                "id": f"s{idx + 1:02d}_climax",
                "kind": "depth_title",
                "from": cursor,
                "dur": dur,
                "headerLabel": label,
                "accentColor": "#E0342A",
                "bgSrc": f"depth/{fid}_bg.png",
                "fgSrc": f"depth/{fid}_fg.png",
                "popInFg": True,
                "cameraMove": "parallax",
                "starburst": {"cx": width // 2, "cy": int(height * 0.38), "color": "#FFFFFF", "opacity": 0.10, "rays": 20},
                "topShade": 0.36,
                "bottomShade": 0.56,
                "bigTitle": short_excerpt[:6] or "真相现形",
                "bigTitleSize": 116,
                "bigAlign": "center",
                "bigTopPx": 102,
            }
            sfx.append({"src": "sfx/tear_wipe.wav", "at": cursor, "volume": 0.30, "dur": 10})
        elif idx == n - 1 and n >= 4:
            cards = [{"src": f"full/{cfid}.png", "label": f"{ci + 1:02d}"} for ci, cfid in enumerate(frame_ids[:4])]
            shot = {
                "id": f"s{idx + 1:02d}_scrapbook",
                "kind": "scrapbook_ending",
                "from": cursor,
                "dur": dur,
                "headerLabel": label,
                "accentColor": "#E0342A",
                "transition": "paper_slide",
                "scrapbook": {
                    "theme": "warm",
                    "kicker": "CASE CLOSED · 拆局档案",
                    "title": (title or "核心证据链")[:10],
                    "subtitle": short_excerpt[:14] or "细节都在眼前",
                    "accentColor": "#E0342A",
                    "cards": cards,
                },
            }
            sfx.append({"src": "sfx/paper_slide.wav", "at": cursor, "volume": 0.30, "dur": 8})
        else:
            shot = {
                "id": f"s{idx + 1:02d}_{fid}",
                "kind": "full_callout",
                "from": cursor,
                "dur": dur,
                "headerLabel": label,
                "accentColor": "#FFE44D" if idx % 2 == 0 else "#E0342A",
                "src": f"full/{fid}.png",
                "cameraMove": mv,
                "bottomShade": 0.54,
            }
            if tr:
                if tr == "tear":
                    shot["wipe"] = {"direction": "left", "shape": "torn", "durationFrames": 12, "color": "#F3EDE0", "edgeRoughness": 14}
                    sfx.append({"src": "sfx/tear_wipe.wav", "at": cursor, "volume": 0.28, "dur": 10})
                else:
                    shot["transition"] = tr
                    sfx.append({"src": "sfx/whoosh_whip.wav" if "whip" in tr else "sfx/paper_slide.wav", "at": cursor, "volume": 0.26, "dur": 8})
            if idx % 3 == 1 and short_excerpt:
                shot["badge"] = {
                    "indexTag": f"#{idx:02d}",
                    "label": short_excerpt[:12],
                    "x": 58,
                    "y": 182,
                    "enterAt": min(8, max(0, dur - 4)),
                    "accentColor": "#E0342A",
                    "variant": "editorial_paper",
                }
                sfx.append({"src": "sfx/marker_swipe.wav", "at": min(safe_total - 1, cursor + min(10, max(0, dur - 2))), "volume": 0.20})
            elif idx % 3 == 2 and dur >= 24:
                shot["magnifier"] = {
                    "src": f"full/{fid}.png",
                    "focusX": width // 2,
                    "focusY": int(height * 0.58),
                    "cx": int(width * 0.74),
                    "cy": int(height * 0.34),
                    "radius": 136,
                    "zoom": 1.32,
                    "enterAt": min(14, max(0, dur - 10)),
                    "label": short_excerpt[:10] or "关键细节",
                    "accentColor": "#E0342A",
                }
                sfx.append({"src": "sfx/pop_tick.wav", "at": min(safe_total - 1, cursor + min(18, max(0, dur - 2))), "volume": 0.24, "dur": 6})
        shots.append(shot)
        cursor += dur

    # Optional prop slide-in on the first full_callout when props are available
    if prop_names:
        for s in shots:
            if s.get("kind") == "full_callout":
                s["props"] = [{
                    "src": f"props/{prop_names[0]}.png",
                    "x": int(width * 0.80),
                    "y": int(height * 0.24),
                    "w": 220,
                    "enterAt": min(8, max(0, s["dur"] - 4)),
                    "dur": 12,
                    "from": {"x": width + 180, "y": int(height * 0.22), "rotate": 12, "scale": 0.85},
                    "rotate": -4,
                }]
                sfx.append({"src": "sfx/paper_slide.wav", "at": min(safe_total - 1, s["from"] + 8), "volume": 0.24, "dur": 8})
                break

    sfx_sorted = sorted(
        (c for c in sfx if 0 <= int(c.get("at", -1)) < safe_total),
        key=lambda c: int(c["at"]),
    )
    captions = _extract_caption_entries(cue_texts, safe_total, timings)
    bgm_drops: list[dict[str, Any]] = []
    if has_bgm and climax_idx >= 0 and climax_idx < len(shots):
        drop_at = round(shots[climax_idx]["from"] / float(max(1, fps)), 2)
        if drop_at >= 1.0:
            bgm_drops.append({"atSec": drop_at, "durSec": 0.36})

    return {
        "title": title or "Vox 视觉故事",
        "fps": fps,
        "width": width,
        "height": height,
        "totalFrames": safe_total,
        "narration": "narration.wav",
        **({"bgm": "bgm.audio"} if has_bgm else {}),
        "bgmVolume": round(max(0.05, min(0.8, bgm_volume)), 3),
        "bgmSidechain": bool(bgm_sidechain),
        "bgmDrops": bgm_drops,
        "confetti": {"enabled": False},
        "grain": "grain_tile.png",
        "shots": shots,
        "captions": captions,
        "sfx": sfx_sorted,
    }


def collect_vox_spec_warnings(vox_spec: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Static pre-flight warnings for a Vox spec (no assets, no render).

    Surfaces configs the template would otherwise drop silently:
    - ``layerMotion`` / ``tilt3d`` on kinds that do not support them;
    - a non-object ``chrome`` (engine falls back to the default header/badge).
    """
    if not isinstance(vox_spec, dict):
        return []
    warnings: list[dict[str, Any]] = []
    if "chrome" in vox_spec and not isinstance(vox_spec.get("chrome"), dict):
        warnings.append(
            {
                "code": "invalid_chrome",
                "message": "chrome 必须是对象；当前值已忽略，回落默认页眉与 inline 角标",
            }
        )
    shots = vox_spec.get("shots")
    if not isinstance(shots, list):
        return warnings
    for idx, shot in enumerate(shots):
        if not isinstance(shot, dict):
            continue
        kind = str(shot.get("kind") or "")
        if kind in _LAYER_MOTION_KINDS:
            continue
        shot_id = str(shot.get("id") or f"s{idx + 1:02d}")
        for field, code in (("layerMotion", "ignored_layer_motion"), ("tilt3d", "ignored_tilt3d")):
            if shot.get(field) is None:
                continue
            warnings.append(
                {
                    "code": code,
                    "shotId": shot_id,
                    "kind": kind,
                    "message": f"{field} 在 {kind or '未知'} 镜头上会被忽略（仅 hook_25d / depth_title 支持）",
                }
            )
    return warnings


def _resolve_logical_media_path(
    rel: Any,
    *,
    frame_map: dict[str, Path],
    prop_map: dict[str, Path],
    active_dir: Path,
    width: int,
    height: int,
    seed_idx: int,
) -> Any:
    if not isinstance(rel, str) or not rel.strip():
        return rel
    val = rel.strip().replace("\\", "/").lstrip("/")

    if val.startswith("frame:"):
        fid = val.split(":", 1)[1].strip()
        src = frame_map.get(fid)
        if src is not None:
            out_rel = f"full/{fid}.png"
            out_p = active_dir / out_rel
            if not out_p.is_file():
                prepare_full_frame(src, out_p, width, height, seed=20261230 + seed_idx)
            return out_rel
        return val

    if val.startswith("prop:"):
        raw_name = val.split(":", 1)[1].strip()
        pname = _safe_slug(raw_name, "prop")
        src = prop_map.get(raw_name) or prop_map.get(pname)
        if src is not None:
            out_rel = f"props/{pname}.png"
            out_p = active_dir / out_rel
            if not out_p.is_file():
                extract_alpha_cutout(src, out_p, target_h=460)
            return out_rel
        return val

    m_full = re.match(r"^full/([a-zA-Z0-9_-]+)\.png$", val)
    if m_full and not (active_dir / val).is_file():
        fid = m_full.group(1)
        src = frame_map.get(fid)
        if src is not None:
            prepare_full_frame(src, active_dir / val, width, height, seed=20261230 + seed_idx)

    m_depth = re.match(r"^depth/([a-zA-Z0-9_-]+)_(fg|bg)\.png$", val)
    if m_depth and not (active_dir / val).is_file():
        fid = m_depth.group(1)
        src = frame_map.get(fid)
        if src is not None:
            make_depth_pair(
                src,
                active_dir / f"depth/{fid}_fg.png",
                active_dir / f"depth/{fid}_bg.png",
                width,
                height,
            )

    m_prop = re.match(r"^props/([a-zA-Z0-9_-]+)\.png$", val)
    if m_prop and not (active_dir / val).is_file():
        pname = m_prop.group(1)
        src = prop_map.get(pname)
        if src is not None:
            extract_alpha_cutout(src, active_dir / val, target_h=460)

    return val


def resolve_spec_assets(
    spec: dict[str, Any],
    *,
    frame_map: dict[str, Path],
    prop_map: dict[str, Path],
    active_dir: Path,
    width: int,
    height: int,
) -> dict[str, Any]:
    """Deep-walk a VoxStorySpec, resolving logical refs and generating needed assets."""
    out = copy.deepcopy(spec)
    counter = [0]

    def walk(node: Any, key_name: str = "") -> Any:
        if isinstance(node, dict):
            result: dict[str, Any] = {}
            for k, v in node.items():
                if k in ("src", "bgSrc", "fgSrc", "propSrc", "frontSrc", "backSrc", "underSrc") and isinstance(v, str):
                    counter[0] += 1
                    result[k] = _resolve_logical_media_path(
                        v,
                        frame_map=frame_map,
                        prop_map=prop_map,
                        active_dir=active_dir,
                        width=width,
                        height=height,
                        seed_idx=counter[0],
                    )
                else:
                    result[k] = walk(v, k)
            return result
        if isinstance(node, list):
            return [walk(item, key_name) for item in node]
        return node

    return walk(out)


async def render_vox_video(
    *,
    ffmpeg: str,
    image_paths: list[Path],
    frame_ids: list[str],
    frame_texts: list[str],
    narration_paths: list[Path],
    bgm_path: Path | None,
    prop_paths: dict[str, Path],
    cue_texts: list[str],
    output_path: Path,
    work_dir: Path,
    width: int = 1080,
    height: int = 1920,
    fps: int = 25,
    bgm_volume: float = 0.30,
    bgm_sidechain: bool = True,
    vox_narration_pacing: bool = True,
    vox_spec: dict[str, Any] | None = None,
    title: str = "",
    style_preset: str = "",
    timeout_seconds: int = _VOX_RENDER_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Stage assets, run Remotion VoxStoryEngine with isolated props/public-dir, and master-mix."""
    remotion_dir = resolve_vox_remotion_dir()
    if remotion_dir is None:
        raise ApiError(
            503,
            "VOX_BACKEND_UNAVAILABLE",
            "未检测到可用的 Remotion Vox 渲染环境（可通过 VOX_REMOTION_DIR 配置）",
        )
    remotion_bin = _remotion_bin(remotion_dir)
    if remotion_bin is None:
        raise ApiError(503, "VOX_BACKEND_UNAVAILABLE", "Remotion 可执行文件缺失")
    def _stage_static_assets() -> None:
        sync_vox_templates(remotion_dir)
        active_dir.mkdir(parents=True, exist_ok=True)
        _ensure_font_in_public(public_dir, remotion_dir)
        # 1. Grain tile + 12 Foley SFX pack
        make_grain_tile(active_dir / "grain_tile.png")
        generate_vox_sfx_pack(active_dir / "sfx")

    public_dir = work_dir / "vox_public"
    active_dir = public_dir / "active_story"
    await asyncio.to_thread(_stage_static_assets)

    # 2. Narration preparation (merge multiple narrations if needed, optional pacing)
    narr_src = narration_paths[0]
    if len(narration_paths) > 1:
        concat_list = work_dir / "narr_concat.txt"
        concat_list.write_text(
            "\n".join(f"file '{p.as_posix()}'" for p in narration_paths),
            encoding="utf-8",
        )
        merged_wav = work_dir / "narr_merged.wav"
        code, _o, err = await run_process(
            [ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list), "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(merged_wav)],
            cwd=work_dir,
            timeout_seconds=120,
        )
        if code != 0 or not merged_wav.is_file():
            raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", f"合并旁白失败：{err.decode('utf-8', 'replace')[-300:]}")
        narr_src = merged_wav
    narr_out = active_dir / "narration.wav"
    if vox_narration_pacing:
        timings = await asyncio.to_thread(prepare_vox_narration, ffmpeg, narr_src, narr_out, fps=fps)
    else:
        code, _o, err = await run_process(
            [ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(narr_src), "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(narr_out)],
            cwd=work_dir,
            timeout_seconds=120,
        )
        if code != 0 or not narr_out.is_file():
            raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", f"转码旁白失败：{err.decode('utf-8', 'replace')[-300:]}")
        timings = None

    # 3. Copy BGM into active_story if present
    staged_bgm: Path | None = None
    if bgm_path is not None and bgm_path.is_file():
        suffix = bgm_path.suffix or ".wav"
        staged_bgm = active_dir / f"bgm{suffix}"
        await asyncio.to_thread(shutil.copy2, bgm_path, staged_bgm)

    # 4. Prepare frame map & prop map
    norm_frame_ids = [
        (frame_ids[i] if i < len(frame_ids) and frame_ids[i] else f"f{i + 1:02d}")
        for i in range(len(image_paths))
    ]
    frame_map = {fid: path for fid, path in zip(norm_frame_ids, image_paths)}

    # 5. Build or resolve spec
    if vox_spec and isinstance(vox_spec, dict) and vox_spec.get("shots"):
        spec = await asyncio.to_thread(
            resolve_spec_assets,
            vox_spec,
            frame_map=frame_map,
            prop_map=prop_paths,
            active_dir=active_dir,
            width=width,
            height=height,
        )
        spec.setdefault("fps", fps)
        spec.setdefault("width", width)
        spec.setdefault("height", height)
        spec.setdefault("grain", "grain_tile.png")
        spec.setdefault("confetti", {"enabled": False})
        spec["narration"] = "narration.wav"
        if staged_bgm is not None:
            spec["bgm"] = staged_bgm.name
            spec.setdefault("bgmVolume", round(bgm_volume, 3))
            spec["bgmSidechain"] = bool(spec.get("bgmSidechain", bgm_sidechain))
        else:
            spec.pop("bgm", None)
            spec["bgmSidechain"] = False
        if not spec.get("totalFrames"):
            spec["totalFrames"] = (timings or {}).get("totalFrames") or max(
                int(s.get("from", 0)) + int(s.get("dur", 0)) for s in spec["shots"]
            )
        if not spec.get("captions") and cue_texts:
            spec["captions"] = _extract_caption_entries(cue_texts, int(spec["totalFrames"]), timings)
        spec.setdefault("sfx", [])
    else:
        # Auto-prepare full/depth/prop assets used by build_auto_vox_spec
        def _stage_auto_assets() -> list[str]:
            slugs: list[str] = []
            for idx, (fid, path) in enumerate(zip(norm_frame_ids, image_paths)):
                prepare_full_frame(path, active_dir / f"full/{fid}.png", width, height, seed=20261230 + idx)
            if norm_frame_ids:
                make_depth_pair(frame_map[norm_frame_ids[0]], active_dir / f"depth/{norm_frame_ids[0]}_fg.png", active_dir / f"depth/{norm_frame_ids[0]}_bg.png", width, height)
            if len(norm_frame_ids) >= 3:
                cid = norm_frame_ids[len(norm_frame_ids) // 2]
                make_depth_pair(frame_map[cid], active_dir / f"depth/{cid}_fg.png", active_dir / f"depth/{cid}_bg.png", width, height)
            for pname, ppath in prop_paths.items():
                slug = _safe_slug(pname, f"prop_{len(slugs) + 1}")
                extract_alpha_cutout(ppath, active_dir / f"props/{slug}.png", target_h=460)
                slugs.append(slug)
            return slugs

        prop_slugs = await asyncio.to_thread(_stage_auto_assets)

        total_frames = int((timings or {}).get("totalFrames") or max(75, len(norm_frame_ids) * 75))
        spec = build_auto_vox_spec(
            title=title,
            fps=fps,
            total_frames=total_frames,
            width=width,
            height=height,
            frame_ids=norm_frame_ids,
            frame_texts=frame_texts,
            prop_names=prop_slugs,
            cue_texts=cue_texts,
            has_bgm=staged_bgm is not None,
            bgm_volume=bgm_volume,
            bgm_sidechain=bgm_sidechain,
            style_preset=style_preset,
            timings=timings,
        )
        if staged_bgm is not None:
            spec["bgm"] = staged_bgm.name

    # 5b. v4.12 top-level chrome: only an object is honoured; the auto branch shares the same switch.
    raw_chrome = vox_spec.get("chrome") if isinstance(vox_spec, dict) else None
    if isinstance(raw_chrome, dict):
        spec["chrome"] = copy.deepcopy(raw_chrome)
    else:
        spec.pop("chrome", None)
    spec_warnings = collect_vox_spec_warnings(vox_spec if isinstance(vox_spec, dict) else None)

    # Ensure Remotion tsconfig/props work cleanly via an isolated props JSON
    props_file = work_dir / f"vox-props-{uuid4().hex[:8]}.json"
    props_file.write_text(json.dumps({"spec": spec}, ensure_ascii=False), encoding="utf-8")
    raw_mp4 = work_dir / "vox_raw.mp4"

    render_cmd = [
        str(remotion_bin),
        "render",
        "src/vox_entry.ts",
        "VoxStoryEngine",
        str(raw_mp4),
        f"--props={props_file}",
        f"--public-dir={public_dir}",
        "--codec=h264",
        "--crf=18",
        "--audio-codec=aac",
    ]
    code, _stdout, stderr = await run_process(
        render_cmd,
        cwd=remotion_dir,
        timeout_seconds=timeout_seconds,
    )
    if code != 0 or not raw_mp4.is_file() or raw_mp4.stat().st_size <= 0:
        detail = stderr.decode("utf-8", "replace")[-500:]
        raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", f"Remotion Vox 渲染失败：{detail or code}")

    duration_sec = round(float(spec["totalFrames"]) / float(max(1, int(spec["fps"]))), 3)
    mix_stats = await mix_vox_master_audio(
        ffmpeg,
        raw_mp4,
        narr_out,
        staged_bgm,
        output_path,
        duration_sec=duration_sec,
        bgm_volume=float(spec.get("bgmVolume", bgm_volume)),
        bgm_sidechain=bool(spec.get("bgmSidechain", bgm_sidechain)),
        bgm_drops=spec.get("bgmDrops") if isinstance(spec.get("bgmDrops"), list) else None,
        timeout_seconds=timeout_seconds,
    )

    cues_out = []
    for cap in spec.get("captions") or []:
        if not isinstance(cap, dict):
            continue
        start_s = round(float(cap.get("from", 0)) / float(max(1, int(spec["fps"]))), 3)
        end_s = round(start_s + float(cap.get("dur", 0)) / float(max(1, int(spec["fps"]))), 3)
        cues_out.append({"start": start_s, "end": end_s, "text": str(cap.get("text") or "").replace("\n", " ")})

    return {
        "duration": round(duration_sec, 2),
        "width": int(spec.get("width", width)),
        "height": int(spec.get("height", height)),
        "imageCount": len(image_paths),
        "narrationCount": len(narration_paths),
        "subtitleCount": len(cues_out),
        "burnSubtitles": True,
        "cues": cues_out,
        "hasBgm": staged_bgm is not None,
        "exportBackend": "vox",
        "templateVersion": VOX_TEMPLATE_VERSION,
        "shotCount": len(spec.get("shots") or []),
        "specWarnings": spec_warnings,
        "integratedLufs": mix_stats.get("integratedLufs"),
        "truePeakDbfs": mix_stats.get("truePeakDbfs"),
        "blackFrameCount": mix_stats.get("blackFrameCount"),
        **({"timings": timings} if timings else {}),
    }
