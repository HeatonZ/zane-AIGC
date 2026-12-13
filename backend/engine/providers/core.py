"""Adapters for the 7 canonical CORE_CAPABILITY_IDS sharing unified SafeHttpClient & ResourceScheduler."""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from PIL import Image, UnidentifiedImageError

from backend.core.errors import ApiError
from backend.core.logging import log
from backend.engine.contracts import (
    ExternalReceiptState,
    GpuMode,
    ProviderContext,
    ProviderOutcome,
    ProviderRegistry,
)
from backend.engine.http_client import ExternalTransportError, SafeHttpClient
from backend.engine.tela_serve import TelaServeUnavailable

from .comfyui import ComfyUiProvider
from .video_postproc import (
    HOST_FILLED_PORTS as _VIDEO_POSTPROC_HOST_PORTS,
    REQUIRED_OUTPUT_PORTS as _VIDEO_POSTPROC_REQUIRED_PORTS,
    VideoPostprocessHost,
    parse_video_postproc_declaration,
)


MCP_PROTOCOL_VERSION = "2025-03-26"
_IMAGE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"RIFF", ".webp"),
    (b"BM", ".bmp"),
)
_TEMPLATE_RE = re.compile(r"\{\{\s*([a-zA-Z][a-zA-Z0-9_.]*)\s*\}\}")
_TASK_ID_RE = re.compile(r"(?:call\s+generation_result\s+with\s+id\s+)?['\"]?([A-Za-z0-9_.:-]{8,})['\"]?", re.IGNORECASE)
_PENDING_TEXT_RE = re.compile(r"queued|running|pending|still", re.IGNORECASE)


def _provider_failure(
    code: str, message: str, *, outcome_unknown: bool = False, external_id: str | None = None
) -> ProviderOutcome:
    return ProviderOutcome(
        status="failed",
        outputs={},
        external_id=external_id,
        outcome_unknown=outcome_unknown,
        error_code=code,
        error_message=message,
        receipt_state=ExternalReceiptState.UNKNOWN if outcome_unknown else ExternalReceiptState.FAILED,
    )


def _media_value(kind: str, filename: str, run_id: Any) -> dict[str, Any]:
    url = f"/api/v1/runs/{run_id}/media/{filename}"
    return {
        "kind": "media",
        "__zaneRuntime": "media",
        "mediaKind": kind,
        "items": [
            {
                "id": filename,
                "kind": kind,
                "locator": {"type": "url", "value": url},
                "filename": filename,
            }
        ],
    }


def _media_collection(kind: str, filenames: list[str], run_id: Any) -> dict[str, Any]:
    return {
        "kind": "media",
        "__zaneRuntime": "media",
        "mediaKind": kind,
        "items": [
            {
                "id": filename,
                "kind": kind,
                "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/{filename}"},
                "filename": filename,
            }
            for filename in filenames
        ],
    }


