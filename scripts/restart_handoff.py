"""One-shot background restart handoff helper.

Waits for the outgoing RuntimeHost process PID to exit (releasing listening ports
and PostgreSQL writer locks), then launches the replacement command in the
background with no console window and no inherited stdio.
"""
from __future__ import annotations

import argparse
from collections.abc import Sequence
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys
import time

_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_ERROR_INVALID_PARAMETER = 87
_MAX_WAIT_MS = 0xFFFFFFFE  # Clamp below INFINITE (0xFFFFFFFF).


def _win32_wait_for_pid(pid: int, timeout_seconds: float) -> bool:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
    if not handle:
        # Only ERROR_INVALID_PARAMETER confirms the PID no longer exists;
        # ERROR_ACCESS_DENIED or other failures must fail closed (treat as alive).
        return ctypes.get_last_error() == _ERROR_INVALID_PARAMETER
    try:
        wait_ms = min(_MAX_WAIT_MS, max(0, int(timeout_seconds * 1000)))
        result = kernel32.WaitForSingleObject(handle, wait_ms)
        if result == _WAIT_OBJECT_0:
            return True
        if result == _WAIT_TIMEOUT:
            return False
        return False
    finally:
        kernel32.CloseHandle(handle)


def wait_for_pid(pid: int, timeout_seconds: float = 30.0) -> bool:
    """Return True once ``pid`` has exited, or False if still alive or unverifiable."""
    if pid <= 0:
        return True
    if os.name == "nt":
        return _win32_wait_for_pid(pid, timeout_seconds)

    deadline = time.monotonic() + max(0.0, timeout_seconds)
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


def spawn_detached(command: Sequence[str], *, cwd: Path) -> int:
    """Launch ``command`` in the background with no inherited stdio or console window."""
    kwargs: dict[str, object] = {
        "cwd": str(cwd),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        # Never use DETACHED_PROCESS here: the venv ``python.exe`` is a launcher stub
        # that re-execs the base interpreter, and a console-less stub spawns its child
        # in a brand new *visible* console (popup black window). Hiding the console
        # with CREATE_NO_WINDOW keeps the whole chain windowless.
        kwargs["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        # The launcher stub re-execs with the STARTUPINFO it inherited, so SW_HIDE also
        # hides a console/window created further down the chain.
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        kwargs["startupinfo"] = startupinfo
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(list(command), **kwargs)  # type: ignore[arg-type]
    return int(proc.pid)


def spawn_restart_handoff(
    wait_pid: int,
    command: Sequence[str],
    *,
    cwd: Path,
    timeout_seconds: float = 30.0,
) -> int:
    """Spawn a background one-shot helper that waits for ``wait_pid`` then runs ``command``."""
    helper_cmd = [
        sys.executable,
        "-B",
        str(Path(__file__).resolve()),
        "--wait-pid",
        str(wait_pid),
        "--timeout",
        str(timeout_seconds),
        "--cwd",
        str(cwd),
        "--",
        *command,
    ]
    return spawn_detached(helper_cmd, cwd=cwd)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wait-pid", type=int, required=True)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--cwd", required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        return 2
    if not wait_for_pid(args.wait_pid, timeout_seconds=args.timeout):
        return 1
    spawn_detached(cmd, cwd=Path(args.cwd))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
