"""Windows Job Object resource guard for single-use Bun worker subprocesses.

Each ``BunJsWorkerClient.invoke`` spawns a fresh ``bun`` child process. This module
wraps that child in a per-invocation Windows Job Object so the sandbox has two
defenses the audit found missing:

* ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` -- closing the job handle terminates every
  process still in the job, including descendants the worker spawned.
* ``JOB_OBJECT_LIMIT_JOB_MEMORY`` -- a per-worker commit-charge ceiling, so a
  runaway package cannot exhaust host memory.

The module is intentionally importable on every platform: it only uses portable
``ctypes`` scalar types and loads ``kernel32`` lazily.

Failure policy is **fail closed**: on a Windows host, any inability to create or
configure the job object, or to assign the freshly spawned worker to it, raises
:class:`JobGuardError` so the host terminates that worker instead of running it
without the resource guard. Only a genuinely unsupported host (no Windows Job
Objects at all) skips the guard, and the caller must log that explicitly.

No CPU-time limit is applied: the worker already has a 2400s timeout plus buffer,
and a hard CPU quota could kill legitimate long-running packages.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
from dataclasses import dataclass

# Job Object access / information classes and limit flags (winerror.h / jobobj.h).
_JOB_OBJECT_ALL_ACCESS = 0x1F0000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_LIMIT_JOB_MEMORY = 0x200

_PROCESS_ASSIGN_TO_JOB_OBJECT = 0x0010
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

#: Default per-worker commit-charge ceiling in MiB.
#:
#: The audit's 77-90 MB figures are PeakWorkingSet, but
#: ``JOB_OBJECT_LIMIT_JOB_MEMORY`` limits *committed* memory. Measured on this
#: host (``QueryInformationJobObject`` PeakJobMemoryUsed): bare ``bun`` 233 MB,
#: ``story_video`` 411 MB, ``drama_studio`` 420 MB. 512 MB would leave only ~22%
#: headroom over the largest package and risk killing real media work, so the
#: default is 1024 MB -- >2.4x the observed peak while still capping a runaway
#: worker at 1 GiB. Override with ``ZANE_JS_WORKER_MEMORY_LIMIT_MB`` (0 disables).
DEFAULT_MEMORY_LIMIT_MB = 1024

MEMORY_LIMIT_ENV_VAR = "ZANE_JS_WORKER_MEMORY_LIMIT_MB"

#: Failure codes surfaced by :class:`JobGuardError`; the caller re-raises them as
#: the worker's structured ``JsWorkerError.code`` so operators can tell a missing
#: platform capability from a real Win32 failure.
JOB_GUARD_UNSUPPORTED = "JOB_GUARD_UNSUPPORTED"
JOB_GUARD_CREATE_FAILED = "JOB_GUARD_CREATE_FAILED"
JOB_GUARD_ASSIGN_FAILED = "JOB_GUARD_ASSIGN_FAILED"
JOB_GUARD_CLOSE_FAILED = "JOB_GUARD_CLOSE_FAILED"


class JobGuardError(RuntimeError):
    """Fail-closed Job Object installation failure.

    Raised instead of returning "no guard" whenever the guard cannot be
    installed on a host that should support it. ``code`` is one of the
    ``JOB_GUARD_*`` constants, ``reason`` names the concrete cause (Win32 API
    plus ``winerror`` when available) so the host can log it verbatim, and
    ``winerror`` carries the raw ``GetLastError()`` value when there is one.
    """

    def __init__(self, code: str, reason: str, *, winerror: int | None = None) -> None:
        self.code = code
        self.reason = reason
        self.winerror = winerror
        super().__init__(f"{code}: {reason}")


def _append_cleanup_diagnostic(exc: BaseException, diagnostic: str) -> None:
    """Preserve the primary error while surfacing a cleanup failure."""
    if isinstance(exc, JobGuardError):
        exc.reason = f"{exc.reason}；清理诊断：{diagnostic}"
        exc.args = (f"{exc.code}: {exc.reason}",)
        return
    try:
        exc.add_note(f"清理诊断：{diagnostic}")
    except Exception:
        pass


def _last_error() -> int | None:
    """Return the calling thread's last Win32 error, or ``None`` off Windows."""
    try:
        return int(ctypes.get_last_error()) or None
    except Exception:
        return None


