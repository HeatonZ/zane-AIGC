"""Zero-GPU 2D animatic (static storyboard + locked audio + subtitles) export handler."""
from __future__ import annotations

import math
import os
from pathlib import Path
import shutil
from typing import Any
from uuid import uuid4

from backend.core.errors import ApiError
from backend.engine.providers.video_postproc import run_process

from .segment_audio import (
    _AttemptUploads,
    _probe,
    check_execution_cancel,
    execution_cancel,
)
from .service import PackageExecution
from .story_video_compose import (
    SubtitleCue,
    build_story_ass,
    distribute_cue_timings,
    resolve_canvas_dimensions,
)

ANIMATIC_FILENAME = "animatic.mp4"
_ANIMATIC_TIMEOUT_SECONDS = 600
_MAX_SHOTS = 120
_MAX_AUDIOS_PER_SHOT = 20


def _finite_number(value: Any, *, field: str, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ApiError(400, "INVALID_EXPORT_PLAN", f"{field} 必须为 {lo}–{hi} 之间的有限数值")
    result = float(value)
    if result < lo or result > hi:
        raise ApiError(400, "INVALID_EXPORT_PLAN", f"{field} 必须为 {lo}–{hi} 之间的数值")
    return result


async def _render_shot_audio(
    *,
    ffmpeg: str,
    audio_paths: list[Path],
    audio_durs: list[float],
    shot_gap: float,
    shot_dur: float,
    output_wav: Path,
    work_dir: Path,
    cancel,
) -> list[float]:
    starts: list[float] = []
    if not audio_paths:
        args = [
            ffmpeg, "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
            "-t", f"{shot_dur:.6f}",
            "-c:a", "pcm_s16le",
            str(output_wav),
        ]
    else:
        args = [ffmpeg, "-nostdin", "-v", "error", "-y"]
        for path in audio_paths:
            args += ["-i", str(path)]
        filters: list[str] = []
        cursor = 0.0
        for idx, dur in enumerate(audio_durs):
            delay_ms = max(0, int(round(cursor * 1000)))
            starts.append(delay_ms / 1000.0)
            filters.append(
                f"[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"adelay={delay_ms}|{delay_ms},asetpts=PTS-STARTPTS[a{idx}]"
            )
            cursor += dur + shot_gap
        labels = "".join(f"[a{idx}]" for idx in range(len(audio_paths)))
        filters.append(
            f"{labels}amix=inputs={len(audio_paths)}:duration=longest:dropout_transition=0:normalize=0,"
            f"apad=whole_dur={shot_dur:.6f},atrim=0:{shot_dur:.6f},"
            f"alimiter=limit=0.794:attack=1:release=50:level=false:latency=true[out]"
        )
        args += ["-filter_complex", ";".join(filters), "-map", "[out]", "-c:a", "pcm_s16le", str(output_wav)]
    code, _stdout, stderr = await run_process(args, cwd=work_dir, timeout_seconds=120, cancel_event=cancel)
    if code != 0 or not output_wav.is_file() or output_wav.stat().st_size <= 0:
        detail = stderr.decode("utf-8", "replace")[-300:]
        raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", f"静态预演音轨处理失败：{detail or code}")
    if cancel.is_set():
        raise ApiError(409, "RUN_CANCELLED", "静态预演已取消")
    return starts


def _extract_subtitle_texts(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ApiError(400, "INVALID_EXPORT_PLAN", "shot.subtitles 必须为数组")
    texts: list[str] = []
    for item in raw:
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned:
                texts.append(cleaned)
        elif isinstance(item, dict):
            cleaned = str(item.get("text") or "").strip()
            if cleaned:
                texts.append(cleaned)
        else:
            raise ApiError(400, "INVALID_EXPORT_PLAN", "shot.subtitles 项必须为字符串或对象")
    return texts


async def compose_animatic_export(
    runtime: Any, plan: dict[str, Any], execution: PackageExecution
) -> dict[str, Any]:
    parent = await runtime._packages.get_package_run(execution.package_run_id)
    if parent is None or parent.package_id != execution.package_id or parent.owner_user_id != execution.owner_user_id:
        raise ApiError(404, "OBJECT_NOT_FOUND", "场景包运行不存在")

    raw_shots = plan.get("shots")
    if not isinstance(raw_shots, list) or not 1 <= len(raw_shots) <= _MAX_SHOTS:
        raise ApiError(400, "INVALID_EXPORT_PLAN", f"shots 必须为 1–{_MAX_SHOTS} 镜的非空数组")

    width, height = resolve_canvas_dimensions(plan.get("ratio"))
    raw_fps = plan.get("fps", 24)
    if isinstance(raw_fps, bool) or not isinstance(raw_fps, int) or not 12 <= raw_fps <= 30:
        raise ApiError(400, "INVALID_EXPORT_PLAN", "fps 必须为 12–30 之间的整数")
    fps = raw_fps
    pad_sec = _finite_number(plan.get("padSec", 0.4), field="padSec", lo=0.0, hi=3.0)
    track_gap = _finite_number(plan.get("trackGapSec", 0.0), field="trackGapSec", lo=0.0, hi=2.0)
    default_silent_sec = _finite_number(
        plan.get("defaultSilentSec", 3.0), field="defaultSilentSec", lo=0.5, hi=30.0
    )
    include_subtitles = plan.get("includeSubtitles", True) is not False
    subtitle_style = plan.get("subtitleStyle") if isinstance(plan.get("subtitleStyle"), dict) else {}

    ffmpeg = await runtime._ffmpeg_path()
    target = runtime._export_path(execution.package_run_id, ANIMATIC_FILENAME)
    target.parent.mkdir(parents=True, exist_ok=True)
    work_dir = target.parent / f".animatic-{uuid4().hex[:8]}"
    work_dir.mkdir(parents=True, exist_ok=False)
    temp = target.with_name(target.name + ".part")

    async with execution_cancel(execution) as cancel:
        attempt = _AttemptUploads(runtime, execution, cancel)
        try:
            image_paths: list[Path] = []
            shot_wavs: list[Path] = []
            shot_durations: list[float] = []
            shot_summaries: list[dict[str, Any]] = []
            cues: list[SubtitleCue] = []
            timeline_cursor = 0.0

            for idx, shot in enumerate(raw_shots):
                if not isinstance(shot, dict):
                    raise ApiError(400, "INVALID_EXPORT_PLAN", f"shots[{idx}] 必须为对象")
                seg = str(shot.get("segment") or "").strip()
                if not seg:
                    raise ApiError(400, "INVALID_EXPORT_PLAN", f"shots[{idx}] 缺少 segment")
                image_src = shot.get("image")
                if not image_src or not isinstance(image_src, (str, dict)):
                    raise ApiError(400, "INVALID_EXPORT_PLAN", f"镜头 {seg} 缺少分镜单图")
                image_path = await runtime._materialize_story_media(
                    image_src, "image", execution, work_dir, f"shot-{idx}-img"
                )
                image_paths.append(image_path)

                raw_audios = shot.get("audios")
                if raw_audios is None:
                    raw_audios = [] if shot.get("audio") is None else [shot["audio"]]
                if not isinstance(raw_audios, list) or len(raw_audios) > _MAX_AUDIOS_PER_SHOT:
                    raise ApiError(400, "INVALID_EXPORT_PLAN", f"镜头 {seg} audios 必须为最多 {_MAX_AUDIOS_PER_SHOT} 条的数组")

                audio_paths: list[Path] = []
                audio_durs: list[float] = []
                for j, audio_src in enumerate(raw_audios):
                    audio_path = await runtime._materialize_story_media(
                        audio_src, "audio", execution, work_dir, f"shot-{idx}-a-{j}"
                    )
                    dur, count, _ = await _probe(runtime, audio_path, cancel)
                    if count < 1:
                        raise ApiError(400, "INVALID_EXPORT_SOURCE", f"镜头 {seg} 第 {j + 1} 条音频不包含有效音轨")
                    audio_paths.append(audio_path)
                    audio_durs.append(dur)

                shot_gap = (
                    _finite_number(shot["trackGapSec"], field=f"shots[{idx}].trackGapSec", lo=0.0, hi=2.0)
                    if shot.get("trackGapSec") is not None
                    else track_gap
                )
                shot_pad = (
                    _finite_number(shot["padSec"], field=f"shots[{idx}].padSec", lo=0.0, hi=3.0)
                    if shot.get("padSec") is not None
                    else pad_sec
                )
                audio_span = sum(audio_durs) + shot_gap * max(0, len(audio_durs) - 1)

                if shot.get("durationSec") is not None:
                    shot_dur = _finite_number(
                        shot["durationSec"], field=f"shots[{idx}].durationSec", lo=0.5, hi=60.0
                    )
                    if audio_span > 0 and shot_dur + 0.002 < audio_span:
                        raise ApiError(
                            400,
                            "ANIMATIC_AUDIO_TOO_LONG",
                            f"镜头 {seg} 配音时长 {audio_span:.3f}s 超过指定时长 {shot_dur:.3f}s，禁止截断",
                        )
                elif audio_span > 0:
                    shot_dur = round(max(1.5, audio_span + shot_pad), 6)
                else:
                    shot_dur = default_silent_sec

                wav_path = work_dir / f"shot-{idx}.wav"
                starts = await _render_shot_audio(
                    ffmpeg=ffmpeg,
                    audio_paths=audio_paths,
                    audio_durs=audio_durs,
                    shot_gap=shot_gap,
                    shot_dur=shot_dur,
                    output_wav=wav_path,
                    work_dir=work_dir,
                    cancel=cancel,
                )
                shot_wavs.append(wav_path)

                subtitle_texts = _extract_subtitle_texts(shot.get("subtitles"))
                shot_cues: list[SubtitleCue] = []
                if subtitle_texts:
                    if len(subtitle_texts) == len(audio_durs) and audio_durs:
                        for text, line_start, line_dur in zip(subtitle_texts, starts, audio_durs):
                            c_start = round(timeline_cursor + line_start, 3)
                            c_end = round(min(timeline_cursor + shot_dur, timeline_cursor + line_start + line_dur), 3)
                            if c_end > c_start:
                                shot_cues.append(SubtitleCue(start=c_start, end=c_end, text=text))
                    else:
                        span = audio_span if audio_span > 0 else shot_dur
                        for rel in distribute_cue_timings(subtitle_texts, span):
                            c_start = round(timeline_cursor + rel.start, 3)
                            c_end = round(min(timeline_cursor + shot_dur, timeline_cursor + rel.end), 3)
                            if c_end > c_start:
                                shot_cues.append(SubtitleCue(start=c_start, end=c_end, text=rel.text))
                    cues.extend(shot_cues)

                shot_summaries.append({
                    "segment": seg,
                    "startSec": round(timeline_cursor, 3),
                    "endSec": round(timeline_cursor + shot_dur, 3),
                    "durationSec": round(shot_dur, 3),
                    "audioDurationSec": round(audio_span, 3),
                    "audioCount": len(audio_paths),
                    "subtitleCount": len(shot_cues),
                })
                shot_durations.append(shot_dur)
                timeline_cursor += shot_dur

            n_shots = len(image_paths)
            args = [ffmpeg, "-nostdin", "-v", "error", "-y"]
            for img_path, dur in zip(image_paths, shot_durations):
                args += ["-loop", "1", "-t", f"{dur:.6f}", "-i", str(img_path)]
            for wav_path in shot_wavs:
                args += ["-i", str(wav_path)]

            filter_lines: list[str] = []
            for idx, dur in enumerate(shot_durations):
                filter_lines.append(
                    f"[{idx}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,"
                    f"setsar=1,fps={fps},trim=duration={dur:.6f},setpts=PTS-STARTPTS[v{idx}]"
                )
            for idx in range(n_shots):
                filter_lines.append(f"[{n_shots + idx}:a]asetpts=PTS-STARTPTS[a{idx}]")

            v_labels = "".join(f"[v{idx}]" for idx in range(n_shots))
            a_labels = "".join(f"[a{idx}]" for idx in range(n_shots))
            filter_lines.append(f"{v_labels}concat=n={n_shots}:v=1:a=0[vraw]")
            filter_lines.append(f"{a_labels}concat=n={n_shots}:v=0:a=1[aout]")

            video_map = "[vraw]"
            if include_subtitles and cues:
                effective_sub_cfg = {"position": "bottom", "size": "medium", "margin_v_ratio": 0.14, **subtitle_style}
                ass_text = build_story_ass(cues, width=width, height=height, subtitle_cfg=effective_sub_cfg)
                if ass_text:
                    (work_dir / "animatic_subtitles.ass").write_text(ass_text, encoding="utf-8")
                    filter_lines.append("[vraw]ass=animatic_subtitles.ass[vout]")
                    video_map = "[vout]"

            filter_script = work_dir / "animatic_filter.ffscript"
            filter_script.write_text(";\n".join(filter_lines), encoding="utf-8")

            cmd = [
                *args,
                "-filter_complex_script", "animatic_filter.ffscript",
                "-map", video_map,
                "-map", "[aout]",
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "22",
                "-pix_fmt", "yuv420p",
                "-c:a", "aac",
                "-b:a", "192k",
                "-movflags", "+faststart",
                "-f", "mp4",
                str(temp),
            ]
            code, _stdout, stderr = await run_process(
                cmd, cwd=work_dir, timeout_seconds=_ANIMATIC_TIMEOUT_SECONDS, cancel_event=cancel
            )
            if code != 0 or not temp.is_file() or temp.stat().st_size <= 0:
                detail = stderr.decode("utf-8", "replace")[-400:]
                raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", f"ffmpeg 合成静态预演失败：{detail or code}")
            with temp.open("rb") as handle:
                head = handle.read(12)
            if b"ftyp" not in head:
                raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", "ffmpeg 输出不是有效的 MP4")

            final_duration, audio_count, _video = await _probe(runtime, temp, cancel)
            if audio_count < 1:
                raise ApiError(502, "PACKAGE_COMPOSITION_FAILED", "静态预演输出缺少音轨")

            qc = await runtime._run_video_qc(temp, work_dir, skip_freeze_detect=True)
            ref = await attempt.upload_path(temp, str(plan.get("title") or "静态预演"), "video")
            check_execution_cancel(execution, cancel)
            os.replace(temp, target)

            url = (
                f"/api/v1/self/packages/{execution.package_id}/runs/{execution.package_run_id}"
                f"/export?file={ANIMATIC_FILENAME}"
            )
            return {
                "url": url,
                "file": (ref.get("previewUrl") if isinstance(ref, dict) else None) or url,
                "ref": ref,
                "durationSec": round(final_duration, 3),
                "width": width,
                "height": height,
                "fps": fps,
                "shotCount": len(shot_summaries),
                "subtitleCount": len(cues),
                "includeSubtitles": include_subtitles,
                "shots": shot_summaries,
                "cues": [{"start": c.start, "end": c.end, "text": c.text} for c in cues],
                "qc": qc,
            }
        except BaseException:
            await attempt.rollback()
            raise
        finally:
            temp.unlink(missing_ok=True)
            shutil.rmtree(work_dir, ignore_errors=True)
