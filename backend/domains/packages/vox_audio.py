"""Pure Python + NumPy + FFmpeg audio utilities for native Vox story videos.

Provides:
- Unhurried narration pacing / silence tightening with exact frame timings (line2RelFrame).
- 12-piece procedural 48 kHz physical & story Foley SFX pack (zero external downloads).
- Master audio mixing with optional bgmDrops, sidechaincompress ducking, loudnorm (-16 LUFS),
  and ebur128 / blackdetect QA measurements.
"""
from __future__ import annotations

import math
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any
import wave

import numpy as np

from backend.engine.providers.video_postproc import run_process

SAMPLE_RATE = 48000


def _read_wav_mono(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if sw == 2:
        data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sw == 4:
        data = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sw}")
    if nch > 1:
        data = data.reshape(-1, nch).mean(axis=1)
    return data, sr


def _write_wav_mono(path: Path, data: np.ndarray, sr: int = SAMPLE_RATE) -> None:
    clean = np.nan_to_num(data, nan=0.0, posinf=1.0, neginf=-1.0)
    pcm = np.clip(clean * 32767.0, -32768, 32767).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _apply_cosine_fade(seg: np.ndarray, fade_samples: int) -> np.ndarray:
    out = seg.copy()
    k = min(fade_samples, len(out) // 4)
    if k > 0:
        ramp = 0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, k, dtype=np.float32))
        out[:k] *= ramp
        out[-k:] *= ramp[::-1]
    return out


def _detect_silences(ffmpeg: str, path: Path, silence_db: float, min_silence: float) -> list[tuple[float, float]]:
    cmd = [
        ffmpeg, "-nostdin", "-hide_banner", "-nostats", "-i", str(path),
        "-af", f"silencedetect=noise={silence_db}dB:d={min_silence}",
        "-f", "null", "-",
    ]
    res = subprocess.run(cmd, text=True, capture_output=True, encoding="utf-8", errors="replace", check=False)
    text = (res.stdout or "") + "\n" + (res.stderr or "")
    starts = [float(x) for x in re.findall(r"silence_start:\s*([-\d.]+)", text)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([-\d.]+)", text)]
    return [(max(0.0, s), ends[i]) for i, s in enumerate(starts) if i < len(ends)]


def _ensure_mono_wav(ffmpeg: str, in_audio: Path, tmp_dir: Path) -> Path:
    if in_audio.suffix.lower() == ".wav":
        try:
            with wave.open(str(in_audio), "rb") as wf:
                if wf.getnchannels() == 1 and wf.getsampwidth() in (2, 4):
                    return in_audio
        except (wave.Error, OSError):
            pass
    converted = tmp_dir / "narr_mono.wav"
    res = subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(in_audio), "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", str(converted)],
        text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
    )
    if res.returncode != 0 or not converted.is_file():
        raise RuntimeError(f"FFmpeg 音频转码失败：{(res.stderr or '')[-300:]}")
    return converted


