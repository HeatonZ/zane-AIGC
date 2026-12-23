"""Unified source-only shell launcher for the Python ASGI backend and isolated Bun frontend (M0/M5)."""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
from contextlib import AsyncExitStack, ExitStack, contextmanager, nullcontext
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
        # On Windows the Bun frontend is a console child. Without this flag the
        # shell launcher allocates a visible console window (Windows Terminal)
        # that stays on the user's desktop for the whole production lifetime.
        child = subprocess.Popen(
            [exe, "run", "--no-env-file", "--no-install", str(root / "frontend" / "source.mjs")],
            cwd=scratch,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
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
    parser.add_argument("--public-host", default="")
    parser.add_argument("--public-port", type=int, default=0)
    parser.add_argument("--allow-lan-ingress", action="store_true", help="allow non-loopback bind when explicitly enabled")
    parser.add_argument("--production", action="store_true", help="enable production error redaction mode")
    parser.add_argument("--secure-cookies", action="store_true", help="mark session cookies with Secure attribute")
    parser.add_argument("--auto-migrate", action="store_true", help="apply pending PostgreSQL SQL migrations on startup")
    parser.add_argument("--database-dsn", default=os.environ.get("ZANE_DATABASE_DSN", ""))
    parser.add_argument("--release-id", default=os.environ.get("ZANE_RELEASE_ID", "dev-source"))
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--packages-root", default=os.environ.get("ZANE_PACKAGES_ROOT", ""))
    parser.add_argument("--assets-root", default=os.environ.get("ZANE_ASSETS_ROOT", ""))
    parser.add_argument("--with-frontend", action="store_true", help="also start isolated Bun frontend/source.mjs")
    parser.add_argument("--control-stdin", action="store_true", help="stop on stdin EOF or 'stop' line")
    parser.add_argument("--hot-update-enabled", action="store_true", help="host backend generations behind stable listeners")
    parser.add_argument("--admission-pause-only", action="store_true",
                        help="explicitly enable the production pause/resume controller; never apply releases")
    parser.add_argument("--update-root", type=Path, help="directory containing managed update snapshots")
    parser.add_argument("--initial-snapshot", type=Path, help="reuse a prepared snapshot instead of archiving HEAD")
    parser.add_argument("--allow-test-snapshot", action="store_true",
                        help="explicitly opt in to an externally supplied no-database baseline snapshot")
    parser.add_argument("--allow-dirty-baseline", action="store_true", help="allow a dirty checkout; still archive only committed HEAD")
    parser.add_argument("--control-port", type=int, default=0, help="loopback hot-update control port")
    parser.add_argument("--require-main-provenance", action="store_true")
    parser.add_argument("--deploy-main-sha", help="pinned deployed main commit used for provenance checks")
    return parser


def _prepare_initial_snapshot(
    args: argparse.Namespace, release_id: str, *, database_configured: bool,
) -> tuple[Path, Path, str | None, bool]:
    from backend.hotupdate.snapshot import create_snapshot, require_update_root

    def git(*words: str) -> str:
        return subprocess.run(
            ["git", "-C", str(HERE), *words], check=True,
            capture_output=True, text=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        ).stdout.strip()

    root = require_update_root(args.update_root.expanduser() if args.update_root is not None else None)
    if root.is_relative_to(HERE):
        raise LauncherUnavailable("update root must reside outside source_root")
    if not 0 <= args.control_port <= 65535:
        raise LauncherUnavailable("control port must be between 0 and 65535")
    try:
        dirty = bool(git("status", "--porcelain", "--untracked-files=all"))
        if dirty and (not args.allow_dirty_baseline or args.require_main_provenance):
            raise LauncherUnavailable("dirty worktree; --allow-dirty-baseline is only for development")
        deploy_sha = None
        if args.require_main_provenance:
            if not args.deploy_main_sha:
                raise LauncherUnavailable("HOT_UPDATE_PROVENANCE_REQUIRED: pass --deploy-main-sha")
            try:
                deploy_sha = git("rev-parse", "--verify", "--end-of-options", f"{args.deploy_main_sha}^{{commit}}")
                git("merge-base", "--is-ancestor", deploy_sha, "refs/remotes/origin/main")
            except subprocess.CalledProcessError as exc:
                raise LauncherUnavailable("HOT_UPDATE_PROVENANCE_REQUIRED: deploy SHA must be on local origin/main") from exc
        if args.initial_snapshot is not None:
            initial = args.initial_snapshot.expanduser().resolve()
            if not database_configured and not args.allow_test_snapshot and deploy_sha is None:
                raise LauncherUnavailable(
                    "no-database initial snapshots require --allow-test-snapshot "
                    "or --require-main-provenance with a managed baseline"
                )
            return root, initial, deploy_sha, dirty
        commit = git("rev-parse", "--verify", "HEAD")
        if deploy_sha is not None:
            try:
                git("merge-base", "--is-ancestor", commit, deploy_sha)
            except subprocess.CalledProcessError as exc:
                raise LauncherUnavailable("HOT_UPDATE_PROVENANCE_REQUIRED: HEAD is not on deployed main") from exc
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise LauncherUnavailable("could not verify the git baseline") from exc

    import uuid

    snapshot = root / f"baseline-{uuid.uuid4().hex}"
    create_snapshot(HERE, commit, snapshot, release_id=release_id,
                    provenance_mode="main" if deploy_sha is not None else "dev", update_root=root)
    return root, snapshot, deploy_sha, dirty


def _restrict_windows_acl(target: Path, *, directory: bool) -> None:
    """Replace existing explicit and inherited access rules with one owner rule."""
    system_root = os.environ.get("SystemRoot")
    if not system_root:
        raise LauncherUnavailable("Windows runtime directory unavailable")
    powershell = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    item = "Directory" if directory else "File"
    inheritance = "ContainerInherit,ObjectInherit" if directory else "None"
    script = f"""
$ErrorActionPreference = 'Stop'
$sidType = [System.Security.Principal.SecurityIdentifier]
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$itemType = [System.IO.{item}]
$acl = New-Object System.Security.AccessControl.{item}Security
$acl.SetOwner($user)
$acl.SetAccessRuleProtection($true, $false)
$rule = [System.Security.AccessControl.FileSystemAccessRule]::new(
    $user, 'FullControl', '{inheritance}', 'None', 'Allow')
$acl.AddAccessRule($rule)
$itemType::SetAccessControl($env:ZANE_ACL_TARGET, $acl)

$actual = $itemType::GetAccessControl($env:ZANE_ACL_TARGET)
$rules = $actual.GetAccessRules($true, $true, $sidType)
if (-not $actual.AreAccessRulesProtected -or $actual.GetOwner($sidType) -ne $user -or
    $rules.Count -ne 1 -or $rules[0].IdentityReference -ne $user -or
    $rules[0].AccessControlType -ne 'Allow' -or $rules[0].FileSystemRights -ne 'FullControl' -or
    $rules[0].InheritanceFlags -ne $rule.InheritanceFlags -or
    $rules[0].PropagationFlags -ne $rule.PropagationFlags) {{
    throw 'Unexpected access rules'
}}
"""
    try:
        subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
            check=True, capture_output=True, timeout=10,
            env={"SystemRoot": system_root, "ZANE_ACL_TARGET": str(target)},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise LauncherUnavailable("could not enforce restrictive Windows permissions") from exc


def _publish_control_file(data_dir: Path, *, port: int, token: str) -> None:
    from backend.hotupdate.control import write_control_file

    runtime = data_dir.resolve() / "runtime"
    if runtime.is_symlink() or runtime.is_junction() or runtime.resolve().is_relative_to(HERE):
        raise LauncherUnavailable("control data must reside in a real directory outside source_root")
    try:
        # Python 3.13 honors mode 0700 when creating directories on Windows, too.
        runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name != "nt":
            runtime.chmod(0o700)
        else:
            _restrict_windows_acl(runtime, directory=True)
        # Restrict the file before publishing it and never truncate an existing
        # control.json (which may be a symlink or readable by other users).
        with tempfile.TemporaryDirectory(prefix=".control-", dir=runtime) as scratch:
            receipt = write_control_file(Path(scratch), port=port, token=token)
            if os.name != "nt":
                receipt.chmod(0o600)
            else:
                _restrict_windows_acl(receipt, directory=False)
            receipt.replace(runtime / "control.json")
    except (OSError, ValueError) as exc:
        raise LauncherUnavailable(f"could not publish control file: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    args = build_cli_parser().parse_args(argv)
    if not args.backend_v2_preview:
        print("backend-v2: pass --backend-v2-preview to opt in; no listener started", file=sys.stderr)
        return 2

    import asyncio
    from backend.core.config import BackendSettings
    from backend.core.db import Database
    from backend.domains.credits.repo import MemoryCreditRepo
    from backend.engine.queue import MemoryRunStore, PostgresRunStore
    from backend.engine.scheduler import ResourceScheduler
    from backend.hotupdate.snapshot import HotUpdateError
    import uvicorn

    dsn = args.database_dsn.strip() or None
    if args.admission_pause_only and not (
        args.production and args.hot_update_enabled and args.require_main_provenance
        and args.deploy_main_sha and args.data_dir and dsn
        and not args.allow_dirty_baseline and not args.allow_test_snapshot
    ):
        print("backend-v2: admission pause requires production, a real database, persistent data, and pinned main",
              file=sys.stderr)
        return 2
    cli_args = argv if argv is not None else sys.argv[1:]
    enable_public = "--public-port" in cli_args or args.public_port > 0
    pub_host = args.public_host.strip() or args.host if enable_public else None
    pub_port = args.public_port if enable_public else None

    resolved_packages = Path(args.packages_root).expanduser().resolve() if args.packages_root.strip() else HERE / "scene-packages"
    resolved_assets = Path(args.assets_root).expanduser().resolve() if args.assets_root.strip() else None
    src_resolved = HERE.resolve()
    if resolved_assets is not None and (resolved_assets == src_resolved or resolved_assets.is_relative_to(src_resolved)):
        print("backend-v2: invalid configuration: assets_root must reside outside source_root", file=sys.stderr)
        return 2

    with ExitStack() as stack:
        data_dir = Path(args.data_dir) if args.data_dir else Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="zane-v2-data-")))
        bun_executable = os.environ.get("ZANE_SOURCE_BUN")
        if args.with_frontend and not bun_executable:
            bun_executable = shutil.which("bun")
        try:
            settings = BackendSettings(
                host=args.host,
                port=args.port,
                public_host=pub_host,
                public_port=pub_port,
                allow_lan_ingress=bool(args.allow_lan_ingress),
                database_dsn=dsn,
                source_root=HERE,
                data_dir=data_dir,
                release_id=args.release_id,
                bun_executable=bun_executable,
                is_production=bool(args.production),
            )
        except ValueError as exc:
            print(f"backend-v2: invalid configuration: {exc}", file=sys.stderr)
            return 2

        # Install the process logger before the host/generation logs anything, so
        # hot-update startup events reach the same durable writer as request logs.
        from backend.core.logging import configure_logging

        configure_logging(settings)

        db = Database(dsn) if dsn else None

        async def _apply_database_migrations() -> None:
            if db is not None and args.auto_migrate:
                from backend.migrations.runner import apply_migrations

                async with db.write_tx() as cur:
                    await apply_migrations(cur)

        async def _open_database() -> None:
            if db is not None:
                await db.open()
                await _apply_database_migrations()

        class LauncherServer(uvicorn.Server):
            # All listeners share the launcher's single shutdown signal handler.
            def capture_signals(self):
                return nullcontext()

            def install_signal_handlers(self) -> None:
                pass  # Uvicorn versions preceding capture_signals().

            async def serve(self) -> None:
                try:
                    await super().serve()
                except SystemExit as exc:
                    # A failed bind must not abort the event loop before the other
                    # listeners and the host have had a chance to shut down.
                    raise LauncherUnavailable("listener failed to start") from exc

        def _server(app, host, port, **options):
            return LauncherServer(uvicorn.Config(app, host=host, port=port, lifespan="on",
                                                log_level="warning", timeout_graceful_shutdown=2, **options))

        def _bound_port(server: uvicorn.Server) -> int:
            return server.servers[0].sockets[0].getsockname()[1]

        def _serve(frontend_port: int | None) -> int:
            proxy = make_static_proxy(frontend_port) if frontend_port is not None else None
            build_options = dict(
                secure_cookies=args.secure_cookies,
                frontend_ready=frontend_port is not None,
                static_proxy=proxy,
                trusted_origin=None,  # The source launcher has no fixed external origin.
            )

            async def _run_servers() -> int:
                async with AsyncExitStack() as resources:
                    admission_gate = None
                    production_db = settings.is_production and db is not None
                    if production_db:
                        from backend.hotupdate.production_admission import (
                            hold_production_writer, prepare_production_admission,
                        )

                        # Keep the writer session until after host shutdown; never hand
                        # authority to a competing process during a local pause.
                        resources.push_async_callback(db.close)
                        try:
                            await db.open()
                            writer = await resources.enter_async_context(hold_production_writer(db))
                        except Exception as exc:
                            raise LauncherUnavailable("production writer ownership could not be verified") from exc
                        try:
                            await _apply_database_migrations()
                            admission_gate = await prepare_production_admission(
                                db, writer, enabled=args.admission_pause_only,
                            )
                        except Exception as exc:
                            raise LauncherUnavailable(
                                "production admission state could not be verified; retain the enrolled launch mode"
                            ) from exc
                    run_store = (
                        PostgresRunStore(db, admission_gate=admission_gate)
                        if db is not None else MemoryRunStore(credit_repo=MemoryCreditRepo())
                    )
                    scheduler = ResourceScheduler()
                    control_srv = None
                    if baseline is not None:
                        import secrets

                        from backend.hotupdate.cancel import CancelRegistry
                        from backend.hotupdate.control import create_control_app
                        from backend.hotupdate.host import RuntimeHost
                        from backend.hotupdate.router import GenerationRouter

                        update_root, snapshot, deploy_sha, dirty = baseline

                        host = RuntimeHost(
                            settings=settings, db=db, run_store=run_store, scheduler=scheduler,
                            cancel_registry=CancelRegistry(), manage_db_lifecycle=not production_db,
                            auto_migrate=args.auto_migrate, baseline_dirty=dirty,
                            packages_root=resolved_packages, assets_root=resolved_assets,
                            update_root=update_root, require_main_provenance=args.require_main_provenance,
                            deploy_main_sha=deploy_sha, admission_gate=admission_gate, **build_options,
                        )
                        resources.push_async_callback(host.close)
                        await host.start(snapshot, release_id=settings.release_id)
                        admin_app = GenerationRouter(host, audience="admin")
                        pub_app = GenerationRouter(host, audience="public")
                        token = secrets.token_urlsafe(32)
                        control_srv = _server(create_control_app(host, token=token), "127.0.0.1", args.control_port,
                                              proxy_headers=False)
                    else:
                        from backend.runtime.build import GenerationBuildContext, build_apps, build_services

                        context = GenerationBuildContext(
                            settings=settings, generation_settings=settings, db=db, run_store=run_store,
                            scheduler=scheduler, cancel_registry=None, data_dir=settings.data_dir,
                            packages_root=resolved_packages, assets_root=resolved_assets,
                            bun_executable=settings.bun_executable, **build_options,
                        )
                        services = build_services(context)
                        if db is not None and not production_db:
                            resources.push_async_callback(db.close)
                            await _open_database()
                        admin_app, pub_app = build_apps(
                            context, services, manage_worker_lifecycle=True,
                            public_enabled=settings.public_port is not None,
                        )

                    admin_srv = _server(admin_app, settings.host, settings.port)
                    servers = [admin_srv]
                    pub_srv = None
                    if settings.public_port is not None:
                        pub_srv = _server(pub_app, settings.public_host or settings.host, settings.public_port)
                        servers.append(pub_srv)
                    if control_srv is not None:
                        servers.append(control_srv)

                    def _request_stop(*_unused) -> None:
                        for srv in servers:
                            srv.should_exit = True

                    for sig in (signal.SIGINT, signal.SIGTERM):
                        resources.callback(signal.signal, sig, signal.signal(sig, _request_stop))

                    if args.control_stdin:
                        def _watch_stdin() -> None:
                            for line in sys.stdin:
                                if line.strip() == "stop":
                                    break
                            _request_stop()

                        threading.Thread(target=_watch_stdin, daemon=True).start()

                    tasks = [asyncio.create_task(srv.serve()) for srv in servers]
                    try:
                        while not all(srv.started for srv in servers):
                            if any(task.done() for task in tasks):
                                return 1
                            await asyncio.sleep(0.02)

                        event: dict[str, object] = {
                            "event": "backend-v2-listening",
                            "host": settings.host,
                            "port": _bound_port(admin_srv),
                            "release": settings.release_id,
                            "dbVerified": bool(db is not None and db.is_open),
                            "frontendReady": frontend_port is not None,
                        }
                        if pub_srv is not None:
                            event["publicHost"] = settings.public_host or settings.host
                            event["publicPort"] = _bound_port(pub_srv)
                        if control_srv is not None:
                            control_port = _bound_port(control_srv)
                            _publish_control_file(settings.data_dir, port=control_port, token=token)
                            event.update(controlPort=control_port, hotUpdateEnabled=True)
                            if admission_gate is not None:
                                event["admissionPauseOnly"] = True
                        print(json.dumps(event, separators=(",", ":")), flush=True)
                        done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                        for task in done:
                            task.result()
                        return 0
                    finally:
                        _request_stop()
                        await asyncio.gather(*tasks, return_exceptions=True)

            from backend.core.logging import shutdown_logging

            loop_factory = getattr(asyncio, "SelectorEventLoop", None)
            try:
                if loop_factory is not None:
                    with asyncio.Runner(loop_factory=loop_factory) as runner:
                        return runner.run(_run_servers())
                return asyncio.run(_run_servers())
            finally:
                # Bounded drain of the diagnostic log writer after every listener stopped.
                shutdown_logging(timeout=5.0)

        try:
            baseline = _prepare_initial_snapshot(
                args, settings.release_id, database_configured=db is not None,
            ) if args.hot_update_enabled else None
            if args.with_frontend:
                with managed_bun_frontend(HERE, settings.release_id, settings.bun_executable) as (_child, fe_port):
                    return _serve(fe_port)
            return _serve(None)
        except HotUpdateError as exc:
            print(f"backend-v2: {exc.code}: {exc}", file=sys.stderr)
            return 2
        except LauncherUnavailable as exc:
            print(f"backend-v2: {exc}", file=sys.stderr)
            return 2


if __name__ == "__main__":
    raise SystemExit(main())
