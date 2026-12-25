"""Managed isolated Bun frontend processes for hot-updatable generations."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import tempfile
import threading
from typing import Any

from backend.hotupdate.snapshot import HotUpdateError, load_manifest

_BLOCKED_FRONTEND_PREFIXES = ("PG", "ZANE_QWEN_", "ZANE_SOURCE_SMOKE_", "ZANE_ADMIN_", "ZANE_DATABASE_")
_BLOCKED_FRONTEND_KEYS = frozenset({"PYTHONPATH", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"})
_FRONTEND_EXACT_PATHS = frozenset({"index.html", "frontend/source.mjs", "package.json"})
_FRONTEND_PREFIX_PATHS = ("src/", "public/")


class FrontendUnavailable(Exception):
    """Raised when the isolated Bun frontend cannot be started or verified."""


def is_frontend_path(relative: str) -> bool:
    """Return True if a repository-relative POSIX path affects the browser bundle."""
    normalized = relative.replace("\\", "/").lstrip("./")
    return normalized in _FRONTEND_EXACT_PATHS or normalized.startswith(_FRONTEND_PREFIX_PATHS)


def _frontend_file_hashes(snapshot_root: Path) -> dict[str, str]:
    try:
        manifest = load_manifest(snapshot_root)
    except HotUpdateError:
        hashes: dict[str, str] = {}
        root = snapshot_root.resolve()
        for rel in _FRONTEND_EXACT_PATHS:
            path = root / rel
            if path.is_file() and not path.is_symlink():
                hashes[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        for prefix in _FRONTEND_PREFIX_PATHS:
            directory = root / prefix.rstrip("/")
            if not directory.is_dir() or directory.is_symlink():
                continue
            for path in sorted(directory.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    rel = path.relative_to(root).as_posix()
                    hashes[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        return hashes
    return {
        rel: digest
        for rel, digest in manifest.files.items()
        if is_frontend_path(rel)
    }


def frontend_snapshot_changed(current_snapshot: Path, candidate_snapshot: Path) -> bool:
    """Return True when frontend-affecting files differ between two snapshots."""
    return _frontend_file_hashes(current_snapshot) != _frontend_file_hashes(candidate_snapshot)


def frontend_env(
    root: Path,
    release_id: str,
    scratch: str,
    environ: dict[str, str],
    *,
    deps_root: Path | None = None,
) -> dict[str, str]:
    """Build a minimal isolated environment for Bun frontend compilation with zero backend secrets."""
    keep = (
        "SYSTEMROOT",
        "SystemRoot",
        "WINDIR",
        "SystemDrive",
        "PATHEXT",
        "COMSPEC",
        "ComSpec",
        "PROCESSOR_ARCHITECTURE",
        "NUMBER_OF_PROCESSORS",
    )
    system_dir = environ.get("SystemRoot") or environ.get("WINDIR")
    if os.name == "nt" and not system_dir:
        raise FrontendUnavailable("Windows runtime directory unavailable")
    base = {k: environ[k] for k in keep if k in environ}
    env = {
        **base,
        "PATH": str(Path(system_dir) / "System32") if os.name == "nt" else os.defpath,
        "TEMP": scratch,
        "TMP": scratch,
        "TMPDIR": scratch,
        "BUN_RUNTIME_TRANSPILER_CACHE_PATH": "0",
        "NODE_ENV": "production",
        "DO_NOT_TRACK": "1",
        "NO_COLOR": "1",
        "ZANE_SOURCE_ROOT": str(root),
        "ZANE_RELEASE_ID": release_id,
    }
    if deps_root is not None:
        env["ZANE_DEPS_ROOT"] = str(deps_root)
    return env


def assert_clean_frontend_env(env: dict[str, str]) -> None:
    """Verify no database, backend credential, or proxy environment leaks to Bun."""
    for key in env:
        upper = key.upper()
        if any(upper.startswith(p) for p in _BLOCKED_FRONTEND_PREFIXES) or upper in _BLOCKED_FRONTEND_KEYS:
            raise FrontendUnavailable(f"Blocked credential/proxy key in frontend env: {key}")


def _wait_frontend_ready(child: subprocess.Popen[bytes], release_id: str) -> int:
    lines: queue.Queue[bytes] = queue.Queue(1)
    threading.Thread(
        target=lambda: lines.put(child.stdout.readline(2048) if child.stdout else b""),
        daemon=True,
    ).start()
    try:
        raw = lines.get(timeout=18)
    except queue.Empty as exc:
        raise FrontendUnavailable("frontend readiness timed out") from exc
    if not raw:
        raise FrontendUnavailable("frontend exited before readiness")
    try:
        hello = json.loads(raw)
        port = hello["port"]
        if not (
            hello.get("event") == "ready"
            and hello.get("component") == "frontend"
            and hello.get("release") == release_id
            and type(port) is int
            and 0 < port < 65536
        ):
            raise ValueError
        return port
    except (ValueError, KeyError, TypeError) as exc:
        raise FrontendUnavailable("invalid frontend readiness receipt") from exc


def _stop_child(child: subprocess.Popen[bytes]) -> None:
    try:
        if child.stdin:
            child.stdin.write(b"stop\n")
            child.stdin.flush()
            child.stdin.close()
    except OSError:
        pass
    try:
        child.wait(timeout=3)
    except subprocess.TimeoutExpired:
        child.terminate()
        try:
            child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=2)
    finally:
        if child.stdout:
            try:
                child.stdout.close()
            except OSError:
                pass


def make_static_proxy(frontend_port: int):
    """Create an async static proxy bound to localhost:frontend_port without forwarding credentials."""
    from backend.app import ProxiedAsset

    def _fetch(method: str, path: str) -> ProxiedAsset | None:
        conn = http.client.HTTPConnection("127.0.0.1", frontend_port, timeout=6)
        try:
            conn.request(method, path)
            resp = conn.getresponse()
            body = resp.read()
            headers = {k.lower(): v for k, v in resp.getheaders()}
            return ProxiedAsset(status_code=resp.status, body=body, headers=headers)
        finally:
            conn.close()

    async def proxy(method: str, path: str) -> ProxiedAsset | None:
        import anyio

        return await anyio.to_thread.run_sync(_fetch, method, path)

    return proxy


class ManagedFrontend:
    """Reference-counted isolated Bun frontend process shared by generations with identical UI."""

    def __init__(
        self,
        *,
        release_id: str,
        port: int,
        proxy: Callable[..., Any],
        child: subprocess.Popen[bytes],
        close_callback: Callable[[], None],
    ) -> None:
        self.release_id = release_id
        self.port = port
        self.proxy = proxy
        self._child = child
        self._close_callback = close_callback
        self._lock = threading.Lock()
        self._refs = 1
        self._closed = False

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    @property
    def ref_count(self) -> int:
        with self._lock:
            return self._refs

    def retain(self) -> ManagedFrontend:
        with self._lock:
            if self._closed:
                raise RuntimeError(f"managed frontend already closed: {self.release_id}")
            self._refs += 1
        return self

    def release(self) -> None:
        should_close = False
        with self._lock:
            if self._closed:
                return
            self._refs -= 1
            if self._refs <= 0:
                self._closed = True
                should_close = True
        if should_close:
            self._close_callback()


def start_managed_frontend(
    snapshot_root: Path,
    release_id: str,
    *,
    deps_root: Path,
    bun_exe: str | None = None,
) -> ManagedFrontend:
    """Spawn ``frontend/source.mjs`` from ``snapshot_root`` using ``deps_root`` dependencies."""
    exe = bun_exe or shutil.which("bun")
    if not exe or not Path(exe).is_file():
        raise FrontendUnavailable("set ZANE_SOURCE_BUN to the pinned Bun executable")
    resolved_root = snapshot_root.resolve()
    resolved_deps = deps_root.resolve()
    if Path(tempfile.gettempdir()).resolve().is_relative_to(resolved_root):
        raise FrontendUnavailable("temporary files must reside outside source root")
    scratch_dir = tempfile.TemporaryDirectory(prefix="zane-v2-fe-")
    scratch = scratch_dir.name
    child: subprocess.Popen[bytes] | None = None
    try:
        env = frontend_env(resolved_root, release_id, scratch, dict(os.environ), deps_root=resolved_deps)
        assert_clean_frontend_env(env)
        child = subprocess.Popen(
            [exe, "run", "--no-env-file", "--no-install", str(resolved_root / "frontend" / "source.mjs")],
            cwd=scratch,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        port = _wait_frontend_ready(child, release_id)
    except BaseException:
        if child is not None:
            _stop_child(child)
        scratch_dir.cleanup()
        raise

    def _close() -> None:
        try:
            assert child is not None
            _stop_child(child)
        finally:
            scratch_dir.cleanup()

    return ManagedFrontend(
        release_id=release_id,
        port=port,
        proxy=make_static_proxy(port),
        child=child,
        close_callback=_close,
    )


@contextmanager
def managed_bun_frontend(
    root: Path,
    release_id: str,
    bun_exe: str | None = None,
    *,
    deps_root: Path | None = None,
):
    """Launch ``frontend/source.mjs`` in an isolated temp cwd and tear it down deterministically."""
    handle = start_managed_frontend(
        root,
        release_id,
        deps_root=deps_root if deps_root is not None else root,
        bun_exe=bun_exe,
    )
    try:
        yield handle._child, handle.port
    finally:
        handle.release()
