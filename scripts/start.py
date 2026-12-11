"""Unified source-only shell launcher for the Python ASGI backend and isolated Bun frontend (M0/M5)."""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
from contextlib import ExitStack, contextmanager
import http.client
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import tempfile
import threading

HERE = Path(__file__).resolve().parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

_BLOCKED_FRONTEND_PREFIXES = ("PG", "ZANE_QWEN_", "ZANE_SOURCE_SMOKE_", "ZANE_ADMIN_", "ZANE_DATABASE_")
_BLOCKED_FRONTEND_KEYS = frozenset({"PYTHONPATH", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"})


class LauncherUnavailable(Exception):
    """Raised when opt-in configuration, runtime binaries, or directories fail preflight checks."""


def frontend_env(root: Path, release_id: str, scratch: str, environ: dict[str, str]) -> dict[str, str]:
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
        raise LauncherUnavailable("Windows runtime directory unavailable")
    base = {k: environ[k] for k in keep if k in environ}
    return {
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


def assert_clean_frontend_env(env: dict[str, str]) -> None:
    """Verify no database, backend credential, or proxy environment leaks to Bun."""
    for key in env:
        upper = key.upper()
        if any(upper.startswith(p) for p in _BLOCKED_FRONTEND_PREFIXES) or upper in _BLOCKED_FRONTEND_KEYS:
            raise LauncherUnavailable(f"Blocked credential/proxy key in frontend env: {key}")


def _wait_frontend_ready(child: subprocess.Popen[bytes], release_id: str) -> int:
    lines: queue.Queue[bytes] = queue.Queue(1)
    threading.Thread(target=lambda: lines.put(child.stdout.readline(2048) if child.stdout else b""), daemon=True).start()
    try:
        raw = lines.get(timeout=18)
    except queue.Empty as exc:
        raise LauncherUnavailable("frontend readiness timed out") from exc
    if not raw:
        raise LauncherUnavailable("frontend exited before readiness")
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
        raise LauncherUnavailable("invalid frontend readiness receipt") from exc


@contextmanager
def managed_bun_frontend(root: Path, release_id: str, bun_exe: str | None = None):
    """Launch frontend/source.mjs in an isolated temp cwd and tear it down deterministically."""
    exe = bun_exe or shutil.which("bun")
    if not exe or not Path(exe).is_file():
        raise LauncherUnavailable("set ZANE_SOURCE_BUN to the pinned Bun executable")
    if Path(tempfile.gettempdir()).resolve().is_relative_to(root.resolve()):
        raise LauncherUnavailable("temporary files must reside outside source root")
    with tempfile.TemporaryDirectory(prefix="zane-v2-fe-") as scratch:
        env = frontend_env(root, release_id, scratch, os.environ)
        assert_clean_frontend_env(env)
        child = subprocess.Popen(
            [exe, "run", "--no-env-file", "--no-install", str(root / "frontend" / "source.mjs")],
            cwd=scratch,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        try:
            port = _wait_frontend_ready(child, release_id)
            yield child, port
        finally:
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


def build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Start unified Zane backend v2 directly from source.")
    parser.add_argument(
        "--backend-v2-preview",
        action="store_true",
        help="explicitly opt in to starting the backend listener directly from source",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--database-dsn", default=os.environ.get("ZANE_DATABASE_DSN", ""))
    parser.add_argument("--release-id", default=os.environ.get("ZANE_RELEASE_ID", "dev-source"))
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--with-frontend", action="store_true", help="also start isolated Bun frontend/source.mjs")
    parser.add_argument("--control-stdin", action="store_true", help="stop on stdin EOF or 'stop' line")
    return parser


def _build_services(settings, db):
    from backend.domains.assets.repo import MemoryAssetRepo, PostgresAssetRepo
    from backend.domains.assets.service import AssetService
    from backend.domains.auth.repo import MemoryAuthRepo, PostgresAuthRepo
    from backend.domains.auth.service import AuthService
    from backend.domains.credits.repo import MemoryCreditRepo, PostgresCreditRepo
    from backend.domains.credits.service import CreditService
    from backend.domains.packages.repo import MemoryPackageRepo, PostgresPackageRepo
    from backend.domains.packages.service import CodePackageService
    from backend.domains.runs.service import RunService
    from backend.domains.scenes.repo import MemorySceneRepo, PostgresSceneRepo
    from backend.domains.scenes.service import SceneService
    from backend.domains.settings.repo import MemorySettingsRepo, PostgresSettingsRepo
    from backend.domains.settings.service import QwenTtsSettingsService
    from backend.engine.executor import WorkflowExecutor
    from backend.engine.providers.core import build_default_provider_registry
    from backend.engine.queue import MemoryRunStore, PostgresRunStore
    from backend.engine.scheduler import ResourceScheduler
    from backend.js_worker.client import BunJsWorkerClient

    if db is not None:
        auth_repo = PostgresAuthRepo(db)
        credit_repo = PostgresCreditRepo(db)
        settings_repo = PostgresSettingsRepo(db)
        scene_repo = PostgresSceneRepo(db)
        asset_repo = PostgresAssetRepo(db)
        run_store = PostgresRunStore(db)
        pkg_repo = PostgresPackageRepo(db)
    else:
        auth_repo = MemoryAuthRepo()
        credit_repo = MemoryCreditRepo()
        settings_repo = MemorySettingsRepo()
        scene_repo = MemorySceneRepo()
        asset_repo = MemoryAssetRepo()
        run_store = MemoryRunStore(credit_repo=credit_repo)
        pkg_repo = MemoryPackageRepo(credit_repo=credit_repo)

    auth_svc = AuthService(auth_repo)
    credit_svc = CreditService(credit_repo)
    auth_svc.bind_credits(credit_svc)
    credit_svc.bind_identity(auth_svc)
    settings_svc = QwenTtsSettingsService(settings_repo)
    scene_svc = SceneService(scene_repo, settings_repo=settings_repo)
    asset_svc = AssetService(asset_repo, blob_root=settings.data_dir / "assets")
    js_worker = BunJsWorkerClient(bun_executable=settings.bun_executable)
    providers = build_default_provider_registry(js_worker=js_worker)
    executor = WorkflowExecutor(run_store, providers, ResourceScheduler())
    run_svc = RunService(run_store, executor=executor)
    pkg_svc = CodePackageService(pkg_repo, packages_root=HERE / "scene-packages", js_worker=js_worker)
    return {
        "auth_service": auth_svc,
        "credit_service": credit_svc,
        "settings_service": settings_svc,
        "scene_service": scene_svc,
        "asset_service": asset_svc,
        "run_service": run_svc,
        "run_executor": executor,
        "package_service": pkg_svc,
    }


def main(argv: list[str] | None = None) -> int:
    args = build_cli_parser().parse_args(argv)
    if not args.backend_v2_preview:
        print("backend-v2: pass --backend-v2-preview to opt in; no listener started", file=sys.stderr)
        return 2

    from backend.app import create_app
    from backend.core.config import BackendSettings
    from backend.core.db import Database
    import uvicorn

    dsn = args.database_dsn.strip() or None

    with ExitStack() as stack:
        data_dir = Path(args.data_dir) if args.data_dir else Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="zane-v2-data-")))
        try:
            settings = BackendSettings(
                host=args.host,
                port=args.port,
                database_dsn=dsn,
                source_root=HERE,
                data_dir=data_dir,
                release_id=args.release_id,
                bun_executable=os.environ.get("ZANE_SOURCE_BUN"),
                is_production=False,
            )
        except ValueError as exc:
            print(f"backend-v2: invalid configuration: {exc}", file=sys.stderr)
            return 2

        db = Database(dsn) if dsn else None

        def _serve(frontend_port: int | None) -> int:
            proxy = make_static_proxy(frontend_port) if frontend_port is not None else None
            services = _build_services(settings, db)
            app = create_app(
                settings,
                db=db,
                frontend_ready=frontend_port is not None,
                static_proxy=proxy,
                **services,
            )
            config = uvicorn.Config(app, host=settings.host, port=settings.port, lifespan="on", log_level="warning", timeout_graceful_shutdown=2)
            server = uvicorn.Server(config)

            def _request_stop(*_unused) -> None:
                server.should_exit = True

            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, _request_stop)

            if args.control_stdin:
                def _watch_stdin() -> None:
                    for line in sys.stdin:
                        if line.strip() == "stop":
                            break
                    server.should_exit = True

                threading.Thread(target=_watch_stdin, daemon=True).start()

            thread = threading.Thread(target=server.run, daemon=True)
            thread.start()
            while not server.started and thread.is_alive():
                thread.join(timeout=0.05)
            if not server.started or not server.servers:
                return 1
            sockets = server.servers[0].sockets
            bound_port = sockets[0].getsockname()[1] if sockets else settings.port
            print(
                json.dumps(
                    {
                        "event": "backend-v2-listening",
                        "host": settings.host,
                        "port": bound_port,
                        "release": settings.release_id,
                        "dbVerified": bool(db is not None and db.is_open),
                        "frontendReady": frontend_port is not None,
                    },
                    separators=(",", ":"),
                ),
                flush=True,
            )
            thread.join()
            return 0

        try:
            if args.with_frontend:
                with managed_bun_frontend(HERE, settings.release_id, settings.bun_executable) as (_child, fe_port):
                    return _serve(fe_port)
            return _serve(None)
        except LauncherUnavailable as exc:
            print(f"backend-v2: {exc}", file=sys.stderr)
            return 2


if __name__ == "__main__":
    raise SystemExit(main())
