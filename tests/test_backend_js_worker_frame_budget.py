"""Bidirectional JSON-RPC frame budget tests for the Bun JS worker."""
from __future__ import annotations

import ast
import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from backend.js_worker import client as worker_client
from backend.js_worker.client import BunJsWorkerClient, JsWorkerError, WorkerCallbacks

ROOT = Path(__file__).resolve().parents[1]
STORE_VALUE_BUDGET = 4 * 1024 * 1024
FRAME_BUDGET = STORE_VALUE_BUDGET + 64 * 1024
_IS_WINDOWS = os.name == "nt"
_BUN = shutil.which("bun")
_NEEDS_BUN = _IS_WINDOWS and _BUN is not None
_REAL_POPEN = subprocess.Popen


class _FakeReader:
    """Blocking pipe reader with BufferedReader.readline/read semantics."""

    def __init__(self, data: bytes = b"", *, eof: bool = False) -> None:
        self._buf = bytearray(data)
        self._eof = eof
        self._closed = False
        self._cond = threading.Condition()
        self.bytes_consumed = 0

    def _take(self, count: int) -> bytes:
        out = bytes(self._buf[:count])
        del self._buf[:count]
        self.bytes_consumed += len(out)
        return out

    def readline(self, size: int = -1) -> bytes:
        with self._cond:
            while True:
                if self._closed:
                    return b""
                idx = self._buf.find(b"\n")
                if idx != -1 and (size < 0 or idx + 1 <= size):
                    return self._take(idx + 1)
                if size >= 0 and len(self._buf) >= size:
                    return self._take(size)
                if self._eof:
                    return self._take(len(self._buf))
                self._cond.wait()

    def read(self, size: int = -1) -> bytes:
        with self._cond:
            while True:
                if self._closed:
                    return b""
                if size is None or size < 0:
                    if self._eof:
                        return self._take(len(self._buf))
                    self._cond.wait()
                    continue
                if len(self._buf) >= size:
                    return self._take(size)
                if self._eof:
                    return self._take(len(self._buf))
                self._cond.wait()

    def mark_eof(self) -> None:
        with self._cond:
            self._eof = True
            self._cond.notify_all()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()


class _FakeWriter:
    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self.closed = False

    def write(self, data: bytes) -> int:
        self.writes.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class _FakeProc:
    def __init__(self, stdout: _FakeReader | None = None, stdin: _FakeWriter | None = None) -> None:
        self.stdin = stdin if stdin is not None else _FakeWriter()
        self.stdout = stdout if stdout is not None else _FakeReader(b"", eof=True)
        self.stderr = io.BytesIO(b"")
        self.pid = 99999999
        self._handle = None
        self.killed = False
        self._returncode: int | None = None

    def poll(self) -> int | None:
        return self._returncode

    def kill(self) -> None:
        self.killed = True
        self._returncode = -9
        mark_eof = getattr(self.stdout, "mark_eof", None)
        if callable(mark_eof):
            mark_eof()

    def wait(self) -> int:
        return self._returncode if self._returncode is not None else 0


def _frame_bytes(payload: dict) -> bytes:
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def _result_line(total_bytes: int) -> tuple[bytes, int]:
    base = {"jsonrpc": "2.0", "id": "main", "result": {"pad": ""}}
    pad_len = total_bytes - len(_frame_bytes(base))
    if pad_len < 0:
        raise ValueError("total_bytes too small")
    line = _frame_bytes({"jsonrpc": "2.0", "id": "main", "result": {"pad": "A" * pad_len}})
    if len(line) != total_bytes:
        raise AssertionError(f"expected {total_bytes} bytes, got {len(line)}")
    return line, pad_len


def _params_for_total(method: str, total_bytes: int, factory) -> dict:
    base = _frame_bytes({"jsonrpc": "2.0", "id": "main", "method": method, "params": factory("")})
    pad_len = total_bytes - len(base)
    if pad_len < 0:
        raise ValueError("total_bytes too small")
    params = factory("A" * pad_len)
    actual = _frame_bytes({"jsonrpc": "2.0", "id": "main", "method": method, "params": params})
    if len(actual) != total_bytes:
        raise AssertionError(f"expected {total_bytes} bytes, got {len(actual)}")
    return params


