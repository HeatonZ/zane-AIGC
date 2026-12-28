"""Fail-closed Windows Job Object guard tests for the single-use Bun worker.

The architecture audit found the guard could be skipped silently: ``create_job_object``
returned ``None`` on any failure and the host kept running the worker unguarded,
``assign_process``'s result was discarded, and ``Popen``/``assign`` sat outside the
``try`` that owns the cleanup.

These tests pin the fail-closed contract:

* a create/configure failure raises ``JobGuardError(JOB_GUARD_CREATE_FAILED)`` and
  closes the partially built handle;
* an assign failure raises ``JobGuardError(JOB_GUARD_ASSIGN_FAILED)``, the client
  terminates the just-spawned process tree, closes the handle and surfaces a
  structured ``JsWorkerError`` without ever entering the execution path;
* a ``Popen`` failure closes the handle and re-raises the original error;
* a host without Windows Job Objects skips the guard **explicitly and logged**;
* the success path keeps the guard until the end of the invocation.

Assertions are behavioral (Win32 API fakes with call counters, real spawned
processes inspected after the fact) rather than whole-file substring checks.
"""
from __future__ import annotations

import asyncio
import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from backend.js_worker import client as client_module
from backend.js_worker import process_limits
from backend.js_worker.client import BunJsWorkerClient, JsWorkerError

_IS_WINDOWS = os.name == "nt"
_BUN = shutil.which("bun")
_NEEDS_BUN = _IS_WINDOWS and _BUN is not None


_STILL_ACTIVE = 259


def _process_alive(pid: int) -> bool:
    """True only while the process is running.

    ``OpenProcess`` alone is not enough on Windows: an exited process stays
    openable while any handle to it survives (``Popen`` holds one), so the exit
    code has to be read to tell "running" from "exited but not yet released".
    """
    if not _IS_WINDOWS:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    lib = ctypes.WinDLL("kernel32", use_last_error=True)
    lib.OpenProcess.restype = ctypes.c_void_p
    lib.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    handle = lib.OpenProcess(0x1000, 0, pid)
    if not handle:
        return False
    code = ctypes.c_uint32(0)
    lib.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    ok = lib.GetExitCodeProcess(handle, ctypes.byref(code))
    lib.CloseHandle.argtypes = [ctypes.c_void_p]
    lib.CloseHandle(handle)
    return bool(ok) and code.value == _STILL_ACTIVE


