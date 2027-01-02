"""Tela serve-only video/image generation provider."""
from __future__ import annotations
from io import BytesIO
from PIL import Image
from .video_postproc import VideoPostprocessHost, run_process

import asyncio
import base64
from copy import deepcopy
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from typing import Any

from backend.core.errors import ApiError
from backend.core.logging import log
from backend.engine.archived_media import media_items, resolve_media_files
from backend.engine.contracts import GpuMode, ProviderContext, ProviderOutcome
from backend.engine.tela_foundation import (
    TELA_STARTUP_STEP_FLAGS,
    TELA_VRAM_RESERVE_MB,
    TELA_WINDOWS_EMBED_PROMPT_LIMIT,
    clamp_tela_vram_budget,
    is_tela_split_latent_upscaler,
    merge_reproduce_from_meta,
    preflight_tela_config,
    probe_tela_runtime,
    read_tela_artifact_meta,
    resolve_effective_tela_config,
    write_tela_artifact_meta,
)
from backend.engine.gpu_vram import async_query_total_vram_mb
from backend.engine.tela_serve import TelaServeUnavailable

from .common import _media_value, _provider_failure, _safe_provider_message


def _valid_tela_media(data: bytes, kind: str) -> bool:
    if not data or len(data) > 2_000_000_000:
        return False
    if kind == "image":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    return len(data) >= 12 and data[4:8] == b"ftyp"


TELA_VERIFIED_SERVE_MEDIA: dict[str, frozenset[str]] = {
    "image": frozenset({"references"}),
    "ref2va": frozenset({"references", "audio_reference", "audio_input", "guide", "first_frame", "last_frame"}),
}
_TELA_STARTUP_STEP_FLAGS = TELA_STARTUP_STEP_FLAGS
_TELA_WINDOWS_EMBED_PROMPT_LIMIT = TELA_WINDOWS_EMBED_PROMPT_LIMIT

