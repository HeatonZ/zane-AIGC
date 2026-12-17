"""Explicit process integration (no GPU); not discovered by test_*.py."""
from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest


def _windows_process_alive(pid: int) -> bool:
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k.OpenProcess(0x00100000, False, pid)
    if not handle:
        return False
    try:
        return k.WaitForSingleObject(handle, 0) == 0x102
    finally:
        k.CloseHandle(handle)


def _close_process(process: subprocess.Popen) -> None:
    try:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)
    finally:
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                stream.close()


async def _until(predicate, *, timeout: float = 15, process=None) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if process is not None and process.poll() is not None:
            raise AssertionError(f"fixture exited early ({process.returncode})")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError("fixture event deadline exceeded")
        await asyncio.sleep(min(0.02, remaining))


class TelaLeaseLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_cross_process_contention_release_and_name_isolation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zane-tela-lease-") as tmp:
            root = Path(tmp)
            name = f"ZaneTestTela-{os.getpid()}-{time.time_ns()}"
            script = textwrap.dedent("""
                import sys
                from pathlib import Path
                from backend.engine.tela_serve import _TelaProcessLease
                lease = _TelaProcessLease(sys.argv[1])
                held = lease.acquire()
                Path(sys.argv[2]).write_text("HELD" if held else "BUSY")
                if not held:
                    raise SystemExit(3)
                sys.stdin.read(1)
                lease.release()
            """)
            processes = []
            env = {**os.environ, "PYTHONPATH": str(Path.cwd())}
            def spawn(suffix, lease_name=name):
                signal = root / suffix
                process = subprocess.Popen([sys.executable, "-B", "-c", script, lease_name, str(signal)],
                                           stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, env=env,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,)
                processes.append(process)
                return process, signal
            try:
                first, held = spawn("first")
                await _until(held.exists, process=first)
                self.assertEqual(held.read_text(), "HELD")
                second, busy = spawn("second")
                await _until(busy.exists)
                self.assertEqual(second.wait(timeout=10), 3)
                self.assertEqual(busy.read_text(), "BUSY")
                isolated, isolated_signal = spawn("isolated", name + "-other")
                await _until(isolated_signal.exists, process=isolated)
                self.assertEqual(isolated_signal.read_text(), "HELD")
                _close_process(first)
                third, released = spawn("third")
                await _until(released.exists, process=third)
                self.assertEqual(released.read_text(), "HELD")
            finally:
                for process in reversed(processes):
                    _close_process(process)

    async def _parent_death(self, *, before_create_returns: bool) -> None:
        if os.name != "nt":
            self.skipTest("Windows atomic Job lifetime regression")
        with tempfile.TemporaryDirectory(prefix="zane-tela-job-") as tmp:
            pid_file = Path(tmp) / "child.pid"
            script = textwrap.dedent("""
                import asyncio, sys, threading
                from pathlib import Path
                import httpx
                from backend.engine.http_client import SafeHttpClient
                from backend.engine.tela_serve import TelaServeManager, _TelaProcessLease
                from backend.engine import tela_windows

                def transport(request):
                    return httpx.Response(200, json={"ready": True, "status": "ok"})

                if sys.argv[2] == "before-return":
                    original = tela_windows._create_job_process
                    def create(*args, **kwargs):
                        info = original(*args, **kwargs)
                        # Hold the exact old CreateProcess -> AssignJob window.
                        Path(sys.argv[1]).write_text(str(info.dwProcessId))
                        threading.Event().wait(timeout=60)
                        return info
                    tela_windows._create_job_process = create

                async def main():
                    client = SafeHttpClient(transport=httpx.MockTransport(transport), allow_loopback_hosts=True)
                    manager = TelaServeManager(client=client, existing_process_detector=lambda: [],
                                               lease=_TelaProcessLease(sys.argv[3]), health_poll_interval=0.01)
                    manager._command_for = lambda identity: [sys.executable, "-B", "-c", "import sys;sys.stdin.read()"]
                    try:
                        await manager.ensure_started(executable=Path("tela.exe"), models=Path.cwd(), checkpoint=Path("c"))
                        Path(sys.argv[1]).write_text(str(manager._process.pid))
                        await asyncio.Event().wait()
                    finally:
                        await manager.stop()
                        await client.aclose()
                asyncio.run(main())
            """)
            # stdin DEVNULL exits immediately; keep the test child alive with an event instead.
            script = script.replace("import sys;sys.stdin.read()", "import threading;threading.Event().wait(60)")
            parent = None
            child_pid = None
            try:
                parent = subprocess.Popen([sys.executable, "-B", "-c", script, str(pid_file),
                                           "before-return" if before_create_returns else "started",
                                           f"ZaneJobTest-{os.getpid()}-{time.time_ns()}"],
                                          env={**os.environ, "PYTHONPATH": str(Path.cwd())},
                                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,)
                await _until(pid_file.exists, process=parent)
                child_pid = int(pid_file.read_text())
                self.assertTrue(_windows_process_alive(child_pid))
                _close_process(parent)
                await _until(lambda: not _windows_process_alive(child_pid), timeout=10)
                self.assertFalse(_windows_process_alive(child_pid))
            finally:
                if parent is not None:
                    _close_process(parent)
                if child_pid is None and pid_file.exists():
                    child_pid = int(pid_file.read_text())
                if child_pid is not None and _windows_process_alive(child_pid):
                    subprocess.run(
                        ["taskkill", "/PID", str(child_pid), "/F"], capture_output=True, timeout=10,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                    )
                    await _until(lambda: not _windows_process_alive(child_pid), timeout=10)

    async def test_parent_death_kills_started_child(self) -> None:
        await self._parent_death(before_create_returns=False)

    async def test_parent_death_before_create_returns_kills_child(self) -> None:
        await self._parent_death(before_create_returns=True)


if __name__ == "__main__":
    unittest.main()