def _wait_until(predicate, timeout_seconds: float, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _force_kill(pid: int) -> None:
    """Belt-and-braces cleanup so a failed assertion leaves no stray worker."""
    if not _IS_WINDOWS or not _process_alive(pid):
        return
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    _wait_until(lambda: not _process_alive(pid), 5.0)


class _FakeKernel32:
    """Minimal ``kernel32`` double that records every call it receives."""

    def __init__(
        self,
        *,
        create_handle: int = 0x1234,
        set_info: int = 1,
        assign: int = 1,
        open_process: int = 0x99,
        create_exception: BaseException | None = None,
        set_info_exception: BaseException | None = None,
        assign_exception: BaseException | None = None,
        open_process_exception: BaseException | None = None,
        close_result: int = 1,
        close_exception: BaseException | None = None,
        close_results: list[int | BaseException] | None = None,
    ) -> None:
        self.create_handle = create_handle
        self.set_info_result = set_info
        self.assign_result = assign
        self.open_process_result = open_process
        self.create_exception = create_exception
        self.set_info_exception = set_info_exception
        self.assign_exception = assign_exception
        self.open_process_exception = open_process_exception
        self.close_result = close_result
        self.close_exception = close_exception
        self.close_results = list(close_results) if close_results is not None else None
        self.created = 0
        self.closed: list[int] = []
        self.assigned: list[tuple[int, int]] = []
        self.limit_flags: list[int] = []
        self.job_memory_limits: list[int] = []

    def CreateJobObjectW(self, _attributes, _name):  # noqa: N802 - Win32 name
        self.created += 1
        if self.create_exception is not None:
            raise self.create_exception
        return self.create_handle

    def SetInformationJobObject(self, handle, info_class, info_ptr, size):  # noqa: N802
        assert info_class == process_limits._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION
        info = ctypes.cast(
            info_ptr, ctypes.POINTER(process_limits._ExtendedLimitInformation)
        ).contents
        self.limit_flags.append(int(info.BasicLimitInformation.LimitFlags))
        self.job_memory_limits.append(int(info.JobMemoryLimit))
        if self.set_info_exception is not None:
            raise self.set_info_exception
        return self.set_info_result

    def AssignProcessToJobObject(self, job_handle, process_handle):  # noqa: N802
        self.assigned.append((int(job_handle), int(process_handle)))
        if self.assign_exception is not None:
            raise self.assign_exception
        return self.assign_result

    def CloseHandle(self, handle):  # noqa: N802
        self.closed.append(int(handle))
        if self.close_results is not None:
            outcome = self.close_results.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        if self.close_exception is not None:
            raise self.close_exception
        return self.close_result

    def OpenProcess(self, _access, _inherit, _pid):  # noqa: N802
        if self.open_process_exception is not None:
            raise self.open_process_exception
        return self.open_process_result


class _FakeStream:
    def __init__(self, *, name: str = "stream", close_results: list[int | BaseException] | None = None) -> None:
        self.name = name
        self.closed = False
        self.close_calls = 0
        self.close_results = list(close_results) if close_results is not None else None

    def close(self) -> None:
        self.close_calls += 1
        if self.close_results is not None:
            outcome = self.close_results.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            if outcome:
                self.closed = True
                return
        self.closed = True


class _FakeTreeProc:
    """Controllable process double for termination and ownership tests."""

    def __init__(
        self,
        *,
        pid: int = 4243,
        kill_error: BaseException | None = None,
        wait_error: BaseException | None = None,
        wait_leaves_alive: bool = False,
        stdout_close_results: list[int | BaseException] | None = None,
    ) -> None:
        self.pid = pid
        self._returncode: int | None = None
        self.killed = False
        self.kill_calls = 0
        self.wait_calls = 0
        self.kill_error = kill_error
        self.wait_error = wait_error
        self.wait_leaves_alive = wait_leaves_alive
        self.stdin = _FakeStream(name="stdin")
        self.stdout = _FakeStream(name="stdout", close_results=stdout_close_results)
        self.stderr = _FakeStream(name="stderr")

    def poll(self) -> int | None:
        return self._returncode

    def kill(self) -> None:
        self.kill_calls += 1
        self.killed = True
        if self.kill_error is not None:
            raise self.kill_error
        self._returncode = -9

    def wait(self, timeout=None) -> int:
        self.wait_calls += 1
        if self.wait_error is not None:
            raise self.wait_error
        if self._returncode is None and not self.wait_leaves_alive:
            self._returncode = 0
        return self._returncode if self._returncode is not None else 0


class _FakeProc:
    """Stand-in for ``subprocess.Popen`` where only the process handle matters."""

    def __init__(self, handle: int | None = 0x42, pid: int = 4242) -> None:
        if handle is not None:
            self._handle = handle
        self.pid = pid


class CreateJobObjectTests(unittest.TestCase):
    def test_create_failure_raises_structured_error_without_leaking(self):
        fake = _FakeKernel32(create_handle=0)
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                process_limits.create_job_object(64)
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_CREATE_FAILED)
        self.assertIn("CreateJobObjectW", raised.exception.reason)
        self.assertEqual(fake.closed, [])

    def test_set_information_failure_closes_handle(self):
        fake = _FakeKernel32(set_info=0)
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                process_limits.create_job_object(64)
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_CREATE_FAILED)
        self.assertIn("SetInformationJobObject", raised.exception.reason)
        self.assertEqual(fake.closed, [0x1234])

    def test_windll_exception_is_wrapped_as_structured_create_error(self):
        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "_kernel32", side_effect=RuntimeError("windll exploded")),
        ):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                process_limits.create_job_object(64)
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_CREATE_FAILED)
        self.assertIn("windll exploded", raised.exception.reason)
        self.assertIn("RuntimeError", raised.exception.reason)

    def test_create_job_api_exception_is_structured_without_closing_null_handle(self):
        fake = _FakeKernel32(create_exception=OSError("create denied"))
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                process_limits.create_job_object(64)
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_CREATE_FAILED)
        self.assertIn("CreateJobObjectW", raised.exception.reason)
        self.assertIn("OSError", raised.exception.reason)
        self.assertEqual(fake.closed, [])

    def test_set_information_exception_closes_partial_handle(self):
        fake = _FakeKernel32(set_info_exception=RuntimeError("set info exploded"))
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                process_limits.create_job_object(64)
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_CREATE_FAILED)
        self.assertIn("SetInformationJobObject", raised.exception.reason)
        self.assertIn("RuntimeError", raised.exception.reason)
        self.assertEqual(fake.closed, [0x1234])

    def test_set_information_failure_close_failure_preserves_primary_reason(self):
        fake = _FakeKernel32(set_info=0, close_results=[0])
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                process_limits.create_job_object(64)
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_CREATE_FAILED)
        self.assertIn("SetInformationJobObject", raised.exception.reason)
        self.assertIn("CloseHandle", raised.exception.reason)
        self.assertEqual(fake.closed, [0x1234])

    def test_success_sets_kill_on_close_and_memory_ceiling(self):
        fake = _FakeKernel32()
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            guard = process_limits.create_job_object(256)
        self.assertIsNotNone(guard)
        assert guard is not None
        self.assertTrue(guard.active)
        self.assertEqual(guard.handle, 0x1234)
        self.assertEqual(fake.created, 1)
        expected_flags = (
            process_limits._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            | process_limits._JOB_OBJECT_LIMIT_JOB_MEMORY
        )
        self.assertEqual(fake.limit_flags, [expected_flags])
        self.assertEqual(fake.job_memory_limits, [256 * 1024 * 1024])

    def test_missing_kernel32_on_windows_is_unsupported_error(self):
        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "_kernel32", return_value=None),
        ):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                process_limits.create_job_object(None)
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_UNSUPPORTED)

    def test_unsupported_platform_returns_none(self):
        with mock.patch.object(process_limits, "platform_supports_job_objects", return_value=False):
            self.assertIsNone(process_limits.create_job_object(None))