def _safe_provider_message(value: Any, token: str = "", limit: int = 400) -> str:
    text = str(value or "")
    if token and len(token) >= 4:
        text = text.replace(token, "[已隐藏]")
    text = re.sub(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", r"\1[已隐藏]", text, flags=re.IGNORECASE)
    return re.sub(r"[\0\r\n\t]+", " ", text)[:limit]


def _image_extension(data: bytes) -> str | None:
    for signature, extension in _IMAGE_SIGNATURES:
        if data.startswith(signature):
            if signature == b"RIFF" and data[8:12] != b"WEBP":
                continue
            return extension
    if len(data) >= 12 and data[4:12].startswith(b"ftyp"):
        return ".avif"
    return None


def _valid_tela_media(data: bytes, kind: str) -> bool:
    if not data or len(data) > 2_000_000_000:
        return False
    if kind == "image":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    return len(data) >= 12 and data[4:8] == b"ftyp"


def _json_pointer(value: Any, path: str) -> Any:
    if not path:
        return value
    cur = value
    for raw in path.lstrip("/").split("/"):
        if isinstance(cur, dict):
            cur = cur.get(raw)
        elif isinstance(cur, list):
            try:
                cur = cur[int(raw)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return cur


def _render_mcp_arguments(value: Any, inputs: dict[str, Any], depth: int = 0) -> Any:
    if depth > 32:
        raise ApiError(400, "INVALID_MCP_STEP_CONFIG", "MCP 工具参数模板嵌套过深")
    if isinstance(value, str):
        exact = _TEMPLATE_RE.fullmatch(value.strip())
        if exact:
            key = exact.group(1)
            if key not in inputs:
                raise ApiError(400, "INVALID_MCP_STEP_INPUT", f"MCP 工具参数缺少模板输入: {key}")
            return inputs[key]
        def replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in inputs:
                raise ApiError(400, "INVALID_MCP_STEP_INPUT", f"MCP 工具参数缺少模板输入: {key}")
            found = inputs[key]
            if found is None or isinstance(found, (dict, list)):
                raise ApiError(400, "INVALID_MCP_STEP_INPUT", f"MCP 参数模板输入必须是标量: {key}")
            return str(found)
        return _TEMPLATE_RE.sub(replace, value)
    if isinstance(value, list):
        return [_render_mcp_arguments(item, inputs, depth + 1) for item in value]
    if isinstance(value, dict):
        return {key: _render_mcp_arguments(item, inputs, depth + 1) for key, item in value.items()}
    return value


def _content_text(result: dict[str, Any]) -> str:
    texts: list[str] = []
    for item in result.get("content", []):
        if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
            texts.append(item["text"])
    return "\n".join(texts)


def _collect_image_candidates(result: dict[str, Any], image_paths: list[str]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    base = result.get("structuredContent")
    if not isinstance(base, dict):
        text = _content_text(result)
        try:
            parsed = json.loads(text) if text else {}
        except json.JSONDecodeError:
            parsed = {"text": text} if text else {}
        base = parsed if isinstance(parsed, dict) else {}
    for path_text in image_paths:
        value = _json_pointer(base, path_text)
        values = value if isinstance(value, list) else [value]
        for item in values:
            if isinstance(item, str):
                found.append({"value": item})
    for item in result.get("content", []):
        if not isinstance(item, dict):
            continue
        if str(item.get("type") or "") == "image" and item.get("data"):
            found.append({"data": str(item["data"]), "mimeType": item.get("mimeType")})
        if "resource_link" in str(item.get("type") or "") and item.get("uri"):
            found.append({"value": str(item["uri"])})
        if isinstance(item.get("resource"), dict):
            blob = item["resource"].get("blob")
            if blob:
                found.append({"data": str(blob), "mimeType": item["resource"].get("mimeType")})
    text = _content_text(result)
    for match in re.finditer(r"https?://[^\s\"'<>)}\]]+", text):
        candidate = match.group(0).rstrip(".,;:")
        if re.search(r"\.(?:png|jpe?g|webp|gif|avif|bmp)(?:[?#]|$)|/(?:image|images|media|files)/", candidate, re.IGNORECASE):
            found.append({"value": candidate})
    return found


def _extract_task_id(result: dict[str, Any], task_id_path: str) -> str | None:
    base = result.get("structuredContent")
    if not isinstance(base, dict):
        try:
            base = json.loads(_content_text(result))
        except json.JSONDecodeError:
            base = None
    value = _json_pointer(base, task_id_path) if task_id_path and isinstance(base, dict) else None
    if isinstance(value, (str, int)) and str(value).strip():
        return str(value).strip()[:200]
    if isinstance(base, dict):
        for key in ("taskId", "task_id", "id", "generationId"):
            found = base.get(key)
            if isinstance(found, (str, int)) and str(found).strip():
                return str(found).strip()[:200]
    match = _TASK_ID_RE.search(_content_text(result))
    return match.group(1) if match else None


@dataclass(frozen=True, slots=True)
class _McpCallResult:
    content: list[dict[str, Any]]
    structured_content: dict[str, Any] | None = None
    is_error: bool = False

    @property
    def as_result(self) -> dict[str, Any]:
        value: dict[str, Any] = {"content": self.content, "isError": self.is_error}
        if self.structured_content is not None:
            value["structuredContent"] = self.structured_content
        return value


class _McpStreamableHttpClient:
    """Small JSON-RPC Streamable HTTP client bounded to one configured endpoint."""

    def __init__(self, client: Any, url: str, token: str, timeout_seconds: float, cancel_event: asyncio.Event) -> None:
        self._client = client
        self._url = url
        self._token = token
        self._timeout = timeout_seconds
        self._cancel = cancel_event
        self._next_id = 1
        self._session_id = ""
        self._protocol = MCP_PROTOCOL_VERSION
        self._initialized = False

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self._initialized:
            headers["MCP-Protocol-Version"] = self._protocol
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    async def _request(self, method: str, params: dict[str, Any]) -> Any:
        request_id = self._next_id
        self._next_id += 1
        resp = await self._client.request(
            "POST",
            self._url,
            json_body={"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
            headers=self._headers(),
            cancel_event=self._cancel,
            allow_loopback=True,
        )
        session = resp.headers.get("mcp-session-id")
        if session:
            self._session_id = session
        if resp.status_code >= 400:
            log("warn", "mcp.rpc_failed", method=method, host=urlsplit(self._url).hostname or "", status=resp.status_code)
            raise ApiError(502, "MCP_HTTP_ERROR", f"MCP 服务返回 HTTP {resp.status_code}")
        content_type = resp.headers.get("content-type", "")
        try:
            if "text/event-stream" in content_type:
                payload = self._parse_sse_response(resp.text, request_id)
            else:
                payload = self._parse_json_response(resp.text, request_id)
        except ApiError as err:
            log("warn", "mcp.rpc_failed", method=method, host=urlsplit(self._url).hostname or "", code=str(err.code))
            raise
        if payload.get("error"):
            log(
                "warn",
                "mcp.rpc_failed",
                method=method,
                host=urlsplit(self._url).hostname or "",
                code="MCP_RPC_ERROR",
                rpcCode=payload["error"].get("code") if isinstance(payload["error"], dict) else None,
            )
            raise ApiError(502, "MCP_RPC_ERROR", _safe_provider_message(payload["error"].get("message"), self._token))
        return payload.get("result")

    @staticmethod
    def _parse_json_response(text: str, request_id: int) -> dict[str, Any]:
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ApiError(502, "MCP_PROTOCOL_ERROR", "MCP 服务返回了非 JSON 响应") from exc
        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items:
            if isinstance(item, dict) and item.get("id") == request_id:
                return item
        raise ApiError(502, "MCP_PROTOCOL_ERROR", "MCP 服务没有返回匹配的响应")

    @staticmethod
    def _parse_sse_response(text: str, request_id: int) -> dict[str, Any]:
        for block in re.split(r"\r?\n\r?\n", text):
            data = "\n".join(line[5:].strip() for line in block.splitlines() if line.startswith("data:"))
            try:
                parsed = json.loads(data)
            except json.JSONDecodeError:
                continue
            for item in parsed if isinstance(parsed, list) else [parsed]:
                if isinstance(item, dict) and item.get("id") == request_id:
                    return item
            if data == "[DONE]":
                break
        raise ApiError(502, "MCP_PROTOCOL_ERROR", "MCP SSE 没有返回匹配的响应")

    async def initialize(self) -> None:
        if self._initialized:
            return
        result = await self._request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "zane-backend-v2", "version": "1"},
            },
        )
        if isinstance(result, dict) and isinstance(result.get("protocolVersion"), str) and result["protocolVersion"].strip():
            self._protocol = result["protocolVersion"].strip()[:40]
        self._initialized = True
        await self.notify_initialized()

    async def notify_initialized(self) -> None:
        if self._cancel.is_set():
            raise asyncio.CancelledError("Run cancelled during MCP notification")
        response = await self._client.request(
            "POST",
            self._url,
            json_body={"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            headers=self._headers(),
            cancel_event=self._cancel,
            allow_loopback=True,
        )
        session = response.headers.get("mcp-session-id")
        if session:
            self._session_id = session
        if response.status_code >= 400:
            raise ApiError(502, "MCP_HTTP_ERROR", f"MCP 通知返回 HTTP {response.status_code}")

    async def close(self) -> None:
        if not self._session_id:
            return
        try:
            await self._client.request(
                "DELETE",
                self._url,
                headers=self._headers(),
                cancel_event=None,
                allow_loopback=True,
            )
        except Exception:
            pass
        self._session_id = ""
        self._initialized = False

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> _McpCallResult:
        await self.initialize()
        result = await self._request("tools/call", {"name": name, "arguments": arguments})
        if not isinstance(result, dict):
            raise ApiError(502, "MCP_PROTOCOL_ERROR", "MCP tools/call 没有返回结果对象")
        content = [item for item in result.get("content", []) if isinstance(item, dict)]
        structured = result.get("structuredContent") if isinstance(result.get("structuredContent"), dict) else None
        return _McpCallResult(content, structured, result.get("isError") is True)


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

    async def _provider_settings(self, config: dict[str, Any]) -> tuple[str, str, str, str]:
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
        if not base or not token or not model:
            raise ApiError(409, "LLM_PROVIDER_NOT_CONFIGURED", "直连模型提供商缺少地址、密钥或模型")
        if protocol not in {"openai-chat", "anthropic"}:
            raise ApiError(409, "LLM_PROVIDER_PROTOCOL_UNSUPPORTED", "直连模型提供商协议不受支持")
        return base, protocol, token, model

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
    def _render_template(template: str, inputs: dict[str, Any]) -> str:
        def replace(match: re.Match[str]) -> str:
            path = match.group(1)
            if path.startswith("input."):
                path = path[6:]
            value: Any = inputs
            for part in path.split("."):
                value = value.get(part) if isinstance(value, dict) else None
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
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise ApiError(502, "LLM_VIDEO_FRAME_EXTRACTION_FAILED", "视频抽帧失败或超时") from exc
            frames = [frame.read_bytes() for frame in sorted(Path(tmp).glob("frame-*.jpg"))]
            if proc.returncode != 0 or not frames:
                raise ApiError(400, "LLM_VIDEO_FRAME_EXTRACTION_FAILED", "视频无法解码或没有可用画面")
            return frames

    async def _multimodal_content(self, ctx: ProviderContext, prompt: str, protocol: str) -> list[dict[str, Any]] | str:
        image_values = [
            value for value in ctx.inputs.values()
            if isinstance(value, dict) and value.get("__zaneRuntime") == "media"
            and value.get("mediaKind") == "image" and isinstance(value.get("items"), list)
        ]
        video_values = [
            value for value in ctx.inputs.values()
            if isinstance(value, dict) and value.get("__zaneRuntime") == "media"
            and value.get("mediaKind") == "video" and isinstance(value.get("items"), list)
        ]
        if not image_values and not video_values:
            return prompt
        if self._artifacts_root is None:
            raise ApiError(503, "ARTIFACTS_UNAVAILABLE", "多模态附件归档目录未配置")
        root = self._artifacts_root.resolve()
        run_dir = (root / str(ctx.run_id)).resolve()
        if run_dir == root or not run_dir.is_relative_to(root):
            raise ApiError(400, "ARTIFACTS_UNAVAILABLE", "多模态附件归档路径越界")
        encoded_images: list[tuple[str, str]] = []
        total_bytes = 0
        for value in image_values:
            paths = TelaProvider._resolve_media_files(value, kind="image", run_dir=run_dir, max_items=16)
            for path in paths:
                try:
                    with Image.open(path) as source:
                        source.load()
                        image = source.convert("RGB")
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
            paths = TelaProvider._resolve_media_files(value, kind="video", run_dir=run_dir, max_items=4)
            for path in paths:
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
        if protocol == "anthropic":
            content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
            content.extend({"type": "image", "source": {"type": "base64", "media_type": mime, "data": encoded}} for mime, encoded in encoded_images)
            return content
        content = [{"type": "text", "text": prompt}]
        content.extend({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}} for mime, encoded in encoded_images)
        return content

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        if ctx.existing_receipt is not None:
            if ctx.existing_receipt.state == ExternalReceiptState.COMPLETED and isinstance(ctx.existing_receipt.payload.get("outputs"), dict):
                return ProviderOutcome(status="completed", outputs=ctx.existing_receipt.payload["outputs"], external_id=ctx.existing_receipt.external_id)
            return _provider_failure("EXTERNAL_OUTCOME_UNKNOWN", "已有模型提交回执，禁止盲目重发", outcome_unknown=True)
        client = self._http
        owned_client = False
        try:
            await self.validate_config(ctx.config)
            if client is None and self._http_factory is not None:
                client = self._http_factory()
                owned_client = True
            if client is None:
                return _provider_failure("HTTP_CLIENT_UNAVAILABLE", "HTTP transport 未装配，无法调用直连模型")
            base, protocol, token, model = await self._provider_settings(ctx.config)
            if protocol == "anthropic":
                endpoint = base if base.endswith("/messages") else f"{base}/messages"
                headers = {"x-api-key": token, "anthropic-version": "2023-06-01"}
                system_parts = [str(ctx.config.get("systemPrompt") or "")]
                skill = str(ctx.config.get("_resolvedSkillText") or "")
                if skill:
                    system_parts.append(skill)
                user_prompt = self._render_template(str(ctx.config.get("promptTemplate") or "{{input.prompt}}"), ctx.inputs)
                body: dict[str, Any] = {"model": model, "max_tokens": int(ctx.config.get("maxTokens") or 4096), "messages": [{"role": "user", "content": await self._multimodal_content(ctx, user_prompt, protocol)}]}
                if any(system_parts):
                    body["system"] = "\n\n".join(part for part in system_parts if part)
            else:
                endpoint = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
                headers = {"Authorization": f"Bearer {token}"}
                messages: list[dict[str, str]] = []
                system_parts = [str(ctx.config.get("systemPrompt") or ""), str(ctx.config.get("_resolvedSkillText") or "")]
                if any(system_parts):
                    messages.append({"role": "system", "content": "\n\n".join(part for part in system_parts if part)})
                user_prompt = self._render_template(str(ctx.config.get("promptTemplate") or "{{input.prompt}}"), ctx.inputs)
                messages.append({"role": "user", "content": await self._multimodal_content(ctx, user_prompt, protocol)})
                body = {"model": model, "messages": messages}
            retries = int(ctx.config.get("retries", 0))
            mode = ctx.config.get("outputMode", "json")
            response = None
            data: dict[str, Any] = {}
            text = ""
            for attempt in range(retries + 1):
                response = await client.request("POST", endpoint, json_body=body, headers=headers, cancel_event=ctx.cancel_event, timeout_seconds=float(ctx.config.get("timeoutSeconds", 120)), max_response_bytes=4 * 1024 * 1024, idempotent_retries=0)
                if response.status_code in {408, 429, 500, 502, 503, 504, 524} and attempt < retries:
                    await asyncio.sleep(0.25 * (attempt + 1))
                    continue
                if 200 <= response.status_code < 300:
                    try:
                        parsed_response = response.json()
                    except ValueError:
                        parsed_response = None
                    if isinstance(parsed_response, dict):
                        data = parsed_response
                        text = self._message_text(data, protocol)
                        if mode == "text" and not text.strip() and attempt < retries:
                            await asyncio.sleep(0.25 * (attempt + 1))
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
                try:
                    parsed = json.loads(text)
                except (ValueError, TypeError):
                    return _provider_failure("LLM_OUTPUT_PARSE_FAILED", "直连模型输出不是有效 JSON")
                if not isinstance(parsed, dict):
                    return _provider_failure("LLM_OUTPUT_PARSE_FAILED", "JSON 模式要求对象输出")
                declared = {str(port["key"]) for port in ctx.output_ports if isinstance(port, dict) and isinstance(port.get("key"), str)}
                if declared and set(parsed) != declared:
                    return _provider_failure("LLM_OUTPUT_SCHEMA_MISMATCH", "JSON 输出字段必须与声明的输出端口完全一致")
                outputs = parsed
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


class HttpRequestProvider:
    capability_id = "core.http_request"
    gpu_mode: GpuMode = "none"
    external_receipt_required = True

    def __init__(
        self, http_client: SafeHttpClient | None = None, *, artifacts_root: Path | None = None,
        http_client_factory: Callable[[], SafeHttpClient] | None = None,
    ) -> None:
        self._http = http_client
        self._http_factory = http_client_factory
        self._artifacts_root = artifacts_root

    async def validate_config(self, config: dict[str, Any]) -> None:
        url = config.get("url")
        parts = urlsplit(url) if isinstance(url, str) else None
        if parts is None or parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password or parts.fragment:
            raise ApiError(400, "INVALID_HTTP_REQUEST_CONFIG", "url 必须为无凭据的 http(s) 地址")
        from urllib.parse import parse_qsl
        if any(re.search(r"key|token|secret|password|auth", key, re.IGNORECASE) for key, _ in parse_qsl(parts.query)):
            raise ApiError(400, "INVALID_HTTP_REQUEST_CONFIG", "URL 不允许敏感鉴权参数")
        if str(config.get("method") or "POST").upper() not in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"}:
            raise ApiError(400, "INVALID_HTTP_REQUEST_CONFIG", "HTTP method 无效")
        if config.get("bodyFormat", "json") not in {"json", "multipart"}:
            raise ApiError(400, "INVALID_HTTP_REQUEST_CONFIG", "bodyFormat 必须为 json 或 multipart")
        timeout = config.get("timeoutSeconds", 30)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 600:
            raise ApiError(400, "INVALID_HTTP_REQUEST_CONFIG", "timeoutSeconds 必须为 1–600 秒")
        headers = config.get("headers", {})
        if not isinstance(headers, dict) or any(
            not isinstance(k, str) or not re.fullmatch(r"[A-Za-z0-9-]+", k) or not isinstance(v, str)
            or re.search(r"[\r\n\0]", v) or re.search(r"authorization|cookie|key|token|secret|host|content-length", k, re.IGNORECASE)
            for k, v in headers.items()
        ):
            raise ApiError(400, "INVALID_HTTP_REQUEST_CONFIG", "headers 不允许手填鉴权或传输控制头")
        env = config.get("apiKeyEnv", "")
        if not isinstance(env, str) or (env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env)):
            raise ApiError(400, "INVALID_HTTP_REQUEST_CONFIG", "apiKeyEnv 必须为环境变量名")
        header, prefix = config.get("apiKeyHeader", "Authorization"), config.get("apiKeyPrefix", "Bearer ")
        if not isinstance(header, str) or not re.fullmatch(r"[A-Za-z0-9-]+", header) or header.lower() in {"host", "cookie", "content-length", "content-type"}:
            raise ApiError(400, "INVALID_HTTP_REQUEST_CONFIG", "apiKeyHeader 无效")
        if not isinstance(prefix, str) or re.search(r"[\r\n\0]", prefix):
            raise ApiError(400, "INVALID_HTTP_REQUEST_CONFIG", "apiKeyPrefix 无效")
        spec = config.get("responseImages")
        if spec is not None:
            if not isinstance(spec, dict) or not isinstance(spec.get("path", ""), str) or not isinstance(spec.get("base64Field"), str) or not spec["base64Field"]:
                raise ApiError(400, "INVALID_HTTP_REQUEST_CONFIG", "responseImages 必须声明 path 与 base64Field")
            count = spec.get("expectedCount")
            if count is not None and (isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 16):
                raise ApiError(400, "INVALID_HTTP_REQUEST_CONFIG", "expectedCount 必须为 1–16")
        mappings = config.get("multipartImages", [])
        if not isinstance(mappings, list) or any(
            not isinstance(m, dict) or not isinstance(m.get("inputKey"), str) or not m["inputKey"]
            or not isinstance(m.get("fieldName"), str) or not re.fullmatch(r"[A-Za-z0-9_\[\]-]+", m["fieldName"])
            for m in mappings
        ):
            raise ApiError(400, "INVALID_HTTP_REQUEST_CONFIG", "multipartImages 映射无效")
        if config.get("multipartLocalFiles"):
            raise ApiError(400, "HTTP_REQUEST_MEDIA_UNSUPPORTED", "HTTP 图片仅支持本次运行归档文件")

    @staticmethod
    def _render(value: Any, inputs: dict[str, Any], depth: int = 0) -> Any:
        if depth > 32:
            raise ApiError(400, "INVALID_HTTP_REQUEST_INPUT", "HTTP 模板嵌套过深")
        if isinstance(value, str):
            def lookup(match: re.Match[str]) -> Any:
                key = match.group(1)
                if key not in inputs:
                    raise ApiError(400, "INVALID_HTTP_REQUEST_INPUT", f"HTTP 模板缺少输入: {key}")
                return inputs[key]
            exact = _TEMPLATE_RE.fullmatch(value.strip())
            if exact:
                return lookup(exact)
            def replace(match: re.Match[str]) -> str:
                found = lookup(match)
                if isinstance(found, (dict, list)) or found is None:
                    raise ApiError(400, "INVALID_HTTP_REQUEST_INPUT", "HTTP 文本模板输入必须为标量")
                return str(found)
            return _TEMPLATE_RE.sub(replace, value)
        if isinstance(value, dict):
            return {key: HttpRequestProvider._render(item, inputs, depth + 1) for key, item in value.items()}
        if isinstance(value, list):
            return [HttpRequestProvider._render(item, inputs, depth + 1) for item in value]
        return value

    def _run_dir(self, ctx: ProviderContext) -> Path:
        if self._artifacts_root is None:
            raise ApiError(503, "ARTIFACTS_UNAVAILABLE", "运行归档目录未配置")
        root = self._artifacts_root.resolve()
        target = (root / str(ctx.run_id)).resolve()
        if target == root or not target.is_relative_to(root):
            raise ApiError(400, "ARTIFACTS_UNAVAILABLE", "运行归档目录越界")
        return target

    @staticmethod
    def _validate_image(data: bytes) -> str:
        extension = _image_extension(data)
        if not data or len(data) > 20 * 1024 * 1024 or extension is None:
            raise ApiError(502, "INVALID_THIRD_PARTY_IMAGE", "图片为空、超过 20MB 或格式不受支持")
        try:
            with Image.open(BytesIO(data)) as image:
                image.verify()
            with Image.open(BytesIO(data)) as image:
                image.load()
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
            raise ApiError(502, "INVALID_THIRD_PARTY_IMAGE", "图片内容损坏或尺寸超限") from exc
        return extension

    def _multipart_files(self, ctx: ProviderContext) -> list[tuple[str, tuple[str, bytes, str]]]:
        run_dir = self._run_dir(ctx)
        files: list[tuple[str, tuple[str, bytes, str]]] = []
        total = 0
        from backend.core.media import detect_media_mime_type
        for mapping in ctx.config.get("multipartImages", []):
            paths = TelaProvider._resolve_media_files(ctx.inputs.get(mapping["inputKey"]), kind="image", run_dir=run_dir, max_items=16)
            for path in paths:
                if len(files) >= 16 or path.stat().st_size > 20 * 1024 * 1024:
                    raise ApiError(400, "HTTP_REQUEST_MEDIA_UNSUPPORTED", "上传图片超过 16 张或单张 20MB")
                data = path.read_bytes()
                total += len(data)
                if total > 64 * 1024 * 1024:
                    raise ApiError(400, "HTTP_REQUEST_MEDIA_UNSUPPORTED", "上传图片总大小超过 64MB")
                extension = self._validate_image(data)
                if extension not in {".png", ".jpg", ".webp"}:
                    raise ApiError(400, "HTTP_REQUEST_MEDIA_UNSUPPORTED", "上传仅支持 PNG/JPEG/WebP")
                files.append((mapping["fieldName"], (path.name, data, detect_media_mime_type(None, extension))))
        return files

    def _archive_images(self, ctx: ProviderContext, response: Any, spec: dict[str, Any]) -> dict[str, Any]:
        path = str(spec.get("path") or "").replace(".", "/")
        candidates = _json_pointer(response, path)
        if not isinstance(candidates, list) or not 1 <= len(candidates) <= 16 or (
            spec.get("expectedCount") is not None and len(candidates) != spec["expectedCount"]
        ):
            raise ApiError(502, "INVALID_THIRD_PARTY_IMAGE", "响应图片数组为空或数量不符")
        decoded: list[tuple[bytes, str]] = []
        total = 0
        for item in candidates:
            if ctx.cancel_event.is_set():
                raise asyncio.CancelledError("Run cancelled during HTTP image archival")
            encoded = item.get(spec["base64Field"]) if isinstance(item, dict) else None
            if not isinstance(encoded, str) or len(encoded) > ((20 * 1024 * 1024 + 2) // 3) * 4:
                raise ApiError(502, "INVALID_THIRD_PARTY_IMAGE", "响应缺少有界 base64 图片")
            try:
                data = base64.b64decode(encoded, validate=True)
            except ValueError as exc:
                raise ApiError(502, "INVALID_THIRD_PARTY_IMAGE", "响应图片 base64 无效") from exc
            total += len(data)
            if total > 64 * 1024 * 1024:
                raise ApiError(502, "INVALID_THIRD_PARTY_IMAGE", "响应图片总大小超过 64MB")
            decoded.append((data, self._validate_image(data)))
        media_dir = self._run_dir(ctx) / "outputs" / "media"
        # Resolve the final directory too: never follow a pre-existing escaping symlink.
        if not media_dir.resolve().is_relative_to(self._run_dir(ctx).resolve()):
            raise ApiError(400, "ARTIFACTS_UNAVAILABLE", "运行媒体目录越界")
        media_dir.mkdir(parents=True, exist_ok=True)
        filenames: list[str] = []
        try:
            for index, (data, extension) in enumerate(decoded):
                filename = f"{uuid4().hex}{extension}"
                temporary = media_dir / f".{filename}.tmp"
                try:
                    temporary.write_bytes(data)
                    temporary.replace(media_dir / filename)
                finally:
                    temporary.unlink(missing_ok=True)
                filenames.append(filename)
                candidates[index][spec["base64Field"]] = {"omitted": True, "decoded_to_images": True, "outputKey": "images", "index": index}
        except BaseException:
            for filename in filenames:
                (media_dir / filename).unlink(missing_ok=True)
            raise
        return _media_collection("image", filenames, ctx.run_id)

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        if ctx.existing_receipt is not None:
            # This synchronous endpoint cannot poll a task ID. Only persisted outputs are reusable.
            receipt = ctx.existing_receipt
            if receipt.state == ExternalReceiptState.COMPLETED and isinstance(receipt.payload.get("outputs"), dict):
                return ProviderOutcome(status="completed", outputs=receipt.payload["outputs"], external_id=receipt.external_id)
            return _provider_failure("EXTERNAL_OUTCOME_UNKNOWN", "已有 HTTP 提交回执，禁止盲目重发", outcome_unknown=True)
        client = self._http
        owned_client = False
        token = ""
        try:
            await self.validate_config(ctx.config)
            if client is None and self._http_factory is not None:
                client = self._http_factory()
                owned_client = True
            if client is None:
                return _provider_failure("HTTP_CLIENT_UNAVAILABLE", "HTTP transport 未装配，无法发送请求")
            headers = dict(ctx.config.get("headers") or {})
            env = ctx.config.get("apiKeyEnv")
            if env:
                token = os.environ.get(env, "")
                if not token or re.search(r"[\r\n\0]", token):
                    raise ApiError(409, "HTTP_API_KEY_UNAVAILABLE", "第三方 API 密钥环境变量不可用")
                headers[ctx.config.get("apiKeyHeader", "Authorization")] = ctx.config.get("apiKeyPrefix", "Bearer ") + token
            body = self._render(ctx.config.get("bodyTemplate", ctx.inputs), ctx.inputs)
            if len(json.dumps(body, ensure_ascii=False).encode("utf-8")) > 256 * 1024:
                raise ApiError(400, "INVALID_HTTP_REQUEST_INPUT", "HTTP 文本正文超过 256KB")
            multipart = ctx.config.get("bodyFormat", "json") == "multipart"
            form = None
            files = None
            if multipart:
                if not isinstance(body, dict) or any(isinstance(v, (list, dict)) or v is None for v in body.values()):
                    raise ApiError(400, "INVALID_HTTP_REQUEST_INPUT", "multipart 表单必须为标量字段")
                form = {str(k): str(v).lower() if isinstance(v, bool) else str(v) for k, v in body.items()}
                files = self._multipart_files(ctx)
                if not files:
                    raise ApiError(400, "HTTP_REQUEST_MEDIA_UNSUPPORTED", "multipart 请求没有本次运行归档图片")
            spec = ctx.config.get("responseImages")
            if spec is not None:
                self._run_dir(ctx)
            method = str(ctx.config.get("method") or "POST").upper()
            response = await client.request(
                method, ctx.config["url"], json_body=body if not multipart and method not in {"GET", "HEAD"} else None,
                headers=headers, form_data=form, files=files, timeout_seconds=float(ctx.config.get("timeoutSeconds", 30)),
                max_response_bytes=(64 if spec is not None else 4) * 1024 * 1024,
                cancel_event=ctx.cancel_event, idempotent_retries=0,
            )
            if not 200 <= response.status_code < 300:
                detail = ""
                try:
                    error_body = response.json()
                    error = error_body.get("error") if isinstance(error_body, dict) else None
                    detail = error.get("message", "") if isinstance(error, dict) else ""
                except ValueError:
                    pass
                message = f"第三方服务返回 HTTP {response.status_code}"
                if isinstance(detail, str) and detail:
                    message += ": " + _safe_provider_message(detail, token, 500)
                return _provider_failure("THIRD_PARTY_HTTP_ERROR", message)
            outputs: dict[str, Any] = {"statusCode": response.status_code}
            if spec is not None:
                try:
                    parsed = response.json()
                except ValueError as exc:
                    raise ApiError(502, "INVALID_THIRD_PARTY_IMAGE", "图片响应不是有效 JSON") from exc
                outputs["images"] = self._archive_images(ctx, parsed, spec)
                outputs["response"] = parsed
                outputs["body"] = json.dumps(parsed, ensure_ascii=False)
            else:
                outputs["body"] = _safe_provider_message(response.text, token, 4 * 1024 * 1024)
                try:
                    outputs["response"] = json.loads(outputs["body"])
                except ValueError:
                    outputs["response"] = outputs["body"]
            return ProviderOutcome(status="completed", outputs=outputs)
        except ExternalTransportError as err:
            return _provider_failure(err.code, _safe_provider_message(err.message, token), outcome_unknown=err.outcome_unknown)
        except ApiError as err:
            return _provider_failure(str(err.code), _safe_provider_message(err.message, token))
        except (OSError, ValueError, TypeError, httpx.HTTPError) as err:
            return _provider_failure("HTTP_REQUEST_FAILED", _safe_provider_message(err, token))
        finally:
            if owned_client and client is not None:
                await client.aclose()


class McpToolProvider:
    capability_id = "core.mcp_tool"
    gpu_mode: GpuMode = "none"
    external_receipt_required = True

    def __init__(
        self,
        *,
        settings_repo: Any | None = None,
        artifacts_root: Path | None = None,
        http_client: Any | None = None,
        http_client_factory: Callable[[], Any] | None = None,
        image_downloader: Callable[..., Awaitable[bytes]] | None = None,
        poll_interval_seconds: int = 2,
        poll_timeout_seconds: int = 600,
    ) -> None:
        self._settings = settings_repo
        self._artifacts_root = artifacts_root
        self._http = http_client
        self._http_factory = http_client_factory
        self._image_downloader = image_downloader
        self._poll_interval = max(1, min(30, int(poll_interval_seconds)))
        self._poll_timeout = max(30, min(1800, int(poll_timeout_seconds)))

    async def validate_config(self, config: dict[str, Any]) -> None:
        if not str(config.get("connectionId") or "").strip():
            raise ApiError(400, "INVALID_MCP_STEP_CONFIG", "core.mcp_tool 必须配置 connectionId")
        if not str(config.get("toolName") or "").strip():
            raise ApiError(400, "INVALID_MCP_STEP_CONFIG", "core.mcp_tool 必须配置 toolName")
        if str(config.get("toolName")).lower() == "generate_video":
            raise ApiError(400, "MCP_VIDEO_UNSUPPORTED", "core.mcp_tool 当前不支持视频归档")

    async def _connection(self, config: dict[str, Any]) -> dict[str, Any]:
        if self._settings is None:
            raise ApiError(503, "MCP_SERVER_NOT_CONFIGURED", "MCP 设置仓库未装配")
        server_id = str(config["connectionId"]).strip().lower()
        row = await self._settings.get(f"mcp-server:{server_id}")
        if row is None or not isinstance(row.value, dict):
            raise ApiError(404, "MCP_SERVER_NOT_FOUND", "MCP 服务不存在")
        value = row.value
        if not value.get("enabled", True):
            raise ApiError(409, "MCP_SERVER_DISABLED", "MCP 服务已禁用")
        token_env = str(value.get("tokenEnv") or "")
        token = os.environ.get(token_env, "") if token_env else ""
        if token_env and not token:
            raise ApiError(409, "MCP_TOKEN_UNAVAILABLE", "MCP 令牌环境变量不可用")
        expected_revision = config.get("connectionRevision")
        if expected_revision is not None and int(row.revision) != int(expected_revision):
            raise ApiError(409, "MCP_CONNECTION_REVISION_CHANGED", "MCP 服务配置已变化")
        tools = value.get("tools") if isinstance(value.get("tools"), list) else []
        tool_names = {
            name
            for item in tools
            if isinstance(name := (item if isinstance(item, str) else item.get("name") if isinstance(item, dict) else None), str)
            and name
        }
        tool_name = str(config["toolName"])
        if tools and tool_name not in tool_names:
            raise ApiError(400, "MCP_TOOL_NOT_DISCOVERED", "MCP 工具未在最近一次发现中登记")
        url = str(value.get("url") or "")
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
            raise ApiError(400, "INVALID_MCP_URL", "MCP 服务 URL 必须为无凭据、无查询串的 http(s) 地址")
        from backend.core.config import is_loopback_host
        from backend.core.security import validate_public_http_url

        if not is_loopback_host(parts.hostname):
            validate_public_http_url(url)
        return {
            "serverId": server_id,
            "url": url.rstrip("/"),
            "token": token,
            "tools": tools,
            "revision": int(row.revision),
        }

    def _client(self, connection: dict[str, Any], ctx: ProviderContext) -> _McpStreamableHttpClient:
        client = self._http
        if client is None and self._http_factory is not None:
            client = self._http_factory()
        if client is None:
            host = urlsplit(str(connection["url"])).hostname or ""
            from backend.core.config import is_loopback_host
            from backend.core.security import validate_public_http_url

            if not is_loopback_host(host):
                validate_public_http_url(str(connection["url"]))
            client = SafeHttpClient(allow_loopback_hosts=True, timeout_seconds=60.0)
        return _McpStreamableHttpClient(client, str(connection["url"]), str(connection["token"]), 60.0, ctx.cancel_event)

    def _run_dir(self, ctx: ProviderContext) -> Path:
        if self._artifacts_root is None:
            raise ApiError(503, "ARTIFACTS_UNAVAILABLE", "运行归档目录未配置")
        root = self._artifacts_root.resolve()
        target = (root / str(ctx.run_id)).resolve()
        if target == root or not target.is_relative_to(root):
            raise ApiError(500, "ARTIFACTS_UNAVAILABLE", "运行归档目录越界")
        target.mkdir(parents=True, exist_ok=True)
        return target

    @staticmethod
    def _write_marker(path: Path, value: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
        try:
            temporary.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    async def _poll_task(
        self,
        client: _McpStreamableHttpClient,
        task_id: str,
        ctx: ProviderContext,
        *,
        task_result_tool: str,
        task_id_argument: str,
        poll_timeout_seconds: int,
        poll_interval_seconds: int,
        image_paths: list[str],
    ) -> _McpCallResult:
        deadline = asyncio.get_running_loop().time() + poll_timeout_seconds
        while True:
            if ctx.cancel_event.is_set():
                raise asyncio.CancelledError("Run cancelled during MCP task polling")
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                log(
                    "warn",
                    "mcp.task_timeout",
                    stepId=ctx.step_id,
                    itemKey=ctx.item_key,
                    taskId=task_id,
                    pollTimeoutSeconds=poll_timeout_seconds,
                )
                raise ApiError(504, "MCP_TASK_TIMEOUT", "MCP 异步任务等待超时；续跑会继续查询同一任务")
            try:
                await asyncio.wait_for(ctx.cancel_event.wait(), timeout=min(poll_interval_seconds, remaining))
                raise asyncio.CancelledError("Run cancelled during MCP task polling")
            except asyncio.TimeoutError:
                pass
            result = await client.call_tool(task_result_tool, {task_id_argument: task_id})
            text = _content_text(result.as_result)
            status = ""
            structured = result.structured_content or {}
            if isinstance(structured.get("status"), str):
                status = structured["status"].strip().lower()
            if result.is_error:
                if status in {"queued", "running", "pending"} or _PENDING_TEXT_RE.search(text):
                    continue
                raise ApiError(502, "MCP_TASK_RESULT_UNAVAILABLE", _safe_provider_message(text or "MCP 任务结果不可用"))
            if status in {"queued", "running", "pending", "processing"}:
                continue
            if _collect_image_candidates(result.as_result, image_paths):
                return result
            if status in {"completed", "complete", "succeeded", "success", "failed", "error"}:
                return result
            if text and not _PENDING_TEXT_RE.search(text):
                return result

    async def _download_image(self, url: str, *, connection: dict[str, Any], cancel_event: asyncio.Event, allowed_hosts: list[str]) -> bytes:
        parsed = urlsplit(url)
        base = urlsplit(str(connection["url"]))
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
            raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 图片地址无效")
        host = parsed.netloc.lower()
        allowed = {base.netloc.lower(), *(str(item).strip().lower() for item in allowed_hosts)}
        if host not in allowed:
            raise ApiError(502, "MCP_IMAGE_HOST_NOT_ALLOWED", "MCP 结果图片地址不在服务同源或 imageHosts 白名单内")
        client = self._http
        if client is None and self._http_factory is not None:
            client = self._http_factory()
        if client is None:
            client = SafeHttpClient(allow_loopback_hosts=True, timeout_seconds=60.0)
        response = await client.request(
            "GET",
            url,
            cancel_event=cancel_event,
            allow_loopback=True,
            idempotent_retries=1,
        )
        if response.status_code >= 400:
            raise ApiError(502, "MCP_IMAGE_INVALID", f"下载 MCP 图片失败：HTTP {response.status_code}")
        length = response.headers.get("content-length")
        if length and length.isdigit() and int(length) > 20 * 1024 * 1024:
            raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 图片超过 20MB")
        data = response.content
        if not data or len(data) > 20 * 1024 * 1024:
            raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 图片为空或超过 20MB")
        if not _image_extension(data):
            raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 图片格式不受支持")
        return data

    async def _archive_images(
        self, ctx: ProviderContext, result: _McpCallResult, connection: dict[str, Any], image_paths: list[str], image_hosts: list[str]
    ) -> dict[str, Any] | None:
        candidates = _collect_image_candidates(result.as_result, image_paths)
        if not candidates:
            return None
        if len(candidates) > 16:
            raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 图片结果超过 16 张限制")
        media_dir = self._run_dir(ctx) / "outputs" / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        seen: set[bytes] = set()
        files: list[str] = []
        total_size = 0
        for candidate in candidates:
            if ctx.cancel_event.is_set():
                raise asyncio.CancelledError("Run cancelled during MCP image archival")
            if "data" in candidate:
                data = base64.b64decode(candidate["data"], validate=True)
            else:
                url = str(candidate["value"])
                if url.startswith("data:image/"):
                    header, _, encoded = url.partition(",")
                    data = base64.b64decode(encoded, validate=True) if ";base64" in header else encoded.encode("utf-8")
                elif url.startswith(("http://", "https://")):
                    if self._image_downloader is not None:
                        data = await self._image_downloader(
                            url,
                            connection=connection,
                            cancel_event=ctx.cancel_event,
                            allowed_hosts=image_hosts,
                        )
                    else:
                        data = await self._download_image(url, connection=connection, cancel_event=ctx.cancel_event, allowed_hosts=image_hosts)
                else:
                    continue
            if not data or len(data) > 20 * 1024 * 1024:
                raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 图片为空或超过 20MB")
            total_size += len(data)
            if total_size > 64 * 1024 * 1024:
                raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 图片总大小超过 64MB")
            digest = sha256(data).digest()
            if digest in seen:
                continue
            seen.add(digest)
            extension = _image_extension(data)
            if extension is None:
                raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 图片格式不受支持")
            filename = f"{uuid4().hex}{extension}"
            temporary = media_dir / f".{filename}.{secrets.token_hex(6)}.tmp"
            try:
                temporary.write_bytes(data)
                temporary.replace(media_dir / filename)
            except OSError as exc:
                # Archival failure loses billable output; it must be visible in the log.
                log(
                    "error",
                    "archive.failed",
                    stepId=ctx.step_id,
                    itemKey=ctx.item_key,
                    mediaDir=str(media_dir),
                    bytes=len(data),
                    errorType=type(exc).__name__,
                )
                raise
            finally:
                temporary.unlink(missing_ok=True)
            files.append(filename)
        if not files:
            return None
        return _media_collection("image", files, ctx.run_id)

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        task_id: str | None = None
        submitted = False
        client: _McpStreamableHttpClient | None = None
        connection: dict[str, Any] = {}
        marker_path: Path | None = None
        try:
            await self.validate_config(ctx.config)
            connection = await self._connection(ctx.config)
            client = self._client(connection, ctx)
            marker_id = re.sub(r"[^A-Za-z0-9_.-]", "_", ctx.step_id)[:80] or "step"
            item_hash = sha256(ctx.item_key.encode("utf-8")).hexdigest()[:16]
            marker_path = self._run_dir(ctx) / "mcp" / f"{marker_id}-{item_hash}.json"
            existing: dict[str, Any] | None = None
            if marker_path.is_file():
                try:
                    loaded = json.loads(marker_path.read_text(encoding="utf-8"))
                    existing = loaded if isinstance(loaded, dict) else None
                except (OSError, json.JSONDecodeError):
                    return _provider_failure("MCP_SUBMIT_UNCERTAIN", "MCP 提交标记损坏，禁止重发", outcome_unknown=True)

            tool_name = str(ctx.config["toolName"])
            arguments = ctx.config.get("arguments") or {}
            if not isinstance(arguments, dict):
                raise ApiError(400, "INVALID_MCP_STEP_CONFIG", "MCP arguments 必须是对象")
            args = _render_mcp_arguments(arguments, ctx.inputs)
            if not isinstance(args, dict):
                raise ApiError(400, "INVALID_MCP_STEP_CONFIG", "MCP arguments 必须是对象")
            image_paths = [str(item) for item in (ctx.config.get("imagePaths") or []) if isinstance(item, str)]
            image_hosts = [str(item).strip() for item in (ctx.config.get("imageHosts") or []) if isinstance(item, str)]
            existing_receipt = ctx.existing_receipt
            result: _McpCallResult | None = None

            if existing_receipt is not None:
                if existing and existing.get("status") == "completed":
                    outputs = existing.get("outputs")
                    if isinstance(outputs, dict):
                        return ProviderOutcome(status="completed", outputs=outputs, external_id=existing.get("taskId") or existing_receipt.external_id)
                task_id = existing_receipt.external_id or (str(existing.get("taskId")) if existing and existing.get("taskId") else None)
                if not task_id:
                    return _provider_failure("MCP_SUBMIT_UNCERTAIN", "MCP 提交结果未知且没有任务 ID，禁止重发", outcome_unknown=True)
                submitted = True
                result = await self._poll_task(
                    client,
                    task_id,
                    ctx,
                    task_result_tool=str(ctx.config.get("taskResultTool") or "generation_result"),
                    task_id_argument=str(ctx.config.get("taskIdArgument") or "id"),
                    poll_timeout_seconds=max(30, min(1800, int(ctx.config.get("pollTimeoutSeconds") or self._poll_timeout))),
                    poll_interval_seconds=max(1, min(30, int(ctx.config.get("pollIntervalSeconds") or self._poll_interval))),
                    image_paths=image_paths,
                )
            elif existing and existing.get("status") == "completed":
                outputs = existing.get("outputs")
                return ProviderOutcome(status="completed", outputs=outputs if isinstance(outputs, dict) else {}, external_id=existing.get("taskId"))
            elif existing and existing.get("status") == "submitted" and existing.get("taskId"):
                task_id = str(existing["taskId"])
                submitted = True
                result = await self._poll_task(
                    client,
                    task_id,
                    ctx,
                    task_result_tool=str(ctx.config.get("taskResultTool") or "generation_result"),
                    task_id_argument=str(ctx.config.get("taskIdArgument") or "id"),
                    poll_timeout_seconds=max(30, min(1800, int(ctx.config.get("pollTimeoutSeconds") or self._poll_timeout))),
                    poll_interval_seconds=max(1, min(30, int(ctx.config.get("pollIntervalSeconds") or self._poll_interval))),
                    image_paths=image_paths,
                )
            elif existing:
                return _provider_failure("MCP_SUBMIT_UNCERTAIN", "MCP 上次提交状态未知，禁止重发", outcome_unknown=True)
            else:
                self._write_marker(marker_path, {"status": "submitting", "toolName": tool_name})
                submitted = True
                result = await client.call_tool(tool_name, args)
                if result.is_error:
                    self._write_marker(marker_path, {"status": "failed", "toolName": tool_name})
                    return _provider_failure("MCP_TOOL_ERROR", _safe_provider_message(_content_text(result.as_result), connection["token"]))
                if str(ctx.config.get("asyncMode", "auto")) != "none":
                    task_id = _extract_task_id(result.as_result, str(ctx.config.get("taskIdPath") or ""))
                if task_id:
                    self._write_marker(marker_path, {"status": "submitted", "taskId": task_id, "toolName": tool_name})
                    result = await self._poll_task(
                        client,
                        task_id,
                        ctx,
                        task_result_tool=str(ctx.config.get("taskResultTool") or "generation_result"),
                        task_id_argument=str(ctx.config.get("taskIdArgument") or "id"),
                        poll_timeout_seconds=max(30, min(1800, int(ctx.config.get("pollTimeoutSeconds") or self._poll_timeout))),
                        poll_interval_seconds=max(1, min(30, int(ctx.config.get("pollIntervalSeconds") or self._poll_interval))),
                        image_paths=image_paths,
                    )

            if result is None:
                return _provider_failure("MCP_PROTOCOL_ERROR", "MCP 没有返回生成结果", outcome_unknown=submitted)
            if result.is_error:
                return _provider_failure("MCP_TASK_RESULT_UNAVAILABLE", "MCP 任务结果不可用", outcome_unknown=submitted)
            images = await self._archive_images(ctx, result, connection, image_paths, image_hosts)
            text = _content_text(result.as_result)
            raw_result: Any = result.structured_content
            if raw_result is None:
                try:
                    raw_result = json.loads(text) if text.strip() else {"text": ""}
                except json.JSONDecodeError:
                    raw_result = {"text": text}
            if len(json.dumps(raw_result, ensure_ascii=False).encode("utf-8")) > 1_000_000:
                raise ApiError(502, "MCP_RESULT_TOO_LARGE", "MCP 工具结果超过 1MB")
            outputs: dict[str, Any] = {"result": raw_result, "text": text[:1_000_000]}
            if images is not None:
                outputs["images"] = images
            if task_id:
                outputs["task"] = {"tool": tool_name, "taskId": task_id, "resultTool": str(ctx.config.get("taskResultTool") or "generation_result")}
            self._write_marker(marker_path, {"status": "completed", "taskId": task_id, "outputs": outputs})
            return ProviderOutcome(status="completed", outputs=outputs, external_id=task_id)
        except ExternalTransportError as err:
            unknown = err.outcome_unknown or submitted
            return ProviderOutcome(
                status="failed",
                external_id=task_id,
                outcome_unknown=unknown,
                error_code=err.code,
                error_message=_safe_provider_message(err.message, str(connection.get("token") or "")),
                receipt_state=ExternalReceiptState.UNKNOWN if unknown else ExternalReceiptState.FAILED,
            )
        except ApiError as err:
            if task_id:
                return ProviderOutcome(
                    status="submitted",
                    external_id=task_id,
                    error_code=str(err.code),
                    error_message=_safe_provider_message(err.message, str(connection.get("token") or "")),
                    receipt_state=ExternalReceiptState.SUBMITTED,
                )
            return _provider_failure(
                str(err.code),
                _safe_provider_message(err.message, str(connection.get("token") or "")),
                outcome_unknown=submitted,
            )
        except (ValueError, OSError, httpx.HTTPError) as err:
            return _provider_failure(
                "MCP_PROVIDER_FAILED",
                _safe_provider_message(err, str(connection.get("token") or "")),
                outcome_unknown=submitted,
            )
        finally:
            if client is not None:
                await client.close()


class TelaProvider:
    capability_id = "core.tela"
    gpu_mode: GpuMode = "exclusive"
    external_receipt_required = True

    def __init__(
        self,
        *,
        settings_repo: Any | None = None,
        artifacts_root: Path | None = None,
        command_runner: Callable[..., Awaitable[tuple[int, bytes, bytes]]] | None = None,
        serve_manager: Any | None = None,
    ) -> None:
        self._settings = settings_repo
        self._artifacts_root = artifacts_root
        self._runner = command_runner or self._default_runner
        self._serve_manager = serve_manager

    async def validate_config(self, config: dict[str, Any]) -> None:
        role = str(config.get("role") or "fl2va")
        if role not in {"image", "fl2va", "ref2va"}:
            raise ApiError(400, "TELA_INVALID_CONFIG", "Tela role 无效")

    @staticmethod
    async def _default_runner(command: list[str], *, timeout_seconds: float, cancel_event: asyncio.Event, cwd: Path) -> tuple[int, bytes, bytes]:
        allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "HOME", "LANG", "LC_ALL", "TELA_MODELS"}
        env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
        env["TELA_MODELS"] = str(cwd)
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tela-process")
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        try:
            communicate_task = asyncio.get_running_loop().run_in_executor(executor, process.communicate)
            cancelled_task = asyncio.create_task(cancel_event.wait())
            try:
                done, _pending = await asyncio.wait(
                    {communicate_task, cancelled_task},
                    timeout=timeout_seconds,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if communicate_task not in done:
                    error = ApiError(504, "TELA_PROCESS_TIMEOUT", "Tela CLI 执行超时") if cancelled_task not in done else ApiError(409, "RUN_CANCELLED", "Tela 任务已取消")
                    raise error
                stdout, stderr = communicate_task.result()
                return process.returncode or 0, stdout or b"", (stderr or b"")[-8192:]
            finally:
                for task in (communicate_task, cancelled_task):
                    if not task.done():
                        task.cancel()
                if communicate_task.done() and not communicate_task.cancelled() and not communicate_task.exception():
                    communicate_task.result()
                await asyncio.gather(communicate_task, cancelled_task, return_exceptions=True)
        finally:
            try:
                if process.poll() is None:
                    process.kill()
                try:
                    await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(executor, process.wait), timeout=2)
                except asyncio.TimeoutError:
                    pass
            finally:
                for stream in (process.stdin, process.stdout, process.stderr):
                    if stream is not None:
                        stream.close()
                executor.shutdown(wait=False, cancel_futures=True)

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
            flags.extend(["--lora", f"{lora_path}:{float(lora.get('strength') or 1)}"])
        else:
            flags.extend(["--lora", "none"])
        return flags

    @staticmethod
    def _media_items(value: Any) -> list[Any]:
        if value is None or value == "":
            return []
        if isinstance(value, dict) and isinstance(value.get("items"), list):
            return list(value["items"])
        if isinstance(value, list):
            return value
        return [value]

    @classmethod
    def _resolve_media_files(cls, value: Any, *, kind: str, run_dir: Path, max_items: int) -> list[Path]:
        items = cls._media_items(value)
        if len(items) > max_items:
            raise ApiError(400, "TELA_INVALID_INPUT", f"Tela {kind} 媒体数量超限")
        files: list[Path] = []
        allowed_roots = [(run_dir / "inputs" / "files").resolve(), (run_dir / "outputs" / "media").resolve()]
        for item in items:
            candidate: str | None = None
            item_kind = kind
            if isinstance(item, str):
                candidate = item
            elif isinstance(item, dict):
                item_kind = str(item.get("kind") or item.get("mediaKind") or kind)
                locator = item.get("locator") if isinstance(item.get("locator"), dict) else item
                locator_type = locator.get("type") if isinstance(locator, dict) else None
                if locator_type == "path" and isinstance(locator.get("value"), str):
                    candidate = locator["value"]
                elif locator_type == "url" and isinstance(locator.get("value"), str):
                    match = re.fullmatch(r"/api/(?:v1|workflows)/runs/([^/]+)/media/([A-Za-z0-9_.-]+)", locator["value"])
                    if match and match.group(1) == run_dir.name:
                        candidate = str(run_dir / "outputs" / "media" / match.group(2))
                elif isinstance(item.get("path"), str):
                    candidate = item["path"]
                elif isinstance(item.get("url"), str):
                    candidate = item["url"]
            if item_kind != kind or not candidate or not Path(candidate).is_absolute():
                raise ApiError(400, "TELA_INVALID_INPUT", f"Tela {kind} 需要本次运行已归档的 {kind} 媒体")
            resolved = Path(candidate).resolve()
            if not any(resolved.is_relative_to(root) for root in allowed_roots) or not resolved.is_file():
                raise ApiError(400, "TELA_INVALID_INPUT", f"Tela {kind} 媒体不在本次运行归档目录内")
            files.append(resolved)
        return files

    @staticmethod
    def _step_option_arguments(config: dict[str, Any]) -> list[str]:
        option_flags = {
            "sampler": "sampler",
            "steps": "steps",
            "cfg": "cfg",
            "shift": "shift",
            "spark": "spark",
            "stepCache": "step-cache",
            "stepCacheThreshold": "step-cache-thresh",
            "windowFrames": "window-frames",
            "windowOverlap": "window-overlap",
            "windowBlend": "window-blend",
            "refTokens": "ref-tokens",
            "refCache": "ref-cache",
        }
        args: list[str] = []
        for key, flag in option_flags.items():
            value = config.get(key)
            if value is not None:
                args.extend([f"--{flag}", ("on" if value else "off") if isinstance(value, bool) else str(value)])
        quant = config.get("attnQuant")
        if quant:
            args.extend(["--quant", f"attn={quant}"])
        knots = config.get("knots")
        if isinstance(knots, list) and knots:
            args.extend(["--knots", ",".join(str(value) for value in knots)])
        return args

    def _write_tela_marker(self, path: Path, value: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
        try:
            temporary.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        submitted = False
        slot = sha256(json.dumps([ctx.step_id, ctx.item_key], ensure_ascii=False).encode("utf-8")).hexdigest()[:32]
        try:
            await self.validate_config(ctx.config)
            role = str(ctx.config.get("role") or "fl2va")
            settings = await self._settings_snapshot()
            exe = Path(str(settings.get("executablePath") or "")).resolve()
            models = Path(str(settings.get("modelsPath") or "")).resolve()
            if not exe.is_file() or not models.is_dir():
                raise ApiError(409, "TELA_NOT_CONFIGURED", "Tela 可执行文件或模型目录无效")
            model_args = self._model_arguments(settings, role, models)
            kind = "image" if role == "image" else "video"
            # 请求验证及幂等回执检查完成前，不启动或切换 GPU 模型。
            serve = self._serve_manager if bool(settings.get("serveEnabled")) else None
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
            shots = ctx.inputs.get("shots")
            has_shots = shots is not None and shots != "" and shots != []
            if bool(prompt.strip()) == bool(has_shots):
                raise ApiError(400, "TELA_INVALID_INPUT", "Tela 必须提供 prompt 或 shots，且不能同时提供")
            if has_shots:
                if role == "image" or not isinstance(shots, list) or not 1 <= len(shots) <= 60:
                    raise ApiError(400, "TELA_INVALID_INPUT", "Tela shots 仅支持视频角色且必须包含 1 到 60 个镜头")
                total_seconds = 0.0
                for shot in shots:
                    if not isinstance(shot, dict) or not isinstance(shot.get("prompt"), str) or not shot["prompt"].strip() or "\0" in shot["prompt"]:
                        raise ApiError(400, "TELA_INVALID_INPUT", "Tela shot 需要非空 prompt")
                    seconds = shot.get("seconds")
                    if not isinstance(seconds, (int, float)) or seconds < 1 or seconds > 30:
                        raise ApiError(400, "TELA_INVALID_INPUT", "Tela shot seconds 必须位于 1 到 30 秒之间")
                    total_seconds += float(seconds)
                if total_seconds > 300:
                    raise ApiError(400, "TELA_INVALID_INPUT", "Tela shots 总时长不能超过 300 秒")

            references = self._resolve_media_files(ctx.inputs.get("references"), kind="image", run_dir=run_dir, max_items=9)
            guides = self._resolve_media_files(ctx.inputs.get("guide"), kind="video", run_dir=run_dir, max_items=1)
            sounds = self._resolve_media_files(ctx.inputs.get("audio_input"), kind="audio", run_dir=run_dir, max_items=1)
            audio_refs = self._resolve_media_files(ctx.inputs.get("audio_reference"), kind="audio", run_dir=run_dir, max_items=1)
            first_frames = self._resolve_media_files(ctx.inputs.get("first_frame"), kind="image", run_dir=run_dir, max_items=1)
            last_frames = self._resolve_media_files(ctx.inputs.get("last_frame"), kind="image", run_dir=run_dir, max_items=1)
            prompt_neg = ctx.inputs.get("prompt_neg")
            prompt_neg = str(prompt_neg) if isinstance(prompt_neg, str) else ""
            seed = ctx.inputs.get("seed")
            size = ctx.inputs.get("size")
            frames = ctx.inputs.get("frames")
            audio = ctx.inputs.get("audio")
            if (kind == "image" and (guides or sounds or audio_refs or first_frames or last_frames or (frames is not None and frames != 1) or (audio is not None and audio != "none"))) or \
                (kind == "video" and frames is not None and (not isinstance(frames, int) or frames < 5 or frames > 10000)) or \
                (role == "fl2va" and (references or guides or audio_refs)) or (role == "ref2va" and (first_frames or last_frames)) or \
                (audio == "forced" and not guides and not sounds) or (sounds and audio != "forced") or \
                (audio_refs and audio is not None and audio != "generate"):
                raise ApiError(400, "TELA_INVALID_INPUT", "Tela 帧数、角色与媒体组合不匹配")
            if has_shots and (prompt_neg or seed is not None or frames is not None or audio is not None or any((references, guides, sounds, audio_refs, first_frames, last_frames))):
                raise ApiError(400, "TELA_INVALID_INPUT", "Tela shots 不支持额外参数或媒体输入")

            request_payload = {
                "settings": settings,
                "role": role,
                "config": ctx.config,
                "inputs": ctx.inputs,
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
                        return ProviderOutcome(status="completed", outputs={"result": _media_value(kind, filename, ctx.run_id)}, external_id=f"tela:{slot}")
                return _provider_failure("TELA_OUTCOME_UNKNOWN", "Tela 已存在未确认的提交，禁止重复渲染", outcome_unknown=True)
            if ctx.existing_receipt is not None:
                return _provider_failure("TELA_OUTCOME_UNKNOWN", "Tela 外部回执存在但归档提交标记缺失，禁止重复渲染", outcome_unknown=True)

            with tempfile.TemporaryDirectory(prefix=f"tela-{slot[:8]}-", dir=str(run_dir)) as scratch:
                temp_dir = Path(scratch)
                prompt_file = temp_dir / "prompt.txt"
                shots_file = temp_dir / "storyboard.json"
                negative_file = temp_dir / "negative.txt"
                temporary = temp_dir / filename
                if prompt.strip():
                    prompt_file.write_text(prompt, encoding="utf-8")
                if has_shots:
                    shots_file.write_text(json.dumps({"shots": shots}, ensure_ascii=False), encoding="utf-8")
                if prompt_neg:
                    negative_file.write_text(prompt_neg, encoding="utf-8")
                args = [
                    str(exe), "render", "--models", str(models), *model_args,
                    "--device", str(int(settings.get("device") or 0)),
                    "--vram-budget", str(ctx.config.get("vramBudget") or settings.get("vramBudget") or "auto"),
                    "--preview", "off",
                ]
                if has_shots:
                    args.extend(["--shots", f"@{shots_file}"])
                else:
                    args.extend(["--prompt", f"@{prompt_file}"])
                args.extend(["-o", str(temporary)])
                if prompt_neg:
                    args.extend(["--prompt-neg", f"@{negative_file}"])
                if seed is not None:
                    if not isinstance(seed, int) or seed < -1:
                        raise ApiError(400, "TELA_INVALID_INPUT", "Tela seed 必须是大于等于 -1 的整数")
                    args.extend(["--seed", str(seed)])
                if size is not None:
                    args.extend(["--size", str(size)])
                if frames is not None or kind == "image":
                    args.extend(["--frames", str(frames if frames is not None else 1)])
                if sounds:
                    args.extend(["--audio", str(sounds[0])])
                elif audio is not None or kind == "image":
                    args.extend(["--audio", str(audio if audio is not None else "none")])
                reference_size = f":{float(ctx.config.get('referenceMegapixels') or 1)}mp"
                for path in references:
                    args.extend(["--ref", f"{path}{reference_size}"])
                if guides:
                    args.extend(["--ref", str(guides[0])])
                if audio_refs:
                    args.extend(["--ref", str(audio_refs[0])])
                if first_frames:
                    args.extend(["--first-frame", str(first_frames[0])])
                if last_frames:
                    args.extend(["--last-frame", str(last_frames[0])])
                args.extend(self._step_option_arguments(ctx.config))
                timeout = min(int(settings.get("timeoutMinutes") or 30), int(ctx.config.get("timeoutMinutes") or settings.get("timeoutMinutes") or 30)) * 60
                served = False
                # serve 只服务纯 prompt（+ 选项）的请求。以下情况显式保持 one-shot，绝不静默丢输入：
                #  - shots：HTTP 分镜契约未确认；
                #  - 视频缺 frames：HTTP 默认帧数未实测；
                #  - 任何本地参考媒体（references/guide/audio/first/last frame）：serve 拒绝本地路径，
                #    且当前未实测参考上传契约，发送后失败会 outcome_unknown 无法回退，故发送前就排除。
                has_local_refs = bool(references or guides or sounds or audio_refs or first_frames or last_frames)
                if has_shots or has_local_refs or (kind == "video" and frames is None):
                    serve = None
                if serve is not None:
                    startup = {model_args[i][2:]: model_args[i + 1] for i in range(0, len(model_args), 2)}
                    checkpoint = startup.pop("checkpoint")
                    startup.update({"device": int(settings.get("device") or 0),
                                    "vram-budget": str(ctx.config.get("vramBudget") or settings.get("vramBudget") or "auto")})
                    step_args = self._step_option_arguments(ctx.config)
                    options = []
                    for i in range(0, len(step_args), 2):
                        flag, value = step_args[i][2:], step_args[i + 1]
                        # 0.5.19 HttpPolicy::deny: quant 必须是启动参数，纳入签名。
                        if flag == "quant":
                            startup[flag] = value
                        else:
                            options.append(f"{flag}={value}")
                    try:
                        await serve.ensure_started(executable=exe, models=models, checkpoint=checkpoint,
                                                   preset=str(settings.get("servePreset") or "") or None,
                                                   startup_options=startup, cancel_event=ctx.cancel_event)
                    except TelaServeUnavailable as err:
                        if err.code == "RUN_CANCELLED":
                            return _provider_failure("RUN_CANCELLED", err.message)
                        log("warn", "provider.tela.serve_fallback", reason=_safe_provider_message(err))
                        serve = None
                    except (OSError, ValueError, TypeError) as err:
                        log("warn", "provider.tela.serve_fallback", reason=_safe_provider_message(err))
                        serve = None
                if serve is not None:
                    fields: dict[str, Any] = {"options": options}
                    for key, value in (("prompt_neg", prompt_neg or None), ("seed", seed), ("size", size),
                                       ("frames", frames if frames is not None else (1 if kind == "image" else None))):
                        if value is not None:
                            fields[key] = value
                    refs = [f"{path}{reference_size}" for path in references]
                    refs.extend(str(path) for path in (*guides, *audio_refs, *sounds))
                    if refs:
                        fields["refs"] = refs
                    if first_frames:
                        fields["first_frame"] = str(first_frames[0])
                    if last_frames:
                        fields["last_frame"] = str(last_frames[0])
                    if sounds:
                        fields["audio"] = "forced"
                    elif audio is not None or kind == "image":
                        fields["audio"] = audio if audio is not None else "none"
                    idle_seconds = settings.get("serveIdleFreeSeconds")
                    self._write_tela_marker(marker_path, {"version": 1, "state": "submitting", "request": request_hash})
                    submitted = True
                    try:
                        render = serve.render_image if kind == "image" else serve.render_video
                        data = await render(
                            prompt, fields=fields, timeout_seconds=timeout, cancel_event=ctx.cancel_event,
                            idle_seconds=int(idle_seconds) if idle_seconds is not None else 1800,
                        )
                    except TelaServeUnavailable as serve_err:
                        if serve_err.sent or serve_err.outcome_unknown:
                            # 请求可能已被 tela 接收：保留 submitting 回执，禁止自动重放。
                            return _provider_failure(
                                "TELA_SERVE_OUTCOME_UNKNOWN", _safe_provider_message(serve_err),
                                outcome_unknown=True, external_id=f"tela:{slot}",
                            )
                        marker_path.unlink(missing_ok=True)
                        submitted = False
                        log("warn", "provider.tela.serve_fallback", errorType=type(serve_err).__name__, reason=_safe_provider_message(serve_err))
                    else:
                        if not _valid_tela_media(data, kind):
                            return _provider_failure(
                                "TELA_INVALID_OUTPUT", "Tela serve 未生成有效 PNG 或 MP4",
                                outcome_unknown=True, external_id=f"tela:{slot}",
                            )
                        digest = sha256(data).hexdigest()
                        temporary.write_bytes(data)
                        temporary.replace(output_file)
                        served = True
                if not served:
                    if self._serve_manager is not None:
                        await self._serve_manager.yield_gpu()
                    self._write_tela_marker(marker_path, {"version": 1, "state": "submitting", "request": request_hash})
                    submitted = True
                    code, _stdout, stderr = await self._runner(args, timeout_seconds=timeout, cancel_event=ctx.cancel_event, cwd=models)
                    if code != 0:
                        raise ApiError(502, "TELA_RENDER_FAILED", _safe_provider_message(stderr.decode("utf-8", "replace")))
                    data = temporary.read_bytes()
                    if not _valid_tela_media(data, kind):
                        raise ApiError(502, "TELA_INVALID_OUTPUT", "Tela 未生成有效的 PNG 或 MP4")
                    digest = sha256(data).hexdigest()
                    temporary.replace(output_file)
            self._write_tela_marker(
                marker_path,
                {"version": 1, "state": "completed", "request": request_hash, "filename": filename, "sha256": digest, "size": len(data)},
            )
            return ProviderOutcome(
                status="completed",
                outputs={"result": _media_value(kind, filename, ctx.run_id)},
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


class QwenTtsProvider:
    capability_id = "core.qwen_tts"
    gpu_mode: GpuMode = "exclusive"
    external_receipt_required = False

    async def validate_config(self, config: dict[str, Any]) -> None:
        pass

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        return _provider_failure("QWEN_TTS_NOT_IMPLEMENTED", "Qwen TTS 能力尚未实现，无法生成音频")


class CodeWorkerProvider:
    """Adapter hosting inline code execution via isolated restricted Bun JS Worker.

    A step that declares the `video_postprocess` host operation still runs its
    sandbox code to produce the plan, but the host then owns both media stages
    and fills the `interpolated`/`upscaled` ports itself.
    """

    capability_id = "core.code"
    gpu_mode: GpuMode = "none"
    external_receipt_required = False

    def __init__(
        self,
        runner: Callable[[ProviderContext], Awaitable[ProviderOutcome]] | None = None,
        *,
        js_worker: Any | None = None,
        video_postprocess: VideoPostprocessHost | None = None,
    ) -> None:
        self._runner = runner
        self._js_worker = js_worker
        self._video_postprocess = video_postprocess

    def gpu_mode_for(self, config: dict[str, Any]) -> GpuMode:
        """RelayVSR x2 inference must hold the exclusive GPU lock even though the
        sandbox itself is CPU-only; a malformed declaration stays on the CPU pool
        and fails validation before any process starts."""
        try:
            declaration = parse_video_postproc_declaration(config.get("videoPostprocess"))
        except ApiError:
            return self.gpu_mode
        return "exclusive" if declaration is not None else self.gpu_mode

    async def validate_config(self, config: dict[str, Any]) -> None:
        # Rejects a malformed declaration before the step reaches the GPU queue.
        parse_video_postproc_declaration(config.get("videoPostprocess"))
        if self._js_worker is not None:
            code = config.get("code")
            if not isinstance(code, str) or not code.strip():
                raise ApiError(400, "INVALID_CODE_CONFIG", "core.code 必须提供非空 JavaScript 代码体")

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        try:
            declaration = parse_video_postproc_declaration(ctx.config.get("videoPostprocess"))
        except ApiError as err:
            return _provider_failure(str(err.code), str(err.message))
        if declaration is not None:
            return await self._execute_video_postprocess(ctx, declaration)
        if self._runner is not None:
            return await self._runner(ctx)
        if self._js_worker is not None and isinstance(ctx.config.get("code"), str):
            from backend.js_worker.client import JsWorkerError

            try:
                return ProviderOutcome(status="completed", outputs=await self._invoke_code(ctx))
            except JsWorkerError as werr:
                return ProviderOutcome(
                    status="failed",
                    outcome_unknown=False,
                    error_code=werr.code,
                    error_message=werr.message,
                )
        return _provider_failure("CODE_WORKER_UNAVAILABLE", "JS worker 未装配，无法执行代码步骤")

    async def _execute_video_postprocess(self, ctx: ProviderContext, declaration: dict[str, Any]) -> ProviderOutcome:
        from backend.js_worker.client import JsWorkerError

        if declaration.get("version") != 2:
            return _provider_failure(
                "VIDEO_POSTPROC_VALIDATION_BLOCKED",
                "旧 v1 RelayVSR 计划因本机蓝屏事件永久停用；请显式迁移到 v2 RelayVSR",
            )
        ports = {
            str(port.get("key")): str(port.get("type"))
            for port in ctx.output_ports
            if isinstance(port, dict) and port.get("key")
        }
        for key, expected in _VIDEO_POSTPROC_REQUIRED_PORTS:
            if ports.get(key) != expected:
                return _provider_failure(
                    "INVALID_CODE_CONFIG",
                    f"video_postprocess 需要声明 {key}（{expected}）输出端口",
                )
        if self._js_worker is None or not isinstance(ctx.config.get("code"), str):
            return _provider_failure("CODE_WORKER_UNAVAILABLE", "JS worker 未装配，无法执行代码步骤")
        if self._video_postprocess is None:
            return _provider_failure("VIDEO_POSTPROC_NOT_CONFIGURED", "视频后处理宿主未装配")
        try:
            outputs = await self._invoke_code(ctx)
            if "plan" not in outputs:
                raise JsWorkerError("INVALID_CODE_OUTPUT", "video_postprocess 代码必须返回 plan")
            interpolated, upscaled = await self._video_postprocess.execute(ctx, declaration, outputs["plan"])
        except JsWorkerError as werr:
            return ProviderOutcome(
                status="failed",
                outcome_unknown=False,
                error_code=werr.code,
                error_message=werr.message,
            )
        except TelaServeUnavailable as err:
            return _provider_failure(err.code, err.message, outcome_unknown=err.outcome_unknown)
        except ApiError as err:
            return _provider_failure(str(err.code), str(err.message))
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as err:
            return _provider_failure("VIDEO_POSTPROC_PROCESS_FAILED", _safe_provider_message(err))
        outputs["interpolated"] = interpolated
        outputs["upscaled"] = upscaled
        return ProviderOutcome(status="completed", outputs=outputs)

    async def _invoke_code(self, ctx: ProviderContext) -> dict[str, Any]:
        """Run the sandbox and normalize its media selections back into runtime media."""
        from backend.js_worker.client import JsWorkerError

        fa_cfg = ctx.config.get("fileAccess") if isinstance(ctx.config.get("fileAccess"), dict) else {}
        le_cfg = ctx.config.get("localExport") if isinstance(ctx.config.get("localExport"), dict) else {}
        raw_timeout = int(ctx.config.get("timeoutMs") or 5000)
        clamped_ms = max(200, min(60000, raw_timeout))
        media_by_filename: dict[str, tuple[str, dict[str, Any]]] = {}
        worker_inputs = dict(ctx.inputs)
        for key, value in ctx.inputs.items():
            if not isinstance(value, dict) or value.get("__zaneRuntime") != "media" or not isinstance(value.get("items"), list):
                continue
            names: list[str] = []
            for item in value["items"]:
                if isinstance(item, dict) and isinstance(item.get("filename"), str):
                    names.append(item["filename"])
                    media_by_filename[item["filename"]] = (str(value.get("mediaKind") or item.get("kind")), item)
            # Legacy code selects/reorders filename arrays, never arbitrary host paths.
            worker_inputs[key] = names
        res = await self._js_worker.invoke(
            "eval_code",
            {
                "code": ctx.config["code"],
                "inputs": worker_inputs,
                "timeoutMs": clamped_ms,
                "fileAccessEnabled": bool(fa_cfg.get("enabled")),
                "localExportEnabled": bool(le_cfg.get("enabled")),
                "localExportPlanKey": str(le_cfg.get("planKey") or "exportPlan"),
            },
            timeout_seconds=(clamped_ms / 1000.0) + 3.0,
            cancel_event=ctx.cancel_event,
        )
        outputs = dict(res.get("outputs") or {})
        media_ports = {
            port["key"]: str(port["type"]).removesuffix("_list")
            for port in ctx.output_ports if isinstance(port, dict) and port.get("key")
            and port.get("type") in {"image_list", "video_list", "audio_list"}
        }
        for key, value in list(outputs.items()):
            kind = media_ports.get(key)
            selected = value.get("items") if isinstance(value, dict) and value.get("__zaneRuntime") == "media" else value
            if not isinstance(selected, list):
                if kind:
                    raise JsWorkerError("INVALID_CODE_OUTPUT", "媒体输出必须为已声明输入的文件名数组")
                continue
            names = [item.get("filename") if isinstance(item, dict) else item for item in selected]
            if kind is None and names and all(isinstance(name, str) and name in media_by_filename for name in names):
                kinds = {media_by_filename[name][0] for name in names}
                if len(kinds) == 1:
                    kind = next(iter(kinds))
            if kind is None:
                continue
            if any(not isinstance(name, str) or name not in media_by_filename or media_by_filename[name][0] != kind for name in names):
                raise JsWorkerError("INVALID_CODE_OUTPUT", "媒体输出引用未授权的文件或媒体类型不符")
            outputs[key] = {
                "kind": "media", "__zaneRuntime": "media", "mediaKind": kind,
                "items": [media_by_filename[name][1] for name in names],
            }
        # interpolated/upscaled are host-filled ports, so the sandbox never owes them.
        for key in media_ports:
            if key not in outputs and key not in _VIDEO_POSTPROC_HOST_PORTS:
                raise JsWorkerError("INVALID_CODE_OUTPUT", "缺少声明的媒体输出")
        return outputs


def build_default_provider_registry(
    http_client: SafeHttpClient | None = None,
    *,
    js_worker: Any | None = None,
    settings_repo: Any | None = None,
    artifacts_root: Path | None = None,
    http_client_factory: Callable[[], SafeHttpClient] | None = None,
    tela_serve_manager: Any | None = None,
) -> ProviderRegistry:
    """Register all 7 canonical core capabilities into a ProviderRegistry."""
    reg = ProviderRegistry()
    reg.register(ComfyUiProvider(
        http_client,
        settings_repo=settings_repo,
        artifacts_root=artifacts_root,
        http_client_factory=http_client_factory,
    ))
    reg.register(DirectLlmProvider(
        http_client,
        settings_repo=settings_repo,
        http_client_factory=http_client_factory,
        artifacts_root=artifacts_root,
    ))
    reg.register(HttpRequestProvider(http_client, artifacts_root=artifacts_root, http_client_factory=http_client_factory))
    reg.register(McpToolProvider(settings_repo=settings_repo, artifacts_root=artifacts_root))
    reg.register(TelaProvider(settings_repo=settings_repo, artifacts_root=artifacts_root, serve_manager=tela_serve_manager))
    reg.register(QwenTtsProvider())
    reg.register(
        CodeWorkerProvider(
            js_worker=js_worker,
            video_postprocess=VideoPostprocessHost(
                settings_repo=settings_repo,
                artifacts_root=artifacts_root,
                command_runner=TelaProvider._default_runner,
                serve_manager=tela_serve_manager,
            ),
        )
    )
    return reg
