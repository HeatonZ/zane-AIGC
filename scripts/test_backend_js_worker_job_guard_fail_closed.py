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

import ctypes
import os
import shutil
import subprocess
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
    ) -> None:
        self.create_handle = create_handle
        self.set_info_result = set_info
        self.assign_result = assign
        self.open_process_result = open_process
        self.created = 0
        self.closed: list[int] = []
        self.assigned: list[tuple[int, int]] = []
        self.limit_flags: list[int] = []
        self.job_memory_limits: list[int] = []

    def CreateJobObjectW(self, _attributes, _name):  # noqa: N802 - Win32 name
        self.created += 1
        return self.create_handle

    def SetInformationJobObject(self, handle, info_class, info_ptr, size):  # noqa: N802
        assert info_class == process_limits._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION
        info = ctypes.cast(
            info_ptr, ctypes.POINTER(process_limits._ExtendedLimitInformation)
        ).contents
        self.limit_flags.append(int(info.BasicLimitInformation.LimitFlags))
        self.job_memory_limits.append(int(info.JobMemoryLimit))
        return self.set_info_result

    def AssignProcessToJobObject(self, job_handle, process_handle):  # noqa: N802
        self.assigned.append((int(job_handle), int(process_handle)))
        return self.assign_result

    def CloseHandle(self, handle):  # noqa: N802
        self.closed.append(int(handle))
        return 1

    def OpenProcess(self, _access, _inherit, _pid):  # noqa: N802
        return self.open_process_result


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
    async def test_popen_failure_closes_job_handle_and_reraises(self):
        guards: list[process_limits.JobObjectGuard] = []
        real_create = process_limits.create_job_object

        def create(*args, **kwargs):
            guard = real_create(*args, **kwargs)
            guards.append(guard)
            return guard

        with (
            mock.patch.object(process_limits, "platform_supports_job_objects", return_value=True),
            mock.patch.object(process_limits, "create_job_object", side_effect=create),
            mock.patch.object(client_module.subprocess, "Popen", side_effect=OSError("spawn failed")),
            mock.patch.object(client_module, "log"),
        ):
            client = BunJsWorkerClient()
            with self.assertRaises(OSError) as raised:
                await client.invoke("eval_code", {"code": "return 1", "timeoutMs": 1000})
        self.assertIn("spawn failed", str(raised.exception))
        self.assertEqual(len(guards), 1)
        self.assertFalse(guards[0].active, "job handle leaked after a failed spawn")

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
        self.assertTrue(
            _wait_until(lambda: not _process_alive(pid), 10.0),
            f"worker {pid} survived an assign failure",
        )
        self.assertEqual(len(guards), 1)
        self.assertFalse(guards[0].active, "job handle leaked on the assign-failure path")
        self.assertEqual(fake_log.call_count, 1)
        level, event = fake_log.call_args.args
        self.assertEqual(level, "error")
        self.assertEqual(event, "js_worker.job_guard_assign_failed")
        self.assertEqual(fake_log.call_args.kwargs["pid"], pid)
        self.assertLess(wall, 20.0, "assign failure must not fall through to the execution timeout")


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
