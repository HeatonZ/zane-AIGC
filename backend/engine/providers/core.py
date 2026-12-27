"""Adapters for the canonical CORE_CAPABILITY_IDS sharing unified SafeHttpClient & ResourceScheduler."""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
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
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from PIL import Image, UnidentifiedImageError

from backend.core.errors import ApiError
from backend.core.logging import log
from backend.engine.archived_media import media_collection, media_items, resolve_media_files
from backend.engine.contracts import (
    ExternalReceiptState,
    GpuMode,
    ProviderContext,
    ProviderOutcome,
    ProviderRegistry,
)
from backend.engine.http_client import ExternalTransportError, SafeHttpClient
from backend.engine.tela_foundation import (
    TELA_STARTUP_STEP_FLAGS,
    TELA_WINDOWS_EMBED_PROMPT_LIMIT,
    is_tela_split_latent_upscaler,
    merge_reproduce_from_meta,
    preflight_tela_config,
    probe_tela_runtime,
    read_tela_artifact_meta,
    resolve_effective_tela_config,
    write_tela_artifact_meta,
)
from backend.engine.tela_serve import TelaServeUnavailable

from .comfyui import ComfyUiProvider
from .image_process import (
    HOST_FILLED_PORTS as _IMAGE_PROCESS_HOST_PORTS,
    REQUIRED_OUTPUT_PORTS as _IMAGE_PROCESS_REQUIRED_PORTS,
    ImageProcessHost,
    parse_image_process_declaration,
)
from .video_postproc import (
    HOST_FILLED_PORTS as _VIDEO_POSTPROC_HOST_PORTS,
    REQUIRED_OUTPUT_PORTS as _VIDEO_POSTPROC_REQUIRED_PORTS,
    VideoPostprocessHost,
    parse_video_postproc_declaration,
    run_process,
)


MCP_PROTOCOL_VERSION = "2025-03-26"
# MCP image contract: a single archived image may be up to 20MB and a result up
# to 64MB total (see _archive_images). Inline results carry base64, which expands
# raw bytes by ~4/3, so the JSON-RPC response needs enough headroom for a 64MB
# image set. SafeHttpClient.request defaults to 4MB, which used to reject these
# legitimate responses before the business checks ever ran; callers on this path
# must pass an explicit cap aligned with the contract.
_MCP_IMAGE_MAX_BYTES = 20 * 1024 * 1024
_MCP_TOTAL_IMAGE_MAX_BYTES = 64 * 1024 * 1024
_MCP_RESPONSE_MAX_BYTES = 96 * 1024 * 1024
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
    return media_collection(kind, [filename], run_id)