def _full_store_value(kind: str) -> str:
    """Make three distinct raw values whose real serialized size is exactly 4 MiB."""
    content_bytes = STORE_VALUE_BUDGET - 2
    if kind == "ascii":
        value = "A" * content_bytes
    elif kind == "chinese":
        count, tail = divmod(content_bytes, len("中".encode("utf-8")))
        value = "中" * count + "A" * tail
    elif kind == "escapes":
        segment = "".join(chr(c) for c in (34, 92, 1, 10, 13, 9, 31))
        encoded_bytes = len(json.dumps(segment, ensure_ascii=False).encode("utf-8")) - 2
        count, tail = divmod(content_bytes, encoded_bytes)
        value = segment * count + "A" * tail
    else:
        raise ValueError(kind)
    actual = len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
    if actual != STORE_VALUE_BUDGET:
        raise AssertionError(f"expected full store value, got {actual} bytes")
    return value


class FrameBudgetStructureTests(unittest.TestCase):
    @staticmethod
    def _parse(relative: str) -> ast.Module:
        return ast.parse((ROOT / relative).read_text(encoding="utf-8"))

    def test_client_declares_unified_frame_budget(self) -> None:
        tree = self._parse("backend/js_worker/client.py")
        expression = next(
            node.value
            for node in tree.body
            if isinstance(node, ast.Assign) and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "_MAX_WORKER_FRAME_BYTES"
        )
        self.assertTrue(all(
            isinstance(node, (ast.BinOp, ast.Mult, ast.Add, ast.Constant))
            for node in ast.walk(expression)
        ))
        value = eval(compile(ast.Expression(expression), "<budget>", "eval"), {"__builtins__": {}})
        self.assertEqual(value, FRAME_BUDGET)

    def test_client_readline_bounds_readline_and_never_reads_to_fill(self) -> None:
        tree = self._parse("backend/js_worker/client.py")
        func = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_readline"
        )
        calls = [node for node in ast.walk(func) if isinstance(node, ast.Call)]
        attributes = [node for node in ast.walk(func) if isinstance(node, ast.Attribute)]
        readline_attrs = [attr for attr in attributes if attr.attr == "readline"]
        self.assertEqual(len(readline_attrs), 1)
        self.assertNotIn("read", {attr.attr for attr in attributes})
        to_thread_calls = [
            call for call in calls
            if isinstance(call.func, ast.Attribute) and call.func.attr == "to_thread"
        ]
        self.assertEqual(len(to_thread_calls), 1)
        args = to_thread_calls[0].args
        self.assertTrue(any(isinstance(arg, ast.Attribute) and arg.attr == "readline" for arg in args))
        self.assertEqual(len(args), 2)
        limit = args[1]
        self.assertIsInstance(limit, ast.BinOp)
        self.assertIsInstance(limit.op, ast.Add)
        self.assertEqual(
            {n.id for n in ast.walk(limit) if isinstance(n, ast.Name)},
            {"_MAX_WORKER_FRAME_BYTES"},
        )
        self.assertEqual(
            [n.value for n in ast.walk(limit) if isinstance(n, ast.Constant)],
            [1],
        )

    def test_client_write_line_checks_budget_before_writing(self) -> None:
        tree = self._parse("backend/js_worker/client.py")
        func = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_write_line"
        )
        compare_lines: list[int] = []
        write_lines: list[int] = []
        for node in ast.walk(func):
            if isinstance(node, ast.Compare):
                names = {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}
                if "_MAX_WORKER_FRAME_BYTES" in names and "line" in names:
                    compare_lines.append(node.lineno)
            if isinstance(node, ast.Attribute) and node.attr == "write":
                write_lines.append(node.lineno)
        self.assertTrue(compare_lines, "write_line must compare the frame length to the budget")
        self.assertTrue(write_lines)
        self.assertLess(min(compare_lines), min(write_lines))