class TelaProvider:
    capability_id = "core.tela"
    gpu_mode: GpuMode = "exclusive"
    external_receipt_required = True

    def __init__(
        self,
        *,
        settings_repo: Any | None = None,
        artifacts_root: Path | None = None,
        serve_manager: Any | None = None,
        video_postprocess: VideoPostprocessHost | None = None,
    ) -> None:
        self._settings = settings_repo
        self._artifacts_root = artifacts_root
        self._serve_manager = serve_manager
        self._video_postprocess = video_postprocess

    async def validate_config(self, config: dict[str, Any]) -> None:
        report = preflight_tela_config(config)
        if not report["ok"]:
            first = report["errors"][0]
            raise ApiError(400, first["code"], first["message"])

    @staticmethod
    def preflight(
        config: dict[str, Any],
        *,
        prompt_len: int = 0,
        runtime_probe: dict[str, Any] | None = None,
        checkpoint_name: str | None = None,
    ) -> dict[str, Any]:
        return preflight_tela_config(
            config,
            prompt_len=prompt_len,
            runtime_probe=runtime_probe,
            checkpoint_name=checkpoint_name,
        )
    async def _settings_snapshot(self) -> dict[str, Any]:
        if self._settings is None:
            raise ApiError(503, "TELA_NOT_CONFIGURED", "Tela 设置仓库未装配")
        row = await self._settings.get("tela")
        if row is None or not isinstance(row.value, dict):
            raise ApiError(409, "TELA_NOT_CONFIGURED", "Tela 尚未配置")
        value = row.value
        if not value.get("enabled"):
            raise ApiError(409, "TELA_DISABLED", "Tela 未启用")
        return value

    def _model_arguments(self, settings: dict[str, Any], role: str, models: Path) -> list[str]:
        checkpoints = settings.get("checkpoints") if isinstance(settings.get("checkpoints"), dict) else {}
        checkpoint = str(checkpoints.get(role) or "")
        if not checkpoint:
            raise ApiError(409, "TELA_NOT_CONFIGURED", f"Tela 尚未配置 {role} 权重")
        required: list[tuple[str, str, str, bool]] = [
            ("checkpoint", "diffusion_models", checkpoint, True),
            ("text-encoder", "text_encoders", str(settings.get("textEncoder") or ""), True),
            ("video-vae", "vae", str(settings.get("videoVae") or ""), True),
        ]
        if role == "image":
            image_vae = str(settings.get("imageVae") or "")
            if image_vae:
                required.append(("image-vae", "vae", image_vae, True))
        else:
            required.extend(
                [
                    ("audio-vae", "vae", str(settings.get("audioVae") or ""), True),
                    ("video-vae-decode", "vae", str(settings.get("videoVaeDecoder") or ""), bool(settings.get("videoVaeDecoder"))),
                ]
            )
        flags: list[str] = []
        for flag, directory, name, needed in required:
            if not needed:
                continue
            path = (models / directory / name).resolve()
            if not path.is_file() or not path.is_relative_to(models.resolve()):
                raise ApiError(409, "TELA_MODEL_FILE_MISSING", f"Tela 模型缺失: {directory}/{name}")
            flags.extend([f"--{flag}", str(path)])
        lora = (settings.get("loras") or {}).get(role) if isinstance(settings.get("loras"), dict) else None
        if isinstance(lora, dict) and lora.get("file"):
            lora_path = (models / "loras" / str(lora["file"])).resolve()
            if not lora_path.is_file() or not lora_path.is_relative_to(models.resolve()):
                raise ApiError(409, "TELA_MODEL_FILE_MISSING", "Tela LoRA 缺失")
            lora_spec = f"{lora_path}:{float(lora.get('strength') or 1)}"
            lora_mode = str(lora.get("mode") or "").strip().lower()
            if not lora_mode and "nvfp4" in checkpoint.lower():
                lora_mode = "branch"
            if lora_mode in {"fold", "branch", "ref"}:
                lora_spec = f"{lora_spec}:{lora_mode}"
            flags.extend(["--lora", lora_spec])
        else:
            flags.extend(["--lora", "none"])
        return flags

    @staticmethod
    def _media_items(value: Any) -> list[Any]:
        return media_items(value)

    @classmethod
    def _resolve_media_files(cls, value: Any, *, kind: str, run_dir: Path, max_items: int) -> list[Path]:
        return resolve_media_files(value, kind=kind, run_dir=run_dir, max_items=max_items)
    @staticmethod
    def _resolve_effective_config(config: dict[str, Any], *, prompt_len: int = 0) -> dict[str, Any]:
        return resolve_effective_tela_config(config, prompt_len=prompt_len)
    @staticmethod
    def _step_option_arguments(config: dict[str, Any], *, prompt_len: int = 0) -> list[str]:
        effective = TelaProvider._resolve_effective_config(config, prompt_len=prompt_len)
        option_flags = {
            "sampler": "sampler",
            "steps": "steps",
            "cfg": "cfg",
            "shift": "shift",
            "spark": "spark",
            "sparkReblockReuse": "spark-reblock-reuse",
            "spectral": "spectral",
            "latentUpscaler": "latent-upscaler",
            "latentUpscalerSteps": "latent-upscaler-steps",
            "swigluQuant": "swiglu-quant",
            "cudaGraph": "cuda-graph",
            "refinerResidency": "refiner-residency",
            "stepCache": "step-cache",
            "stepCacheThreshold": "step-cache-thresh",
            "windowFrames": "window-frames",
            "windowOverlap": "window-overlap",
            "windowBlend": "window-blend",
            "refTokens": "ref-tokens",
            "refCache": "ref-cache",
            "videoCodec": "video-codec",
            "videoPreset": "video-preset",
            "metadata": "metadata",
            "dub": "dub",
        }
        args: list[str] = []
        for key, flag in option_flags.items():
            value = effective.get(key)
            if value is not None:
                args.extend([f"--{flag}", ("on" if value else "off") if isinstance(value, bool) else str(value)])
        quant_parts: list[str] = []
        attn_quant = effective.get("attnQuant")
        if attn_quant:
            quant_parts.append(f"attn={attn_quant}")
        vae_dec_quant = effective.get("videoVaeDecodeQuant")
        if vae_dec_quant:
            quant_parts.append(f"vae-video-dec={vae_dec_quant}")
        if quant_parts:
            args.extend(["--quant", ",".join(quant_parts)])
        knots = effective.get("knots")
        if isinstance(knots, list) and knots:
            args.extend(["--knots", ",".join(str(value) for value in knots)])
        return args

    @staticmethod
    def _media_data_uri(path: Path, *, megapixels: float | None = None) -> str:
        mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
                ".mp4": "video/mp4", ".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac"}.get(path.suffix.lower())
        if mime is None:
            raise ApiError(400, "TELA_MEDIA_UNSUPPORTED", "Tela data URI 媒体格式未确认")
        data = path.read_bytes()
        if len(data) > 64 * 1024 * 1024:
            raise ApiError(400, "TELA_MEDIA_UNSUPPORTED", "Tela data URI 媒体超过 64 MiB")
        if megapixels is not None:
            with Image.open(BytesIO(data)) as image:
                scale = min(1.0, (megapixels * 1_000_000 / (image.width * image.height)) ** 0.5)
                if scale < 1:
                    resized = image.resize((max(1, int(image.width * scale)), max(1, int(image.height * scale))), Image.Resampling.LANCZOS)
                    output = BytesIO()
                    resized.save(output, format="PNG")
                    data, mime = output.getvalue(), "image/png"
        return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")

    def _write_tela_marker(self, path: Path, value: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
        try:
            temporary.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _is_h3_video(role: str, model_args: list[str]) -> bool:
        checkpoint = model_args[model_args.index("--checkpoint") + 1]
        name = Path(checkpoint).name.lower().replace("_", "-")
        return role != "image" and bool(re.search(r"(?:^|-)minimax-?h3(?:-|\.)", name))

    @staticmethod
    async def _probe_h3_streams(path: Path, cancel_event: asyncio.Event) -> list[dict[str, Any]]:
        probe = os.environ.get("FFPROBE_PATH") or shutil.which("ffprobe")
        if not probe:
            raise ApiError(503, "H3_RAW_PROBE_UNAVAILABLE", "H3 音画交付需要 ffprobe 实测")
        code, stdout, _stderr = await run_process(
            [probe, "-v", "error", "-show_streams", "-of", "json", str(path)],
            cwd=path.parent, timeout_seconds=30, cancel_event=cancel_event,
        )
        try:
            streams = json.loads(stdout).get("streams", []) if code == 0 else []
        except (ValueError, TypeError):
            streams = []
        if not any(s.get("codec_type") == "video" for s in streams):
            raise ApiError(502, "H3_RAW_PROBE_FAILED", "无法确认 H3 raw 视频流")
        return streams

    @classmethod
    async def _verify_h3_raw(cls, path: Path, cancel_event: asyncio.Event) -> int:
        streams = await cls._probe_h3_streams(path, cancel_event)
        count = sum(s.get("codec_type") == "audio" for s in streams)
        if count:
            raise ApiError(502, "H3_RAW_AUDIO_PRESENT", "H3 raw 含原生音轨，禁止交付或回放")
        return count

    @classmethod
    async def _verify_h3_native_audio(cls, path: Path, cancel_event: asyncio.Event) -> int:
        streams = await cls._probe_h3_streams(path, cancel_event)
        count = sum(s.get("codec_type") == "audio" for s in streams)
        if not count:
            raise ApiError(502, "H3_NATIVE_AUDIO_MISSING", "native 音画模式产物缺少实测音轨，禁止交付")
        return count

    @classmethod
    async def _verify_forced_audio(cls, path: Path, cancel_event: asyncio.Event) -> int:
        streams = await cls._probe_h3_streams(path, cancel_event)
        count = sum(s.get("codec_type") == "audio" for s in streams)
        if not count:
            raise ApiError(502, "H3_FORCED_AUDIO_MISSING", "forced 声驱模式产物缺少实测音轨，禁止交付")
        return count

    @staticmethod
    async def _verify_tela_silent_video(path: Path, cancel_event: asyncio.Event) -> int:
        probe = os.environ.get("FFPROBE_PATH") or shutil.which("ffprobe")
        if not probe:
            raise ApiError(503, "TELA_RAW_PROBE_UNAVAILABLE", "Tela 显式 audio=none 需要 ffprobe 实测")
        code, stdout, _stderr = await run_process(
            [probe, "-v", "error", "-show_streams", "-of", "json", str(path)],
            cwd=path.parent, timeout_seconds=30, cancel_event=cancel_event,
        )
        try:
            streams = json.loads(stdout).get("streams", []) if code == 0 else []
        except (ValueError, TypeError):
            streams = []
        if not any(s.get("codec_type") == "video" for s in streams):
            raise ApiError(502, "TELA_RAW_PROBE_FAILED", "无法确认 Tela 视频流")
        count = sum(s.get("codec_type") == "audio" for s in streams)
        if count:
            raise ApiError(502, "TELA_NATIVE_AUDIO_PRESENT", "Tela 显式 audio=none 但输出含原生音轨，禁止交付")
        return count

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        submitted = False
        started_monotonic = time.monotonic()
        slot = sha256(json.dumps([ctx.step_id, ctx.item_key], ensure_ascii=False).encode("utf-8")).hexdigest()[:32]
        try:
            active_config: dict[str, Any] = dict(ctx.config)
            active_inputs: dict[str, Any] = dict(ctx.inputs)
            reproduce_from = active_config.get("reproduceFrom")
            reproduced_from_name: str | None = None
            if reproduce_from is not None:
                base_meta: dict[str, Any] | None = None
                if isinstance(reproduce_from, dict):
                    base_meta = reproduce_from
                    reproduced_from_name = str(reproduce_from.get("filename") or "inline")
                elif isinstance(reproduce_from, str) and reproduce_from.strip():
                    if self._artifacts_root is not None:
                        artifacts_root_probe = self._artifacts_root.resolve()
                        candidate = (artifacts_root_probe / str(ctx.run_id) / "outputs" / "media" / reproduce_from.strip()).resolve()
                        if candidate.is_relative_to(artifacts_root_probe):
                            base_meta = read_tela_artifact_meta(candidate)
                        if base_meta is None:
                            direct_candidate = (artifacts_root_probe / reproduce_from.strip()).resolve()
                            if direct_candidate.is_relative_to(artifacts_root_probe):
                                base_meta = read_tela_artifact_meta(direct_candidate)
                    if base_meta is None:
                        raise ApiError(404, "TELA_REPRODUCE_META_MISSING", f"未找到可复现的旁路元数据: {reproduce_from}")
                    reproduced_from_name = reproduce_from.strip()
                if base_meta is not None:
                    active_config, active_inputs = merge_reproduce_from_meta(active_config, active_inputs, base_meta)
            latent_upscaler_override = active_inputs.get("latent_upscaler")
            if isinstance(latent_upscaler_override, str) and latent_upscaler_override.strip():
                active_config = {**active_config, "latentUpscaler": latent_upscaler_override.strip()}
            await self.validate_config(active_config)
            role = str(active_config.get("role") or "fl2va")
            if role == "upscale":
                return await self._execute_upscale(ctx, active_config, active_inputs, slot=slot)
            settings = await self._settings_snapshot()
            exe = Path(str(settings.get("executablePath") or "")).resolve()
            models = Path(str(settings.get("modelsPath") or "")).resolve()
            if not exe.is_file() or not models.is_dir():
                raise ApiError(409, "TELA_NOT_CONFIGURED", "Tela 可执行文件或模型目录无效")
            model_args = self._model_arguments(settings, role, models)
            h3_video = self._is_h3_video(role, model_args)
            native_audio = role != "image" and active_inputs.get("audio") == "native"
            forced_audio = role != "image" and active_inputs.get("audio") == "forced"
            h3_audio_mode: str | None = None
            if h3_video:
                requested_audio = active_inputs.get("audio")
                if requested_audio in (None, "none"):
                    h3_audio_mode = "none"
                elif requested_audio in ("native", "generate"):
                    h3_audio_mode = "native"
                elif requested_audio == "forced":
                    if not media_items(active_inputs.get("audio_input")):
                        raise ApiError(400, "H3_NATIVE_AUDIO_FORBIDDEN", "H3 audio=forced 必须提供 audio_input（audio.cpp 完整音轨）")
                    h3_audio_mode = "forced"
                else:
                    raise ApiError(400, "H3_NATIVE_AUDIO_FORBIDDEN", "H3 audio 仅支持 none、native（generate 兼容为 native）或 forced")
                if h3_audio_mode != "native" and media_items(active_inputs.get("audio_reference")):
                    raise ApiError(400, "H3_NATIVE_AUDIO_FORBIDDEN", "H3 仅 audio=native 模式允许传入参考音频")
                active_inputs["audio"] = h3_audio_mode
            elif forced_audio and media_items(active_inputs.get("audio_reference")):
                raise ApiError(400, "H3_NATIVE_AUDIO_FORBIDDEN", "forced 音画模式不接受参考音频")
            kind = "image" if role == "image" else "video"
            # 请求验证及幂等回执检查完成前，不启动或切换 GPU 模型。
            if self._artifacts_root is None:
                raise ApiError(503, "ARTIFACTS_UNAVAILABLE", "运行归档目录未配置")
            artifacts_root = self._artifacts_root.resolve()
            run_dir = (artifacts_root / str(ctx.run_id)).resolve()
            if not run_dir.is_relative_to(artifacts_root):
                raise ApiError(500, "ARTIFACTS_UNAVAILABLE", "运行归档目录越界")
            run_dir.mkdir(parents=True, exist_ok=True)
            media_dir = run_dir / "outputs" / "media"
            media_dir.mkdir(parents=True, exist_ok=True)
            filename = f"tela-{slot}.{'png' if kind == 'image' else 'mp4'}"
            output_file = media_dir / filename
            marker_path = run_dir / "tela" / slot / "receipt.json"

            prompt = ctx.inputs.get("prompt")
            prompt = str(prompt) if isinstance(prompt, str) else ""
            prompt = active_inputs.get("prompt")
            prompt = str(prompt) if isinstance(prompt, str) else ""
            if active_inputs.get("shots") not in (None, "", []):
                raise ApiError(400, "TELA_SHOTS_UNSUPPORTED", "Tela 不支持 shots/storyboard，请提供单个 prompt")
            if not prompt.strip() or "\0" in prompt:
                raise ApiError(400, "TELA_INVALID_INPUT", "Tela 需要非空 prompt")

            references = self._resolve_media_files(active_inputs.get("references"), kind="image", run_dir=run_dir, max_items=9)
            guides = self._resolve_media_files(active_inputs.get("guide"), kind="video", run_dir=run_dir, max_items=1)
            sounds = self._resolve_media_files(active_inputs.get("audio_input"), kind="audio", run_dir=run_dir, max_items=1)
            audio_refs = self._resolve_media_files(active_inputs.get("audio_reference"), kind="audio", run_dir=run_dir, max_items=16)
            first_frames = self._resolve_media_files(active_inputs.get("first_frame"), kind="image", run_dir=run_dir, max_items=1)
            last_frames = self._resolve_media_files(active_inputs.get("last_frame"), kind="image", run_dir=run_dir, max_items=1)
            prompt_neg = active_inputs.get("prompt_neg")
            prompt_neg = str(prompt_neg) if isinstance(prompt_neg, str) else ""
            seed = active_inputs.get("seed")
            size = active_inputs.get("size")
            frames = active_inputs.get("frames")
            audio = active_inputs.get("audio")
            if (kind == "image" and (guides or sounds or audio_refs or first_frames or last_frames or (frames is not None and frames != 1) or (audio is not None and audio != "none"))) or \
                (kind == "video" and frames is not None and (not isinstance(frames, int) or frames < 5 or frames > 10000)) or \
                (role == "fl2va" and (references or guides or audio_refs)) or (role == "ref2va" and last_frames and not first_frames) or \
                (audio == "forced" and not guides and not sounds) or (sounds and audio != "forced") or \
                (audio_refs and audio is not None and audio not in ("generate", "native")):
                raise ApiError(400, "TELA_INVALID_INPUT", "Tela 帧数、角色与媒体组合不匹配")
            if kind == "video" and frames is None:
                raise ApiError(400, "TELA_INVALID_INPUT", "Tela serve 视频必须显式提供 frames")
            forced_audio_input_sha256 = (
                sha256(sounds[0].read_bytes()).hexdigest() if (forced_audio and sounds) else None
            )
            if seed is not None and (not isinstance(seed, int) or seed < -1):
                raise ApiError(400, "TELA_INVALID_INPUT", "Tela seed 必须是大于等于 -1 的整数")
            window_frames = active_config.get("windowFrames")
            if (
                kind == "video"
                and isinstance(frames, int)
                and not isinstance(frames, bool)
                and isinstance(window_frames, int)
                and not isinstance(window_frames, bool)
                and window_frames > 0
                and frames > window_frames
                and is_tela_split_latent_upscaler(active_config.get("latentUpscaler"))
            ):
                raise ApiError(
                    400,
                    "TELA_INVALID_INPUT",
                    f"Tela latentUpscaler 的 split 模式（:<S1>+<S2>）不能与滑窗（frames={frames} > windowFrames={window_frames}）同时启用，请调大 windowFrames、缩短 frames 或关闭 split 模式",
                )

            request_payload = {
                "settings": settings,
                "role": role,
                "config": active_config,
                "inputs": active_inputs,
                "files": [str(path) for group in (references, guides, sounds, audio_refs, first_frames, last_frames) for path in group],
            }
            request_hash = sha256(json.dumps(request_payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
            if marker_path.is_file():
                try:
                    marker = json.loads(marker_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    return _provider_failure("TELA_OUTCOME_UNKNOWN", "Tela 提交回执损坏，禁止重复渲染", outcome_unknown=True)
                if marker.get("state") == "completed" and marker.get("request") == request_hash and output_file.is_file():
                    data = output_file.read_bytes()
                    if sha256(data).hexdigest() == marker.get("sha256") and len(data) == marker.get("size") and _valid_tela_media(data, kind):
                        replay_outputs: dict[str, Any] = {"result": _media_value(kind, filename, ctx.run_id)}
                        cached_meta = marker.get("meta") or read_tela_artifact_meta(output_file)
                        replay_audio_mode = h3_audio_mode if h3_video else ("native" if native_audio else ("forced" if forced_audio else None))
                        if replay_audio_mode is not None:
                            if not isinstance(cached_meta, dict) or cached_meta.get("audio") != replay_audio_mode:
                                raise ApiError(409, "H3_NATIVE_AUDIO_FORBIDDEN", "缓存音频模式与本次请求不一致，拒绝重放")
                            if replay_audio_mode == "native":
                                count = await self._verify_h3_native_audio(output_file, ctx.cancel_event)
                                if cached_meta.get("audioStreamCount") != count:
                                    raise ApiError(409, "H3_NATIVE_AUDIO_MISSING", "native 缓存音轨计数不一致，拒绝重放")
                            elif replay_audio_mode == "forced":
                                if cached_meta.get("forcedAudioInputSha256") != forced_audio_input_sha256:
                                    raise ApiError(409, "H3_NATIVE_AUDIO_FORBIDDEN", "forced 缓存驱动音轨与本次请求不一致，拒绝重放")
                                count = await self._verify_forced_audio(output_file, ctx.cancel_event)
                                if cached_meta.get("audioStreamCount") != count:
                                    raise ApiError(409, "H3_FORCED_AUDIO_MISSING", "forced 缓存音轨计数不一致，拒绝重放")
                            else:
                                count = await self._verify_h3_raw(output_file, ctx.cancel_event)
                                if cached_meta.get("audioStreamCount") not in (None, count):
                                    raise ApiError(409, "H3_RAW_AUDIO_PRESENT", "H3 none 缓存音轨计数不一致，拒绝重放")
                        if isinstance(cached_meta, dict):
                            replay_outputs["meta"] = cached_meta
                        return ProviderOutcome(status="completed", outputs=replay_outputs, external_id=f"tela:{slot}")
                return _provider_failure("TELA_OUTCOME_UNKNOWN", "Tela 已存在未确认的提交，禁止重复渲染", outcome_unknown=True)
            if ctx.existing_receipt is not None:
                return _provider_failure("TELA_OUTCOME_UNKNOWN", "Tela 外部回执存在但归档提交标记缺失，禁止重复渲染", outcome_unknown=True)

            if not settings.get("serveEnabled", True):
                raise ApiError(409, "TELA_SERVE_DISABLED", "Tela 仅支持 serve；常驻服务已关闭")
            serve = self._serve_manager
            if serve is None:
                raise ApiError(503, "TELA_SERVE_UNAVAILABLE", "Tela serve 管理器未装配")
            startup = {model_args[i][2:]: model_args[i + 1] for i in range(0, len(model_args), 2)}
            checkpoint = startup.pop("checkpoint")
            device = int(settings.get("device") or 0)
            configured_budget = str(active_config.get("vramBudget") or settings.get("vramBudget") or "auto")
            effective_budget = configured_budget
            if configured_budget != "auto":
                total_vram_mb = await async_query_total_vram_mb(device)
                if total_vram_mb is None:
                    log("warn", "tela.vram_budget.probe_failed", device=device, configured=configured_budget)
                else:
                    effective_budget = clamp_tela_vram_budget(configured_budget, total_vram_mb)
                    if effective_budget != configured_budget:
                        log("info", "tela.vram_budget.clamped", device=device, configured=configured_budget,
                            effective=effective_budget, totalMb=total_vram_mb,
                            limitMb=total_vram_mb - TELA_VRAM_RESERVE_MB)
            startup.update({"device": device, "vram-budget": effective_budget, "qkv-chunk": "auto"})
            effective_config = self._resolve_effective_config(active_config, prompt_len=len(prompt))
            step_args = self._step_option_arguments(active_config, prompt_len=len(prompt))
            options = []
            for i in range(0, len(step_args), 2):
                flag, value = step_args[i][2:], step_args[i + 1]
                if flag in _TELA_STARTUP_STEP_FLAGS:
                    startup[flag] = value
                else:
                    options.append(f"{flag}={value}")
            supplied_media = {
                "references": bool(references),
                "guide": bool(guides),
                "audio_input": bool(sounds),
                "audio_reference": bool(audio_refs),
                "first_frame": bool(first_frames),
                "last_frame": bool(last_frames),
            }
            verified_media = TELA_VERIFIED_SERVE_MEDIA.get(role, frozenset())
            unverified = [name for name, present in supplied_media.items() if present and name not in verified_media]
            if unverified:
                raise ApiError(
                    400,
                    "TELA_MEDIA_UNVERIFIED",
                    f"Tela serve 以下媒体字段尚未经实测验证，拒绝提交：{', '.join(unverified)}",
                )
            fields: dict[str, Any] = {"options": options}
            for key, value in (("prompt_neg", prompt_neg or None), ("seed", seed), ("size", size),
                               ("frames", frames if frames is not None else 1), ("crf", active_config.get("crf"))):
                if value is not None:
                    fields[key] = value
            mp = float(active_config.get("referenceMegapixels") or 1)
            if not 0.05 <= mp <= 4:
                raise ApiError(400, "TELA_INVALID_INPUT", "referenceMegapixels 必须位于 0.05 到 4")
            refs = [self._media_data_uri(path, megapixels=mp) for path in references]
            refs.extend(self._media_data_uri(path) for path in (*guides, *audio_refs, *sounds))
            if refs:
                fields["refs"] = refs
            if first_frames:
                fields["first_frame"] = self._media_data_uri(first_frames[0])
            if last_frames:
                fields["last_frame"] = self._media_data_uri(last_frames[0])
            if sounds:
                fields["audio"] = "forced"
            elif audio is not None or kind == "image":
                fields["audio"] = audio if audio is not None else "none"
            h3_field_audio_map = {"none": "none", "native": "generate", "forced": "forced"}
            if h3_video:
                expected_h3_audio = h3_field_audio_map.get(h3_audio_mode or "")
                if not expected_h3_audio:
                    raise ApiError(400, "H3_NATIVE_AUDIO_FORBIDDEN", "H3 最终提交声音模式无效")
                fields["audio"] = expected_h3_audio
            elif native_audio:
                fields["audio"] = "generate"
            elif forced_audio:
                fields["audio"] = "forced"
            silent_video = kind == "video" and fields.get("audio") == "none"
            timeout = min(int(settings.get("timeoutMinutes") or 30), int(active_config.get("timeoutMinutes") or settings.get("timeoutMinutes") or 30)) * 60
            try:
                await serve.ensure_started(executable=exe, models=models, checkpoint=checkpoint,
                                           preset=str(settings.get("servePreset") or "") or None,
                                           startup_options=startup, cancel_event=ctx.cancel_event)
            except TelaServeUnavailable as err:
                return _provider_failure(err.code, _safe_provider_message(err))
            self._write_tela_marker(marker_path, {"version": 1, "state": "submitting", "request": request_hash})
            submitted = True
            try:
                render = serve.render_image if kind == "image" else serve.render_video
                if h3_video and fields.get("audio") != h3_field_audio_map.get(h3_audio_mode or ""):
                    raise ApiError(400, "H3_NATIVE_AUDIO_FORBIDDEN", "H3 序列化提交声音模式无效")
                if native_audio and not h3_video and fields.get("audio") != "generate":
                    raise ApiError(400, "H3_NATIVE_AUDIO_FORBIDDEN", "native 序列化提交声音模式无效")
                if forced_audio and not h3_video and fields.get("audio") != "forced":
                    raise ApiError(400, "H3_NATIVE_AUDIO_FORBIDDEN", "forced 序列化提交声音模式无效")
                idle = settings.get("serveIdleFreeSeconds")
                data = await render(prompt, fields=fields, timeout_seconds=timeout, cancel_event=ctx.cancel_event,
                                    idle_seconds=int(idle) if idle is not None else 1800)
            except TelaServeUnavailable as err:
                if err.sent or err.outcome_unknown:
                    return _provider_failure("TELA_SERVE_OUTCOME_UNKNOWN", _safe_provider_message(err),
                                             outcome_unknown=True, external_id=f"tela:{slot}")
                marker_path.unlink(missing_ok=True)
                submitted = False
                return _provider_failure(err.code, _safe_provider_message(err))
            if not _valid_tela_media(data, kind):
                raise ApiError(502, "TELA_INVALID_OUTPUT", "Tela serve 未生成有效 PNG 或 MP4")
            digest = sha256(data).hexdigest()
            h3_audio_stream_count: int | None = None
            with tempfile.TemporaryDirectory(prefix=f"tela-{slot[:8]}-", dir=str(run_dir)) as scratch:
                temporary = Path(scratch) / filename
                temporary.write_bytes(data)
                if h3_video or native_audio or forced_audio:
                    if forced_audio:
                        h3_audio_stream_count = await self._verify_forced_audio(temporary, ctx.cancel_event)
                    elif (h3_audio_mode == "native" if h3_video else True):
                        h3_audio_stream_count = await self._verify_h3_native_audio(temporary, ctx.cancel_event)
                    else:
                        h3_audio_stream_count = await self._verify_h3_raw(temporary, ctx.cancel_event)
                elif silent_video:
                    await self._verify_tela_silent_video(temporary, ctx.cancel_event)
                temporary.replace(output_file)
            elapsed_ms = int(round((time.monotonic() - started_monotonic) * 1000))
            audio_meta: dict[str, Any] = {}
            if forced_audio:
                audio_meta = {
                    "audio": "forced",
                    "audioStreamCount": h3_audio_stream_count,
                    **({"forcedAudioInputSha256": forced_audio_input_sha256} if forced_audio_input_sha256 else {}),
                }
            elif h3_video:
                audio_meta = {"audio": h3_audio_mode, "audioStreamCount": h3_audio_stream_count}
            elif native_audio:
                audio_meta = {"audio": "native", "audioStreamCount": h3_audio_stream_count}
            elif silent_video:
                audio_meta = {"audio": "none", "audioStreamCount": 0}
            artifact_meta: dict[str, Any] = {
                "provider": self.capability_id,
                "runId": str(ctx.run_id),
                "stepId": ctx.step_id,
                "role": role,
                "kind": kind,
                "filename": filename,
                "sha256": digest,
                "sizeBytes": len(data),
                "checkpoint": Path(checkpoint).name,
                "seed": seed,
                "size": size,
                "frames": frames if frames is not None else 1,
                "elapsedMs": elapsed_ms,
                "effectiveConfig": effective_config,
                "requestOptions": options,
                **audio_meta,
                **({"reproducedFrom": reproduced_from_name} if reproduced_from_name else {}),
            }
            write_tela_artifact_meta(output_file, artifact_meta)
            self._write_tela_marker(
                marker_path,
                {
                    "version": 1,
                    "state": "completed",
                    "request": request_hash,
                    "filename": filename,
                    "sha256": digest,
                    "size": len(data),
                    "meta": artifact_meta,
                },
            )
            return ProviderOutcome(
                status="completed",
                outputs={"result": _media_value(kind, filename, ctx.run_id), "meta": artifact_meta},
                external_id=f"tela:{slot}",
            )
        except ApiError as err:
            return _provider_failure(
                str(err.code), str(err.message), outcome_unknown=submitted, external_id=f"tela:{slot}" if submitted else None
            )
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as err:
            return _provider_failure(
                "TELA_PROCESS_FAILED",
                _safe_provider_message(err),
                outcome_unknown=submitted,
                external_id=f"tela:{slot}" if submitted else None,
            )

    @staticmethod
    def _parse_optional_upscale_dimension(raw: Any, name: str) -> int | None:
        if raw is None or raw == "":
            return None
        if isinstance(raw, bool):
            raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", f"{name} 必须是整数")
        if isinstance(raw, int):
            return raw
        if isinstance(raw, float) and raw.is_integer():
            return int(raw)
        if isinstance(raw, str) and raw.strip():
            try:
                val = float(raw.strip())
            except ValueError as exc:
                raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", f"{name} 必须是整数") from exc
            if val.is_integer():
                return int(val)
        raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", f"{name} 必须是整数")

    async def _execute_upscale(
        self,
        ctx: ProviderContext,
        active_config: dict[str, Any],
        active_inputs: dict[str, Any],
        *,
        slot: str,
    ) -> ProviderOutcome:
        """Execute RelayVSR x2 video upscaling natively under `core.tela` (static exclusive GPU lock)."""
        try:
            await self._settings_snapshot()
            target_width = self._parse_optional_upscale_dimension(active_inputs.get("target_width"), "目标宽度")
            target_height = self._parse_optional_upscale_dimension(active_inputs.get("target_height"), "目标高度")
            if (target_width is None) != (target_height is None):
                raise ApiError(400, "VIDEO_POSTPROC_INPUT_INVALID", "target_width 与 target_height 必须同时提供或同时省略")
            raw_keep_audio = active_inputs.get("keep_audio")
            keep_audio = True if raw_keep_audio is None else bool(raw_keep_audio)
            gpu_limits = {
                key: active_config[key]
                for key in ("maxSourcePixels", "maxTargetPixels", "maxDurationSeconds", "maxFrames")
                if active_config.get(key) is not None
            }
            host = self._video_postprocess or VideoPostprocessHost(
                settings_repo=self._settings,
                artifacts_root=self._artifacts_root,
                serve_manager=self._serve_manager,
            )
            upscaled = await host.execute_upscale(
                ctx,
                target_width=target_width,
                target_height=target_height,
                keep_audio=keep_audio,
                gpu_limits=gpu_limits,
            )
            return ProviderOutcome(
                status="completed",
                outputs={"result": upscaled},
                external_id=f"tela:upscale:{slot}",
            )
        except TelaServeUnavailable as err:
            return _provider_failure(err.code, _safe_provider_message(err), outcome_unknown=err.outcome_unknown)
        except ApiError as err:
            return _provider_failure(str(err.code), str(err.message))
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as err:
            return _provider_failure("VIDEO_POSTPROC_PROCESS_FAILED", _safe_provider_message(err))