def _media_collection(kind: str, filenames: list[str], run_id: Any) -> dict[str, Any]:
    return media_collection(kind, filenames, run_id)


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

    def __init__(
        self,
        client: Any,
        url: str,
        token: str,
        timeout_seconds: float,
        cancel_event: asyncio.Event,
        *,
        max_response_bytes: int = _MCP_RESPONSE_MAX_BYTES,
    ) -> None:
        self._client = client
        self._url = url
        self._token = token
        self._timeout = timeout_seconds
        self._cancel = cancel_event
        self._max_response_bytes = max_response_bytes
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
            max_response_bytes=self._max_response_bytes,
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
        client = self._http
        owned_client = False
        request_allow_loopback = False
        try:
            await self.validate_config(ctx.config)
            base, protocol, token, model, allow_loopback = await self._provider_settings(ctx.config)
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
            retries = int(ctx.config.get("retries", 0))
            mode = ctx.config.get("outputMode", "json")
            declared_keys = [
                str(port["key"])
                for port in ctx.output_ports
                if isinstance(port, dict) and isinstance(port.get("key"), str)
            ]
            declared = set(declared_keys)
            json_schema = self._parse_json_schema_config(ctx.config.get("jsonSchema")) if mode == "json" else None
            system_parts = [
                part for part in (
                    str(ctx.config.get("systemPrompt") or ""),
                    str(ctx.config.get("_resolvedSkillText") or ""),
                ) if part
            ]
            user_prompt = self._render_template(str(ctx.config.get("promptTemplate") or "{{input.prompt}}"), ctx.inputs)
            if mode == "json" and "json" not in ("\n".join(system_parts) + "\n" + user_prompt).lower():
                if declared_keys:
                    system_parts.append(
                        f"请严格只输出一个合法的 JSON 对象（不要使用 Markdown 代码围栏或额外说明），顶层字段必须且仅包含：{', '.join(declared_keys)}。"
                    )
                else:
                    system_parts.append("请严格只输出一个合法的 JSON 对象（不要使用 Markdown 代码围栏或额外说明）。")

            user_content = await self._multimodal_content(ctx, user_prompt, protocol)
            active_response_format: dict[str, Any] | None = None
            if protocol == "anthropic":
                endpoint = base if base.endswith("/messages") else f"{base}/messages"
                headers = {"anthropic-version": "2023-06-01"}
                if token:
                    headers["x-api-key"] = token
                base_body: dict[str, Any] = {
                    "model": model,
                    "max_tokens": int(ctx.config.get("maxTokens") or 4096),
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
                if ctx.config.get("maxTokens") not in (None, ""):
                    base_body["max_tokens"] = int(ctx.config["maxTokens"])
                if mode == "json":
                    active_response_format = self._build_response_format(json_schema)

            response = None
            data: dict[str, Any] = {}
            text = ""
            finish_reason = ""
            parsed_json_outputs: dict[str, Any] | None = None
            json_error: tuple[str, list[str], list[str]] | None = None
            prev_schema_sig: tuple[tuple[str, ...], tuple[str, ...]] | None = None
            repeated_schema_mismatch = False
            repair_messages: list[dict[str, str]] = []

            for attempt in range(retries + 1):
                request_body = deepcopy(base_body)
                if repair_messages:
                    request_body["messages"] = list(request_body["messages"]) + repair_messages
                if protocol == "openai-chat" and active_response_format is not None:
                    request_body["response_format"] = active_response_format

                while True:
                    response = await client.request(
                        "POST", endpoint, json_body=request_body, headers=headers,
                        cancel_event=ctx.cancel_event,
                        timeout_seconds=float(ctx.config.get("timeoutSeconds", 120)),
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
                    break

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
                        finish_reason = self._finish_reason(data, protocol)
                        if mode == "text":
                            if not text.strip() and attempt < retries:
                                await asyncio.sleep(0.25 * (attempt + 1))
                                continue
                            break
                        parsed, reason = self._extract_json_object(text, declared)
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
                        if attempt < retries and finish_reason not in {"length", "max_tokens"}:
                            _, err_msg = self._format_json_error(
                                json_error[0], finish_reason, text, token,
                                missing=json_error[1], extra=json_error[2], expected=declared_keys,
                            )
                            fields_hint = f"顶层字段必须且仅包含：{', '.join(declared_keys)}。" if declared_keys else ""
                            repair_messages = [
                                {"role": "assistant", "content": (text or "")[:2000] or "(empty)"},
                                {
                                    "role": "user",
                                    "content": f"上一次输出未通过校验（{err_msg}）。请重新输出：只返回一个合法的 JSON 对象，不要包含 Markdown 代码围栏或任何额外解释。{fields_hint}",
                                },
                            ]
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
        from backend.core.mime import detect_media_mime_type
        for mapping in ctx.config.get("multipartImages", []):
            paths = resolve_media_files(ctx.inputs.get(mapping["inputKey"]), kind="image", run_dir=run_dir, max_items=16)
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
        self._normalize_reference_image_mappings(config)

    @staticmethod
    def _normalize_reference_image_mappings(config: dict[str, Any]) -> list[dict[str, Any]]:
        raw = config.get("referenceImages")
        if raw is None:
            return []
        if not isinstance(raw, list):
            raise ApiError(400, "INVALID_MCP_STEP_CONFIG", "MCP referenceImages 必须是数组")
        mappings: list[dict[str, Any]] = []
        for entry in raw:
            if not isinstance(entry, dict):
                raise ApiError(400, "INVALID_MCP_STEP_CONFIG", "MCP referenceImages 项必须是对象")
            input_key = str(entry.get("inputKey") or "").strip()
            argument = str(entry.get("argument") or "").strip()
            if not input_key or not argument:
                raise ApiError(400, "INVALID_MCP_STEP_CONFIG", "MCP referenceImages 必须提供 inputKey 与 argument")
            mode = str(entry.get("mode") or "data_url").strip().lower()
            if mode not in {"data_url", "url", "path"}:
                raise ApiError(400, "INVALID_MCP_STEP_CONFIG", f"MCP referenceImages 不支持的模式：{mode}")
            max_items_raw = entry.get("maxItems", 16)
            if isinstance(max_items_raw, bool) or not isinstance(max_items_raw, int) or not 1 <= max_items_raw <= 16:
                raise ApiError(400, "INVALID_MCP_STEP_CONFIG", "MCP referenceImages.maxItems 必须是 1–16 的整数")
            mappings.append({"inputKey": input_key, "argument": argument, "mode": mode, "maxItems": max_items_raw})
        return mappings

    def _apply_reference_images(self, ctx: ProviderContext, args: dict[str, Any]) -> None:
        mappings = self._normalize_reference_image_mappings(ctx.config)
        if not mappings:
            return
        run_dir = self._run_dir(ctx)
        mime_by_ext = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
            ".avif": "image/avif",
        }
        total_bytes = 0
        for mapping in mappings:
            raw_value = ctx.inputs.get(mapping["inputKey"])
            if not media_items(raw_value):
                continue
            try:
                files = resolve_media_files(raw_value, kind="image", run_dir=run_dir, max_items=mapping["maxItems"])
            except ApiError as exc:
                raise ApiError(400, "MCP_IMAGE_INVALID", f"MCP 参考图片无效：{exc.message}") from exc
            mode = mapping["mode"]
            encoded: list[str] = []
            if mode == "path":
                encoded = [str(path) for path in files]
            elif mode == "url":
                media_root = (run_dir / "outputs" / "media").resolve()
                for path in files:
                    if not path.is_relative_to(media_root):
                        raise ApiError(400, "MCP_IMAGE_INVALID", "MCP url 模式参考图必须位于本次运行 media 目录")
                    encoded.append(f"/api/v1/runs/{ctx.run_id}/media/{path.name}")
            else:
                for path in files:
                    data = path.read_bytes()
                    if not data or len(data) > _MCP_IMAGE_MAX_BYTES:
                        raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 参考图片为空或超过 20MB")
                    total_bytes += len(data)
                    if total_bytes > _MCP_TOTAL_IMAGE_MAX_BYTES:
                        raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 参考图片总大小超过 64MB")
                    ext = _image_extension(data) or path.suffix.lower()
                    mime = mime_by_ext.get(ext)
                    if mime is None:
                        raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 参考图片格式不受支持")
                    encoded.append(f"data:{mime};base64," + base64.b64encode(data).decode("ascii"))
            args[mapping["argument"]] = encoded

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
            # Hard transport ceiling; the 20MB/64MB image contract below stays
            # authoritative so an oversized image reports MCP_IMAGE_INVALID.
            max_response_bytes=_MCP_RESPONSE_MAX_BYTES,
        )
        if response.status_code >= 400:
            raise ApiError(502, "MCP_IMAGE_INVALID", f"下载 MCP 图片失败：HTTP {response.status_code}")
        length = response.headers.get("content-length")
        if length and length.isdigit() and int(length) > _MCP_IMAGE_MAX_BYTES:
            raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 图片超过 20MB")
        data = response.content
        if not data or len(data) > _MCP_IMAGE_MAX_BYTES:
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
            if not data or len(data) > _MCP_IMAGE_MAX_BYTES:
                raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 图片为空或超过 20MB")
            total_size += len(data)
            if total_size > _MCP_TOTAL_IMAGE_MAX_BYTES:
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
                self._apply_reference_images(ctx, args)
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