class AssignProcessTests(unittest.TestCase):
    def test_assign_failure_raises_assign_failed(self):
        fake = _FakeKernel32(assign=0)
        guard = process_limits.JobObjectGuard(0x1234)
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                process_limits.assign_process(guard, _FakeProc(handle=0x42))
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertIn("AssignProcessToJobObject", raised.exception.reason)
        self.assertIn("pid=4242", raised.exception.reason)
        self.assertEqual(fake.assigned, [(0x1234, 0x42)])
        self.assertTrue(guard.active, "a failed assign must not close a live guard by itself")

    def test_assign_success_records_handles(self):
        fake = _FakeKernel32(assign=1)
        guard = process_limits.JobObjectGuard(0x1234)
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            process_limits.assign_process(guard, _FakeProc(handle=0x42))
        self.assertEqual(fake.assigned, [(0x1234, 0x42)])
        self.assertEqual(fake.closed, [], "a borrowed Popen handle must not be closed by assign")

    def test_assign_openprocess_fallback_handle_is_always_closed(self):
        fake = _FakeKernel32(assign=1, open_process=0x99)
        guard = process_limits.JobObjectGuard(0x1234)
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            process_limits.assign_process(guard, _FakeProc(handle=None, pid=777))
        self.assertEqual(fake.assigned, [(0x1234, 0x99)])
        self.assertEqual(fake.closed, [0x99])

    def test_assign_openprocess_exception_is_structured(self):
        fake = _FakeKernel32(open_process_exception=OSError("open denied"))
        guard = process_limits.JobObjectGuard(0x1234)
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                process_limits.assign_process(guard, _FakeProc(handle=None, pid=778))
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertIn("OpenProcess", raised.exception.reason)
        self.assertIn("OSError", raised.exception.reason)
        self.assertEqual(fake.closed, [])

    def test_assign_api_exception_is_structured_and_closes_fallback_handle(self):
        fake = _FakeKernel32(assign_exception=OSError("assign exploded"), open_process=0x99)
        guard = process_limits.JobObjectGuard(0x1234)
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                process_limits.assign_process(guard, _FakeProc(handle=None, pid=779))
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertIn("AssignProcessToJobObject", raised.exception.reason)
        self.assertIn("OSError", raised.exception.reason)
        self.assertEqual(fake.closed, [0x99])

    def test_assign_fallback_close_failure_does_not_override_primary_reason(self):
        fake = _FakeKernel32(assign=0, open_process=0x99, close_results=[0])
        guard = process_limits.JobObjectGuard(0x1234)
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                process_limits.assign_process(guard, _FakeProc(handle=None, pid=780))
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertIn("AssignProcessToJobObject", raised.exception.reason)
        self.assertIn("CloseHandle", raised.exception.reason)
        self.assertEqual(fake.closed, [0x99])

    def test_assign_fallback_close_failure_after_success_is_structured(self):
        fake = _FakeKernel32(assign=1, open_process=0x99, close_results=[0])
        guard = process_limits.JobObjectGuard(0x1234)
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                process_limits.assign_process(guard, _FakeProc(handle=None, pid=781))
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertIn("CloseHandle", raised.exception.reason)
        self.assertEqual(fake.closed, [0x99])

    def test_missing_process_handle_raises_assign_failed(self):
        fake = _FakeKernel32(open_process=0)
        guard = process_limits.JobObjectGuard(0x1234)
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                process_limits.assign_process(guard, _FakeProc(handle=None, pid=777))
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertIn("pid=777", raised.exception.reason)

    def test_assign_on_closed_guard_raises(self):
        fake = _FakeKernel32()
        guard = process_limits.JobObjectGuard(0x1234)
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            guard.close()
            with self.assertRaises(process_limits.JobGuardError) as raised:
                process_limits.assign_process(guard, _FakeProc())
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertEqual(fake.closed, [0x1234])

    def test_assign_without_guard_is_explicit_noop(self):
        self.assertIsNone(process_limits.assign_process(None, _FakeProc()))


class JobGuardErrorShapeTests(unittest.TestCase):
    def test_error_carries_code_reason_and_winerror(self):
        err = process_limits.JobGuardError(
            process_limits.JOB_GUARD_ASSIGN_FAILED,
            "AssignProcessToJobObject 挂载 worker（pid=1）失败（winerror=5）",
            winerror=5,
        )
        self.assertEqual(err.code, process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertEqual(err.winerror, 5)
        self.assertIn("winerror=5", err.reason)
        self.assertIn(process_limits.JOB_GUARD_ASSIGN_FAILED, str(err))


class JobGuardCloseTests(unittest.TestCase):
    def test_close_failure_retains_handle_for_retry_and_reports_reason(self):
        fake = _FakeKernel32(close_results=[0, 1])
        guard = process_limits.JobObjectGuard(0x1234)
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                guard.close()
            self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_CLOSE_FAILED)
            self.assertIn("CloseHandle", raised.exception.reason)
            self.assertTrue(guard.active, "a failed close must retain the handle for retry")
            self.assertEqual(guard.handle, 0x1234)
            self.assertEqual(fake.closed, [0x1234])
            guard.close()
            self.assertFalse(guard.active)
            self.assertIsNone(guard.handle)
            self.assertEqual(fake.closed, [0x1234, 0x1234])
            guard.close()
            self.assertEqual(fake.closed, [0x1234, 0x1234], "a closed guard must be idempotent")

    def test_close_exception_is_structured_and_retains_handle_for_retry(self):
        fake = _FakeKernel32(close_results=[OSError("close exploded"), 1])
        guard = process_limits.JobObjectGuard(0x1234)
        with mock.patch.object(process_limits, "_kernel32", return_value=fake):
            with self.assertRaises(process_limits.JobGuardError) as raised:
                guard.close()
            self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_CLOSE_FAILED)
            self.assertIn("CloseHandle", raised.exception.reason)
            self.assertIn("OSError", raised.exception.reason)
            self.assertTrue(guard.active)
            self.assertEqual(guard.handle, 0x1234)
            guard.close()
            self.assertFalse(guard.active)
            self.assertEqual(fake.closed, [0x1234, 0x1234])


class ClientFailClosedTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_failure_blocks_spawn_and_logs_once(self):
        boom = process_limits.JobGuardError(
            process_limits.JOB_GUARD_CREATE_FAILED,
            "CreateJobObjectW 返回空句柄（winerror=8）",
            winerror=8,
        )
        popen = mock.Mock(side_effect=AssertionError("worker must not be spawned"))
        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "create_job_object", side_effect=boom),
            mock.patch.object(client_module.subprocess, "Popen", popen),
            mock.patch.object(client_module, "log") as fake_log,
        ):
            client = BunJsWorkerClient()
            with self.assertRaises(JsWorkerError) as raised:
                await client.invoke("eval_code", {"code": "return {ok:true}", "timeoutMs": 1000})
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_CREATE_FAILED)
        self.assertIn("CreateJobObjectW", raised.exception.message)
        popen.assert_not_called()
        self.assertEqual(fake_log.call_count, 1)
        level, event = fake_log.call_args.args
        self.assertEqual(level, "error")
        self.assertEqual(event, "js_worker.job_guard_create_failed")
        self.assertEqual(fake_log.call_args.kwargs["code"], process_limits.JOB_GUARD_CREATE_FAILED)
        self.assertEqual(fake_log.call_args.kwargs["winerror"], 8)

    @unittest.skipUnless(_IS_WINDOWS, "needs real Windows Job Objects")
    async def test_popen_failure_closes_job_handle_and_raises_structured_spawn_error(self):
        guards: list[process_limits.JobObjectGuard] = []
        real_create = process_limits.create_job_object

        def create(*args, **kwargs):
            guard = real_create(*args, **kwargs)
            guards.append(guard)
            return guard

        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "create_job_object", side_effect=create),
            mock.patch.object(client_module, "resolve_bun_executable", return_value="bun"),
            mock.patch.object(client_module.subprocess, "Popen", side_effect=OSError("spawn failed")),
            mock.patch.object(client_module, "log") as fake_log,
        ):
            client = BunJsWorkerClient()
            with self.assertRaises(JsWorkerError) as raised:
                await client.invoke("eval_code", {"code": "return 1", "timeoutMs": 1000})
        self.assertEqual(raised.exception.code, "WORKER_SPAWN_FAILED")
        self.assertIn("spawn failed", raised.exception.message)
        self.assertIn("OSError", raised.exception.message)
        self.assertEqual(len(guards), 1)
        self.assertFalse(guards[0].active, "job handle leaked after a failed spawn")
        self.assertEqual(fake_log.call_count, 1, "a spawn failure must be logged exactly once")
        level, event = fake_log.call_args.args
        self.assertEqual(level, "error")
        self.assertIn("spawn", event)
        self.assertEqual(fake_log.call_args.kwargs["code"], "WORKER_SPAWN_FAILED")
        self.assertIn("spawn failed", fake_log.call_args.kwargs["reason"])

    async def test_popen_failure_cleanup_close_error_is_appended_without_overriding_spawn_code(self):
        fake = _FakeKernel32(close_results=[0])
        guard = process_limits.JobObjectGuard(0x1234)
        popen = mock.Mock(side_effect=OSError("spawn failed"))
        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "create_job_object", return_value=guard),
            mock.patch.object(process_limits, "_kernel32", return_value=fake),
            mock.patch.object(client_module, "resolve_bun_executable", return_value="bun"),
            mock.patch.object(client_module.subprocess, "Popen", popen),
            mock.patch.object(client_module, "log") as fake_log,
        ):
            client = BunJsWorkerClient()
            with self.assertRaises(JsWorkerError) as raised:
                await client.invoke("eval_code", {"code": "return 1", "timeoutMs": 1000})
        self.assertEqual(raised.exception.code, "WORKER_SPAWN_FAILED")
        self.assertIn("spawn failed", raised.exception.message)
        self.assertIn("CloseHandle", raised.exception.message)
        self.assertIn("清理诊断", raised.exception.message)
        self.assertTrue(guard.active, "failed CloseHandle must retain the handle")
        self.assertEqual(fake.closed, [0x1234])
        self.assertEqual(fake_log.call_count, 1)
        self.assertEqual(fake_log.call_args.kwargs["code"], "WORKER_SPAWN_FAILED")

    async def test_windows_create_returning_none_blocks_spawn_and_logs_once(self):
        popen = mock.Mock(side_effect=AssertionError("worker must not be spawned"))
        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "create_job_object", return_value=None),
            mock.patch.object(client_module, "resolve_bun_executable", return_value="bun"),
            mock.patch.object(client_module.subprocess, "Popen", popen),
            mock.patch.object(client_module, "log") as fake_log,
        ):
            client = BunJsWorkerClient()
            with self.assertRaises(JsWorkerError) as raised:
                await client.invoke("eval_code", {"code": "return 1", "timeoutMs": 1000})
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_CREATE_FAILED)
        self.assertIn("None", raised.exception.message)
        popen.assert_not_called()
        self.assertEqual(fake_log.call_count, 1)
        level, event = fake_log.call_args.args
        self.assertEqual(level, "error")
        self.assertEqual(event, "js_worker.job_guard_create_failed")
        self.assertEqual(fake_log.call_args.kwargs["code"], process_limits.JOB_GUARD_CREATE_FAILED)

    async def test_unexpected_create_exception_is_wrapped_and_blocks_spawn(self):
        popen = mock.Mock(side_effect=AssertionError("worker must not be spawned"))
        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "create_job_object", side_effect=RuntimeError("create hook exploded")),
            mock.patch.object(client_module, "resolve_bun_executable", return_value="bun"),
            mock.patch.object(client_module.subprocess, "Popen", popen),
            mock.patch.object(client_module, "log") as fake_log,
        ):
            client = BunJsWorkerClient()
            with self.assertRaises(JsWorkerError) as raised:
                await client.invoke("eval_code", {"code": "return 1", "timeoutMs": 1000})
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_CREATE_FAILED)
        self.assertIn("RuntimeError", raised.exception.message)
        self.assertIn("create hook exploded", raised.exception.message)
        popen.assert_not_called()
        self.assertEqual(fake_log.call_count, 1)
        level, event = fake_log.call_args.args
        self.assertEqual(level, "error")
        self.assertEqual(event, "js_worker.job_guard_create_failed")
        self.assertIn("RuntimeError", fake_log.call_args.kwargs["reason"])

    async def test_unsupported_platform_skips_guard_but_logs(self):
        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=False),
            mock.patch.object(client_module, "log") as fake_log,
        ):
            client = BunJsWorkerClient()
            guard = client._create_job_guard()
        self.assertIsNone(guard)
        self.assertEqual(fake_log.call_count, 1)
        level, event = fake_log.call_args.args
        self.assertEqual(level, "warn")
        self.assertEqual(event, "js_worker.job_guard_unsupported")


