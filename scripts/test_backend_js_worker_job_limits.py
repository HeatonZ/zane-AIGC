"""Windows Job Object resource guard tests for the single-use Bun worker.

Covers the audit's resource-quota gap: per-worker memory ceiling
(``JOB_OBJECT_LIMIT_JOB_MEMORY``) and ``KILL_ON_JOB_CLOSE`` descendant reaping,
plus structural guards so the wiring cannot silently disappear.

The behavioral tests need a real ``bun`` on Windows; they skip elsewhere so the
portable suite stays green.
"""
from __future__ import annotations

import ast
import asyncio
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from backend.js_worker import process_limits
from backend.js_worker.client import BunJsWorkerClient

ROOT = Path(__file__).resolve().parents[1]
_IS_WINDOWS = os.name == "nt"
_BUN = shutil.which("bun")
_NEEDS_BUN = _IS_WINDOWS and _BUN is not None

_HOG_SCRIPT = """
let arr = [];
for (let i = 0; i < 150; i++) { arr.push(Buffer.alloc(10 * 1024 * 1024, 1)); }
console.error("hog-done");
"""

_DETACHED_WORKER_SCRIPT = """
import { spawn } from "node:child_process";
import { writeFileSync } from "node:fs";
const p = spawn("bun", ["-e", "setTimeout(()=>{}, 60000)"], { detached: true, stdio: "ignore" });
p.unref();
writeFileSync(process.env.GRANDCHILD_PID_FILE, String(p.pid));
console.error("spawned " + p.pid);
await new Promise(() => {});
"""


def _write_script(directory: Path, name: str, body: str) -> Path:
    path = directory / name
    path.write_text(body, encoding="utf-8")
    return path


def _wait_until(predicate, timeout_seconds: float, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _process_alive(pid: int) -> bool:
    if not _IS_WINDOWS:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    handle = ctypes_open_process(pid)
    if not handle:
        return False
    ctypes_close_handle(handle)
    return True


def _force_kill(pid: int) -> None:
    """Terminate a process tree and wait until it is gone (no residue for later PID snapshots)."""
    if not _IS_WINDOWS:
        return
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    _wait_until(lambda: not _process_alive(pid), 5.0, interval=0.05)


def _close_pipes(proc: subprocess.Popen) -> None:
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


# Lazily imported ctypes helpers so the module still imports on non-Windows.
if _IS_WINDOWS:
    import ctypes  # noqa: E402

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    def ctypes_open_process(pid: int):
        lib = ctypes.WinDLL("kernel32", use_last_error=True)
        lib.OpenProcess.restype = ctypes.c_void_p
        lib.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        return lib.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)

    def ctypes_close_handle(handle) -> None:
        lib = ctypes.WinDLL("kernel32", use_last_error=True)
        lib.CloseHandle.argtypes = [ctypes.c_void_p]
        lib.CloseHandle(handle)


