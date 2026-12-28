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

from backend.runtime.frontend import (
    FrontendUnavailable,
    assert_clean_frontend_env as _assert_clean_frontend_env,
    frontend_env as _frontend_env,
    make_static_proxy,
    managed_bun_frontend as _managed_bun_frontend,
    start_managed_frontend,
)


class LauncherUnavailable(Exception):
    """Raised when opt-in configuration, runtime binaries, or directories fail preflight checks."""


def frontend_env(root: Path, release_id: str, scratch: str, environ: dict[str, str]) -> dict[str, str]:
    """Build a minimal isolated environment for Bun frontend compilation with zero backend secrets."""
    try:
        return _frontend_env(root, release_id, scratch, environ)
    except FrontendUnavailable as exc:
        raise LauncherUnavailable(str(exc)) from exc


def assert_clean_frontend_env(env: dict[str, str]) -> None:
    """Verify no database, backend credential, or proxy environment leaks to Bun."""
    try:
        _assert_clean_frontend_env(env)
    except FrontendUnavailable as exc:
        raise LauncherUnavailable(str(exc)) from exc


@contextmanager
def managed_bun_frontend(root: Path, release_id: str, bun_exe: str | None = None):
    """Launch frontend/source.mjs in an isolated temp cwd and tear it down deterministically."""
    try:
        with _managed_bun_frontend(root, release_id, bun_exe) as yielded:
            yield yielded
    except FrontendUnavailable as exc:
        raise LauncherUnavailable(str(exc)) from exc


def build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Start unified Zane backend v2 directly from source.")
    parser.add_argument(
        "--config-file",
        default="",
        help="external JSON config file located outside source root (implies --backend-v2-preview --production)",
    )
    parser.add_argument(
        "--env-file",
        default="",
        help="external literal KEY=value environment file located outside source root",
    )
    parser.add_argument(
        "--bun-exe",
        default=os.environ.get("ZANE_SOURCE_BUN", ""),
        help="pinned Bun executable for isolated frontend/source.mjs",
    )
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
    parser.add_argument("--release-id", default=os.environ.get("ZANE_RELEASE_ID", ""))
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--packages-root", default=os.environ.get("ZANE_PACKAGES_ROOT", ""))
    parser.add_argument("--assets-root", default=os.environ.get("ZANE_ASSETS_ROOT", ""))
    parser.add_argument("--with-frontend", action="store_true", help="also start isolated Bun frontend/source.mjs")
    parser.add_argument("--control-stdin", action="store_true", help="stop on stdin EOF or 'stop' line")
    parser.add_argument("--hot-update-enabled", action="store_true", help="host backend generations behind stable listeners")
    parser.add_argument("--admission-pause-only", action="store_true",
                        help="explicitly enable the production pause/resume controller; never apply releases")
    parser.add_argument("--admission-release-switch", action="store_true",
                        help="enable the production admission gate with automated drain-then-switch releases")
    parser.add_argument("--update-root", type=Path, help="directory containing managed update snapshots")
    parser.add_argument("--initial-snapshot", type=Path, help="reuse a prepared snapshot instead of archiving HEAD")
    parser.add_argument("--allow-test-snapshot", action="store_true",
                        help="explicitly opt in to an externally supplied no-database baseline snapshot")
    parser.add_argument("--allow-dirty-baseline", action="store_true", help="allow a dirty checkout; still archive only committed HEAD")
    parser.add_argument("--control-port", type=int, default=0, help="loopback hot-update control port")
    parser.add_argument("--require-main-provenance", action="store_true")
    parser.add_argument("--deploy-main-sha", help="pinned deployed main commit used for provenance checks")
    parser.add_argument("--auto-update-enabled", action="store_true",
                        help="periodically fetch origin/main inside RuntimeHost and hot-update automatically")
    parser.add_argument("--auto-update-interval", type=float, default=60.0,
                        help="polling interval in seconds for built-in auto-updater (10-3600)")
    parser.add_argument("--auto-update-allow-restart", action="store_true",
                        help="allow idle self-restart when a non-hot-updatable commit lands on main")
    parser.add_argument("--auto-update-remote", default="origin")
    parser.add_argument("--auto-update-branch", default="main")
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
            origin_main_sha = git("rev-parse", "--verify", "refs/remotes/origin/main^{commit}")
            if args.deploy_main_sha:
                try:
                    pinned_sha = git("rev-parse", "--verify", "--end-of-options", f"{args.deploy_main_sha}^{{commit}}")
                    git("merge-base", "--is-ancestor", pinned_sha, origin_main_sha)
                    deploy_sha = pinned_sha
                except subprocess.CalledProcessError as exc:
                    raise LauncherUnavailable("HOT_UPDATE_PROVENANCE_REQUIRED: deploy SHA must be on local origin/main") from exc
            else:
                deploy_sha = origin_main_sha
        if args.initial_snapshot is not None:
            initial = args.initial_snapshot.expanduser().resolve()
            if not database_configured and not args.allow_test_snapshot and deploy_sha is None:
                raise LauncherUnavailable(
                    "no-database initial snapshots require --allow-test-snapshot "
                    "or --require-main-provenance with a managed baseline"
                )
            return root, initial, deploy_sha, dirty
        commit = git("rev-parse", "--verify", "HEAD")
        if args.require_main_provenance:
            origin_main_sha = git("rev-parse", "--verify", "refs/remotes/origin/main^{commit}")
            try:
                git("merge-base", "--is-ancestor", commit, origin_main_sha)
            except subprocess.CalledProcessError as exc:
                raise LauncherUnavailable("HOT_UPDATE_PROVENANCE_REQUIRED: HEAD is not on deployed main") from exc
            # Allow restarting cleanly on any commit already merged into local origin/main,
            # even when a stale config still lists an older deployMainSha.
            if deploy_sha is not None and commit != deploy_sha:
                try:
                    git("merge-base", "--is-ancestor", deploy_sha, commit)
                except subprocess.CalledProcessError:
                    pass
                else:
                    deploy_sha = commit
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


