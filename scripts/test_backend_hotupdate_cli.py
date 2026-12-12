"""Operator CLI tests for backend hot updates: prepare, validate, apply, status, rollback, gc.

A real loopback HTTP server stands in for the control plane so the tests exercise the
actual ``httpx`` client, Bearer header, request bodies and the /status polling loop.
"""
from __future__ import annotations

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import http.server
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
for _entry in (str(ROOT), str(SCRIPTS)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import hot_update  # noqa: E402  (subject under test)

MANIFEST_NAME = "manifest.json"


# --------------------------------------------------------------------------- git helpers
def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return result.stdout.strip()


def _make_repo(base: Path) -> tuple[Path, str]:
    repo = base / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "test")
    (repo / "backend").mkdir()
    (repo / "backend" / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "backend/app.py")
    _git(repo, "commit", "-qm", "initial")
    return repo, _git(repo, "rev-parse", "HEAD")


def _commit_change(repo: Path, text: str) -> str:
    (repo / "backend" / "app.py").write_text(text, encoding="utf-8")
    _git(repo, "add", "backend/app.py")
    _git(repo, "commit", "-qm", f"change {text!r}")
    return _git(repo, "rev-parse", "HEAD")


def _write_manifest(
    root: Path, *, source_sha: str, release_id: str, provenance_mode: str = "dev",
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / MANIFEST_NAME).write_text(
        json.dumps(
            {
                "sourceSha": source_sha,
                "releaseId": release_id,
                "provenanceMode": provenance_mode,
                "files": {},
            }
        ),
        encoding="utf-8",
    )


# --------------------------------------------------------------------------- fake control server
class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:  # keep test output clean
        return

    def _read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        return json.loads(raw) if raw else None

    def _send_json(self, code: int, payload) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_raw(self, code: int, data: bytes, content_type: str = "text/plain") -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self) -> bool:
        if self.headers.get("Authorization") != f"Bearer {self.server.token}":
            self._send_json(401, {"detail": "HOT_UPDATE_UNAUTHORIZED"})
            return False
        return True

    def do_GET(self) -> None:
        self.server.record("GET", self.path, self.headers, None)
        if not self._authorized():
            return
        if self.path.split("?")[0] != "/status":
            self._send_json(404, {"detail": "not found"})
            return
        if getattr(self.server, "status_raw", None) is not None:
            self._send_raw(200, self.server.status_raw)
            return
        code, payload = self.server.status_fn()
        self._send_json(code, payload)

    def do_POST(self) -> None:
        body = self._read_body()
        self.server.record("POST", self.path, self.headers, body)
        if not self._authorized():
            return
        path = self.path.split("?")[0]
        if path == "/update":
            code, payload = self.server.update_fn(body)
        elif path == "/rollback":
            code, payload = self.server.rollback_fn(body)
        else:
            code, payload = 404, {"detail": "not found"}
        self._send_json(code, payload)


class FakeControlServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, token, *, status_fn, update_fn=None, rollback_fn=None, status_raw=None):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.token = token
        self.records: list[dict] = []
        self.status_fn = status_fn
        self.update_fn = update_fn or (lambda _b: (200, {"ok": True}))
        self.rollback_fn = rollback_fn or (lambda _b: (200, {"ok": True}))
        self.status_raw = status_raw

    @property
    def port(self) -> int:
        return self.server_address[1]

    def record(self, method, path, headers, body) -> None:
        self.records.append(
            {
                "method": method,
                "path": path,
                "authorization": headers.get("Authorization"),
                "body": body,
            }
        )


@contextmanager
def _serve(token, **kw):
    server = FakeControlServer(token, **kw)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _write_control(data_dir: Path, *, port: int, token: str) -> Path:
    runtime = data_dir / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    path = runtime / "control.json"
    path.write_text(json.dumps({"port": port, "token": token}), encoding="utf-8")
    return path


def _run_main(argv) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = hot_update.main(argv)
    return code, out.getvalue(), err.getvalue()


class HotUpdateCliTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    # -- prepare ---------------------------------------------------------------
    def test_prepare_creates_snapshot_and_manifest(self) -> None:
        repo, sha = _make_repo(self.root)
        update_root = self.root / "updates"
        dest = update_root / "release-1"

        code, out, err = _run_main(
            [
                "prepare",
                "--commit", sha,
                "--dest", str(dest),
                "--release-id", "rel-1",
                "--repo-root", str(repo),
                "--update-root", str(update_root),
            ]
        )

        self.assertEqual(code, 0, err)
        manifest_path = dest / MANIFEST_NAME
        self.assertTrue(manifest_path.is_file())
        self.assertIn(str(manifest_path), out)
        from backend.hotupdate.snapshot import load_manifest

        manifest = load_manifest(dest)
        self.assertEqual(manifest.source_sha, sha)
        self.assertEqual(manifest.release_id, "rel-1")
        self.assertEqual(manifest.provenance_mode, "dev")

    # -- apply / polling -------------------------------------------------------
    def test_apply_posts_snapshot_and_polls_status(self) -> None:
        sha = "a" * 40
        snapshot = self.root / "snap-1"
        _write_manifest(snapshot, source_sha=sha, release_id="rel-1")
        data_dir = self.root / "data"
        token = "apply-token-123"
        poll_state = {"n": 0}

        def status_fn():
            poll_state["n"] += 1
            if poll_state["n"] < 2:  # first poll: still the previous generation
                return 200, {
                    "current": {"generationId": "gen_0", "releaseId": "old", "sourceSha": "b" * 40},
                    "lastValidation": None,
                    "snapshotRefs": {},
                }
            return 200, {
                "current": {"generationId": "gen_1", "releaseId": "rel-1", "sourceSha": sha},
                "lastValidation": {"ok": True, "releaseId": "rel-1", "expectedSha": sha},
                "snapshotRefs": {},
            }

        update_calls = []

        def update_fn(body):
            update_calls.append(body)
            return 200, {
                "current": {"generationId": "gen_0", "releaseId": "old", "sourceSha": "b" * 40},
                "lastValidation": None,
                "snapshotRefs": {},
            }

        with _serve(token, status_fn=status_fn, update_fn=update_fn) as server:
            _write_control(data_dir, port=server.port, token=token)
            with mock.patch.object(hot_update, "POLL_INTERVAL_SECONDS", 0.0), mock.patch.object(
                hot_update, "POLL_TIMEOUT_SECONDS", 5.0
            ):
                code, out, err = _run_main(
                    [
                        "apply",
                        "--snapshot", str(snapshot),
                        "--data-dir", str(data_dir),
                    ]
                )

            self.assertEqual(code, 0, err)
            self.assertNotIn(token, out)
            self.assertNotIn(token, err)
            # exactly one POST /update with the required body shape
            posts = [r for r in server.records if r["method"] == "POST" and r["path"] == "/update"]
            self.assertEqual(len(posts), 1)
            self.assertEqual(
                posts[0]["body"],
                {"snapshotPath": str(snapshot.resolve()), "releaseId": "rel-1", "expectedSha": sha},
            )
            self.assertEqual(posts[0]["authorization"], f"Bearer {token}")
            # polled /status at least twice before observing the new generation
            status_gets = [r for r in server.records if r["method"] == "GET" and r["path"] == "/status"]
            self.assertGreaterEqual(len(status_gets), 2)
            self.assertGreaterEqual(poll_state["n"], 2)

    # -- status / token --------------------------------------------------------
    def test_status_reads_control_file_token(self) -> None:
        data_dir = self.root / "data"
        token = "status-token-xyz"
        payload = {
            "current": {"generationId": "gen_0", "releaseId": "rel-0", "sourceSha": "c" * 40},
            "lastValidation": None,
            "snapshotRefs": {"/tmp/snap": 1},
        }
        with _serve(token, status_fn=lambda: (200, payload)) as server:
            _write_control(data_dir, port=server.port, token=token)
            # Exercise the ZANE_DATA_DIR environment path (not --data-dir).
            with mock.patch.dict(os.environ, {"ZANE_DATA_DIR": str(data_dir)}):
                code, out, err = _run_main(["status"])

            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out), payload)
            status_gets = [r for r in server.records if r["method"] == "GET" and r["path"] == "/status"]
            self.assertEqual(len(status_gets), 1)
            self.assertEqual(status_gets[0]["authorization"], f"Bearer {token}")

    def test_token_never_printed_and_wrong_token_fails(self) -> None:
        data_dir = self.root / "data"
        token = "super-secret-token-value"
        # A server that rejects anything not carrying the exact Bearer token.
        def status_fn():
            return 200, {"current": {}, "lastValidation": None, "snapshotRefs": {}}

        with _serve(token, status_fn=status_fn) as server:
            _write_control(data_dir, port=server.port, token="different-token")
            code, out, err = _run_main(["status", "--data-dir", str(data_dir)])
            self.assertNotEqual(code, 0)
            self.assertNotIn(token, out)
            self.assertNotIn(token, err)
            self.assertNotIn("different-token", out)
            self.assertNotIn("different-token", err)
            # The rejected request still reached the server with the (wrong) Bearer token.
            self.assertEqual(server.records[0]["authorization"], "Bearer different-token")

        # And against the real token, the correct header is sent and never leaked.
        with _serve(token, status_fn=status_fn) as server:
            _write_control(data_dir, port=server.port, token=token)
            code, out, err = _run_main(["status", "--data-dir", str(data_dir)])
            self.assertEqual(code, 0, err)
            self.assertNotIn(token, out)
            self.assertNotIn(token, err)
            self.assertEqual(server.records[0]["authorization"], f"Bearer {token}")

    # -- gc --------------------------------------------------------------------
    def test_gc_refuses_referenced_snapshot(self) -> None:
        update_root = self.root / "updates"
        referenced = update_root / "snap-a"
        garbage = update_root / "snap-b"
        _write_manifest(referenced, source_sha="a" * 40, release_id="rel-a")
        _write_manifest(garbage, source_sha="b" * 40, release_id="rel-b")
        data_dir = self.root / "data"
        token = "gc-token"

        def status_fn():
            return 200, {
                "current": {"generationId": "gen_1", "releaseId": "rel-a", "sourceSha": "a" * 40},
                "lastValidation": None,
                "snapshotRefs": {str(referenced.resolve()): 1},
            }

        with _serve(token, status_fn=status_fn) as server:
            _write_control(data_dir, port=server.port, token=token)
            code, out, err = _run_main(
                ["gc", "--update-root", str(update_root), "--data-dir", str(data_dir)]
            )

        self.assertEqual(code, 0, err)
        self.assertTrue(referenced.is_dir(), "referenced snapshot must be refused")
        self.assertFalse(garbage.exists(), "unreferenced snapshot must be deleted")
        summary = json.loads(out)
        self.assertIn(str(referenced.resolve()), [str(Path(p)) for p in summary["kept"]])
        self.assertIn(str(garbage.resolve()), [str(Path(p)) for p in summary["deleted"]])

    def test_gc_never_deletes_outside_update_root(self) -> None:
        update_root = self.root / "updates"
        update_root.mkdir(parents=True)
        inside = update_root / "snap-inside"
        _write_manifest(inside, source_sha="a" * 40, release_id="rel-inside")
        outside = self.root / "outside-snap"
        _write_manifest(outside, source_sha="d" * 40, release_id="rel-outside")
        loose_file = update_root / "keep.txt"
        loose_file.write_text("not a snapshot", encoding="utf-8")

        junction_created = False
        junction = update_root / "snap-junction"
        try:
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            junction_created = proc.returncode == 0 and junction.exists()
        except OSError:
            junction_created = False
        if junction_created:
            self.addCleanup(lambda: subprocess.run(
                ["cmd", "/c", "rmdir", str(junction)], stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ))

        data_dir = self.root / "data"
        token = "gc-boundary-token"

        def status_fn():
            return 200, {"current": {}, "lastValidation": None, "snapshotRefs": {}}

        with _serve(token, status_fn=status_fn) as server:
            _write_control(data_dir, port=server.port, token=token)
            code, _out, err = _run_main(
                ["gc", "--update-root", str(update_root), "--data-dir", str(data_dir)]
            )

        self.assertEqual(code, 0, err)
        self.assertFalse(inside.exists(), "unreferenced snapshot inside root is deleted")
        self.assertTrue(outside.is_dir(), "snapshot outside update_root must never be deleted")
        self.assertTrue((outside / MANIFEST_NAME).is_file())
        self.assertTrue(loose_file.is_file(), "non-snapshot files inside root are left alone")
        if junction_created:
            self.assertTrue(outside.is_dir(), "a junction target outside root must survive")

    # -- provenance ------------------------------------------------------------
    def test_production_provenance_requires_main_commit(self) -> None:
        repo, first = _make_repo(self.root)
        second = _commit_change(repo, "x = 2\n")
        update_root = self.root / "updates"

        # A commit that is NOT an ancestor-or-equal of deployed main is rejected.
        code, out, err = _run_main(
            [
                "prepare",
                "--commit", second,
                "--dest", str(update_root / "rejected"),
                "--release-id", "rel-rejected",
                "--repo-root", str(repo),
                "--update-root", str(update_root),
                "--provenance", "main",
                "--deploy-main-sha", first,
            ]
        )
        self.assertNotEqual(code, 0)
        self.assertIn("HOT_UPDATE_PROVENANCE_REQUIRED", err)
        self.assertNotIn("super-secret", out + err)
        self.assertFalse((update_root / "rejected").exists(), "rejected snapshot must not be created")

        # A commit that equals deployed main is accepted.
        code, out, err = _run_main(
            [
                "prepare",
                "--commit", first,
                "--dest", str(update_root / "equal"),
                "--release-id", "rel-equal",
                "--repo-root", str(repo),
                "--update-root", str(update_root),
                "--provenance", "main",
                "--deploy-main-sha", first,
            ]
        )
        self.assertEqual(code, 0, err)
        from backend.hotupdate.snapshot import load_manifest

        self.assertEqual(load_manifest(update_root / "equal").provenance_mode, "main")

        # origin/main (when present) is used without --deploy-main-sha, no network fetch.
        _git(repo, "update-ref", "refs/remotes/origin/main", second)
        code, out, err = _run_main(
            [
                "prepare",
                "--commit", first,  # ancestor of origin/main (second)
                "--dest", str(update_root / "origin-ok"),
                "--release-id", "rel-origin",
                "--repo-root", str(repo),
                "--update-root", str(update_root),
                "--provenance", "main",
            ]
        )
        self.assertEqual(code, 0, err)
        self.assertTrue((update_root / "origin-ok" / MANIFEST_NAME).is_file())


    # -- clean errors on transport / parse / gc failures -----------------------
    def _free_port(self) -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    def test_unreachable_control_plane_is_clean_error(self) -> None:
        data_dir = self.root / "data"
        token = "unreachable-token"
        _write_control(data_dir, port=self._free_port(), token=token)  # nothing listening
        update_root = self.root / "updates"
        update_root.mkdir(parents=True, exist_ok=True)
        for argv in (
            ["status", "--data-dir", str(data_dir)],
            ["gc", "--update-root", str(update_root), "--data-dir", str(data_dir)],
        ):
            with self.subTest(argv=argv):
                code, out, err = _run_main(argv)
                self.assertEqual(code, 1)
                self.assertIn("HOT_UPDATE_CONTROL_UNREACHABLE", err)
                self.assertNotIn("Traceback", out + err)
                self.assertNotIn(token, out + err)

    def test_non_json_response_is_clean_error(self) -> None:
        data_dir = self.root / "data"
        token = "nonjson-token"
        with _serve(token, status_fn=lambda: (200, {}), status_raw=b"<html>not json</html>") as server:
            _write_control(data_dir, port=server.port, token=token)
            code, out, err = _run_main(["status", "--data-dir", str(data_dir)])
        self.assertEqual(code, 1)
        self.assertIn("HOT_UPDATE_RESPONSE_INVALID", err)
        self.assertNotIn("Traceback", out + err)
        self.assertNotIn(token, out + err)

    def test_gc_delete_failure_is_clean_error(self) -> None:
        update_root = self.root / "updates"
        garbage = update_root / "snap-garbage"
        _write_manifest(garbage, source_sha="a" * 40, release_id="rel-garbage")
        data_dir = self.root / "data"
        token = "gc-fail-token"

        def status_fn():
            return 200, {"current": {}, "lastValidation": None, "snapshotRefs": {}}

        with _serve(token, status_fn=status_fn) as server:
            _write_control(data_dir, port=server.port, token=token)
            with mock.patch.object(
                hot_update.shutil, "rmtree", side_effect=OSError("locked by another process")
            ):
                code, out, err = _run_main(
                    ["gc", "--update-root", str(update_root), "--data-dir", str(data_dir)]
                )
        self.assertEqual(code, 1)
        self.assertIn("HOT_UPDATE_GC_FAILED", err)
        self.assertNotIn("Traceback", out + err)
        self.assertNotIn(token, out + err)

    def test_validate_sends_validate_only_payload(self) -> None:
        sha = "e" * 40
        snapshot = self.root / "snap-validate"
        _write_manifest(snapshot, source_sha=sha, release_id="rel-v")
        data_dir = self.root / "data"
        token = "validate-token"
        update_calls = []

        def update_fn(body):
            update_calls.append(body)
            return 200, {"current": {}, "lastValidation": {"ok": True}, "snapshotRefs": {}}

        with _serve(token, status_fn=lambda: (200, {}), update_fn=update_fn) as server:
            _write_control(data_dir, port=server.port, token=token)
            code, out, err = _run_main(
                ["validate", "--snapshot", str(snapshot), "--data-dir", str(data_dir)]
            )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            update_calls,
            [{
                "snapshotPath": str(snapshot.resolve()),
                "releaseId": "rel-v",
                "expectedSha": sha,
                "validateOnly": True,
            }],
        )
        self.assertNotIn(token, out + err)

    def test_apply_failed_validation_is_clean_error(self) -> None:
        sha = "f" * 40
        snapshot = self.root / "snap-fail"
        _write_manifest(snapshot, source_sha=sha, release_id="rel-f")
        data_dir = self.root / "data"
        token = "apply-fail-token"

        def status_fn():
            return 200, {
                "current": {"generationId": "gen_0", "releaseId": "old", "sourceSha": "0" * 40},
                "lastValidation": {
                    "ok": False, "releaseId": "rel-f", "expectedSha": sha,
                    "code": "HOT_UPDATE_HEALTH_CHECK_FAILED", "stage": "health",
                },
                "snapshotRefs": {},
            }

        with _serve(token, status_fn=status_fn, update_fn=lambda _b: (200, {})) as server:
            _write_control(data_dir, port=server.port, token=token)
            code, out, err = _run_main(
                ["apply", "--snapshot", str(snapshot), "--data-dir", str(data_dir)]
            )
        self.assertEqual(code, 1)
        self.assertIn("HOT_UPDATE_HEALTH_CHECK_FAILED", err)
        self.assertNotIn("Traceback", out + err)
        self.assertNotIn(token, out + err)

    def test_apply_timeout_is_clean_error(self) -> None:
        sha = "1" * 40
        snapshot = self.root / "snap-timeout"
        _write_manifest(snapshot, source_sha=sha, release_id="rel-t")
        data_dir = self.root / "data"
        token = "apply-timeout-token"
        pending = {
            "current": {"generationId": "gen_0", "releaseId": "old", "sourceSha": "0" * 40},
            "lastValidation": None,
            "snapshotRefs": {},
        }
        with _serve(token, status_fn=lambda: (200, pending), update_fn=lambda _b: (200, {})) as server:
            _write_control(data_dir, port=server.port, token=token)
            with mock.patch.object(hot_update, "POLL_INTERVAL_SECONDS", 0.0), mock.patch.object(
                hot_update, "POLL_TIMEOUT_SECONDS", 0.05
            ):
                code, out, err = _run_main(
                    ["apply", "--snapshot", str(snapshot), "--data-dir", str(data_dir)]
                )
        self.assertEqual(code, 1)
        self.assertIn("timed out", err)
        self.assertNotIn("Traceback", out + err)
        self.assertNotIn(token, out + err)


if __name__ == "__main__":
    unittest.main()