class _FakeWorkerHostTestCase(unittest.IsolatedAsyncioTestCase):
    """Base for tests that drive ``invoke`` with a fake ``Popen`` double.

    A fake process has no Win32 process handle, so it cannot be attached to a
    real Job Object. These tests therefore model a host without Windows Job
    Objects -- the explicit, logged unsupported skip -- instead of pretending a
    guard was installed. The fail-closed contract itself (including that this
    skip is logged, never silent) is covered by
    ``scripts/test_backend_js_worker_job_guard_fail_closed.py``.
    """

    async def asyncSetUp(self) -> None:
        self._patch_platform = mock.patch.object(
            worker_client.process_limits, "platform_supports_job_objects", return_value=False
        )
        self._patch_platform.start()
        self.addCleanup(self._patch_platform.stop)
        self._patch_log = mock.patch.object(worker_client, "log")
        self._patch_log.start()
        self.addCleanup(self._patch_log.stop)


class InboundFrameBudgetTests(_FakeWorkerHostTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self._patch_bun = mock.patch.object(worker_client, "resolve_bun_executable", return_value="bun")
        self._patch_bun.start()
        self.addCleanup(self._patch_bun.stop)

    async def _invoke_fake(self, proc: _FakeProc, *, timeout_seconds: float = 1.0, callbacks=None):
        with mock.patch.object(subprocess, "Popen", return_value=proc):
            return await BunJsWorkerClient().invoke(
                "eval_code",
                {"code": "return {};", "inputs": {}, "timeoutMs": 5000},
                timeout_seconds=timeout_seconds,
                callbacks=callbacks,
            )

    async def test_line_at_exact_budget_is_accepted(self) -> None:
        line, pad_len = _result_line(FRAME_BUDGET)
        proc = _FakeProc(_FakeReader(line, eof=False))
        started = time.monotonic()
        result = await self._invoke_fake(proc)
        self.assertEqual(result, {"pad": "A" * pad_len})
        self.assertLess(time.monotonic() - started, 0.5)

    async def test_line_one_byte_over_budget_fails_immediately(self) -> None:
        line, _pad = _result_line(FRAME_BUDGET + 1)
        proc = _FakeProc(_FakeReader(line, eof=False))
        started = time.monotonic()
        with self.assertRaises(JsWorkerError) as raised:
            await self._invoke_fake(proc, timeout_seconds=1.0)
        elapsed = time.monotonic() - started
        self.assertEqual(raised.exception.code, "WORKER_PROTOCOL_ERROR")
        self.assertIn("4 MiB", raised.exception.message)
        self.assertLess(elapsed, 0.5)
        self.assertTrue(proc.killed)

    async def test_over_budget_live_writer_fails_immediately_and_kills_worker(self) -> None:
        line, _pad = _result_line(FRAME_BUDGET + 112)
        proc = _FakeProc(_FakeReader(line, eof=False))
        started = time.monotonic()
        with self.assertRaises(JsWorkerError) as raised:
            await self._invoke_fake(proc, timeout_seconds=1.0)
        elapsed = time.monotonic() - started
        self.assertEqual(raised.exception.code, "WORKER_PROTOCOL_ERROR")
        self.assertIn("4 MiB", raised.exception.message)
        self.assertLess(elapsed, 0.5)
        self.assertTrue(proc.killed)

    async def test_legacy_4mib_plus_112_dead_zone_now_accepts_valid_frame(self) -> None:
        line, pad_len = _result_line(STORE_VALUE_BUDGET + 112)
        proc = _FakeProc(_FakeReader(line, eof=False))
        started = time.monotonic()
        result = await self._invoke_fake(proc, timeout_seconds=1.0)
        self.assertEqual(result, {"pad": "A" * pad_len})
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertTrue(proc.killed)

    async def test_legacy_dead_zone_also_errors_fast_with_original_budget_pinned(self) -> None:
        line, _pad_len = _result_line(STORE_VALUE_BUDGET + 112)
        proc = _FakeProc(_FakeReader(line, eof=False))
        started = time.monotonic()
        with mock.patch.object(worker_client, "_MAX_WORKER_FRAME_BYTES", STORE_VALUE_BUDGET):
            with self.assertRaises(JsWorkerError) as raised:
                await self._invoke_fake(proc, timeout_seconds=1.0)
        self.assertEqual(raised.exception.code, "WORKER_PROTOCOL_ERROR")
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertTrue(proc.killed)

    async def test_over_budget_with_eof_still_fails_immediately(self) -> None:
        line, _pad = _result_line(FRAME_BUDGET + 112)
        proc = _FakeProc(_FakeReader(line, eof=True))
        started = time.monotonic()
        with self.assertRaises(JsWorkerError) as raised:
            await self._invoke_fake(proc, timeout_seconds=1.0)
        self.assertEqual(raised.exception.code, "WORKER_PROTOCOL_ERROR")
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertTrue(proc.killed)

    async def test_eof_with_no_output_fails_fast_as_worker_exited(self) -> None:
        proc = _FakeProc(_FakeReader(b"", eof=True))
        started = time.monotonic()
        with self.assertRaises(JsWorkerError) as raised:
            await self._invoke_fake(proc, timeout_seconds=1.0)
        self.assertEqual(raised.exception.code, "WORKER_EXITED")
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertTrue(proc.killed)


class OutboundFrameBudgetTests(_FakeWorkerHostTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self._patch_bun = mock.patch.object(worker_client, "resolve_bun_executable", return_value="bun")
        self._patch_bun.start()
        self.addCleanup(self._patch_bun.stop)

    async def test_outbound_frame_at_exact_budget_is_written(self) -> None:
        params = _params_for_total("eval_code", FRAME_BUDGET, lambda pad: {"pad": pad})
        stdout = _FakeReader(_frame_bytes({"jsonrpc": "2.0", "id": "main", "result": {"value": 1}}), eof=False)
        proc = _FakeProc(stdout)
        with mock.patch.object(subprocess, "Popen", return_value=proc):
            result = await BunJsWorkerClient().invoke("eval_code", params, timeout_seconds=1.0)
        self.assertEqual(result, {"value": 1})
        self.assertEqual(len(proc.stdin.writes), 1)
        self.assertEqual(len(proc.stdin.writes[0]), FRAME_BUDGET)
        self.assertTrue(proc.stdin.writes[0].endswith(b"\n"))

    async def test_outbound_frame_one_byte_over_budget_rejected_before_write(self) -> None:
        params = _params_for_total("eval_code", FRAME_BUDGET + 1, lambda pad: {"pad": pad})
        stdout = _FakeReader(_frame_bytes({"jsonrpc": "2.0", "id": "main", "result": {"value": 1}}), eof=False)
        proc = _FakeProc(stdout)
        started = time.monotonic()
        with mock.patch.object(subprocess, "Popen", return_value=proc):
            with self.assertRaises(JsWorkerError) as raised:
                await BunJsWorkerClient().invoke("eval_code", params, timeout_seconds=1.0)
        elapsed = time.monotonic() - started
        self.assertEqual(raised.exception.code, "WORKER_PROTOCOL_ERROR")
        self.assertIn("Python→JS", raised.exception.message)
        self.assertIn("4 MiB", raised.exception.message)
        self.assertEqual(proc.stdin.writes, [])
        self.assertLess(elapsed, 0.5)
        self.assertTrue(proc.killed)

    async def test_outbound_frame_112_bytes_over_budget_is_zero_write_and_kills(self) -> None:
        params = _params_for_total("eval_code", FRAME_BUDGET + 112, lambda pad: {"pad": pad})
        proc = _FakeProc(_FakeReader(b"", eof=False))
        started = time.monotonic()
        with mock.patch.object(subprocess, "Popen", return_value=proc):
            with self.assertRaises(JsWorkerError) as raised:
                await BunJsWorkerClient().invoke("eval_code", params, timeout_seconds=1.0)
        self.assertEqual(raised.exception.code, "WORKER_PROTOCOL_ERROR")
        self.assertEqual(proc.stdin.writes, [])
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertTrue(proc.killed)

    async def test_oversized_callback_reply_rejected_before_write(self) -> None:
        callback_line = _frame_bytes({
            "jsonrpc": "2.0", "id": "cb-1", "method": "host.store.get", "params": {"key": "k"},
        })
        proc = _FakeProc(_FakeReader(callback_line, eof=True))

        async def store_get(key: str):
            return {"value": "B" * FRAME_BUDGET, "revision": 1}

        started = time.monotonic()
        with mock.patch.object(subprocess, "Popen", return_value=proc):
            with self.assertRaises(JsWorkerError) as raised:
                await BunJsWorkerClient().invoke(
                    "eval_code",
                    {"code": "return {};", "inputs": {}, "timeoutMs": 5000},
                    timeout_seconds=1.0,
                    callbacks=WorkerCallbacks(store_get=store_get),
                )
        elapsed = time.monotonic() - started
        self.assertEqual(raised.exception.code, "WORKER_PROTOCOL_ERROR")
        self.assertIn("Python→JS", raised.exception.message)
        self.assertEqual(len(proc.stdin.writes), 1)
        self.assertLess(len(proc.stdin.writes[0]), FRAME_BUDGET)
        self.assertLess(elapsed, 0.5)
        self.assertTrue(proc.killed)


class FullStoreValueFrameTests(_FakeWorkerHostTestCase):
    async def _assert_fake_get_full_value(self, kind: str) -> None:
        value = _full_store_value(kind)
        callback_line = _frame_bytes({
            "jsonrpc": "2.0", "id": "cb-1", "method": "host.store.get", "params": {"key": "k"},
        })
        result_line = _frame_bytes({"jsonrpc": "2.0", "id": "main", "result": {"ok": True}})
        proc = _FakeProc(_FakeReader(callback_line + result_line, eof=False))

        async def store_get(key: str):
            self.assertEqual(key, "k")
            return {"value": value, "revision": 1}

        with mock.patch.object(worker_client, "resolve_bun_executable", return_value="bun"), mock.patch.object(
            subprocess, "Popen", return_value=proc,
        ):
            result = await BunJsWorkerClient().invoke(
                "eval_code", {"code": "return {};"}, timeout_seconds=1.0,
                callbacks=WorkerCallbacks(store_get=store_get),
            )
        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(proc.stdin.writes), 2)
        expected = _frame_bytes({"jsonrpc": "2.0", "id": "cb-1", "result": {"value": value, "revision": 1}})
        self.assertEqual(proc.stdin.writes[1], expected)
        self.assertLessEqual(len(proc.stdin.writes[1]), FRAME_BUDGET)
        self.assertGreater(len(proc.stdin.writes[1]), STORE_VALUE_BUDGET)
        self.assertEqual(json.loads(proc.stdin.writes[1])["result"]["value"], value)
        self.assertTrue(proc.killed)

    async def test_full_4mib_ascii_store_get_uses_real_encoder(self) -> None:
        await self._assert_fake_get_full_value("ascii")

    async def test_full_4mib_chinese_store_get_uses_real_encoder(self) -> None:
        await self._assert_fake_get_full_value("chinese")

    async def test_full_4mib_escaped_store_get_uses_real_encoder(self) -> None:
        await self._assert_fake_get_full_value("escapes")


class RealChildFrameBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._patch_bun = mock.patch.object(worker_client, "resolve_bun_executable", return_value="bun")
        self._patch_bun.start()
        self.addCleanup(self._patch_bun.stop)

    async def test_live_child_writer_over_budget_is_killed_immediately(self) -> None:
        total = FRAME_BUDGET + 112
        script = (
            "import sys, time\n"
            f"total = {total}\n"
            "sys.stdout.buffer.write(b'A' * (total - 1) + b'\\n')\n"
            "sys.stdout.buffer.flush()\n"
            "time.sleep(60)\n"
        )
        spawned: list[subprocess.Popen] = []

        def spawn(args, **kwargs):
            proc = _REAL_POPEN(
                [sys.executable, "-B", "-c", script],
                stdin=kwargs.get("stdin"),
                stdout=kwargs.get("stdout"),
                stderr=kwargs.get("stderr"),
                env=kwargs.get("env"),
                creationflags=kwargs.get("creationflags", 0) if _IS_WINDOWS else 0,
            )
            spawned.append(proc)
            return proc

        started = time.monotonic()
        try:
            with mock.patch.object(subprocess, "Popen", side_effect=spawn):
                with self.assertRaises(JsWorkerError) as raised:
                    await BunJsWorkerClient().invoke(
                        "eval_code",
                        {"code": "return {};", "inputs": {}, "timeoutMs": 5000},
                        timeout_seconds=1.5,
                    )
            elapsed = time.monotonic() - started
            self.assertEqual(raised.exception.code, "WORKER_PROTOCOL_ERROR")
            self.assertIn("4 MiB", raised.exception.message)
            self.assertLess(elapsed, 1.0)
            self.assertEqual(len(spawned), 1)
            self.assertIsNotNone(spawned[0].poll(), "worker process survived frame budget violation")
        finally:
            for proc in spawned:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)


