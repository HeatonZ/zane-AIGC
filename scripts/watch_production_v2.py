"""Single-instance watchdog for the Python ASGI backend v2 (read-only check or bounded restart)."""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import time
from typing import Iterator

HERE = Path(__file__).resolve().parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from backend.core.errors import redact_error_text


def probe_admin_health(host: str, port: int, timeout: float = 3.0) -> bool:
    if port <= 0:
        return False
    target = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    conn = http.client.HTTPConnection(target, port, timeout=timeout)
    try:
        conn.request("GET", "/api/health")
        resp = conn.getresponse()
        body = resp.read()
        if resp.status != 200:
            return False
        parsed = json.loads(body.decode("utf-8"))
        return isinstance(parsed, dict) and parsed.get("ok") is True
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def probe_tcp(host: str, port: int, timeout: float = 3.0) -> bool:
    if port <= 0:
        return True
    target = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    try:
        with socket.create_connection((target, port), timeout=timeout):
            return True
    except OSError:
        return False


@contextmanager
def _single_instance_lock(lock_path: Path) -> Iterator[bool]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = lock_path.open("a+", encoding="utf-8")
    acquired = False
    try:
        if os.name == "nt":
            import msvcrt

            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                acquired = True
            except OSError:
                acquired = False
        else:
            import fcntl

            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError:
                acquired = False
        if not acquired:
            yield False
            return
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps({"pid": os.getpid(), "startedAt": datetime.now(timezone.utc).isoformat()}))
        fh.flush()
        yield True
    finally:
        if acquired:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()


def _append_log(log_path: Path, event: str, **fields: object) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    safe = {
        "time": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "event": event,
        **{
            k: (redact_error_text(v) if isinstance(v, str) else v)
            for k, v in fields.items()
        },
    }
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(safe, ensure_ascii=False) + "\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Health probe and watchdog for Zane backend v2.")
    parser.add_argument("--config-file", default="", help="Optional JSON config file located outside source root")
    parser.add_argument("--env-file", default="", help="Optional trusted environment file outside source root")
    parser.add_argument("--admin-host", default="127.0.0.1")
    parser.add_argument("--admin-port", type=int, default=8799)
    parser.add_argument("--public-host", default="0.0.0.0")
    parser.add_argument("--public-port", type=int, default=8800)
    parser.add_argument("--bind-admin-host", default="0.0.0.0")
    parser.add_argument("--data-dir", default=os.environ.get("ZANE_DATA_DIR", ""))
    parser.add_argument("--database-dsn", default=os.environ.get("ZANE_DATABASE_DSN", ""))
    parser.add_argument("--packages-root", default=os.environ.get("ZANE_PACKAGES_ROOT", ""))
    parser.add_argument("--assets-root", default=os.environ.get("ZANE_ASSETS_ROOT", ""))
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--bun-exe", default=os.environ.get("ZANE_SOURCE_BUN", ""))
    parser.add_argument("--with-frontend", action="store_true")
    parser.add_argument("--allow-lan-ingress", action="store_true")
    parser.add_argument("--secure-cookies", action="store_true")
    parser.add_argument("--auto-migrate", action="store_true")
    # the production JSON opts in explicitly. Control port 0 lets start.py bind an
    # ephemeral loopback port and publish `<data-dir>/runtime/control.json`.
    parser.add_argument("--hot-update-enabled", action="store_true")
    parser.add_argument("--admission-pause-only", action="store_true")
    parser.add_argument("--admission-release-switch", action="store_true")
    parser.add_argument("--update-root", default="")
    parser.add_argument("--control-port", type=int, default=0)
    parser.add_argument("--require-main-provenance", action="store_true")
    parser.add_argument("--deploy-main-sha", default="")
    parser.add_argument("--check-only", action="store_true", help="Probe listeners only without starting processes")
    parser.add_argument("--timeout", type=float, default=3.0)
    return parser


