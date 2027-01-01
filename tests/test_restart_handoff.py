"""Regression tests for the background restart handoff spawn contract.

Lives in its own fast test file on purpose: ``test_backend_hotupdate_auto_updater.py``
is listed in ``tests/slow_tests.txt``, so a regression test placed there is skipped by
``bun run check:fast`` and could not guard the ``check:fast`` gate.
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import types
import unittest
from unittest.mock import patch


class RestartHandoffSpawnTests(unittest.TestCase):
    def test_nt_spawn_hides_console_without_detaching(self) -> None:
        from scripts import restart_handoff

        fake_proc = types.SimpleNamespace(pid=4242)
        # Windows branch: hide the console but never use DETACHED_PROCESS, because the
        # venv python.exe is a launcher stub whose console-less child would create a
        # brand new *visible* console (the popup black window after auto-update restart).
        with patch("scripts.restart_handoff.os.name", "nt"), patch(
            "scripts.restart_handoff.subprocess.Popen", return_value=fake_proc
        ) as popen:
            pid = restart_handoff.spawn_detached(["python", "-c", "pass"], cwd=Path.cwd())

        self.assertEqual(pid, 4242)
        kwargs = popen.call_args.kwargs
        flags = kwargs["creationflags"]
        self.assertEqual(flags & subprocess.CREATE_NO_WINDOW, subprocess.CREATE_NO_WINDOW)
        self.assertEqual(
            flags & subprocess.CREATE_NEW_PROCESS_GROUP, subprocess.CREATE_NEW_PROCESS_GROUP
        )
        self.assertEqual(flags & subprocess.DETACHED_PROCESS, 0)
        self.assertNotIn("start_new_session", kwargs)
        for key in ("stdin", "stdout", "stderr"):
            self.assertIs(kwargs[key], subprocess.DEVNULL)

        # A re-exec'ing launcher stub forwards the STARTUPINFO it was created with, so
        # SW_HIDE also hides any window created further down the chain.
        startupinfo = kwargs["startupinfo"]
        self.assertTrue(startupinfo.dwFlags & subprocess.STARTF_USESHOWWINDOW)
        self.assertEqual(startupinfo.wShowWindow, subprocess.SW_HIDE)

    def test_nt_handoff_helper_uses_the_same_windowless_spawn(self) -> None:
        from scripts import restart_handoff

        fake_proc = types.SimpleNamespace(pid=77)
        with patch("scripts.restart_handoff.os.name", "nt"), patch(
            "scripts.restart_handoff.subprocess.Popen", return_value=fake_proc
        ) as popen:
            pid = restart_handoff.spawn_restart_handoff(
                4321, ["python", "-m", "backend"], cwd=Path.cwd(), timeout_seconds=5.0
            )

        self.assertEqual(pid, 77)
        argv = popen.call_args.args[0]
        self.assertIn("restart_handoff.py", argv[2])
        self.assertEqual(argv[3:7], ["--wait-pid", "4321", "--timeout", "5.0"])
        self.assertEqual(argv[-3:], ["python", "-m", "backend"])
        self.assertEqual(
            popen.call_args.kwargs["creationflags"] & subprocess.DETACHED_PROCESS, 0
        )

    def test_posix_spawn_uses_new_session_instead_of_windows_flags(self) -> None:
        from scripts import restart_handoff

        fake_proc = types.SimpleNamespace(pid=4242)
        with patch("scripts.restart_handoff.os.name", "posix"), patch(
            "scripts.restart_handoff.subprocess.Popen", return_value=fake_proc
        ) as popen:
            restart_handoff.spawn_detached(["python"], cwd=Path.cwd())

        kwargs = popen.call_args.kwargs
        self.assertTrue(kwargs["start_new_session"])
        self.assertNotIn("creationflags", kwargs)
        self.assertNotIn("startupinfo", kwargs)

    def test_spawn_never_runs_a_real_service_process(self) -> None:
        """Both spawn paths must be mock-only: no process is created here."""
        from scripts import restart_handoff

        with patch("scripts.restart_handoff.subprocess.Popen") as popen:
            popen.return_value = types.SimpleNamespace(pid=1)
            restart_handoff.spawn_detached(["definitely-not-a-real-binary"], cwd=Path.cwd())
        self.assertEqual(popen.call_count, 1)


if __name__ == "__main__":
    unittest.main()
