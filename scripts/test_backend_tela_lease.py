"""Process-level singleton and Windows Job lifetime regression (no GPU)."""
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
    handle = k.OpenProcess(0x00100000, False, pid)
    if not handle:
        return False
    try:
        return k.WaitForSingleObject(handle, 0) == 0x102
    finally:
        k.CloseHandle(handle)


class TelaLeaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_cross_process_contention_and_release(self) -> None:
        from backend.engine.tela_serve import _TelaProcessLease

        name = f"ZaneTestTela-{os.getpid()}-{time.time_ns()}"
        script = textwrap.dedent("""
            import sys, time
            from backend.engine.tela_serve import _TelaProcessLease
            lease = _TelaProcessLease(sys.argv[1])
            if not lease.acquire():
                print("BUSY", flush=True)
                raise SystemExit(3)
            print("HELD", flush=True)
            time.sleep(60)
        """)
        env = {**os.environ, "PYTHONPATH": str(Path.cwd())}
        first = subprocess.Popen([sys.executable, "-c", script, name], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, env=env)
        self.addCleanup(lambda: first.poll() is None and first.kill())
        self.assertEqual(first.stdout.readline().strip(), "HELD")
        second = subprocess.Popen([sys.executable, "-c", script, name], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=env)
        self.addCleanup(lambda: second.poll() is None and second.kill())
        self.assertEqual(second.wait(timeout=10), 3)
        self.assertEqual(second.stdout.read().strip(), "BUSY")
        first.kill()
        first.wait(timeout=10)
        third = subprocess.Popen([sys.executable, "-c", script, name], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, env=env)
        self.addCleanup(lambda: third.poll() is None and third.kill())
        self.assertEqual(third.stdout.readline().strip(), "HELD")
        third.kill()
        third.wait(timeout=10)

    async def test_parent_death_kills_spawned_child(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows Job Object regression")
        from backend.engine.tela_serve import TelaServeManager

        with tempfile.TemporaryDirectory(prefix="zane-tela-job-") as tmp:
            pid_file = Path(tmp) / "child.pid"
            script = textwrap.dedent("""
                import asyncio, sys, threading, time
                from pathlib import Path
                import httpx
                from backend.engine.http_client import SafeHttpClient
                from backend.engine.tela_serve import TelaServeManager

                def transport(request):
                    if request.url.path == "/health":
                        return httpx.Response(200, json={"ready": True, "status": "ok"})
                    return httpx.Response(404)

                def spawn(command, **kwargs):
                    child = __import__("subprocess").Popen(
                        [sys.executable, "-c", "import time; time.sleep(120)"],
                        stdout=__import__("subprocess").PIPE, stderr=__import__("subprocess").PIPE,
                    )
                    return child

                async def main():
                    client = SafeHttpClient(transport=httpx.MockTransport(transport), allow_loopback_hosts=True)
                    manager = TelaServeManager(client=client,
                                               port_allocator=lambda: 43999, health_poll_interval=0.01,
                                               existing_process_detector=lambda: [])
                    manager._command_for = lambda identity: [sys.executable, "-c", "import time; time.sleep(120)"]
                    await manager.ensure_started(executable=Path("tela.exe"), models=Path.cwd(),
                                                 checkpoint=Path("models/c.safetensors"))
                    Path(sys.argv[1]).write_text(str(manager._process.pid), encoding="utf-8")
                    await asyncio.Event().wait()

                asyncio.run(main())
            """)
            env = {**os.environ, "PYTHONPATH": str(Path.cwd())}
            parent = subprocess.Popen([sys.executable, "-c", script, str(pid_file)], env=env,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.addCleanup(lambda: parent.poll() is None and parent.kill())
            deadline = time.time() + 15
            while time.time() < deadline and not pid_file.exists():
                if parent.poll() is not None:
                    self.fail(parent.stderr.read() if parent.stderr else "parent exited")
                await asyncio.sleep(0.05)
            self.assertTrue(pid_file.exists())
            child_pid = int(pid_file.read_text(encoding="utf-8"))
            parent.kill()
            parent.wait(timeout=10)
            deadline = time.time() + 10
            alive = True
            while time.time() < deadline:
                alive = _windows_process_alive(child_pid)
                if not alive:
                    break
                await asyncio.sleep(0.05)
            if alive:
                subprocess.run(["taskkill", "/PID", str(child_pid), "/F"], capture_output=True)
            self.assertFalse(alive, "父进程被强杀后 Job Object 必须回收子进程")


if __name__ == "__main__":
    unittest.main()
