"""Tela 常驻 serve 生命周期与 loopback HTTP 调用（默认关闭，仅 image 角色使用）。"""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
from typing import Any

import httpx

from backend.core.logging import log
from backend.engine.http_client import SafeHttpClient


PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_ENV_ALLOWLIST = frozenset(
    {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "HOME", "LANG", "LC_ALL", "TELA_MODELS"}
)
_OPTION_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]*$")
_RESERVED_OPTIONS = frozenset({"models", "checkpoint", "listen", "api-key", "preset", "key"})
_MAX_STDOUT_BYTES = 256 * 1024
_MAX_STDERR_BYTES = 8 * 1024


class TelaServeUnavailable(RuntimeError):
    """serve 启动或渲染失败。sent 表示请求可能已发给 tela，禁止调用方自动重放。"""

    def __init__(self, code: str, message: str, *, sent: bool = False, outcome_unknown: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.sent = sent
        self.outcome_unknown = outcome_unknown


def _option_value(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    if value is None or isinstance(value, (str, int, float)):
        text = str(value)
        if not any(char in text for char in "\r\n\0"):
            return text
    raise TelaServeUnavailable("TELA_SERVE_INVALID_OPTION", "Tela serve 启动参数无效")


class TelaServeManager:
    """单个常驻 tela serve：懒启动、健康等待、显式 /free、空闲释放与幂等停止。

    视频角色（fl2va/ref2va）的 /v1/videos 响应契约尚未实测，调用方必须继续走
    one-shot `tela render`；本类只暴露 render_image，刻意不提供视频渲染入口。
    """

    def __init__(
        self,
        *,
        client: SafeHttpClient | None = None,
        process_factory: Callable[..., Any] | None = None,
        port_allocator: Callable[[], int] | None = None,
        health_poll_interval: float = 0.25,
        startup_timeout_seconds: float = 180.0,
        max_response_bytes: int = 32 * 1024 * 1024,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = client
        self._owns_client = client is None
        self._process_factory = process_factory
        self._port_allocator = port_allocator
        self._poll_interval = max(0.01, health_poll_interval)
        self._startup_timeout_seconds = max(1.0, startup_timeout_seconds)
        self._max_response_bytes = max_response_bytes
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._process: Any | None = None
        self._identity: dict[str, Any] | None = None
        self._base_url = ""
        self._api_key = ""
        self._idle_task: asyncio.Task[None] | None = None
        self._idle_seconds = 0.0
        self._executor: ThreadPoolExecutor | None = None
        self._drain_tasks: list[asyncio.Task[None]] = []
        self._stdout_tail = b""
        self._stderr_tail = b""

    @staticmethod
    def _allocate_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    async def _get_client(self) -> SafeHttpClient:
        if self._client is None:
            self._client = SafeHttpClient(allow_loopback_hosts=True, timeout_seconds=30.0)
        return self._client

    def _identity_for(
        self,
        executable: str | Path,
        models: str | Path,
        checkpoint: str | Path,
        preset: str | None,
        startup_options: dict[str, Any] | None,
    ) -> dict[str, Any]:
        options: list[tuple[str, str]] = []
        for key, raw in sorted((startup_options or {}).items()):
            name = str(key)
            if not _OPTION_KEY_RE.fullmatch(name) or name.lower() in _RESERVED_OPTIONS:
                raise TelaServeUnavailable("TELA_SERVE_INVALID_OPTION", "Tela serve 启动参数名无效")
            options.append((name, _option_value(raw)))
        return {
            "executable": str(Path(executable).resolve()),
            "models": str(Path(models).resolve()),
            "checkpoint": str(Path(checkpoint).resolve()),
            "preset": str(preset or ""),
            "startup_options": options,
        }

    def _command_for(self, identity: dict[str, Any]) -> list[str]:
        command = [
            identity["executable"], "serve",
            "--models", identity["models"],
            "--checkpoint", identity["checkpoint"],
            "--listen", self._base_url.removeprefix("http://"),
            "--api-key", self._api_key,
        ]
        if identity["preset"]:
            command.extend(["--preset", identity["preset"]])
        for key, value in identity["startup_options"]:
            command.extend([f"--{key}", value])
        return command

    def _spawn(self, identity: dict[str, Any]) -> Any:
        env = {key: value for key, value in os.environ.items() if key.upper() in _ENV_ALLOWLIST}
        env["TELA_MODELS"] = identity["models"]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        command = self._command_for(identity)
        factory = self._process_factory or subprocess.Popen
        return factory(
            command, cwd=identity["models"], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=creationflags,
        )

    async def _drain(self, stream: Any, limit: int, attribute: str) -> None:
        if stream is None or self._executor is None:
            return
        loop = asyncio.get_running_loop()
        try:
            while True:
                chunk = await loop.run_in_executor(self._executor, stream.read, 4096)
                if not chunk:
                    return
                setattr(self, attribute, (getattr(self, attribute) + chunk)[-limit:])
        except (OSError, ValueError):
            return

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        timeout_seconds: float | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> httpx.Response:
        client = await self._get_client()
        return await client.request(
            method, f"{self._base_url}{path}",
            json_body=json_body,
            headers={"Authorization": f"Bearer {self._api_key}"},
            allow_loopback=True,
            cancel_event=cancel_event,
            timeout_seconds=timeout_seconds,
            max_response_bytes=self._max_response_bytes,
        )

    async def _health(self, *, timeout_seconds: float = 5.0) -> dict[str, Any]:
        response = await self._request("GET", "/health", timeout_seconds=timeout_seconds)
        if response.status_code != 200:
            raise TelaServeUnavailable("TELA_SERVE_HEALTH_FAILED", f"Tela serve /health 返回 {response.status_code}")
        try:
            body = json.loads(response.content)
        except (ValueError, UnicodeDecodeError) as err:
            raise TelaServeUnavailable("TELA_SERVE_HEALTH_INVALID", "Tela serve /health 响应无效") from err
        if not isinstance(body, dict):
            raise TelaServeUnavailable("TELA_SERVE_HEALTH_INVALID", "Tela serve /health 响应无效")
        return body

    async def _wait_ready(self, cancel_event: asyncio.Event | None = None) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._startup_timeout_seconds
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise TelaServeUnavailable("RUN_CANCELLED", "Tela serve 启动已取消")
            if self._process is not None and self._process.poll() is not None:
                detail = self._stderr_tail.decode("utf-8", "replace")[-400:]
                raise TelaServeUnavailable("TELA_SERVE_START_FAILED", f"Tela serve 进程退出: {detail}")
            try:
                health = await self._health(timeout_seconds=3.0)
                if health.get("ready") is True and health.get("status") == "ok":
                    return
            except asyncio.CancelledError:
                raise
            except Exception as err:
                log("debug", "tela.serve.health_pending", errorType=type(err).__name__)
            if loop.time() >= deadline:
                raise TelaServeUnavailable("TELA_SERVE_HEALTH_TIMEOUT", "Tela serve 健康检查超时")
            await asyncio.sleep(self._poll_interval)

    async def ensure_started(
        self,
        *,
        executable: str | Path,
        models: str | Path,
        checkpoint: str | Path,
        preset: str | None = None,
        startup_options: dict[str, Any] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> None:
        """懒启动 serve；签名（exe/models/checkpoint/preset/启动参数）变化时先 /free 再重启。"""
        identity = self._identity_for(executable, models, checkpoint, preset, startup_options)
        async with self._lock:
            if self._process is not None and self._process.poll() is None and identity == self._identity:
                return
            if self._process is not None:
                # 角色/权重切换不能沿用旧进程参数，先让渡显存再重启。
                await self._free_locked()
                await self._stop_process_locked()
            self._stdout_tail = b""
            self._stderr_tail = b""
            self._identity = identity
            self._api_key = secrets.token_urlsafe(32)
            port = self._port_allocator() if self._port_allocator is not None else self._allocate_port()
            self._base_url = f"http://127.0.0.1:{port}"
            self._process = self._spawn(identity)
            self._executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="tela-serve-io")
            self._drain_tasks = [
                asyncio.create_task(self._drain(self._process.stdout, _MAX_STDOUT_BYTES, "_stdout_tail")),
                asyncio.create_task(self._drain(self._process.stderr, _MAX_STDERR_BYTES, "_stderr_tail")),
            ]
            try:
                await self._wait_ready(cancel_event)
            except asyncio.CancelledError:
                await self._stop_process_locked()
                if cancel_event is not None and cancel_event.is_set():
                    raise TelaServeUnavailable("RUN_CANCELLED", "Tela serve 启动已取消") from None
                raise
            except BaseException:
                await self._stop_process_locked()
                raise

    async def render_image(
        self,
        prompt: str,
        *,
        size: str | None = None,
        steps: int | None = None,
        fields: dict[str, Any] | None = None,
        timeout_seconds: float = 300.0,
        cancel_event: asyncio.Event | None = None,
        idle_seconds: int = 0,
    ) -> bytes:
        """POST /v1/images/generations，返回 PNG 字节；未知字段由 fields 显式扩充，默认不发。"""
        if self._process is None or not self._base_url:
            raise TelaServeUnavailable("TELA_SERVE_NOT_STARTED", "Tela serve 尚未启动")
        if cancel_event is not None and cancel_event.is_set():
            raise TelaServeUnavailable("RUN_CANCELLED", "任务已取消")
        payload: dict[str, Any] = {"prompt": prompt, "response_format": "b64_json"}
        # 只接受调用方显式声明的可扩充字段；prompt/response_format 不允许被覆盖。
        for key, value in (fields or {}).items():
            if key not in ("prompt", "response_format"):
                payload[str(key)] = value
        if size is not None:
            payload["size"] = size
        if steps is not None:
            payload["steps"] = steps
        try:
            response = await self._request(
                "POST", "/v1/images/generations", json_body=payload,
                timeout_seconds=timeout_seconds, cancel_event=cancel_event,
            )
            if response.status_code != 200:
                raise TelaServeUnavailable(
                    "TELA_SERVE_RENDER_FAILED", f"Tela serve 生图返回 {response.status_code}",
                    sent=True, outcome_unknown=True,
                )
            try:
                body = json.loads(response.content)
                encoded = body["data"][0]["b64_json"]
                if not isinstance(encoded, str):
                    raise ValueError("b64_json 不是字符串")
                data = base64.b64decode(encoded, validate=True)
            except (KeyError, IndexError, TypeError, ValueError, UnicodeDecodeError) as err:
                raise TelaServeUnavailable("TELA_SERVE_INVALID_OUTPUT", "Tela serve 生图响应无效", sent=True, outcome_unknown=True) from err
            if not data.startswith(PNG_MAGIC):
                raise TelaServeUnavailable("TELA_SERVE_INVALID_OUTPUT", "Tela serve 未返回 PNG", sent=True, outcome_unknown=True)
            return data
        except asyncio.CancelledError:
            if cancel_event is not None and cancel_event.is_set():
                # 请求已发出后收到运行取消：与 one-shot 的 submitted 语义一致，禁止重放。
                raise TelaServeUnavailable(
                    "RUN_CANCELLED", "任务已取消，Tela serve 渲染结果未知",
                    sent=True, outcome_unknown=True,
                ) from None
            raise
        except TelaServeUnavailable:
            raise
        except Exception as err:
            # 请求已发出，超时/断连的远端结果不可知，禁止自动重放。
            raise TelaServeUnavailable(
                "TELA_SERVE_RENDER_FAILED", _safe_message(err),
                sent=True, outcome_unknown=True,
            ) from err
        finally:
            # 每次 render 活动后重新武装空闲计时；idle_seconds<=0 表示关闭自动释放。
            self.arm_idle_timer(idle_seconds)

    async def _free_locked(self) -> None:
        if not self._base_url:
            return
        try:
            response = await self._request("POST", "/free", json_body={}, timeout_seconds=5.0)
            if response.status_code >= 400:
                log("warn", "tela.serve.free_rejected", status=response.status_code)
        except asyncio.CancelledError:
            raise
        except Exception as err:
            # /free 是让渡显存的最佳努力；engine 未加载时 502 也只告警。
            log("warn", "tela.serve.free_failed", errorType=type(err).__name__)

    async def free_if_idle(self) -> bool:
        """忙时跳过 /free；失败只告警不抛给调用方，供计时器与其他 GPU 步骤前调用。"""
        if self._process is None or self._process.poll() is not None or not self._base_url:
            return False
        try:
            health = await self._health(timeout_seconds=5.0)
            if int(health.get("jobs_in_progress") or 0) > 0:
                log("debug", "tela.serve.free_skipped_busy")
                return False
            response = await self._request("POST", "/free", json_body={}, timeout_seconds=10.0)
            if response.status_code >= 400:
                log("warn", "tela.serve.free_rejected", status=response.status_code)
                return False
            return True
        except asyncio.CancelledError:
            raise
        except Exception as err:
            log("warn", "tela.serve.free_failed", errorType=type(err).__name__)
            return False

    def arm_idle_timer(self, seconds: float) -> None:
        """重新武装空闲计时器；不阻塞事件循环，可被 stop 或下一次 render 取消。"""
        if self._idle_task is not None and not self._idle_task.done():
            self._idle_task.cancel()
        self._idle_task = None
        self._idle_seconds = max(0.0, float(seconds or 0))
        if self._idle_seconds <= 0 or self._process is None:
            return
        self._idle_task = asyncio.create_task(self._idle_loop(self._idle_seconds))

    async def _idle_loop(self, seconds: float) -> None:
        try:
            await self._sleep(seconds)
            if self._process is None:
                return
            await self.free_if_idle()
        except asyncio.CancelledError:
            raise
        except Exception as err:
            log("warn", "tela.serve.idle_free_failed", errorType=type(err).__name__)

    async def _stop_process_locked(self) -> None:
        if self._idle_task is not None:
            self._idle_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._idle_task
            self._idle_task = None
        for pending in self._drain_tasks:
            pending.cancel()
        process = self._process
        if process is not None:
            if process.poll() is None:
                with suppress(OSError):
                    process.terminate()
                if self._executor is not None:
                    loop = asyncio.get_running_loop()
                    try:
                        await asyncio.wait_for(loop.run_in_executor(self._executor, process.wait), timeout=3.0)
                    except (asyncio.TimeoutError, OSError):
                        with suppress(OSError):
                            process.kill()
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    with suppress(OSError, ValueError):
                        stream.close()
        drains, self._drain_tasks = self._drain_tasks, []
        if drains:
            await asyncio.gather(*drains, return_exceptions=True)
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None
        self._process = None
        self._base_url = ""
        self._api_key = ""
        self._identity = None

    async def stop(self) -> None:
        """幂等关闭：取消计时器、终止进程、关闭 HTTP 客户端并清理全部句柄。"""
        async with self._lock:
            await self._stop_process_locked()
            if self._owns_client and self._client is not None:
                await self._client.aclose()
                self._client = None


def _safe_message(err: Exception, limit: int = 300) -> str:
    return str(err)[:limit]
