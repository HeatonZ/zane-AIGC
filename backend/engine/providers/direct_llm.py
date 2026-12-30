"""Direct OpenAI-compatible / Anthropic-compatible LLM provider."""
from __future__ import annotations
from io import BytesIO
from PIL import Image
import httpx
import math
import os
import shutil
import subprocess
import tempfile

import asyncio
import base64
from collections.abc import Callable
from copy import deepcopy
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from backend.core.errors import ApiError
from backend.core.logging import log
from backend.engine.archived_media import resolve_media_files
from backend.engine.contracts import (
    ExternalReceiptState,
    ProviderContext,
    ProviderOutcome,
)
from backend.engine.http_client import ExternalTransportError, SafeHttpClient

from .common import _TEMPLATE_RE, _provider_failure, _safe_provider_message

_RATE_LIMIT_BASE_DELAY_SECONDS = 2.0
_RATE_LIMIT_MAX_DELAY_SECONDS = 30.0
_RETRYABLE_FALLBACK_CODES = frozenset({
    "EXTERNAL_CONNECT_ERROR",
    "EXTERNAL_OUTCOME_UNKNOWN",
    "LLM_REQUEST_FAILED",
})


def _parse_retry_after_seconds(response: httpx.Response, attempt: int) -> float:
    if response.status_code == 429:
        raw = response.headers.get("retry-after", "").strip()
        if raw:
            try:
                value = float(raw)
                if math.isfinite(value) and value > 0:
                    return min(_RATE_LIMIT_MAX_DELAY_SECONDS, max(0.1, value))
            except ValueError:
                pass
        return min(_RATE_LIMIT_MAX_DELAY_SECONDS, _RATE_LIMIT_BASE_DELAY_SECONDS * (2 ** attempt))
    return 0.25 * (attempt + 1)