@unittest.skipUnless(_NEEDS_BUN, "needs Windows + bun")
class RealBunFrameBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        # Track only the subprocesses created by this test, not global Bun PIDs.
        self._spawned: list[subprocess.Popen] = []

        def spawn(*args, **kwargs):
            proc = _REAL_POPEN(*args, **kwargs)
            self._spawned.append(proc)
            return proc

        self._popen_patch = mock.patch.object(subprocess, "Popen", side_effect=spawn)
        self._popen_patch.start()
        self.addCleanup(self._popen_patch.stop)

    async def asyncTearDown(self) -> None:
        leaked = [proc.pid for proc in self._spawned if proc.poll() is None]
        # Always clean our own test children even when the assertion is red.
        for proc in self._spawned:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        self.assertEqual(leaked, [], "worker owned by this test survived invoke cleanup")

    def _write_package(self, directory: Path, body: str) -> Path:
        entry = directory / "index.mjs"
        entry.write_text(body, encoding="utf-8")
        return entry

    async def test_eval_code_accepts_exact_budget_request_frame(self) -> None:
        code = "return { n: inputs.pad.length, tail: inputs.pad.slice(-1) };"
        params = _params_for_total(
            "eval_code",
            FRAME_BUDGET,
            lambda pad: {"code": code, "inputs": {"pad": pad}, "timeoutMs": 5000},
        )
        started = time.monotonic()
        result = await BunJsWorkerClient().invoke("eval_code", params, timeout_seconds=20)
        elapsed = time.monotonic() - started
        self.assertEqual(result["outputs"], {"n": len(params["inputs"]["pad"]), "tail": "A"})
        self.assertLess(elapsed, 10.0)

    async def test_run_package_large_callback_frame_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zane_frame_pkg_") as tmp:
            entry = self._write_package(
                Path(tmp),
                "export default function createPackage(framework) {\n"
                "  return { async run({ inputs }) {\n"
                "    const big = inputs.big;\n"
                "    await framework.store.set('big', big, {});\n"
                "    return { ok: true, len: big.length };\n"
                "  } };\n"
                "}\n",
            )
            seen: dict[str, object] = {}

            async def store_set(key, value, opts):
                seen["key"] = key
                seen["len"] = len(value) if isinstance(value, str) else -1
                return {"revision": 1}

            big = "B" * (3 * 1024 * 1024)
            started = time.monotonic()
            result = await BunJsWorkerClient().invoke(
                "run_package",
                {
                    "packageId": "frame-budget-pkg",
                    "packageRunId": "frame-budget-run",
                    "entryPath": str(entry),
                    "inputs": {"big": big},
                    "timeoutMs": 10000,
                },
                timeout_seconds=20,
                callbacks=WorkerCallbacks(store_set=store_set),
            )
            elapsed = time.monotonic() - started
            self.assertEqual(seen, {"key": "big", "len": len(big)})
            self.assertEqual(result["result"], {"ok": True, "len": len(big)})
            self.assertLess(elapsed, 10.0)

    async def _assert_real_get_full_store_value(self, kind: str) -> None:
        value = _full_store_value(kind)
        frames: list[bytes] = []
        with tempfile.TemporaryDirectory(prefix="zane_frame_full_store_") as tmp:
            entry = self._write_package(
                Path(tmp),
                "export default function createPackage(framework) {\n"
                "  return { async run() {\n"
                "    const doc = await framework.store.get('full');\n"
                "    await framework.store.set('copy', doc.value, {});\n"
                "    return { chars: doc.value.length, bytes: Buffer.byteLength(JSON.stringify(doc.value), 'utf8') };\n"
                "  } };\n"
                "}\n",
            )
            copied: list[str] = []

            async def store_get(key: str):
                self.assertEqual(key, "full")
                # Calculate using the same Python encoder as the real _write_line;
                # the worker must parse that actual line, not an estimated +63B.
                frames.append(_frame_bytes({
                    "jsonrpc": "2.0", "id": "cb-1", "result": {"value": value, "revision": 1},
                }))
                return {"value": value, "revision": 1}

            async def store_set(key: str, received, opts):
                self.assertEqual(key, "copy")
                copied.append(received)
                return {"revision": 2}

            started = time.monotonic()
            result = await BunJsWorkerClient().invoke(
                "run_package", {"entryPath": str(entry), "timeoutMs": 5000}, timeout_seconds=8,
                callbacks=WorkerCallbacks(store_get=store_get, store_set=store_set),
            )
            self.assertLess(time.monotonic() - started, 10.0)
            self.assertEqual(result["result"], {"chars": len(value), "bytes": STORE_VALUE_BUDGET})
            self.assertEqual(copied, [value])
            self.assertEqual(len(frames), 1)
            self.assertGreater(len(frames[0]), STORE_VALUE_BUDGET)
            self.assertLessEqual(len(frames[0]), FRAME_BUDGET)

    async def test_full_4mib_ascii_store_value_bun_roundtrip(self) -> None:
        await self._assert_real_get_full_store_value("ascii")

    async def test_full_4mib_chinese_store_value_bun_roundtrip(self) -> None:
        await self._assert_real_get_full_store_value("chinese")

    async def test_full_4mib_escaped_store_value_bun_roundtrip(self) -> None:
        await self._assert_real_get_full_store_value("escapes")

    async def test_worker_rejects_its_own_oversized_host_call_frame(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zane_frame_big_") as tmp:
            entry = self._write_package(
                Path(tmp),
                "export default function createPackage(framework) {\n"
                "  return { async run() {\n"
                f"    await framework.store.set('big', 'C'.repeat({FRAME_BUDGET}), {{}});\n"
                "    return { ok: true };\n"
                "  } };\n"
                "}\n",
            )
            calls: list[str] = []

            async def store_set(key, value, opts):
                calls.append(key)
                return {"revision": 1}

            started = time.monotonic()
            with self.assertRaises(JsWorkerError) as raised:
                await BunJsWorkerClient().invoke(
                    "run_package",
                    {
                        "packageId": "frame-budget-big",
                        "packageRunId": "frame-budget-big-run",
                        "entryPath": str(entry),
                        "inputs": {},
                        "timeoutMs": 10000,
                    },
                    timeout_seconds=6,
                    callbacks=WorkerCallbacks(store_set=store_set),
                )
            elapsed = time.monotonic() - started
            self.assertEqual(raised.exception.code, "WORKER_PROTOCOL_ERROR")
            self.assertIn("JS→Python", raised.exception.message)
            self.assertIn("4 MiB", raised.exception.message)
            self.assertLess(elapsed, 5.0)
            self.assertEqual(calls, [])

    async def test_oversized_host_call_cannot_be_caught_and_reported_as_success(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zane_frame_catch_") as tmp:
            entry = self._write_package(
                Path(tmp),
                "export default function createPackage(framework) {\n"
                "  return { async run() {\n"
                "    try {\n"
                f"      await framework.store.set('big', 'C'.repeat({FRAME_BUDGET}), {{}});\n"
                "    } catch { }\n"
                "    return { ok: true };\n"
                "  } };\n"
                "}\n",
            )
            calls: list[str] = []

            async def store_set(key, value, opts):
                calls.append(key)
                return {"revision": 1}

            with self.assertRaises(JsWorkerError) as raised:
                await BunJsWorkerClient().invoke(
                    "run_package",
                    {"entryPath": str(entry), "timeoutMs": 10000},
                    timeout_seconds=6,
                    callbacks=WorkerCallbacks(store_set=store_set),
                )
            self.assertEqual(raised.exception.code, "WORKER_PROTOCOL_ERROR")
            self.assertEqual(calls, [])


@unittest.skipUnless(_NEEDS_BUN, "needs Windows + bun")
class RunnerStdinBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_runner_rejects_live_stdin_without_waiting_for_lf_or_eof(self) -> None:
        runner = ROOT / "backend" / "js_worker" / "runner.mjs"
        prefix = b'{"jsonrpc":"2.0","id":"main","method":"eval_code","params":{"pad":"'
        payload = prefix + b"A" * (FRAME_BUDGET + 112 - len(prefix))
        self.assertEqual(len(payload), FRAME_BUDGET + 112)
        self.assertNotIn(b"\n", payload)
        proc = _REAL_POPEN(
            [_BUN, "run", str(runner)], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        started = time.monotonic()
        write_task = None
        try:
            def write_open_pipe() -> None:
                try:
                    proc.stdin.write(payload)
                    proc.stdin.flush()
                except (BrokenPipeError, OSError):
                    # Rejecting before the writer finishes is also correct.
                    pass
                # Keep the writing endpoint open: no LF and no EOF are supplied.

            write_task = asyncio.create_task(asyncio.to_thread(write_open_pipe))
            line = await asyncio.wait_for(asyncio.to_thread(proc.stdout.readline), timeout=3.0)
            self.assertFalse(proc.stdin.closed, "test must not manufacture stdin EOF")
            message = json.loads(line)
            self.assertEqual(message["id"], "main")
            self.assertEqual(message["error"]["code"], "WORKER_PROTOCOL_ERROR")
            self.assertIn("Python→JS", message["error"]["message"])
            returncode = await asyncio.wait_for(asyncio.to_thread(proc.wait), timeout=3.0)
            self.assertNotEqual(returncode, 0)
            self.assertLess(time.monotonic() - started, 3.0)
        finally:
            if proc.poll() is None:
                proc.kill()
            await asyncio.to_thread(proc.wait, timeout=5)
            if write_task is not None:
                await asyncio.gather(write_task, return_exceptions=True)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass

    def test_runner_rejects_oversized_stdin_frame_with_structured_error(self) -> None:
        runner = ROOT / "backend" / "js_worker" / "runner.mjs"
        payload = (
            b'{"jsonrpc":"2.0","id":"main","method":"eval_code","params":{"pad":"'
            + b"A" * FRAME_BUDGET
            + b'"}}\n'
        )
        completed = subprocess.run(
            [_BUN, "run", str(runner)],
            input=payload,
            capture_output=True,
            timeout=20,
        )
        self.assertNotEqual(completed.returncode, 0)
        first_line = completed.stdout.split(b"\n", 1)[0]
        self.assertTrue(first_line, f"runner produced no error frame; stderr={completed.stderr!r}")
        message = json.loads(first_line.decode("utf-8"))
        err = message.get("error") or {}
        self.assertEqual(err.get("code"), "WORKER_PROTOCOL_ERROR")
        self.assertIn("Python→JS", str(err.get("message")))
        self.assertIn("4 MiB", str(err.get("message")))


if __name__ == "__main__":
    unittest.main()