@unittest.skipUnless(_NEEDS_BUN, "needs Windows + bun")
class AssignFailureReapsWorkerTests(unittest.IsolatedAsyncioTestCase):
    """A real spawned worker must be killed when the job assignment fails."""

    async def test_assign_failure_kills_worker_closes_handle_and_skips_execution(self):
        guards: list[process_limits.JobObjectGuard] = []
        spawned: list[subprocess.Popen] = []
        alive_at_assign: list[bool] = []
        real_create = process_limits.create_job_object

        def create(*args, **kwargs):
            guard = real_create(*args, **kwargs)
            guards.append(guard)
            return guard

        def assign(guard, proc):
            spawned.append(proc)
            alive_at_assign.append(_process_alive(proc.pid))
            raise process_limits.JobGuardError(
                process_limits.JOB_GUARD_ASSIGN_FAILED,
                "AssignProcessToJobObject 挂载 worker 失败（winerror=5）",
                winerror=5,
            )

        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "create_job_object", side_effect=create),
            mock.patch.object(process_limits, "assign_process", side_effect=assign),
            mock.patch.object(client_module, "log") as fake_log,
        ):
            client = BunJsWorkerClient()
            started = time.monotonic()
            with self.assertRaises(JsWorkerError) as raised:
                await client.invoke(
                    "eval_code",
                    {"code": "return { shouldNeverRun: true };", "timeoutMs": 5000},
                    timeout_seconds=30,
                )
            wall = time.monotonic() - started

        self.assertEqual(len(spawned), 1, "expected exactly one spawned worker")
        pid = spawned[0].pid
        self.addCleanup(_force_kill, pid)
        self.assertEqual(alive_at_assign, [True], "the worker must have been running when assign failed")
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertIn("winerror=5", raised.exception.message)
        # No waiting here on purpose: the terminate happens before the error
        # escapes. A later "not alive" check is not enough -- closing the worker's
        # stdin (`_close_worker_streams`) makes bun exit by itself, so only the
        # state at the moment the error surfaces proves that the kill ran.
        self.assertFalse(
            _process_alive(pid),
            f"worker {pid} was still running when the fail-closed error surfaced "
            "(the process tree was not terminated before returning)",
        )
        self.assertIsNotNone(spawned[0].poll(), "worker exit was never reaped")
        self.assertEqual(len(guards), 1)
        self.assertFalse(guards[0].active, "job handle leaked on the assign-failure path")
        self.assertEqual(fake_log.call_count, 1)
        level, event = fake_log.call_args.args
        self.assertEqual(level, "error")
        self.assertEqual(event, "js_worker.job_guard_assign_failed")
        self.assertEqual(fake_log.call_args.kwargs["pid"], pid)
        self.assertLess(wall, 20.0, "assign failure must not fall through to the execution timeout")

    async def test_assign_false_return_reaps_worker_closes_guard_and_logs_once(self):
        guards: list[process_limits.JobObjectGuard] = []
        spawned: list[subprocess.Popen] = []
        alive_at_assign: list[bool] = []
        real_create = process_limits.create_job_object

        def create(*args, **kwargs):
            guard = real_create(*args, **kwargs)
            guards.append(guard)
            return guard

        def assign(guard, proc):
            spawned.append(proc)
            alive_at_assign.append(_process_alive(proc.pid))
            return False

        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "create_job_object", side_effect=create),
            mock.patch.object(process_limits, "assign_process", side_effect=assign),
            mock.patch.object(client_module, "log") as fake_log,
        ):
            client = BunJsWorkerClient()
            started = time.monotonic()
            with self.assertRaises(JsWorkerError) as raised:
                await client.invoke(
                    "eval_code",
                    {"code": "return { shouldNeverRun: true };", "timeoutMs": 5000},
                    timeout_seconds=30,
                )
            wall = time.monotonic() - started

        self.assertEqual(len(spawned), 1)
        pid = spawned[0].pid
        self.addCleanup(_force_kill, pid)
        self.assertEqual(alive_at_assign, [True])
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertIn("False", raised.exception.message)
        self.assertFalse(_process_alive(pid), "worker survived assign returning False")
        self.assertIsNotNone(spawned[0].poll())
        self.assertEqual(len(guards), 1)
        self.assertFalse(guards[0].active)
        self.assertEqual(fake_log.call_count, 1)
        level, event = fake_log.call_args.args
        self.assertEqual(level, "error")
        self.assertEqual(event, "js_worker.job_guard_assign_failed")
        self.assertEqual(fake_log.call_args.kwargs["code"], process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertLess(wall, 20.0)

    async def test_unexpected_assign_exception_is_wrapped_and_worker_is_reaped(self):
        guards: list[process_limits.JobObjectGuard] = []
        spawned: list[subprocess.Popen] = []
        real_create = process_limits.create_job_object

        def create(*args, **kwargs):
            guard = real_create(*args, **kwargs)
            guards.append(guard)
            return guard

        def assign(guard, proc):
            spawned.append(proc)
            raise OSError("unexpected assign failure")

        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "create_job_object", side_effect=create),
            mock.patch.object(process_limits, "assign_process", side_effect=assign),
            mock.patch.object(client_module, "log") as fake_log,
        ):
            client = BunJsWorkerClient()
            started = time.monotonic()
            with self.assertRaises(JsWorkerError) as raised:
                await client.invoke(
                    "eval_code",
                    {"code": "return { shouldNeverRun: true };", "timeoutMs": 5000},
                    timeout_seconds=30,
                )
            wall = time.monotonic() - started

        self.assertEqual(len(spawned), 1)
        pid = spawned[0].pid
        self.addCleanup(_force_kill, pid)
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertIn("OSError", raised.exception.message)
        self.assertIn("unexpected assign failure", raised.exception.message)
        self.assertFalse(_process_alive(pid), "worker survived an unexpected assign exception")
        self.assertIsNotNone(spawned[0].poll())
        self.assertEqual(len(guards), 1)
        self.assertFalse(guards[0].active)
        self.assertEqual(fake_log.call_count, 1)
        level, event = fake_log.call_args.args
        self.assertEqual(level, "error")
        self.assertEqual(event, "js_worker.job_guard_assign_failed")
        self.assertEqual(fake_log.call_args.kwargs["code"], process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertIn("OSError", fake_log.call_args.kwargs["reason"])
        self.assertLess(wall, 20.0)


@unittest.skipUnless(_IS_WINDOWS, "needs a real Windows process tree")
class TerminateProcessTreeTests(unittest.TestCase):
    """``_terminate_process_tree`` must take down descendants, not just the child.

    The assign-failure path runs before the worker can spawn anything of its own,
    so the client-level test cannot prove ``taskkill /T`` works on a tree. This
    one builds a real parent + grandchild pair and asserts both are gone.
    """

    _PARENT_SCRIPT = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(120)'])\n"
        "open(sys.argv[1], 'w').write(str(child.pid))\n"
        "time.sleep(120)\n"
    )

    def test_terminate_kills_parent_and_grandchild(self):
        with tempfile.TemporaryDirectory(prefix="zane_job_tree_") as tmp:
            pid_file = Path(tmp) / "grandchild.pid"
            parent = subprocess.Popen(
                [sys.executable, "-B", "-c", self._PARENT_SCRIPT, str(pid_file)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                self.addCleanup(_force_kill, parent.pid)
                self.assertTrue(
                    _wait_until(lambda: pid_file.exists() and pid_file.read_text().strip() != "", 20.0),
                    "parent never reported its grandchild pid",
                )
                grandchild = int(pid_file.read_text(encoding="utf-8").strip())
                self.addCleanup(_force_kill, grandchild)
                self.assertTrue(_wait_until(lambda: _process_alive(grandchild), 10.0))
                self.assertTrue(_process_alive(parent.pid))

                client_module._terminate_process_tree(parent)

                self.assertIsNotNone(parent.poll(), "parent was not reaped")
                self.assertFalse(_process_alive(parent.pid), "parent survived terminate")
                self.assertTrue(
                    _wait_until(lambda: not _process_alive(grandchild), 10.0),
                    f"grandchild {grandchild} survived terminate (tree not killed)",
                )
            finally:
                if parent.poll() is None:
                    _force_kill(parent.pid)
                try:
                    parent.wait(timeout=5)
                except Exception:
                    pass
                for stream in (parent.stdin, parent.stdout, parent.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass


@unittest.skipUnless(_IS_WINDOWS, "needs Windows taskkill semantics")
class TerminateProcessTreeContractTests(unittest.TestCase):
    def test_taskkill_failure_kills_root_but_still_raises_structured_termination_error(self):
        proc = _FakeTreeProc(pid=5150)
        completed = subprocess.CompletedProcess(["taskkill"], 1)
        with mock.patch.object(client_module.subprocess, "run", return_value=completed) as fake_run:
            with self.assertRaises(JsWorkerError) as raised:
                client_module._terminate_process_tree(proc)
        self.assertEqual(raised.exception.code, client_module.WORKER_TERMINATE_FAILED)
        self.assertIn("taskkill", raised.exception.message)
        self.assertIn("1", raised.exception.message)
        fake_run.assert_called_once()
        self.assertEqual(
            fake_run.call_args.args[0],
            ["taskkill", "/PID", "5150", "/T", "/F"],
        )
        self.assertGreaterEqual(proc.kill_calls, 1, "root cleanup should still be attempted")
        self.assertGreaterEqual(proc.wait_calls, 1, "proc.wait must confirm exit even when tree kill failed")

    def test_taskkill_exception_is_structured_and_root_cleanup_still_runs(self):
        proc = _FakeTreeProc(pid=5151)
        with mock.patch.object(
            client_module.subprocess, "run", side_effect=OSError("taskkill missing")
        ):
            with self.assertRaises(JsWorkerError) as raised:
                client_module._terminate_process_tree(proc)
        self.assertEqual(raised.exception.code, client_module.WORKER_TERMINATE_FAILED)
        self.assertIn("taskkill", raised.exception.message)
        self.assertIn("OSError", raised.exception.message)
        self.assertIn("taskkill missing", raised.exception.message)
        self.assertGreaterEqual(proc.kill_calls, 1)
        self.assertGreaterEqual(proc.wait_calls, 1)

    def test_wait_timeout_raises_structured_termination_error(self):
        proc = _FakeTreeProc(
            pid=5152,
            wait_error=subprocess.TimeoutExpired(["taskkill"], 5),
        )
        completed = subprocess.CompletedProcess(["taskkill"], 0)
        with mock.patch.object(client_module.subprocess, "run", return_value=completed):
            with self.assertRaises(JsWorkerError) as raised:
                client_module._terminate_process_tree(proc)
        self.assertEqual(raised.exception.code, client_module.WORKER_TERMINATE_FAILED)
        self.assertIn("wait", raised.exception.message)
        self.assertIn("TimeoutExpired", raised.exception.message)
        self.assertGreaterEqual(proc.wait_calls, 1)
        self.assertGreaterEqual(proc.kill_calls, 1, "root cleanup must still run after wait timeout")

    def test_wait_returning_while_process_is_still_alive_is_not_success(self):
        proc = _FakeTreeProc(pid=5153, wait_leaves_alive=True)
        completed = subprocess.CompletedProcess(["taskkill"], 0)
        with mock.patch.object(client_module.subprocess, "run", return_value=completed):
            with self.assertRaises(JsWorkerError) as raised:
                client_module._terminate_process_tree(proc)
        self.assertEqual(raised.exception.code, client_module.WORKER_TERMINATE_FAILED)
        self.assertIn("仍在运行", raised.exception.message)
        self.assertGreaterEqual(proc.wait_calls, 1)
        self.assertGreaterEqual(proc.kill_calls, 1, "root cleanup must still run when wait lied about exit")


@unittest.skipUnless(_IS_WINDOWS, "needs Windows taskkill semantics")
class SpawnOwnershipTests(unittest.IsolatedAsyncioTestCase):
    async def test_assign_failure_with_unreliable_tree_closes_guard_and_streams_and_reports_cleanup(self):
        proc = _FakeTreeProc(pid=6160)
        fake_kernel = _FakeKernel32()
        guard = process_limits.JobObjectGuard(0x1234)
        failure = process_limits.JobGuardError(
            process_limits.JOB_GUARD_ASSIGN_FAILED,
            "AssignProcessToJobObject 挂载 worker（pid=6160）失败（winerror=5）",
            winerror=5,
        )
        completed = subprocess.CompletedProcess(["taskkill"], 1)
        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "create_job_object", return_value=guard),
            mock.patch.object(process_limits, "_kernel32", return_value=fake_kernel),
            mock.patch.object(client_module, "resolve_bun_executable", return_value="bun"),
            mock.patch.object(process_limits, "assign_process", side_effect=failure),
            mock.patch.object(client_module.subprocess, "Popen", return_value=proc),
            mock.patch.object(client_module.subprocess, "run", return_value=completed),
            mock.patch.object(client_module, "log") as fake_log,
        ):
            client = BunJsWorkerClient()
            with self.assertRaises(JsWorkerError) as raised:
                await client._spawn_guarded_worker("bun", {})
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertIn("winerror=5", raised.exception.message)
        self.assertIn("taskkill", raised.exception.message)
        self.assertIn("清理诊断", raised.exception.message)
        self.assertNotIn("已终止该 worker", raised.exception.message)
        self.assertTrue(proc.stdin.closed and proc.stdout.closed and proc.stderr.closed)
        self.assertEqual(fake_kernel.closed, [0x1234], "job handle must close even when termination raises")
        self.assertFalse(guard.active)
        self.assertEqual(fake_log.call_count, 1)
        level, event = fake_log.call_args.args
        self.assertEqual(level, "error")
        self.assertEqual(event, "js_worker.job_guard_assign_failed")
        self.assertEqual(fake_log.call_args.kwargs["code"], process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertEqual(fake_log.call_args.kwargs["winerror"], 5)
        self.assertEqual(fake_log.call_args.kwargs["pid"], proc.pid)

    async def test_assign_cancellation_cleans_tree_streams_and_guard_before_reraising(self):
        proc = _FakeTreeProc(pid=6161)
        fake_kernel = _FakeKernel32()
        guard = process_limits.JobObjectGuard(0x1234)
        completed = subprocess.CompletedProcess(["taskkill"], 0)
        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "create_job_object", return_value=guard),
            mock.patch.object(process_limits, "_kernel32", return_value=fake_kernel),
            mock.patch.object(client_module, "resolve_bun_executable", return_value="bun"),
            mock.patch.object(process_limits, "assign_process", side_effect=asyncio.CancelledError()),
            mock.patch.object(client_module.subprocess, "Popen", return_value=proc),
            mock.patch.object(client_module.subprocess, "run", return_value=completed),
            mock.patch.object(client_module, "log") as fake_log,
        ):
            client = BunJsWorkerClient()
            with self.assertRaises(asyncio.CancelledError):
                await client._spawn_guarded_worker("bun", {})
        self.assertGreaterEqual(proc.wait_calls, 1, "tree cleanup must complete before cancellation escapes")
        self.assertTrue(proc.stdin.closed and proc.stdout.closed and proc.stderr.closed)
        self.assertEqual(fake_kernel.closed, [0x1234], "job handle leaked on assign cancellation")
        self.assertFalse(guard.active)
        self.assertEqual(fake_log.call_count, 0, "cancellation is not a guard failure log")

    async def test_stream_close_exception_does_not_skip_remaining_streams_or_guard(self):
        proc = _FakeTreeProc(pid=6162, stdout_close_results=[RuntimeError("stdout close exploded")])
        fake_kernel = _FakeKernel32()
        guard = process_limits.JobObjectGuard(0x1234)
        failure = process_limits.JobGuardError(
            process_limits.JOB_GUARD_ASSIGN_FAILED,
            "AssignProcessToJobObject 挂载 worker（pid=6162）失败（winerror=5）",
            winerror=5,
        )
        completed = subprocess.CompletedProcess(["taskkill"], 0)
        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "create_job_object", return_value=guard),
            mock.patch.object(process_limits, "_kernel32", return_value=fake_kernel),
            mock.patch.object(client_module, "resolve_bun_executable", return_value="bun"),
            mock.patch.object(process_limits, "assign_process", side_effect=failure),
            mock.patch.object(client_module.subprocess, "Popen", return_value=proc),
            mock.patch.object(client_module.subprocess, "run", return_value=completed),
            mock.patch.object(client_module, "log") as fake_log,
        ):
            client = BunJsWorkerClient()
            with self.assertRaises(JsWorkerError) as raised:
                await client._spawn_guarded_worker("bun", {})
        self.assertEqual(raised.exception.code, process_limits.JOB_GUARD_ASSIGN_FAILED)
        self.assertIn("stdout close exploded", raised.exception.message)
        self.assertIn("清理诊断", raised.exception.message)
        self.assertTrue(proc.stdin.closed)
        self.assertTrue(proc.stderr.closed)
        self.assertGreaterEqual(proc.stdout.close_calls, 1)
        self.assertEqual(fake_kernel.closed, [0x1234])
        self.assertEqual(fake_log.call_count, 1)


