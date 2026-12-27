"""Real Bun worker cancel/timeout signal tests plus structural Python assertions."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
PYTHON = Path(os.environ.get("ZANE_PYTHON") or sys.executable)


def _bun_executable() -> str:
    found = shutil.which("bun")
    if found:
        return found
    candidate = Path.home() / ".bun" / "bin" / ("bun.exe" if os.name == "nt" else "bun")
    if candidate.is_file():
        return str(candidate)
    raise AssertionError("bun executable not found for fixture")


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        handle = kernel32.OpenProcess(0x00100000 | 0x1000, False, int(pid))
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _terminate_pid(pid: int, timeout: float = 10.0) -> None:
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel32.TerminateProcess.restype = ctypes.c_int
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        handle = kernel32.OpenProcess(0x0001 | 0x00100000, False, int(pid))
        if not handle:
            return
        try:
            kernel32.TerminateProcess(handle, 1)
            kernel32.WaitForSingleObject(handle, int(timeout * 1000))
        finally:
            kernel32.CloseHandle(handle)
        return
    import signal

    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return
        time.sleep(0.05)


_DRIVER = textwrap.dedent(
    '''
    import asyncio
    import json
    import sys
    import time

    root, entry, method, mode, timeout_seconds, timeout_ms, cancel_at = sys.argv[1:]
    sys.path.insert(0, root)

    import subprocess

    _spawned = []
    _RealPopen = subprocess.Popen

    class _TrackingPopen(_RealPopen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            _spawned.append(self)

    subprocess.Popen = _TrackingPopen

    from backend.js_worker.client import (
        BunJsWorkerClient,
        WorkerCallbacks,
        resolve_bun_executable,
    )

    async def main() -> None:
        client = BunJsWorkerClient()
        params = {"entryPath": entry, "timeoutMs": int(timeout_ms)}
        if method == "run_package_hook":
            params["hook"] = "tick"
        start = time.perf_counter()
        intentional_leak_pid = None
        try:
            if mode in ("cancel_task", "cancel_blocked_pipe"):
                callbacks = None
                if mode == "cancel_blocked_pipe":
                    async def store_get(key):
                        return {"value": "x" * 200000, "revision": 1}
                    callbacks = WorkerCallbacks(store_get=store_get)
                task = asyncio.create_task(client.invoke(
                    method, params, timeout_seconds=float(timeout_seconds), callbacks=callbacks))
                await asyncio.sleep(float(cancel_at))
                task.cancel()
                result = await asyncio.wait_for(task, timeout=8.0)
            elif mode == "cancel_event":
                cancel_event = asyncio.Event()
                async def fire_and_set():
                    await asyncio.sleep(float(cancel_at))
                    cancel_event.set()
                setter = asyncio.create_task(fire_and_set())
                result = await client.invoke(method, params, timeout_seconds=float(timeout_seconds), cancel_event=cancel_event)
                setter.cancel()
                await asyncio.gather(setter, return_exceptions=True)
            else:
                result = await client.invoke(method, params, timeout_seconds=float(timeout_seconds))
        except asyncio.CancelledError:
            outcome = {"cancelled": True, "elapsed": time.perf_counter() - start}
        except Exception as exc:
            outcome = {"ok": False, "cancelled": False, "error": str(exc),
                       "code": getattr(exc, "code", None), "elapsed": time.perf_counter() - start}
        else:
            outcome = {"ok": True, "cancelled": False, "result": result,
                       "elapsed": time.perf_counter() - start}
        if mode == "leak_owned_worker":
            leaked_proc = subprocess.Popen(
                [resolve_bun_executable(), "-e", "setTimeout(() => {}, 60000)"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            intentional_leak_pid = leaked_proc.pid
        outcome["workerPids"] = [proc.pid for proc in _spawned]
        outcome["leakedPids"] = [proc.pid for proc in _spawned if proc.poll() is None]
        outcome["intentionalLeakPid"] = intentional_leak_pid
        print(json.dumps(outcome))

    asyncio.run(main())
    '''
)


def _timeout_body(marker: Path, *, listens: bool = True) -> str:
    target = Path(marker).resolve().as_posix().replace("\\", "/")
    if not listens:
        return "export default function createPackage(f) {\n  return { async run() { await new Promise(() => {}); } };\n}\n"
    lines = [
        'import { writeFileSync } from "node:fs";',
        "export default function createPackage(f) {",
        "  return { async run({ signal }) {",
        "    await new Promise((_, reject) => {",
        f'      const MARKER = "{target}";',
        "      const onAbort = () => {",
        '        try { writeFileSync(MARKER, "aborted"); } catch { }',
        '        reject(new Error("JS_ABORT"));',
        "      };",
        "      if (signal.aborted) onAbort();",
        '      signal.addEventListener("abort", onAbort);',
        "    });",
        "  } };",
        "}",
        "",
    ]
    return "\n".join(lines)


def _hook_body(marker: Path) -> str:
    target = Path(marker).resolve().as_posix().replace("\\", "/")
    lines = [
        'import { writeFileSync } from "node:fs";',
        "export default function createPackage(f) {",
        "  return { async run() { return {}; }, taskHooks: {",
        "    tick: async ({ signal }) => {",
        "      await new Promise((_, reject) => {",
        f'        const MARKER = "{target}";',
        "        const onAbort = () => {",
        '          try { writeFileSync(MARKER, "aborted"); } catch { }',
        '          reject(new Error("JS_HOOK_ABORT"));',
        "        };",
        "        if (signal.aborted) onAbort();",
        '        signal.addEventListener("abort", onAbort);',
        "      });",
        "    },",
        "  } };",
        "}",
        "",
    ]
    return "\n".join(lines)


def _blocked_pipe_body() -> str:
    lines = [
        "export default function createPackage(framework) {",
        "  return { async run() {",
        '    framework.store.get("big").catch(() => {});',
        "    while (true) {}",
        "  } };",
        "}",
        "",
    ]
    return "\n".join(lines)


class _RealWorkerCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        if not PYTHON.is_file():
            self.skipTest(f"configured venv missing: {PYTHON}")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        driver = self.tmp / "driver.py"
        driver.write_text(_DRIVER, encoding="utf-8")
        self.driver = driver
        self._last_result: dict | None = None

    def _package(self, name: str, body: str) -> Path:
        entry = self.tmp / "pkg" / name
        entry.mkdir(parents=True, exist_ok=True)
        (entry / "index.mjs").write_text(body, encoding="utf-8")
        return entry

    def _run(self, method: str, entry: Path, *, timeout_seconds: float, timeout_ms: int,
             mode: str = "wait", cancel_at: float = 0.0) -> dict:
        completed = subprocess.run(
            [str(PYTHON), "-B", str(self.driver), str(ROOT), str(entry), method, mode,
             str(timeout_seconds), str(timeout_ms), str(cancel_at)],
            capture_output=True, text=True, timeout=max(30.0, timeout_seconds * 2 + 30),
        )
        if completed.returncode != 0:
            raise AssertionError(f"driver failed: {completed.stderr.strip()}")
        data = json.loads(completed.stdout)
        self._last_result = data
        if mode != "leak_owned_worker" and isinstance(data.get("leakedPids"), list):
            for pid in data["leakedPids"]:
                if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                    self.addCleanup(_terminate_pid, pid)
        return data

    def _assert_no_new_bun(self):
        data = getattr(self, "_last_result", None)
        self.assertIsInstance(data, dict, "driver did not report worker accounting")
        workers = data.get("workerPids")
        leaked = data.get("leakedPids")
        self.assertIsInstance(workers, list, "driver workerPids must be a list")
        self.assertTrue(workers, "driver did not record an attributed worker")
        self.assertIsInstance(leaked, list, "driver leakedPids must be a list")
        for pid in workers + leaked:
            self.assertTrue(isinstance(pid, int) and not isinstance(pid, bool) and pid > 0,
                            f"invalid attributed PID: {pid!r}")
        self.assertEqual(len(workers), len(set(workers)), "duplicate attributed worker PID")
        self.assertTrue(set(leaked) <= set(workers), "leaked PID was not started by this driver")
        self.assertEqual(leaked, [], f"retained bun workers: {sorted(leaked)}")


class PackageTimeoutTests(_RealWorkerCase):
    async def test_js_timeout_fires_before_python_fallback_and_keeps_code_timeout(self):
        marker = self.tmp / "pkg" / "timeout.marker"
        entry = self._package("timeout", _timeout_body(marker))
        data = self._run("run_package", entry, timeout_seconds=4.0, timeout_ms=1000)
        self.assertEqual(data.get("code"), "CODE_TIMEOUT", data)
        self.assertLessEqual(data["elapsed"], 3.0, f"JS timer did not win before Python fallback: {data}")
        self.assertTrue(marker.is_file(), "JS abort listener never ran")
        self._assert_no_new_bun()

    async def test_python_fallback_still_reports_code_timeout_when_js_cannot_abort(self):
        marker = self.tmp / "pkg" / "noop.marker"
        entry = self._package("noop", _timeout_body(marker, listens=False))
        data = self._run("run_package", entry, timeout_seconds=3.0, timeout_ms=100000)
        self.assertEqual(data.get("code"), "CODE_TIMEOUT", data)
        self.assertFalse(marker.exists())
        self._assert_no_new_bun()


class PackageCancelTests(_RealWorkerCase):
    async def test_task_cancel_sends_frame_to_js_and_keeps_cancelled(self):
        marker = self.tmp / "pkg" / "cancel.marker"
        entry = self._package("cancel", _timeout_body(marker))
        data = self._run("run_package", entry, timeout_seconds=6.0, timeout_ms=60000,
                         mode="cancel_task", cancel_at=0.7)
        self.assertTrue(data.get("cancelled"), data)
        self.assertLessEqual(data["elapsed"], 4.0, f"cancel frame did not stop JS promptly: {data}")
        self.assertTrue(marker.is_file(), "cancel frame never reached the handler signal")
        self._assert_no_new_bun()

    async def test_cancel_event_also_sends_frame_and_keeps_cancelled(self):
        marker = self.tmp / "pkg" / "event.marker"
        entry = self._package("event", _timeout_body(marker))
        data = self._run("run_package", entry, timeout_seconds=6.0, timeout_ms=60000,
                         mode="cancel_event", cancel_at=0.7)
        self.assertTrue(data.get("cancelled"), data)
        self.assertTrue(marker.is_file(), "cancel_event path did not send the frame")
        self._assert_no_new_bun()

    async def test_cancel_while_callback_reply_is_blocked_is_bounded(self):
        entry = self._package("blocked_pipe", _blocked_pipe_body())
        data = self._run("run_package", entry, timeout_seconds=12.0, timeout_ms=60000,
                         mode="cancel_blocked_pipe", cancel_at=0.8)
        self.assertTrue(data.get("cancelled"), data)
        self.assertLessEqual(data["elapsed"], 4.5, f"cancel hung behind blocked stdin write: {data}")
        self._assert_no_new_bun()

    async def test_cancel_without_js_listener_still_cleans_up_within_grace(self):
        marker = self.tmp / "pkg" / "noop_cancel.marker"
        entry = self._package("noop_cancel", _timeout_body(marker, listens=False))
        data = self._run("run_package", entry, timeout_seconds=6.0, timeout_ms=60000,
                         mode="cancel_task", cancel_at=0.7)
        self.assertTrue(data.get("cancelled"), data)
        self.assertLessEqual(data["elapsed"], 4.5, f"grace period did not bound cleanup: {data}")
        self._assert_no_new_bun()


class HookTimeoutTests(_RealWorkerCase):
    async def test_hook_js_timer_fires_before_python_fallback(self):
        marker = self.tmp / "pkg" / "hook.marker"
        entry = self._package("hook", _hook_body(marker))
        data = self._run("run_package_hook", entry, timeout_seconds=3.0, timeout_ms=1000)
        self.assertEqual(data.get("code"), "CODE_TIMEOUT", data)
        self.assertLessEqual(data["elapsed"], 2.5, f"hook JS timer did not win before Python fallback: {data}")
        self.assertTrue(marker.is_file(), "hook abort listener never ran")
        self._assert_no_new_bun()


class ServiceCancelContractTests(_RealWorkerCase):
    async def test_existing_cancel_finalize_contract_still_holds(self):
        completed = subprocess.run(
            [str(PYTHON), "-B", "-m", "unittest",
             "scripts.test_backend_package_run_cancel_generation."
             "ServiceCancelTests.test_local_http_cancel_timeout_returns_running_not_preemptive_finalize"],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)


class BunWorkerAttributionTests(_RealWorkerCase):
    async def test_unrelated_live_bun_is_not_attributed_to_driver(self):
        bun = _bun_executable()
        ready = self.tmp / "external_bun.ready"
        script = (
            'import { writeFileSync } from "node:fs";'
            'writeFileSync(process.argv[1], "ready");'
            "await Bun.sleep(60000);"
        )
        external = subprocess.Popen(
            [bun, "-e", script, str(ready)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 10.0
            while not ready.is_file():
                if external.poll() is not None:
                    self.fail(f"external bun fixture exited before READY: {external.returncode}")
                if time.monotonic() >= deadline:
                    self.fail("timed out waiting for external bun fixture READY")
                await asyncio.sleep(0.05)
            self.assertIsNone(external.poll(), "external bun fixture is not alive after READY")

            marker = self.tmp / "pkg" / "attribution.marker"
            entry = self._package("attribution", _timeout_body(marker))
            data = self._run("run_package", entry, timeout_seconds=4.0, timeout_ms=1000)
            self._assert_no_new_bun()
            worker_pids = data.get("workerPids")
            self.assertIsInstance(worker_pids, list, data)
            self.assertTrue(worker_pids, f"driver did not record its own worker: {data}")
            self.assertNotIn(external.pid, worker_pids, data)
            self.assertEqual(data.get("leakedPids"), [], data)
            self.assertEqual(data.get("code"), "CODE_TIMEOUT", data)
            self.assertTrue(marker.is_file(), "JS abort listener never ran")
            self.assertIsNone(external.poll(), "external bun fixture exited during worker run")
        finally:
            if external.poll() is None:
                external.kill()
            external.wait(timeout=10.0)

    async def test_driver_owned_leaked_bun_is_reported_by_assertion(self):
        bun = _bun_executable()
        marker = self.tmp / "pkg" / "leak_owned.marker"
        entry = self._package("leak_owned", _timeout_body(marker))
        cleanup_pids: set[int] = set()
        try:
            data = self._run(
                "run_package", entry, timeout_seconds=4.0, timeout_ms=1000,
                mode="leak_owned_worker",
            )
            intentional_pid = data.get("intentionalLeakPid")
            if isinstance(intentional_pid, int) and not isinstance(intentional_pid, bool):
                cleanup_pids.add(intentional_pid)
            leaked = data.get("leakedPids")
            if isinstance(leaked, list):
                cleanup_pids.update(
                    pid for pid in leaked
                    if isinstance(pid, int) and not isinstance(pid, bool)
                )
            with self.assertRaises(AssertionError) as caught:
                self._assert_no_new_bun()
            self.assertIsInstance(data.get("leakedPids"), list, data)
            self.assertIsInstance(intentional_pid, int, data)
            self.assertNotIsInstance(intentional_pid, bool, data)
            self.assertEqual(data.get("leakedPids"), [intentional_pid], data)
            self.assertIn(intentional_pid, data.get("workerPids", []), data)
            self.assertTrue(_pid_alive(intentional_pid), "intentional leaked bun is not alive")
            self.assertIn(str(intentional_pid), str(caught.exception))
            self.assertEqual(data.get("code"), "CODE_TIMEOUT", data)
        finally:
            for pid in sorted(cleanup_pids):
                _terminate_pid(pid)


class WorkerAttributionFailClosedTests(_RealWorkerCase):
    async def test_missing_or_empty_driver_accounting_fails_closed(self):
        invalid_payloads = [
            None,
            {},
            {"workerPids": [], "leakedPids": []},
            {"workerPids": [123]},
            {"workerPids": [123], "leakedPids": None},
            {"workerPids": [True], "leakedPids": []},
            {"workerPids": ["123"], "leakedPids": []},
            {"workerPids": [0], "leakedPids": []},
            {"leakedPids": []},
            {"workerPids": [123], "leakedPids": [456]},
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                case = _RealWorkerCase()
                case._last_result = payload
                with self.assertRaises(AssertionError):
                    case._assert_no_new_bun()
        with self.subTest(payload="missing result"):
            case = _RealWorkerCase()
            with self.assertRaises(AssertionError):
                case._assert_no_new_bun()


class StructureTests(unittest.TestCase):
    @staticmethod
    def _parse(path: Path):
        import ast
        return ast.parse(path.read_text(encoding="utf-8"))

    @staticmethod
    def _module_constants(tree) -> dict[str, object]:
        import ast
        values: dict[str, object] = {}
        for node in tree.body:
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Constant)):
                values[node.targets[0].id] = node.value.value
        return values

    @staticmethod
    def _invoke_call(tree, method_name: str):
        import ast
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "invoke" and node.args
                    and isinstance(node.args[0], ast.Constant) and node.args[0].value == method_name):
                return node
        raise AssertionError(f"missing invoke({method_name!r}) call")

    def test_service_package_timeout_adds_buffer_only_to_python_side(self):
        import ast

        tree = self._parse(ROOT / "backend/domains/packages/service.py")
        constants = self._module_constants(tree)
        buffer_name = "_JS_WORKER_TIMEOUT_BUFFER_SECONDS"
        self.assertIn(buffer_name, constants)
        self.assertGreaterEqual(float(constants[buffer_name]), 5.0)
        call = self._invoke_call(tree, "run_package")
        params_dict = call.args[1]
        timeout_value = next(v for k, v in zip(params_dict.keys, params_dict.values)
                             if isinstance(k, ast.Constant) and k.value == "timeoutMs")
        js_names = {n.id for n in ast.walk(timeout_value) if isinstance(n, ast.Name)}
        self.assertIn("_PACKAGE_TIMEOUT_SECONDS", js_names)
        self.assertNotIn(buffer_name, js_names, "JS timeout must not include the host fallback buffer")
        kw = {k.arg: k.value for k in call.keywords if k.arg is not None}
        timeout_expr = kw["timeout_seconds"]
        self.assertIsInstance(timeout_expr, ast.BinOp)
        self.assertIsInstance(timeout_expr.op, ast.Add)
        names = {n.id for n in ast.walk(timeout_expr) if isinstance(n, ast.Name)}
        self.assertIn("_PACKAGE_TIMEOUT_SECONDS", names)
        self.assertIn(buffer_name, names)

    def test_service_hook_timeout_passes_js_timeout_and_buffers_python_side(self):
        import ast

        tree = self._parse(ROOT / "backend/domains/packages/service.py")
        constants = self._module_constants(tree)
        self.assertIn("_HOOK_TIMEOUT_SECONDS", constants)
        self.assertIn("_JS_WORKER_TIMEOUT_BUFFER_SECONDS", constants)
        call = self._invoke_call(tree, "run_package_hook")
        params_dict = call.args[1]
        timeout_value = next(v for k, v in zip(params_dict.keys, params_dict.values)
                             if isinstance(k, ast.Constant) and k.value == "timeoutMs")
        js_names = {n.id for n in ast.walk(timeout_value) if isinstance(n, ast.Name)}
        self.assertIn("_HOOK_TIMEOUT_SECONDS", js_names)
        self.assertNotIn("_JS_WORKER_TIMEOUT_BUFFER_SECONDS", js_names)
        kw = {k.arg: k.value for k in call.keywords if k.arg is not None}
        timeout_expr = kw["timeout_seconds"]
        self.assertIsInstance(timeout_expr, ast.BinOp)
        self.assertIsInstance(timeout_expr.op, ast.Add)
        names = {n.id for n in ast.walk(timeout_expr) if isinstance(n, ast.Name)}
        self.assertIn("_HOOK_TIMEOUT_SECONDS", names)
        self.assertIn("_JS_WORKER_TIMEOUT_BUFFER_SECONDS", names)

    def test_client_sends_cancel_frame_with_bounded_grace(self):
        import ast

        tree = self._parse(ROOT / "backend/js_worker/client.py")
        constants = self._module_constants(tree)
        self.assertEqual(constants.get("_CANCEL_FRAME_METHOD"), "$/cancel")
        grace = constants.get("_CANCEL_GRACE_SECONDS")
        self.assertIsInstance(grace, (int, float))
        self.assertGreater(grace, 0.0)
        self.assertLessEqual(grace, 2.0)
        graceful = next((n for n in ast.walk(tree)
                         if isinstance(n, ast.AsyncFunctionDef) and n.name == "_graceful_cancel"), None)
        self.assertIsNotNone(graceful, "client.py must define an async _graceful_cancel helper")
        write_calls = [n for n in ast.walk(graceful)
                       if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_write_line"]
        self.assertEqual(len(write_calls), 1)
        frame = write_calls[0].args[0]
        self.assertTrue(any(isinstance(n, ast.Constant) and n.value == "$/cancel"
                            or isinstance(n, ast.Name) and n.id == "_CANCEL_FRAME_METHOD"
                            for n in ast.walk(frame)))
        # The frame write itself must be wrapped in a hard deadline.
        wait_for_calls = [n for n in ast.walk(graceful)
                          if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                          and n.func.attr == "wait_for"]
        self.assertEqual(len(wait_for_calls), 1)
        self.assertTrue(any(node is write_calls[0] for node in ast.walk(wait_for_calls[0])))
        wait_for_kw = {k.arg: k.value for k in wait_for_calls[0].keywords if k.arg is not None}
        self.assertEqual(ast.unparse(wait_for_kw["timeout"]), "_CANCEL_GRACE_SECONDS")
        # The wait for the JS reply is bounded by the remaining shared deadline.
        wait_calls = [n for n in ast.walk(graceful)
                      if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "wait"]
        self.assertEqual(len(wait_calls), 1)
        wait_kw = {k.arg: k.value for k in wait_calls[0].keywords if k.arg is not None}
        wait_timeout_names = {n.id for n in ast.walk(wait_kw["timeout"]) if isinstance(n, ast.Name)}
        deadline_names = {n.id for n in ast.walk(graceful) if isinstance(n, ast.Name)}
        self.assertTrue(wait_timeout_names, "asyncio.wait timeout must be a dynamic remaining deadline")
        self.assertTrue(wait_timeout_names <= deadline_names)


if __name__ == "__main__":
    unittest.main()
