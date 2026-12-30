"""Executable ``core.comfyui`` provider: workflow binding, upload, submit, poll and archive.

The historical Node implementation (git 3d8be59, server/execution/comfyStep.ts and
comfyWorkflow.ts) is ported here in its minimal viable shape: API/UI workflow
conversion, input bindings (literals, run inputs and uploaded media), a single
``/prompt`` submission with ``client_id``, bounded back-off polling of
``/history/<prompt_id>``, and archiving of produced media under the run directory.

Deliberately not ported: V3 dynamic-combo schema introspection, bypass/muted
subgraph expansion, static-switch specialization, package ``transform`` hooks,
video/audio-specific loader rewriting and the historical retry/interrupt policy.
"""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
import re
import secrets
from typing import Any
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx

from backend.core.errors import ApiError
from backend.engine.archived_media import media_collection
from backend.engine.contracts import (
    ExternalReceiptRecord,
    ExternalReceiptState,
    GpuMode,
    ProviderContext,
    ProviderOutcome,
)
from backend.engine.http_client import ExternalTransportError, SafeHttpClient


_IMAGE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"RIFF", ".webp"),
    (b"BM", ".bmp"),
)


def _provider_failure(
    code: str, message: str, *, outcome_unknown: bool = False, external_id: str | None = None
) -> ProviderOutcome:
    return ProviderOutcome(
        status="failed", outputs={}, external_id=external_id,
        outcome_unknown=outcome_unknown, error_code=code, error_message=message,
        receipt_state=ExternalReceiptState.UNKNOWN if outcome_unknown else ExternalReceiptState.FAILED,
    )


def _safe_provider_message(value: Any, limit: int = 400) -> str:
    text = str(value or "")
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


def _media_collection(kind: str, filenames: list[str], run_id: Any) -> dict[str, Any]:
    return media_collection(kind, filenames, run_id)


