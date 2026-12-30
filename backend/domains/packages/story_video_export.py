"""Story-video composition export handler owned by the story_video business package."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
from typing import Any
from uuid import uuid4

from backend.core.errors import ApiError
from backend.engine.providers.video_postproc import run_process

from .service import PackageExecution
from .story_video_compose import (
    SubtitleCue,
    VALID_STORY_MOTIONS,
    build_story_ass,
    build_story_ffmpeg_args,
    distribute_cue_timings,
    resolve_canvas_dimensions,
)
from .vox_backend import render_vox_video

STORY_VIDEO_FILENAME = "story.mp4"
_STORY_COMPOSE_TIMEOUT_SECONDS = 1200


async def compose_story_video_export(
    runtime: Any, plan: dict[str, Any], execution: PackageExecution
) -> dict[str, Any]:
    parent = await runtime._packages.get_package_run(execution.package_run_id)
    if parent is None or parent.package_id != execution.package_id or parent.owner_user_id != execution.owner_user_id:
        raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行不存在")
    raw_images = plan.get("images")
    if not isinstance(raw_images, list) or not raw_images:
        raise ApiError(400, "INVALID_EXPORT_PLAN", "至少需要 1 张图片")
    raw_narrations = plan.get("narrationAudios")
    if not isinstance(raw_narrations, list) or not raw_narrations:
        raise ApiError(400, "INVALID_EXPORT_PLAN", "至少需要 1 条配音音频")

    width, height = resolve_canvas_dimensions(plan.get("ratio"))
    fps = int(plan.get("fps") or 30)
    if fps < 12 or fps > 60:
        raise ApiError(400, "INVALID_EXPORT_PLAN", "帧率需在 12 至 60 之间")
    motion = str(plan.get("motion") or "ken_burns").strip().lower()
    if motion not in VALID_STORY_MOTIONS:
        motion = "ken_burns"
    raw_image_motions = plan.get("imageMotions")
    image_motions: list[str] | None = None
    if isinstance(raw_image_motions, list) and len(raw_image_motions) == len(raw_images):
        image_motions = [str(m or "").strip().lower() for m in raw_image_motions]
    transition = str(plan.get("transition") or "crossfade").strip().lower()
    if transition not in ("crossfade", "cut"):
        transition = "crossfade"
    try:
        bgm_volume = float(plan.get("bgmVolume") if plan.get("bgmVolume") is not None else 0.18)
    except (TypeError, ValueError):
        bgm_volume = 0.18
    bgm_volume = max(0.02, min(0.8, bgm_volume))
    export_backend = str(plan.get("exportBackend") or "ffmpeg").strip().lower()
    if export_backend not in ("ffmpeg", "vox"):
        export_backend = "ffmpeg"
    export_fallback = str(plan.get("exportBackendFallback") or "none").strip().lower()
    if export_fallback not in ("none", "ffmpeg"):
        export_fallback = "none"
    bgm_sidechain = bool(plan.get("bgmSidechain", export_backend == "vox"))
    vox_narration_pacing = bool(plan.get("voxNarrationPacing", True))
    vox_spec = plan.get("voxSpec") if isinstance(plan.get("voxSpec"), dict) else None
    export_fallback_reason: str | None = None
    vox_result: dict[str, Any] | None = None

    ffmpeg = await runtime._ffmpeg_path()
    target = runtime._export_path(execution.package_run_id, STORY_VIDEO_FILENAME)
    target.parent.mkdir(parents=True, exist_ok=True)
    work_dir = target.parent / f".work-{uuid4().hex[:8]}"
    work_dir.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".part")
    try:
        image_paths: list[Path] = []
        for idx, src in enumerate(raw_images):
            image_paths.append(
                await runtime._materialize_story_media(src, "image", execution, work_dir, f"img-{idx + 1}")
            )

        narration_paths: list[Path] = []
        narration_durs: list[float] = []
        for idx, src in enumerate(raw_narrations):
            narr_path = await runtime._materialize_story_media(
                src, "audio", execution, work_dir, f"narr-{idx + 1}"
            )
            narration_paths.append(narr_path)
            narration_durs.append(await runtime._probe_audio_duration(narr_path))

        total_duration = sum(narration_durs)
        if total_duration <= 0:
            raise ApiError(400, "INVALID_EXPORT_PLAN", "配音总时长无效")

        bgm_path: Path | None = None
        if plan.get("bgmAudio"):
            bgm_path = await runtime._materialize_story_media(
                plan["bgmAudio"], "audio", execution, work_dir, "bgm"
            )

        # Build subtitle cues
        raw_cues = plan.get("cues")
        cue_texts: list[str] = []
        if isinstance(raw_cues, list):
            for entry in raw_cues:
                t = str(entry.get("text") if isinstance(entry, dict) else entry or "").strip()
                if t:
                    cue_texts.append(t)

        # Native Remotion Vox rendering path when exportBackend == "vox"
        if export_backend == "vox":
            raw_frame_ids = plan.get("frameIds") if isinstance(plan.get("frameIds"), list) else []
            frame_ids = [
                str(raw_frame_ids[i] if i < len(raw_frame_ids) and raw_frame_ids[i] else f"f{i + 1:02d}").strip()
                for i in range(len(image_paths))
            ]
            raw_frame_texts = plan.get("frameTexts") if isinstance(plan.get("frameTexts"), list) else []
            frame_texts = [str(t or "").strip() for t in raw_frame_texts]
            prop_paths: dict[str, Path] = {}
            raw_props = plan.get("propAssets")
            if isinstance(raw_props, list):
                for p_idx, item in enumerate(raw_props):
                    p_name = (
                        str(item.get("assetName") or item.get("name") or f"prop_{p_idx + 1}").strip()
                        if isinstance(item, dict)
                        else f"prop_{p_idx + 1}"
                    )
                    prop_paths[p_name] = await runtime._materialize_story_media(
                        item, "image", execution, work_dir, f"prop-{p_idx + 1}"
                    )
            try:
                vox_result = await render_vox_video(
                    ffmpeg=ffmpeg,
                    image_paths=image_paths,
                    frame_ids=frame_ids,
                    frame_texts=frame_texts,
                    narration_paths=narration_paths,
                    bgm_path=bgm_path,
                    prop_paths=prop_paths,
                    cue_texts=cue_texts,
                    output_path=temp,
                    work_dir=work_dir,
                    width=width,
                    height=height,
                    fps=max(12, min(60, int(plan.get("fps") or 25))),
                    bgm_volume=bgm_volume if bgm_volume != 0.18 else 0.30,
                    bgm_sidechain=bgm_sidechain,
                    vox_narration_pacing=vox_narration_pacing,
                    vox_spec=vox_spec,
                    title=str(plan.get("storyTitle") or "").strip(),
                    style_preset=str(plan.get("stylePreset") or "").strip(),
                    timeout_seconds=_STORY_COMPOSE_TIMEOUT_SECONDS,
                )
            except ApiError as exc:
                if exc.code == "VOX_BACKEND_UNAVAILABLE" and export_fallback == "ffmpeg":
                    export_fallback_reason = exc.message
                    export_backend = "ffmpeg"
                    vox_result = None
                else:
                    raise

        if vox_result is not None:
            with temp.open("rb") as handle:
                head = handle.read(12)
            if b"ftyp" not in head:
                raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", "Vox Remotion 输出不是有效的 MP4")
            os.replace(temp, target)
            url = f"/api/v1/self/packages/{execution.package_id}/runs/{execution.package_run_id}/export"
            return {"url": url, **vox_result}

        cues: list[SubtitleCue] = []
        if isinstance(raw_cues, list) and raw_cues:
            if len(raw_cues) == len(narration_durs) and len(narration_durs) > 1:
                cursor = 0.0
                for entry, dur in zip(raw_cues, narration_durs):
                    text = str(entry.get("text") if isinstance(entry, dict) else entry or "").strip()
                    end = cursor + dur
                    if text:
                        cues.append(SubtitleCue(start=round(cursor, 3), end=round(end, 3), text=text))
                    cursor = end
            else:
                explicit: list[SubtitleCue] = []
                texts: list[str] = []
                for entry in raw_cues:
                    if isinstance(entry, dict):
                        text = str(entry.get("text") or "").strip()
                        start = entry.get("start")
                        end = entry.get("end")
                        if text and isinstance(start, (int, float)) and isinstance(end, (int, float)) and end > start:
                            explicit.append(SubtitleCue(start=float(start), end=float(end), text=text))
                        elif text:
                            texts.append(text)
                    elif isinstance(entry, str) and entry.strip():
                        texts.append(entry.strip())
                cues = explicit if explicit else distribute_cue_timings(texts, total_duration)

        subtitle_cfg = plan.get("subtitle") if isinstance(plan.get("subtitle"), dict) else {}
        subtitle_burn = plan.get("subtitleBurn") is not False
        ass_content = build_story_ass(cues, width=width, height=height, subtitle_cfg=subtitle_cfg)
        ass_filename: str | None = None
        if ass_content and subtitle_burn:
            ass_filename = "subtitles.ass"
            (work_dir / ass_filename).write_text(ass_content, encoding="utf-8")

        # Compute per-image durations
        raw_weights = plan.get("imageWeights")
        if isinstance(raw_weights, list) and len(raw_weights) == len(image_paths) and all(
            isinstance(w, (int, float)) and w > 0 for w in raw_weights
        ):
            w_sum = sum(float(w) for w in raw_weights)
            image_durations = [max(0.4, total_duration * float(w) / w_sum) for w in raw_weights]
        elif len(image_paths) == len(narration_durs) and len(narration_durs) > 1:
            image_durations = list(narration_durs)
        else:
            per = total_duration / len(image_paths)
            image_durations = [per for _ in image_paths]

        cmd = build_story_ffmpeg_args(
            ffmpeg=ffmpeg,
            image_paths=image_paths,
            image_durations=image_durations,
            narration_paths=narration_paths,
            bgm_path=bgm_path,
            bgm_volume=bgm_volume,
            total_duration=total_duration,
            width=width,
            height=height,
            fps=fps,
            transition=transition,
            motion=motion,
            image_motions=image_motions,
            ass_filename=ass_filename,
            output_path=temp,
            filter_script_path=work_dir / "story_filter.ffscript",
            bgm_sidechain=bgm_sidechain,
        )
        code, _stdout, stderr = await run_process(
            cmd, cwd=work_dir, timeout_seconds=_STORY_COMPOSE_TIMEOUT_SECONDS
        )
        if code != 0 or not temp.is_file() or temp.stat().st_size <= 0:
            detail = stderr.decode("utf-8", "replace")[-400:]
            raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", f"ffmpeg 合成故事视频失败：{detail or code}")
        with temp.open("rb") as handle:
            head = handle.read(12)
        if b"ftyp" not in head:
            raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", "ffmpeg 输出不是有效的 MP4")
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
        shutil.rmtree(work_dir, ignore_errors=True)

    url = f"/api/v1/self/packages/{execution.package_id}/runs/{execution.package_run_id}/export"
    return {
        "url": url,
        "duration": round(total_duration, 2),
        "width": width,
        "height": height,
        "imageCount": len(image_paths),
        "narrationCount": len(narration_paths),
        "subtitleCount": len(cues),
        "burnSubtitles": subtitle_burn,
        "cues": [{"start": c.start, "end": c.end, "text": c.text} for c in cues],
        "hasBgm": bgm_path is not None,
        "exportBackend": "ffmpeg",
        **({"exportFallbackReason": export_fallback_reason} if export_fallback_reason else {}),
    }
