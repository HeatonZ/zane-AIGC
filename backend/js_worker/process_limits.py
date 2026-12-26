"""Windows Job Object resource guard for single-use Bun worker subprocesses.

Each ``BunJsWorkerClient.invoke`` spawns a fresh ``bun`` child process. This module
wraps that child in a per-invocation Windows Job Object so the sandbox has two
defenses the audit found missing:

* ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` -- closing the job handle terminates every
  process still in the job, including descendants the worker spawned.
* ``JOB_OBJECT_LIMIT_JOB_MEMORY`` -- a per-worker commit-charge ceiling, so a
  runaway package cannot exhaust host memory.

The module is intentionally importable on every platform: it only uses portable
``ctypes`` scalar types and loads ``kernel32`` lazily. On non-Windows hosts every
helper is a safe no-op so the worker keeps working unchanged in portable tests.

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
        """Close the job handle; ``KILL_ON_JOB_CLOSE`` reaps any surviving processes."""
        handle = self._handle
        self._handle = None
        if handle is None:
            return
        _kernel32().CloseHandle(handle)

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

    Returns ``None`` when Job Objects are unavailable (non-Windows) or creation
    fails; callers treat ``None`` as "run unguarded", matching today's behavior.
    """
    lib = _kernel32()
    if lib is None:
        return None
    handle = lib.CreateJobObjectW(None, None)
    if not handle:
        return None
    info = _ExtendedLimitInformation()
    flags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if memory_limit_mb is not None and memory_limit_mb > 0:
        flags |= _JOB_OBJECT_LIMIT_JOB_MEMORY
        info.JobMemoryLimit = memory_limit_mb * 1024 * 1024
    info.BasicLimitInformation.LimitFlags = flags
    if not lib.SetInformationJobObject(
        handle,
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(info),
        ctypes.sizeof(info),
    ):
        lib.CloseHandle(handle)
        return None
    return JobObjectGuard(handle)


def _process_handle(proc: subprocess.Popen) -> int | None:
    """Return a process HANDLE for ``proc``, preferring Popen's own handle."""
    handle = getattr(proc, "_handle", None)
    if handle:
        return int(handle)
    lib = _kernel32()
    if lib is None:
        return None
    opened = lib.OpenProcess(
        _PROCESS_ASSIGN_TO_JOB_OBJECT | _PROCESS_QUERY_LIMITED_INFORMATION,
        0,
        int(proc.pid),
    )
    return int(opened) if opened else None


def assign_process(guard: JobObjectGuard | None, proc: subprocess.Popen) -> bool:
    """Attach ``proc`` to ``guard``'s Job Object. Best-effort; ``False`` if unavailable."""
    if guard is None or not guard.active:
        return False
    lib = _kernel32()
    if lib is None:
        return False
    handle = _process_handle(proc)
    if not handle:
        return False
    return bool(lib.AssignProcessToJobObject(guard.handle, handle))


def close_job(guard: JobObjectGuard | None) -> None:
    """Close ``guard`` if present (idempotent, safe on any platform)."""
    if guard is not None:
        guard.close()