# Upstream contract status reviewed 2026-12-23: sfumato-ai/tela docs/cli.md
# ("Persistent Server") documents POST /v1/videos JSON with `refs[]` for Ref2VA
# and POST /v1/images/edits JSON with `refs[]` for image editing.
# Verified live against local tela v0.5.26 serve:
# - `POST /v1/videos` accepts `data:video/mp4;base64,...` in `refs[]` (HTTP 202)
#   and renders Ref2VA end-to-end with 6s Blender previs MP4 guide.
# - `POST /v1/images/edits` accepts `data:image/png;base64,...` in `refs[]`
#   and renders a valid PNG end-to-end with minimax-h3-image-nvfp4.
# - `POST /v1/videos` accepts `first_frame` (data:image/png;base64,...) together
#   with `refs[]` (character PNG + WAV voice ref) on hybrid nvfp4 checkpoints
#   (verified live 2026-12-25: HTTP 202, audio_refs count=1 mode=generate,
#   4.46s @ 1024x608 in 46.5s, Frame 0 locked to Panel 2, 5yo voice preserved).
# Every other generation media field stays unverified and must fail closed
# before startup/submission.
TELA_VERIFIED_SERVE_MEDIA: dict[str, frozenset[str]] = {
    "image": frozenset({"references"}),
    "ref2va": frozenset({"references", "audio_reference", "guide", "first_frame"}),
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
    ) -> None:
        self._settings = settings_repo
        self._artifacts_root = artifacts_root
        self._serve_manager = serve_manager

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
            settings = await self._settings_snapshot()
            exe = Path(str(settings.get("executablePath") or "")).resolve()
            models = Path(str(settings.get("modelsPath") or "")).resolve()
            if not exe.is_file() or not models.is_dir():
                raise ApiError(409, "TELA_NOT_CONFIGURED", "Tela 可执行文件或模型目录无效")
            model_args = self._model_arguments(settings, role, models)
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
                (role == "fl2va" and (references or guides or audio_refs)) or (role == "ref2va" and last_frames) or \
                (audio == "forced" and not guides and not sounds) or (sounds and audio != "forced") or \
                (audio_refs and audio is not None and audio != "generate"):
                raise ApiError(400, "TELA_INVALID_INPUT", "Tela 帧数、角色与媒体组合不匹配")
            if kind == "video" and frames is None:
                raise ApiError(400, "TELA_INVALID_INPUT", "Tela serve 视频必须显式提供 frames")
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
            startup.update({"device": int(settings.get("device") or 0),
                            "vram-budget": str(active_config.get("vramBudget") or settings.get("vramBudget") or "auto")})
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
            with tempfile.TemporaryDirectory(prefix=f"tela-{slot[:8]}-", dir=str(run_dir)) as scratch:
                temporary = Path(scratch) / filename
                temporary.write_bytes(data)
                temporary.replace(output_file)
            elapsed_ms = int(round((time.monotonic() - started_monotonic) * 1000))
            artifact_meta: dict[str, Any] = {
                "provider": self.capability_id,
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


_QWEN_TTS_MODES = {"auto", "custom_voice", "voice_design", "voice_clone"}
_QWEN_TTS_ALLOWED_ENV = {
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "HOME",
    "LANG",
    "LC_ALL",
    "CUDA_VISIBLE_DEVICES",
    "HF_HOME",
    "HUGGINGFACE_HUB_CACHE",
    "TORCH_HOME",
    "VIRTUAL_ENV",
    "CONDA_PREFIX",
    "PYTHONHOME",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
}


class QwenTtsProvider:
    capability_id = "core.qwen_tts"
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
        raw_mode = config.get("mode")
        if raw_mode is not None and str(raw_mode).strip() != "":
            if str(raw_mode).strip().lower() not in _QWEN_TTS_MODES:
                raise ApiError(400, "QWEN_TTS_INVALID_CONFIG", "Qwen3-TTS mode 无效")
        seed = config.get("seed")
        if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
            raise ApiError(400, "QWEN_TTS_INVALID_CONFIG", "Qwen3-TTS seed 必须为整数")
        top_k = config.get("topK")
        if top_k is not None and (isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= 100):
            raise ApiError(400, "QWEN_TTS_INVALID_CONFIG", "Qwen3-TTS topK 必须为 1 到 100 的整数")
        top_p = config.get("topP")
        if top_p is not None and (isinstance(top_p, bool) or not isinstance(top_p, (int, float)) or not 0.01 <= float(top_p) <= 1.0):
            raise ApiError(400, "QWEN_TTS_INVALID_CONFIG", "Qwen3-TTS topP 必须在 0.01 到 1 之间")
        temperature = config.get("temperature")
        if temperature is not None and (isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not 0.1 <= float(temperature) <= 2.0):
            raise ApiError(400, "QWEN_TTS_INVALID_CONFIG", "Qwen3-TTS temperature 必须在 0.1 到 2 之间")
        repetition_penalty = config.get("repetitionPenalty")
        if repetition_penalty is not None and (
            isinstance(repetition_penalty, bool) or not isinstance(repetition_penalty, (int, float)) or not 1.0 <= float(repetition_penalty) <= 2.0
        ):
            raise ApiError(400, "QWEN_TTS_INVALID_CONFIG", "Qwen3-TTS repetitionPenalty 必须在 1 到 2 之间")
        max_new_tokens = config.get("maxNewTokens")
        if max_new_tokens is not None and (isinstance(max_new_tokens, bool) or not isinstance(max_new_tokens, int) or not 256 <= max_new_tokens <= 8192):
            raise ApiError(400, "QWEN_TTS_INVALID_CONFIG", "Qwen3-TTS maxNewTokens 必须为 256 到 8192 的整数")

    async def _settings_snapshot(self) -> dict[str, Any]:
        if self._settings is None:
            raise ApiError(503, "QWEN_TTS_NOT_CONFIGURED", "Qwen3-TTS 设置仓库未装配")
        row = await self._settings.get("qwen-tts")
        if row is None or not isinstance(row.value, dict):
            raise ApiError(409, "QWEN_TTS_NOT_CONFIGURED", "Qwen3-TTS 尚未配置")
        value = row.value
        if not value.get("enabled"):
            raise ApiError(409, "QWEN_TTS_DISABLED", "Qwen3-TTS 未启用")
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

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        try:
            await self.validate_config(ctx.config)
            settings = await self._settings_snapshot()
            if self._artifacts_root is None:
                raise ApiError(503, "QWEN_TTS_NOT_CONFIGURED", "Qwen3-TTS 归档目录未装配")

            python_raw = str(settings.get("pythonPath") or "").strip()
            runner_raw = str(settings.get("runnerPath") or "").strip()
            model_raw = str(settings.get("modelPath") or "").strip()
            if not python_raw or not runner_raw or not model_raw:
                raise ApiError(409, "QWEN_TTS_NOT_CONFIGURED", "Qwen3-TTS 运行路径或模型路径未配置")
            python_path = Path(python_raw).resolve()
            runner_path = Path(runner_raw).resolve()
            model_path = Path(model_raw).resolve()
            if not python_path.is_file():
                raise ApiError(409, "QWEN_TTS_NOT_CONFIGURED", "未找到 Qwen3-TTS Python 解释器")
            if not runner_path.is_file():
                raise ApiError(409, "QWEN_TTS_NOT_CONFIGURED", "未找到 Qwen3-TTS Runner 脚本")
            if not model_path.exists():
                raise ApiError(409, "QWEN_TTS_NOT_CONFIGURED", "未找到 Qwen3-TTS 模型路径")

            text = str(ctx.inputs.get("text") or "").strip()
            if not text:
                raise ApiError(400, "QWEN_TTS_INVALID_INPUT", "Qwen3-TTS 缺少合成文本 text")

            raw_mode = str(ctx.inputs.get("mode") or ctx.config.get("mode") or "auto").strip().lower()
            if raw_mode not in _QWEN_TTS_MODES:
                raise ApiError(400, "QWEN_TTS_INVALID_INPUT", f"不支持的 Qwen3-TTS 模式：{raw_mode}")

            run_dir = (self._artifacts_root / str(ctx.run_id)).resolve()
            ref_audio_raw = ctx.inputs.get("reference_audio")
            ref_audio_path: Path | None = None
            if ref_audio_raw not in (None, "", []):
                try:
                    ref_files = resolve_media_files(ref_audio_raw, kind="audio", run_dir=run_dir, max_items=1)
                except ApiError as err:
                    raise ApiError(400, "QWEN_TTS_INVALID_INPUT", f"Qwen3-TTS 参考音频无效：{err.message}") from err
                ref_audio_path = ref_files[0] if ref_files else None

            voice = str(ctx.inputs.get("voice") or "").strip()
            voice_description = str(ctx.inputs.get("voice_description") or "").strip()
            reference_text = str(ctx.inputs.get("reference_text") or "").strip()

            if raw_mode == "auto":
                if ref_audio_path is not None:
                    mode = "voice_clone"
                elif voice_description:
                    mode = "voice_design"
                else:
                    mode = "custom_voice"
            else:
                mode = raw_mode

            if mode == "voice_clone" and ref_audio_path is None:
                raise ApiError(400, "QWEN_TTS_INVALID_INPUT", "voice_clone 模式需要提供当前运行已归档的 reference_audio")

            input_instruct = str(ctx.inputs.get("instruct") or "").strip()
            config_instruct = str(ctx.config.get("instruct") or "").strip()
            if mode == "voice_design":
                instruct = voice_description or input_instruct or config_instruct or None
            elif mode == "custom_voice":
                instruct = input_instruct or config_instruct or voice_description or None
            else:
                instruct = input_instruct or config_instruct or None

            media_dir = run_dir / "outputs" / "media"
            media_dir.mkdir(parents=True, exist_ok=True)
            safe_slot = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{ctx.step_id}_{ctx.item_key}")[:48] or "tts"
            filename = f"qwen_tts_{safe_slot}_{uuid4().hex[:8]}.wav"
            final_path = media_dir / filename

            env = {k: v for k, v in os.environ.items() if k.upper() in _QWEN_TTS_ALLOWED_ENV}
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            timeout_seconds = max(10.0, float(settings.get("timeoutSeconds") or 600))

            with tempfile.TemporaryDirectory(prefix="qwen-tts-", dir=str(media_dir)) as scratch:
                temp_output = (Path(scratch) / filename).resolve()
                payload: dict[str, Any] = {
                    "text": text,
                    "mode": mode,
                    "modelPath": str(model_path),
                    "outputPath": str(temp_output),
                    "device": str(settings.get("device") or "cuda:0"),
                }
                if ctx.config.get("model"):
                    payload["model"] = str(ctx.config["model"]).strip()
                if ctx.config.get("language"):
                    payload["language"] = str(ctx.config["language"]).strip()
                if voice:
                    payload["voice"] = voice
                if instruct:
                    payload["instruct"] = instruct
                if ref_audio_path is not None:
                    payload["referenceAudioPath"] = str(ref_audio_path)
                if reference_text:
                    payload["referenceText"] = reference_text
                for opt, input_alias in (
                    ("seed", "seed"),
                    ("topK", "top_k"),
                    ("topP", "top_p"),
                    ("temperature", "temperature"),
                    ("repetitionPenalty", "repetition_penalty"),
                    ("maxNewTokens", "max_new_tokens"),
                ):
                    raw_val = ctx.inputs.get(input_alias)
                    if raw_val is None or raw_val == "":
                        raw_val = ctx.inputs.get(opt)
                    if raw_val is None or raw_val == "":
                        raw_val = ctx.config.get(opt)
                    if raw_val is not None and raw_val != "":
                        if opt in ("seed", "topK", "maxNewTokens"):
                            if isinstance(raw_val, bool):
                                raise ApiError(400, "QWEN_TTS_INVALID_INPUT", f"Qwen3-TTS {opt} 必须为整数")
                            try:
                                val_int = int(raw_val)
                            except (TypeError, ValueError) as err:
                                raise ApiError(400, "QWEN_TTS_INVALID_INPUT", f"Qwen3-TTS {opt} 必须为整数") from err
                            if opt == "topK" and not 1 <= val_int <= 100:
                                raise ApiError(400, "QWEN_TTS_INVALID_INPUT", "Qwen3-TTS topK 必须为 1 到 100 的整数")
                            if opt == "maxNewTokens" and not 256 <= val_int <= 8192:
                                raise ApiError(400, "QWEN_TTS_INVALID_INPUT", "Qwen3-TTS maxNewTokens 必须为 256 到 8192 的整数")
                            payload[opt] = val_int
                        else:
                            if isinstance(raw_val, bool):
                                raise ApiError(400, "QWEN_TTS_INVALID_INPUT", f"Qwen3-TTS {opt} 必须为数字")
                            try:
                                val_float = float(raw_val)
                            except (TypeError, ValueError) as err:
                                raise ApiError(400, "QWEN_TTS_INVALID_INPUT", f"Qwen3-TTS {opt} 必须为数字") from err
                            if opt == "topP" and not 0.01 <= val_float <= 1.0:
                                raise ApiError(400, "QWEN_TTS_INVALID_INPUT", "Qwen3-TTS topP 必须在 0.01 到 1 之间")
                            if opt == "temperature" and not 0.1 <= val_float <= 2.0:
                                raise ApiError(400, "QWEN_TTS_INVALID_INPUT", "Qwen3-TTS temperature 必须在 0.1 到 2 之间")
                            if opt == "repetitionPenalty" and not 1.0 <= val_float <= 2.0:
                                raise ApiError(400, "QWEN_TTS_INVALID_INPUT", "Qwen3-TTS repetitionPenalty 必须在 1 到 2 之间")
                            payload[opt] = val_float
                try:
                    returncode, stdout, stderr = await run_process(
                        [str(python_path), str(runner_path)],
                        cwd=runner_path.parent,
                        timeout_seconds=timeout_seconds,
                        cancel_event=ctx.cancel_event,
                        stdin_bytes=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                        env=env,
                    )
                except ApiError as err:
                    if err.code == "RUN_CANCELLED":
                        return _provider_failure("RUN_CANCELLED", "Qwen3-TTS 任务已取消")
                    if err.code == "VIDEO_POSTPROC_PROCESS_TIMEOUT":
                        return _provider_failure("QWEN_TTS_TIMEOUT", "Qwen3-TTS 执行超时")
                    return _provider_failure(str(err.code), _safe_provider_message(err.message))

                if returncode != 0:
                    detail = _safe_provider_message(stderr.decode("utf-8", "replace").strip())
                    return _provider_failure(
                        "QWEN_TTS_PROCESS_FAILED",
                        f"Qwen3-TTS 执行失败（exit {returncode}）{f'：{detail}' if detail else ''}",
                    )

                stdout_text = stdout.decode("utf-8", "replace").strip()
                receipt_line = next((line.strip() for line in reversed(stdout_text.splitlines()) if line.strip()), "")
                try:
                    receipt = json.loads(receipt_line) if receipt_line else {}
                except json.JSONDecodeError as err:
                    raise ApiError(502, "QWEN_TTS_INVALID_OUTPUT", "Qwen3-TTS runner 返回了无效 JSON 回执") from err
                if not isinstance(receipt, dict) or not isinstance(receipt.get("audioPath"), str):
                    raise ApiError(502, "QWEN_TTS_INVALID_OUTPUT", "Qwen3-TTS runner 回执缺少 audioPath")
                reported_path = Path(receipt["audioPath"]).resolve()
                if reported_path != temp_output or not temp_output.is_file():
                    raise ApiError(502, "QWEN_TTS_INVALID_OUTPUT", "Qwen3-TTS 未在预期路径生成音频文件")
                wav_bytes = temp_output.read_bytes()
                if not self._is_valid_wav(wav_bytes):
                    raise ApiError(502, "QWEN_TTS_INVALID_OUTPUT", "Qwen3-TTS 输出不是有效的 WAV 音频")
                temp_output.replace(final_path)

            output_key = self._resolve_output_key(ctx.output_ports)
            return ProviderOutcome(
                status="completed",
                outputs={output_key: _media_value("audio", filename, ctx.run_id)},
            )
        except ApiError as err:
            return _provider_failure(str(err.code), _safe_provider_message(err.message))
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as err:
            return _provider_failure("QWEN_TTS_PROCESS_FAILED", _safe_provider_message(err))

_MUSIC_BACKENDS = {"cuda", "cpu", "vulkan", "hip", "best"}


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
            ref_audio_path: Path | None = None
            if ref_audio_raw not in (None, "", []):
                try:
                    ref_files = resolve_media_files(ref_audio_raw, kind="audio", run_dir=run_dir, max_items=1)
                except ApiError as err:
                    raise ApiError(400, "MUSIC_INVALID_INPUT", f"音乐参考音频无效：{err.message}") from err
                ref_audio_path = ref_files[0] if ref_files else None

            media_dir = run_dir / "outputs" / "media"
            media_dir.mkdir(parents=True, exist_ok=True)
            safe_slot = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{ctx.step_id}_{ctx.item_key}")[:48] or "music"
            filename = f"music_{safe_slot}_{uuid4().hex[:8]}.wav"
            final_path = media_dir / filename

            timeout_seconds = max(10.0, float(settings.get("timeoutSeconds") or 600))

            with tempfile.TemporaryDirectory(prefix="audio-cpp-", dir=str(media_dir)) as scratch:
                temp_output = (Path(scratch) / filename).resolve()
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
                    detail = _safe_provider_message(stderr.decode("utf-8", "replace").strip())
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

            output_key = self._resolve_output_key(ctx.output_ports)
            return ProviderOutcome(
                status="completed",
                outputs={output_key: _media_value("audio", filename, ctx.run_id)},
            )
        except ApiError as err:
            return _provider_failure(str(err.code), _safe_provider_message(err.message))
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as err:
            return _provider_failure("MUSIC_PROCESS_FAILED", _safe_provider_message(err))


class AudioCppTtsProvider:
    """One-shot reference-voice cloning with exclusive GPU scheduling."""

    capability_id = "core.audiocpp_tts"
    gpu_mode: GpuMode = "exclusive"
    external_receipt_required = False

    def __init__(self, *, settings_repo: Any | None = None, artifacts_root: Path | None = None) -> None:
        self._settings = settings_repo
        self._artifacts_root = artifacts_root

    async def validate_config(self, config: dict[str, Any]) -> None:
        family = config.get("family")
        if not isinstance(family, str) or family not in {"index_tts2", "ming3_tts"}:
            raise ApiError(400, "AUDIOCPP_TTS_INVALID_CONFIG", "family 必须为 index_tts2 或 ming3_tts")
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
        for key in ("executablePath", "indexTts2ModelPath", "ming3TtsModelPath", "backend"):
            text = raw.get(key, "")
            if not isinstance(text, str):
                raise ApiError(409, "AUDIOCPP_TTS_INVALID_CONFIG", "audio.cpp TTS 设置格式无效")
            value[key] = text
        value["backend"] = value["backend"].strip().lower()
        device = raw.get("device", 0)
        if isinstance(device, bool) or not isinstance(device, int) or not 0 <= device <= 15:
            raise ApiError(409, "AUDIOCPP_TTS_INVALID_CONFIG", "audio.cpp TTS 设置格式无效")
        timeout = raw.get("timeoutSeconds", 900)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 10 <= timeout <= 21600:
            raise ApiError(409, "AUDIOCPP_TTS_INVALID_CONFIG", "audio.cpp TTS 设置格式无效")
        value["device"] = device
        value["timeoutSeconds"] = timeout
        return value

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
            reference_text = ctx.inputs.get("reference_text")
            if reference_text is not None and not isinstance(reference_text, str):
                raise ApiError(400, "AUDIOCPP_TTS_INVALID_INPUT", "reference_text 必须为字符串")
            seed = ctx.inputs.get("seed")
            if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 0xFFFFFFFF):
                raise ApiError(400, "AUDIOCPP_TTS_INVALID_INPUT", "seed 必须为 0 到 4294967295 的整数")
            if self._artifacts_root is None:
                raise ApiError(503, "AUDIOCPP_TTS_NOT_CONFIGURED", "audio.cpp TTS 归档目录未装配")
            run_dir = (self._artifacts_root / str(ctx.run_id)).resolve()
            try:
                refs = resolve_media_files(ctx.inputs.get("reference_audio"), kind="audio", run_dir=run_dir, max_items=1)
            except ApiError as err:
                raise ApiError(400, "AUDIOCPP_TTS_INVALID_INPUT", f"参考音频无效：{err.message}") from err
            if len(refs) != 1:
                raise ApiError(400, "AUDIOCPP_TTS_INVALID_INPUT", "reference_audio 必须为一条本次运行已归档音频")
            family = ctx.config["family"]
            model_key = "indexTts2ModelPath" if family == "index_tts2" else "ming3TtsModelPath"
            exe_raw = settings["executablePath"].strip()
            model_raw = settings[model_key].strip()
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
                temp_output = (Path(scratch) / filename).resolve()
                argv = [
                    str(exe_path), "--task", "clon", "--family", family,
                    "--model", str(model_path), "--backend", backend,
                    "--device", str(settings["device"]), "--language", ctx.config.get("language", "zh").strip(),
                    "--text", text, "--voice-ref", str(refs[0]),
                ]
                if family == "ming3_tts" and reference_text:
                    argv.extend(["--reference-text", reference_text])
                if seed is not None:
                    argv.extend(["--seed", str(seed)])
                argv.extend(["--out", str(temp_output), "--out-format", "pcm16", "--metrics"])
                try:
                    returncode, _stdout, stderr = await run_process(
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
                    detail = _safe_provider_message(stderr.decode("utf-8", "replace"))
                    return _provider_failure("AUDIOCPP_TTS_PROCESS_FAILED", f"audio.cpp TTS 失败（exit {returncode}）：{detail}")
                if not temp_output.is_file() or not self._validate_wav(temp_output):
                    raise ApiError(502, "AUDIOCPP_TTS_INVALID_OUTPUT", "audio.cpp TTS 未生成有效完整的 PCM16 WAV 音频")
                temp_output.replace(media_dir / filename)
            output_key = MusicProvider._resolve_output_key(ctx.output_ports)
            return ProviderOutcome(status="completed", outputs={output_key: _media_value("audio", filename, ctx.run_id)})
        except ApiError as err:
            return _provider_failure(str(err.code), _safe_provider_message(err.message))
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as err:
            return _provider_failure("AUDIOCPP_TTS_PROCESS_FAILED", _safe_provider_message(err))


class CodeWorkerProvider:
    """Adapter hosting inline code execution via isolated restricted Bun JS Worker.

    A step that declares the `video_postprocess` or `image_process` host
    operation still runs its sandbox code to produce the plan, but the host
    then owns the media outputs and fills the declared ports itself.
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
        image_process: ImageProcessHost | None = None,
    ) -> None:
        self._runner = runner
        self._js_worker = js_worker
        self._video_postprocess = video_postprocess
        self._image_process = image_process

    def gpu_mode_for(self, config: dict[str, Any]) -> GpuMode:
        """Only RelayVSR inference escalates to the exclusive GPU lock.

        Plain code and host-side image processing stay on the CPU pool; a
        malformed or conflicting declaration stays on the CPU pool and fails
        validation before any process starts.
        """
        try:
            video_declaration = parse_video_postproc_declaration(config.get("videoPostprocess"))
            image_declaration = parse_image_process_declaration(config.get("imageProcess"))
        except ApiError:
            return self.gpu_mode
        if image_declaration is not None or video_declaration is None:
            return self.gpu_mode
        return "exclusive"

    async def validate_config(self, config: dict[str, Any]) -> None:
        # Rejects a malformed declaration before the step reaches the GPU queue.
        video_declaration = parse_video_postproc_declaration(config.get("videoPostprocess"))
        image_declaration = parse_image_process_declaration(config.get("imageProcess"))
        if video_declaration is not None and image_declaration is not None:
            raise ApiError(400, "INVALID_CODE_CONFIG", "videoPostprocess 与 imageProcess 不可同时声明")
        if self._js_worker is not None:
            code = config.get("code")
            if not isinstance(code, str) or not code.strip():
                raise ApiError(400, "INVALID_CODE_CONFIG", "core.code 必须提供非空 JavaScript 代码体")

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        try:
            video_declaration = parse_video_postproc_declaration(ctx.config.get("videoPostprocess"))
            image_declaration = parse_image_process_declaration(ctx.config.get("imageProcess"))
        except ApiError as err:
            return _provider_failure(str(err.code), str(err.message))
        if video_declaration is not None and image_declaration is not None:
            return _provider_failure("INVALID_CODE_CONFIG", "videoPostprocess 与 imageProcess 不可同时声明")
        if image_declaration is not None:
            return await self._execute_image_process(ctx, image_declaration)
        if video_declaration is not None:
            return await self._execute_video_postprocess(ctx, video_declaration)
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
            outputs = await self._invoke_code(ctx, host_filled_ports=_VIDEO_POSTPROC_HOST_PORTS)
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

    async def _execute_image_process(self, ctx: ProviderContext, declaration: dict[str, Any]) -> ProviderOutcome:
        from backend.js_worker.client import JsWorkerError

        ports = {
            str(port.get("key")): str(port.get("type"))
            for port in ctx.output_ports
            if isinstance(port, dict) and port.get("key")
        }
        for key, expected in _IMAGE_PROCESS_REQUIRED_PORTS:
            if ports.get(key) != expected:
                return _provider_failure("INVALID_CODE_CONFIG", f"imageProcess 需要声明 {key}（{expected}）输出端口")
        if self._js_worker is None or not isinstance(ctx.config.get("code"), str):
            return _provider_failure("CODE_WORKER_UNAVAILABLE", "JS worker 未装配，无法执行代码步骤")
        if self._image_process is None:
            return _provider_failure("IMAGE_PROCESS_NOT_CONFIGURED", "图片处理宿主未装配")
        try:
            outputs = await self._invoke_code(ctx, host_filled_ports=_IMAGE_PROCESS_HOST_PORTS)
            if "plan" not in outputs:
                raise JsWorkerError("INVALID_CODE_OUTPUT", "imageProcess 代码必须返回 plan")
            outputs["images"] = await self._image_process.execute(ctx, declaration, outputs["plan"])
        except JsWorkerError as werr:
            return ProviderOutcome(
                status="failed",
                outcome_unknown=False,
                error_code=werr.code,
                error_message=werr.message,
            )
        except ApiError as err:
            return _provider_failure(str(err.code), str(err.message), outcome_unknown=err.outcome == "unknown")
        except (OSError, ValueError, TypeError) as err:
            return _provider_failure("IMAGE_PROCESS_FAILED", _safe_provider_message(err))
        return ProviderOutcome(status="completed", outputs=outputs)

    async def _invoke_code(
        self, ctx: ProviderContext, *, host_filled_ports: frozenset[str] = frozenset()
    ) -> dict[str, Any]:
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
        # Declared host operations fill their own media ports; the sandbox never owes them.
        for key in media_ports:
            if key not in outputs and key not in host_filled_ports:
                raise JsWorkerError("INVALID_CODE_OUTPUT", "缺少声明的媒体输出")
        return outputs
MAX_NESTED_SCENE_DEPTH = 5


def _parse_nested_scene_version(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        text = raw.strip().lower()
        if not text or text == "latest":
            return None
        if text.isdigit():
            parsed = int(text)
            if parsed >= 1:
                return parsed
        raise ApiError(400, "INVALID_SCENE_STEP_CONFIG", "core.scene 的 version 必须留空、为 latest 或正整数")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ApiError(400, "INVALID_SCENE_STEP_CONFIG", "core.scene 的 version 必须留空、为 latest 或正整数")
    return raw


class SceneProvider:
    """Inline nested scene execution reusing the parent run's archive and scheduler."""

    capability_id = "core.scene"
    gpu_mode: GpuMode = "none"
    external_receipt_required = False

    def __init__(
        self,
        *,
        scene_service: Any | None = None,
        subworkflow_runner: Callable[..., Awaitable[ProviderOutcome]] | None = None,
    ) -> None:
        self._scene_service = scene_service
        self._subworkflow_runner = subworkflow_runner

    def bind(
        self,
        *,
        scene_service: Any | None = None,
        subworkflow_runner: Callable[..., Awaitable[ProviderOutcome]] | None = None,
    ) -> None:
        if scene_service is not None:
            self._scene_service = scene_service
        if subworkflow_runner is not None:
            self._subworkflow_runner = subworkflow_runner

    async def validate_config(self, config: dict[str, Any]) -> None:
        scene_id = str(config.get("sceneId") or "").strip()
        if not scene_id:
            raise ApiError(400, "INVALID_SCENE_STEP_CONFIG", "core.scene 必须配置目标 sceneId")
        _parse_nested_scene_version(config.get("version"))

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        try:
            await self.validate_config(ctx.config)
            if self._scene_service is None or self._subworkflow_runner is None:
                return _provider_failure("NESTED_SCENE_UNAVAILABLE", "嵌套场景执行器未装配")
            target_scene_id = str(ctx.config["sceneId"]).strip()
            pinned_version = _parse_nested_scene_version(ctx.config.get("version"))
            call_stack = ctx.call_stack or ()
            if target_scene_id in call_stack:
                chain = " -> ".join((*call_stack, target_scene_id))
                return _provider_failure("NESTED_SCENE_CYCLE", f"检测到循环嵌套场景：{chain}")
            if len(call_stack) >= MAX_NESTED_SCENE_DEPTH:
                return _provider_failure(
                    "NESTED_SCENE_DEPTH_EXCEEDED",
                    f"场景嵌套层数超过上限（最多 {MAX_NESTED_SCENE_DEPTH} 层）",
                )
            if pinned_version is not None:
                try:
                    version_detail = await self._scene_service.get_version(target_scene_id, pinned_version)
                except ApiError as err:
                    if err.status_code == 404:
                        return _provider_failure(
                            "NESTED_SCENE_VERSION_NOT_FOUND",
                            f"目标场景 {target_scene_id} 的发布版本 v{pinned_version} 不存在",
                        )
                    raise
            else:
                try:
                    scene_detail = await self._scene_service.get_scene(target_scene_id)
                except ApiError as err:
                    if err.status_code == 404:
                        return _provider_failure("NESTED_SCENE_NOT_FOUND", f"目标场景不存在：{target_scene_id}")
                    raise
                if scene_detail.publishedVersion is None:
                    return _provider_failure(
                        "NESTED_SCENE_NOT_PUBLISHED",
                        f"目标场景「{getattr(scene_detail, 'name', target_scene_id)}」尚未发布，不能被嵌套调用",
                    )
                version_detail = await self._scene_service.get_version(target_scene_id, scene_detail.publishedVersion)

            snapshot = version_detail.snapshot if isinstance(version_detail.snapshot, dict) else {}
            workflow = snapshot.get("workflow") if isinstance(snapshot.get("workflow"), dict) else None
            if not workflow or not isinstance(workflow.get("steps"), list) or not workflow["steps"]:
                return _provider_failure(
                    "INVALID_NESTED_SCENE_SNAPSHOT",
                    f"目标场景 {target_scene_id} v{version_detail.version} 缺少可执行工作流",
                )

            declared_inputs = [f for f in (workflow.get("inputs") or []) if isinstance(f, dict) and f.get("key")]
            declared_keys = {str(f["key"]) for f in declared_inputs}
            child_inputs: dict[str, Any] = {}
            for field in declared_inputs:
                key = str(field["key"])
                if "defaultValue" in field and field["defaultValue"] is not None:
                    child_inputs[key] = deepcopy(field["defaultValue"])
            for key, value in ctx.inputs.items():
                if key in ("item", "carry") and key not in declared_keys:
                    continue
                if value is not None or key not in child_inputs:
                    child_inputs[key] = deepcopy(value)
            for field in declared_inputs:
                key = str(field["key"])
                if field.get("required") and (key not in child_inputs or child_inputs[key] is None or child_inputs[key] == ""):
                    return _provider_failure(
                        "NESTED_SCENE_MISSING_INPUT",
                        f"调用子场景 {target_scene_id} 缺少必填输入：{field.get('label') or key}",
                    )

            return await self._subworkflow_runner(
                run_id=ctx.run_id,
                parent_step_id=ctx.step_id,
                parent_item_key=ctx.item_key,
                target_scene_id=target_scene_id,
                target_version=int(version_detail.version),
                workflow=workflow,
                child_inputs=child_inputs,
                cancel_event=ctx.cancel_event,
                call_stack=(*call_stack, target_scene_id),
            )
        except ApiError as err:
            return _provider_failure(str(err.code), err.message)


def build_default_provider_registry(
    http_client: SafeHttpClient | None = None,
    *,
    js_worker: Any | None = None,
    settings_repo: Any | None = None,
    artifacts_root: Path | None = None,
    http_client_factory: Callable[[], SafeHttpClient] | None = None,
    tela_serve_manager: Any | None = None,
    scene_service: Any | None = None,
) -> ProviderRegistry:
    """Register all canonical core capabilities into a ProviderRegistry."""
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
    reg.register(QwenTtsProvider(settings_repo=settings_repo, artifacts_root=artifacts_root))
    reg.register(MusicProvider(settings_repo=settings_repo, artifacts_root=artifacts_root))
    reg.register(AudioCppTtsProvider(settings_repo=settings_repo, artifacts_root=artifacts_root))
    from backend.engine.providers.blender import BlenderProvider
    reg.register(BlenderProvider(settings_repo=settings_repo, artifacts_root=artifacts_root))
    reg.register(
        CodeWorkerProvider(
            js_worker=js_worker,
            video_postprocess=VideoPostprocessHost(
                settings_repo=settings_repo,
                artifacts_root=artifacts_root,
                serve_manager=tela_serve_manager,
            ),
            image_process=ImageProcessHost(artifacts_root=artifacts_root),
        )
    )
    reg.register(SceneProvider(scene_service=scene_service))
    return reg
