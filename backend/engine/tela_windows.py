"""Windows CreateProcess ownership: Job membership is atomic with creation."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import subprocess
import sys
from contextlib import suppress
from typing import Any


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
                ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
                ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
                ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
                ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", _STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


def _create_job_process(command: str, *, executable: str | None, cwd: str,
                        env: dict[str, str], flags: int, handles: list[int], job: int) -> _PROCESS_INFORMATION:
    """No CreateProcess -> AssignJob gap, including before this call returns.

    JOB_LIST requires Windows 10+. Unsupported kernels fail before creating any
    child; there is deliberately no suspended/late-assignment fallback.
    """
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)]
    k.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                           ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
    k.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    k.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
                                wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                                ctypes.POINTER(_STARTUPINFOEXW), ctypes.POINTER(_PROCESS_INFORMATION)]
    size = ctypes.c_size_t()
    k.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
    storage = ctypes.create_string_buffer(size.value)
    if not k.InitializeProcThreadAttributeList(storage, 2, 0, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        job_list = (wintypes.HANDLE * 1)(job)
        handle_list = (wintypes.HANDLE * len(handles))(*handles)
        for attribute, value in ((0x0002000D, job_list), (0x00020002, handle_list)):
            if not k.UpdateProcThreadAttribute(storage, 0, attribute, value, ctypes.sizeof(value), None, None):
                raise ctypes.WinError(ctypes.get_last_error())
        startup = _STARTUPINFOEXW()
        startup.StartupInfo.cb = ctypes.sizeof(startup)
        startup.StartupInfo.dwFlags = 0x100  # STARTF_USESTDHANDLES
        startup.StartupInfo.hStdInput, startup.StartupInfo.hStdOutput, startup.StartupInfo.hStdError = handles
        startup.lpAttributeList = ctypes.cast(storage, ctypes.c_void_p)
        environment = ctypes.create_unicode_buffer("\0".join(f"{key}={value}" for key, value in sorted(env.items(), key=lambda x: x[0].upper())) + "\0\0")
        info = _PROCESS_INFORMATION()
        if not k.CreateProcessW(executable, ctypes.create_unicode_buffer(command), None, None, True,
                                flags | 0x00080000 | 0x400, environment, cwd, ctypes.byref(startup), ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        return info
    finally:
        # Attribute-list cleanup must never discard a created child: the child
        # already exists inside the Job and its handle must reach the caller.
        with suppress(OSError, ctypes.ArgumentError):
            k.DeleteProcThreadAttributeList(storage)


class JobPopen(subprocess.Popen):
    """Reuse Popen pipe/wait/termination semantics, replacing only Windows spawn."""

    def __init__(self, *args: Any, job: Any, owner: Any, **kwargs: Any) -> None:
        self._tela_job = job
        self._tela_owner = owner
        super().__init__(*args, **kwargs)

    def _execute_child(self, args: Any, executable: Any, preexec_fn: Any, close_fds: bool,
                       pass_fds: Any, cwd: Any, env: Any, startupinfo: Any, creationflags: int,
                       shell: bool, p2cread: Any, p2cwrite: Any, c2pread: Any, c2pwrite: Any,
                       errread: Any, errwrite: Any, *unused: Any) -> None:
        if os.name != "nt" or shell or pass_fds or preexec_fn or startupinfo:
            raise ValueError("JobPopen requires direct Windows process creation")
        command = args if isinstance(args, str) else subprocess.list2cmdline(args)
        sys.audit("subprocess.Popen", executable, command, cwd, env)
        try:
            info = _create_job_process(command, executable=executable, cwd=os.fsdecode(cwd) if cwd is not None else os.getcwd(),
                                       env=env if env is not None else dict(os.environ),
                                       flags=creationflags, handles=[int(p2cread), int(c2pwrite), int(errwrite)],
                                       job=self._tela_job._handle)
            # Publish before wrapping the handle or any other fallible work.
            # A raw handle is sufficient for Windows Popen poll/kill/wait.
            self._tela_owner._process = self
            self._handle = info.hProcess
            self.pid = info.dwProcessId
            self._child_created = True
            try:
                self._handle = subprocess.Handle(info.hProcess)
            finally:
                self._tela_job._kernel32.CloseHandle(info.hThread)
        finally:
            self._close_pipe_fds(p2cread, p2cwrite, c2pread, c2pwrite, errread, errwrite)

    def close_process_handle(self) -> None:
        """Called only after confirmed exit, including failed Handle wrapping."""
        handle = self._handle
        if hasattr(handle, "Close"):
            handle.Close()
        else:
            self._tela_job._kernel32.CloseHandle(handle)
        self._handle = None
