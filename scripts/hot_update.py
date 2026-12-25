"""Operator CLI for backend and frontend hot updates.

Subcommands map onto the loopback control plane plus local snapshot creation:

    check    inspect git diff (and optional DB preflight) to predict hot-update eligibility
    deploy   one-click check -> preflight -> backup -> prepare -> validate -> apply(+drain) -> gc
    prepare  archive a commit into a managed snapshot and print its manifest path
    validate ask the host to build and validate a snapshot without promoting it
    apply    promote a snapshot and poll status until the new generation is live
    status   print the host's current status as JSON
    rollback switch back to a retained generation
    gc       delete snapshot directories under an update root that /status no longer references

All HTTP calls go through ``httpx`` and read the Bearer token from
``<data_dir>/runtime/control.json``. The token is never written to stdout or stderr.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any, Sequence

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Tuned small so the polling loop reacts quickly; tests patch these.
POLL_INTERVAL_SECONDS = 0.5
POLL_TIMEOUT_SECONDS = 60.0
HTTP_TIMEOUT_SECONDS = 30.0
GIT_TIMEOUT_SECONDS = 30
DEFAULT_DRAIN_TIMEOUT_SECONDS = 60.0


class CliError(Exception):
    """A CLI failure with an optional stable error code and process exit code."""

    def __init__(self, message: str, *, code: str = "", exit_code: int = 1) -> None:
        self.code = code
        self.message = message
        self.exit_code = exit_code
        super().__init__(message)


# --------------------------------------------------------------------------- external config
def load_external_config(config_file: str | None, *, source_root: Path = ROOT) -> dict[str, Any]:
    """Load an external JSON config file residing strictly outside ``source_root``."""
    raw = (config_file or "").strip()
    if not raw:
        return {}
    cfg_path = Path(raw).expanduser().resolve()
    src = source_root.resolve()
    if cfg_path == src or cfg_path.is_relative_to(src):
        raise CliError("config_file must reside outside source root", code="HOT_UPDATE_CONFIG_INVALID", exit_code=2)
    if not cfg_path.is_file():
        raise CliError(f"config_file not found: {cfg_path}", code="HOT_UPDATE_CONFIG_INVALID", exit_code=2)
    try:
        loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise CliError(f"failed to parse config_file: {exc}", code="HOT_UPDATE_CONFIG_INVALID", exit_code=2) from exc
    if not isinstance(loaded, dict):
        raise CliError("config_file must contain a JSON object", code="HOT_UPDATE_CONFIG_INVALID", exit_code=2)
    cfg = dict(loaded)
    if not str(cfg.get("databaseDsn") or "").strip() and str(cfg.get("envFile") or "").strip():
        from scripts.runtime_config import load_child_environment

        try:
            env = load_child_environment(str(cfg["envFile"]).strip(), dict(os.environ))
            dsn = env.get("ZANE_DATABASE_DSN", "").strip()
            if dsn:
                cfg["databaseDsn"] = dsn
        except (OSError, UnicodeError, ValueError):
            pass
    return cfg


def _get_config(args: argparse.Namespace) -> dict[str, Any]:
    cached = getattr(args, "_loaded_config", None)
    if cached is not None:
        return cached
    cfg = load_external_config(getattr(args, "config_file", None))
    args._loaded_config = cfg
    return cfg


# --------------------------------------------------------------------------- control plane
def _resolve_data_dir(args: argparse.Namespace) -> Path:
    cfg = _get_config(args)
    raw = getattr(args, "data_dir", None) or cfg.get("dataDir") or os.environ.get("ZANE_DATA_DIR")
    if not raw:
        raise CliError("no data directory configured; pass --data-dir, --config-file, or set ZANE_DATA_DIR")
    return Path(str(raw)).expanduser()


def _resolve_update_root_arg(args: argparse.Namespace, *, fallback_dest: Path | None = None) -> Path | None:
    cfg = _get_config(args)
    raw = getattr(args, "update_root", None) or cfg.get("updateRoot") or os.environ.get("ZANE_UPDATE_ROOT")
    if raw:
        return Path(str(raw)).expanduser()
    if fallback_dest is not None:
        return fallback_dest.parent
    return None


def _resolve_provenance(args: argparse.Namespace) -> str:
    if getattr(args, "provenance", None):
        return str(args.provenance)
    cfg = _get_config(args)
    return "main" if cfg.get("requireMainProvenance") else "dev"


def _resolve_dsn(args: argparse.Namespace) -> str:
    cfg = _get_config(args)
    return str(getattr(args, "dsn", None) or os.environ.get("ZANE_DATABASE_DSN") or cfg.get("databaseDsn") or "").strip()


def _read_control(data_dir: Path) -> tuple[int, str]:
    path = data_dir / "runtime" / "control.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CliError(f"cannot read control file at {path}: {exc}") from exc
    port = payload.get("port")
    token = payload.get("token")
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port <= 65535:
        raise CliError(f"control file {path} has an invalid port")
    if not isinstance(token, str) or not token:
        raise CliError(f"control file {path} has an invalid token")
    return port, token


def _client(args: argparse.Namespace, *, timeout: float | None = None) -> Any:
    """Build an authenticated httpx client; callers use it as a context manager."""
    port, token = _read_control(_resolve_data_dir(args))
    return httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=timeout if timeout is not None else HTTP_TIMEOUT_SECONDS,
    )


def _request(client: Any, method: str, path: str, **kwargs: Any) -> Any:
    """Perform a control-plane call, translating transport failures to CliError.

    Never emits a raw traceback: unreachable/timeout/parse-level transport errors
    (``httpx.RequestError``) become a stable ``HOT_UPDATE_CONTROL_UNREACHABLE``.
    The token lives only in the request header, never in the message.
    """
    try:
        return client.request(method, path, **kwargs)
    except httpx.RequestError as exc:
        raise CliError(
            f"control plane unreachable: {type(exc).__name__}",
            code="HOT_UPDATE_CONTROL_UNREACHABLE",
        ) from None


def _parse_json(response: Any, *, context: str = "") -> Any:
    """Parse a control-plane response, translating non-JSON bodies to CliError."""
    try:
        return response.json()
    except ValueError:
        raise CliError(
            f"control plane returned invalid JSON{context}",
            code="HOT_UPDATE_RESPONSE_INVALID",
        ) from None


def _error_detail(response: Any) -> tuple[str, str]:
    """Extract a (code, message) pair from a control-plane error response, redacting."""
    code, message = "", ""
    try:
        payload = response.json()
    except ValueError:
        payload = None
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, dict):
        code = str(detail.get("code") or "")
        message = str(detail.get("message") or "")
    elif isinstance(detail, str):
        message = detail
    return code, message or f"HTTP {response.status_code}"


def _raise_for_response(response: Any) -> Any:
    if response.status_code >= 400:
        code, message = _error_detail(response)
        raise CliError(message, code=code)
    return response


# --------------------------------------------------------------------------- git / snapshot helpers
def _resolve_commit(repo_root: Path, ref: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() or None


def _require_main_provenance(repo_root: Path, commit: str, deploy_main_sha: str | None) -> None:
    """Reject commits that are not ancestor-or-equal of deployed main. No network fetch."""
    commit_sha = _resolve_commit(repo_root, commit)
    if commit_sha is None:
        raise CliError(f"cannot resolve commit {commit!r}", code="HOT_UPDATE_PROVENANCE_REQUIRED")
    if deploy_main_sha:
        target = _resolve_commit(repo_root, deploy_main_sha)
        if target is None:
            raise CliError(
                f"cannot resolve --deploy-main-sha {deploy_main_sha!r}",
                code="HOT_UPDATE_PROVENANCE_REQUIRED",
            )
    else:
        target = _resolve_commit(repo_root, "origin/main")
        if target is None:
            raise CliError(
                "HOT_UPDATE_PROVENANCE_REQUIRED: no --deploy-main-sha and origin/main is unavailable",
                code="HOT_UPDATE_PROVENANCE_REQUIRED",
            )
    if commit_sha == target:
        return
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "merge-base", "--is-ancestor", commit_sha, target],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=GIT_TIMEOUT_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CliError(
            "HOT_UPDATE_PROVENANCE_REQUIRED: could not verify commit ancestry",
            code="HOT_UPDATE_PROVENANCE_REQUIRED",
        ) from exc
    if result.returncode != 0:
        raise CliError(
            f"HOT_UPDATE_PROVENANCE_REQUIRED: commit {commit_sha} is not an ancestor of "
            f"deployed main {target}",
            code="HOT_UPDATE_PROVENANCE_REQUIRED",
        )


def _load_manifest_fields(snapshot: Path) -> tuple[str, str]:
    from backend.hotupdate.snapshot import HotUpdateError, load_manifest

    try:
        manifest = load_manifest(snapshot)
    except HotUpdateError as exc:
        raise CliError(exc.message or exc.code, code=exc.code) from exc
    return manifest.release_id, manifest.source_sha


def _prepare_snapshot_impl(
    *,
    repo_root: Path,
    commit: str,
    release_id: str | None,
    dest: Path | None,
    update_root_candidate: Path | None,
    provenance: str,
    deploy_main_sha: str | None,
) -> tuple[Path, str, str]:
    from backend.hotupdate.preflight import build_auto_release_id
    from backend.hotupdate.snapshot import HotUpdateError, create_snapshot, require_update_root

    commit_sha = _resolve_commit(repo_root, commit)
    if commit_sha is None:
        raise CliError(f"cannot resolve commit {commit!r}", code="HOT_UPDATE_SNAPSHOT_GIT_FAILED")

    if provenance == "main":
        _require_main_provenance(repo_root, commit_sha, deploy_main_sha)

    final_release_id = (release_id or "").strip() or build_auto_release_id(repo_root, commit_sha)
    root_candidate = update_root_candidate if update_root_candidate is not None else (
        dest.parent if dest is not None else None
    )
    try:
        update_root = require_update_root(root_candidate)
    except HotUpdateError as exc:
        raise CliError(exc.message or exc.code, code=exc.code) from exc

    final_dest = dest if dest is not None else update_root / final_release_id
    try:
        manifest = create_snapshot(
            repo_root,
            commit_sha,
            final_dest,
            release_id=final_release_id,
            provenance_mode=provenance,
            update_root=update_root,
        )
    except HotUpdateError as exc:
        raise CliError(exc.message or exc.code, code=exc.code) from exc

    return final_dest.resolve(), manifest.release_id, manifest.source_sha


def _run_db_preflight(dsn: str, repo_root: Path, *, require_clean_git: bool = False) -> dict[str, Any]:
    from scripts.cutover_control import _run_preflight

    loop_factory = getattr(asyncio, "SelectorEventLoop", None)
    coro = _run_preflight(
        dsn=dsn,
        sqlite_path=None,
        repo_root=repo_root,
        require_clean_git=require_clean_git,
        migrations_dir=None,
    )
    if loop_factory is not None:
        with asyncio.Runner(loop_factory=loop_factory) as runner:
            return runner.run(coro)
    return asyncio.run(coro)


def _run_backup(config_file: str) -> None:
    cmd = [sys.executable, "-B", str(ROOT / "scripts" / "backup_pg.py"), "--config-file", config_file, "--label", "predeploy"]
    try:
        result = subprocess.run(
            cmd,
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=300,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CliError(f"predeploy backup failed: {exc}", code="HOT_UPDATE_BACKUP_FAILED") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:300]
        raise CliError(f"predeploy backup failed: {detail}", code="HOT_UPDATE_BACKUP_FAILED")


def _run_gc(client: Any, update_root: Path) -> dict[str, list[str]]:
    if not update_root.is_dir():
        raise CliError(f"update root is not a directory: {update_root}")
    status = _parse_json(_raise_for_response(_request(client, "GET", "/status")))
    refs = status.get("snapshotRefs") or {}
    referenced = {Path(path).resolve() for path in refs}

    deleted: list[str] = []
    kept: list[str] = []
    for candidate in _snapshot_dirs(update_root):
        resolved = candidate.resolve()
        if resolved == update_root or not resolved.is_relative_to(update_root):
            continue
        if resolved in referenced:
            kept.append(str(resolved))
            continue
        try:
            shutil.rmtree(resolved)
        except OSError as exc:
            raise CliError(
                f"failed to delete snapshot {resolved}: {exc}",
                code="HOT_UPDATE_GC_FAILED",
            ) from None
        deleted.append(str(resolved))
    return {"deleted": deleted, "kept": kept}


# --------------------------------------------------------------------------- commands
def _cmd_prepare(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).expanduser().resolve() if args.repo_root else ROOT
    provenance = _resolve_provenance(args)
    commit = args.commit or ("origin/main" if provenance == "main" else "HEAD")
    dest = Path(args.dest).expanduser() if args.dest else None
    update_root_candidate = _resolve_update_root_arg(args, fallback_dest=dest)

    final_dest, _release_id, _source_sha = _prepare_snapshot_impl(
        repo_root=repo_root,
        commit=commit,
        release_id=args.release_id,
        dest=dest,
        update_root_candidate=update_root_candidate,
        provenance=provenance,
        deploy_main_sha=args.deploy_main_sha,
    )
    print(final_dest / "manifest.json")
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    snapshot = Path(args.snapshot).expanduser().resolve()
    release_id, expected_sha = _load_manifest_fields(snapshot)
    with _client(args) as client:
        response = _raise_for_response(
            _request(
                client, "POST", "/update",
                json={
                    "snapshotPath": str(snapshot),
                    "releaseId": release_id,
                    "expectedSha": expected_sha,
                    "validateOnly": True,
                },
            )
        )
        print(json.dumps(_parse_json(response, context=" (validate)"), indent=2, sort_keys=True))
    return 0


def _classify_status(status: dict[str, Any], expected_sha: str, release_id: str) -> str:
    """Return 'active', 'failed' or 'pending' from real host status fields."""
    current = status.get("current") or {}
    validation = status.get("lastValidation") or {}
    matches_request = (
        isinstance(validation, dict)
        and (release_id is None or validation.get("releaseId") == release_id)
        and validation.get("expectedSha") == expected_sha
    )
    if (
        current.get("sourceSha") == expected_sha
        and (release_id is None or current.get("releaseId") == release_id)
        and not (matches_request and validation.get("ok") is False)
    ):
        return "active"
    if matches_request and validation.get("ok") is False:
        return "failed"
    return "pending"


def _poll_until_active(client: Any, expected_sha: str, release_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
    while True:
        status = _parse_json(_raise_for_response(_request(client, "GET", "/status")))
        state = _classify_status(status, expected_sha, release_id)
        if state == "active":
            return status
        if state == "failed":
            validation = status.get("lastValidation") or {}
            code = str(validation.get("code") or "HOT_UPDATE_VALIDATION_FAILED")
            stage = str(validation.get("stage") or "")
            raise CliError(f"apply failed for release {release_id}: {code} {stage}".strip(), code=code)
        if time.monotonic() >= deadline:
            raise CliError(f"timed out waiting for release {release_id} to become active")
        time.sleep(POLL_INTERVAL_SECONDS)


def _cmd_apply(args: argparse.Namespace) -> int:
    snapshot = Path(args.snapshot).expanduser().resolve()
    release_id, expected_sha = _load_manifest_fields(snapshot)
    drain = bool(getattr(args, "drain", False))
    drain_timeout = float(getattr(args, "drain_timeout", DEFAULT_DRAIN_TIMEOUT_SECONDS))
    timeout = max(HTTP_TIMEOUT_SECONDS, drain_timeout + 60.0) if drain else HTTP_TIMEOUT_SECONDS
    payload: dict[str, Any] = {
        "snapshotPath": str(snapshot),
        "releaseId": release_id,
        "expectedSha": expected_sha,
    }
    if drain:
        payload["drain"] = True
        payload["drainTimeoutSeconds"] = drain_timeout
    with _client(args, timeout=timeout) as client:
        _raise_for_response(_request(client, "POST", "/update", json=payload))
        status = _poll_until_active(client, expected_sha, release_id)
        print(json.dumps(status, indent=2, sort_keys=True))
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    with _client(args) as client:
        status = _parse_json(_raise_for_response(_request(client, "GET", "/status")))
        print(json.dumps(status, indent=2, sort_keys=True))
    return 0


def _cmd_auto_check(args: argparse.Namespace) -> int:
    with _client(args, timeout=max(HTTP_TIMEOUT_SECONDS, 120.0)) as client:
        result = _parse_json(_raise_for_response(_request(client, "POST", "/auto-update/check")))
        print(json.dumps(result, indent=2, ensure_ascii=False, sort_keys=True))
    return 0


def _cmd_admission(args: argparse.Namespace) -> int:
    action = args.admission_action
    with _client(args) as client:
        if action == "status":
            response = _request(client, "GET", "/admission/status")
        else:
            if args.expected_epoch is None or not args.expected_source_sha:
                raise CliError("read admission status, then pass its epoch and source SHA")
            if not args.operation_id and not (action == "confirm-observed" and args.expected_phase == "open"):
                raise CliError("pass the observed operation ID (or a new ID when draining)")
            body = {
                "operationId": args.operation_id,
                "expectedEpoch": args.expected_epoch,
                "expectedSourceSha": args.expected_source_sha,
            }
            if action == "confirm-observed":
                if args.expected_phase is None:
                    raise CliError("pass the observed phase")
                body["expectedPhase"] = args.expected_phase
            response = _request(client, "POST", "/admission/" + action, json=body)
        print(json.dumps(_parse_json(_raise_for_response(response)), indent=2, sort_keys=True))
    return 0


def _cmd_rollback(args: argparse.Namespace) -> int:
    drain = bool(getattr(args, "drain", False))
    drain_timeout = float(getattr(args, "drain_timeout", DEFAULT_DRAIN_TIMEOUT_SECONDS))
    timeout = max(HTTP_TIMEOUT_SECONDS, drain_timeout + 60.0) if drain else HTTP_TIMEOUT_SECONDS
    payload: dict[str, Any] = {"generationId": args.generation_id}
    if drain:
        payload["drain"] = True
        payload["drainTimeoutSeconds"] = drain_timeout
    with _client(args, timeout=timeout) as client:
        response = _raise_for_response(_request(client, "POST", "/rollback", json=payload))
        print(json.dumps(_parse_json(response, context=" (rollback)"), indent=2, sort_keys=True))
    return 0


def _snapshot_dirs(update_root: Path) -> list[Path]:
    """Snapshot directories under ``update_root`` (a directory holding manifest.json)."""
    found: list[Path] = []
    stack: list[Path] = [update_root]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        if any(entry.name == "manifest.json" and entry.is_file() for entry in entries):
            found.append(current)
            continue
        for entry in entries:
            if entry.name.startswith("."):
                continue
            candidate = Path(entry.path)
            try:
                if candidate.is_symlink() or candidate.is_junction():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append(candidate)
            except OSError:
                continue
    return sorted(found)


def _cmd_gc(args: argparse.Namespace) -> int:
    update_root_arg = _resolve_update_root_arg(args)
    if update_root_arg is None:
        raise CliError("no update root configured; pass --update-root or --config-file", exit_code=2)
    update_root = update_root_arg.resolve()
    with _client(args) as client:
        result = _run_gc(client, update_root)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    from backend.hotupdate.preflight import analyze_hotupdate_eligibility
    from backend.hotupdate.snapshot import HotUpdateError

    repo_root = Path(args.repo_root).expanduser().resolve() if args.repo_root else ROOT
    provenance = _resolve_provenance(args)
    commit_ref = args.commit or ("origin/main" if provenance == "main" else "HEAD")
    target_sha = _resolve_commit(repo_root, commit_ref)
    if target_sha is None:
        raise CliError(f"cannot resolve commit {commit_ref!r}", code="HOT_UPDATE_SNAPSHOT_GIT_FAILED", exit_code=2)

    if args.from_commit:
        current_sha = _resolve_commit(repo_root, args.from_commit)
        if current_sha is None:
            raise CliError(f"cannot resolve --from-commit {args.from_commit!r}", exit_code=2)
        frontend_managed = True
    else:
        with _client(args) as client:
            status = _parse_json(_raise_for_response(_request(client, "GET", "/status")))
        current_sha = (status.get("current") or {}).get("sourceSha")
        frontend_managed = bool(status.get("frontendManaged", False))

    try:
        report = analyze_hotupdate_eligibility(
            repo_root,
            current_sha,
            target_sha,
            frontend_managed=frontend_managed,
        )
    except HotUpdateError as exc:
        raise CliError(exc.message or exc.code, code=exc.code, exit_code=2) from exc

    dsn = _resolve_dsn(args)
    if not args.skip_preflight and dsn:
        preflight = _run_db_preflight(dsn, repo_root, require_clean_git=bool(args.require_clean_git))
        report["preflight"] = preflight
    print(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True))
    return 0 if report["canHotUpdate"] else 2


def _cmd_deploy(args: argparse.Namespace) -> int:
    from backend.hotupdate.preflight import analyze_hotupdate_eligibility
    from backend.hotupdate.snapshot import HotUpdateError

    repo_root = Path(args.repo_root).expanduser().resolve() if args.repo_root else ROOT
    provenance = _resolve_provenance(args)
    commit_ref = args.commit or ("origin/main" if provenance == "main" else "HEAD")
    target_sha = _resolve_commit(repo_root, commit_ref)
    if target_sha is None:
        raise CliError(f"cannot resolve commit {commit_ref!r}", code="HOT_UPDATE_SNAPSHOT_GIT_FAILED", exit_code=2)

    if provenance == "main":
        _require_main_provenance(repo_root, target_sha, args.deploy_main_sha)

    drain_timeout = float(args.drain_timeout)
    if args.drain and args.no_drain:
        raise CliError("--drain and --no-drain are mutually exclusive", exit_code=2)

    with _client(args) as client:
        status = _parse_json(_raise_for_response(_request(client, "GET", "/status")))
    current_sha = (status.get("current") or {}).get("sourceSha")
    frontend_managed = bool(status.get("frontendManaged", False))
    admission_info = status.get("admission") or {}
    admission_switch_supported = bool(
        isinstance(admission_info, dict) and admission_info.get("releaseSwitchSupported")
    )

    try:
        eligibility = analyze_hotupdate_eligibility(
            repo_root,
            current_sha,
            target_sha,
            frontend_managed=frontend_managed,
        )
    except HotUpdateError as exc:
        raise CliError(exc.message or exc.code, code=exc.code, exit_code=2) from exc

    if eligibility["alreadyUpToDate"] and not args.force:
        print(json.dumps({"ok": True, "action": "noop", **eligibility}, indent=2, ensure_ascii=False, sort_keys=True))
        return 0

    if not eligibility["canHotUpdate"]:
        print(
            json.dumps({"ok": False, "action": "restart-required", **eligibility}, indent=2, ensure_ascii=False, sort_keys=True)
        )
        return 2

    use_drain = bool(args.drain or (admission_switch_supported and not args.no_drain))
    warnings = list(eligibility.get("warnings") or [])

    dsn = _resolve_dsn(args)
    if not args.skip_preflight and dsn:
        preflight = _run_db_preflight(dsn, repo_root, require_clean_git=(provenance == "main"))
        blocking: list[str] = []
        for issue in preflight.get("issues") or []:
            if use_drain and (
                issue.startswith("PG_ACTIVE_RUNS:") or issue.startswith("PG_ACTIVE_PACKAGE_RUNS:")
            ):
                warnings.append(f"deferred active work to admission drain: {issue}")
            else:
                blocking.append(issue)
        if blocking:
            print(
                json.dumps(
                    {"ok": False, "action": "preflight-blocked", "issues": blocking, "preflight": preflight},
                    indent=2,
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            return 2

    config_file = str(getattr(args, "config_file", None) or "").strip()
    if not args.skip_backup and not args.dry_run and config_file:
        _run_backup(config_file)

    dest = Path(args.dest).expanduser() if args.dest else None
    update_root_candidate = _resolve_update_root_arg(args, fallback_dest=dest)
    created_snapshot, release_id, expected_sha = _prepare_snapshot_impl(
        repo_root=repo_root,
        commit=target_sha,
        release_id=args.release_id,
        dest=dest,
        update_root_candidate=update_root_candidate,
        provenance=provenance,
        deploy_main_sha=args.deploy_main_sha,
    )

    timeout = max(HTTP_TIMEOUT_SECONDS, drain_timeout + 60.0) if use_drain else HTTP_TIMEOUT_SECONDS
    with _client(args, timeout=timeout) as client:
        try:
            _raise_for_response(
                _request(
                    client, "POST", "/update",
                    json={
                        "snapshotPath": str(created_snapshot),
                        "releaseId": release_id,
                        "expectedSha": expected_sha,
                        "validateOnly": True,
                    },
                )
            )
        except Exception:
            shutil.rmtree(created_snapshot, ignore_errors=True)
            raise

        if args.dry_run:
            shutil.rmtree(created_snapshot, ignore_errors=True)
            print(
                json.dumps(
                    {
                        "ok": True,
                        "action": "dry-run-validated",
                        "releaseId": release_id,
                        "sourceSha": expected_sha,
                        "wouldRebuildFrontend": eligibility["willRebuildFrontend"],
                        "wouldDrain": use_drain,
                        "warnings": warnings,
                    },
                    indent=2,
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            return 0

        payload: dict[str, Any] = {
            "snapshotPath": str(created_snapshot),
            "releaseId": release_id,
            "expectedSha": expected_sha,
        }
        if use_drain:
            payload["drain"] = True
            payload["drainTimeoutSeconds"] = drain_timeout
        _raise_for_response(_request(client, "POST", "/update", json=payload))
        final_status = _poll_until_active(client, expected_sha, release_id)

        gc_result: dict[str, list[str]] | None = None
        if not args.no_gc and update_root_candidate is not None:
            gc_result = _run_gc(client, update_root_candidate.resolve())

    current = final_status.get("current") or {}
    print(
        json.dumps(
            {
                "ok": True,
                "action": "deployed",
                "releaseId": current.get("releaseId", release_id),
                "sourceSha": current.get("sourceSha", expected_sha),
                "generationId": current.get("generationId"),
                "frontendReleaseId": current.get("frontendReleaseId"),
                "rebuiltFrontend": eligibility["willRebuildFrontend"],
                "usedDrain": use_drain,
                "warnings": warnings,
                "gc": gc_result,
            },
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


# --------------------------------------------------------------------------- parser / entry
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hot_update.py", description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config-file",
        default=os.environ.get("ZANE_CONFIG_FILE", ""),
        help="external JSON config file supplying dataDir/updateRoot/databaseDsn (or ZANE_CONFIG_FILE)",
    )
    common.add_argument(
        "--data-dir", default=None, help="data directory holding runtime/control.json (or ZANE_DATA_DIR)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", parents=[common], help="predict whether a commit can hot-update")
    check.add_argument("--commit", default=None)
    check.add_argument("--from-commit", default=None)
    check.add_argument("--repo-root", default=None)
    check.add_argument("--provenance", choices=("main", "dev"), default=None)
    check.add_argument("--dsn", default=None)
    check.add_argument("--skip-preflight", action="store_true")
    check.add_argument("--require-clean-git", action="store_true")
    check.set_defaults(func=_cmd_check)

    deploy = sub.add_parser("deploy", parents=[common], help="one-click check, backup, prepare, validate, apply, gc")
    deploy.add_argument("--commit", default=None)
    deploy.add_argument("--release-id", default=None)
    deploy.add_argument("--dest", default=None)
    deploy.add_argument("--repo-root", default=None)
    deploy.add_argument("--update-root", default=None)
    deploy.add_argument("--provenance", choices=("main", "dev"), default=None)
    deploy.add_argument("--deploy-main-sha", default=None)
    deploy.add_argument("--dsn", default=None)
    deploy.add_argument("--dry-run", action="store_true")
    deploy.add_argument("--skip-backup", action="store_true")
    deploy.add_argument("--skip-preflight", action="store_true")
    deploy.add_argument("--no-gc", action="store_true")
    deploy.add_argument("--drain", action="store_true")
    deploy.add_argument("--no-drain", action="store_true")
    deploy.add_argument("--drain-timeout", type=float, default=DEFAULT_DRAIN_TIMEOUT_SECONDS)
    deploy.add_argument("--force", action="store_true")
    deploy.set_defaults(func=_cmd_deploy)

    prepare = sub.add_parser("prepare", parents=[common], help="create a managed snapshot")
    prepare.add_argument("--commit", default=None)
    prepare.add_argument("--dest", default=None)
    prepare.add_argument("--release-id", default=None)
    prepare.add_argument("--repo-root", default=None)
    prepare.add_argument("--update-root", default=None)
    prepare.add_argument("--provenance", choices=("main", "dev"), default=None)
    prepare.add_argument("--deploy-main-sha", default=None)
    prepare.set_defaults(func=_cmd_prepare)

    validate = sub.add_parser("validate", parents=[common], help="build and validate a snapshot")
    validate.add_argument("--snapshot", required=True)
    validate.set_defaults(func=_cmd_validate)

    apply_cmd = sub.add_parser("apply", parents=[common], help="promote a snapshot and wait for it")
    apply_cmd.add_argument("--snapshot", required=True)
    apply_cmd.add_argument("--drain", action="store_true")
    apply_cmd.add_argument("--drain-timeout", type=float, default=DEFAULT_DRAIN_TIMEOUT_SECONDS)
    apply_cmd.set_defaults(func=_cmd_apply)

    status = sub.add_parser("status", parents=[common], help="print host status")
    status.set_defaults(func=_cmd_status)

    auto_check = sub.add_parser("auto-check", parents=[common], help="trigger an immediate built-in auto-update check")
    auto_check.set_defaults(func=_cmd_auto_check)

    admission = sub.add_parser("admission", parents=[common], help="inspect or pause/resume the local admission gate")
    admission.add_argument("admission_action", choices=("status", "drain", "seal", "reopen", "confirm-observed"))
    admission.add_argument("--operation-id")
    admission.add_argument("--expected-epoch", type=int)
    admission.add_argument("--expected-source-sha")
    admission.add_argument("--expected-phase", choices=("open", "draining", "sealed"))
    admission.set_defaults(func=_cmd_admission)

    rollback = sub.add_parser("rollback", parents=[common], help="roll back to a retained generation")
    rollback.add_argument("--generation-id", required=True)
    rollback.add_argument("--drain", action="store_true")
    rollback.add_argument("--drain-timeout", type=float, default=DEFAULT_DRAIN_TIMEOUT_SECONDS)
    rollback.set_defaults(func=_cmd_rollback)

    gc = sub.add_parser("gc", parents=[common], help="delete unreferenced snapshots under an update root")
    gc.add_argument("--update-root", default=None)
    gc.set_defaults(func=_cmd_gc)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except CliError as exc:
        prefix = f"{exc.code}: " if exc.code else ""
        print(f"{prefix}{exc.message}", file=sys.stderr)
        return exc.exit_code
    except httpx.RequestError as exc:
        print(
            f"HOT_UPDATE_CONTROL_UNREACHABLE: control plane unreachable: {type(exc).__name__}",
            file=sys.stderr,
        )
        return 1
    except (ValueError, OSError) as exc:
        print(f"HOT_UPDATE_INTERNAL_ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
