"""Tela 0.5.19 受管 serve：图片、异步视频与独立超分，共享 GPU 生命周期。"""
from __future__ import annotations

import asyncio
import base64
import ctypes
from ctypes import wintypes
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
import json
from hashlib import sha256
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import tempfile
from typing import Any

import httpx

from backend.core.logging import log
from backend.core.redaction import redact_error_text
from backend.engine.contracts import TELA_PROCESS_LEASE, TELA_SERVE_YIELDERS
from backend.engine.http_client import SafeHttpClient


PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_ENV_ALLOWLIST = frozenset(
    {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "HOME", "LANG", "LC_ALL", "TELA_MODELS", "TELA_CACHE"}
)
_OPTION_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]*$")
_RESERVED_OPTIONS = frozenset({"models", "checkpoint", "listen", "api-key", "preset", "key"})
_MAX_STDOUT_BYTES = 256 * 1024
_MAX_STDERR_BYTES = 8 * 1024
_ERROR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_HEALTH_STATUS_ALLOWLIST = frozenset({"loading", "ok"})
_FREE_LOCKED_TIMEOUT_SECONDS = 15.0
_FREE_IDLE_TIMEOUT_SECONDS = 20.0
_FREE_RETRY_DELAY_SECONDS = 0.5


def _classify_free_error(err: BaseException) -> str:
    if isinstance(err, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)):
        return "timeout"
    if isinstance(err, httpx.ConnectError):
        return "connect_error"
    if isinstance(err, (httpx.TransportError, OSError)):
        return "transport_error"
    return "unexpected_error"


def _is_retryable_free_error(err: BaseException) -> bool:
    return isinstance(err, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException, httpx.TransportError, OSError))


def _redact_text(text: str, api_key: str = "") -> str:
    # Reuse the app-wide fail-closed sanitizer (URLs, Authorization variants,
    # quoted JSON keys, paths, KV secrets) instead of a weaker local copy.
    cleaned = redact_error_text(text)
    # CLI flags (--api-key value) are not KV-shaped; cover them here.
    cleaned = re.sub(r"(?i)(--api-key\s+)\S+", r"\1[REDACTED]", cleaned)
    if api_key and api_key in cleaned:
        cleaned = cleaned.replace(api_key, "[REDACTED]")
    return cleaned


def _safe_error_name(err: BaseException) -> str:
    for cls in type(err).__mro__:
        name = getattr(cls, "__name__", "")
        if isinstance(name, str) and _ERROR_NAME_RE.fullmatch(name):
            return name
    return "Exception"


def _health_state(health: dict[str, Any]) -> str:
    status = health.get("status")
    status_text = status if isinstance(status, str) and status in _HEALTH_STATUS_ALLOWLIST else "unknown"
    ready = health.get("ready")
    ready_text = "True" if ready is True else "False" if ready is False else "unknown"
    return f"status={status_text} ready={ready_text}"

def _extract_job_error(body: Any, *, api_key: str = "") -> str:
    """Extract and sanitize Tela job error detail from JSON body (if present)."""
    raw: Any = None
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            raw = err.get("message") or err.get("error") or err.get("detail")
        elif err is not None:
            raw = err
        if raw is None:
            raw = body.get("detail") or body.get("message")
    if not isinstance(raw, str):
        return ""
    cleaned = " ".join(_redact_text(raw, api_key).split()).strip()
    if len(cleaned) > 400:
        cleaned = cleaned[:397] + "..."
    return cleaned


