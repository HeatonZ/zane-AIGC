"""Local audio.cpp TTS provider."""
from __future__ import annotations
from hashlib import sha256
import subprocess
from uuid import uuid4

import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any

from backend.core.errors import ApiError
from backend.engine.archived_media import media_items, resolve_or_fetch_media_file
from backend.engine.archived_media import resolve_media_files
from backend.engine.contracts import GpuMode, ProviderContext, ProviderOutcome
from backend.engine.gpu_vram import (
    GpuVramRequirement,
    estimate_model_vram_mb,
    format_process_stderr_detail,
)

from .common import _MUSIC_BACKENDS, _media_value, _provider_failure, _safe_provider_message
from .music import MusicProvider
from .video_postproc import run_process


class AudioCppTtsProvider:
    """Route voice cloning, design, and built-in synthesis through audio.cpp."""

    _SUPPORTED_CONFIG_FAMILIES = frozenset({"auto", "voxcpm2", "ming3_tts", "qwen3_tts"})
    # qwen3_tts is a design-only runtime family: voice_design is synthesised by
    # Qwen3-TTS, while voice_clone / custom_voice keep the voxcpm2/ming3 path.
    _RUNTIME_FAMILIES = frozenset({"voxcpm2", "ming3_tts", "qwen3_tts"})
    _QWEN3_TTS_FAMILY = "qwen3_tts"
    # VoxCPM2's design path has no sampling controls (seed only), so its anchor
    # wav is unreproducible and its 7.5 kHz spike is amplified by the following
    # clone; Qwen3-TTS designs the voice instead.
    # audio.cpp's Qwen3-TTS factory samples at temperature 0.9 / top_k 50 with a
    # random seed, so an omitted seed is both unreproducible and 5 dB noisier in
    # 6-8 kHz (-16.4 dBFS vs -21.2 dBFS with this seed). Always pass it.
    _QWEN3_DESIGN_SEED = 12345
    # Qwen3-TTS emits 24 kHz; voxcpm2 emits 48 kHz.
    _QWEN3_OUTPUT_SAMPLE_RATE = 24000
    _MING3_IP_VOICE_IDS = frozenset({"US_Emma", "US_James", "UK_George", "UK_Charlotte"})
    _MING3_MAX_VOICE_CLONE_REF_SECONDS = 20.0
    _MING3_MAX_VOICE_CLONE_REF_TEXT_CHARS = 120
    _MING3_DEFAULT_TEXT_CHUNK_SIZE = 80
    # VoxCPM2 runs at 6.25 tokens/s with a hard 8192-token cap (about 21m51s),
    # so long narration is segmented here instead of leaking that ceiling upward.
    _VOXCPM2_MAX_TEXT_CHARS = 20000
    _VOXCPM2_SEGMENT_MAX_CHARS = 160
    _VOXCPM2_SEQUENCE_BATCH_LIMIT = 12
    _VOXCPM2_PAUSE_AFTER_SENTENCE_SEC = 0.32
    _VOXCPM2_PAUSE_AFTER_CLAUSE_SEC = 0.16
    _VOXCPM2_PAUSE_AFTER_OTHER_SEC = 0.22
    # audio.cpp reserves voxcpm2.audiovae_encoder_sample_capacity = 240000
    # samples for the reference (≈15 s at 16 kHz), so a full 160-char design
    # anchor can overflow it; only a trimmed excerpt is used as voice_ref.
    _VOXCPM2_DESIGN_ANCHOR_REF_SECONDS = 10.0
    # The same capacity ceiling applies to a user-supplied clone reference;
    # 12 s keeps a safe margin under the ≈15 s hard limit.
    _VOXCPM2_CLONE_REF_MAX_SECONDS = 12.0
    # voxcpm2 leaves a variable amount of model silence on each segment edge
    # (measured 0–0.29 s), so raw concatenation made the real gap between two
    # segments drift between 0.32 s and 0.87 s. Every segment is trimmed to its
    # first/last sample above max(0.008 full scale, 2% of that segment's peak),
    # keeping a 20 ms guard so plosive onsets are not clipped; the configured
    # pause is then the only silence between segments and a measured 0.32 s
    # pause yields ≈0.36 s (20 ms × 2 + 0.32 s) end to end.
    _VOXCPM2_TRIM_FLOOR_RATIO = 0.008
    _VOXCPM2_TRIM_PEAK_RATIO = 0.02
    _VOXCPM2_TRIM_MARGIN_SEC = 0.02
    _VOXCPM2_CONCAT_EDGE_PAD_SEC = 0.06
    _VOXCPM2_SEGMENT_FADE_SEC = 0.008
    # Reference audio conditioning (pure linear DSP: no destructive denoising or
    # heavy compression so VoxCPM2 keeps natural breath and warmth).
    _REF_HPF_CUTOFF_HZ = 75.0
    _REF_TARGET_ACTIVE_RMS_DBFS = -20.0
    _REF_PEAK_CEILING_DBFS = -2.0
    _REF_MAX_GAIN_DB = 18.0
    _REF_TRIM_GUARD_SEC = 0.05
    _REF_FADE_SEC = 0.012
    _REF_PAUSE_SEARCH_MIN_RATIO = 0.55
    # VoxCPM2 encodes references at 16 kHz (Nyquist 8 kHz) and reconstructs 48 kHz
    # audio; mild >5 kHz breath/hiss gets amplified 10-25x unless band-limited.
    _VOXCPM2_REF_LPF_HZ = 6200.0
    _VOXCPM2_REF_LPF_HALF_BAND_HZ = 1000.0
    _VOXCPM2_OUTPUT_HEADROOM_DBFS = -1.5
    _VOXCPM2_SEGMENT_BOUNDARY_CHARS = frozenset("。！？!?；;…\n")
    _VOXCPM2_SOFT_BREAK_CHARS = frozenset("，,、：:")
    _VOXCPM2_SENTENCE_END_CHARS = frozenset("。！？!?…")
    _VOXCPM2_CLAUSE_END_CHARS = frozenset("，,、；;：:")

    capability_id = "core.audiocpp_tts"
    gpu_mode: GpuMode = "exclusive"
    external_receipt_required = False

    def __init__(self, *, settings_repo: Any | None = None, artifacts_root: Path | None = None) -> None:
        self._settings = settings_repo
        self._artifacts_root = artifacts_root

    async def validate_config(self, config: dict[str, Any]) -> None:
        family = config.get("family")
        if not isinstance(family, str) or family not in self._SUPPORTED_CONFIG_FAMILIES:
            raise ApiError(400, "AUDIOCPP_TTS_INVALID_CONFIG", "family 必须为 auto、voxcpm2、ming3_tts 或 qwen3_tts")
        language = config.get("language", "zh")
        if not isinstance(language, str) or not language.strip():
            raise ApiError(400, "AUDIOCPP_TTS_INVALID_CONFIG", "language 必须为非空字符串")

    async def _settings_snapshot(self) -> dict[str, Any]:
        if self._settings is None:
            raise ApiError(503, "AUDIOCPP_TTS_NOT_CONFIGURED", "audio.cpp TTS 设置仓库未装配")
        row = await self._settings.get("audiocpp-tts")
        if row is None or not isinstance(row.value, dict):
            raise ApiError(409, "AUDIOCPP_TTS_NOT_CONFIGURED", "audio.cpp TTS 尚未配置")
        raw = row.value
        # Persisted rows are untrusted host data too: malformed values must never reach spawn.
        enabled = raw.get("enabled")
        if not isinstance(enabled, bool):
            raise ApiError(409, "AUDIOCPP_TTS_INVALID_CONFIG", "audio.cpp TTS 设置格式无效")
        if not enabled:
            raise ApiError(409, "AUDIOCPP_TTS_DISABLED", "audio.cpp TTS 未启用")
        value = {"enabled": True}
        for key in (
            "executablePath", "ming3TtsModelPath", "voxcpm2ModelPath",
            "qwen3TtsModelPath", "defaultFamily", "backend",
        ):
            text = raw.get(key, "")
            if not isinstance(text, str):
                raise ApiError(409, "AUDIOCPP_TTS_INVALID_CONFIG", "audio.cpp TTS 设置格式无效")
            value[key] = text
        value["backend"] = value["backend"].strip().lower()
        value["defaultFamily"] = value["defaultFamily"].strip().lower()
        if value["defaultFamily"] not in ("", *self._RUNTIME_FAMILIES):
            raise ApiError(409, "AUDIOCPP_TTS_INVALID_CONFIG", "audio.cpp TTS 设置格式无效")
        device = raw.get("device", 0)
        if isinstance(device, bool) or not isinstance(device, int) or not 0 <= device <= 15:
            raise ApiError(409, "AUDIOCPP_TTS_INVALID_CONFIG", "audio.cpp TTS 设置格式无效")
        timeout = raw.get("timeoutSeconds", 900)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 10 <= timeout <= 21600:
            raise ApiError(409, "AUDIOCPP_TTS_INVALID_CONFIG", "audio.cpp TTS 设置格式无效")
        value["device"] = device
        value["timeoutSeconds"] = timeout
        return value

    async def gpu_vram_requirement(
        self, config: dict[str, Any], inputs: dict[str, Any]
    ) -> GpuVramRequirement | None:
        del inputs
        try:
            settings = await self._settings_snapshot()
        except ApiError:
            return None
        backend = settings["backend"].strip().lower()
        if backend == "cpu":
            return GpuVramRequirement(
                device=None,
                required_mb=0,
                allow_skip_yield=True,
                retry_on_oom=False,
                cpu_only=True,
                label="audiocpp_tts:cpu",
            )
        if backend not in {"cuda", "best"}:
            return GpuVramRequirement(
                device=None,
                required_mb=None,
                allow_skip_yield=False,
                retry_on_oom=False,
                label=f"audiocpp_tts:{backend}",
            )
        requested_family = str(config.get("family") or "auto")
        family = self._resolve_family(requested_family, settings)
        model_raw = self._family_model_path(family, settings)
        required_mb = estimate_model_vram_mb(
            model_raw, multiplier=1.4, overhead_mb=640, min_mb=1280
        )
        return GpuVramRequirement(
            device=settings["device"],
            required_mb=required_mb,
            allow_skip_yield=required_mb is not None,
            retry_on_oom=required_mb is not None,
            label=f"audiocpp_tts:{family}",
        )

    @classmethod
    def _resolve_family(cls, requested: str, settings: dict[str, Any]) -> str:
        if requested in cls._RUNTIME_FAMILIES:
            return requested
        default_family = settings.get("defaultFamily", "")
        if default_family in cls._RUNTIME_FAMILIES:
            return default_family
        if settings.get("voxcpm2ModelPath", "").strip():
            return "voxcpm2"
        return "ming3_tts"

    @classmethod
    def _resolve_family_for_mode(cls, requested: str, mode: str, settings: dict[str, Any]) -> str:
        """Resolve the family for one request, letting voice_design use Qwen3-TTS.

        An explicit family always wins. Otherwise only voice_design moves to
        qwen3_tts (and only when a Qwen3 model is configured); voice_clone and
        custom_voice keep the voxcpm2/ming3 resolution byte-for-byte. qwen3_tts
        is design-only, so it is never inherited as an automatic default.
        """
        if requested in cls._RUNTIME_FAMILIES:
            return requested
        if mode == "voice_design" and settings.get("qwen3TtsModelPath", "").strip():
            return cls._QWEN3_TTS_FAMILY
        if settings.get("defaultFamily", "") == cls._QWEN3_TTS_FAMILY:
            settings = {**settings, "defaultFamily": ""}
        return cls._resolve_family(requested, settings)

    @staticmethod
    def _family_model_path(family: str, settings: dict[str, Any]) -> str:
        """Model path for ``family``; an empty string means "not configured".

        qwen3_tts never borrows another family's GGUF: a missing path has to
        fail closed with AUDIOCPP_TTS_NOT_CONFIGURED instead of silently
        synthesising with voxcpm2.
        """
        if family == "qwen3_tts":
            return settings.get("qwen3TtsModelPath", "").strip()
        if family == "voxcpm2":
            return settings.get("voxcpm2ModelPath", "").strip()
        return settings.get("ming3TtsModelPath", "").strip()

    @staticmethod
    def _format_voxcpm2_prompt_text(prompt: str, text: str) -> str:
        clean = re.sub(r"\s+", " ", prompt).replace("(", "（").replace(")", "）").strip()
        return f"({clean}){text}" if clean else text
    @staticmethod
    def _probe_wav_duration_seconds(path: Path) -> float | None:
        import wave
        try:
            with wave.open(str(path), "rb") as audio:
                rate = audio.getframerate()
                if rate <= 0:
                    return None
                return audio.getnframes() / rate
        except (OSError, EOFError, wave.Error):
            return None

    @staticmethod
    def _is_pcm16_wav(path: Path) -> bool:
        import wave
        try:
            with wave.open(str(path), "rb") as audio:
                return (
                    audio.getcomptype() == "NONE"
                    and audio.getsampwidth() == 2
                    and audio.getframerate() > 0
                    and audio.getnframes() > 0
                    and audio.getnchannels() >= 1
                )
        except (OSError, EOFError, wave.Error):
            return False

    @staticmethod
    def _apply_cosine_fade_float(samples: Any, fade_samples: int) -> Any:
        import numpy as np
        if len(samples) < 2 or fade_samples <= 0:
            return samples
        k = min(int(fade_samples), len(samples) // 4)
        if k <= 0:
            return samples
        out = samples.copy()
        ramp = (0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, k, dtype=np.float32))).astype(np.float32)
        out[:k] *= ramp
        out[-k:] *= ramp[::-1]
        return out

    @staticmethod
    def _apply_pcm16_edge_fade(data: bytes, *, channels: int, rate: int, fade_sec: float) -> bytes:
        if fade_sec <= 0 or rate <= 0 or channels <= 0 or not data:
            return data
        import numpy as np
        arr = np.frombuffer(data, dtype="<i2")
        frames = len(arr) // channels
        k = min(int(round(fade_sec * rate)), frames // 4)
        if k <= 0:
            return data
        faded = arr.astype(np.float32).reshape(frames, channels)
        ramp = (0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, k, dtype=np.float32))).reshape(-1, 1)
        faded[:k] *= ramp
        faded[-k:] *= ramp[::-1]
        return np.clip(np.rint(faded), -32768, 32767).astype("<i2").tobytes()

    @staticmethod
    def _write_mono_pcm16_wav(path: Path, samples: Any, rate: int) -> None:
        import wave
        import numpy as np
        clean = np.nan_to_num(samples, nan=0.0, posinf=1.0, neginf=-1.0)
        pcm = np.clip(np.rint(clean * 32767.0), -32768, 32767).astype("<i2")
        with wave.open(str(path), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(rate)
            out.writeframes(pcm.tobytes())

    @classmethod
    async def _decode_reference_to_pcm16_wav(
        cls,
        src: Path,
        dst: Path,
        *,
        target_rate: int | None,
        cancel_event: asyncio.Event,
    ) -> tuple[Path, bool]:
        """Decode non-PCM16 or compressed reference audio into mono PCM16 WAV via ffmpeg if available."""
        if cls._is_pcm16_wav(src):
            return src, False
        ffmpeg = os.environ.get("FFMPEG_PATH", "").strip() or shutil.which("ffmpeg")
        if not ffmpeg:
            return src, False
        argv = [ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(src), "-ac", "1"]
        if target_rate is not None and target_rate > 0:
            argv.extend(["-ar", str(int(target_rate))])
        argv.extend(["-c:a", "pcm_s16le", str(dst)])
        try:
            returncode, _stdout, _stderr = await run_process(
                argv,
                cwd=dst.parent,
                timeout_seconds=30,
                cancel_event=cancel_event,
            )
        except ApiError as err:
            if err.code == "RUN_CANCELLED":
                raise
            return src, False
        if cancel_event.is_set():
            raise ApiError(409, "RUN_CANCELLED", "audio.cpp TTS 任务已取消")
        if returncode != 0 or not cls._is_pcm16_wav(dst):
            return src, False
        return dst, True

    @classmethod
    def _apply_voxcpm2_output_headroom(cls, path: Path) -> bool:
        """Linearly scale down PCM16 WAV outputs whose peak exceeds ``-1.5 dBFS``.

        Silent and already-safe files are left byte-for-byte untouched.
        """
        import wave
        import numpy as np

        if not cls._is_pcm16_wav(path):
            return False
        with wave.open(str(path), "rb") as audio:
            channels = audio.getnchannels()
            rate = audio.getframerate()
            frames = audio.getnframes()
            raw = audio.readframes(frames)
        arr = np.frombuffer(raw, dtype="<i2")
        if arr.size == 0:
            return False
        peak = int(np.max(np.abs(arr.astype(np.int32))))
        ceiling = int(round(32767.0 * (10.0 ** (cls._VOXCPM2_OUTPUT_HEADROOM_DBFS / 20.0))))
        if peak <= ceiling or peak <= 0:
            return False
        gain = ceiling / float(peak)
        scaled = np.clip(np.rint(arr.astype(np.float64) * gain), -32768, 32767).astype("<i2")
        tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            with wave.open(str(tmp), "wb") as out:
                out.setnchannels(channels)
                out.setsampwidth(2)
                out.setframerate(rate)
                out.writeframes(scaled.tobytes())
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
        return True

    @classmethod
    def _condition_reference_audio(
        cls,
        src: Path,
        dst: Path,
        *,
        max_seconds: float | None,
        converted_from_non_wav: bool = False,
        lpf_cutoff_hz: float | None = None,
    ) -> tuple[Path, dict[str, Any]]:
        """Condition a PCM16 WAV reference cleanly without destructive denoising.

        Steps for real speech references:
        1. Downmix to mono.
        2. Remove DC offset and apply gentle zero-phase 75 Hz high-pass (65..85 Hz cosine).
        3. Trim leading/trailing dead silence keeping a 50 ms guard.
        4. When exceeding ``max_seconds``, cut at the latest natural pause inside
           ``[0.55 * max_seconds, max_seconds]`` (falling back to the lowest-RMS point).
        5. Normalize active speech RMS toward -20 dBFS with peak ceiling -2 dBFS (±18 dB cap).
        6. Apply 12 ms cosine edge fades.

        Pure-silence or sub-threshold synthetic mono PCM16 files are passed through
        untouched (or prefix-trimmed when over ``max_seconds``) so existing test
        fixtures keep deterministic frame counts.
        """
        import math
        import wave
        import numpy as np

        if not cls._is_pcm16_wav(src):
            return src, {"applied": False}
        with wave.open(str(src), "rb") as audio:
            channels = audio.getnchannels()
            rate = audio.getframerate()
            total_frames = audio.getnframes()
            raw = audio.readframes(total_frames)
        orig_duration = total_frames / float(rate)
        arr = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        if channels > 1:
            mono = arr.reshape(-1, channels).mean(axis=1)
            downmixed_mono = True
        else:
            mono = arr
            downmixed_mono = False

        peak_raw = float(np.max(np.abs(mono))) if mono.size else 0.0
        is_silent_or_subthreshold = peak_raw <= cls._VOXCPM2_TRIM_FLOOR_RATIO

        if is_silent_or_subthreshold and not downmixed_mono and not converted_from_non_wav:
            if max_seconds is None or total_frames <= int(max_seconds * rate):
                return src, {"applied": False}
            trimmed = cls._trim_wav_reference(src, dst, max_seconds)
            final_frames = int(max_seconds * rate)
            return trimmed, {
                "applied": True,
                "trimmedForCapacity": True,
                "origDurationSec": round(orig_duration, 3),
                "finalDurationSec": round(final_frames / float(rate), 3),
                "cutAtPause": False,
                "convertedFormat": False,
                "downmixedMono": False,
            }

        x = mono.astype(np.float32, copy=True)

        # Remove DC offset and apply gentle zero-phase high-pass (65..85 Hz half-cosine transition),
        # plus optional anti-alias low-pass (e.g. 5200..7200 Hz cosine for VoxCPM2 16 kHz AudioVAE).
        if not is_silent_or_subthreshold and x.size >= 256 and rate >= 1000:
            x = x - float(np.mean(x))
            spectrum = np.fft.rfft(x)
            freqs = np.fft.rfftfreq(x.size, d=1.0 / float(rate))
            lo = cls._REF_HPF_CUTOFF_HZ - 10.0
            hi = cls._REF_HPF_CUTOFF_HZ + 10.0
            gain_curve = np.ones_like(freqs, dtype=np.float32)
            gain_curve[freqs <= lo] = 0.0
            mid = (freqs > lo) & (freqs < hi)
            if np.any(mid):
                gain_curve[mid] = (0.5 - 0.5 * np.cos(np.pi * (freqs[mid] - lo) / (hi - lo))).astype(np.float32)
            if lpf_cutoff_hz is not None and lpf_cutoff_hz > 0.0:
                lpf_lo = max(hi + 100.0, float(lpf_cutoff_hz) - cls._VOXCPM2_REF_LPF_HALF_BAND_HZ)
                lpf_hi = float(lpf_cutoff_hz) + cls._VOXCPM2_REF_LPF_HALF_BAND_HZ
                gain_curve[freqs >= lpf_hi] = 0.0
                lpf_mid = (freqs > lpf_lo) & (freqs < lpf_hi)
                if np.any(lpf_mid):
                    gain_curve[lpf_mid] *= (0.5 + 0.5 * np.cos(np.pi * (freqs[lpf_mid] - lpf_lo) / (lpf_hi - lpf_lo))).astype(np.float32)
            x = np.fft.irfft(spectrum * gain_curve, n=x.size).astype(np.float32)

        peak_after_hpf = float(np.max(np.abs(x))) if x.size else 0.0

        # Trim leading/trailing dead silence using a 20 ms window / 10 ms hop RMS envelope.
        if not is_silent_or_subthreshold and x.size > 0:
            win = max(1, int(round(0.02 * rate)))
            hop = max(1, int(round(0.01 * rate)))
            if x.size >= win:
                cs = np.concatenate(([0.0], np.cumsum(x.astype(np.float64) ** 2)))
                starts = np.arange(0, x.size - win + 1, hop)
                win_rms = np.sqrt((cs[starts + win] - cs[starts]) / float(win))
                env_thresh = max(cls._VOXCPM2_TRIM_FLOOR_RATIO, peak_after_hpf * 0.025)
                active_idx = np.flatnonzero(win_rms > env_thresh)
                if active_idx.size > 0:
                    guard = int(round(cls._REF_TRIM_GUARD_SEC * rate))
                    trim_start = max(0, int(starts[active_idx[0]]) - guard)
                    trim_end = min(x.size, int(starts[active_idx[-1]] + win) + guard)
                    if trim_end > trim_start:
                        x = x[trim_start:trim_end]

        # Pause-aware truncation when the reference still exceeds max_seconds.
        trimmed_for_capacity = False
        cut_at_pause = False
        if max_seconds is not None:
            limit_frames = int(max_seconds * rate)
            if limit_frames > 0 and x.size > limit_frames:
                trimmed_for_capacity = True
                if is_silent_or_subthreshold:
                    cut_sample = limit_frames
                else:
                    min_sample = int(round(limit_frames * cls._REF_PAUSE_SEARCH_MIN_RATIO))
                    scan_win = max(1, int(round(0.08 * rate)))
                    scan_hop = max(1, int(round(0.01 * rate)))
                    # Compute active RMS over full clip for relative pause threshold.
                    cs = np.concatenate(([0.0], np.cumsum(x.astype(np.float64) ** 2)))
                    all_starts = np.arange(0, max(1, x.size - scan_win + 1), scan_hop)
                    all_rms = np.sqrt(np.maximum(0.0, cs[np.minimum(x.size, all_starts + scan_win)] - cs[all_starts]) / float(scan_win))
                    active_mask = all_rms > max(0.005, peak_after_hpf * 0.02)
                    active_rms_full = float(np.mean(all_rms[active_mask])) if np.any(active_mask) else float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))
                    pause_thresh = max(0.015, active_rms_full * 0.12)

                    max_win_start = limit_frames - scan_win
                    if max_win_start >= min_sample:
                        cand_starts = np.arange(min_sample, max_win_start + 1, scan_hop)
                        cand_rms = np.sqrt(np.maximum(0.0, cs[cand_starts + scan_win] - cs[cand_starts]) / float(scan_win))
                        pause_hits = np.flatnonzero(cand_rms <= pause_thresh)
                        if pause_hits.size > 0:
                            chosen = int(cand_starts[pause_hits[-1]]) + scan_win // 2
                            cut_at_pause = True
                        else:
                            best_idx = int(np.argmin(cand_rms))
                            chosen = int(cand_starts[best_idx]) + scan_win // 2
                        cut_sample = max(min_sample, min(limit_frames, chosen))
                    else:
                        cut_sample = limit_frames
                x = x[:cut_sample]

        # Normalize active speech RMS toward -20 dBFS with peak ceiling -2 dBFS.
        peak_before = float(np.max(np.abs(x))) if x.size else 0.0
        peak_db_before = round(20.0 * math.log10(max(peak_before, 1e-9)), 2)
        gain_db = 0.0
        if not is_silent_or_subthreshold and peak_before > 1e-6 and x.size > 0:
            win = max(1, int(round(0.02 * rate)))
            hop = max(1, int(round(0.01 * rate)))
            if x.size >= win:
                cs = np.concatenate(([0.0], np.cumsum(x.astype(np.float64) ** 2)))
                starts = np.arange(0, x.size - win + 1, hop)
                win_rms = np.sqrt((cs[starts + win] - cs[starts]) / float(win))
                active_frames = win_rms[win_rms > max(0.005, peak_before * 0.02)]
                active_rms = float(np.mean(active_frames)) if active_frames.size > 0 else float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))
            else:
                active_rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))
            target_rms = 10.0 ** (cls._REF_TARGET_ACTIVE_RMS_DBFS / 20.0)
            peak_ceiling = 10.0 ** (cls._REF_PEAK_CEILING_DBFS / 20.0)
            desired_gain = target_rms / max(active_rms, 1e-9)
            peak_cap_gain = peak_ceiling / peak_before
            max_gain = 10.0 ** (cls._REF_MAX_GAIN_DB / 20.0)
            min_gain = 10.0 ** (-cls._REF_MAX_GAIN_DB / 20.0)
            gain = max(min_gain, min(max_gain, min(desired_gain, peak_cap_gain)))
            cand_gain_db = 20.0 * math.log10(max(gain, 1e-9))
            if abs(cand_gain_db) >= 0.5 or peak_before > peak_ceiling:
                x = x * float(gain)
                gain_db = round(cand_gain_db, 2)

        # Apply gentle 12 ms cosine edge fades to prevent start/end clicks.
        if not is_silent_or_subthreshold:
            fade_samples = int(round(cls._REF_FADE_SEC * rate))
            x = cls._apply_cosine_fade_float(x, fade_samples)

        peak_after = float(np.max(np.abs(x))) if x.size else 0.0
        peak_db_after = round(20.0 * math.log10(max(peak_after, 1e-9)), 2)

        cls._write_mono_pcm16_wav(dst, x, rate)
        meta: dict[str, Any] = {
            "applied": True,
            "origDurationSec": round(orig_duration, 3),
            "finalDurationSec": round(x.size / float(rate), 3),
            "convertedFormat": bool(converted_from_non_wav),
            "downmixedMono": downmixed_mono,
            "trimmedForCapacity": trimmed_for_capacity,
            "cutAtPause": cut_at_pause,
            "gainDb": gain_db,
            "peakDbBefore": peak_db_before,
            "peakDbAfter": peak_db_after,
            **({"lpfCutoffHz": float(lpf_cutoff_hz)} if lpf_cutoff_hz is not None and lpf_cutoff_hz > 0.0 else {}),
        }
        return dst, meta

    @staticmethod
    def _validate_wav(path: Path) -> bool:
        # A RIFF/WAVE signature alone accepts corrupt or truncated output.
        import wave
        try:
            with wave.open(str(path), "rb") as audio:
                if audio.getcomptype() != "NONE" or audio.getsampwidth() != 2 or audio.getnframes() <= 0:
                    return False
                expected = audio.getnframes() * audio.getnchannels() * audio.getsampwidth()
                actual = 0
                while chunk := audio.readframes(65536):
                    actual += len(chunk)
                return actual == expected
        except (OSError, EOFError, wave.Error):
            return False

    @staticmethod
    def _split_text_into_segments(text: str, max_chars: int = 160) -> list[str]:
        """Greedily pack narration into chunks of at most ``max_chars``.

        Cuts at sentence punctuation and newlines; an overlong sentence falls
        back to clause punctuation and finally to a hard character cut so no
        single model request can exceed its per-request text budget.
        """
        if max_chars <= 0:
            raise ValueError("max_chars 必须为正整数")
        atoms: list[str] = []
        buffer = ""
        for char in text:
            buffer += char
            if char in AudioCppTtsProvider._VOXCPM2_SEGMENT_BOUNDARY_CHARS:
                atoms.append(buffer)
                buffer = ""
        if buffer:
            atoms.append(buffer)
        segments: list[str] = []
        pending = ""
        for atom in atoms:
            if len(atom) > max_chars:
                if pending.strip():
                    segments.append(pending.strip())
                pending = ""
                segments.extend(AudioCppTtsProvider._split_overlong_atom(atom.strip(), max_chars))
            elif len(pending) + len(atom) <= max_chars:
                pending += atom
            else:
                if pending.strip():
                    segments.append(pending.strip())
                pending = atom
        if pending.strip():
            segments.append(pending.strip())
        cleaned = [segment.strip() for segment in segments]
        cleaned = [segment for segment in cleaned if segment]
        if not cleaned:
            # A non-blank input must never collapse to zero model requests.
            tail = text.strip()
            if tail:
                cleaned = AudioCppTtsProvider._split_overlong_atom(tail, max_chars)
        return cleaned

    @staticmethod
    def _split_overlong_atom(text: str, max_chars: int) -> list[str]:
        """Split one overlong sentence: clause punctuation first, then a hard cut."""
        pieces: list[str] = []
        buffer = ""
        for char in text:
            buffer += char
            if char in AudioCppTtsProvider._VOXCPM2_SOFT_BREAK_CHARS:
                pieces.append(buffer)
                buffer = ""
        if buffer:
            pieces.append(buffer)
        segments: list[str] = []
        pending = ""
        for piece in pieces:
            while len(piece) > max_chars:
                if pending.strip():
                    segments.append(pending.strip())
                pending = ""
                segments.append(piece[:max_chars])
                piece = piece[max_chars:]
            if not piece.strip():
                continue
            if len(pending) + len(piece) <= max_chars:
                pending += piece
            else:
                if pending.strip():
                    segments.append(pending.strip())
                pending = piece
        if pending.strip():
            segments.append(pending.strip())
        return [segment for segment in (item.strip() for item in segments) if segment]

    @classmethod
    def _segment_pause_seconds(cls, segment: str) -> float:
        """Silence inserted after one segment, chosen from its trailing punctuation."""
        tail = segment.rstrip()
        if tail and tail[-1] in cls._VOXCPM2_SENTENCE_END_CHARS:
            return cls._VOXCPM2_PAUSE_AFTER_SENTENCE_SEC
        if tail and tail[-1] in cls._VOXCPM2_CLAUSE_END_CHARS:
            return cls._VOXCPM2_PAUSE_AFTER_CLAUSE_SEC
        return cls._VOXCPM2_PAUSE_AFTER_OTHER_SEC

    @classmethod
    def _trim_segment_silence(
        cls, data: bytes, *, channels: int, rate: int
    ) -> tuple[int, int, bool]:
        """Return the ``(start, end)`` frame bounds of ``data`` with model silence removed.

        Both edges keep ``_VOXCPM2_TRIM_MARGIN_SEC`` of guard. A segment whose
        every sample stays at or below the threshold is reported as
        ``(0, frames, True)``: pure silence must never collapse to zero frames.
        """
        import array
        import sys
        samples = array.array("h")
        samples.frombytes(data)
        if sys.byteorder == "big":
            samples.byteswap()
        frames = len(samples) // channels
        if frames <= 0:
            return 0, 0, True
        peak = max(max(samples), -min(samples))
        threshold = max(cls._VOXCPM2_TRIM_FLOOR_RATIO * 32767.0, peak * cls._VOXCPM2_TRIM_PEAK_RATIO)
        first = next((index for index, value in enumerate(samples) if abs(value) > threshold), None)
        if first is None:
            return 0, frames, True
        last = next(index for index in range(len(samples) - 1, -1, -1) if abs(samples[index]) > threshold)
        margin = int(round(cls._VOXCPM2_TRIM_MARGIN_SEC * rate))
        start = max(0, first // channels - margin)
        end = min(frames, last // channels + 1 + margin)
        return start, end, False

    @staticmethod
    def _concat_segment_wavs(
        paths: list[Path], pauses: list[float], out_path: Path
    ) -> list[dict[str, Any]]:
        """Concatenate PCM16 segments with silence between them and return per-segment metadata.

        ``pauses`` holds one value per boundary, so it must be ``len(paths) - 1``
        long. Each segment has its model-generated edge silence trimmed first
        (see ``_trim_segment_silence``), so the configured pause is the only
        gap between segments; ``_VOXCPM2_CONCAT_EDGE_PAD_SEC`` of silence is
        added before the first and after the last segment. ``chars`` is left at
        0 for the caller to fill from the source text.
        """
        import wave
        if not paths:
            raise ApiError(502, "AUDIOCPP_TTS_INVALID_OUTPUT", "音频分段为空，无法拼接")
        if len(pauses) != len(paths) - 1:
            raise ApiError(502, "AUDIOCPP_TTS_INVALID_OUTPUT", "段间停顿数量与分段数量不匹配，无法拼接")
        channels = rate = 0
        for index, path in enumerate(paths):
            try:
                with wave.open(str(path), "rb") as audio:
                    seg_channels = audio.getnchannels()
                    seg_width = audio.getsampwidth()
                    seg_rate = audio.getframerate()
                    frames = audio.getnframes()
                    comptype = audio.getcomptype()
            except (OSError, EOFError, wave.Error) as err:
                raise ApiError(
                    502, "AUDIOCPP_TTS_INVALID_OUTPUT", f"第 {index} 段音频无法读取：{_safe_provider_message(err)}"
                ) from err
            if comptype != "NONE" or seg_width != 2:
                raise ApiError(
                    502,
                    "AUDIOCPP_TTS_INVALID_OUTPUT",
                    f"第 {index} 段音频不是未压缩 PCM16（channels={seg_channels}, sampleWidth={seg_width}），无法拼接",
                )
            if frames <= 0:
                raise ApiError(502, "AUDIOCPP_TTS_INVALID_OUTPUT", f"第 {index} 段音频为空，无法拼接")
            if index == 0:
                channels, rate = seg_channels, seg_rate
            elif (seg_channels, seg_rate) != (channels, rate):
                raise ApiError(
                    502,
                    "AUDIOCPP_TTS_INVALID_OUTPUT",
                    f"第 {index} 段音频参数（{seg_channels} 声道/{seg_rate} Hz）与第 0 段"
                    f"（{channels} 声道/{rate} Hz）不一致，无法拼接",
                )
        edge_pad = int(round(AudioCppTtsProvider._VOXCPM2_CONCAT_EDGE_PAD_SEC * rate))
        details: list[dict[str, Any]] = []
        expected_frames = edge_pad
        with wave.open(str(out_path), "wb") as output:
            output.setnchannels(channels)
            output.setsampwidth(2)
            output.setframerate(rate)
            if edge_pad > 0:
                output.writeframes(b"\x00\x00" * (edge_pad * channels))
            for index, path in enumerate(paths):
                try:
                    with wave.open(str(path), "rb") as audio:
                        frames = audio.getnframes()
                        data = audio.readframes(frames)
                except (OSError, EOFError, wave.Error) as err:
                    raise ApiError(
                        502, "AUDIOCPP_TTS_INVALID_OUTPUT", f"第 {index} 段音频无法读取：{_safe_provider_message(err)}"
                    ) from err
                if len(data) != frames * channels * 2:
                    raise ApiError(502, "AUDIOCPP_TTS_INVALID_OUTPUT", f"第 {index} 段音频数据不完整，无法拼接")
                start, end, silent = AudioCppTtsProvider._trim_segment_silence(
                    data, channels=channels, rate=rate
                )
                segment_bytes = data[start * channels * 2:end * channels * 2]
                if not silent:
                    segment_bytes = AudioCppTtsProvider._apply_pcm16_edge_fade(
                        segment_bytes,
                        channels=channels,
                        rate=rate,
                        fade_sec=AudioCppTtsProvider._VOXCPM2_SEGMENT_FADE_SEC,
                    )
                output.writeframes(segment_bytes)
                expected_frames += end - start
                details.append({
                    "index": index,
                    "chars": 0,
                    "durationSec": frames / rate,
                    "trimLeadSec": round(start / rate, 3),
                    "trimTailSec": round((frames - end) / rate, 3),
                    "silent": silent,
                    "sha256": sha256(path.read_bytes()).hexdigest(),
                })
                if index < len(pauses):
                    silence = int(round(pauses[index] * rate))
                    if silence > 0:
                        output.writeframes(b"\x00\x00" * (silence * channels))
                    expected_frames += silence
            if edge_pad > 0:
                output.writeframes(b"\x00\x00" * (edge_pad * channels))
                expected_frames += edge_pad
        with wave.open(str(out_path), "rb") as written:
            if written.getnframes() != expected_frames:
                raise ApiError(502, "AUDIOCPP_TTS_INVALID_OUTPUT", "拼接后音频帧数与各段加停顿之和不一致")
        return details

    @staticmethod
    def _trim_wav_reference(src: Path, dst: Path, max_seconds: float) -> Path:
        """Return ``src``, or a prefix copy no longer than ``max_seconds``, for use as a voice_ref."""
        import wave
        with wave.open(str(src), "rb") as audio:
            rate = audio.getframerate()
            limit = int(max_seconds * rate)
            if rate <= 0 or audio.getnframes() <= limit:
                return src
            channels = audio.getnchannels()
            width = audio.getsampwidth()
            frames = audio.readframes(limit)
        with wave.open(str(dst), "wb") as out:
            out.setnchannels(channels)
            out.setsampwidth(width)
            out.setframerate(rate)
            out.writeframes(frames)
        return dst

    async def _run_cli(
        self,
        argv: list[str],
        *,
        exe_path: Path,
        settings: dict[str, Any],
        ctx: ProviderContext,
    ) -> None:
        """Run one audio.cpp process, raising ApiError with a mapped code on failure."""
        try:
            returncode, _stdout, stderr = await run_process(
                argv,
                cwd=exe_path.parent,
                timeout_seconds=settings["timeoutSeconds"],
                cancel_event=ctx.cancel_event,
            )
        except ApiError as err:
            if err.code == "RUN_CANCELLED":
                raise ApiError(409, "RUN_CANCELLED", "audio.cpp TTS 任务已取消") from err
            if err.code == "VIDEO_POSTPROC_PROCESS_TIMEOUT":
                raise ApiError(504, "AUDIOCPP_TTS_TIMEOUT", "audio.cpp TTS 执行超时") from err
            raise
        if ctx.cancel_event.is_set():
            raise ApiError(409, "RUN_CANCELLED", "audio.cpp TTS 任务已取消")
        if returncode != 0:
            detail = format_process_stderr_detail(
                stderr.decode("utf-8", "replace"), _safe_provider_message
            )
            raise ApiError(502, "AUDIOCPP_TTS_PROCESS_FAILED", f"audio.cpp TTS 失败（exit {returncode}）：{detail}")

    async def _run_sequence_batches(
        self,
        *,
        task: str,
        requests: list[dict[str, Any]],
        exe_path: Path,
        model_path: Path,
        backend: str,
        family: str,
        settings: dict[str, Any],
        ctx: ProviderContext,
        scratch_dir: Path,
    ) -> list[Path]:
        """Run `--request-sequence` batches (model loads once per batch) and return segment wavs."""
        outputs: list[Path] = []
        limit = self._VOXCPM2_SEQUENCE_BATCH_LIMIT
        for start in range(0, len(requests), limit):
            if ctx.cancel_event.is_set():
                raise ApiError(409, "RUN_CANCELLED", "audio.cpp TTS 任务已取消")
            batch = requests[start:start + limit]
            batch_dir = scratch_dir / f"sequence_{start // limit}"
            out_dir = batch_dir / "wav"
            out_dir.mkdir(parents=True, exist_ok=True)
            request_file = batch_dir / "requests.json"
            manifest_file = batch_dir / "manifest.json"
            request_file.write_text(json.dumps(batch, ensure_ascii=False), encoding="utf-8")
            argv = [
                str(exe_path), "--task", task, "--family", family,
                "--model", str(model_path), "--backend", backend,
                "--device", str(settings["device"]),
                "--request-sequence", str(request_file),
                "--out-dir", str(out_dir),
                "--batch-manifest-out", str(manifest_file),
                "--out-format", "pcm16", "--metrics",
            ]
            await self._run_cli(argv, exe_path=exe_path, settings=settings, ctx=ctx)
            outputs.extend(self._sequence_output_paths(manifest_file, out_dir, len(batch)))
        return outputs

    @staticmethod
    def _sequence_output_paths(manifest_path: Path, out_dir: Path, expected: int) -> list[Path]:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            raise ApiError(502, "AUDIOCPP_TTS_INVALID_OUTPUT", "audio.cpp 序列模式未生成有效的 batch manifest") from err
        entries = manifest.get("requests") if isinstance(manifest, dict) else None
        if not isinstance(entries, list) or len(entries) != expected:
            raise ApiError(
                502, "AUDIOCPP_TTS_INVALID_OUTPUT",
                f"audio.cpp 序列模式 manifest 请求数量不符（期望 {expected} 段）",
            )
        paths: list[Path] = []
        for index, entry in enumerate(entries):
            request_id = entry.get("id") if isinstance(entry, dict) else None
            if not isinstance(request_id, str) or not request_id:
                raise ApiError(502, "AUDIOCPP_TTS_INVALID_OUTPUT", f"audio.cpp 序列模式 manifest 第 {index} 条无效")
            path = out_dir / f"{Path(request_id).name}.wav"
            if not path.is_file():
                raise ApiError(502, "AUDIOCPP_TTS_INVALID_OUTPUT", f"audio.cpp 序列模式缺少第 {index} 段输出")
            paths.append(path)
        return paths

    def _validate_segment_wavs(self, paths: list[Path], *, offset: int = 0) -> None:
        for index, path in enumerate(paths):
            if not path.is_file() or not self._validate_wav(path):
                raise ApiError(
                    502, "AUDIOCPP_TTS_INVALID_OUTPUT",
                    f"audio.cpp TTS 第 {index + offset} 段未生成有效完整的 PCM16 WAV 音频",
                )

    async def _render_voxcpm2_clone_segments(
        self,
        *,
        segments: list[str],
        style: str,
        reference_text: str | None,
        ref_path: Path,
        seed: int | None,
        exe_path: Path,
        model_path: Path,
        family: str,
        backend: str,
        settings: dict[str, Any],
        ctx: ProviderContext,
        scratch_dir: Path,
        temp_output: Path,
    ) -> tuple[list[dict[str, Any]], list[float]]:
        """Clone one voice across every segment: same reference audio and seed per request."""
        requests: list[dict[str, Any]] = []
        for segment in segments:
            request: dict[str, Any] = {"text": self._format_voxcpm2_prompt_text(style, segment) if style else segment,
                                       "voice_ref": str(ref_path)}
            if not style and reference_text and reference_text.strip():
                request["reference_text"] = reference_text.strip()
                request["ultimate_clone"] = True
            if seed is not None:
                request["seed"] = seed
            requests.append(request)
        paths = await self._run_sequence_batches(
            task="clon", requests=requests, exe_path=exe_path, model_path=model_path,
            backend=backend, family=family, settings=settings, ctx=ctx, scratch_dir=scratch_dir,
        )
        self._validate_segment_wavs(paths)
        pauses = [self._segment_pause_seconds(segment) for segment in segments[:-1]]
        details = self._concat_segment_wavs(paths, pauses, temp_output)
        for detail, segment in zip(details, segments):
            detail["chars"] = len(segment)
        return details, pauses

    async def _render_voxcpm2_design_segments(
        self,
        *,
        segments: list[str],
        prompt: str,
        seed: int | None,
        exe_path: Path,
        model_path: Path,
        family: str,
        backend: str,
        settings: dict[str, Any],
        ctx: ProviderContext,
        scratch_dir: Path,
        temp_output: Path,
    ) -> tuple[list[dict[str, Any]], list[float]]:
        """Design a voice once, then reuse its wav as the anchor so later segments stay in character.

        Designing every segment from the same description alone changes speaker
        between segments, so segment 0 becomes the anchor for the rest.
        """
        anchor_path = (scratch_dir / "design_anchor.wav").resolve()
        anchor_argv = [
            str(exe_path), "--task", "vdes", "--family", family,
            "--model", str(model_path), "--backend", backend,
            "--device", str(settings["device"]),
            "--text", self._format_voxcpm2_prompt_text(prompt, segments[0]),
        ]
        if seed is not None:
            anchor_argv.extend(["--seed", str(seed)])
        anchor_argv.extend(["--out", str(anchor_path), "--out-format", "pcm16", "--metrics"])
        await self._run_cli(anchor_argv, exe_path=exe_path, settings=settings, ctx=ctx)
        if not anchor_path.is_file() or not self._validate_wav(anchor_path):
            raise ApiError(502, "AUDIOCPP_TTS_INVALID_OUTPUT", "audio.cpp TTS 未生成有效的音色锚音频")
        anchor_ref, _anchor_cond = self._condition_reference_audio(
            anchor_path,
            (scratch_dir / "design_anchor_ref.wav").resolve(),
            max_seconds=self._VOXCPM2_DESIGN_ANCHOR_REF_SECONDS,
            lpf_cutoff_hz=self._VOXCPM2_REF_LPF_HZ,
        )
        requests: list[dict[str, Any]] = []
        for segment in segments[1:]:
            request: dict[str, Any] = {"text": segment, "voice_ref": str(anchor_ref)}
            if seed is not None:
                request["seed"] = seed
            requests.append(request)
        rest_paths = await self._run_sequence_batches(
            task="vdes", requests=requests, exe_path=exe_path, model_path=model_path,
            backend=backend, family=family, settings=settings, ctx=ctx, scratch_dir=scratch_dir,
        )
        self._validate_segment_wavs(rest_paths, offset=1)
        paths = [anchor_path, *rest_paths]
        pauses = [self._segment_pause_seconds(segment) for segment in segments[:-1]]
        details = self._concat_segment_wavs(paths, pauses, temp_output)
        for detail, segment in zip(details, segments):
            detail["chars"] = len(segment)
        return details, pauses

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        try:
            await self.validate_config(ctx.config)
            settings = await self._settings_snapshot()
            text = ctx.inputs.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ApiError(400, "AUDIOCPP_TTS_INVALID_INPUT", "text 必须为非空字符串（整段台词）")
            mode = ctx.inputs.get("mode", "auto")
            if not isinstance(mode, str) or mode not in {"auto", "voice_clone", "voice_design", "custom_voice"}:
                raise ApiError(400, "AUDIOCPP_TTS_INVALID_INPUT", "mode 必须为 auto、voice_clone、voice_design 或 custom_voice")
            reference_text = ctx.inputs.get("reference_text")
            voice_description = ctx.inputs.get("voice_description")
            instruct = ctx.inputs.get("instruct")
            emotion = ctx.inputs.get("emotion")
            voice_id = ctx.inputs.get("voice_id")
            for name, value in (("reference_text", reference_text), ("voice_description", voice_description), ("instruct", instruct), ("emotion", emotion), ("voice_id", voice_id)):
                if value is not None and not isinstance(value, str):
                    raise ApiError(400, "AUDIOCPP_TTS_INVALID_INPUT", f"{name} 必须为字符串")
            seed = ctx.inputs.get("seed")
            if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 0xFFFFFFFF):
                raise ApiError(400, "AUDIOCPP_TTS_INVALID_INPUT", "seed 必须为 0 到 4294967295 的整数")
            if self._artifacts_root is None:
                raise ApiError(503, "AUDIOCPP_TTS_NOT_CONFIGURED", "audio.cpp TTS 归档目录未装配")
            run_dir = (self._artifacts_root / str(ctx.run_id)).resolve()
            raw_reference = ctx.inputs.get("reference_audio")
            ref_items = [] if raw_reference is None else media_items(raw_reference)
            if len(ref_items) > 1:
                raise ApiError(400, "AUDIOCPP_TTS_INVALID_INPUT", "参考音频无效：仅支持提供 1 条 audio 媒体")
            if mode == "auto":
                mode = "voice_clone" if ref_items else ("voice_design" if (voice_description and voice_description.strip()) or (instruct and instruct.strip()) else "custom_voice")
            if mode == "voice_clone" and len(ref_items) != 1:
                raise ApiError(400, "AUDIOCPP_TTS_INVALID_INPUT", "voice_clone 必须提供恰好一条参考音频 reference_audio")
            if mode != "voice_clone" and ref_items:
                raise ApiError(400, "AUDIOCPP_TTS_INVALID_INPUT", "reference_audio 仅可用于 voice_clone")
            if mode == "voice_design" and not ((voice_description and voice_description.strip()) or (instruct and instruct.strip())):
                raise ApiError(400, "AUDIOCPP_TTS_INVALID_INPUT", "voice_design 必须提供 voice_description 或 instruct")
            family = self._resolve_family_for_mode(ctx.config["family"], mode, settings)
            if family == "ming3_tts":
                if mode == "voice_clone" and reference_text and len(reference_text.strip()) > self._MING3_MAX_VOICE_CLONE_REF_TEXT_CHARS:
                    raise ApiError(
                        400,
                        "AUDIOCPP_TTS_INVALID_INPUT",
                        f"voice_clone 参考文本过长（{len(reference_text.strip())} 字），Ming3 语音克隆上限为 {self._MING3_MAX_VOICE_CLONE_REF_TEXT_CHARS} 字，请裁剪为与 3–15 秒参考音频对应的短句",
                    )
                if voice_id and voice_id.strip() not in self._MING3_IP_VOICE_IDS:
                    raise ApiError(400, "AUDIOCPP_TTS_UNKNOWN_VOICE_ID", "voice_id 仅支持 Ming3 IP 内置音色 US_Emma/US_James/UK_George/UK_Charlotte")
            elif voice_id and voice_id.strip():
                raise ApiError(400, "AUDIOCPP_TTS_UNKNOWN_VOICE_ID", "VoxCPM2 不支持内置音色 voice_id，请改用 voice_design 或 voice_clone，或将 family 切换为 ming3_tts")
            if family == "qwen3_tts" and mode != "voice_design":
                # Qwen3-TTS is wired for design only; cloning must stay on voxcpm2.
                raise ApiError(
                    400,
                    "AUDIOCPP_TTS_INVALID_CONFIG",
                    "qwen3_tts 仅用于 voice_design；voice_clone / custom_voice 请使用 voxcpm2 或 ming3_tts",
                )
            if family == "voxcpm2" and len(text) > self._VOXCPM2_MAX_TEXT_CHARS:
                # Resource guard, not a model limit: one call must not pin a
                # multi-hour synthesis (and hundreds of MB of wav) in memory.
                raise ApiError(
                    400,
                    "AUDIOCPP_TTS_INVALID_INPUT",
                    f"text 超过 {self._VOXCPM2_MAX_TEXT_CHARS} 字符上限（当前 {len(text)} 字符），请拆分为多次调用",
                )
            exe_raw = settings["executablePath"].strip()
            model_raw = self._family_model_path(family, settings)
            if not exe_raw or not model_raw:
                raise ApiError(409, "AUDIOCPP_TTS_NOT_CONFIGURED", "audio.cpp CLI 或所选 TTS 模型路径未配置")
            exe_path, model_path = Path(exe_raw).resolve(), Path(model_raw).resolve()
            if not exe_path.is_file() or not model_path.is_file():
                raise ApiError(409, "AUDIOCPP_TTS_NOT_CONFIGURED", "未找到 audio.cpp CLI 或所选 TTS 模型文件")
            backend = settings["backend"].strip().lower()
            if backend not in _MUSIC_BACKENDS:
                raise ApiError(409, "AUDIOCPP_TTS_INVALID_CONFIG", "audio.cpp backend 无效")
            if ctx.cancel_event.is_set():
                return _provider_failure("RUN_CANCELLED", "audio.cpp TTS 任务已取消")
            media_dir = run_dir / "outputs" / "media"
            media_dir.mkdir(parents=True, exist_ok=True)
            slot = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{ctx.step_id}_{ctx.item_key}")[:48] or "voice"
            filename = f"audiocpp_tts_{slot}_{uuid4().hex[:8]}.wav"
            with tempfile.TemporaryDirectory(prefix="audiocpp-tts-", dir=str(media_dir)) as scratch:
                scratch_dir = Path(scratch)
                ref_path: Path | None = None
                reference_trimmed_from_sec: float | None = None
                reference_conditioning: dict[str, Any] | None = None
                effective_reference_text = reference_text
                if mode == "voice_clone":
                    ref_path = await resolve_or_fetch_media_file(
                        raw_reference,
                        kind="audio",
                        run_dir=run_dir,
                        scratch_dir=scratch_dir,
                        cancel_event=ctx.cancel_event,
                        error_code="AUDIOCPP_TTS_INVALID_INPUT",
                        label="参考音频无效",
                    )
                    decoded_ref, converted_from_non_wav = await self._decode_reference_to_pcm16_wav(
                        ref_path,
                        (scratch_dir / "clone_ref_decoded.wav").resolve(),
                        target_rate=48000 if family == "voxcpm2" else None,
                        cancel_event=ctx.cancel_event,
                    )
                    working_ref = decoded_ref
                    if family == "ming3_tts":
                        ref_duration = self._probe_wav_duration_seconds(working_ref)
                        if ref_duration is not None and ref_duration > self._MING3_MAX_VOICE_CLONE_REF_SECONDS:
                            raise ApiError(
                                400,
                                "AUDIOCPP_TTS_INVALID_INPUT",
                                f"voice_clone 参考音频过长（{ref_duration:.1f}s），Ming3 语音克隆上限为 {int(self._MING3_MAX_VOICE_CLONE_REF_SECONDS)}s（建议 3–15 秒清晰片段），否则会超出 512 上下文上限",
                            )
                        conditioned_ref, cond_meta = self._condition_reference_audio(
                            working_ref,
                            (scratch_dir / "clone_ref_conditioned.wav").resolve(),
                            max_seconds=None,
                            converted_from_non_wav=converted_from_non_wav,
                        )
                        ref_path = conditioned_ref
                        if cond_meta.get("applied"):
                            reference_conditioning = cond_meta
                    elif family == "voxcpm2":
                        # VoxCPM2 encodes the reference through AudioVAE, whose
                        # 240000-sample capacity (≈15 s at 16 kHz) a long clip
                        # overflows; condition cleanly and pause-cut to <=12 s.
                        orig_duration = self._probe_wav_duration_seconds(working_ref)
                        over_capacity = (
                            orig_duration is not None
                            and orig_duration > self._VOXCPM2_CLONE_REF_MAX_SECONDS
                        )
                        cond_dst = (
                            scratch_dir / ("clone_ref_trimmed.wav" if over_capacity else "clone_ref_conditioned.wav")
                        ).resolve()
                        conditioned_ref, cond_meta = self._condition_reference_audio(
                            working_ref,
                            cond_dst,
                            max_seconds=self._VOXCPM2_CLONE_REF_MAX_SECONDS,
                            converted_from_non_wav=converted_from_non_wav,
                            lpf_cutoff_hz=self._VOXCPM2_REF_LPF_HZ,
                        )
                        ref_path = conditioned_ref
                        if cond_meta.get("applied"):
                            reference_conditioning = cond_meta
                        if over_capacity and orig_duration is not None:
                            reference_trimmed_from_sec = orig_duration
                        if (
                            cond_meta.get("trimmedForCapacity")
                            and over_capacity
                            and reference_text
                            and reference_text.strip()
                        ):
                            # Audio was cut shorter than the caller's transcript; drop
                            # reference_text so ultimate_clone does not misalign or loop.
                            effective_reference_text = None
                            if reference_conditioning is not None:
                                reference_conditioning["referenceTextDroppedDueToTrim"] = True
                temp_output = (scratch_dir / filename).resolve()
                task = {"voice_clone": "clon", "voice_design": "vdes", "custom_voice": "tts"}[mode]
                # Only voxcpm2 segments. ming3 keeps its single --text request
                # byte-for-byte, and voxcpm2 custom_voice stays one request by
                # design: with no voice anchor to hold on to, every segment would
                # drift to a different speaker (the known trade-off of this path).
                segments = (
                    self._split_text_into_segments(text, self._VOXCPM2_SEGMENT_MAX_CHARS)
                    if family == "voxcpm2"
                    else [text]
                )
                segmented = family == "voxcpm2" and len(segments) > 1 and mode in {"voice_clone", "voice_design"}
                segment_details: list[dict[str, Any]] = []
                segment_pauses: list[float] = []
                if segmented:
                    if mode == "voice_clone":
                        if ref_path is None:
                            raise ApiError(400, "AUDIOCPP_TTS_INVALID_INPUT", "voice_clone 必须提供恰好一条参考音频 reference_audio")
                        style = (
                            emotion.strip()[:80]
                            if emotion and emotion.strip()
                            else (instruct.strip()[:160] if instruct and instruct.strip() else "")
                        )
                        segment_details, segment_pauses = await self._render_voxcpm2_clone_segments(
                            segments=segments,
                            style=style,
                            reference_text=effective_reference_text,
                            ref_path=ref_path,
                            seed=seed,
                            exe_path=exe_path,
                            model_path=model_path,
                            family=family,
                            backend=backend,
                            settings=settings,
                            ctx=ctx,
                            scratch_dir=scratch_dir,
                            temp_output=temp_output,
                        )
                    else:
                        prompt = voice_description.strip() if voice_description and voice_description.strip() else instruct.strip()
                        segment_details, segment_pauses = await self._render_voxcpm2_design_segments(
                            segments=segments,
                            prompt=prompt,
                            seed=seed,
                            exe_path=exe_path,
                            model_path=model_path,
                            family=family,
                            backend=backend,
                            settings=settings,
                            ctx=ctx,
                            scratch_dir=scratch_dir,
                            temp_output=temp_output,
                        )
                    if not temp_output.is_file() or not self._validate_wav(temp_output):
                        raise ApiError(502, "AUDIOCPP_TTS_INVALID_OUTPUT", "audio.cpp TTS 拼接结果不是有效完整的 PCM16 WAV 音频")
                else:
                    argv = [
                        str(exe_path), "--task", task, "--family", family,
                        "--model", str(model_path), "--backend", backend,
                        "--device", str(settings["device"]),
                    ]
                    if family == "voxcpm2":
                        if mode == "voice_clone" and ref_path is not None:
                            argv.extend(["--voice-ref", str(ref_path)])
                            style = (
                                emotion.strip()[:80]
                                if emotion and emotion.strip()
                                else (instruct.strip()[:160] if instruct and instruct.strip() else "")
                            )
                            if style:
                                argv.extend(["--text", self._format_voxcpm2_prompt_text(style, text)])
                            elif effective_reference_text and effective_reference_text.strip():
                                argv.extend([
                                    "--reference-text", effective_reference_text.strip(),
                                    "--request-option", "ultimate_clone=true",
                                    "--text", text,
                                ])
                            else:
                                argv.extend(["--text", text])
                        elif mode == "voice_design":
                            prompt = voice_description.strip() if voice_description and voice_description.strip() else instruct.strip()
                            argv.extend(["--text", self._format_voxcpm2_prompt_text(prompt, text)])
                        else:
                            argv.extend(["--text", text])
                    elif family == "qwen3_tts":
                        # One call for the whole take: Qwen3-TTS has no 160-char
                        # segment ceiling, and --instruct is a first-class flag
                        # (not a --request-option).
                        prompt = voice_description.strip() if voice_description and voice_description.strip() else instruct.strip()
                        argv.extend(["--instruct", prompt, "--text", text])
                    else:
                        argv.extend(["--language", ctx.config.get("language", "zh").strip(), "--text", text])
                        if mode == "voice_clone" and ref_path is not None:
                            argv.extend(["--voice-ref", str(ref_path)])
                            if reference_text:
                                argv.extend(["--reference-text", reference_text])
                            if emotion and emotion.strip():
                                argv.extend(["--request-option", "template_name=emotion", "--request-option", f"emotion={emotion.strip()[:80]}"])
                            elif instruct and instruct.strip():
                                argv.extend(["--request-option", "template_name=freeform", "--request-option", f"instruct={instruct.strip()[:160]}"])
                        elif mode == "voice_design":
                            prompt = voice_description.strip() if voice_description and voice_description.strip() else instruct.strip()
                            argv.extend(["--request-option", f"instruct={prompt}"])
                        elif mode == "custom_voice" and voice_id:
                            argv.extend(["--request-option", "template_name=ip", "--request-option", f"voice_id={voice_id.strip()}"])
                        if len(text.strip()) > self._MING3_DEFAULT_TEXT_CHUNK_SIZE:
                            argv.extend([
                                "--text-chunk-size", str(self._MING3_DEFAULT_TEXT_CHUNK_SIZE),
                                "--text-chunk-mode", "endline",
                            ])
                    if family == "qwen3_tts":
                        # Never let the factory's random seed through: unseeded
                        # runs are unreproducible and 5 dB noisier in 6-8 kHz.
                        argv.extend(["--seed", str(seed if seed is not None else self._QWEN3_DESIGN_SEED)])
                    elif seed is not None:
                        argv.extend(["--seed", str(seed)])
                    argv.extend(["--out", str(temp_output), "--out-format", "pcm16", "--metrics"])
                    await self._run_cli(argv, exe_path=exe_path, settings=settings, ctx=ctx)
                    if not temp_output.is_file() or not self._validate_wav(temp_output):
                        raise ApiError(502, "AUDIOCPP_TTS_INVALID_OUTPUT", "audio.cpp TTS 未生成有效完整的 PCM16 WAV 音频")
                if family == "voxcpm2":
                    self._apply_voxcpm2_output_headroom(temp_output)
                temp_output.replace(media_dir / filename)
            import wave
            final_audio = media_dir / filename
            with wave.open(str(final_audio), "rb") as audio:
                duration = audio.getnframes() / audio.getframerate()
                # Never assume voxcpm2's 48 kHz: Qwen3-TTS emits 24 kHz.
                sample_rate = audio.getframerate()
            receipt = {
                "provider": self.capability_id, "model": model_path.name, "family": family,
                "runId": str(ctx.run_id), "stepId": ctx.step_id, "mode": mode,
                # Qwen3-TTS design always runs with a pinned seed, so the receipt
                # states the seed that actually produced these bytes.
                "seed": seed if seed is not None else (
                    self._QWEN3_DESIGN_SEED if family == "qwen3_tts" else None
                ),
                "sampleRate": sample_rate,
                "sha256": sha256(final_audio.read_bytes()).hexdigest(), "durationSec": duration,
                "textSha256": sha256(text.encode("utf-8")).hexdigest(),
                "segmented": segmented,
                # Seconds of silence between consecutive segments (len == segments - 1).
                "segmentPauseSec": segment_pauses,
                "segments": segment_details,
            }
            if reference_trimmed_from_sec is not None:
                # Original duration of a clone reference that was cut to the
                # model's encoding capacity before being passed to the CLI.
                receipt["referenceTrimmedFromSec"] = round(reference_trimmed_from_sec, 1)
            if reference_conditioning is not None and reference_conditioning.get("applied"):
                receipt["referenceConditioning"] = reference_conditioning
            receipt_path = final_audio.with_suffix(final_audio.suffix + ".audio-source.json")
            receipt_temp = receipt_path.with_name(f".{receipt_path.name}.{uuid4().hex}.tmp")
            try:
                receipt_temp.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
                receipt_temp.replace(receipt_path)
            finally:
                receipt_temp.unlink(missing_ok=True)
            output_key = MusicProvider._resolve_output_key(ctx.output_ports)
            return ProviderOutcome(status="completed", outputs={output_key: _media_value("audio", filename, ctx.run_id)})
        except ApiError as err:
            return _provider_failure(str(err.code), _safe_provider_message(err.message))
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as err:
            return _provider_failure("AUDIOCPP_TTS_PROCESS_FAILED", _safe_provider_message(err))