@unittest.skipUnless(_NEEDS_BUN, "needs Windows + bun")
class GuardLivesThroughInvocationTests(unittest.IsolatedAsyncioTestCase):
    async def test_successful_invocation_keeps_then_closes_guard(self):
        guards: list[process_limits.JobObjectGuard] = []
        assigned: list[bool] = []
        real_create = process_limits.create_job_object
        real_assign = process_limits.assign_process

        def create(*args, **kwargs):
            guard = real_create(*args, **kwargs)
            guards.append(guard)
            return guard

        def assign(guard, proc):
            assigned.append(guard is not None and guard.active)
            return real_assign(guard, proc)

        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "create_job_object", side_effect=create),
            mock.patch.object(process_limits, "assign_process", side_effect=assign),
        ):
            client = BunJsWorkerClient(memory_limit_mb=512)
            result = await client.invoke(
                "eval_code",
                {"code": "return { ok: true, n: 7 };", "timeoutMs": 2000},
                timeout_seconds=30,
            )
        self.assertEqual(result["outputs"], {"ok": True, "n": 7})
        self.assertEqual(len(guards), 1)
        self.assertEqual(assigned, [True], "guard must be installed before the worker runs")
        self.assertFalse(guards[0].active, "guard must be closed when the invocation ends")


if __name__ == "__main__":
    unittest.main()
