"""Outbound MCP tool invocation provider (Streamable HTTP)."""
from __future__ import annotations
from collections.abc import Awaitable
from collections.abc import Callable
from backend.engine.archived_media import media_items
import os
from backend.engine.archived_media import resolve_media_files
import secrets
from hashlib import sha256
from uuid import uuid4

import asyncio
import base64
from dataclasses import dataclass
from io import BytesIO
import json
from pathlib import Path
import re
import time
from typing import Any
from urllib.parse import urlsplit

import httpx
from PIL import Image, UnidentifiedImageError

from backend.core.errors import ApiError
from backend.core.logging import log
from backend.engine.contracts import ExternalReceiptState, ProviderContext, ProviderOutcome
from backend.engine.http_client import ExternalTransportError, SafeHttpClient

from .common import (
    _TEMPLATE_RE,
    _image_extension,
    _json_pointer,
    _media_collection,
    _provider_failure,
    _safe_provider_message,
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
_TASK_ID_RE = re.compile(r"(?:call\s+generation_result\s+with\s+id\s+)?['\"]?([A-Za-z0-9_.:-]{8,})['\"]?", re.IGNORECASE)
_PENDING_TEXT_RE = re.compile(r"queued|running|pending|still", re.IGNORECASE)
_CONTENT_POLICY_RE = re.compile(
    r"防护限制|青少年与儿童形象|content_policy_violation|safety\s+system|violates\s+our\s+usage\s+policies|content\s+policy",
    re.IGNORECASE,
)
_TRANSIENT_POLL_ERROR_RE = re.compile(
    r"\b(?:502|503|504)\b|bad\s+gateway|gateway\s+timeout|service\s+unavailable|\beof\b|connection\s+reset",
    re.IGNORECASE,
)
_MAX_TRANSIENT_POLL_ERRORS = 3


def _is_content_policy_error(text: str) -> bool:
    return bool(text and _CONTENT_POLICY_RE.search(text))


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

    @staticmethod
    def _extract_reference_data_url(item: Any) -> str | None:
        if isinstance(item, str):
            return item.strip() if item.lstrip().lower().startswith("data:") else None
        if not isinstance(item, dict):
            return None
        raw_kind = item.get("kind") or item.get("mediaKind")
        if isinstance(raw_kind, str) and raw_kind not in ("", "image", "media"):
            return None
        for key in ("dataUrl", "url"):
            val = item.get(key)
            if isinstance(val, str) and val.lstrip().lower().startswith("data:"):
                return val.strip()
        locator = item.get("locator")
        if isinstance(locator, dict) and locator.get("type") in ("data_url", "dataUrl", "url"):
            val = locator.get("value")
            if isinstance(val, str) and val.lstrip().lower().startswith("data:"):
                return val.strip()
        return None

    @staticmethod
    def _extract_reference_http_url(item: Any) -> str | None:
        raw: str | None = None
        if isinstance(item, str):
            raw = item.strip()
        elif isinstance(item, dict):
            raw_kind = item.get("kind") or item.get("mediaKind")
            if isinstance(raw_kind, str) and raw_kind not in ("", "image", "media"):
                return None
            locator = item.get("locator")
            if isinstance(locator, dict):
                if locator.get("type") == "url" and isinstance(locator.get("value"), str):
                    raw = locator["value"].strip()
            elif isinstance(item.get("url"), str):
                raw = item["url"].strip()
        if not raw or not raw.lower().startswith(("http://", "https://")):
            return None
        return raw

    async def _download_reference_image(self, url: str, *, cancel_event: asyncio.Event) -> bytes:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
            raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 参考图片地址无效")
        from backend.core.config import is_loopback_host
        from backend.core.security import validate_public_http_url

        loopback = is_loopback_host(parsed.hostname)
        if not loopback:
            validate_public_http_url(url)
        client = self._http
        if client is None and self._http_factory is not None:
            client = self._http_factory()
        if client is None:
            client = SafeHttpClient(allow_loopback_hosts=loopback, timeout_seconds=60.0)
        response = await client.request(
            "GET",
            url,
            cancel_event=cancel_event,
            allow_loopback=loopback,
            idempotent_retries=1,
            max_response_bytes=_MCP_RESPONSE_MAX_BYTES,
        )
        if response.status_code >= 400:
            raise ApiError(502, "MCP_IMAGE_INVALID", f"下载 MCP 参考图片失败：HTTP {response.status_code}")
        length = response.headers.get("content-length")
        if length and length.isdigit() and int(length) > _MCP_IMAGE_MAX_BYTES:
            raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 参考图片超过 20MB")
        data = response.content
        if not data or len(data) > _MCP_IMAGE_MAX_BYTES:
            raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 参考图片为空或超过 20MB")
        if not _image_extension(data):
            raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 参考图片格式不受支持")
        return data

    async def _apply_reference_images(self, ctx: ProviderContext, args: dict[str, Any]) -> None:
        mappings = self._normalize_reference_image_mappings(ctx.config)
        if not mappings:
            return
        run_dir = self._run_dir(ctx)
        media_root = (run_dir / "outputs" / "media").resolve()
        mime_by_ext = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
            ".avif": "image/avif",
        }
        total_bytes = 0

        def _archive_inline_bytes(data: bytes, ext: str) -> Path:
            media_root.mkdir(parents=True, exist_ok=True)
            filename = f"ref-{sha256(data).hexdigest()[:16]}{ext}"
            target = media_root / filename
            if not target.exists():
                target.write_bytes(data)
            return target

        def _validate_image_bytes(data: bytes, fallback_ext: str = "") -> tuple[str, str]:
            nonlocal total_bytes
            if not data or len(data) > _MCP_IMAGE_MAX_BYTES:
                raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 参考图片为空或超过 20MB")
            total_bytes += len(data)
            if total_bytes > _MCP_TOTAL_IMAGE_MAX_BYTES:
                raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 参考图片总大小超过 64MB")
            ext = _image_extension(data) or fallback_ext.lower()
            mime = mime_by_ext.get(ext)
            if mime is None:
                raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 参考图片格式不受支持")
            return ext, mime

        for mapping in mappings:
            raw_value = ctx.inputs.get(mapping["inputKey"])
            items = media_items(raw_value)
            if not items:
                continue
            if len(items) > mapping["maxItems"]:
                raise ApiError(400, "MCP_IMAGE_INVALID", f"MCP 参考图片数量超过 {mapping['maxItems']} 张限制")
            mode = mapping["mode"]
            encoded: list[str] = []
            for item in items:
                data_url = self._extract_reference_data_url(item)
                if data_url is not None:
                    header, sep, b64_payload = data_url.partition(",")
                    if not sep or ";base64" not in header.lower():
                        raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 参考图片 data URL 仅支持 base64 编码")
                    try:
                        data = base64.b64decode(re.sub(r"\s+", "", b64_payload), validate=True)
                    except Exception as exc:
                        raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 参考图片 base64 解码失败") from exc
                    ext, mime = _validate_image_bytes(data)
                    if mode == "data_url":
                        encoded.append(f"data:{mime};base64," + base64.b64encode(data).decode("ascii"))
                    elif mode == "url":
                        target = _archive_inline_bytes(data, ext)
                        encoded.append(f"/api/v1/runs/{ctx.run_id}/media/{target.name}")
                    else:
                        target = _archive_inline_bytes(data, ext)
                        encoded.append(str(target))
                    continue

                resolved_path: Path | None = None
                try:
                    resolved_files = resolve_media_files([item], kind="image", run_dir=run_dir, max_items=1)
                    resolved_path = resolved_files[0] if resolved_files else None
                except ApiError:
                    resolved_path = None

                if resolved_path is not None:
                    if mode == "path":
                        encoded.append(str(resolved_path))
                    elif mode == "url":
                        if not resolved_path.is_relative_to(media_root):
                            raise ApiError(400, "MCP_IMAGE_INVALID", "MCP url 模式参考图必须位于本次运行 media 目录")
                        encoded.append(f"/api/v1/runs/{ctx.run_id}/media/{resolved_path.name}")
                    else:
                        data = resolved_path.read_bytes()
                        _, mime = _validate_image_bytes(data, fallback_ext=resolved_path.suffix)
                        encoded.append(f"data:{mime};base64," + base64.b64encode(data).decode("ascii"))
                    continue

                http_url = self._extract_reference_http_url(item)
                if http_url is not None:
                    if mode == "url":
                        parsed = urlsplit(http_url)
                        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
                            raise ApiError(400, "MCP_IMAGE_INVALID", "MCP 参考图片地址无效")
                        from backend.core.config import is_loopback_host
                        from backend.core.security import validate_public_http_url

                        if not is_loopback_host(parsed.hostname):
                            validate_public_http_url(http_url)
                        encoded.append(http_url)
                    else:
                        data = await self._download_reference_image(http_url, cancel_event=ctx.cancel_event)
                        ext, mime = _validate_image_bytes(data)
                        if mode == "data_url":
                            encoded.append(f"data:{mime};base64," + base64.b64encode(data).decode("ascii"))
                        else:
                            target = _archive_inline_bytes(data, ext)
                            encoded.append(str(target))
                    continue

                raise ApiError(
                    400,
                    "MCP_IMAGE_INVALID",
                    "MCP 参考图片无效：仅支持已归档图片、跨运行/素材媒体 URL、data URL 或 http(s) 图片地址",
                )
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
        consecutive_transient_errors = 0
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
            try:
                result = await client.call_tool(task_result_tool, {task_id_argument: task_id})
            except ExternalTransportError as err:
                remaining_after = deadline - asyncio.get_running_loop().time()
                if consecutive_transient_errors < _MAX_TRANSIENT_POLL_ERRORS and remaining_after > poll_interval_seconds:
                    consecutive_transient_errors += 1
                    log(
                        "warn",
                        "mcp.task_poll_retry",
                        stepId=ctx.step_id,
                        itemKey=ctx.item_key,
                        taskId=task_id,
                        attempt=consecutive_transient_errors,
                        errorCode=err.code,
                    )
                    continue
                raise
            text = _content_text(result.as_result)
            status = ""
            structured = result.structured_content or {}
            if isinstance(structured.get("status"), str):
                status = structured["status"].strip().lower()
            if result.is_error:
                if status in {"queued", "running", "pending"} or _PENDING_TEXT_RE.search(text):
                    consecutive_transient_errors = 0
                    continue
                if _is_content_policy_error(text):
                    raise ApiError(
                        400,
                        "UPSTREAM_CONTENT_POLICY_REJECTED",
                        f"上游内容安全拦截（请调整提示词后重试）：{_safe_provider_message(text)}",
                    )
                if _TRANSIENT_POLL_ERROR_RE.search(text) and consecutive_transient_errors < _MAX_TRANSIENT_POLL_ERRORS:
                    consecutive_transient_errors += 1
                    log(
                        "warn",
                        "mcp.task_poll_retry",
                        stepId=ctx.step_id,
                        itemKey=ctx.item_key,
                        taskId=task_id,
                        attempt=consecutive_transient_errors,
                        errorCode="TRANSIENT_POLL_ERROR",
                    )
                    continue
                raise ApiError(502, "MCP_TASK_RESULT_UNAVAILABLE", _safe_provider_message(text or "MCP 任务结果不可用"))
            consecutive_transient_errors = 0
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
                await self._apply_reference_images(ctx, args)
                self._write_marker(marker_path, {"status": "submitting", "toolName": tool_name})
                submitted = True
                result = await client.call_tool(tool_name, args)
                if result.is_error:
                    self._write_marker(marker_path, {"status": "failed", "toolName": tool_name})
                    raw_msg = _content_text(result.as_result)
                    safe_msg = _safe_provider_message(raw_msg, connection["token"])
                    if _is_content_policy_error(raw_msg):
                        return _provider_failure(
                            "UPSTREAM_CONTENT_POLICY_REJECTED",
                            f"上游内容安全拦截（不可自动重试，请调整人物年龄/服饰/动作描述）：{safe_msg}",
                        )
                    return _provider_failure("MCP_TOOL_ERROR", safe_msg)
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
                detail = _content_text(result.as_result)
                safe_detail = _safe_provider_message(detail or "MCP 任务结果不可用", connection.get("token") or "")
                if _is_content_policy_error(detail):
                    return _provider_failure(
                        "UPSTREAM_CONTENT_POLICY_REJECTED",
                        f"上游内容安全拦截（不可自动重试，请调整人物年龄/服饰/动作描述）：{safe_detail}",
                        outcome_unknown=False,
                    )
                return _provider_failure("MCP_TASK_RESULT_UNAVAILABLE", safe_detail, outcome_unknown=submitted)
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