def hotupdate_cmd_args(args: argparse.Namespace) -> list[str]:
    """Build the start.py hot-update passthrough flags.

    Returns an empty list in plain mode so the legacy command is unchanged.
    Raises ValueError when a hot-update config is incomplete; the caller turns
    that into a bounded JSON error exit before spawning any process.
    """
    pause_only = getattr(args, "admission_pause_only", False)
    release_switch = getattr(args, "admission_release_switch", False)
    if type(pause_only) is not bool:
        raise ValueError("admissionPauseOnly must be a JSON boolean")
    if type(release_switch) is not bool:
        raise ValueError("admissionReleaseSwitch must be a JSON boolean")
    if pause_only and release_switch:
        raise ValueError("admissionPauseOnly and admissionReleaseSwitch are mutually exclusive")
    if (pause_only or release_switch) and not (args.hot_update_enabled and args.require_main_provenance):
        raise ValueError("admission control needs hot update with pinned main provenance")
    if not args.hot_update_enabled:
        return []
    root = str(args.update_root).strip()
    if not root:
        raise ValueError("hot update requires update_root")
    cmd = ["--hot-update-enabled", "--update-root", root, "--control-port", str(args.control_port)]
    if args.require_main_provenance:
        sha = str(args.deploy_main_sha).strip()
        if not sha:
            raise ValueError("provenance requires deploy_main_sha")
        cmd.append("--require-main-provenance")
        cmd.extend(["--deploy-main-sha", sha])
    if pause_only:
        cmd.append("--admission-pause-only")
    if release_switch:
        cmd.append("--admission-release-switch")
    return cmd


_CONFIG_KEY_MAP: dict[str, str] = {
    "adminHost": "admin_host",
    "adminPort": "admin_port",
    "publicHost": "public_host",
    "publicPort": "public_port",
    "bindAdminHost": "bind_admin_host",
    "dataDir": "data_dir",
    "databaseDsn": "database_dsn",
    "withFrontend": "with_frontend",
    "allowLanIngress": "allow_lan_ingress",
    "secureCookies": "secure_cookies",
    "autoMigrate": "auto_migrate",
    "envFile": "env_file",
    "hotUpdateEnabled": "hot_update_enabled",
    "admissionPauseOnly": "admission_pause_only",
    "admissionReleaseSwitch": "admission_release_switch",
    "updateRoot": "update_root",
    "controlPort": "control_port",
    "requireMainProvenance": "require_main_provenance",
    "deployMainSha": "deploy_main_sha",
    "timeout": "timeout",
}


def _apply_config_defaults(parser: argparse.ArgumentParser, argv: list[str] | None) -> argparse.Namespace:
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--config-file", default="")
    known, _ = pre.parse_known_args(argv)
    if known.config_file.strip():
        cfg_path = Path(known.config_file).expanduser().resolve()
        src = HERE.resolve()
        if cfg_path == src or cfg_path.is_relative_to(src):
            print(json.dumps({"ok": False, "error": "config_file must reside outside source root"}), file=sys.stderr)
            raise SystemExit(2)
        if not cfg_path.is_file():
            print(json.dumps({"ok": False, "error": "config_file not found"}), file=sys.stderr)
            raise SystemExit(2)
        loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        if not isinstance(loaded, dict):
            print(json.dumps({"ok": False, "error": "config_file must contain a JSON object"}), file=sys.stderr)
            raise SystemExit(2)
        defaults = {
            dest: loaded[key]
            for key, dest in _CONFIG_KEY_MAP.items()
            if key in loaded and loaded[key] is not None
        }
        if defaults:
            parser.set_defaults(**defaults)
    return parser.parse_args(argv)


def load_child_environment(env_file: str, inherited: dict[str, str]) -> dict[str, str]:
    """Read literal KEY=value settings; never execute or interpolate file contents."""
    environment = dict(inherited)
    if not env_file:
        return environment
    path = Path(env_file).expanduser().resolve()
    if path == HERE.resolve() or path.is_relative_to(HERE.resolve()):
        raise ValueError("env_file must reside outside source root")
    if not path.is_file() or path.stat().st_size > 64 * 1024:
        raise ValueError("env_file missing or too large")
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not separator or not key.isascii() or not key.replace("_", "a").isalnum() or key[0].isdigit():
            raise ValueError("env_file contains an invalid entry")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {chr(34), chr(39)}:
            value = value[1:-1]
        if "\0" in value:
            raise ValueError("env_file contains an invalid value")
        environment.setdefault(key, value)
    return environment


