"""Local audio.cpp ASR / audio analysis provider."""
from __future__ import annotations

import asyncio
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any

from backend.core.errors import ApiError
from backend.engine.archived_media import resolve_or_fetch_media_file
from backend.engine.contracts import GpuMode, ProviderContext, ProviderOutcome
from backend.engine.gpu_vram import (
    GpuVramRequirement,
    estimate_model_vram_mb,
    format_process_stderr_detail,
)

from .common import _MUSIC_BACKENDS, _provider_failure, _safe_provider_message
from .direct_llm import DirectLlmProvider
from .video_postproc import run_process

_FAMILY_RE = re.compile(r"[A-Za-z0-9_.-]+")
_LANG_TAG_RE = re.compile(r"[A-Za-z_-]{1,16}")
def _has_media_input(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return any(item is not None and (not isinstance(item, str) or bool(item.strip())) for item in value)
    return True


def _parse_ming3_audio_asr(raw_text: str) -> tuple[str | None, str]:
    """Strip Ming3 Audio default `<lang>\\t<transcript>` prefix when present."""
    if "\t" not in raw_text:
        return None, raw_text
    head, tail = raw_text.split("\t", 1)
    lang = head.strip()
    if lang and _LANG_TAG_RE.fullmatch(lang):
        return lang, tail.strip()
    return None, raw_text


class AudioCppAsrProvider:
    """Route local speech recognition / audio analysis through audio.cpp CLI with configurable family."""

    capability_id = "core.audiocpp_asr"
    gpu_mode: GpuMode = "exclusive"
    external_receipt_required = False

    def __init__(self, *, settings_repo: Any | None = None, artifacts_root: Path | None = None) -> None:
        self._settings = settings_repo
        self._artifacts_root = artifacts_root

    async def validate_config(self, config: dict[str, Any]) -> None:
        family = config.get("family")
        if family is not None:
            if not isinstance(family, str) or (family.strip() and not _FAMILY_RE.fullmatch(family.strip())):
                raise ApiError(400, "AUDIOCPP_ASR_INVALID_CONFIG", "family 仅支持字母、数字、下划线、点或连字符")
        language = config.get("language")
        if language is not None and (not isinstance(language, str) or not language.strip()):
            raise ApiError(400, "AUDIOCPP_ASR_INVALID_CONFIG", "language 必须为非空字符串")
        prompt = config.get("prompt")
        if prompt is not None and not isinstance(prompt, str):
            raise ApiError(400, "AUDIOCPP_ASR_INVALID_CONFIG", "prompt 必须为字符串")

    async def _settings_snapshot(self) -> dict[str, Any]:
        if self._settings is None:
            raise ApiError(503, "AUDIOCPP_ASR_NOT_CONFIGURED", "audio.cpp ASR 设置仓库未装配")
        row = await self._settings.get("audiocpp-asr")
        if row is None or not isinstance(row.value, dict):
            raise ApiError(409, "AUDIOCPP_ASR_NOT_CONFIGURED", "audio.cpp ASR 尚未配置")
        raw = row.value
        enabled = raw.get("enabled")
        if not isinstance(enabled, bool):
            raise ApiError(409, "AUDIOCPP_ASR_INVALID_CONFIG", "audio.cpp ASR 设置格式无效")
        if not enabled:
            raise ApiError(409, "AUDIOCPP_ASR_DISABLED", "audio.cpp ASR 未启用")
        value: dict[str, Any] = {"enabled": True}
        for key in ("executablePath", "modelPath", "defaultFamily", "backend"):
            text = raw.get(key, "")
            if not isinstance(text, str):
                raise ApiError(409, "AUDIOCPP_ASR_INVALID_CONFIG", "audio.cpp ASR 设置格式无效")
            value[key] = text
        value["backend"] = value["backend"].strip().lower()
        value["defaultFamily"] = value["defaultFamily"].strip()
        device = raw.get("device", 0)
        if isinstance(device, bool) or not isinstance(device, int) or not 0 <= device <= 15:
            raise ApiError(409, "AUDIOCPP_ASR_INVALID_CONFIG", "audio.cpp ASR 设置格式无效")
        timeout = raw.get("timeoutSeconds", 600)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 10 <= timeout <= 21600:
            raise ApiError(409, "AUDIOCPP_ASR_INVALID_CONFIG", "audio.cpp ASR 设置格式无效")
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
                label="audiocpp_asr:cpu",
            )
        if backend not in {"cuda", "best"}:
            return GpuVramRequirement(
                device=None,
                required_mb=None,
                allow_skip_yield=False,
                retry_on_oom=False,
                label=f"audiocpp_asr:{backend}",
            )
        family = str(config.get("family") or settings["defaultFamily"] or "asr").strip()
        required_mb = estimate_model_vram_mb(
            settings["modelPath"].strip(), multiplier=1.4, overhead_mb=512, min_mb=1024
        )
        return GpuVramRequirement(
            device=settings["device"],
            required_mb=required_mb,
            allow_skip_yield=required_mb is not None,
            retry_on_oom=required_mb is not None,
            label=f"audiocpp_asr:{family}",
        )

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        try:
            await self.validate_config(ctx.config)
            settings = await self._settings_snapshot()
            family = str(ctx.config.get("family") or settings["defaultFamily"] or "").strip()
            if not family or not _FAMILY_RE.fullmatch(family):
                raise ApiError(409, "AUDIOCPP_ASR_INVALID_CONFIG", "必须在步骤 config.family 或系统设置 defaultFamily 中指定有效的 ASR 模型家族")
            raw_language = ctx.inputs.get("language")
            if raw_language is not None and (not isinstance(raw_language, str) or (raw_language != "" and not raw_language.strip())):
                raise ApiError(400, "AUDIOCPP_ASR_INVALID_INPUT", "language 必须为非空字符串")
            language = str(raw_language or ctx.config.get("language") or "").strip()
            raw_prompt = ctx.inputs.get("prompt")
            if raw_prompt is not None and not isinstance(raw_prompt, str):
                raise ApiError(400, "AUDIOCPP_ASR_INVALID_INPUT", "prompt 必须为字符串")
            prompt = str(raw_prompt if raw_prompt is not None else (ctx.config.get("prompt") or "")).strip()
            raw_audio = ctx.inputs.get("audio")
            raw_video = ctx.inputs.get("video")
            has_audio = _has_media_input(raw_audio)
            has_video = _has_media_input(raw_video)
            if has_audio == has_video:
                raise ApiError(400, "AUDIOCPP_ASR_INVALID_INPUT", "必须提供 audio 或 video 中恰好一项输入")
            if self._artifacts_root is None:
                raise ApiError(503, "AUDIOCPP_ASR_NOT_CONFIGURED", "audio.cpp ASR 归档目录未装配")
            run_dir = (self._artifacts_root / str(ctx.run_id)).resolve()
            exe_raw = settings["executablePath"].strip()
            model_raw = settings["modelPath"].strip()
            if not exe_raw or not model_raw:
                raise ApiError(409, "AUDIOCPP_ASR_NOT_CONFIGURED", "audio.cpp CLI 或 ASR 模型路径未配置")
            exe_path, model_path = Path(exe_raw).resolve(), Path(model_raw).resolve()
            if not exe_path.is_file() or not model_path.is_file():
                raise ApiError(409, "AUDIOCPP_ASR_NOT_CONFIGURED", "未找到 audio.cpp CLI 或 ASR 模型文件")
            backend = settings["backend"].strip().lower()
            if backend not in _MUSIC_BACKENDS:
                raise ApiError(409, "AUDIOCPP_ASR_INVALID_CONFIG", "audio.cpp backend 无效")
            if ctx.cancel_event.is_set():
                return _provider_failure("RUN_CANCELLED", "audio.cpp ASR 任务已取消")
            media_dir = run_dir / "outputs" / "media"
            media_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="audiocpp-asr-", dir=str(media_dir)) as scratch:
                scratch_dir = Path(scratch)
                source_path = await resolve_or_fetch_media_file(
                    raw_audio if has_audio else raw_video,
                    kind="audio" if has_audio else "video",
                    run_dir=run_dir,
                    scratch_dir=scratch_dir,
                    cancel_event=ctx.cancel_event,
                    error_code="AUDIOCPP_ASR_INVALID_INPUT",
                    label="音频/视频输入无效",
                )
                wav_path = source_path
                if has_video or wav_path.suffix.lower() != ".wav":
                    wav_bytes = await asyncio.to_thread(DirectLlmProvider._extract_audio_track, source_path)
                    wav_path = (scratch_dir / "input.wav").resolve()
                    wav_path.write_bytes(wav_bytes)
                text_out = (scratch_dir / "transcript.txt").resolve()
                argv = [
                    str(exe_path), "--task", "asr", "--family", family,
                    "--model", str(model_path), "--backend", backend,
                    "--device", str(settings["device"]),
                    "--audio", str(wav_path), "--text", "", "--text-out", str(text_out),
                ]
                if language:
                    argv.extend(["--language", language])
                if prompt:
                    argv.extend(["--request-option", f"prompt={prompt}"])
                try:
                    returncode, _stdout, stderr = await run_process(
                        argv, cwd=exe_path.parent, timeout_seconds=settings["timeoutSeconds"], cancel_event=ctx.cancel_event,
                    )
                except ApiError as err:
                    if err.code == "RUN_CANCELLED":
                        return _provider_failure("RUN_CANCELLED", "audio.cpp ASR 任务已取消")
                    if err.code == "VIDEO_POSTPROC_PROCESS_TIMEOUT":
                        return _provider_failure("AUDIOCPP_ASR_TIMEOUT", "audio.cpp ASR 执行超时")
                    return _provider_failure(str(err.code), _safe_provider_message(err.message))
                if ctx.cancel_event.is_set():
                    return _provider_failure("RUN_CANCELLED", "audio.cpp ASR 任务已取消")
                if returncode != 0:
                    detail = format_process_stderr_detail(
                        stderr.decode("utf-8", "replace"), _safe_provider_message
                    )
                    return _provider_failure("AUDIOCPP_ASR_PROCESS_FAILED", f"audio.cpp ASR 失败（exit {returncode}）：{detail}")
                if not text_out.is_file():
                    raise ApiError(502, "AUDIOCPP_ASR_INVALID_OUTPUT", "audio.cpp ASR 未在预期路径生成转写文本")
                raw_transcript = text_out.read_text(encoding="utf-8", errors="replace").strip()
            detected_language: str | None = None
            transcript = raw_transcript
            if family == "ming3_audio" and not prompt:
                detected_language, transcript = _parse_ming3_audio_asr(raw_transcript)
            outputs: dict[str, Any] = {
                "text": transcript,
                "transcript": [{"text": transcript}] if transcript else [],
                "language": detected_language or language,
                "family": family,
                "model": model_path.name,
            }
            if detected_language:
                outputs["detectedLanguage"] = detected_language
            return ProviderOutcome(status="completed", outputs=outputs)
        except ApiError as err:
            return _provider_failure(str(err.code), _safe_provider_message(err.message))
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as err:
            return _provider_failure("AUDIOCPP_ASR_PROCESS_FAILED", _safe_provider_message(err))