def _parse_sse_openai_chat(raw_text: str) -> dict[str, Any] | None:
    parts: list[str] = []
    chunk_id = ""
    finish_reason = ""
    saw_chunk = False
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(":") or not stripped.startswith("data:"):
            continue
        payload = stripped[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            event = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        saw_chunk = True
        if not chunk_id and isinstance(event.get("id"), str):
            chunk_id = event["id"]
        choices = event.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            continue
        choice = choices[0]
        fr = choice.get("finish_reason")
        if isinstance(fr, str) and fr:
            finish_reason = fr
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            continue
        content = delta.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    parts.append(part["text"])
    if not saw_chunk:
        return None
    return {
        "id": chunk_id,
        "choices": [{"message": {"content": "".join(parts)}, "finish_reason": finish_reason}],
    }


def _should_try_fallback(outcome: ProviderOutcome) -> bool:
    if outcome.status != "failed":
        return False
    code = str(outcome.error_code or "")
    if code in _RETRYABLE_FALLBACK_CODES:
        return True
    if code == "LLM_HTTP_ERROR":
        msg = str(outcome.error_message or "")
        return any(f"HTTP {status}" in msg for status in ("429", "500", "502", "503", "504", "524"))
    return False


class DirectLlmProvider:
    capability_id = "core.llm"
    gpu_mode: GpuMode = "none"
    external_receipt_required = True

    def __init__(
        self,
        http_client: SafeHttpClient | None = None,
        *,
        settings_repo: Any | None = None,
        http_client_factory: Callable[[], SafeHttpClient] | None = None,
        artifacts_root: Path | None = None,
    ) -> None:
        self._http = http_client
        self._settings = settings_repo
        self._http_factory = http_client_factory
        self._artifacts_root = artifacts_root

    async def validate_config(self, config: dict[str, Any]) -> None:
        retries = config.get("retries", 0)
        if isinstance(retries, bool) or not isinstance(retries, int) or retries < 0 or retries > 2:
            raise ApiError(400, "INVALID_LLM_CONFIG", "retries 必须为 0–2 的整数")
        mode = config.get("outputMode", "json")
        if mode not in {"json", "text"}:
            raise ApiError(400, "INVALID_LLM_CONFIG", "outputMode 必须为 json 或 text")
        raw_mp = config.get("maxImageMegapixels")
        if raw_mp not in (None, ""):
            if isinstance(raw_mp, bool) or not isinstance(raw_mp, (int, float)) or not math.isfinite(raw_mp) or raw_mp < 0.05 or raw_mp > 16:
                raise ApiError(400, "INVALID_LLM_CONFIG", "maxImageMegapixels 必须为 0.05–16 的数字")
        raw_max_tokens = config.get("maxTokens")
        if raw_max_tokens not in (None, ""):
            if isinstance(raw_max_tokens, bool) or not isinstance(raw_max_tokens, int) or raw_max_tokens < 1 or raw_max_tokens > 200000:
                raise ApiError(400, "INVALID_LLM_CONFIG", "maxTokens 必须为 1–200000 的整数")
        raw_schema = config.get("jsonSchema")
        if raw_schema not in (None, ""):
            if self._parse_json_schema_config(raw_schema) is None:
                raise ApiError(400, "INVALID_LLM_CONFIG", "jsonSchema 必须为非空 JSON 对象")
        raw_video_media = config.get("videoMedia")
        if raw_video_media not in (None, ""):
            if not isinstance(raw_video_media, str) or raw_video_media not in {"frames", "audio", "both"}:
                raise ApiError(400, "INVALID_LLM_CONFIG", "videoMedia 必须为 frames、audio 或 both")

    async def _provider_settings(self, config: dict[str, Any]) -> tuple[str, str, str, str, bool]:
        if self._settings is None:
            raise ApiError(503, "LLM_SETTINGS_UNAVAILABLE", "直连模型提供商注册表未装配")
        provider_id = str(config.get("providerId") or "default")
        row = await self._settings.get(f"direct-llm-provider:{provider_id}")
        if row is None and provider_id == "default":
            rows = await self._settings.list_prefix("direct-llm-provider:")
            row = next((item for item in rows if item.key.endswith(":default")), None)
        if row is None:
            raise ApiError(409, "LLM_PROVIDER_NOT_CONFIGURED", "指定的直连模型提供商不存在")
        saved = row.value
        if not saved.get("enabled", True):
            raise ApiError(409, "LLM_PROVIDER_DISABLED", "直连模型提供商已停用")
        base = str(saved.get("baseUrl") or "").rstrip("/")
        protocol = str(saved.get("protocol") or "openai-chat")
        token = str(saved.get("apiKey") or "")
        if not token:
            env_name = str(saved.get("apiKeyEnv") or "")
            token = os.environ.get(env_name, "") if env_name else ""
        models = saved.get("models") if isinstance(saved.get("models"), list) else []
        model = str(config.get("model") or (models[0] if models else ""))
        allow_loopback = bool(saved.get("allowLoopback", False))
        from backend.core.config import is_loopback_host

        # A locally hosted, explicitly allowed endpoint commonly needs no key.
        # Public providers still require a credential exactly as before.
        local_no_auth = allow_loopback and is_loopback_host(urlsplit(base).hostname or "")
        if not base or not model or (not token and not local_no_auth):
            raise ApiError(409, "LLM_PROVIDER_NOT_CONFIGURED", "直连模型提供商缺少地址、密钥或模型")
        if protocol not in {"openai-chat", "anthropic"}:
            raise ApiError(409, "LLM_PROVIDER_PROTOCOL_UNSUPPORTED", "直连模型提供商协议不受支持")
        return base, protocol, token, model, allow_loopback

    @staticmethod
    def _message_text(data: Any, protocol: str) -> str:
        if not isinstance(data, dict):
            return ""
        if protocol == "anthropic":
            content = data.get("content")
            return "".join(str(part.get("text") or "") for part in content if isinstance(part, dict) and part.get("type") == "text") if isinstance(content, list) else ""
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return ""
        message = choices[0].get("message")
        if not isinstance(message, dict):
            return ""
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
        return ""

    @staticmethod
    def _finish_reason(data: Any, protocol: str) -> str:
        if not isinstance(data, dict):
            return ""
        if protocol == "anthropic":
            return str(data.get("stop_reason") or "")
        choices = data.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            return str(choices[0].get("finish_reason") or "")
        return ""

    @staticmethod
    def _parse_json_schema_config(raw: Any) -> dict[str, Any] | None:
        if isinstance(raw, dict):
            return raw if raw else None
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
            except ValueError:
                return None
            return parsed if isinstance(parsed, dict) and parsed else None
        return None

    @staticmethod
    def _build_response_format(json_schema: dict[str, Any] | None) -> dict[str, Any]:
        if json_schema:
            if isinstance(json_schema.get("schema"), dict):
                return {
                    "type": "json_schema",
                    "json_schema": {
                        "name": str(json_schema.get("name") or "step_output"),
                        "strict": bool(json_schema.get("strict", True)),
                        "schema": json_schema["schema"],
                    },
                }
            return {
                "type": "json_schema",
                "json_schema": {
                    "name": "step_output",
                    "strict": True,
                    "schema": json_schema,
                },
            }
        return {"type": "json_object"}

    @staticmethod
    def _extract_json_object(text: str, declared: set[str]) -> tuple[dict[str, Any] | None, str]:
        stripped = (text or "").strip()
        if not stripped:
            return None, "empty"
        try:
            direct = json.loads(stripped)
            if isinstance(direct, dict):
                return direct, ""
            return None, "not_object"
        except (ValueError, TypeError):
            pass

        best: dict[str, Any] | None = None
        for match in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", stripped, re.IGNORECASE):
            inner = match.group(1).strip()
            if not inner:
                continue
            try:
                candidate = json.loads(inner)
            except (ValueError, TypeError):
                continue
            if isinstance(candidate, dict):
                if not declared or set(candidate) == declared:
                    return candidate, ""
                if best is None:
                    best = candidate
        if best is not None:
            return best, ""

        decoder = json.JSONDecoder()
        pos = 0
        attempts = 0
        outer_parse_failed = False
        while attempts < 32:
            idx = stripped.find("{", pos)
            if idx < 0:
                break
            attempts += 1
            try:
                candidate, end = decoder.raw_decode(stripped, idx)
            except ValueError:
                outer_parse_failed = True
                pos = idx + 1
                continue
            pos = max(end, idx + 1)
            if isinstance(candidate, dict):
                if not declared or set(candidate) == declared:
                    return candidate, ""
                if best is None and not outer_parse_failed:
                    best = candidate
        if best is not None:
            return best, ""
        if outer_parse_failed:
            return None, "outer_json_broken"
        return None, "invalid_json"

    @staticmethod
    def _format_json_error(
        reason: str,
        finish_reason: str,
        text: str,
        token: str,
        *,
        missing: list[str] | None = None,
        extra: list[str] | None = None,
        expected: list[str] | None = None,
        repeated: bool = False,
    ) -> tuple[str, str]:
        if reason == "schema_mismatch":
            parts: list[str] = []
            if expected:
                parts.append(f"期望顶层字段：{', '.join(expected)}")
            if missing:
                parts.append(f"缺少：{', '.join(missing)}")
            if extra:
                parts.append(f"多余：{', '.join(extra)}")
            suffix = f"（{'；'.join(parts)}）" if parts else ""
            if repeated:
                suffix += "；连续两次出现相同字段错配，已停止重试（属已知契约故障，请检查场景提示词或使用降级路径）"
            return "LLM_OUTPUT_SCHEMA_MISMATCH", f"JSON 输出字段必须与声明的输出端口完全一致{suffix}"
        if finish_reason in {"length", "max_tokens"}:
            return (
                "LLM_OUTPUT_PARSE_FAILED",
                "直连模型输出因达到 max_tokens 上限被截断，无法解析完整 JSON（可调大 maxTokens 或精简输出）",
            )
        if reason == "outer_json_broken":
            expected_hint = f"；期望顶层字段：{', '.join(expected)}" if expected else ""
            preview = re.sub(r"\s+", " ", (text or "").strip())[:160]
            preview_part = f"（回复片段：{_safe_provider_message(preview, token)}）" if preview else ""
            return (
                "LLM_OUTPUT_PARSE_FAILED",
                f"直连模型外层 JSON 解析失败（可能包含未转义引号或输出被截断）{expected_hint}{preview_part}",
            )
        if reason == "not_object":
            return "LLM_OUTPUT_PARSE_FAILED", "JSON 模式要求对象输出"
        if reason == "empty":
            return "LLM_OUTPUT_PARSE_FAILED", "直连模型返回了空内容，无法解析 JSON"
        preview = re.sub(r"\s+", " ", (text or "").strip())[:160]
        if preview:
            preview = _safe_provider_message(preview, token)
            return "LLM_OUTPUT_PARSE_FAILED", f"直连模型输出不是有效 JSON（回复片段：{preview}）"
        return "LLM_OUTPUT_PARSE_FAILED", "直连模型输出不是有效 JSON"

    @staticmethod
    def _render_template(template: str, inputs: dict[str, Any]) -> str:
        def replace(match: re.Match[str]) -> str:
            path = match.group(1).strip()
            if path.startswith("input."):
                path = path[6:]
            value: Any = inputs
            for part in path.split("."):
                value = value.get(part) if isinstance(value, dict) else None
            if value is None and (path.startswith("iteration.item.") or path.startswith("item.")):
                rel = path[len("iteration.item."):] if path.startswith("iteration.item.") else path[len("item."):]
                fallback: Any = inputs
                for part in rel.split("."):
                    fallback = fallback.get(part) if isinstance(fallback, dict) else None
                value = fallback
            if value is None:
                return ""
            return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        return _TEMPLATE_RE.sub(replace, template)

    @staticmethod
    def _extract_video_frames(path: Path) -> list[bytes]:
        """Extract at most four frames from the first 20 seconds of a video using ffmpeg."""
        ffmpeg = os.environ.get("FFMPEG_PATH") or shutil.which("ffmpeg")
        if not ffmpeg:
            raise ApiError(503, "LLM_VIDEO_DECODER_UNAVAILABLE", "处理视频附件需要配置 ffmpeg")
        with tempfile.TemporaryDirectory(prefix="zane-llm-frames-") as tmp:
            pattern = str(Path(tmp) / "frame-%02d.jpg")
            try:
                proc = subprocess.run(
                    [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path),
                     "-map", "0:v:0", "-an", "-sn", "-dn", "-t", "20",
                     "-vf", "fps=1/5,scale=1280:1280:force_original_aspect_ratio=decrease",
                     "-frames:v", "4", "-q:v", "5", "-f", "image2", pattern],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    timeout=12, check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise ApiError(502, "LLM_VIDEO_FRAME_EXTRACTION_FAILED", "视频抽帧失败或超时") from exc
            frames = [frame.read_bytes() for frame in sorted(Path(tmp).glob("frame-*.jpg"))]
            if proc.returncode != 0 or not frames:
                raise ApiError(400, "LLM_VIDEO_FRAME_EXTRACTION_FAILED", "视频无法解码或没有可用画面")
            return frames

    @staticmethod
    def _extract_audio_track(path: Path) -> bytes:
        """Extract at most 120 seconds of mono 16kHz PCM WAV audio using ffmpeg."""
        ffmpeg = os.environ.get("FFMPEG_PATH") or shutil.which("ffmpeg")
        if not ffmpeg:
            raise ApiError(503, "LLM_AUDIO_DECODER_UNAVAILABLE", "处理音频附件需要配置 ffmpeg")
        with tempfile.TemporaryDirectory(prefix="zane-llm-audio-") as tmp:
            out_path = Path(tmp) / "audio.wav"
            try:
                proc = subprocess.run(
                    [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path),
                     "-map", "0:a:0", "-vn", "-sn", "-dn", "-t", "120",
                     "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", str(out_path)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    timeout=30, check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise ApiError(502, "LLM_AUDIO_EXTRACTION_FAILED", "音频提取失败或超时") from exc
            if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
                raise ApiError(400, "LLM_AUDIO_TRACK_MISSING", "附件没有可用音轨")
            return out_path.read_bytes()

    @staticmethod
    def _is_media_item(item: Any, kind: str) -> bool:
        if not isinstance(item, dict):
            return False
        item_kind = str(item.get("kind") or item.get("mediaKind") or "")
        if item_kind != kind:
            return False
        locator = item.get("locator")
        if isinstance(locator, dict) and isinstance(locator.get("value"), str) and locator["value"].strip():
            return True
        path_val = item.get("path")
        if isinstance(path_val, str) and path_val.strip():
            return True
        url_val = item.get("url")
        return isinstance(url_val, str) and url_val.strip().startswith(("/api/v1/runs/", "/api/workflows/runs/"))

    @classmethod
    def _collect_media_values(cls, inputs: dict[str, Any], kind: str) -> list[Any]:
        collected: list[Any] = []
        for value in inputs.values():
            if (
                isinstance(value, dict)
                and value.get("__zaneRuntime") == "media"
                and value.get("mediaKind") == kind
                and isinstance(value.get("items"), list)
            ):
                collected.append(value)
            elif cls._is_media_item(value, kind):
                collected.append([value])
            elif isinstance(value, list) and value and all(cls._is_media_item(item, kind) for item in value):
                collected.append(value)
        return collected

    async def _multimodal_content(self, ctx: ProviderContext, prompt: str, protocol: str) -> list[dict[str, Any]] | str:
        image_values = self._collect_media_values(ctx.inputs, "image")
        video_values = self._collect_media_values(ctx.inputs, "video")
        audio_values = self._collect_media_values(ctx.inputs, "audio")
        if not image_values and not video_values and not audio_values:
            return prompt
        if self._artifacts_root is None:
            raise ApiError(503, "ARTIFACTS_UNAVAILABLE", "多模态附件归档目录未配置")
        root = self._artifacts_root.resolve()
        run_dir = (root / str(ctx.run_id)).resolve()
        if run_dir == root or not run_dir.is_relative_to(root):
            raise ApiError(400, "ARTIFACTS_UNAVAILABLE", "多模态附件归档路径越界")
        video_media = str(ctx.config.get("videoMedia") or "frames")
        include_frames = video_media in {"frames", "both"}
        include_video_audio = video_media in {"audio", "both"}
        if protocol == "anthropic" and (audio_values or (video_values and include_video_audio)):
            raise ApiError(400, "LLM_AUDIO_UNSUPPORTED", "anthropic 协议不支持音频附件")
        encoded_images: list[tuple[str, str]] = []
        encoded_audios: list[tuple[str, str]] = []
        total_bytes = 0
        total_audio_bytes = 0
        raw_mp = ctx.config.get("maxImageMegapixels")
        max_image_pixels = (
            int(round(float(raw_mp) * 1_000_000))
            if not isinstance(raw_mp, bool) and isinstance(raw_mp, (int, float)) and math.isfinite(raw_mp) and raw_mp > 0
            else None
        )
        for value in image_values:
            paths = resolve_media_files(value, kind="image", run_dir=run_dir, max_items=16)
            for path in paths:
                try:
                    with Image.open(path) as source:
                        source.load()
                        image = source.convert("RGB")
                        if max_image_pixels is not None and image.width * image.height > max_image_pixels:
                            scale = math.sqrt(max_image_pixels / (image.width * image.height))
                            image = image.resize(
                                (max(1, round(image.width * scale)), max(1, round(image.height * scale))),
                                Image.Resampling.LANCZOS,
                            )
                        image.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
                        buffer = BytesIO()
                        quality = 88
                        while True:
                            buffer.seek(0)
                            buffer.truncate(0)
                            image.save(buffer, format="JPEG", quality=quality, optimize=True)
                            if buffer.tell() <= 2 * 1024 * 1024 or quality <= 50:
                                break
                            quality -= 10
                        data = buffer.getvalue()
                except (OSError, ValueError, Image.DecompressionBombError) as exc:
                    raise ApiError(400, "LLM_IMAGE_INPUT_INVALID", "图片附件无法读取或尺寸超限") from exc
                total_bytes += len(data)
                if total_bytes > 10 * 1024 * 1024:
                    raise ApiError(400, "LLM_IMAGE_BUDGET_EXCEEDED", "图片附件压缩后总量超过 10MB")
                encoded_images.append(("image/jpeg", base64.b64encode(data).decode("ascii")))
        for value in video_values:
            paths = resolve_media_files(value, kind="video", run_dir=run_dir, max_items=4)
            for path in paths:
                if include_frames:
                    for frame in await asyncio.to_thread(self._extract_video_frames, path):
                        try:
                            with Image.open(BytesIO(frame)) as source:
                                source.load()
                                image = source.convert("RGB")
                                image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
                                buffer = BytesIO()
                                image.save(buffer, format="JPEG", quality=80, optimize=True)
                                data = buffer.getvalue()
                        except (OSError, ValueError, Image.DecompressionBombError) as exc:
                            raise ApiError(502, "LLM_VIDEO_FRAME_INVALID", "视频抽取的画面无效") from exc
                        total_bytes += len(data)
                        if total_bytes > 10 * 1024 * 1024:
                            raise ApiError(400, "LLM_IMAGE_BUDGET_EXCEEDED", "图片和视频帧压缩后总量超过 10MB")
                        encoded_images.append(("image/jpeg", base64.b64encode(data).decode("ascii")))
                if include_video_audio:
                    audio_bytes = await asyncio.to_thread(self._extract_audio_track, path)
                    total_audio_bytes += len(audio_bytes)
                    if total_audio_bytes > 12 * 1024 * 1024:
                        raise ApiError(400, "LLM_AUDIO_BUDGET_EXCEEDED", "音频附件总量超过 12MB")
                    encoded_audios.append(("wav", base64.b64encode(audio_bytes).decode("ascii")))
        for value in audio_values:
            paths = resolve_media_files(value, kind="audio", run_dir=run_dir, max_items=4)
            for path in paths:
                audio_bytes = await asyncio.to_thread(self._extract_audio_track, path)
                total_audio_bytes += len(audio_bytes)
                if total_audio_bytes > 12 * 1024 * 1024:
                    raise ApiError(400, "LLM_AUDIO_BUDGET_EXCEEDED", "音频附件总量超过 12MB")
                encoded_audios.append(("wav", base64.b64encode(audio_bytes).decode("ascii")))
        if protocol == "anthropic":
            if encoded_audios:
                raise ApiError(400, "LLM_AUDIO_UNSUPPORTED", "anthropic 协议不支持音频附件")
            content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
            content.extend({"type": "image", "source": {"type": "base64", "media_type": mime, "data": encoded}} for mime, encoded in encoded_images)
            return content
        content = [{"type": "text", "text": prompt}]
        content.extend({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}} for mime, encoded in encoded_images)
        content.extend({"type": "input_audio", "input_audio": {"data": encoded, "format": fmt}} for fmt, encoded in encoded_audios)
        return content

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        if ctx.existing_receipt is not None:
            if ctx.existing_receipt.state == ExternalReceiptState.COMPLETED and isinstance(ctx.existing_receipt.payload.get("outputs"), dict):
                return ProviderOutcome(status="completed", outputs=ctx.existing_receipt.payload["outputs"], external_id=ctx.existing_receipt.external_id)
            return _provider_failure("EXTERNAL_OUTCOME_UNKNOWN", "已有模型提交回执，禁止盲目重发", outcome_unknown=True)
        try:
            await self.validate_config(ctx.config)
        except ApiError as err:
            return _provider_failure(str(err.code), _safe_provider_message(err.message))
        primary_provider_id = str(ctx.config.get("providerId") or "default")
        primary_model_override = ctx.config.get("model")
        outcome = await self._execute_with_config(ctx, ctx.config)
        fallback_provider_id = str(ctx.config.get("fallbackProviderId") or "").strip()
        fallback_model = str(ctx.config.get("fallbackModel") or "").strip()
        can_fallback = bool(
            fallback_provider_id
            and (fallback_provider_id != primary_provider_id or (fallback_model and fallback_model != str(primary_model_override or "")))
        )
        if can_fallback and _should_try_fallback(outcome) and not ctx.cancel_event.is_set():
            log(
                "warn",
                "llm.fallback_used",
                stepId=ctx.step_id,
                primaryProviderId=primary_provider_id,
                fallbackProviderId=fallback_provider_id,
                errorCode=str(outcome.error_code or ""),
            )
            fallback_cfg = dict(ctx.config)
            fallback_cfg["providerId"] = fallback_provider_id
            if fallback_model:
                fallback_cfg["model"] = fallback_model
            else:
                fallback_cfg.pop("model", None)
            fallback_cfg.pop("fallbackProviderId", None)
            fallback_cfg.pop("fallbackModel", None)
            return await self._execute_with_config(ctx, fallback_cfg)
        return outcome

    async def _execute_with_config(self, ctx: ProviderContext, cfg: dict[str, Any]) -> ProviderOutcome:
        client = self._http
        owned_client = False
        request_allow_loopback = False
        try:
            base, protocol, token, model, allow_loopback = await self._provider_settings(cfg)
            from backend.core.config import is_loopback_host

            request_allow_loopback = bool(allow_loopback and is_loopback_host(urlsplit(base).hostname or ""))
            if request_allow_loopback:
                # A provider explicitly allowed to target loopback gets a dedicated
                # transport; the shared registry client keeps rejecting loopback.
                client = SafeHttpClient(allow_loopback_hosts=True, timeout_seconds=120.0)
                owned_client = True
            elif client is None and self._http_factory is not None:
                client = self._http_factory()
                owned_client = True
            if client is None:
                return _provider_failure("HTTP_CLIENT_UNAVAILABLE", "HTTP transport 未装配，无法调用直连模型")
            retries = int(cfg.get("retries", 0))
            mode = cfg.get("outputMode", "json")
            auto_continue_on_length = bool(cfg.get("autoContinueOnLength", False))
            declared_keys = [
                str(port["key"])
                for port in ctx.output_ports
                if isinstance(port, dict) and isinstance(port.get("key"), str)
            ]
            declared = set(declared_keys)
            json_schema = self._parse_json_schema_config(cfg.get("jsonSchema")) if mode == "json" else None
            system_parts = [
                part for part in (
                    str(cfg.get("systemPrompt") or ""),
                    str(cfg.get("_resolvedSkillText") or ""),
                ) if part
            ]
            user_prompt = self._render_template(str(cfg.get("promptTemplate") or "{{input.prompt}}"), ctx.inputs)
            if mode == "json" and "json" not in ("\n".join(system_parts) + "\n" + user_prompt).lower():
                if declared_keys:
                    system_parts.append(
                        f"请严格只输出一个合法的 JSON 对象（不要使用 Markdown 代码围栏或额外说明），顶层字段必须且仅包含：{', '.join(declared_keys)}。"
                    )
                else:
                    system_parts.append("请严格只输出一个合法的 JSON 对象（不要使用 Markdown 代码围栏或额外说明）。")

            user_content = await self._multimodal_content(ctx, user_prompt, protocol)
            active_response_format: dict[str, Any] | None = None
            stream_enabled = False
            if protocol == "anthropic":
                endpoint = base if base.endswith("/messages") else f"{base}/messages"
                headers = {"anthropic-version": "2023-06-01"}
                if token:
                    headers["x-api-key"] = token
                base_body: dict[str, Any] = {
                    "model": model,
                    "max_tokens": int(cfg.get("maxTokens") or 4096),
                    "messages": [{"role": "user", "content": user_content}],
                }
                if system_parts:
                    base_body["system"] = "\n\n".join(system_parts)
            else:
                endpoint = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
                headers = {"Authorization": f"Bearer {token}"} if token else {}
                messages: list[dict[str, Any]] = []
                if system_parts:
                    messages.append({"role": "system", "content": "\n\n".join(system_parts)})
                messages.append({"role": "user", "content": user_content})
                base_body = {"model": model, "messages": messages}
                if cfg.get("maxTokens") not in (None, ""):
                    base_body["max_tokens"] = int(cfg["maxTokens"])
                if mode == "json":
                    active_response_format = self._build_response_format(json_schema)
                if cfg.get("stream") is not False:
                    stream_enabled = True

            response = None
            data: dict[str, Any] = {}
            text = ""
            finish_reason = ""
            parsed_json_outputs: dict[str, Any] | None = None
            json_error: tuple[str, list[str], list[str]] | None = None
            prev_schema_sig: tuple[tuple[str, ...], tuple[str, ...]] | None = None
            repeated_schema_mismatch = False
            repair_messages: list[dict[str, str]] = []
            continuation_used = False
            stitched_prefix = ""

            attempt = 0
            while True:
                request_body = deepcopy(base_body)
                if repair_messages:
                    request_body["messages"] = list(request_body["messages"]) + repair_messages
                if protocol == "openai-chat" and active_response_format is not None:
                    request_body["response_format"] = active_response_format
                if protocol == "openai-chat" and stream_enabled:
                    request_body["stream"] = True

                while True:
                    response = await client.request(
                        "POST", endpoint, json_body=request_body, headers=headers,
                        cancel_event=ctx.cancel_event,
                        timeout_seconds=float(cfg.get("timeoutSeconds", 120)),
                        max_response_bytes=4 * 1024 * 1024, idempotent_retries=0,
                        allow_loopback=request_allow_loopback,
                    )
                    if (
                        protocol == "openai-chat"
                        and response.status_code in {400, 422}
                        and "response_format" in request_body
                    ):
                        if request_body["response_format"].get("type") == "json_schema":
                            active_response_format = {"type": "json_object"}
                            request_body["response_format"] = active_response_format
                            continue
                        active_response_format = None
                        request_body.pop("response_format", None)
                        continue
                    if (
                        protocol == "openai-chat"
                        and response.status_code in {400, 422}
                        and request_body.get("stream") is True
                    ):
                        stream_enabled = False
                        request_body.pop("stream", None)
                        continue
                    break

                if response.status_code in {408, 429, 500, 502, 503, 504, 524} and attempt < retries:
                    await asyncio.sleep(_parse_retry_after_seconds(response, attempt))
                    attempt += 1
                    continue
                if 200 <= response.status_code < 300:
                    parsed_response: Any = None
                    content_type = response.headers.get("content-type", "").lower()
                    raw_text = response.text or ""
                    if protocol == "openai-chat" and (
                        "text/event-stream" in content_type or raw_text.lstrip().startswith("data:")
                    ):
                        parsed_response = _parse_sse_openai_chat(raw_text)
                    else:
                        try:
                            parsed_response = response.json()
                        except ValueError:
                            parsed_response = None
                    if isinstance(parsed_response, dict):
                        data = parsed_response
                        text = self._message_text(data, protocol)
                        finish_reason = self._finish_reason(data, protocol)
                        if mode == "text":
                            if not text.strip() and attempt < retries:
                                await asyncio.sleep(0.25 * (attempt + 1))
                                attempt += 1
                                continue
                            break
                        combined_text = (stitched_prefix + text) if stitched_prefix else text
                        parsed, reason = self._extract_json_object(combined_text, declared)
                        if parsed is not None:
                            if not declared or set(parsed) == declared:
                                parsed_json_outputs = parsed
                                json_error = None
                                break
                            missing = sorted(declared - set(parsed))
                            extra = sorted(set(parsed) - declared)
                            json_error = ("schema_mismatch", missing, extra)
                            current_sig = (tuple(missing), tuple(extra))
                            if prev_schema_sig == current_sig:
                                repeated_schema_mismatch = True
                                break
                            prev_schema_sig = current_sig
                        else:
                            json_error = (reason, [], [])
                            prev_schema_sig = None
                        if (
                            auto_continue_on_length
                            and not continuation_used
                            and finish_reason in {"length", "max_tokens"}
                            and text.strip()
                        ):
                            continuation_used = True
                            stitched_prefix = text
                            repair_messages = [
                                {"role": "assistant", "content": text},
                                {
                                    "role": "user",
                                    "content": "上一次 JSON 输出因达到长度上限被截断。请紧接着上述末尾继续输出剩余 JSON 内容，不要重复已输出部分，不要添加 Markdown 围栏或额外解释。",
                                },
                            ]
                            continue
                        if attempt < retries and finish_reason not in {"length", "max_tokens"}:
                            _, err_msg = self._format_json_error(
                                json_error[0], finish_reason, combined_text, token,
                                missing=json_error[1], extra=json_error[2], expected=declared_keys,
                            )
                            fields_hint = f"顶层字段必须且仅包含：{', '.join(declared_keys)}。" if declared_keys else ""
                            repair_messages = [
                                {"role": "assistant", "content": (combined_text or "")[:2000] or "(empty)"},
                                {
                                    "role": "user",
                                    "content": f"上一次输出未通过校验（{err_msg}）。请重新输出：只返回一个合法的 JSON 对象，不要包含 Markdown 代码围栏或任何额外解释。{fields_hint}",
                                },
                            ]
                            stitched_prefix = ""
                            await asyncio.sleep(0.25 * (attempt + 1))
                            attempt += 1
                            continue
                break
            assert response is not None
            if not 200 <= response.status_code < 300:
                detail = ""
                try:
                    err_data = response.json()
                    err_obj = err_data.get("error") if isinstance(err_data, dict) else None
                    detail = str(err_obj.get("message") or "") if isinstance(err_obj, dict) else ""
                except ValueError:
                    pass
                message = f"直连模型返回 HTTP {response.status_code}"
                if detail:
                    message += ": " + _safe_provider_message(detail, token)
                return _provider_failure("LLM_HTTP_ERROR", message)
            if not data:
                return _provider_failure("LLM_INVALID_RESPONSE", "直连模型响应不是有效 JSON")
            if mode == "text":
                if not text.strip():
                    return _provider_failure("LLM_EMPTY_RESPONSE", "直连模型返回了空文本")
                ports = [port for port in ctx.output_ports if isinstance(port, dict) and port.get("type") in {"text", "string"}]
                if len(ports) != 1:
                    return _provider_failure("LLM_OUTPUT_PORT_INVALID", "text 模式要求恰好一个文本输出端口")
                outputs = {str(ports[0]["key"]): text}
            else:
                if parsed_json_outputs is None:
                    reason, missing, extra = json_error or ("invalid_json", [], [])
                    err_code, err_msg = self._format_json_error(
                        reason,
                        finish_reason,
                        text,
                        token,
                        missing=missing,
                        extra=extra,
                        expected=declared_keys,
                        repeated=repeated_schema_mismatch,
                    )
                    return _provider_failure(err_code, err_msg)
                outputs = parsed_json_outputs
            return ProviderOutcome(status="completed", outputs=outputs, external_id=str(data.get("id") or "") or None)
        except ExternalTransportError as err:
            return _provider_failure(err.code, _safe_provider_message(err.message), outcome_unknown=err.outcome_unknown)
        except ApiError as err:
            return _provider_failure(str(err.code), _safe_provider_message(err.message))
        except (OSError, ValueError, TypeError, httpx.HTTPError) as err:
            return _provider_failure("LLM_REQUEST_FAILED", _safe_provider_message(err))
        finally:
            if owned_client and client is not None:
                await client.aclose()
