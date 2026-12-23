"""Operator CLI for backend hot updates.

Subcommands map onto the loopback control plane plus local snapshot creation:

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
import httpx
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Tuned small so the polling loop reacts quickly; tests patch these.
POLL_INTERVAL_SECONDS = 0.5
POLL_TIMEOUT_SECONDS = 60.0
HTTP_TIMEOUT_SECONDS = 30.0
GIT_TIMEOUT_SECONDS = 30


class CliError(Exception):
    """A CLI failure with an optional stable error code and process exit code."""

    def __init__(self, message: str, *, code: str = "", exit_code: int = 1) -> None:
        self.code = code
        self.message = message
        self.exit_code = exit_code
        super().__init__(message)


# --------------------------------------------------------------------------- control plane
def _resolve_data_dir(args: argparse.Namespace) -> Path:
    raw = getattr(args, "data_dir", None) or os.environ.get("ZANE_DATA_DIR")
    if not raw:
        raise CliError("no data directory configured; pass --data-dir or set ZANE_DATA_DIR")
    return Path(raw).expanduser()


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


def _client(args: argparse.Namespace) -> Any:
    """Build an authenticated httpx client; callers use it as a context manager."""
    port, token = _read_control(_resolve_data_dir(args))
    return httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=HTTP_TIMEOUT_SECONDS,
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
    except ValueError as exc:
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


# --------------------------------------------------------------------------- commands
def _cmd_prepare(args: argparse.Namespace) -> int:
    from backend.hotupdate.snapshot import (
        HotUpdateError,
        create_snapshot,
        require_update_root,
    )

    repo_root = Path(args.repo_root).expanduser().resolve() if args.repo_root else ROOT
    dest = Path(args.dest).expanduser()
    # Always operate under a non-null managed root: default it to the destination's
    # parent so staging and the snapshot itself stay inside one managed tree.
    root_candidate = Path(args.update_root).expanduser() if args.update_root else dest.parent
    try:
        update_root = require_update_root(root_candidate)
    except HotUpdateError as exc:
        raise CliError(exc.message or exc.code, code=exc.code) from exc

    if args.provenance == "main":
        _require_main_provenance(repo_root, args.commit, args.deploy_main_sha)

    try:
        manifest = create_snapshot(
            repo_root,
            args.commit,
            dest,
            release_id=args.release_id,
            provenance_mode=args.provenance,
            update_root=update_root,
        )
    except HotUpdateError as exc:
        raise CliError(exc.message or exc.code, code=exc.code) from exc

    manifest_path = dest.resolve() / "manifest.json"
    print(manifest_path)
    return 0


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
    """Return 'active', 'failed' or 'pending' from real host status fields.

    Active: ``current.sourceSha`` (and releaseId when present) reflect the request.
    Failed: ``lastValidation.ok`` is False for this exact release/expected SHA.
    Anything else is still pending.
    """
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
    with _client(args) as client:
        _raise_for_response(
            _request(
                client, "POST", "/update",
                json={
                    "snapshotPath": str(snapshot),
                    "releaseId": release_id,
                    "expectedSha": expected_sha,
                },
            )
        )
        status = _poll_until_active(client, expected_sha, release_id)
        print(json.dumps(status, indent=2, sort_keys=True))
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    with _client(args) as client:
        status = _parse_json(_raise_for_response(_request(client, "GET", "/status")))
        print(json.dumps(status, indent=2, sort_keys=True))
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
            body = {"operationId": args.operation_id, "expectedEpoch": args.expected_epoch,
                    "expectedSourceSha": args.expected_source_sha}
            if action == "confirm-observed":
                if args.expected_phase is None:
                    raise CliError("pass the observed phase")
                body["expectedPhase"] = args.expected_phase
            response = _request(client, "POST", "/admission/" + action, json=body)
        print(json.dumps(_parse_json(_raise_for_response(response)), indent=2, sort_keys=True))
    return 0




def _cmd_rollback(args: argparse.Namespace) -> int:
    with _client(args) as client:
        response = _raise_for_response(
            _request(client, "POST", "/rollback", json={"generationId": args.generation_id})
        )
        print(json.dumps(_parse_json(response, context=" (rollback)"), indent=2, sort_keys=True))
    return 0


def _snapshot_dirs(update_root: Path) -> list[Path]:
    """Snapshot directories under ``update_root`` (a directory holding manifest.json).

    The walk never descends into a snapshot, a symlink or a junction, and skips any
    path component beginning with '.', so staging/verified temp trees and anything
    that resolves outside the managed root are never treated as deletable snapshots.
    """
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
            continue  # do not descend into a snapshot's own content
        for entry in entries:
            if entry.name.startswith("."):
                continue
            candidate = Path(entry.path)
            try:
                if candidate.is_symlink() or candidate.is_junction():
                    continue  # never follow or delete links that may escape the root
                if entry.is_dir(follow_symlinks=False):
                    stack.append(candidate)
            except OSError:
                continue
    return sorted(found)


def _cmd_gc(args: argparse.Namespace) -> int:
    update_root = Path(args.update_root).expanduser().resolve()
    if not update_root.is_dir():
        raise CliError(f"update root is not a directory: {update_root}")

    with _client(args) as client:
        status = _parse_json(_raise_for_response(_request(client, "GET", "/status")))
    refs = status.get("snapshotRefs") or {}
    referenced = {Path(path).resolve() for path in refs}

    deleted: list[str] = []
    kept: list[str] = []
    for candidate in _snapshot_dirs(update_root):
        resolved = candidate.resolve()
        # Never delete outside the managed root (guards junctions/symlinks and bad refs).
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

    print(json.dumps({"deleted": deleted, "kept": kept}, indent=2, sort_keys=True))
    return 0


# --------------------------------------------------------------------------- parser / entry
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hot_update.py", description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--data-dir", default=None, help="data directory holding runtime/control.json (or ZANE_DATA_DIR)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    prepare = sub.add_parser("prepare", parents=[common], help="create a managed snapshot")
    prepare.add_argument("--commit", required=True)
    prepare.add_argument("--dest", required=True)
    prepare.add_argument("--release-id", required=True)
    prepare.add_argument("--repo-root", default=None)
    prepare.add_argument("--update-root", default=None)
    prepare.add_argument("--provenance", choices=("main", "dev"), default="dev")
    prepare.add_argument("--deploy-main-sha", default=None)
    prepare.set_defaults(func=_cmd_prepare)

    validate = sub.add_parser("validate", parents=[common], help="build and validate a snapshot")
    validate.add_argument("--snapshot", required=True)
    validate.set_defaults(func=_cmd_validate)

    apply_cmd = sub.add_parser("apply", parents=[common], help="promote a snapshot and wait for it")
    apply_cmd.add_argument("--snapshot", required=True)
    apply_cmd.set_defaults(func=_cmd_apply)

    status = sub.add_parser("status", parents=[common], help="print host status")
    status.set_defaults(func=_cmd_status)

    admission = sub.add_parser("admission", parents=[common], help="inspect or pause/resume the local admission gate")
    admission.add_argument("admission_action", choices=("status", "drain", "seal", "reopen", "confirm-observed"))
    admission.add_argument("--operation-id")
    admission.add_argument("--expected-epoch", type=int)
    admission.add_argument("--expected-source-sha")
    admission.add_argument("--expected-phase", choices=("open", "draining", "sealed"))
    admission.set_defaults(func=_cmd_admission)


    rollback = sub.add_parser("rollback", parents=[common], help="roll back to a retained generation")
    rollback.add_argument("--generation-id", required=True)
    rollback.set_defaults(func=_cmd_rollback)

    gc = sub.add_parser("gc", parents=[common], help="delete unreferenced snapshots under an update root")
    gc.add_argument("--update-root", required=True)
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
        # Safety net for transport errors that escaped a command boundary.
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