class ResolveMemoryLimitTests(unittest.TestCase):
    def test_default_is_one_gibibyte(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(process_limits.resolve_memory_limit_mb(), 1024)

    def test_env_override_wins_and_zero_disables(self):
        env = {process_limits.MEMORY_LIMIT_ENV_VAR: "256"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(process_limits.resolve_memory_limit_mb(), 256)
        env_zero = {process_limits.MEMORY_LIMIT_ENV_VAR: "0"}
        with mock.patch.dict(os.environ, env_zero, clear=True):
            self.assertIsNone(process_limits.resolve_memory_limit_mb())

    def test_explicit_argument_has_top_priority(self):
        with mock.patch.dict(
            os.environ, {process_limits.MEMORY_LIMIT_ENV_VAR: "256"}, clear=True
        ):
            self.assertEqual(process_limits.resolve_memory_limit_mb(64), 64)
            self.assertIsNone(process_limits.resolve_memory_limit_mb(0))

    def test_invalid_env_falls_back_to_default(self):
        with mock.patch.dict(
            os.environ, {process_limits.MEMORY_LIMIT_ENV_VAR: "not-a-number"}, clear=True
        ):
            self.assertEqual(process_limits.resolve_memory_limit_mb(), 1024)


@unittest.skipUnless(_NEEDS_BUN, "needs Windows + bun")
class MemoryLimitGuardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="zane_job_mem_")
        self.addCleanup(self._tmp.cleanup)
        self._dir = Path(self._tmp.name)
        self._hog = _write_script(self._dir, "hog.mjs", _HOG_SCRIPT)

    def _run_hog(self, memory_limit_mb: int | None):
        guard = process_limits.create_job_object(memory_limit_mb)
        proc = subprocess.Popen(
            [_BUN, "run", str(self._hog)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        process_limits.assign_process(guard, proc)
        started = time.monotonic()
        out, err = proc.communicate(timeout=20)
        wall = time.monotonic() - started
        process_limits.close_job(guard)
        return proc.returncode, wall, err.decode("utf-8", errors="replace")

    def test_low_limit_terminates_runaway_worker(self):
        returncode, wall, err = self._run_hog(64)
        self.assertNotEqual(returncode, 0, f"expected non-zero exit, stderr={err[-400:]}")
        self.assertLess(wall, 10.0, f"kill took too long: {wall:.2f}s")

    def test_budget_limit_lets_worker_finish(self):
        returncode, wall, err = self._run_hog(2048)
        self.assertEqual(returncode, 0, f"expected clean exit, stderr={err[-400:]}")
        self.assertIn("hog-done", err)
        self.assertLess(wall, 10.0)

    def test_no_guard_lets_worker_finish(self):
        proc = subprocess.Popen(
            [_BUN, "run", str(self._hog)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        out, err = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("hog-done", err.decode("utf-8", errors="replace"))


@unittest.skipUnless(_NEEDS_BUN, "needs Windows + bun")
class DetachedGrandchildTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="zane_job_gc_")
        self.addCleanup(self._tmp.cleanup)
        self._dir = Path(self._tmp.name)
        self._worker = _write_script(self._dir, "gc_worker.mjs", _DETACHED_WORKER_SCRIPT)
        self._pid_file = self._dir / "grandchild.pid"

    def _spawn_worker(self, guard):
        env = dict(os.environ)
        env["GRANDCHILD_PID_FILE"] = str(self._pid_file)
        proc = subprocess.Popen(
            [_BUN, "run", str(self._worker)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        process_limits.assign_process(guard, proc)
        return proc

    def _read_grandchild_pid(self) -> int:
        return int(self._pid_file.read_text(encoding="utf-8").strip())

    def test_kill_on_job_close_reaps_detached_grandchild(self):
        guard = process_limits.create_job_object(None)
        proc = self._spawn_worker(guard)
        try:
            self.assertTrue(
                _wait_until(lambda: self._pid_file.exists(), 10.0),
                "worker never reported a grandchild pid",
            )
            grandchild = self._read_grandchild_pid()
            self.assertTrue(_wait_until(lambda: _process_alive(grandchild), 5.0))
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
            _close_pipes(proc)
        finally:
            process_limits.close_job(guard)
        self.assertTrue(
            _wait_until(lambda: not _process_alive(grandchild), 6.0),
            f"detached grandchild {grandchild} survived job close",
        )
        _force_kill(grandchild)

    def test_without_guard_detached_grandchild_survives(self):
        proc = self._spawn_worker(None)
        try:
            self.assertTrue(
                _wait_until(lambda: self._pid_file.exists(), 10.0),
                "worker never reported a grandchild pid",
            )
            grandchild = self._read_grandchild_pid()
            self.assertTrue(_wait_until(lambda: _process_alive(grandchild), 5.0))
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
            _close_pipes(proc)
        finally:
            if proc.poll() is None:
                proc.kill()
        time.sleep(2.5)
        self.assertTrue(
            _process_alive(grandchild),
            "without a job the detached grandchild should still be alive",
        )
        _force_kill(grandchild)


@unittest.skipUnless(_NEEDS_BUN, "needs Windows + bun")
class NormalWorkerRoundtripTests(unittest.IsolatedAsyncioTestCase):
    async def test_eval_code_roundtrip_with_guard(self):
        client = BunJsWorkerClient(memory_limit_mb=512)
        result = await client.invoke(
            "eval_code",
            {"code": "return { ok: true, n: 42 };", "timeoutMs": 2000},
            timeout_seconds=20,
        )
        self.assertEqual(result["outputs"], {"ok": True, "n": 42})

    async def test_cancel_during_run_reaps_worker(self):
        client = BunJsWorkerClient()
        cancel = asyncio.Event()

        async def _cancel_soon():
            await asyncio.sleep(0.5)
            cancel.set()

        stopper = asyncio.create_task(_cancel_soon())
        try:
            with self.assertRaises(asyncio.CancelledError):
                await client.invoke(
                    "eval_code",
                    {"code": "await new Promise(() => {});", "timeoutMs": 60000},
                    timeout_seconds=20,
                    cancel_event=cancel,
                )
        finally:
            stopper.cancel()
            await asyncio.gather(stopper, return_exceptions=True)

    async def test_timeout_raises_code_timeout(self):
        client = BunJsWorkerClient()
        from backend.js_worker.client import JsWorkerError

        with self.assertRaises(JsWorkerError) as raised:
            await client.invoke(
                "eval_code",
                {"code": "await new Promise(() => {});", "timeoutMs": 60000},
                timeout_seconds=1.0,
            )
        self.assertEqual(raised.exception.code, "CODE_TIMEOUT")


@unittest.skipUnless(_NEEDS_BUN, "needs Windows + bun")
class ClientJobCloseReapsTests(unittest.IsolatedAsyncioTestCase):
    """The client must close the job handle so descendants are reaped on timeout."""

    _PACKAGE_INDEX = """
export default function () {
  return {
    async run(runInput) {
      const { spawn } = await import("node:child_process");
      const { writeFileSync } = await import("node:fs");
      const p = spawn("bun", ["-e", "setTimeout(()=>{}, 60000)"], { detached: true, stdio: "ignore" });
      p.unref();
      writeFileSync(runInput.inputs.grandchildPidFile, String(p.pid));
      await new Promise(() => {});
      return { outputs: {} };
    }
  };
}
"""

    async def test_timeout_closes_job_and_reaps_detached_grandchild(self):
        from backend.js_worker.client import JsWorkerError

        with tempfile.TemporaryDirectory(prefix="zane_job_client_") as tmp:
            directory = Path(tmp)
            pkg = directory / "pkg"
            pkg.mkdir()
            (pkg / "index.mjs").write_text(self._PACKAGE_INDEX, encoding="utf-8")
            pid_file = directory / "grandchild.pid"
            client = BunJsWorkerClient()
            with self.assertRaises(JsWorkerError):
                await client.invoke(
                    "run_package",
                    {
                        "entryPath": str(pkg / "index.mjs"),
                        "timeoutMs": 60000,
                        "packageId": "job-close-pkg",
                        "packageRunId": "job-close-run",
                        "inputs": {"grandchildPidFile": str(pid_file)},
                    },
                    timeout_seconds=2.0,
                )
            self.assertTrue(_wait_until(lambda: pid_file.exists(), 5.0), "package never spawned grandchild")
            grandchild = int(pid_file.read_text(encoding="utf-8").strip())
            self.assertTrue(
                _wait_until(lambda: not _process_alive(grandchild), 6.0),
                f"client did not close the job; grandchild {grandchild} survived",
            )
            _force_kill(grandchild)


class StructuralGuardTests(unittest.TestCase):
    """AST assertions so the Job Object wiring cannot be deleted silently."""

    def _dotted_call_names(self, tree: ast.AST) -> set[str]:
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                parts = []
                cursor = node.func
                while isinstance(cursor, ast.Attribute):
                    parts.append(cursor.attr)
                    cursor = cursor.value
                if isinstance(cursor, ast.Name):
                    parts.append(cursor.id)
                names.add(".".join(reversed(parts)))
        return names

    def test_client_wires_job_object_lifecycle(self):
        tree = ast.parse((ROOT / "backend/js_worker/client.py").read_text(encoding="utf-8"))
        calls = self._dotted_call_names(tree)
        for required in (
            "process_limits.create_job_object",
            "process_limits.assign_process",
            "process_limits.close_job",
        ):
            self.assertIn(required, calls, f"client.py no longer calls {required}")

    def test_process_limits_uses_required_win32_api(self):
        source = (ROOT / "backend/js_worker/process_limits.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                names.add(node.attr)
            elif isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                names.add(node.value)
        for required in (
            "CreateJobObjectW",
            "SetInformationJobObject",
            "AssignProcessToJobObject",
            "CloseHandle",
            "_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE",
            "_JOB_OBJECT_LIMIT_JOB_MEMORY",
        ):
            self.assertIn(required, names, f"process_limits.py missing {required}")

    def test_no_cpu_time_limit_flag(self):
        source = (ROOT / "backend/js_worker/process_limits.py").read_text(encoding="utf-8")
        self.assertNotIn("JOB_OBJECT_LIMIT_CPU_TIME", source)


if __name__ == "__main__":
    unittest.main()
