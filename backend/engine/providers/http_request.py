"""Generic HTTP request / image generation provider."""
from __future__ import annotations
import asyncio
import os
from uuid import uuid4

import base64
from collections.abc import Callable
from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

import httpx
from PIL import Image, UnidentifiedImageError

from backend.core.errors import ApiError
from backend.engine.archived_media import resolve_media_files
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