class TelaServeUnavailable(RuntimeError):
    """serve 启动或渲染失败。sent 表示请求可能已发给 tela，禁止调用方自动重放。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        sent: bool = False,
        outcome_unknown: bool = False,
        keep_process: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.sent = sent
        self.outcome_unknown = outcome_unknown
        self.keep_process = keep_process


def _option_value(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    if value is None or isinstance(value, (str, int, float)):
        text = str(value)
        if not any(char in text for char in "\r\n\0"):
            return text
    raise TelaServeUnavailable("TELA_SERVE_INVALID_OPTION", "Tela serve 启动参数无效")


_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_WAIT_OBJECT_0 = 0
_WAIT_ABANDONED = 0x80
_TH32CS_SNAPPROCESS = 0x00000002


def _kernel32() -> Any:
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.ReleaseMutex.argtypes = [wintypes.HANDLE]
    k.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    return k


def _posix_lock_path(name: str) -> str:
    """Map each lease identity to its own lock; POSIX has no named mutexes."""
    return os.path.join(tempfile.gettempdir(), "zane-tela-" + sha256(name.encode("utf-8")).hexdigest() + ".lock")


DEFAULT_LEASE_NAME = "Local\\ZaneAIGC-TelaServe-Singleton"


class _TelaProcessLease:
    """系统级命名互斥锁 + 进程内保护；持有覆盖真实子进程整个生命周期。

    acquire/release 记录持有者（owner）：同一个租约对象不能同时交给第二个
    caller 持有，release 也只有真正持有者才生效，非持有者不得放掉命名互斥锁。
    """

    def __init__(self, name: str | None = None) -> None:
        self._name = DEFAULT_LEASE_NAME if name is None else name
        self._handle: Any = None
        self._fd: int | None = None
        self._kernel32: Any = None
        self._owner: Any = None

    def acquire(self, owner: Any = None) -> bool:
        owner = self if owner is None else owner
        if self._owner is not None and self._owner is not owner:
            return False
        if TELA_PROCESS_LEASE.get("holder") not in (None, self):
            return False
        if self._handle is not None or self._fd is not None:
            TELA_PROCESS_LEASE["holder"] = self
            return True
        if os.name == "nt":
            kernel32 = _kernel32()
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            handle = kernel32.CreateMutexW(None, False, self._name)
            if not handle:
                raise TelaServeUnavailable("TELA_SERVE_LEASE_FAILED", "无法创建 Tela 单例租约")
            result = kernel32.WaitForSingleObject(handle, 0)
            if result not in (_WAIT_OBJECT_0, _WAIT_ABANDONED):
                kernel32.CloseHandle(handle)
                return False
            self._kernel32 = kernel32
            self._handle = handle
        else:
            import fcntl
            lock_path = _posix_lock_path(self._name)
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                return False
            self._fd = fd
        self._owner = owner
        TELA_PROCESS_LEASE["holder"] = self
        return True

    def release(self, owner: Any = None) -> None:
        owner = self if owner is None else owner
        if self._owner is not owner:
            return
        if TELA_PROCESS_LEASE.get("holder") is self:
            TELA_PROCESS_LEASE["holder"] = None
        if self._handle is not None:
            handle, self._handle = self._handle, None
            if self._kernel32 is not None:
                self._kernel32.ReleaseMutex(handle)
                self._kernel32.CloseHandle(handle)
            self._kernel32 = None
        if self._fd is not None:
            import fcntl
            fd, self._fd = self._fd, None
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
        self._owner = None


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64), ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64), ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64), ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _WindowsJob:
    """KILL_ON_JOB_CLOSE：父进程崩溃/强杀时内核回收所有子进程。"""

    def __init__(self) -> None:
        kernel32 = _kernel32()
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise TelaServeUnavailable("TELA_SERVE_JOB_FAILED", "无法创建 Tela Job Object")
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            kernel32.CloseHandle(handle)
            raise TelaServeUnavailable("TELA_SERVE_JOB_FAILED", "无法设置 Tela Job Object kill-on-close")
        self._kernel32 = kernel32
        self._handle = handle

    def close(self) -> None:
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = None


def _default_tela_process_detector() -> list[int]:
    """只检测非本管理器拥有的 tela 进程，绝不终止未知或孤儿实例。"""
    if os.name != "nt":
        return []
    class PROCESSENTRY32(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]
    k = _kernel32()
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snapshot = k.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snapshot in (None, wintypes.HANDLE(-1).value):
        raise TelaServeUnavailable("TELA_SERVE_LEASE_FAILED", "无法检查现有 Tela 进程")
    entry = PROCESSENTRY32()
    entry.dwSize = ctypes.sizeof(entry)
    found: list[int] = []
    try:
        ok = k.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == "tela.exe":
                found.append(int(entry.th32ProcessID))
            ok = k.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        k.CloseHandle(snapshot)
    return found


class TelaServeManager:
    """单个常驻 tela serve：懒启动、健康等待、显式 /free、空闲释放与幂等停止。

    HTTP 提交契约以用户对 v0.5.19 serve 的实测为准。所有渲染及 free
    共用互斥锁；本地排队计数覆盖等待锁、轮询与下载，不仅覆盖 POST。
    """

    # 跨 generation 的存活实例注册表放在 backend.engine.contracts（hot-update protected
    # 单一身份模块）。热更新换代时新 generation 的 manager 类与旧 generation 不是同一个
    # 类对象，类变量 WeakSet 无法跨代共享，必须用共享模块里的注册表。

    def __init__(
        self,
        *,
        client: SafeHttpClient | None = None,
        process_factory: Callable[..., Any] | None = None,
        port_allocator: Callable[[], int] | None = None,
        health_poll_interval: float = 0.25,
        startup_timeout_seconds: float = 300.0,
        max_response_bytes: int = 32 * 1024 * 1024,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        is_run_active: Callable[[], Awaitable[bool]] | None = None,
        existing_process_detector: Callable[[], list[int]] | None = None,
        lease: _TelaProcessLease | None = None,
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
        self._job: Any | None = None
        self._lease = lease or _TelaProcessLease()
        self._existing_process_detector = existing_process_detector
        self._identity: dict[str, Any] | None = None
        self._base_url = ""
        self._api_key = ""
        self._idle_task: asyncio.Task[None] | None = None
        self._idle_seconds = 0.0
        self._executor: ThreadPoolExecutor | None = None
        self._drain_tasks: list[asyncio.Task[None]] = []
        self._stdout_tail = b""
        self._stderr_tail = b""
        self._pending = 0
        self._parked = False
        self._is_run_active = is_run_active
        self._last_activity = 0.0
        TELA_SERVE_YIELDERS.add(self)

    def _cancel_idle_timer(self) -> None:
        if self._idle_task is not None and self._idle_task is not asyncio.current_task():
            self._idle_task.cancel()
        self._idle_task = None

    @asynccontextmanager
    async def _operation(self, idle_seconds: float):
        self._cancel_idle_timer()
        self._pending += 1
        try:
            async with self._lock:
                yield
        finally:
            self._pending -= 1
            self.arm_idle_timer(idle_seconds)

    def task_finished(self) -> None:
        """工作流结束（包括远程步骤）重新从结束时计时。"""
        self.arm_idle_timer(self._idle_seconds)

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
            identity["executable"], "serve", "--preview", "off",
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
        command = self._command_for(identity)
        if self._process_factory is not None:
            return self._process_factory(command, cwd=identity["models"], env=env,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if os.name != "nt":
            raise TelaServeUnavailable("TELA_SERVE_PLATFORM_UNSUPPORTED", "Tela 受管生命周期当前仅支持 Windows")
        job = _WindowsJob()
        self._job = job
        from backend.engine.tela_windows import JobPopen
        try:
            return JobPopen(command, job=job, owner=self, cwd=identity["models"], env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=subprocess.CREATE_NO_WINDOW)
        except BaseException:
            process = self._process
            if process is not None:
                with suppress(OSError, subprocess.SubprocessError):
                    process.kill()
                    process.wait(timeout=5)
                if process.poll() is None:
                    # Keep process, Job and lease. No second creation is safe.
                    raise TelaServeUnavailable("TELA_SERVE_STOP_FAILED", "启动失败且进程未确认退出，保留租约") from None
                for stream in (process.stdout, process.stderr):
                    if stream is not None:
                        with suppress(OSError, ValueError):
                            stream.close()
                if hasattr(process, "close_process_handle"):
                    process.close_process_handle()
                self._process = None
            job.close()
            self._job = None
            raise

    async def _drain(self, stream: Any, limit: int, attribute: str) -> None:
        if stream is None or self._executor is None:
            return
        loop = asyncio.get_running_loop()
        read = getattr(stream, "read1", None) or stream.read
        try:
            while True:
                chunk = await loop.run_in_executor(self._executor, read, 4096)
                if not chunk:
                    return
                # Sanitize before clipping: a truncated credential line must never
                # leave a label-less plaintext suffix in the cached tail.
                existing = getattr(self, attribute).decode("utf-8", "replace")
                combined = _redact_text(existing + chunk.decode("utf-8", "replace"),
                                        getattr(self, "_api_key", "")).encode("utf-8")
                if len(combined) > limit:
                    combined = combined[-limit:]
                    newline = combined.find(b"\n")
                    if newline != -1:
                        combined = combined[newline + 1:]
                setattr(self, attribute, combined)
        except (OSError, ValueError):
            return

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        form_data: dict[str, str] | None = None,
        files: list[tuple[str, tuple[str, bytes, str]]] | None = None,
        timeout_seconds: float | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> httpx.Response:
        client = await self._get_client()
        kwargs: dict[str, Any] = {
            "headers": {"Authorization": f"Bearer {self._api_key}"},
            "allow_loopback": True,
            "cancel_event": cancel_event,
            "timeout_seconds": timeout_seconds,
            "max_response_bytes": self._max_response_bytes,
        }
        if json_body is not None:
            kwargs["json_body"] = json_body
        if form_data is not None:
            kwargs["form_data"] = form_data
        if files is not None:
            kwargs["files"] = files
        return await client.request(method, f"{self._base_url}{path}", **kwargs)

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

    def _diagnostic_tail(self, data: bytes, limit: int = 800) -> str:
        text = _redact_text(data.decode("utf-8", "replace"), getattr(self, "_api_key", ""))
        encoded = text.encode("utf-8")
        if len(encoded) > limit:
            text = encoded[-limit:].decode("utf-8", "ignore")
        return text

    async def _wait_ready(self, cancel_event: asyncio.Event | None = None) -> None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = started + self._startup_timeout_seconds
        probes = 0
        last_state = "no_health_response"
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise TelaServeUnavailable("RUN_CANCELLED", "Tela serve 启动已取消")
            if self._process is not None and self._process.poll() is not None:
                detail = self._diagnostic_tail(self._stderr_tail, 400)
                log("warn", "tela.serve.start_failed", returnCode=self._process.poll(),
                    probes=probes, elapsedSeconds=round(loop.time() - started, 3),
                    stderrTail=self._diagnostic_tail(self._stderr_tail),
                    stdoutTail=self._diagnostic_tail(self._stdout_tail))
                raise TelaServeUnavailable("TELA_SERVE_START_FAILED", f"Tela serve 进程退出: {detail}")
            try:
                health = await self._health(timeout_seconds=3.0)
                probes += 1
                last_state = _health_state(health)
                if health.get("ready") is True and health.get("status") == "ok":
                    log("info", "tela.serve.ready", probes=probes,
                        elapsedSeconds=round(loop.time() - started, 3))
                    return
            except asyncio.CancelledError:
                raise
            except Exception as err:
                probes += 1
                last_state = f"error={_safe_error_name(err)}"
                log("debug", "tela.serve.health_pending", errorType=_safe_error_name(err))
            if loop.time() >= deadline:
                log("warn", "tela.serve.health_timeout", probes=probes, lastState=last_state,
                    elapsedSeconds=round(loop.time() - started, 3),
                    startupTimeoutSeconds=self._startup_timeout_seconds,
                    stderrTail=self._diagnostic_tail(self._stderr_tail),
                    stdoutTail=self._diagnostic_tail(self._stdout_tail))
                raise TelaServeUnavailable(
                    "TELA_SERVE_HEALTH_TIMEOUT",
                    f"Tela serve 健康检查超时（探测 {probes} 次，最后 {last_state}）",
                )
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
        self._cancel_idle_timer()
        async with self._lock:
            if self._process is not None and self._process.poll() is None and identity == self._identity and not self._parked:
                return
            if self._process is not None:
                # ready 在 /free 后仍可能为 true；parked 必须重建，不能误认权重已加载。
                if not self._parked:
                    await self._free_locked()
                await self._stop_process_locked()
            self._stdout_tail = b""
            self._stderr_tail = b""
            self._identity = identity
            self._api_key = secrets.token_urlsafe(32)
            port = self._port_allocator() if self._port_allocator is not None else self._allocate_port()
            self._base_url = f"http://127.0.0.1:{port}"
            if not self._lease.acquire(self):
                raise TelaServeUnavailable("TELA_SERVE_BUSY", "另一个 Tela 实例仍然持有进程租约")
            try:
                detector = self._existing_process_detector
                if detector is None:
                    detector = (lambda: []) if self._process_factory is not None else _default_tela_process_detector
                if detector():
                    raise TelaServeUnavailable("TELA_SERVE_UNOWNED_PROCESS", "检测到未拥有的 Tela 进程；拒绝启动，不自动清理")
                self._process = self._spawn(identity)
            except BaseException:
                # A failed spawn may still own a live child. Never unlock or reuse it.
                self._identity = None
                if self._process is None:
                    if self._job is not None:
                        self._job.close()
                        self._job = None
                    self._lease.release(self)
                raise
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

    async def _stop_after_send(self) -> None:
        """Cleanup cannot turn an uncertain submission into a replayable failure."""
        try:
            await self._stop_process_locked()
        except BaseException as err:
            log("warn", "tela.serve.sent_stop_failed", errorType=type(err).__name__)

    async def render_image(self, prompt: str, *, idle_seconds: int = 1800, **kwargs: Any) -> bytes:
        async with self._operation(idle_seconds):
            return await self._render_image(prompt, **kwargs)

    async def _render_image(
        self,
        prompt: str,
        *,
        size: str | None = None,
        steps: int | None = None,
        fields: dict[str, Any] | None = None,
        timeout_seconds: float = 300.0,
        cancel_event: asyncio.Event | None = None,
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
                "POST", "/v1/images/edits" if payload.get("refs") else "/v1/images/generations", json_body=payload,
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
            await self._stop_after_send()
            if cancel_event is not None and cancel_event.is_set():
                # 请求已发出后收到运行取消：与未知结果回执语义一致，禁止重放。
                raise TelaServeUnavailable(
                    "RUN_CANCELLED", "任务已取消，Tela serve 渲染结果未知",
                    sent=True, outcome_unknown=True,
                ) from None
            raise
        except TelaServeUnavailable as err:
            if err.sent or err.outcome_unknown:
                await self._stop_after_send()
            raise
        except Exception as err:
            # 请求已发出，超时/断连的远端结果不可知，停止自身进程且禁止重放。
            await self._stop_after_send()
            raise TelaServeUnavailable(
                "TELA_SERVE_RENDER_FAILED", _safe_message(err),
                sent=True, outcome_unknown=True,
            ) from err

    async def render_video(
        self, prompt: str | None = None, *, fields: dict[str, Any] | None = None,
        upload_field: str | None = None, upload_path: str | Path | None = None,
        timeout_seconds: float = 1800, cancel_event: asyncio.Event | None = None,
        idle_seconds: int = 1800, max_video_bytes: int = 512 * 1024 * 1024,
    ) -> bytes:
        """实测 v0.5.19：POST 200/202 → job → poll → content → DELETE。

        - 文生视频：JSON `{prompt, frames}`。
        - 超分：**multipart** 上传输入视频到 `ref` 字段 + form `upscaler=<权重>`（实测输入
          128x128→输出 256x256 成功）。serve 拒绝本地文件路径（--allow-local-paths 未在 help
          列出且对 canvas 无效），所以输入一律以 multipart 上传，绝不用路径字符串。
        upload_field/upload_path 同时给出时走 multipart；否则走 JSON。
        """
        async with self._operation(idle_seconds):
            if self._process is None or not self._base_url:
                raise TelaServeUnavailable("TELA_SERVE_NOT_STARTED", "Tela serve 尚未启动")
            if cancel_event is not None and cancel_event.is_set():
                raise TelaServeUnavailable("RUN_CANCELLED", "任务已取消")
            payload = dict(fields or {})
            if prompt is not None:
                payload["prompt"] = prompt
            job_id: str | None = None
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout_seconds

            def remaining() -> float:
                if cancel_event is not None and cancel_event.is_set():
                    raise TelaServeUnavailable("RUN_CANCELLED", "任务已取消", sent=True, outcome_unknown=True)
                value = deadline - loop.time()
                if value <= 0:
                    raise TelaServeUnavailable("TELA_SERVE_TIMEOUT", "Tela 视频超时", sent=True, outcome_unknown=True)
                return value

            async def cleanup_job() -> None:
                nonlocal job_id
                if job_id is not None and self._base_url:
                    cleanup_id, job_id = job_id, None
                    try:
                        await self._request("DELETE", f"/v1/videos/{cleanup_id}", timeout_seconds=5)
                    except BaseException as err:
                        log("warn", "tela.serve.video_cleanup_failed", errorType=type(err).__name__)

            try:
                if upload_field is not None and upload_path is not None:
                    # 超分/带输入：multipart 上传文件 + 其余字段作 form。实测字段名为 `ref`。
                    file_bytes = Path(upload_path).read_bytes()
                    form = {k: str(v) for k, v in payload.items()}
                    response = await self._request(
                        "POST", "/v1/videos", form_data=form,
                        files=[(upload_field, ("input.mp4", file_bytes, "video/mp4"))],
                        timeout_seconds=remaining(), cancel_event=cancel_event,
                    )
                else:
                    response = await self._request("POST", "/v1/videos", json_body=payload,
                                                   timeout_seconds=remaining(), cancel_event=cancel_event)
                # 实测 v0.5.19：application/json 提交返回 202，form 提交返回 200；两者都可能，统一接受。
                if response.status_code not in (200, 202):
                    detail = ""
                    try:
                        detail = _extract_job_error(json.loads(response.content), api_key=self._api_key)
                    except (ValueError, TypeError):
                        detail = ""
                    if detail:
                        log("warn", "tela.serve.video_submit_failed", status=response.status_code, detail=detail)
                    msg = f"Tela 视频提交返回 {response.status_code}：{detail}" if detail else f"Tela 视频提交返回 {response.status_code}"
                    raise TelaServeUnavailable("TELA_SERVE_RENDER_FAILED", msg,
                                               sent=True, outcome_unknown=True,
                                               keep_process=400 <= response.status_code < 500)
                body = json.loads(response.content)
                job_id = body.get("id") if isinstance(body, dict) else None
                if not isinstance(job_id, str) or not re.fullmatch(r"vid_[A-Za-z0-9_-]{1,128}", job_id):
                    job_id = None
                    raise ValueError("无效视频 job ID")
                status = body.get("status")
                while True:
                    if status == "completed":
                        break
                    if status == "failed":
                        detail = _extract_job_error(body, api_key=self._api_key)
                        log("warn", "tela.serve.video_job_failed", jobId=job_id, detail=detail or "unknown")
                        msg = f"Tela 视频 job 失败：{detail}" if detail else "Tela 视频 job 失败"
                        raise TelaServeUnavailable("TELA_SERVE_RENDER_FAILED", msg,
                                                   sent=True, outcome_unknown=True, keep_process=True)
                    if status not in ("queued", "in_progress"):
                        raise ValueError("未知视频 job 状态")
                    response = await self._request("GET", f"/v1/videos/{job_id}",
                                                   timeout_seconds=remaining(), cancel_event=cancel_event)
                    if response.status_code != 200:
                        raise ValueError(f"视频轮询返回 {response.status_code}")
                    body = json.loads(response.content)
                    status = body.get("status") if isinstance(body, dict) else None
                    if status == "completed":
                        break
                    if status == "failed":
                        detail = _extract_job_error(body, api_key=self._api_key)
                        log("warn", "tela.serve.video_job_failed", jobId=job_id, detail=detail or "unknown")
                        msg = f"Tela 视频 job 失败：{detail}" if detail else "Tela 视频 job 失败"
                        raise TelaServeUnavailable("TELA_SERVE_RENDER_FAILED", msg,
                                                   sent=True, outcome_unknown=True, keep_process=True)
                    if status not in ("queued", "in_progress"):
                        raise ValueError("未知视频 job 状态")
                    await asyncio.sleep(min(self._poll_interval, remaining()))
                client = await self._get_client()
                response = await client.request(
                    "GET", f"{self._base_url}/v1/videos/{job_id}/content",
                    headers={"Authorization": f"Bearer {self._api_key}"}, allow_loopback=True,
                    cancel_event=cancel_event, timeout_seconds=remaining(), max_response_bytes=max_video_bytes,
                )
                data = response.content
                if response.status_code != 200 or len(data) < 12 or data[4:8] != b"ftyp":
                    raise ValueError("Tela 视频内容不是 MP4")
                return data
            except asyncio.CancelledError:
                await cleanup_job()
                await self._stop_after_send()
                if cancel_event is not None and cancel_event.is_set():
                    raise TelaServeUnavailable("RUN_CANCELLED", "任务已取消，视频结果未知",
                                               sent=True, outcome_unknown=True) from None
                raise
            except Exception as err:
                # 先尽力 DELETE；若为进程健康的业务/参数失败（keep_process=True），保留常驻 serve 避免重复冷启动。
                await cleanup_job()
                if not (isinstance(err, TelaServeUnavailable) and err.keep_process):
                    await self._stop_after_send()
                if isinstance(err, TelaServeUnavailable):
                    raise
                raise TelaServeUnavailable("TELA_SERVE_RENDER_FAILED", _safe_message(err),
                                           sent=True, outcome_unknown=True) from err
            finally:
                await cleanup_job()
    async def _free_locked(self) -> None:
        if not self._base_url:
            return
        last_err: Exception | None = None
        for attempt in range(2):
            try:
                response = await self._request(
                    "POST", "/free", json_body={}, timeout_seconds=_FREE_LOCKED_TIMEOUT_SECONDS
                )
                if response.status_code >= 400:
                    log("warn", "tela.serve.free_rejected", status=response.status_code, attempt=attempt + 1)
                    return
                self._parked = True
                return
            except asyncio.CancelledError:
                raise
            except Exception as err:
                last_err = err
                alive = self._process is not None and self._process.poll() is None
                if attempt == 0 and alive and _is_retryable_free_error(err):
                    await asyncio.sleep(_FREE_RETRY_DELAY_SECONDS)
                    continue
                break
        if last_err is not None:
            # 切换角色前的 /free 若失败，调用方仍会重建进程。
            log(
                "warn",
                "tela.serve.free_failed",
                errorType=type(last_err).__name__,
                errorCategory=_classify_free_error(last_err),
            )

    async def free_if_idle(self) -> bool:
        """渲染/排队时不释放。自动释放失败保留进程并重试，不冒充 GPU 已让渡。"""
        if self._pending or self._lock.locked():
            return False
        async with self._lock:
            if self._process is None or self._process.poll() is not None or not self._base_url:
                return False
            if self._parked:
                return True
            last_err: Exception | None = None
            for attempt in range(2):
                try:
                    health = await self._health(timeout_seconds=5.0)
                    if any(int(health.get(key) or 0) > 0 for key in ("jobs_in_progress", "jobs_queued")):
                        return False
                    response = await self._request(
                        "POST", "/free", json_body={}, timeout_seconds=_FREE_IDLE_TIMEOUT_SECONDS
                    )
                    if response.status_code != 200:
                        log("warn", "tela.serve.free_rejected", status=response.status_code, attempt=attempt + 1)
                        return False
                    body = json.loads(response.content)
                    if not isinstance(body, dict) or body.get("ok") is not True:
                        return False
                    self._parked = True
                    return True
                except asyncio.CancelledError:
                    raise
                except Exception as err:
                    last_err = err
                    alive = self._process is not None and self._process.poll() is None
                    if attempt == 0 and alive and _is_retryable_free_error(err):
                        await asyncio.sleep(_FREE_RETRY_DELAY_SECONDS)
                        continue
                    break
            if last_err is not None:
                log(
                    "warn",
                    "tela.serve.free_failed",
                    errorType=type(last_err).__name__,
                    errorCategory=_classify_free_error(last_err),
                )
            return False

    def _own_live_unparked(self) -> bool:
        return self._process is not None and self._process.poll() is None and not self._parked

    def has_stale_peers(self) -> bool:
        """Return True if another generation's TelaServeManager still owns a live process."""
        for other in list(TELA_SERVE_YIELDERS):
            if other is self:
                continue
            proc = getattr(other, "_process", None)
            if proc is not None and proc.poll() is None:
                return True
        return False

    def has_resident_vram(self) -> bool:
        """Return True if this manager or any peer generation may hold GPU VRAM."""
        return self._own_live_unparked() or self.has_stale_peers()

    def resident_devices(self) -> set[int] | None:
        """Return CUDA device indices holding resident Tela VRAM, or None if unknown."""
        if self.has_stale_peers():
            return None
        if not self._own_live_unparked():
            return set()
        identity = self._identity
        options = identity.get("startup_options") if isinstance(identity, dict) else None
        if not isinstance(options, (list, tuple)):
            return None
        for entry in options:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                continue
            key, val = entry
            if str(key) == "device":
                try:
                    return {int(val)}
                except (TypeError, ValueError):
                    return None
        return None

    async def yield_own_gpu(self) -> None:
        """停掉本实例的空闲 serve，不递归遍历注册表。供其他 generation 让渡时调用。"""
        if getattr(self, "_pending", 0):
            return
        async with self._lock:
            if self._process is not None:
                await self._stop_process_locked()

    async def yield_gpu(self) -> None:
        """其他 GPU provider 开始前必须确认释放，失败则停止自己的进程。

        遍历共享注册表（backend.engine.contracts，跨 generation 单一身份），
        把空闲的 serve 全部停掉——包含热更新换代后仍在 retain 期的旧 generation，
        避免双模型驻留/OOM。忙实例不动：它们会在任务结束后走空闲释放，打断会丢结果。
        任一实例未确认停止（TELA_SERVE_STOP_FAILED）时抛 TelaServeUnavailable，
        调用方不得把 GPU 视为已让渡并继续下一个 GPU 步骤。
        """
        if self._pending:
            raise TelaServeUnavailable("TELA_SERVE_BUSY", "Tela 正在执行，不能让渡 GPU")
        peer_failures: list[Exception] = []
        for other in list(TELA_SERVE_YIELDERS):
            if other is self:
                continue
            # 跨 generation 时 other 可能是另一个类对象，用 duck typing。
            if getattr(other, "_pending", 0):
                continue
            try:
                await other.yield_own_gpu()
            except asyncio.CancelledError:
                raise
            except Exception as err:
                # 对方未确认停止：继续释放其余实例，但绝不冒充 GPU 已让渡成功。
                log("warn", "tela.serve.peer_yield_failed", errorType=type(err).__name__)
                peer_failures.append(err)
        if not await self.free_if_idle():
            async with self._lock:
                await self._stop_process_locked()
        if not peer_failures:
            return
        first = peer_failures[0]
        # 让渡失败必须上抛：调用方（executor 等）据此拒绝启动下一个 GPU 步骤。
        raise TelaServeUnavailable(
            first.code if isinstance(first, TelaServeUnavailable) else "TELA_SERVE_STOP_FAILED",
            "其他 Tela 实例未确认停止，拒绝让渡 GPU",
            sent=bool(getattr(first, "sent", False)),
            outcome_unknown=bool(getattr(first, "outcome_unknown", False)),
        ) from first

    def arm_idle_timer(self, seconds: float) -> None:
        """重新武装空闲计时器；不阻塞事件循环，可被 stop 或下一次 render 取消。"""
        self._cancel_idle_timer()
        self._idle_seconds = max(0.0, float(seconds or 0))
        self._last_activity = asyncio.get_running_loop().time()
        if self._idle_seconds <= 0 or self._process is None or self._pending:
            return
        self._idle_task = asyncio.create_task(self._idle_loop(self._idle_seconds))

    async def _idle_loop(self, seconds: float) -> None:
        """从最后一次活动计时；忙、排队或失败后按有界间隔重试，不永久跳过。"""
        retry = min(max(seconds, 0.05), 60.0)
        try:
            while True:
                await self._sleep(seconds)
                if self._process is None or self._pending or self._lock.locked():
                    return
                if self._is_run_active is not None:
                    try:
                        if await self._is_run_active():
                            seconds = retry
                            continue
                    except asyncio.CancelledError:
                        raise
                    except Exception as err:
                        log("warn", "tela.serve.activity_check_failed", errorType=type(err).__name__)
                        seconds = retry
                        continue
                if await self.free_if_idle():
                    return
                seconds = retry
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
            if process.poll() is None:
                with suppress(OSError):
                    process.kill()
                try:
                    await asyncio.to_thread(process.wait, timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    raise TelaServeUnavailable("TELA_SERVE_STOP_FAILED", "Tela 进程未确认退出，保留租约并拒绝第二个实例") from None
            if process.poll() is None:
                raise TelaServeUnavailable("TELA_SERVE_STOP_FAILED", "Tela 进程仍存活，保留租约")
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    with suppress(OSError, ValueError):
                        stream.close()
            if hasattr(process, "close_process_handle"):
                process.close_process_handle()
        drains, self._drain_tasks = self._drain_tasks, []
        if drains:
            await asyncio.gather(*drains, return_exceptions=True)
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None
        self._process = None
        if self._job is not None:
            self._job.close()
            self._job = None
        self._lease.release(self)
        self._base_url = ""
        self._api_key = ""
        self._identity = None
        self._parked = False

    async def stop(self) -> None:
        """幂等关闭：取消计时器、终止进程、关闭 HTTP 客户端并清理全部句柄。"""
        async with self._lock:
            await self._stop_process_locked()
            if self._owns_client and self._client is not None:
                await self._client.aclose()
                self._client = None


def _safe_message(err: Exception, limit: int = 300) -> str:
    return str(err)[:limit]
