"""Local music generation provider."""
from __future__ import annotations
from hashlib import sha256
import subprocess
from uuid import uuid4

import asyncio
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any

from backend.core.errors import ApiError
from backend.core.logging import log
from backend.engine.archived_media import media_items, resolve_or_fetch_media_file
from backend.engine.contracts import GpuMode, ProviderContext, ProviderOutcome
from backend.engine.gpu_vram import (
    GpuVramRequirement,
    estimate_model_vram_mb,
    format_process_stderr_detail,
)

from .common import _MUSIC_BACKENDS, _media_value, _provider_failure, _safe_provider_message
from .video_postproc import run_process


class MusicProvider:
    """Local ACE-Step 1.5 music generation via one-shot audio.cpp CLI.

    Runs under ``gpu_mode = "exclusive"`` so the executor drains other GPU steps
    and yields Tela's resident VRAM cache before launching ``audiocpp_cli``.
    Because the CLI exits after each track, all VRAM is reclaimed by the OS
    before the exclusive GPU lock is released.
    """

    capability_id = "core.music"
    gpu_mode: GpuMode = "exclusive"
    external_receipt_required = False

    def __init__(
        self,
        *,
        settings_repo: Any | None = None,
        artifacts_root: Path | None = None,
    ) -> None:
        self._settings = settings_repo
        self._artifacts_root = artifacts_root

    async def validate_config(self, config: dict[str, Any]) -> None:
        instrumental = config.get("instrumental")
        if instrumental is not None and not isinstance(instrumental, bool):
            raise ApiError(400, "MUSIC_INVALID_CONFIG", "音乐生成 instrumental 必须为布尔值")
        enable_thinking = config.get("enableThinking")
        if enable_thinking is not None and not isinstance(enable_thinking, bool):
            raise ApiError(400, "MUSIC_INVALID_CONFIG", "音乐生成 enableThinking 必须为布尔值")
        duration = config.get("durationSeconds")
        if duration is not None:
            if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not 5.0 <= float(duration) <= 600.0:
                raise ApiError(400, "MUSIC_INVALID_CONFIG", "音乐生成 durationSeconds 必须在 5 到 600 秒之间")
        steps = config.get("steps")
        if steps is not None:
            if isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= 100:
                raise ApiError(400, "MUSIC_INVALID_CONFIG", "音乐生成 steps 必须为 1 到 100 的整数")
        seed = config.get("seed")
        if seed is not None:
            if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 0xFFFFFFFF:
                raise ApiError(400, "MUSIC_INVALID_CONFIG", "音乐生成 seed 必须为 0 到 4294967295 的整数")
        bpm = config.get("bpm")
        if bpm is not None:
            if isinstance(bpm, bool) or not isinstance(bpm, int) or not 30 <= bpm <= 300:
                raise ApiError(400, "MUSIC_INVALID_CONFIG", "音乐生成 bpm 必须为 30 到 300 的整数")
        for key in ("guidanceScale", "shift"):
            val = config.get(key)
            if val is not None:
                if isinstance(val, bool) or not isinstance(val, (int, float)) or float(val) <= 0:
                    raise ApiError(400, "MUSIC_INVALID_CONFIG", f"音乐生成 {key} 必须为正数")

    async def _settings_snapshot(self) -> dict[str, Any]:
        if self._settings is None:
            raise ApiError(503, "MUSIC_NOT_CONFIGURED", "音乐生成设置仓库未装配")
        row = await self._settings.get("music")
        if row is None or not isinstance(row.value, dict):
            raise ApiError(409, "MUSIC_NOT_CONFIGURED", "音乐生成（audio.cpp）尚未配置")
        value = row.value
        if not value.get("enabled"):
            raise ApiError(409, "MUSIC_DISABLED", "音乐生成（audio.cpp）未启用")
        return value

    @staticmethod
    def _resolve_output_key(output_ports: tuple[dict[str, Any], ...]) -> str:
        for port in output_ports:
            if isinstance(port, dict) and port.get("type") == "audio_list":
                key = str(port.get("key") or "").strip()
                if key:
                    return key
        return "audio"

    @staticmethod
    def _is_valid_wav(data: bytes) -> bool:
        return len(data) > 44 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"

    async def gpu_vram_requirement(
        self, config: dict[str, Any], inputs: dict[str, Any]
    ) -> GpuVramRequirement | None:
        try:
            settings = await self._settings_snapshot()
        except ApiError:
            return None
        backend = str(settings.get("backend") or "cuda").strip().lower()
        if backend == "cpu":
            return GpuVramRequirement(
                device=None,
                required_mb=0,
                allow_skip_yield=True,
                retry_on_oom=False,
                cpu_only=True,
                label="music:cpu",
            )
        if backend not in {"cuda", "best"}:
            return GpuVramRequirement(
                device=None,
                required_mb=None,
                allow_skip_yield=False,
                retry_on_oom=False,
                label=f"music:{backend}",
            )
        raw_duration = inputs.get("duration_seconds")
        if raw_duration in (None, ""):
            raw_duration = inputs.get("duration")
        if raw_duration in (None, ""):
            raw_duration = config.get("durationSeconds")
        if raw_duration in (None, ""):
            raw_duration = settings.get("defaultDurationSeconds")
        if raw_duration in (None, ""):
            duration_sec = 30.0
        elif isinstance(raw_duration, bool):
            duration_sec = 60.0
        else:
            try:
                duration_sec = float(raw_duration)
            except (TypeError, ValueError):
                duration_sec = 60.0
        if not math.isfinite(duration_sec):
            duration_sec = 60.0
        duration_sec = min(600.0, max(5.0, duration_sec))
        extra_duration_mb = int(math.ceil(duration_sec * 8.0))
        required_mb = estimate_model_vram_mb(
            str(settings.get("modelPath") or "").strip(),
            multiplier=1.45,
            overhead_mb=1024 + extra_duration_mb,
            min_mb=2048,
        )
        raw_device = settings.get("device")
        try:
            device = 0 if raw_device is None or isinstance(raw_device, bool) else int(raw_device)
        except (TypeError, ValueError):
            device = None
        return GpuVramRequirement(
            device=device,
            required_mb=required_mb,
            allow_skip_yield=device is not None and required_mb is not None,
            retry_on_oom=device is not None and required_mb is not None,
            label="music:ace_step",
        )

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        try:
            await self.validate_config(ctx.config)
            settings = await self._settings_snapshot()
            if self._artifacts_root is None:
                raise ApiError(503, "MUSIC_NOT_CONFIGURED", "音乐生成归档目录未装配")

            exe_raw = str(settings.get("executablePath") or "").strip()
            model_raw = str(settings.get("modelPath") or "").strip()
            if not exe_raw or not model_raw:
                raise ApiError(409, "MUSIC_NOT_CONFIGURED", "audio.cpp CLI 路径或 ACE-Step 模型路径未配置")
            exe_path = Path(exe_raw).resolve()
            model_path = Path(model_raw).resolve()
            if not exe_path.is_file():
                raise ApiError(409, "MUSIC_NOT_CONFIGURED", "未找到 audio.cpp CLI 可执行文件")
            if not model_path.exists():
                raise ApiError(409, "MUSIC_NOT_CONFIGURED", "未找到 ACE-Step 模型路径")

            backend = str(settings.get("backend") or "cuda").strip().lower()
            if backend not in _MUSIC_BACKENDS:
                raise ApiError(409, "MUSIC_INVALID_CONFIG", f"不支持的 audio.cpp 后端：{backend}")
            device = int(settings.get("device") if settings.get("device") is not None else 0)

            prompt = str(ctx.inputs.get("prompt") or ctx.inputs.get("text") or "").strip()
            if not prompt:
                raise ApiError(400, "MUSIC_INVALID_INPUT", "音乐生成缺少提示词 prompt")

            instrumental = ctx.config.get("instrumental")
            if instrumental is None:
                instrumental = True

            raw_lyrics = str(ctx.inputs.get("lyrics") or "").strip()
            if raw_lyrics:
                effective_lyrics = raw_lyrics
            elif instrumental:
                effective_lyrics = "[Instrumental]"
            else:
                effective_lyrics = ""

            raw_duration = ctx.inputs.get("duration_seconds")
            if raw_duration in (None, ""):
                raw_duration = ctx.inputs.get("duration")
            if raw_duration in (None, ""):
                raw_duration = ctx.config.get("durationSeconds")
            if raw_duration in (None, ""):
                raw_duration = settings.get("defaultDurationSeconds") or 30
            if isinstance(raw_duration, bool):
                raise ApiError(400, "MUSIC_INVALID_INPUT", "音乐时长 duration_seconds 必须为数字")
            try:
                duration_sec = float(raw_duration)
            except (TypeError, ValueError) as err:
                raise ApiError(400, "MUSIC_INVALID_INPUT", "音乐时长 duration_seconds 必须为数字") from err
            if not 5.0 <= duration_sec <= 600.0:
                raise ApiError(400, "MUSIC_INVALID_INPUT", "音乐时长 duration_seconds 必须在 5 到 600 秒之间")

            raw_steps = ctx.inputs.get("steps")
            if raw_steps in (None, ""):
                raw_steps = ctx.config.get("steps")
            if raw_steps in (None, ""):
                raw_steps = settings.get("defaultSteps") or 8
            if isinstance(raw_steps, bool):
                raise ApiError(400, "MUSIC_INVALID_INPUT", "推理步数 steps 必须为整数")
            try:
                steps = int(raw_steps)
            except (TypeError, ValueError) as err:
                raise ApiError(400, "MUSIC_INVALID_INPUT", "推理步数 steps 必须为整数") from err
            if not 1 <= steps <= 100:
                raise ApiError(400, "MUSIC_INVALID_INPUT", "推理步数 steps 必须为 1 到 100 的整数")

            raw_seed = ctx.inputs.get("seed")
            if raw_seed in (None, ""):
                raw_seed = ctx.config.get("seed")
            seed: int | None = None
            if raw_seed not in (None, ""):
                if isinstance(raw_seed, bool):
                    raise ApiError(400, "MUSIC_INVALID_INPUT", "随机种子 seed 必须为整数")
                try:
                    seed = int(raw_seed)
                except (TypeError, ValueError) as err:
                    raise ApiError(400, "MUSIC_INVALID_INPUT", "随机种子 seed 必须为整数") from err
                if not 0 <= seed <= 0xFFFFFFFF:
                    raise ApiError(400, "MUSIC_INVALID_INPUT", "随机种子 seed 必须为 0 到 4294967295 的整数")

            raw_bpm = ctx.inputs.get("bpm")
            if raw_bpm in (None, ""):
                raw_bpm = ctx.config.get("bpm")
            bpm: int | None = None
            if raw_bpm not in (None, ""):
                if isinstance(raw_bpm, bool):
                    raise ApiError(400, "MUSIC_INVALID_INPUT", "节拍 bpm 必须为整数")
                try:
                    bpm = int(raw_bpm)
                except (TypeError, ValueError) as err:
                    raise ApiError(400, "MUSIC_INVALID_INPUT", "节拍 bpm 必须为整数") from err
                if not 30 <= bpm <= 300:
                    raise ApiError(400, "MUSIC_INVALID_INPUT", "节拍 bpm 必须为 30 到 300 的整数")

            keyscale = str(ctx.inputs.get("keyscale") or ctx.config.get("keyscale") or "").strip()
            negative_prompt = str(ctx.inputs.get("negative_prompt") or ctx.config.get("negativePrompt") or "").strip()
            language = str(ctx.inputs.get("language") or ctx.config.get("language") or "").strip()
            run_dir = (self._artifacts_root / str(ctx.run_id)).resolve()
            ref_audio_raw = ctx.inputs.get("reference_audio")
            has_ref_audio = ref_audio_raw not in (None, "", []) and bool(media_items(ref_audio_raw))

            media_dir = run_dir / "outputs" / "media"
            media_dir.mkdir(parents=True, exist_ok=True)
            safe_slot = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{ctx.step_id}_{ctx.item_key}")[:48] or "music"
            filename = f"music_{safe_slot}_{uuid4().hex[:8]}.wav"
            final_path = media_dir / filename

            timeout_seconds = max(10.0, float(settings.get("timeoutSeconds") or 600))

            with tempfile.TemporaryDirectory(prefix="audio-cpp-", dir=str(media_dir)) as scratch:
                scratch_dir = Path(scratch)
                ref_audio_path: Path | None = None
                if has_ref_audio:
                    ref_audio_path = await resolve_or_fetch_media_file(
                        ref_audio_raw,
                        kind="audio",
                        run_dir=run_dir,
                        scratch_dir=scratch_dir,
                        cancel_event=ctx.cancel_event,
                        error_code="MUSIC_INVALID_INPUT",
                        label="音乐参考音频无效",
                    )
                temp_output = (scratch_dir / filename).resolve()
                argv: list[str] = [
                    str(exe_path),
                    "--task", "gen",
                    "--family", "ace_step",
                    "--model", str(model_path),
                    "--backend", backend,
                    "--device", str(device),
                    "--task-route", "text2music",
                    "--text", prompt,
                    "--duration-seconds", f"{duration_sec:g}",
                    "--num-inference-steps", str(steps),
                    "--metrics",
                    "--out", str(temp_output),
                ]
                if effective_lyrics:
                    argv.extend(["--lyrics", effective_lyrics])
                if seed is not None:
                    argv.extend(["--seed", str(seed)])
                if bpm is not None:
                    argv.extend(["--request-option", f"bpm={bpm}"])
                if keyscale:
                    argv.extend(["--request-option", f"keyscale={keyscale}"])
                if negative_prompt:
                    argv.extend(["--request-option", f"negative_prompt={negative_prompt}"])
                if language:
                    argv.extend(["--language", language])
                if ctx.config.get("enableThinking") is False:
                    argv.extend(["--request-option", "enable_thinking=false"])
                if ctx.config.get("guidanceScale") is not None:
                    argv.extend(["--guidance-scale", str(float(ctx.config["guidanceScale"]))])
                if ctx.config.get("shift") is not None:
                    argv.extend(["--request-option", f"shift={float(ctx.config['shift'])}"])
                if ref_audio_path is not None:
                    argv.extend(["--request-option", f"reference_audio={ref_audio_path}"])

                try:
                    returncode, _stdout, stderr = await run_process(
                        argv,
                        cwd=exe_path.parent,
                        timeout_seconds=timeout_seconds,
                        cancel_event=ctx.cancel_event,
                    )
                except ApiError as err:
                    if err.code == "RUN_CANCELLED":
                        return _provider_failure("RUN_CANCELLED", "音乐生成任务已取消")
                    if err.code == "VIDEO_POSTPROC_PROCESS_TIMEOUT":
                        return _provider_failure("MUSIC_TIMEOUT", "audio.cpp 音乐生成执行超时")
                    return _provider_failure(str(err.code), _safe_provider_message(err.message))

                if returncode != 0:
                    detail = format_process_stderr_detail(
                        stderr.decode("utf-8", "replace").strip(), _safe_provider_message
                    )
                    return _provider_failure(
                        "MUSIC_PROCESS_FAILED",
                        f"audio.cpp 音乐生成失败（exit {returncode}）{f'：{detail}' if detail else ''}",
                    )

                if not temp_output.is_file():
                    raise ApiError(502, "MUSIC_INVALID_OUTPUT", "audio.cpp 未在预期路径生成音频文件")
                wav_bytes = temp_output.read_bytes()
                if not self._is_valid_wav(wav_bytes):
                    raise ApiError(502, "MUSIC_INVALID_OUTPUT", "audio.cpp 输出不是有效的 WAV 音频")
                temp_output.replace(final_path)

            import wave
            with wave.open(str(final_path), "rb") as audio:
                actual_duration = audio.getnframes() / audio.getframerate()
            receipt = {"provider": self.capability_id, "model": model_path.name, "family": "ace_step",
                "runId": str(ctx.run_id), "stepId": ctx.step_id, "durationSec": actual_duration,
                "sha256": sha256(final_path.read_bytes()).hexdigest()}
            receipt_path = final_path.with_suffix(final_path.suffix + ".audio-source.json")
            receipt_temp = receipt_path.with_name(f".{receipt_path.name}.{uuid4().hex}.tmp")
            try:
                receipt_temp.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
                receipt_temp.replace(receipt_path)
            finally:
                receipt_temp.unlink(missing_ok=True)
            output_key = self._resolve_output_key(ctx.output_ports)
            return ProviderOutcome(
                status="completed",
                outputs={output_key: _media_value("audio", filename, ctx.run_id)},
            )
        except ApiError as err:
            return _provider_failure(str(err.code), _safe_provider_message(err.message))
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as err:
            return _provider_failure("MUSIC_PROCESS_FAILED", _safe_provider_message(err))