def platform_supports_job_objects() -> bool:
    """True only on Windows, where Job Objects (and this guard) exist at all."""
    return os.name == "nt"


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


@dataclass(slots=True)
class JobObjectGuard:
    """Owns a Windows Job Object handle and closes it exactly once."""

    _handle: int | None

    @property
    def active(self) -> bool:
        return self._handle is not None

    @property
    def handle(self) -> int | None:
        return self._handle

    def close(self) -> None:
        """Close the job handle; a failed close keeps the handle for retry."""
        handle = self._handle
        if handle is None:
            return
        try:
            lib = _kernel32()
        except Exception as exc:
            winerror = _last_error()
            raise JobGuardError(
                JOB_GUARD_CLOSE_FAILED,
                f"加载 kernel32 的 CloseHandle 异常（{type(exc).__name__}: {exc}；winerror={winerror}）",
                winerror=winerror,
            ) from exc
        if lib is None:
            raise JobGuardError(
                JOB_GUARD_CLOSE_FAILED,
                f"无法加载 kernel32 的 CloseHandle，Job Object 句柄 {handle} 仍未关闭",
            )
        try:
            closed = lib.CloseHandle(handle)
        except Exception as exc:
            winerror = getattr(exc, "winerror", None) or _last_error()
            raise JobGuardError(
                JOB_GUARD_CLOSE_FAILED,
                f"CloseHandle 关闭 Job Object 句柄异常（handle={handle}，{type(exc).__name__}: {exc}；winerror={winerror}）",
                winerror=winerror,
            ) from exc
        if not closed:
            winerror = _last_error()
            raise JobGuardError(
                JOB_GUARD_CLOSE_FAILED,
                f"CloseHandle 关闭 Job Object 句柄失败（handle={handle}，winerror={winerror}）",
                winerror=winerror,
            )
        self._handle = None

    def __enter__(self) -> "JobObjectGuard":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


_kernel32_cache: ctypes.CDLL | None = None
_kernel32_loaded = False


def _kernel32() -> ctypes.CDLL | None:
    """Return ``kernel32`` on Windows, ``None`` elsewhere (import-safe)."""
    global _kernel32_cache, _kernel32_loaded
    if _kernel32_loaded:
        return _kernel32_cache
    _kernel32_loaded = True
    if os.name != "nt":
        return None
    try:
        lib = ctypes.WinDLL("kernel32", use_last_error=True)
    except OSError:
        return None
    lib.CreateJobObjectW.restype = ctypes.c_void_p
    lib.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    lib.SetInformationJobObject.restype = ctypes.c_int
    lib.SetInformationJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    lib.AssignProcessToJobObject.restype = ctypes.c_int
    lib.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.CloseHandle.restype = ctypes.c_int
    lib.CloseHandle.argtypes = [ctypes.c_void_p]
    lib.OpenProcess.restype = ctypes.c_void_p
    lib.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    _kernel32_cache = lib
    return lib


def resolve_memory_limit_mb(explicit: int | None = None) -> int | None:
    """Resolve the per-worker memory ceiling in MiB (``None`` disables it).

    Priority: explicit argument, then ``ZANE_JS_WORKER_MEMORY_LIMIT_MB``
    (``0``/empty disables), then :data:`DEFAULT_MEMORY_LIMIT_MB`.
    """
    if explicit is not None:
        return explicit if explicit > 0 else None
    raw = os.environ.get(MEMORY_LIMIT_ENV_VAR)
    if raw is None or not raw.strip():
        return DEFAULT_MEMORY_LIMIT_MB
    try:
        value = int(raw.strip())
    except ValueError:
        return DEFAULT_MEMORY_LIMIT_MB
    return value if value > 0 else None


