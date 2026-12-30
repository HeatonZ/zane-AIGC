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
import sys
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

    _SUPPORTED_CONFIG_FAMILIES = frozenset({"auto", "voxcpm2", "ming3_tts"})
    _RUNTIME_FAMILIES = frozenset({"voxcpm2", "ming3_tts"})
    _MING3_IP_VOICE_IDS = frozenset({"US_Emma", "US_James", "UK_George", "UK_Charlotte"})
    _MING3_MAX_VOICE_CLONE_REF_SECONDS = 20.0
    _MING3_MAX_VOICE_CLONE_REF_TEXT_CHARS = 120
    _MING3_DEFAULT_TEXT_CHUNK_SIZE = 80

    capability_id = "core.audiocpp_tts"
    gpu_mode: GpuMode = "exclusive"
    external_receipt_required = False

    def __init__(self, *, settings_repo: Any | None = None, artifacts_root: Path | None = None) -> None:
        self._settings = settings_repo
        self._artifacts_root = artifacts_root

    async def validate_config(self, config: dict[str, Any]) -> None:
        family = config.get("family")
        if not isinstance(family, str) or family not in self._SUPPORTED_CONFIG_FAMILIES:
            raise ApiError(400, "AUDIOCPP_TTS_INVALID_CONFIG", "family 必须为 auto、voxcpm2 或 ming3_tts")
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
        for key in ("executablePath", "ming3TtsModelPath", "voxcpm2ModelPath", "defaultFamily", "backend"):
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
        model_raw = (
            settings["voxcpm2ModelPath"].strip()
            if family == "voxcpm2"
            else settings["ming3TtsModelPath"].strip()
        )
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
            family = self._resolve_family(ctx.config["family"], settings)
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
            exe_raw = settings["executablePath"].strip()
            model_raw = settings["voxcpm2ModelPath"].strip() if family == "voxcpm2" else settings["ming3TtsModelPath"].strip()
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
                    if family == "ming3_tts":
                        ref_duration = self._probe_wav_duration_seconds(ref_path)
                        if ref_duration is not None and ref_duration > self._MING3_MAX_VOICE_CLONE_REF_SECONDS:
                            raise ApiError(
                                400,
                                "AUDIOCPP_TTS_INVALID_INPUT",
                                f"voice_clone 参考音频过长（{ref_duration:.1f}s），Ming3 语音克隆上限为 {int(self._MING3_MAX_VOICE_CLONE_REF_SECONDS)}s（建议 3–15 秒清晰片段），否则会超出 512 上下文上限",
                            )
                temp_output = (scratch_dir / filename).resolve()
                task = {"voice_clone": "clon", "voice_design": "vdes", "custom_voice": "tts"}[mode]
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
                        elif reference_text and reference_text.strip():
                            argv.extend([
                                "--reference-text", reference_text.strip(),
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
                if seed is not None:
                    argv.extend(["--seed", str(seed)])
                argv.extend(["--out", str(temp_output), "--out-format", "pcm16", "--metrics"])
                try:
                    core_mod = sys.modules.get("backend.engine.providers.core")
                    runner = run_process
                    returncode, _stdout, stderr = await runner(
                        argv, cwd=exe_path.parent, timeout_seconds=settings["timeoutSeconds"], cancel_event=ctx.cancel_event,
                    )
                except ApiError as err:
                    if err.code == "RUN_CANCELLED":
                        return _provider_failure("RUN_CANCELLED", "audio.cpp TTS 任务已取消")
                    if err.code == "VIDEO_POSTPROC_PROCESS_TIMEOUT":
                        return _provider_failure("AUDIOCPP_TTS_TIMEOUT", "audio.cpp TTS 执行超时")
                    return _provider_failure(str(err.code), _safe_provider_message(err.message))
                if ctx.cancel_event.is_set():
                    return _provider_failure("RUN_CANCELLED", "audio.cpp TTS 任务已取消")
                if returncode != 0:
                    detail = format_process_stderr_detail(
                        stderr.decode("utf-8", "replace"), _safe_provider_message
                    )
                    return _provider_failure("AUDIOCPP_TTS_PROCESS_FAILED", f"audio.cpp TTS 失败（exit {returncode}）：{detail}")
                if not temp_output.is_file() or not self._validate_wav(temp_output):
                    raise ApiError(502, "AUDIOCPP_TTS_INVALID_OUTPUT", "audio.cpp TTS 未生成有效完整的 PCM16 WAV 音频")
                temp_output.replace(media_dir / filename)
            import wave
            final_audio = media_dir / filename
            with wave.open(str(final_audio), "rb") as audio:
                duration = audio.getnframes() / audio.getframerate()
            receipt = {
                "provider": self.capability_id, "model": model_path.name, "family": family,
                "runId": str(ctx.run_id), "stepId": ctx.step_id, "mode": mode,
                "sha256": sha256(final_audio.read_bytes()).hexdigest(), "durationSec": duration,
                "textSha256": sha256(text.encode("utf-8")).hexdigest(),
            }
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