def _default_release_id(source_root: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(source_root), "rev-parse", "--short=7", "HEAD"],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return "dev-source"
    return out or "dev-source"


def main(argv: list[str] | None = None) -> int:
    from scripts.runtime_config import (
        apply_start_config_defaults,
        load_child_environment,
        validate_hotupdate_config_args,
    )

    try:
        args = apply_start_config_defaults(build_cli_parser(), argv, source_root=HERE)
        validate_hotupdate_config_args(args)
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"backend-v2: invalid configuration: {exc}", file=sys.stderr)
        return 2
    if not args.backend_v2_preview:
        print("backend-v2: pass --backend-v2-preview or --config-file to opt in; no listener started", file=sys.stderr)
        return 2

    if args.env_file:
        try:
            loaded_env = load_child_environment(args.env_file, dict(os.environ), source_root=HERE)
        except (OSError, UnicodeError, ValueError) as exc:
            print(f"backend-v2: env_file unavailable or invalid: {exc}", file=sys.stderr)
            return 2
        for key, value in loaded_env.items():
            os.environ.setdefault(key, value)
        # Re-read env-backed defaults that were empty before env_file was loaded.
        if not str(args.database_dsn or "").strip():
            args.database_dsn = os.environ.get("ZANE_DATABASE_DSN", "")
        if not str(args.release_id or "").strip():
            args.release_id = os.environ.get("ZANE_RELEASE_ID", "")
        if not str(args.packages_root or "").strip():
            args.packages_root = os.environ.get("ZANE_PACKAGES_ROOT", "")
        if not str(args.assets_root or "").strip():
            args.assets_root = os.environ.get("ZANE_ASSETS_ROOT", "")

    if not str(args.release_id or "").strip():
        args.release_id = _default_release_id(HERE)

    import asyncio
    from backend.core.config import BackendSettings
    from backend.core.db import Database
    from backend.domains.credits.repo import MemoryCreditRepo
    from backend.engine.queue import MemoryRunStore, PostgresRunStore
    from backend.engine.scheduler import ResourceScheduler
    from backend.hotupdate.snapshot import HotUpdateError
    import uvicorn

    dsn = args.database_dsn.strip() or None
    if args.admission_pause_only and args.admission_release_switch:
        print("backend-v2: --admission-pause-only and --admission-release-switch are mutually exclusive",
              file=sys.stderr)
        return 2
    admission_enabled = bool(args.admission_pause_only or args.admission_release_switch)
    if admission_enabled and not (
        args.production and args.hot_update_enabled and args.require_main_provenance
        and args.data_dir and dsn
        and not args.allow_dirty_baseline and not args.allow_test_snapshot
    ):
        print("backend-v2: admission control requires production, a real database, persistent data, and pinned main",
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
        bun_executable = str(args.bun_exe or "").strip() or os.environ.get("ZANE_SOURCE_BUN")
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

        db = (
            Database(
                dsn,
                min_size=settings.pool_min_size,
                max_size=settings.pool_max_size,
                lock_timeout_ms=settings.lock_timeout_ms,
                statement_timeout_ms=settings.statement_timeout_ms,
                transaction_timeout_ms=settings.transaction_timeout_ms,
            )
            if dsn
            else None
        )
        engine_db = (
            Database(
                dsn,
                min_size=settings.engine_pool_min_size,
                max_size=settings.engine_pool_max_size,
                lock_timeout_ms=settings.lock_timeout_ms,
                statement_timeout_ms=settings.statement_timeout_ms,
                transaction_timeout_ms=settings.transaction_timeout_ms,
            )
            if dsn
            else None
        )

        async def _apply_database_migrations() -> None:
            if db is not None and args.auto_migrate:
                from backend.migrations.runner import apply_migrations

                async with db.write_tx() as cur:
                    await apply_migrations(cur)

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

        def _serve(frontend_port: int | None, *, managed_frontend: bool = False) -> int:
            proxy = make_static_proxy(frontend_port) if frontend_port is not None else None
            fe_factory = (
                (lambda snap, rel: start_managed_frontend(snap, rel, deps_root=HERE, bun_exe=settings.bun_executable))
                if managed_frontend else None
            )
            build_options = dict(
                secure_cookies=args.secure_cookies,
                frontend_ready=frontend_port is not None or managed_frontend,
                static_proxy=proxy,
                trusted_origin=None,  # The source launcher has no fixed external origin.
            )

            async def _run_servers() -> int:
                async with AsyncExitStack() as resources:
                    admission_gate = None
                    managed_database = db is not None
                    if managed_database:
                        from backend.hotupdate.production_admission import (
                            hold_production_writer, prepare_production_admission,
                        )

                        # Keep the writer session until after host shutdown; never hand
                        resources.push_async_callback(db.close)
                        if engine_db is not None:
                            resources.push_async_callback(engine_db.close)
                        try:
                            await db.open()
                            if engine_db is not None:
                                await engine_db.open()
                            writer = await resources.enter_async_context(hold_production_writer(db))
                        except Exception as exc:
                            raise LauncherUnavailable("production writer ownership could not be verified") from exc
                        try:
                            await _apply_database_migrations()
                            admission_gate = await prepare_production_admission(
                                db,
                                writer,
                                enabled=admission_enabled,
                                allow_release_switch=bool(args.admission_release_switch),
                            )
                        except Exception as exc:
                            raise LauncherUnavailable(
                                "production admission state could not be verified; retain the enrolled launch mode"
                            ) from exc
                    run_store = (
                        PostgresRunStore(engine_db or db, admission_gate=admission_gate)
                        if db is not None else MemoryRunStore(credit_repo=MemoryCreditRepo())
                    )
                    scheduler = ResourceScheduler()
                    control_srv = None
                    if baseline is not None:
                        import secrets

                        from backend.engine.cancel import CancelRegistry
                        from backend.engine.dispatcher import RunDispatcher, RunTarget
                        from backend.hotupdate.control import create_control_app
                        from backend.hotupdate.host import RuntimeHost
                        from backend.runtime.build import GenerationBuildContext, build_apps, build_services

                        update_root, snapshot, deploy_sha, dirty = baseline
                        fe_handle = None
                        if fe_factory is not None:
                            fe_handle = fe_factory(snapshot, settings.release_id)
                            resources.callback(fe_handle.release)
                            build_options["static_proxy"] = fe_handle.proxy
                            build_options["frontend_ready"] = True

                        context = GenerationBuildContext(
                            settings=settings, generation_settings=settings, db=db, run_store=run_store,
                            scheduler=scheduler, cancel_registry=CancelRegistry(), data_dir=settings.data_dir,
                            packages_root=snapshot / "scene-packages", assets_root=resolved_assets,
                            bun_executable=settings.bun_executable, admission_gate=admission_gate, **build_options,
                        )
                        services = build_services(context)
                        admin_app, pub_app = build_apps(
                            context, services, manage_worker_lifecycle=False,
                            public_enabled=settings.public_port is not None,
                        )
                        executor = services["run_executor"]
                        dispatcher = RunDispatcher(
                            run_store=run_store,
                            target_provider=lambda: RunTarget(executor=executor),
                            project_key="default",
                            admission_gate=admission_gate,
                        )
                        dispatcher.start()
                        resources.push_async_callback(dispatcher.stop)
                        host = RuntimeHost(
                            settings=settings, db=db, run_store=run_store,
                            package_service=services.get("package_service"),
                            dispatcher=dispatcher,
                            auto_migrate=args.auto_migrate, baseline_dirty=dirty,
                            packages_root=snapshot / "scene-packages",
                            update_root=update_root, require_main_provenance=args.require_main_provenance,
                            deploy_main_sha=deploy_sha, admission_gate=admission_gate,
                            tela_serve_manager=services.get("tela_serve_manager"),
                        )
                        resources.push_async_callback(host.close)
                        await host.start(snapshot, release_id=settings.release_id)
                        token = secrets.token_urlsafe(32)
                        control_srv = _server(create_control_app(host, token=token), "127.0.0.1", args.control_port,
                                              proxy_headers=False)
                    else:
                        from backend.runtime.build import GenerationBuildContext, build_apps, build_services

                        context = GenerationBuildContext(
                            settings=settings, generation_settings=settings, db=db, run_store=run_store,
                            scheduler=scheduler, cancel_registry=None, data_dir=settings.data_dir,
                            packages_root=resolved_packages, assets_root=resolved_assets,
                            bun_executable=settings.bun_executable, admission_gate=admission_gate, **build_options,
                        )
                        services = build_services(context)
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

                    if baseline is not None and args.auto_update_enabled:
                        from backend.hotupdate.auto_updater import AutoUpdater, AutoUpdaterConfig

                        resolved_cfg = (
                            str(Path(args.config_file).expanduser().resolve())
                            if str(args.config_file or "").strip() else None
                        )
                        restart_cmd: tuple[str, ...] = (
                            (sys.executable, "-B", str(HERE / "scripts" / "start.py"), "--config-file", resolved_cfg)
                            if resolved_cfg else ()
                        )
                        auto_updater = AutoUpdater(
                            host,
                            AutoUpdaterConfig(
                                enabled=True,
                                interval_seconds=float(args.auto_update_interval),
                                remote=str(args.auto_update_remote or "origin"),
                                branch=str(args.auto_update_branch or "main"),
                                allow_restart=bool(args.auto_update_allow_restart),
                                config_file=resolved_cfg,
                                restart_command=restart_cmd,
                            ),
                            request_shutdown=_request_stop,
                        )
                        host.attach_auto_updater(auto_updater)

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
                            "frontendReady": frontend_port is not None or managed_frontend,
                        }
                        if managed_frontend:
                            event["frontendHotUpdate"] = True
                        if pub_srv is not None:
                            event["publicHost"] = settings.public_host or settings.host
                            event["publicPort"] = _bound_port(pub_srv)
                        if control_srv is not None:
                            control_port = _bound_port(control_srv)
                            _publish_control_file(settings.data_dir, port=control_port, token=token)
                            event.update(controlPort=control_port, hotUpdateEnabled=True)
                            if auto_updater is not None:
                                auto_updater.start()
                                event["autoUpdateEnabled"] = True
                            if admission_gate is not None and admission_gate.pause_enabled:
                                if getattr(admission_gate, "allow_release_switch", False):
                                    event["admissionReleaseSwitch"] = True
                                else:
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
                if baseline is not None:
                    return _serve(None, managed_frontend=True)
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