def main(argv: list[str] | None = None) -> int:
    args = _apply_config_defaults(build_parser(), argv)
    admin_ok = probe_admin_health(args.admin_host, args.admin_port, timeout=args.timeout)
    public_ok = probe_tcp(args.public_host, args.public_port, timeout=args.timeout)
    healthy = admin_ok and public_ok

    if args.check_only:
        print(
            json.dumps(
                {
                    "healthy": healthy,
                    "adminOk": admin_ok,
                    "publicOk": public_ok,
                    "action": "check-only",
                }
            )
        )
        return 0 if healthy else 1

    if not args.data_dir:
        print(json.dumps({"ok": False, "error": "--data-dir is required outside --check-only"}), file=sys.stderr)
        return 2
    data_dir = Path(args.data_dir).expanduser().resolve()
    src = HERE.resolve()
    if data_dir == src or data_dir.is_relative_to(src):
        print(json.dumps({"ok": False, "error": "data_dir must reside outside source root"}), file=sys.stderr)
        return 2
    packages_root = Path(args.packages_root).expanduser().resolve() if args.packages_root.strip() else None
    assets_root = Path(args.assets_root).expanduser().resolve() if args.assets_root.strip() else None
    if assets_root is not None and (assets_root == src or assets_root.is_relative_to(src)):
        print(json.dumps({"ok": False, "error": "assets_root must reside outside source root"}), file=sys.stderr)
        return 2

    lock_path = data_dir / "watchdog-v2.lock"
    log_path = data_dir / "watchdog-server.log"
    with _single_instance_lock(lock_path) as locked:
        if not locked:
            print(json.dumps({"healthy": healthy, "action": "skipped-locked"}))
            return 0 if healthy else 1

        # Re-check after lock acquisition to avoid duplicate starts.
        admin_ok = probe_admin_health(args.admin_host, args.admin_port, timeout=args.timeout)
        public_ok = probe_tcp(args.public_host, args.public_port, timeout=args.timeout)
        if admin_ok and public_ok:
            print(json.dumps({"healthy": True, "adminOk": True, "publicOk": True, "action": "noop"}))
            return 0

        _append_log(
            log_path,
            "watchdog.v2.unhealthy",
            adminPort=args.admin_port,
            adminOk=admin_ok,
            publicPort=args.public_port,
            publicOk=public_ok,
        )

        cmd = [
            args.python,
            "-B",
            str(HERE / "scripts" / "start.py"),
            "--backend-v2-preview",
            "--production",
            "--host",
            args.bind_admin_host,
            "--port",
            str(args.admin_port),
            "--data-dir",
            str(data_dir),
        ]
        if args.public_port > 0:
            cmd.extend(["--public-host", args.public_host, "--public-port", str(args.public_port)])
        if packages_root is not None:
            cmd.extend(["--packages-root", str(packages_root)])
        if args.allow_lan_ingress:
            cmd.append("--allow-lan-ingress")
        if args.secure_cookies:
            cmd.append("--secure-cookies")
        if args.with_frontend:
            cmd.append("--with-frontend")
        if args.auto_migrate:
            cmd.append("--auto-migrate")
        try:
            cmd.extend(hotupdate_cmd_args(args))
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
            return 2

        try:
            child_env = load_child_environment(args.env_file, dict(os.environ))
        except (OSError, UnicodeError, ValueError):
            print(json.dumps({"ok": False, "error": "env_file unavailable or invalid"}), file=sys.stderr)
            return 2
        if args.database_dsn.strip():
            child_env["ZANE_DATABASE_DSN"] = args.database_dsn.strip()
        if args.bun_exe.strip():
            child_env["ZANE_SOURCE_BUN"] = args.bun_exe.strip()

        popen_kwargs: dict[str, object] = {
            "cwd": str(HERE),
            "env": child_env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(cmd, **popen_kwargs)  # type: ignore[arg-type]
        deadline = time.monotonic() + 25.0
        recovered = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            if probe_admin_health(args.admin_host, args.admin_port, timeout=1.5) and probe_tcp(
                args.public_host, args.public_port, timeout=1.5
            ):
                recovered = True
                break
            time.sleep(0.25)

        _append_log(
            log_path,
            "watchdog.v2.restart_result",
            pid=proc.pid,
            recovered=recovered,
        )
        print(
            json.dumps(
                {
                    "healthy": recovered,
                    "action": "restarted" if recovered else "restart-failed",
                    "pid": proc.pid,
                }
            )
        )
        return 0 if recovered else 1


if __name__ == "__main__":
    raise SystemExit(main())