def prepare_vox_narration(
    ffmpeg: str,
    in_audio: Path,
    out_wav: Path,
    *,
    fps: int = 25,
    tempo: float = 1.0,
    max_gap: float = 0.48,
    comma_gap: float = 0.30,
    dramatic_sentences: set[int] | None = None,
    dramatic_gap: float = 0.65,
    head_pad: float = 0.22,
    tail_pad: float = 1.20,
    silence_db: float = -35.0,
    min_silence: float = 0.28,
    guard: float = 0.045,
) -> dict[str, Any]:
    """Tighten excessive dead air while keeping elderly-friendly unhurried pacing."""
    dramatic_set = set(dramatic_sentences or ())
    with tempfile.TemporaryDirectory(prefix="vox-narr-") as tmp:
        tmp_dir = Path(tmp)
        wav_in = _ensure_mono_wav(ffmpeg, in_audio, tmp_dir)
        audio, sr = _read_wav_mono(wav_in)
        orig_dur = len(audio) / float(max(1, sr))
        silences = _detect_silences(ffmpeg, wav_in, silence_db, min_silence)

        voiced: list[tuple[float, float, float]] = []
        cur = 0.0
        for s, e in silences:
            if s - cur > 0.08:
                voiced.append((cur, s, max(0.0, e - s)))
            cur = max(cur, e)
        if orig_dur - cur > 0.08:
            voiced.append((cur, orig_dur, 0.0))

        if not voiced:
            voiced = [(0.0, max(0.1, orig_dur), 0.0)]

        fade_n = max(16, int(0.014 * sr))
        pieces: list[np.ndarray] = []
        segments: list[dict[str, Any]] = []
        cursor_samples = 0

        if head_pad > 0:
            pad_n = int(round(head_pad * sr))
            pieces.append(np.zeros(pad_n, dtype=np.float32))
            cursor_samples += pad_n

        for idx, (s, e, orig_gap) in enumerate(voiced):
            a_i = max(0, int(round(max(0.0, s - guard) * sr)))
            b_i = min(len(audio), int(round(min(orig_dur, e + guard) * sr)))
            if b_i <= a_i:
                continue
            seg = _apply_cosine_fade(audio[a_i:b_i], fade_n)
            seg_start = cursor_samples / float(sr)
            pieces.append(seg)
            cursor_samples += len(seg)
            seg_end = cursor_samples / float(sr)

            kept_gap = 0.0
            if idx < len(voiced) - 1:
                if (idx + 2) in dramatic_set:
                    kept_gap = max(max_gap, dramatic_gap)
                elif orig_gap >= max_gap:
                    kept_gap = max_gap
                elif orig_gap >= comma_gap:
                    kept_gap = comma_gap
                else:
                    kept_gap = max(0.06, orig_gap)
                gap_n = int(round(kept_gap * sr))
                if gap_n > 0:
                    pieces.append(np.zeros(gap_n, dtype=np.float32))
                    cursor_samples += gap_n

            segments.append({
                "index": len(segments) + 1,
                "startSec": round(seg_start, 3),
                "endSec": round(seg_end, 3),
                "durSec": round(seg_end - seg_start, 3),
                "startFrame": int(round(seg_start * fps)),
                "endFrame": int(round(seg_end * fps)),
                "gapAfterSec": round(kept_gap, 3),
            })

        if tail_pad > 0:
            pad_n = int(round(tail_pad * sr))
            pieces.append(np.zeros(pad_n, dtype=np.float32))
            cursor_samples += pad_n

        merged = np.concatenate(pieces) if pieces else audio
        if abs(tempo - 1.0) > 1e-3:
            raw_tmp = tmp_dir / "raw_merged.wav"
            _write_wav_mono(raw_tmp, merged, sr)
            safe_tempo = max(0.7, min(1.3, float(tempo)))
            res = subprocess.run(
                [ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(raw_tmp), "-af", f"atempo={safe_tempo:.3f}", "-ar", str(sr), "-ac", "1", str(out_wav)],
                text=True, capture_output=True, encoding="utf-8", errors="replace", check=False,
            )
            if res.returncode != 0:
                _write_wav_mono(out_wav, merged, sr)
            else:
                scale = 1.0 / safe_tempo
                for seg in segments:
                    seg["startSec"] = round(seg["startSec"] * scale, 3)
                    seg["endSec"] = round(seg["endSec"] * scale, 3)
                    seg["durSec"] = round(seg["endSec"] - seg["startSec"], 3)
                    seg["startFrame"] = int(round(seg["startSec"] * fps))
                    seg["endFrame"] = int(round(seg["endSec"] * fps))
                merged, sr = _read_wav_mono(out_wav)
        else:
            _write_wav_mono(out_wav, merged, sr)

    dur_sec = len(merged) / float(max(1, sr))
    total_frames = max(1, int(math.ceil(dur_sec * fps)))
    return {
        "fps": fps,
        "tempo": tempo,
        "origDurationSec": round(orig_dur, 3),
        "durationSec": round(dur_sec, 3),
        "totalFrames": total_frames,
        "segmentCount": len(segments),
        "segments": segments,
    }