def create_job_object(memory_limit_mb: int | None = None) -> JobObjectGuard | None:
    """Create a Job Object with ``KILL_ON_JOB_CLOSE`` plus an optional memory ceiling.

    Returns ``None`` only on a host without Windows Job Objects at all
    (non-Windows), which the caller must log as an explicit unsupported skip.
    Any failure on a Windows host raises :class:`JobGuardError`; the caller then
    terminates the worker instead of running it unguarded. The partially built
    job handle is closed before the error escapes, so nothing leaks.
    """
    if not platform_supports_job_objects():
        return None
    try:
        lib = _kernel32()
    except Exception as exc:
        winerror = _last_error()
        raise JobGuardError(
            JOB_GUARD_CREATE_FAILED,
            f"加载 kernel32 的 Job Object API 异常（{type(exc).__name__}: {exc}；winerror={winerror}）",
            winerror=winerror,
        ) from exc
    if lib is None:
        raise JobGuardError(
            JOB_GUARD_UNSUPPORTED,
            "无法加载 kernel32 的 Job Object API（CreateJobObjectW 不可用）",
        )

    guard: JobObjectGuard | None = None
    handle: int | None = None
    failure: BaseException | None = None
    cleanup_failure: JobGuardError | None = None
    try:
        try:
            created = lib.CreateJobObjectW(None, None)
        except Exception as exc:
            winerror = getattr(exc, "winerror", None) or _last_error()
            raise JobGuardError(
                JOB_GUARD_CREATE_FAILED,
                f"CreateJobObjectW 调用异常（{type(exc).__name__}: {exc}；winerror={winerror}）",
                winerror=winerror,
            ) from exc
        if not created:
            winerror = _last_error()
            raise JobGuardError(
                JOB_GUARD_CREATE_FAILED,
                f"CreateJobObjectW 返回空句柄（winerror={winerror}）",
                winerror=winerror,
            )
        handle = int(created)
        info = _ExtendedLimitInformation()
        flags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if memory_limit_mb is not None and memory_limit_mb > 0:
            flags |= _JOB_OBJECT_LIMIT_JOB_MEMORY
            info.JobMemoryLimit = memory_limit_mb * 1024 * 1024
        info.BasicLimitInformation.LimitFlags = flags
        try:
            configured = lib.SetInformationJobObject(
                handle,
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
        except Exception as exc:
            winerror = getattr(exc, "winerror", None) or _last_error()
            raise JobGuardError(
                JOB_GUARD_CREATE_FAILED,
                f"SetInformationJobObject 设置 KILL_ON_JOB_CLOSE 异常（{type(exc).__name__}: {exc}；winerror={winerror}）",
                winerror=winerror,
            ) from exc
        if not configured:
            winerror = _last_error()
            raise JobGuardError(
                JOB_GUARD_CREATE_FAILED,
                f"SetInformationJobObject 设置 KILL_ON_JOB_CLOSE 失败（winerror={winerror}）",
                winerror=winerror,
            )
        guard = JobObjectGuard(handle)
        handle = None
    except BaseException as exc:
        failure = exc
    finally:
        if handle is not None:
            try:
                JobObjectGuard(handle).close()
            except JobGuardError as exc:
                cleanup_failure = exc
    if failure is not None:
        if cleanup_failure is not None:
            _append_cleanup_diagnostic(failure, str(cleanup_failure))
        raise failure
    if cleanup_failure is not None:
        raise cleanup_failure
    assert guard is not None
    return guard


def assign_process(guard: JobObjectGuard | None, proc: subprocess.Popen) -> None:
    """Attach ``proc`` to ``guard``'s Job Object, or raise :class:`JobGuardError`.

    ``guard is None`` means the host does not support Job Objects; the caller
    has already logged that explicit skip, so there is nothing to install.
    Everything else is a real failure: the caller must kill the just-spawned
    worker rather than let it run without ``KILL_ON_JOB_CLOSE`` / memory limits.
    A process handle opened through ``OpenProcess`` is owned here and is always
    closed; ``Popen``'s borrowed ``_handle`` is never closed.
    """
    if guard is None:
        return
    if not guard.active:
        raise JobGuardError(JOB_GUARD_ASSIGN_FAILED, "Job Object 句柄已关闭，无法挂载进程")
    try:
        lib = _kernel32()
    except Exception as exc:
        winerror = getattr(exc, "winerror", None) or _last_error()
        raise JobGuardError(
            JOB_GUARD_ASSIGN_FAILED,
            f"加载 kernel32 的 Job Object API 异常（{type(exc).__name__}: {exc}；winerror={winerror}）",
            winerror=winerror,
        ) from exc
    if lib is None:
        raise JobGuardError(
            JOB_GUARD_UNSUPPORTED,
            "无法加载 kernel32 的 Job Object API（AssignProcessToJobObject 不可用）",
        )
    job_handle = guard.handle
    if job_handle is None:
        raise JobGuardError(JOB_GUARD_ASSIGN_FAILED, "Job Object 句柄已关闭，无法挂载进程")

    pid = getattr(proc, "pid", "?")
    owned_handle: int | None = None
    failure: BaseException | None = None
    cleanup_failure: JobGuardError | None = None
    try:
        borrowed = getattr(proc, "_handle", None)
        if borrowed:
            process_handle = int(borrowed)
        else:
            try:
                opened = lib.OpenProcess(
                    _PROCESS_ASSIGN_TO_JOB_OBJECT | _PROCESS_QUERY_LIMITED_INFORMATION,
                    0,
                    int(pid),
                )
            except Exception as exc:
                winerror = getattr(exc, "winerror", None) or _last_error()
                raise JobGuardError(
                    JOB_GUARD_ASSIGN_FAILED,
                    f"OpenProcess 获取 worker 进程句柄异常（pid={pid}，{type(exc).__name__}: {exc}；winerror={winerror}）",
                    winerror=winerror,
                ) from exc
            if not opened:
                winerror = _last_error()
                raise JobGuardError(
                    JOB_GUARD_ASSIGN_FAILED,
                    f"无法取得 worker 进程句柄（pid={pid}，winerror={winerror}）",
                    winerror=winerror,
                )
            process_handle = int(opened)
            owned_handle = process_handle
        try:
            assigned = lib.AssignProcessToJobObject(job_handle, process_handle)
        except Exception as exc:
            winerror = getattr(exc, "winerror", None) or _last_error()
            raise JobGuardError(
                JOB_GUARD_ASSIGN_FAILED,
                f"AssignProcessToJobObject 挂载 worker（pid={pid}）异常（{type(exc).__name__}: {exc}；winerror={winerror}）",
                winerror=winerror,
            ) from exc
        if not assigned:
            winerror = _last_error()
            raise JobGuardError(
                JOB_GUARD_ASSIGN_FAILED,
                f"AssignProcessToJobObject 挂载 worker（pid={pid}）失败（winerror={winerror}）",
                winerror=winerror,
            )
    except BaseException as exc:
        failure = exc
    finally:
        if owned_handle is not None:
            try:
                closed = lib.CloseHandle(owned_handle)
            except Exception as exc:
                winerror = getattr(exc, "winerror", None) or _last_error()
                cleanup_failure = JobGuardError(
                    JOB_GUARD_ASSIGN_FAILED,
                    f"CloseHandle 关闭 OpenProcess 临时进程句柄异常（pid={pid}，handle={owned_handle}，{type(exc).__name__}: {exc}；winerror={winerror}）",
                    winerror=winerror,
                )
            else:
                if not closed:
                    winerror = _last_error()
                    cleanup_failure = JobGuardError(
                        JOB_GUARD_ASSIGN_FAILED,
                        f"CloseHandle 关闭 OpenProcess 临时进程句柄失败（pid={pid}，handle={owned_handle}，winerror={winerror}）",
                        winerror=winerror,
                    )
    if failure is not None:
        if cleanup_failure is not None:
            _append_cleanup_diagnostic(failure, str(cleanup_failure))
        raise failure
    if cleanup_failure is not None:
        raise cleanup_failure


def close_job(guard: JobObjectGuard | None) -> None:
    """Close ``guard`` if present; failures propagate and keep the handle."""
    if guard is not None:
        guard.close()
