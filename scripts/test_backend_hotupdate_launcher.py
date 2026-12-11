"""Exercise the real launcher and host against disposable git snapshots and loopback ports."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import http.client
import json
import os
from pathlib import Path
import queue
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import weakref

from backend.core.config import BackendSettings
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler
from backend.hotupdate.cancel import CancelRegistry
from backend.hotupdate.host import RuntimeHost
from backend.hotupdate.snapshot import HotUpdateError, create_snapshot

ROOT = Path(__file__).resolve().parents[1]
ADMIN_ROUTE = "/api/v1/system/runtime-info"


def _http(port, path, *, body=None, token=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request("POST" if body is not None else "GET", path,
                     json.dumps(body) if body is not None else None, headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


class _SnapshotFixture:
    @classmethod
    def setUpClass(cls):
        if Path(tempfile.gettempdir()).resolve().is_relative_to(ROOT):
            raise RuntimeError("launcher fixtures must be outside the source tree")
        tmp = tempfile.TemporaryDirectory(prefix="hotupdate-launcher-")
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        cls.repo = cls.root / "repo"
        cls.updates = cls.root / "updates"
        shutil.copytree(ROOT / "backend", cls.repo / "backend", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (cls.repo / "scripts").mkdir()
        cls.launcher = cls.repo / "scripts" / "start.py"
        shutil.copy2(ROOT / "scripts" / "start.py", cls.launcher)
        shutil.copy2(ROOT / "package-lock.json", cls.repo)

        cls._git("init", "--quiet")
        cls.sha_a = cls._commit("launcher snapshot A")
        cls.snapshot_a = cls.updates / "a"
        create_snapshot(cls.repo, cls.sha_a, cls.snapshot_a, release_id="release-a", update_root=cls.updates)

        route = cls.repo / "backend" / "domains" / "ops" / "routes.py"
        content = route.read_text(encoding="utf-8")
        original = 'return HealthResponse(ok=True, service="zane-aigc-backend")'
        if content.count(original) != 1:
            raise AssertionError("expected one health handler for the code-switch fixture")
        route.write_text(content.replace(original, 'return HealthResponse(ok=True, service="updated-backend")'),
                         encoding="utf-8")
        cls.sha_b = cls._commit("launcher snapshot B")
        cls.snapshot_b = cls.updates / "b"
        create_snapshot(cls.repo, cls.sha_b, cls.snapshot_b, release_id="release-b", update_root=cls.updates)

    @classmethod
    def _git(cls, *args):
        return subprocess.run(
            ["git", "-C", str(cls.repo), "-c", "user.name=Launcher Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={cls.root / 'no-hooks'}", *args],
            check=True, capture_output=True, text=True, timeout=20,
        ).stdout.strip()

    @classmethod
    def _commit(cls, message):
        cls._git("add", ".")
        cls._git("commit", "--quiet", "-m", message)
        return cls._git("rev-parse", "HEAD")


class LauncherTests(_SnapshotFixture, unittest.TestCase):
    def setUp(self):
        self.data_dir = self.root / self._testMethodName
        self.control_file = self.data_dir / "runtime" / "control.json"

    def _command(self, *args):
        return [sys.executable, "-B", str(self.launcher), "--backend-v2-preview", "--control-stdin",
                "--database-dsn", "", "--packages-root", "", "--assets-root", "",
                "--port", "0", "--public-port", "0", "--data-dir", str(self.data_dir),
                "--release-id", "release-a", *args]

    def _start(self, *args):
        # Keep stderr out of the pipes so a noisy child cannot block readiness or shutdown.
        log = tempfile.TemporaryFile(mode="w+", encoding="utf-8", dir=self.root)
        self.addCleanup(log.close)
        child = subprocess.Popen(self._command(*args), cwd=self.repo, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=log, text=True, encoding="utf-8")
        ready = queue.Queue()

        def read_event():
            for line in child.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("event") == "backend-v2-listening":
                    ready.put(event)
                    return
            ready.put(None)

        reader = threading.Thread(target=read_event, daemon=True)
        reader.start()

        def stop():
            try:
                if child.poll() is None:
                    with suppress(BrokenPipeError):
                        child.stdin.write("stop\n")
                        child.stdin.flush()
                rc = child.wait(timeout=15)
                if event is not None:
                    self.assertEqual(rc, 0)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
                reader.join(timeout=5)
                child.stdin.close()
                child.stdout.close()

        event = None
        self.addCleanup(stop)
        try:
            event = ready.get(timeout=30)
        except queue.Empty:
            event = None
        if event is None:
            log.seek(0)
            self.fail(f"launcher did not announce readiness (exit {child.poll()}): {log.read()}")
        return event

    def _hot_flags(self, *args):
        return ("--hot-update-enabled", "--update-root", str(self.updates), "--control-port", "0", *args)

    def _start_hot(self):
        event = self._start(*self._hot_flags("--initial-snapshot", str(self.snapshot_a)))
        control = json.loads(self.control_file.read_text(encoding="utf-8"))
        return event, control

    def _update(self, control, *, sha=None, validate_only=False):
        return _http(control["port"], "/update", token=control["token"], body={
            "snapshotPath": str(self.snapshot_b), "releaseId": "release-b",
            "expectedSha": sha if sha is not None else self.sha_b, "validateOnly": validate_only,
        })

    def test_launcher_requires_hot_update_flag_for_host_mode(self):
        event = self._start("--update-root", str(self.updates), "--initial-snapshot", str(self.snapshot_a),
                            "--control-port", "0")
        self.assertNotIn("controlPort", event)
        self.assertNotIn("hotUpdateEnabled", event)
        self.assertFalse(self.control_file.exists())
        self.assertEqual(_http(event["port"], "/api/health"), (200, {"ok": True, "service": "updated-backend"}))

    def test_launcher_starts_with_initial_snapshot_and_control_file(self):
        event, control = self._start_hot()
        self.assertIs(event["hotUpdateEnabled"], True)
        self.assertEqual(event["release"], "release-a")
        self.assertEqual(event["controlPort"], control["port"])
        self.assertEqual(len({event["port"], event["publicPort"], control["port"]}), 3)
        self.assertTrue(all(0 < port < 65536 for port in (event["port"], event["publicPort"], control["port"])))
        self.assertGreaterEqual(len(control["token"]), 32)
        self.assertNotIn(control["token"], json.dumps(event))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.control_file.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.control_file.parent.stat().st_mode), 0o700)
        self.assertEqual(_http(control["port"], "/status")[0], 401)
        code, status = _http(control["port"], "/status", token=control["token"])
        self.assertEqual(code, 200)
        self.assertEqual(status["current"]["sourceSha"], self.sha_a)
        self.assertEqual(status["current"]["snapshotRoot"], str(self.snapshot_a))
        self.assertIs(status["baselineDirty"], False)
        self.assertEqual(_http(event["port"], "/api/health"), (200, {"ok": True, "service": "zane-aigc-backend"}))

    def test_launcher_keeps_port_and_switches_generation(self):
        event, control = self._start_hot()
        port = event["port"]
        code, doc = _http(port, "/api/v1/openapi.json")
        self.assertEqual((code, doc["info"]["version"]), (200, "release-a"))
        code, status = self._update(control, validate_only=True)
        self.assertEqual(code, 200, status)
        self.assertEqual(status["current"]["sourceSha"], self.sha_a)
        self.assertIs(status["lastValidation"]["ok"], True)
        code, failure = self._update(control, sha=self.sha_a)
        self.assertEqual((code, failure["detail"]["code"]), (400, "HOT_UPDATE_SOURCE_SHA_MISMATCH"))
        _, status = _http(control["port"], "/status", token=control["token"])
        self.assertEqual(status["lastValidation"]["code"], "HOT_UPDATE_SOURCE_SHA_MISMATCH")
        code, status = self._update(control)
        self.assertEqual(code, 200, status)
        self.assertEqual(status["current"]["sourceSha"], self.sha_b)
        self.assertEqual(status["previous"]["sourceSha"], self.sha_a)
        self.assertEqual(_http(port, "/api/health"), (200, {"ok": True, "service": "updated-backend"}))
        code, doc = _http(port, "/api/v1/openapi.json")
        self.assertEqual((code, doc["info"]["version"]), (200, "release-b"))

    def test_public_listener_still_rejects_admin_routes_after_update(self):
        event, control = self._start_hot()
        public_port = event["publicPort"]
        self.assertEqual(_http(public_port, ADMIN_ROUTE)[0], 404)
        code, status = self._update(control)
        self.assertEqual(code, 200, status)
        self.assertEqual(_http(event["port"], ADMIN_ROUTE)[0], 401)
        self.assertEqual(_http(public_port, ADMIN_ROUTE)[0], 404)
        code, doc = _http(public_port, "/api/v1/openapi.json")
        self.assertEqual((code, doc["info"]["version"]), (200, "release-b"))
        self.assertNotIn(ADMIN_ROUTE, doc["paths"])

    def test_launcher_archives_head_and_never_archives_dirty_files(self):
        dirty = self.repo / "uncommitted.txt"
        dirty.write_text("not part of HEAD", encoding="utf-8")
        self.addCleanup(dirty.unlink)
        result = subprocess.run(self._command(*self._hot_flags()), cwd=self.repo, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"dirty worktree", result.stderr)
        self.assertFalse(self.control_file.exists())
        event = self._start(*self._hot_flags("--allow-dirty-baseline"))
        control = json.loads(self.control_file.read_text(encoding="utf-8"))
        self.assertEqual(control["port"], event["controlPort"])
        code, status = _http(control["port"], "/status", token=control["token"])
        self.assertEqual(code, 200)
        snapshot = Path(status["current"]["snapshotRoot"])
        self.assertTrue(snapshot.is_relative_to(self.updates))
        self.assertEqual(status["current"]["sourceSha"], self.sha_b)
        self.assertIs(status["baselineDirty"], True)
        self.assertFalse((snapshot / dirty.name).exists())

    def test_launcher_refuses_unmanaged_snapshots(self):
        result = subprocess.run(self._command("--hot-update-enabled", "--initial-snapshot", str(self.snapshot_a)),
                                cwd=self.repo, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"HOT_UPDATE_SNAPSHOT_OUTSIDE_ROOT", result.stderr)
        self.assertFalse(self.control_file.exists())

    def test_launcher_requires_deployed_main_for_main_provenance(self):
        self._git("update-ref", "refs/remotes/origin/main", self.sha_b)
        flags = self._hot_flags("--require-main-provenance", "--deploy-main-sha", self.sha_b)
        result = subprocess.run(self._command(*flags, "--initial-snapshot", str(self.snapshot_a)),
                                cwd=self.repo, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"HOT_UPDATE_PROVENANCE_REQUIRED", result.stderr)
        event = self._start(*flags)
        control = json.loads(self.control_file.read_text(encoding="utf-8"))
        code, status = _http(event["controlPort"], "/status", token=control["token"])
        self.assertEqual(code, 200)
        self.assertEqual(status["current"]["sourceSha"], self.sha_b)
        self.assertEqual(status["baselineProvenanceMode"], "main")
        code, response = self._update(control)
        self.assertEqual((code, response["detail"]["code"]), (400, "HOT_UPDATE_PROVENANCE_REQUIRED"))


class RetirementTests(_SnapshotFixture, unittest.IsolatedAsyncioTestCase):
    async def _host(self, **kwargs):
        host = RuntimeHost(
            settings=BackendSettings(source_root=self.repo, data_dir=self.root / "host-data"),
            db=None, run_store=MemoryRunStore(), scheduler=ResourceScheduler(), cancel_registry=CancelRegistry(),
            update_root=self.updates, **kwargs,
        )
        self.addAsyncCleanup(host.close)
        await host.start(self.snapshot_a, release_id="release-a")
        return host

    async def test_retirement_waits_for_both_counts_then_releases_bundle_and_snapshot_ref(self):
        host = await self._host(retain_seconds=0.2, max_retained_generations=1)
        old = host.current
        old.active_requests = old.active_workers = 1
        await host.hot_update(self.snapshot_b, release_id="release-b", expected_sha=self.sha_b)
        await asyncio.sleep(0.3)
        self.assertFalse(old.closed)
        old.active_requests = 0
        await asyncio.sleep(0.3)
        self.assertFalse(old.closed)
        with self.assertRaises(HotUpdateError) as blocked:
            await host.hot_update(self.snapshot_b, release_id="release-c", expected_sha=self.sha_b)
        self.assertEqual(blocked.exception.code, "HOT_UPDATE_DRAIN_BACKLOG")
        old.active_workers = 0
        await asyncio.sleep(0.05)
        self.assertFalse(old.closed)
        async with asyncio.timeout(3):
            while not old.closed:
                await asyncio.sleep(0.025)
        self.assertNotIn(str(self.snapshot_a), host.status()["snapshotRefs"])
        self.assertTrue(self.snapshot_a.exists())
        ref = weakref.ref(old)
        del old
        self.assertIsNone(ref(), "the host must not keep a strong reference to a closed bundle")
        with self.assertRaises(HotUpdateError) as expired:
            await host.rollback("gen_0")
        self.assertEqual(expired.exception.code, "HOT_UPDATE_GENERATION_UNAVAILABLE")
        result = await host.hot_update(self.snapshot_b, release_id="release-c", expected_sha=self.sha_b)
        self.assertEqual(result["current"]["releaseId"], "release-c")

    async def test_closed_host_reports_closed_before_unstarted(self):
        host = await self._host()
        await host.close()
        with self.assertRaisesRegex(RuntimeError, "runtime host is closed"):
            await host.hot_update(self.snapshot_b, release_id="release-b", expected_sha=self.sha_b)
        with self.assertRaisesRegex(RuntimeError, "runtime host is closed"):
            await host.rollback("gen_0")


if __name__ == "__main__":
    unittest.main()