_COMFY_SOCKET_TYPES = frozenset(
    {
        "*", "MODEL", "CLIP", "CLIP_VISION", "CLIP_VISION_OUTPUT", "CONDITIONING", "VAE",
        "VAE_APPROX", "LATENT", "LATENT_UPSCALE_MODEL", "IMAGE", "MASK", "VIDEO", "AUDIO",
        "SAMPLER", "SIGMAS", "NOISE", "GUIDER", "CONTROL_NET", "STYLE_MODEL", "GLIGEN",
        "UPSCALE_MODEL",
    }
)
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif"})
_VIDEO_SUFFIXES = frozenset({".avi", ".m4v", ".mkv", ".mov", ".mp4", ".webm"})
_AUDIO_SUFFIXES = frozenset({".aac", ".aif", ".aiff", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav"})
_MAX_IMAGE_BYTES = 100 * 1024 * 1024
_MAX_VIDEO_BYTES = 500 * 1024 * 1024
_MAX_AUDIO_BYTES = 100 * 1024 * 1024
_MAX_UPLOAD_BYTES = 500 * 1024 * 1024
_MAX_HISTORY_BYTES = 8 * 1024 * 1024
_CLIENT_ID = "zane-aigc-studio"
# Only these terminal markers end history polling; a bare ``outputs`` dict is NOT
# proof of completion because ComfyUI streams partial outputs while running.
_DONE_STATUS_STRINGS = frozenset({"success", "complete", "completed", "succeeded", "done"})


def _coerce_literal(raw: Any, declared_type: str) -> Any:
    """Parse a scene's ``literalValue`` using the binding's declared type."""
    kind = str(declared_type or "").strip().lower()
    if kind == "boolean":
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() in {"1", "true", "yes", "on"}
    if kind in {"number", "integer", "float"}:
        try:
            number = float(str(raw).strip())
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "COMFYUI_INVALID_BINDING", f"绑定字面量不是有效数字: {raw}") from exc
        return int(number) if number.is_integer() and kind == "integer" else number
    return "" if raw is None else str(raw)


def _media_kind(declared_type: Any, filename: str = "") -> str | None:
    kind = str(declared_type or "").strip().lower()
    if kind in {"image", "image_list"}:
        return "image"
    if kind in {"video", "video_list"}:
        return "video"
    if kind in {"audio", "audio_list"}:
        return "audio"
    suffix = Path(filename).suffix.lower()
    if suffix in _VIDEO_SUFFIXES:
        return "video"
    if suffix in _AUDIO_SUFFIXES:
        return "audio"
    if suffix in _IMAGE_SUFFIXES:
        return "image"
    return None


def _media_items(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    if isinstance(value, dict) and isinstance(value.get("items"), list):
        return list(value["items"])
    if isinstance(value, list):
        return value
    return [value]


def _resolve_media_files(value: Any, *, kind: str, run_dir: Path, max_items: int) -> list[Path]:
    """Resolve run-archived media exactly like the other media-capable providers."""
    items = _media_items(value)
    if len(items) > max_items:
        raise ApiError(400, "COMFYUI_INVALID_INPUT", f"ComfyUI {kind} 媒体数量超限")
    files: list[Path] = []
    allowed_roots = [(run_dir / "inputs" / "files").resolve(), (run_dir / "outputs" / "media").resolve()]
    for item in items:
        candidate: str | None = None
        if isinstance(item, str):
            candidate = item
        elif isinstance(item, dict):
            locator = item.get("locator") if isinstance(item.get("locator"), dict) else item
            locator_type = locator.get("type") if isinstance(locator, dict) else None
            if locator_type == "path" and isinstance(locator.get("value"), str):
                candidate = locator["value"]
            elif locator_type == "url" and isinstance(locator.get("value"), str):
                match = re.fullmatch(
                    r"/api/(?:v1|workflows)/runs/([^/]+)/media/([A-Za-z0-9_.-]+)", locator["value"]
                )
                if match and match.group(1) == run_dir.name:
                    candidate = str(run_dir / "outputs" / "media" / match.group(2))
            elif isinstance(item.get("filename"), str):
                candidate = str(run_dir / "outputs" / "media" / item["filename"])
        if not candidate or not Path(candidate).is_absolute():
            raise ApiError(400, "COMFYUI_INVALID_INPUT", f"ComfyUI {kind} 需要本次运行已归档的媒体")
        resolved = Path(candidate).resolve()
        if not any(resolved.is_relative_to(root) for root in allowed_roots) or not resolved.is_file():
            raise ApiError(400, "COMFYUI_INVALID_INPUT", f"ComfyUI {kind} 媒体不在本次运行归档目录内")
        files.append(resolved)
    return files


def _locator_matches_run(locator: dict[str, Any], run_id: Any, allowed_roots: list[Path]) -> bool:
    """Whether a persisted media locator still points inside *this* run's archives."""
    value = locator.get("value")
    if not isinstance(value, str) or not value:
        return False
    locator_type = locator.get("type")
    if locator_type == "url":
        match = re.match(r"/api/(?:v1|workflows)/runs/([^/]+)/media/", value)
        return bool(match and match.group(1) == str(run_id))
    if locator_type == "path":
        try:
            resolved = Path(value).resolve()
        except (OSError, ValueError):
            return False
        return any(resolved.is_relative_to(root) for root in allowed_roots)
    return False


def _workflow_api_path(workflow_file: str) -> str:
    """Mirror the historical double-encoded ComfyUI userdata path convention."""
    if not workflow_file or ".." in workflow_file or workflow_file.startswith("/") or "\\" in workflow_file:
        raise ApiError(400, "COMFYUI_INVALID_WORKFLOW", "ComfyUI 工作流文件名无效")
    return "%252F".join(quote(segment, safe="") for segment in f"workflows/{workflow_file}".split("/"))


def _collect_media(value: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    queue = [value]
    while queue:
        item = queue.pop(0)
        if isinstance(item, list):
            queue.extend(item)
            continue
        if isinstance(item, dict) and isinstance(item.get("filename"), str) and item["filename"]:
            found.append(
                {
                    "filename": item["filename"],
                    "subfolder": str(item.get("subfolder") or ""),
                    "type": str(item.get("type") or "output"),
                }
            )
    return found


class ComfyUiProvider:
    capability_id = "core.comfyui"
    gpu_mode: GpuMode = "shared"
    external_receipt_required = True

    def __init__(
        self,
        http_client: SafeHttpClient | None = None,
        *,
        settings_repo: Any | None = None,
        artifacts_root: Path | None = None,
        http_client_factory: Callable[[], SafeHttpClient] | None = None,
        poll_interval_seconds: float = 1.0,
        poll_max_interval_seconds: float = 5.0,
    ) -> None:
        self._http = http_client
        self._settings = settings_repo
        self._artifacts_root = artifacts_root
        self._http_factory = http_client_factory
        self._owned_clients: set[SafeHttpClient] = set()
        self._dirty_base_urls: dict[str, bool] = {}
        self._poll_interval = max(0.2, min(30.0, float(poll_interval_seconds)))
        self._poll_max_interval = max(self._poll_interval, min(30.0, float(poll_max_interval_seconds)))

    # ---- configuration -------------------------------------------------

    async def validate_config(self, config: dict[str, Any]) -> None:
        for key in ("baseUrl", "workflowFile"):
            value = config.get(key)
            if value is not None and not isinstance(value, str):
                raise ApiError(400, "INVALID_COMFYUI_CONFIG", f"{key} 必须为字符串")
        bindings = config.get("bindings")
        if bindings is not None and not isinstance(bindings, list):
            raise ApiError(400, "INVALID_COMFYUI_CONFIG", "bindings 必须为数组")
        allow_loopback = config.get("allowLoopback", False)
        if not isinstance(allow_loopback, bool):
            raise ApiError(400, "INVALID_COMFYUI_CONFIG", "allowLoopback 必须为布尔值")
        counts = config.get("outputMediaCounts")
        if counts is not None and (
            not isinstance(counts, dict)
            or len(counts) > 64
            or any(
                not isinstance(key, str)
                or not key
                or isinstance(value, bool)
                or not isinstance(value, int)
                or not 0 <= value <= 144
                for key, value in counts.items()
            )
        ):
            raise ApiError(400, "INVALID_COMFYUI_CONFIG", "outputMediaCounts 必须是 0–144 的整数映射（最多 64 个输出）")

    async def _resolve_base_url(self, config: dict[str, Any]) -> tuple[str, bool]:
        """Return the effective base URL and whether it came from operator settings."""
        base = str(config.get("baseUrl") or "").strip().rstrip("/")
        nested = config.get("comfyui") if isinstance(config.get("comfyui"), dict) else {}
        if not base:
            base = str(nested.get("baseUrl") or "").strip().rstrip("/")
        from_settings = False
        if not base and self._settings is not None:
            row = await self._settings.get("connections")
            if row is not None and isinstance(row.value, dict):
                base = str(row.value.get("comfyuiBaseUrl") or "").strip().rstrip("/")
                from_settings = bool(base)
        if not base:
            raise ApiError(409, "COMFYUI_NOT_CONFIGURED", "ComfyUI 地址未配置")
        parts = urlsplit(base)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
            raise ApiError(400, "COMFYUI_INVALID_URL", "ComfyUI 地址必须为无凭据、无查询串的 http(s) URL")
        return base, from_settings

    @staticmethod
    async def _loopback_allowed(
        config: dict[str, Any], base_url: str, *, from_settings: bool
    ) -> bool:
        """Loopback is opt-in per step, except for the operator-configured address.

        The default ``comfyuiBaseUrl`` is ``http://127.0.0.1:8188`` and scenes do not
        carry ``allowLoopback``, so trusting the settings document keeps the default
        scene runnable without widening the shared transport's SSRF policy.
        """
        from backend.core.config import is_loopback_host

        host = urlsplit(base_url).hostname or ""
        allow_loopback = bool(config.get("allowLoopback", False))
        if not allow_loopback and from_settings and is_loopback_host(host):
            allow_loopback = True
        if allow_loopback and not is_loopback_host(host):
            from backend.core.security import validate_public_http_url

            validate_public_http_url(base_url)
        return allow_loopback

    async def _timeout_seconds(self, config: dict[str, Any]) -> float:
        raw_seconds = config.get("timeoutSeconds")
        if isinstance(raw_seconds, (int, float)) and not isinstance(raw_seconds, bool) and raw_seconds > 0:
            return float(min(raw_seconds, 4 * 3600))
        minutes: Any = config.get("timeoutMinutes")
        nested = config.get("comfyui") if isinstance(config.get("comfyui"), dict) else {}
        if minutes is None:
            minutes = nested.get("timeoutMinutes")
        if minutes is None and self._settings is not None:
            row = await self._settings.get("connections")
            if row is not None and isinstance(row.value, dict):
                minutes = row.value.get("workflowTimeoutMinutes")
        value = int(minutes) if isinstance(minutes, (int, float)) and not isinstance(minutes, bool) else 30
        return float(max(30, min(value, 240)) * 60)

    def _acquire_client(self, base_url: str, *, allow_loopback: bool) -> tuple[SafeHttpClient, bool]:
        """Pick the transport for this invocation, returning ``(client, owned)``.

        A loopback target always gets a provider-owned ``allow_loopback_hosts`` client so
        the shared registry transport keeps rejecting loopback for every other provider.
        """
        from backend.core.config import is_loopback_host

        if allow_loopback and is_loopback_host(urlsplit(base_url).hostname or ""):
            client = SafeHttpClient(allow_loopback_hosts=True, timeout_seconds=120.0)
            self._owned_clients.add(client)
            return client, True
        if self._http is not None:
            return self._http, False
        if self._http_factory is not None:
            client = self._http_factory()
            if client is not None:
                self._owned_clients.add(client)
                return client, True
        client = SafeHttpClient(timeout_seconds=120.0)
        self._owned_clients.add(client)
        return client, True

    async def _release_client(self, client: SafeHttpClient, owned: bool) -> None:
        if not owned:
            return
        self._owned_clients.discard(client)
        try:
            await client.aclose()
        except (Exception, asyncio.CancelledError):
            pass

    def has_resident_vram(self) -> bool:
        """Return True if any ComfyUI instance was used since the last GPU yield."""
        return bool(self._dirty_base_urls)

    async def yield_gpu(self) -> None:
        """Ask ComfyUI instances used since the last yield to unload models and free VRAM."""
        if not self._dirty_base_urls:
            return
        targets = list(self._dirty_base_urls.items())
        self._dirty_base_urls.clear()
        for base_url, allow_loopback in targets:
            client, owned = self._acquire_client(base_url, allow_loopback=allow_loopback)
            try:
                await client.request(
                    "POST",
                    f"{base_url}/free",
                    allow_loopback=allow_loopback,
                    timeout_seconds=5.0,
                    idempotent_retries=0,
                    json_body={"unload_models": True, "free_memory": True},
                    max_response_bytes=64 * 1024,
                )
            except Exception:
                # Best-effort: ComfyUI may already be stopped or unreachable; never block the next GPU step.
                pass
            finally:
                await self._release_client(client, owned)

    async def close(self) -> None:
        """Close transports this provider created so hot updates do not leak pools."""
        for client in list(self._owned_clients):
            await self._release_client(client, True)

    def _run_dir(self, ctx: ProviderContext) -> Path:
        if self._artifacts_root is None:
            raise ApiError(503, "ARTIFACTS_UNAVAILABLE", "运行归档目录未配置")
        root = self._artifacts_root.resolve()
        target = (root / str(ctx.run_id)).resolve()
        if target == root or not target.is_relative_to(root):
            raise ApiError(400, "ARTIFACTS_UNAVAILABLE", "运行归档目录越界")
        target.mkdir(parents=True, exist_ok=True)
        return target

    @staticmethod
    async def _request(
        client: SafeHttpClient,
        method: str,
        url: str,
        *,
        ctx: ProviderContext,
        allow_loopback: bool,
        timeout_seconds: float,
        **kwargs: Any,
    ) -> httpx.Response:
        response = await client.request(
            method,
            url,
            cancel_event=ctx.cancel_event,
            allow_loopback=allow_loopback,
            timeout_seconds=timeout_seconds,
            idempotent_retries=0,
            **kwargs,
        )
        return response

    # ---- workflow conversion -------------------------------------------

    @staticmethod
    def _api_graph(payload: Any) -> dict[str, dict[str, Any]]:
        root = payload.get("prompt") if isinstance(payload, dict) and isinstance(payload.get("prompt"), dict) else payload
        if not isinstance(root, dict):
            return {}
        graph: dict[str, dict[str, Any]] = {}
        for node_id, node in root.items():
            if isinstance(node, dict) and isinstance(node.get("class_type"), str) and isinstance(node.get("inputs"), dict):
                graph[str(node_id)] = deepcopy(node)
        return graph

    @staticmethod
    def _ui_graph(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Convert a ComfyUI canvas export into the API prompt graph."""
        nodes = payload.get("nodes")
        if not isinstance(nodes, list):
            return {}
        raw_links = payload.get("links") if isinstance(payload.get("links"), list) else []
        links: dict[Any, tuple[Any, Any]] = {}
        for link in raw_links:
            if isinstance(link, (list, tuple)) and len(link) >= 3:
                links[link[0]] = (link[1], link[2])
            elif isinstance(link, dict) and "id" in link:
                links[link["id"]] = (link.get("origin_id"), link.get("origin_slot"))
        graph: dict[str, dict[str, Any]] = {}
        for node in nodes:
            if not isinstance(node, dict):
                continue
            node_type = node.get("type")
            if not isinstance(node_type, str) or not node_type.strip() or node_type in ("Note", "MarkdownNote"):
                continue
            if node.get("mode") in (2, 4) or node.get("mute") is True:
                continue
            node_id = str(node.get("id"))
            inputs: dict[str, Any] = {}
            widget_names: list[str] = []
            for item in node.get("inputs") if isinstance(node.get("inputs"), list) else []:
                if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                    continue
                link_id = item.get("link")
                if link_id is not None and link_id in links:
                    origin_id, origin_slot = links[link_id]
                    inputs[item["name"]] = [str(origin_id), origin_slot]
                    continue
                widget = item.get("widget")
                if isinstance(widget, dict) and isinstance(widget.get("name"), str):
                    widget_names.append(widget["name"])
                elif str(item.get("type") or "").upper() not in _COMFY_SOCKET_TYPES:
                    widget_names.append(item["name"])
            named = node.get("widgets_values_named") if isinstance(node.get("widgets_values_named"), dict) else {}
            for name, value in named.items():
                if isinstance(name, str):
                    inputs[name] = value
            raw_values = node.get("widgets_values")
            if isinstance(raw_values, list) and not any(
                isinstance(v, dict) and isinstance(v.get("name"), str) for v in raw_values
            ):
                for index, value in enumerate(raw_values):
                    if index >= len(widget_names):
                        break
                    name = widget_names[index]
                    if name not in named and name not in inputs:
                        inputs[name] = value
            elif isinstance(raw_values, list):
                for item in raw_values:
                    if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"] not in inputs:
                        inputs[item["name"]] = item.get("value")
            graph[node_id] = {"class_type": node_type, "inputs": inputs}
        return graph

    @classmethod
    def _convert_workflow(cls, payload: Any) -> dict[str, dict[str, Any]]:
        if not isinstance(payload, dict):
            raise ApiError(502, "COMFYUI_INVALID_WORKFLOW", "ComfyUI 工作流不是 JSON 对象")
        api_graph = cls._api_graph(payload)
        if api_graph and not isinstance(payload.get("nodes"), list):
            return api_graph
        graph = cls._ui_graph(payload) if isinstance(payload.get("nodes"), list) else {}
        if not graph and api_graph:
            return api_graph
        if not graph:
            raise ApiError(502, "COMFYUI_INVALID_WORKFLOW", "ComfyUI 工作流未找到可执行节点")
        return graph

    async def _fetch_workflow(
        self,
        client: SafeHttpClient,
        base_url: str,
        workflow_file: str,
        ctx: ProviderContext,
        *,
        allow_loopback: bool,
        timeout_seconds: float,
    ) -> dict[str, dict[str, Any]]:
        encoded = _workflow_api_path(workflow_file)
        payload: Any = None
        for prefix in ("/api/userdata/", "/userdata/"):
            try:
                response = await self._request(
                    client, "GET", f"{base_url}{prefix}{encoded}", ctx=ctx,
                    allow_loopback=allow_loopback, timeout_seconds=timeout_seconds,
                    max_response_bytes=16 * 1024 * 1024,
                )
            except ExternalTransportError:
                continue
            if not 200 <= response.status_code < 300:
                continue
            try:
                payload = response.json()
            except ValueError:
                continue
            if isinstance(payload, dict):
                break
        if not isinstance(payload, dict):
            raise ApiError(502, "COMFYUI_WORKFLOW_NOT_FOUND", f"无法读取 ComfyUI 工作流: {workflow_file}")
        return self._convert_workflow(payload)

    # ---- bindings -------------------------------------------------------

    @staticmethod
    def _binding_value(binding: dict[str, Any], inputs: dict[str, Any]) -> Any:
        if str(binding.get("valueSource") or "") == "literal":
            raw = binding.get("literalValue")
            if raw is None and binding.get("required") is not False:
                raise ApiError(400, "COMFYUI_BINDING_MISSING_VALUE", f"ComfyUI 必填绑定 {binding.get('key')} 取不到值")
            return None if raw is None else _coerce_literal(raw, str(binding.get("type") or ""))
        key = str(binding.get("key") or "")
        source_ref = str(binding.get("sourceRef") or "")
        value: Any = None
        if source_ref.startswith("input."):
            value = inputs.get(source_ref[6:])
        if value is None and key:
            value = inputs.get(key)
        if value is None and source_ref:
            value = inputs.get(source_ref)
        if value is None:
            value = inputs.get(source_ref.rsplit(".", 1)[-1])
        if value is None and binding.get("required") is not False:
            # Never write ``null`` into the graph: a required binding without a value is a
            # configuration error that must fail before anything is submitted.
            raise ApiError(
                400, "COMFYUI_BINDING_MISSING_VALUE",
                f"ComfyUI 必填绑定 {key or source_ref} 取不到值",
            )
        return value

    async def _upload_bytes(
        self,
        client: SafeHttpClient,
        base_url: str,
        ctx: ProviderContext,
        *,
        data: bytes,
        filename: str,
        mime: str,
        allow_loopback: bool,
        timeout_seconds: float,
    ) -> str:
        if not data:
            raise ApiError(400, "COMFYUI_EMPTY_UPLOAD", "ComfyUI 上传文件为空")
        if len(data) > _MAX_UPLOAD_BYTES:
            raise ApiError(400, "COMFYUI_UPLOAD_TOO_LARGE", "ComfyUI 上传文件超过大小限制")
        safe_name = Path(filename).name or "input.bin"
        response = await self._request(
            client, "POST", f"{base_url}/upload/image", ctx=ctx,
            allow_loopback=allow_loopback, timeout_seconds=timeout_seconds,
            form_data={"type": "input", "subfolder": "zane-studio", "overwrite": "false"},
            files=[("image", (safe_name, data, mime))], max_response_bytes=2 * 1024 * 1024,
        )
        if not 200 <= response.status_code < 300:
            raise ApiError(502, "COMFYUI_UPLOAD_FAILED", f"上传媒体到 ComfyUI 失败: HTTP {response.status_code}")
        try:
            uploaded = response.json()
        except ValueError as exc:
            raise ApiError(502, "COMFYUI_UPLOAD_FAILED", "ComfyUI 上传响应不是 JSON") from exc
        name = str(uploaded.get("name") or "") if isinstance(uploaded, dict) else ""
        if not name or any(part in (".", "..") or "/" in part or "\\" in part for part in Path(name).parts):
            raise ApiError(502, "COMFYUI_UPLOAD_FAILED", "ComfyUI 返回了无效的上传文件名")
        subfolder = str(uploaded.get("subfolder") or "") if isinstance(uploaded, dict) else ""
        if subfolder.startswith(("/", "\\")) or any(part in (".", "..") for part in subfolder.replace("\\", "/").split("/")):
            raise ApiError(502, "COMFYUI_UPLOAD_FAILED", "ComfyUI 返回了无效的上传目录")
        return "/".join(part for part in (subfolder.rstrip("/"), name) if part)

    async def _media_source_bytes(
        self,
        client: SafeHttpClient,
        base_url: str,
        ctx: ProviderContext,
        item: Any,
        kind: str,
        *,
        allow_loopback: bool,
        timeout_seconds: float,
    ) -> tuple[bytes, str, str]:
        limit = {"image": _MAX_IMAGE_BYTES, "video": _MAX_VIDEO_BYTES, "audio": _MAX_AUDIO_BYTES}[kind]
        is_comfy_attachment = (
            isinstance(item, dict)
            and isinstance(item.get("filename"), str)
            and item.get("filename")
            and not isinstance(item.get("locator"), dict)
            and str(item.get("type") or "") in ("input", "output")
        )
        if is_comfy_attachment:
            item = dict(item)
            query = (
                f"filename={quote(item['filename'], safe='')}"
                f"&subfolder={quote(str(item.get('subfolder') or ''), safe='')}"
                f"&type={quote(str(item.get('type') or 'output'), safe='')}"
            )
            response = await self._request(
                client, "GET", f"{base_url}/view?{query}", ctx=ctx,
                allow_loopback=allow_loopback, timeout_seconds=timeout_seconds,
                max_response_bytes=limit,
            )
            if not 200 <= response.status_code < 300:
                raise ApiError(502, "COMFYUI_MEDIA_FETCH_FAILED", f"读取 ComfyUI 媒体失败: HTTP {response.status_code}")
            data = response.content
            name = item["filename"]
        elif isinstance(item, str) and item.startswith("data:"):
            header, _, encoded = item.partition(",")
            if ";base64" not in header or not encoded:
                raise ApiError(400, "COMFYUI_INVALID_INPUT", "ComfyUI data URL 缺少 base64 数据")
            try:
                data = base64.b64decode(encoded, validate=True)
            except ValueError as exc:
                raise ApiError(400, "COMFYUI_INVALID_INPUT", "ComfyUI data URL base64 无效") from exc
            mime = header[5:].split(";")[0] or f"{kind}/octet-stream"
            ext = {"image": ".png", "video": ".mp4", "audio": ".wav"}[kind]
            return data, f"input{ext}", mime
        elif isinstance(item, str) and item.startswith(("http://", "https://")):
            response = await self._request(
                client, "GET", item, ctx=ctx, allow_loopback=allow_loopback,
                timeout_seconds=timeout_seconds, max_response_bytes=limit,
            )
            if not 200 <= response.status_code < 300:
                raise ApiError(502, "COMFYUI_MEDIA_FETCH_FAILED", f"下载媒体失败: HTTP {response.status_code}")
            data = response.content
            name = Path(urlsplit(item).path).name or f"input.{kind}"
        else:
            run_dir = self._run_dir(ctx)
            paths = _resolve_media_files(item, kind=kind, run_dir=run_dir, max_items=1)
            if not paths:
                raise ApiError(400, "COMFYUI_INVALID_INPUT", "ComfyUI 媒体输入为空")
            data = paths[0].read_bytes()
            name = paths[0].name
        if not data or len(data) > limit:
            raise ApiError(400, "COMFYUI_MEDIA_TOO_LARGE", f"ComfyUI {kind} 媒体为空或超限")
        from backend.core.mime import detect_media_mime_type

        return data, name, detect_media_mime_type("", name)

    async def _apply_bindings(
        self,
        client: SafeHttpClient,
        base_url: str,
        graph: dict[str, dict[str, Any]],
        bindings: list[dict[str, Any]],
        ctx: ProviderContext,
        *,
        allow_loopback: bool,
        timeout_seconds: float,
    ) -> None:
        for binding in bindings:
            if not isinstance(binding, dict) or str(binding.get("direction") or "input") != "input":
                continue
            node_id = str(binding.get("nodeId") or "")
            property_name = str(binding.get("property") or "")
            if not node_id or not property_name:
                raise ApiError(400, "COMFYUI_INVALID_BINDING", "ComfyUI 输入绑定缺少 nodeId 或 property")
            node = graph.get(node_id)
            if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
                raise ApiError(400, "COMFYUI_BINDING_TARGET_MISSING", f"ComfyUI 工作流缺少节点 {node_id}")
            node_inputs = node["inputs"]
            value = self._binding_value(binding, ctx.inputs)
            declared_kind = _media_kind(binding.get("type"))
            if declared_kind is None:
                declared_kind = _media_kind(None, str(value) if isinstance(value, str) else "")
            if declared_kind is not None:
                values = _media_items(value)
                if not values:
                    if binding.get("required") is not False:
                        raise ApiError(400, "COMFYUI_INVALID_INPUT", f"ComfyUI 绑定 {binding.get('key')} 缺少媒体输入")
                    # Optional binding with no input: leave the workflow default untouched.
                    # Writing an empty list here would turn the graph value into "" or drop it.
                    continue
                paths: list[str] = []
                for item in values:
                    data, filename, mime = await self._media_source_bytes(
                        client, base_url, ctx, item, declared_kind,
                        allow_loopback=allow_loopback, timeout_seconds=timeout_seconds,
                    )
                    paths.append(
                        await self._upload_bytes(
                            client, base_url, ctx, data=data, filename=filename, mime=mime,
                            allow_loopback=allow_loopback, timeout_seconds=timeout_seconds,
                        )
                    )
                self._assign_media_input(node_inputs, property_name, paths, declared_kind, graph)
                continue
            if value is None and binding.get("required") is False:
                continue
            converted = _coerce_literal(value, str(binding.get("type") or "")) if str(binding.get("valueSource") or "") == "literal" else value
            if property_name not in node_inputs:
                raise ApiError(400, "COMFYUI_BINDING_TARGET_MISSING", f"节点 {node_id} 没有输入属性 {property_name}")
            node_inputs[property_name] = converted

    @staticmethod
    def _assign_media_input(
        node_inputs: dict[str, Any], property_name: str, paths: list[str], kind: str, graph: dict[str, dict[str, Any]]
    ) -> None:
        if property_name in node_inputs:
            current = node_inputs[property_name]
            if len(paths) == 1:
                node_inputs[property_name] = paths[0]
            elif isinstance(current, list):
                node_inputs[property_name] = paths
            else:
                node_inputs[property_name] = ",".join(paths)
            return
        numbered = [name for name in node_inputs if re.fullmatch(re.escape(property_name) + r"\.\d+", name)]
        if numbered and paths:
            for name in numbered:
                node_inputs.pop(name, None)
            for index, path in enumerate(paths):
                node_inputs[f"{property_name}.{index}"] = path
            return
        if kind == "image" and paths:
            loader_ids: list[str] = []
            existing_ids = {int(key) for key in graph if str(key).isdigit()}
            next_id = max(existing_ids, default=0) + 1
            for path in paths:
                node_id = str(next_id)
                while node_id in graph:
                    next_id += 1
                    node_id = str(next_id)
                graph[node_id] = {"class_type": "LoadImage", "inputs": {"image": path, "upload": "image"}}
                loader_ids.append(node_id)
                next_id += 1
            if len(loader_ids) == 1:
                node_inputs[property_name] = [loader_ids[0], 0]
            else:
                combined = loader_ids[0]
                for loader in loader_ids[1:]:
                    batch_id = str(next_id)
                    while batch_id in graph:
                        next_id += 1
                        batch_id = str(next_id)
                    graph[batch_id] = {"class_type": "ImageBatch", "inputs": {"image1": [combined, 0], "image2": [loader, 0]}}
                    combined = batch_id
                    next_id += 1
                node_inputs[property_name] = [combined, 0]
            return
        if not paths:
            node_inputs.pop(property_name, None)
            return
        raise ApiError(400, "COMFYUI_BINDING_TARGET_MISSING", f"节点输入 {property_name} 不支持 {kind} 列表")

    # ---- submit / poll / archive ----------------------------------------

    async def _submit(
        self,
        client: SafeHttpClient,
        base_url: str,
        graph: dict[str, dict[str, Any]],
        ctx: ProviderContext,
        *,
        allow_loopback: bool,
        timeout_seconds: float,
    ) -> str:
        response = await self._request(
            client, "POST", f"{base_url}/prompt", ctx=ctx, allow_loopback=allow_loopback,
            timeout_seconds=timeout_seconds,
            json_body={"prompt": graph, "client_id": _CLIENT_ID},
            max_response_bytes=2 * 1024 * 1024,
        )
        if not 200 <= response.status_code < 300:
            detail = ""
            try:
                body = response.json()
                if isinstance(body, dict):
                    detail = _safe_provider_message(str(body.get("error") or body.get("error_message") or ""))
            except ValueError:
                pass
            raise ApiError(502, "COMFYUI_SUBMIT_FAILED", f"提交 ComfyUI 任务失败: HTTP {response.status_code}{': ' + detail if detail else ''}")
        try:
            body = response.json()
        except ValueError as exc:
            raise ApiError(502, "COMFYUI_SUBMIT_FAILED", "ComfyUI /prompt 响应不是 JSON") from exc
        prompt_id = str(body.get("prompt_id") or "") if isinstance(body, dict) else ""
        if not prompt_id:
            raise ApiError(502, "COMFYUI_SUBMIT_FAILED", "ComfyUI 未返回 prompt_id")
        self._dirty_base_urls[base_url] = allow_loopback
        return prompt_id[:200]

    async def _poll_history(
        self,
        client: SafeHttpClient,
        base_url: str,
        prompt_id: str,
        ctx: ProviderContext,
        *,
        allow_loopback: bool,
        timeout_seconds: float,
    ) -> dict[str, Any] | None:
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        delay = self._poll_interval
        while True:
            if ctx.cancel_event.is_set():
                raise asyncio.CancelledError("Run cancelled during ComfyUI history polling")
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return None
            try:
                await asyncio.wait_for(asyncio.shield(ctx.cancel_event.wait()), timeout=min(delay, remaining))
                raise asyncio.CancelledError("Run cancelled during ComfyUI history polling")
            except asyncio.TimeoutError:
                pass
            delay = min(delay * 1.5, self._poll_max_interval)
            # Transport failures stay ``ExternalTransportError`` so the caller can keep the
            # receipt UNKNOWN (the job may still be running) instead of a definite failure.
            response = await self._request(
                client, "GET", f"{base_url}/history/{quote(prompt_id, safe='')}", ctx=ctx,
                allow_loopback=allow_loopback, timeout_seconds=min(timeout_seconds, max(1.0, remaining)),
                max_response_bytes=_MAX_HISTORY_BYTES,
            )
            if not 200 <= response.status_code < 300:
                raise ApiError(502, "COMFYUI_HISTORY_FAILED", f"查询 ComfyUI history 失败: HTTP {response.status_code}")
            try:
                body = response.json()
            except ValueError as exc:
                raise ApiError(502, "COMFYUI_HISTORY_FAILED", "ComfyUI history 响应不是 JSON") from exc
            entry = body.get(prompt_id) if isinstance(body, dict) else None
            if isinstance(entry, dict):
                status = entry.get("status") if isinstance(entry.get("status"), dict) else {}
                status_str = str(status.get("status_str") or "").strip().lower()
                if (
                    status_str == "error"
                    or status.get("completed") is True
                    or status_str in _DONE_STATUS_STRINGS
                ):
                    return entry

    async def _download_output(
        self,
        client: SafeHttpClient,
        base_url: str,
        ctx: ProviderContext,
        media: dict[str, Any],
        *,
        allow_loopback: bool,
        timeout_seconds: float,
    ) -> tuple[bytes, str]:
        query = (
            f"filename={quote(media['filename'], safe='')}"
            f"&subfolder={quote(str(media.get('subfolder') or ''), safe='')}"
            f"&type={quote(str(media.get('type') or 'output'), safe='')}"
        )
        response = await self._request(
            client, "GET", f"{base_url}/view?{query}", ctx=ctx, allow_loopback=allow_loopback,
            timeout_seconds=timeout_seconds, max_response_bytes=_MAX_VIDEO_BYTES,
        )
        if not 200 <= response.status_code < 300:
            raise ApiError(502, "COMFYUI_OUTPUT_DOWNLOAD_FAILED", f"下载 ComfyUI 产物失败: HTTP {response.status_code}")
        data = response.content
        if not data or len(data) > _MAX_VIDEO_BYTES:
            raise ApiError(502, "COMFYUI_OUTPUT_INVALID", "ComfyUI 产物为空或超过 500MB 限制")
        return data, media["filename"]

    async def _finish(
        self,
        client: SafeHttpClient,
        base_url: str,
        prompt_id: str,
        entry: dict[str, Any],
        ctx: ProviderContext,
        config: dict[str, Any],
        *,
        allow_loopback: bool,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        status = entry.get("status") if isinstance(entry.get("status"), dict) else {}
        if str(status.get("status_str") or "") == "error":
            detail = ""
            messages = status.get("messages") if isinstance(status.get("messages"), list) else []
            for message in messages:
                if isinstance(message, (list, tuple)) and len(message) > 1 and isinstance(message[1], dict):
                    error = message[1].get("exception_message") or message[1].get("message") or ""
                    if error:
                        detail = _safe_provider_message(error)
                        break
            raise ApiError(502, "COMFYUI_EXECUTION_FAILED", f"ComfyUI 任务执行失败 prompt_id={prompt_id}{': ' + detail if detail else ''}")
        outputs = entry.get("outputs") if isinstance(entry.get("outputs"), dict) else {}
        bindings = config.get("bindings")
        if not isinstance(bindings, list):
            bindings = (config.get("comfyui") or {}).get("bindings") if isinstance(config.get("comfyui"), dict) else []
        if not isinstance(bindings, list):
            bindings = []
        output_bindings = [b for b in bindings if isinstance(b, dict) and str(b.get("direction") or "") == "output"]
        run_dir = self._run_dir(ctx)
        media_dir = run_dir / "outputs" / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        if not media_dir.resolve().is_relative_to(run_dir.resolve()):
            raise ApiError(400, "ARTIFACTS_UNAVAILABLE", "运行媒体目录越界")
        result: dict[str, Any] = {"promptId": prompt_id}
        declared_ports = [p for p in ctx.output_ports if isinstance(p, dict) and isinstance(p.get("key"), str)]

        def is_optional_output(key: str) -> bool:
            """An output is optional if either its binding or its declared port says so."""
            if any(
                str(binding.get("key") or "") == key and binding.get("required") is False
                for binding in output_bindings
            ):
                return True
            return any(
                str(port.get("key")) == key and port.get("required") is False
                for port in declared_ports
            )

        async def archive(port_key: str, declared_kind: str | None, node_id: str, property_name: str) -> dict[str, Any] | None:
            node_output = outputs.get(node_id)
            if not isinstance(node_output, dict):
                return None
            root = node_output.get(property_name)
            media = _collect_media(root)
            if not media:
                ui = node_output.get("ui")
                if isinstance(ui, dict):
                    media = _collect_media(ui.get(property_name))
            if not media:
                for name, value in node_output.items():
                    candidates = _collect_media(value)
                    kind = declared_kind or _media_kind(None, candidates[0]["filename"] if candidates else "")
                    if candidates and (kind is None or _media_kind(None, candidates[0]["filename"]) == kind):
                        media = candidates
                        break
            if not media:
                return None
            kind = declared_kind or _media_kind(None, media[0]["filename"]) or "image"
            filenames: list[str] = []
            total = 0
            for item in media:
                if ctx.cancel_event.is_set():
                    raise asyncio.CancelledError("Run cancelled during ComfyUI output archival")
                data, filename = await self._download_output(
                    client, base_url, ctx, item,
                    allow_loopback=allow_loopback, timeout_seconds=timeout_seconds,
                )
                total += len(data)
                if total > _MAX_VIDEO_BYTES:
                    raise ApiError(502, "COMFYUI_OUTPUT_INVALID", "ComfyUI 产物总大小超过 500MB 限制")
                extension = _image_extension(data) or Path(filename).suffix.lower()
                if extension not in _IMAGE_SUFFIXES | _VIDEO_SUFFIXES | _AUDIO_SUFFIXES:
                    extension = ".bin" if kind == "video" else ".png" if kind == "image" else ".wav"
                produced_name = f"{uuid4().hex}{extension}"
                temporary = media_dir / f".{produced_name}.{secrets.token_hex(6)}.tmp"
                try:
                    temporary.write_bytes(data)
                    temporary.replace(media_dir / produced_name)
                finally:
                    temporary.unlink(missing_ok=True)
                filenames.append(produced_name)
            if not filenames:
                return None
            return _media_collection(kind, filenames, ctx.run_id)

        if output_bindings:
            for binding in output_bindings:
                key = str(binding.get("key") or "")
                port = next((p for p in declared_ports if p.get("key") == key), None)
                declared_kind = _media_kind(binding.get("type") or (port or {}).get("type"))
                node_id = str(binding.get("nodeId") or "")
                property_name = str(binding.get("property") or "")
                node_output = outputs.get(node_id)
                if declared_kind is None:
                    if isinstance(node_output, dict):
                        value = node_output.get(property_name)
                        if value is None and isinstance(node_output.get("ui"), dict):
                            value = node_output["ui"].get(property_name)
                        if value is not None:
                            result[key] = value
                    continue
                archived = await archive(key, declared_kind, node_id, property_name)
                if archived is None:
                    if is_optional_output(key):
                        continue
                    raise ApiError(
                        502, "COMFYUI_OUTPUT_MISSING",
                        f"ComfyUI 未返回声明的输出 {key}（节点 {node_id} 属性 {property_name}）",
                    )
                result[key] = archived
        else:
            for port in declared_ports:
                key = str(port["key"])
                declared_kind = _media_kind(port.get("type"))
                if declared_kind is None:
                    continue
                archived = None
                for node_id, node_output in outputs.items():
                    if not isinstance(node_output, dict):
                        continue
                    archived = await archive(key, declared_kind, str(node_id), "")
                    if archived is not None:
                        break
                if archived is None:
                    if is_optional_output(key):
                        continue
                    raise ApiError(502, "COMFYUI_OUTPUT_MISSING", f"ComfyUI 未返回声明的输出 {key}")
                result[key] = archived
        for port in declared_ports:
            key = str(port["key"])
            if key in result or is_optional_output(key):
                continue
            raise ApiError(502, "COMFYUI_OUTPUT_MISSING", f"ComfyUI 未返回声明的输出 {key}")
        self._check_output_counts(result, config.get("outputMediaCounts"))
        return result

    @staticmethod
    def _check_output_counts(result: dict[str, Any], counts: Any) -> None:
        """Enforce ``outputMediaCounts`` per declared port; missing or extra media fails."""
        if not isinstance(counts, dict):
            return
        for key, expected in counts.items():
            if not isinstance(key, str) or isinstance(expected, bool) or not isinstance(expected, int):
                continue
            value = result.get(key)
            if isinstance(value, dict) and isinstance(value.get("items"), list):
                actual = len(value["items"])
            else:
                actual = 0 if value is None else 1
            if actual != expected:
                raise ApiError(
                    502, "COMFYUI_OUTPUT_COUNT_MISMATCH",
                    f"ComfyUI 输出 {key} 数量不符：期望 {expected}，实际 {actual}",
                )

    def _replayable_completed_outputs(self, saved: Any, ctx: ProviderContext, config: dict[str, Any]) -> bool:
        """A COMPLETED receipt may only be replayed if its declared outputs are still usable.

        Media filenames must still resolve to real files inside *this run's* archive,
        and any persisted locator must also point at this run (not another one);
        scalar ports must hold a value; declared counts must still match. Otherwise the
        caller must poll the external task again instead of trusting a stale receipt.
        """
        if not isinstance(saved, dict) or not saved:
            return False
        root = self._artifacts_root
        if root is None:
            return False
        resolved_root = root.resolve()
        run_dir = (resolved_root / str(ctx.run_id)).resolve()
        media_dir = (run_dir / "outputs" / "media").resolve()
        if not run_dir.is_relative_to(resolved_root) or not media_dir.is_relative_to(run_dir):
            return False

        declarations: dict[str, dict[str, Any]] = {}
        for port in ctx.output_ports:
            if isinstance(port, dict) and isinstance(port.get("key"), str) and port["key"]:
                declarations[port["key"]] = port
        bindings = config.get("bindings")
        if not isinstance(bindings, list):
            bindings = []
        for binding in bindings:
            if isinstance(binding, dict) and str(binding.get("direction") or "") == "output":
                key = str(binding.get("key") or "")
                if key:
                    declarations.setdefault(key, binding)

        for key, declaration in declarations.items():
            value = saved.get(key)
            if value is None:
                return False
            looks_media = isinstance(value, dict) and (
                value.get("__zaneRuntime") == "media"
                or "mediaKind" in value
                or isinstance(value.get("items"), list)
            )
            if _media_kind(declaration.get("type")) is None and not looks_media:
                continue
            items: Any = value.get("items") if isinstance(value, dict) else value
            if not isinstance(items, list) or not items:
                return False
            for item in items:
                filename = item.get("filename") if isinstance(item, dict) else item if isinstance(item, str) else None
                if not isinstance(filename, str) or not filename or Path(filename).name != filename:
                    return False
                if isinstance(item, dict) and isinstance(item.get("locator"), dict):
                    if not _locator_matches_run(
                        item["locator"], ctx.run_id,
                        [(run_dir / "inputs" / "files").resolve(), media_dir],
                    ):
                        return False
                archived = (media_dir / filename).resolve()
                if not archived.is_relative_to(media_dir) or not archived.is_file():
                    return False
        try:
            self._check_output_counts(saved, config.get("outputMediaCounts"))
        except ApiError:
            return False
        return True

    # ---- provider entrypoint --------------------------------------------

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        prompt_id: str | None = None
        submitted = False
        client: SafeHttpClient | None = None
        owned_client = False
        base_url = ""
        allow_loopback = False
        try:
            nested = ctx.config.get("comfyui")
            config = dict(nested) if isinstance(nested, dict) else {}
            config.update(ctx.config)
            for key in ("workflowFile", "baseUrl"):
                if not config.get(key) and isinstance(nested, dict):
                    config[key] = nested.get(key)
            await self.validate_config(config)
            base_url, from_settings = await self._resolve_base_url(config)
            timeout_seconds = await self._timeout_seconds(config)
            allow_loopback = await self._loopback_allowed(config, base_url, from_settings=from_settings)
            client, owned_client = self._acquire_client(base_url, allow_loopback=allow_loopback)

            receipt: ExternalReceiptRecord | None = ctx.existing_receipt
            if receipt is not None:
                saved = receipt.payload.get("outputs")
                if (
                    receipt.state == ExternalReceiptState.COMPLETED
                    and self._replayable_completed_outputs(saved, ctx, config)
                ):
                    return ProviderOutcome(
                        status="completed", outputs=deepcopy(saved),
                        external_id=receipt.external_id, receipt_state=ExternalReceiptState.COMPLETED,
                    )
                prompt_id = str(receipt.external_id or "").strip()
                if not prompt_id:
                    return _provider_failure(
                        "EXTERNAL_OUTCOME_UNKNOWN",
                        "存在未确认的 ComfyUI 提交回执且缺少 prompt_id，禁止盲目重发",
                        outcome_unknown=True,
                    )
                submitted = True
                entry = await self._poll_history(
                    client, base_url, prompt_id, ctx,
                    allow_loopback=allow_loopback, timeout_seconds=timeout_seconds,
                )
                if entry is None:
                    return ProviderOutcome(
                        status="submitted", external_id=prompt_id,
                        error_code="COMFYUI_POLL_TIMEOUT", error_message="ComfyUI 任务仍在运行，等待续跑继续查询",
                        receipt_state=ExternalReceiptState.SUBMITTED,
                    )
                outputs = await self._finish(
                    client, base_url, prompt_id, entry, ctx, config,
                    allow_loopback=allow_loopback, timeout_seconds=timeout_seconds,
                )
                return ProviderOutcome(status="completed", outputs=outputs, external_id=prompt_id)

            workflow_file = str(config.get("workflowFile") or (config.get("comfyui") or {}).get("workflowFile") or "").strip()
            if not workflow_file:
                raise ApiError(400, "COMFYUI_WORKFLOW_NOT_SELECTED", "ComfyUI 步骤尚未选择工作流文件")
            graph = await self._fetch_workflow(
                client, base_url, workflow_file, ctx,
                allow_loopback=allow_loopback, timeout_seconds=timeout_seconds,
            )
            bindings = config.get("bindings")
            if not isinstance(bindings, list):
                bindings = (config.get("comfyui") or {}).get("bindings") if isinstance(config.get("comfyui"), dict) else []
            if not isinstance(bindings, list):
                bindings = []
            await self._apply_bindings(
                client, base_url, graph, bindings, ctx,
                allow_loopback=allow_loopback, timeout_seconds=timeout_seconds,
            )
            prompt_id = await self._submit(
                client, base_url, graph, ctx,
                allow_loopback=allow_loopback, timeout_seconds=timeout_seconds,
            )
            submitted = True
            entry = await self._poll_history(
                client, base_url, prompt_id, ctx,
                allow_loopback=allow_loopback, timeout_seconds=timeout_seconds,
            )
            if entry is None:
                return ProviderOutcome(
                    status="submitted", external_id=prompt_id,
                    error_code="COMFYUI_POLL_TIMEOUT", error_message="ComfyUI 任务仍在运行，等待续跑继续查询",
                    receipt_state=ExternalReceiptState.SUBMITTED,
                )
            outputs = await self._finish(
                client, base_url, prompt_id, entry, ctx, config,
                allow_loopback=allow_loopback, timeout_seconds=timeout_seconds,
            )
            return ProviderOutcome(status="completed", outputs=outputs, external_id=prompt_id)
        except asyncio.CancelledError:
            if submitted and prompt_id and client is not None and base_url:
                try:
                    await client.request(
                        "POST", f"{base_url}/interrupt", json_body={}, cancel_event=None,
                        allow_loopback=allow_loopback, timeout_seconds=3.0, idempotent_retries=0,
                    )
                except Exception:
                    pass
            raise
        except ExternalTransportError as err:
            unknown = err.outcome_unknown or submitted
            return ProviderOutcome(
                status="failed", outcome_unknown=unknown, external_id=prompt_id if submitted else None,
                error_code=err.code, error_message=_safe_provider_message(err.message),
                receipt_state=ExternalReceiptState.UNKNOWN if unknown else ExternalReceiptState.FAILED,
            )
        except ApiError as err:
            return _provider_failure(
                str(err.code), _safe_provider_message(err.message), external_id=prompt_id,
            )
        except (OSError, ValueError, TypeError, httpx.HTTPError) as err:
            return _provider_failure(
                "COMFYUI_REQUEST_FAILED", _safe_provider_message(err),
                external_id=prompt_id,
            )
        finally:
            if client is not None:
                await self._release_client(client, owned_client)