def _env_ad(n: int, attack: float = 0.01, decay: float = 0.18, sr: int = SAMPLE_RATE) -> np.ndarray:
    t = np.arange(n, dtype=np.float32) / float(sr)
    a = np.clip(t / max(1e-4, attack), 0.0, 1.0)
    d = np.exp(-np.maximum(0.0, t - attack) / max(1e-4, decay))
    return a * d


def _band_noise(rng: np.random.Generator, n: int, alpha: float = 0.25) -> np.ndarray:
    white = rng.normal(0.0, 1.0, n).astype(np.float32)
    out = np.empty_like(white)
    acc = 0.0
    for i in range(n):
        acc = alpha * white[i] + (1.0 - alpha) * acc
        out[i] = acc
    peak = float(np.max(np.abs(out))) or 1.0
    return out / peak


def generate_vox_sfx_pack(out_dir: Path) -> dict[str, Path]:
    """Generate 12 deterministic 48 kHz mono Foley SFX WAVs using pure NumPy."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(20261230)
    sr = SAMPLE_RATE
    paths: dict[str, Path] = {}

    def save(name: str, data: np.ndarray, gain: float = 0.85) -> None:
        clean = np.nan_to_num(data, nan=0.0, posinf=1.0, neginf=-1.0)
        peak = float(np.max(np.abs(clean))) or 1.0
        norm = (clean / peak) * gain
        p = out_dir / f"{name}.wav"
        _write_wav_mono(p, norm, sr)
        paths[name] = p

    # 1. paper_slide
    n = int(0.32 * sr)
    t = np.linspace(0.0, 1.0, n, dtype=np.float32)
    env = np.clip(np.sin(np.pi * t), 0.0, 1.0) ** 1.15
    save("paper_slide", _band_noise(rng, n, 0.22) * env, 0.68)

    # 2. stamp_thud
    n = int(0.28 * sr)
    tt = np.arange(n, dtype=np.float32) / sr
    freq = 128.0 * np.exp(-tt * 9.5) + 46.0
    phase = 2.0 * np.pi * np.cumsum(freq) / sr
    body = np.sin(phase) * np.exp(-tt * 14.0)
    snap = _band_noise(rng, n, 0.45) * np.exp(-tt * 42.0) * 0.42
    save("stamp_thud", body + snap, 0.92)

    # 3. marker_swipe
    n = int(0.26 * sr)
    t = np.linspace(0.0, 1.0, n, dtype=np.float32)
    env = np.clip(np.sin(np.pi * t), 0.0, 1.0) ** 0.85
    save("marker_swipe", _band_noise(rng, n, 0.55) * env, 0.62)

    # 4. shutter_click
    n = int(0.14 * sr)
    tt = np.arange(n, dtype=np.float32) / sr
    click1 = _band_noise(rng, n, 0.72) * np.exp(-tt * 95.0)
    c2_shift = np.roll(click1, int(0.032 * sr))
    c2_shift[: int(0.032 * sr)] = 0.0
    save("shutter_click", click1 + 0.6 * c2_shift, 0.82)

    # 5. tear_wipe
    n = int(0.38 * sr)
    t = np.linspace(0.0, 1.0, n, dtype=np.float32)
    mod = 0.55 + 0.45 * np.sin(2.0 * np.pi * 24.0 * t)
    env = np.clip(np.sin(np.pi * t), 0.0, 1.0) ** 1.1
    save("tear_wipe", _band_noise(rng, n, 0.38) * mod * env, 0.75)

    # 6. pop_tick
    n = int(0.12 * sr)
    tt = np.arange(n, dtype=np.float32) / sr
    f = 420.0 + 360.0 * np.exp(-tt * 38.0)
    save("pop_tick", np.sin(2.0 * np.pi * np.cumsum(f) / sr) * _env_ad(n, 0.004, 0.035, sr), 0.78)

    # 7. whoosh_whip (clipped sine to prevent NaN at float boundary)
    n = int(0.24 * sr)
    t = np.linspace(0.0, 1.0, n, dtype=np.float32)
    env = np.clip(np.sin(np.pi * t), 0.0, 1.0) ** 1.4
    noise = _band_noise(rng, n, 0.28)
    sweep = np.sin(2.0 * np.pi * np.cumsum(180.0 + 520.0 * env) / sr) * 0.25
    save("whoosh_whip", (noise + sweep) * env, 0.74)

    # 8. counter_tick
    n = int(0.08 * sr)
    tt = np.arange(n, dtype=np.float32) / sr
    save("counter_tick", np.sin(2.0 * np.pi * 1120.0 * tt) * np.exp(-tt * 68.0), 0.65)

    # 9. metal_clang
    n = int(0.45 * sr)
    tt = np.arange(n, dtype=np.float32) / sr
    clang = (
        0.55 * np.sin(2.0 * np.pi * 620.0 * tt)
        + 0.35 * np.sin(2.0 * np.pi * 1247.0 * tt)
        + 0.22 * np.sin(2.0 * np.pi * 1931.0 * tt)
    ) * np.exp(-tt * 9.5)
    save("metal_clang", clang, 0.85)

    # 10. beep_key
    n = int(0.10 * sr)
    tt = np.arange(n, dtype=np.float32) / sr
    save("beep_key", np.sin(2.0 * np.pi * 1480.0 * tt) * _env_ad(n, 0.004, 0.038, sr), 0.72)

    # 11. phone_dial
    n = int(0.36 * sr)
    out = np.zeros(n, dtype=np.float32)
    tones = [(697.0, 1209.0), (770.0, 1336.0), (852.0, 1477.0)]
    seg_n = int(0.09 * sr)
    for idx, (f1, f2) in enumerate(tones):
        st = idx * int(0.115 * sr)
        tt = np.arange(seg_n, dtype=np.float32) / sr
        tone = 0.5 * (np.sin(2.0 * np.pi * f1 * tt) + np.sin(2.0 * np.pi * f2 * tt))
        out[st : st + seg_n] = tone * _env_ad(seg_n, 0.006, 0.055, sr)
    save("phone_dial", out, 0.70)

    # 12. camera_burst
    n = int(0.32 * sr)
    out = np.zeros(n, dtype=np.float32)
    for offset_s in (0.0, 0.11, 0.21):
        st = int(offset_s * sr)
        ln = min(int(0.08 * sr), n - st)
        tt = np.arange(ln, dtype=np.float32) / sr
        out[st : st + ln] += _band_noise(rng, ln, 0.74) * np.exp(-tt * 72.0)
    save("camera_burst", out, 0.78)

    return paths


def parse_ebur128_stats(stderr_text: str) -> tuple[float | None, float | None]:
    lufs = None
    tp = None
    m_i = re.findall(r"\bI:\s*([-\d.]+)\s*LUFS", stderr_text)
    if m_i:
        try:
            lufs = float(m_i[-1])
        except ValueError:
            pass
    m_tp = re.findall(r"\bPeak:\s*([-\d.]+)\s*dBFS", stderr_text)
    if not m_tp:
        m_tp = re.findall(r"\bTP:\s*([-\d.]+)\s*dB", stderr_text)
    if m_tp:
        try:
            tp = float(m_tp[-1])
        except ValueError:
            pass
    return lufs, tp


async def mix_vox_master_audio(
    ffmpeg: str,
    video_in: Path,
    narration_wav: Path,
    bgm_audio: Path | None,
    out_mp4: Path,
    *,
    duration_sec: float,
    bgm_volume: float = 0.32,
    bgm_sidechain: bool = True,
    bgm_drops: list[dict[str, Any]] | None = None,
    timeout_seconds: int = 600,
) -> dict[str, Any]:
    """Mix rendered Remotion video (keeping SFX track if present) with sidechain-ducked BGM and loudnorm."""
    safe_dur = max(0.5, float(duration_sec))
    fade_out_st = max(0.0, safe_dur - 1.5)
    vol = max(0.02, min(0.85, float(bgm_volume)))

    cmd = [ffmpeg, "-nostdin", "-y", "-i", str(video_in)]
    filters: list[str] = []

    if bgm_audio is not None and bgm_audio.is_file():
        cmd.extend(["-i", str(narration_wav), "-stream_loop", "-1", "-i", str(bgm_audio)])
        drop_terms: list[str] = []
        for drop in bgm_drops or []:
            if not isinstance(drop, dict):
                continue
            try:
                at_s = float(drop.get("atSec", -1))
                d_s = max(0.12, min(1.5, float(drop.get("durSec", 0.36))))
            except (TypeError, ValueError):
                continue
            if 0.0 <= at_s < safe_dur:
                t_end = at_s + d_s
                drop_terms.append(f"volume=0.04:enable='between(t,{at_s:.3f},{t_end:.3f})'")
        drop_chain = ("," + ",".join(drop_terms)) if drop_terms else ""
        filters.append(
            f"[0:a]aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo[va]"
        )
        filters.append(
            f"[1:a]aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"apad,atrim=0:{safe_dur:.3f},asetpts=PTS-STARTPTS[narr_sc]"
        )
        filters.append(
            f"[2:a]aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=0:{safe_dur:.3f},asetpts=PTS-STARTPTS,"
            f"volume={vol:.3f}{drop_chain},"
            f"afade=t=in:st=0:d=0.5,afade=t=out:st={fade_out_st:.3f}:d=1.5[bgm_raw]"
        )
        if bgm_sidechain:
            filters.append(
                "[bgm_raw][narr_sc]sidechaincompress=threshold=0.025:ratio=7.5:attack=15:release=420:makeup=1[bgm_duck]"
            )
            bgm_label = "[bgm_duck]"
        else:
            bgm_label = "[bgm_raw]"
        filters.append(
            f"[va]{bgm_label}amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
            f"loudnorm=I=-16:TP=-1.5:LRA=7[aout]"
        )
    else:
        filters.append(
            f"[0:a]aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"loudnorm=I=-16:TP=-1.5:LRA=7[aout]"
        )

    cmd.extend([
        "-filter_complex", ";".join(filters),
        "-map", "0:v:0",
        "-map", "[aout]",
        "-c:v", "copy",
        "-c:a", "aac",
        "-b:a", "192k",
        "-ar", str(SAMPLE_RATE),
        "-movflags", "+faststart",
        "-shortest",
        # The caller streams into ``<target>.mp4.part`` so a half-written export is
        # never published; ffmpeg cannot infer the container from that suffix, so the
        # muxer must be named explicitly or every vox export fails at this step.
        "-f", "mp4",
        str(out_mp4),
    ])

    code, _stdout, stderr = await run_process(cmd, cwd=out_mp4.parent, timeout_seconds=timeout_seconds)
    if code != 0 or not out_mp4.is_file() or out_mp4.stat().st_size <= 0:
        detail = stderr.decode("utf-8", "replace")[-400:]
        raise RuntimeError(f"Vox 音频混音失败：{detail or code}")

    # Measure integrated loudness & black frames
    _qc_code, _qc_out, qc_err = await run_process(
        [
            ffmpeg, "-nostdin", "-hide_banner", "-v", "info",
            "-i", str(out_mp4),
            "-vf", "blackdetect=d=0.25:pix_th=0.10",
            "-af", "ebur128=peak=true",
            "-f", "null", "-",
        ],
        cwd=out_mp4.parent,
        timeout_seconds=180,
    )
    qc_text = qc_err.decode("utf-8", "replace")
    lufs, tp = parse_ebur128_stats(qc_text)
    black_hits = len(re.findall(r"black_start:", qc_text))
    return {
        "integratedLufs": round(lufs, 1) if lufs is not None else None,
        "truePeakDbfs": round(tp, 1) if tp is not None else None,
        "blackFrameCount": black_hits,
    }
