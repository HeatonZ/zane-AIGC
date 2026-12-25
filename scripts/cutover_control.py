"""Read-only cutover preflight and rollback schema-compatibility guard CLI."""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.core.db import Database
from backend.migration.sqlite_to_pg import inspect_sqlite_source, open_sqlite_readonly
from backend.migrations.runner import (
    IncompatibleSchemaError,
    MigrationChecksumError,
    check_schema_compatibility,
)


def _run_async(coro):
    loop_factory = getattr(asyncio, "SelectorEventLoop", None)
    if loop_factory is not None:
        with asyncio.Runner(loop_factory=loop_factory) as runner:
            return runner.run(coro)
    return asyncio.run(coro)


def _git_info(repo_root: Path) -> tuple[str | None, bool | None]:
    head_proc = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    status_proc = subprocess.run(
        ["git", "-C", str(repo_root), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
    )
    head = head_proc.stdout.strip() if head_proc.returncode == 0 else None
    clean = (status_proc.stdout.strip() == "") if status_proc.returncode == 0 else None
    return head, clean


async def _fetch_applied_versions(dsn: str) -> dict[int, str]:
    db = Database(dsn, min_size=1, max_size=2)
    await db.open()
    try:
        async with db.read_only_tx() as cur:
            await cur.execute("SELECT to_regclass('public.schema_migrations')")
            reg = (await cur.fetchone())[0]
            if reg is None:
                return {}
            await cur.execute("SELECT version, checksum FROM schema_migrations ORDER BY version ASC")
            return {int(r[0]): str(r[1]) for r in await cur.fetchall()}
    finally:
        await db.close()


@dataclass(frozen=True, slots=True)
class _PgDrainObservation:
    runs: dict[str, int] | None = None
    packages: dict[str, int] | None = None
    reason: str | None = None
    missing_tables: tuple[str, ...] = ()

    def issues(self) -> list[str]:
        issues: list[str] = []
        if self.reason is not None:
            issues.append(f"PG_DRAIN_UNKNOWN:{self.reason}")
        if self.runs:
            issues.append(f"PG_ACTIVE_RUNS:{self.runs}")
        if self.packages:
            issues.append(f"PG_ACTIVE_PACKAGE_RUNS:{self.packages}")
        return issues

    def report(self) -> dict[str, Any]:
        return {
            "kind": "read_only_snapshot",
            "admissionFenced": False,
            "status": "unknown" if self.reason is not None else (
                "busy" if self.runs or self.packages else "no_nonterminal_rows_observed"
            ),
            "reason": self.reason,
            "missingTables": list(self.missing_tables),
        }


async def _observe_pg_drain(cur: Any) -> _PgDrainObservation:
    tables = ("runs", "code_package_runs")
    await cur.execute("SELECT to_regclass('public.runs'), to_regclass('public.code_package_runs')")
    registry = await cur.fetchone()
    missing = tuple(table for table, present in zip(tables, registry, strict=True) if present is None)
    if missing:
        return _PgDrainObservation(reason="missing_tables", missing_tables=missing)

    # One statement is essential: two READ COMMITTED queries could each see zero
    # at different moments during a parent/child handoff. This observes durable
    # rows only; in-process preparation and new admissions are not fenced.
    await cur.execute(
        """
        SELECT 'workflow' AS work_kind,
               CASE WHEN status IN ('queued', 'running', 'cancelling', 'waiting')
                    THEN status ELSE 'unknown' END AS bucket,
               COUNT(*)
        FROM public.runs
        WHERE status IS NULL OR status NOT IN ('completed', 'failed', 'cancelled', 'stale')
        GROUP BY 2
        UNION ALL
        SELECT 'package',
               CASE WHEN status = 'running' THEN status ELSE 'unknown' END,
               COUNT(*)
        FROM public.code_package_runs
        WHERE status IS NULL OR status NOT IN ('completed', 'failed')
        GROUP BY 2
        """
    )
    counts: dict[str, dict[str, int]] = {"workflow": {}, "package": {}}
    for kind, status, count in await cur.fetchall():
        counts[kind][status] = count
    runs, packages = counts["workflow"], counts["package"]
    reason = "unrecognized_status" if "unknown" in runs or "unknown" in packages else None
    return _PgDrainObservation(runs=runs, packages=packages, reason=reason)


async def _run_preflight(
    *,
    dsn: str,
    sqlite_path: Path | None,
    repo_root: Path,
    require_clean_git: bool,
    migrations_dir: Path | None,
) -> dict[str, Any]:
    issues: list[str] = []
    git_head, git_clean = _git_info(repo_root)
    if git_head is None:
        issues.append("GIT_HEAD_UNAVAILABLE")
    if require_clean_git and git_clean is not True:
        issues.append("GIT_WORKTREE_DIRTY")

    applied: dict[int, str] = {}
    observation = _PgDrainObservation(reason="read_failed")
    db = Database(dsn, min_size=1, max_size=2)
    try:
        await db.open()
        async with db.read_only_tx() as cur:
            await cur.execute("SELECT to_regclass('public.schema_migrations')")
            if (await cur.fetchone())[0] is None:
                issues.append("SCHEMA_UNINITIALIZED")
            else:
                await cur.execute("SELECT version, checksum FROM schema_migrations ORDER BY version ASC")
                applied = {int(r[0]): str(r[1]) for r in await cur.fetchall()}
                try:
                    pending = check_schema_compatibility(applied, migrations_dir)
                    if pending:
                        issues.append(f"PENDING_MIGRATIONS:{[m.version for m in pending]}")
                except IncompatibleSchemaError as exc:
                    issues.append(f"INCOMPATIBLE_SCHEMA:{exc}")
                except MigrationChecksumError as exc:
                    issues.append(f"CHECKSUM_MISMATCH:{exc}")

            observation = await _observe_pg_drain(cur)
    except Exception:
        # An unavailable or aborted read does not authorize cutover. Do not
        # echo database driver messages that can contain connection details.
        observation = _PgDrainObservation(reason="read_failed")
    finally:
        try:
            await db.close()
        except Exception:
            observation = _PgDrainObservation(reason="read_failed")
    issues.extend(observation.issues())

    sqlite_inflight: list[dict[str, Any]] = []
    sqlite_pending_fin = 0
    if sqlite_path is not None:
        conn = open_sqlite_readonly(sqlite_path)
        try:
            src = inspect_sqlite_source(conn)
            sqlite_inflight = list(src["activeInflightRuns"])
            sqlite_pending_fin = int(src["pendingCreditFinalizations"])
            if sqlite_inflight:
                issues.append(f"SQLITE_ACTIVE_INFLIGHT:{len(sqlite_inflight)}")
            if sqlite_pending_fin > 0:
                issues.append(f"SQLITE_PENDING_FINALIZATIONS:{sqlite_pending_fin}")
        finally:
            conn.close()

    return {
        "ok": len(issues) == 0,
        "gitHead": git_head,
        "gitClean": git_clean,
        "schemaVersions": sorted(applied.keys()),
        "pgActiveRuns": observation.runs,
        "pgActivePackageRuns": observation.packages,
        "pgDrainObservation": observation.report(),
        "sqliteInflightCount": len(sqlite_inflight),
        "sqlitePendingCreditFinalizations": sqlite_pending_fin,
        "issues": issues,
    }


async def _run_rollback_check(*, dsn: str, target_migrations_dir: Path) -> dict[str, Any]:
    applied = await _fetch_applied_versions(dsn)
    try:
        pending = check_schema_compatibility(applied, target_migrations_dir)
        return {
            "ok": True,
            "appliedVersions": sorted(applied.keys()),
            "pendingInTarget": [m.version for m in pending],
        }
    except IncompatibleSchemaError as exc:
        return {
            "ok": False,
            "errorCode": "INCOMPATIBLE_SCHEMA",
            "appliedVersions": sorted(applied.keys()),
            "message": str(exc),
        }
    except MigrationChecksumError as exc:
        return {
            "ok": False,
            "errorCode": "CHECKSUM_MISMATCH",
            "appliedVersions": sorted(applied.keys()),
            "message": str(exc),
        }


def _load_config_dsn(config_file: str, *, source_root: Path = ROOT) -> str:
    if not config_file.strip():
        return ""
    from scripts.watch_production_v2 import load_child_environment

    cfg_path = Path(config_file).expanduser().resolve()
    src = source_root.resolve()
    if cfg_path == src or cfg_path.is_relative_to(src):
        raise ValueError("config_file must reside outside source root")
    if not cfg_path.is_file():
        raise ValueError(f"config_file not found: {cfg_path}")
    loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    if not isinstance(loaded, dict):
        raise ValueError("config_file must contain a JSON object")
    dsn = loaded.get("databaseDsn")
    if isinstance(dsn, str) and dsn.strip():
        return dsn.strip()
    env_file = loaded.get("envFile")
    if isinstance(env_file, str) and env_file.strip():
        env = load_child_environment(env_file.strip(), dict(os.environ))
        return env.get("ZANE_DATABASE_DSN", "").strip()
    return ""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Cutover and rollback verification CLI for backend v2.")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config-file",
        default=os.environ.get("ZANE_CONFIG_FILE", ""),
        help="Optional external JSON config file supplying databaseDsn/envFile (or ZANE_CONFIG_FILE)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    pre = sub.add_parser(
        "preflight", parents=[common],
        help="Read Git, schema, workflow and package work; does not stop admissions.",
    )
    pre.add_argument("--dsn", default=os.environ.get("ZANE_DATABASE_DSN", ""))
    pre.add_argument("--sqlite", default="")
    pre.add_argument("--repo-root", default=str(ROOT))
    pre.add_argument("--require-clean-git", action="store_true")
    pre.add_argument("--migrations-dir", default="")

    rb = sub.add_parser(
        "rollback-check", parents=[common],
        help="Verify whether DB schema versions allow rolling back to target release.",
    )
    rb.add_argument("--dsn", default=os.environ.get("ZANE_DATABASE_DSN", ""))
    rb.add_argument("--target-migrations-dir", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    dsn = args.dsn.strip()
    if not dsn and args.config_file.strip():
        try:
            dsn = _load_config_dsn(args.config_file)
        except (OSError, UnicodeError, ValueError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 2
    if not dsn:
        print(json.dumps({"ok": False, "error": "Missing --dsn, --config-file, or ZANE_DATABASE_DSN"}))
        return 2

    if args.command == "preflight":
        out = _run_async(
            _run_preflight(
                dsn=dsn,
                sqlite_path=Path(args.sqlite) if args.sqlite.strip() else None,
                repo_root=Path(args.repo_root),
                require_clean_git=bool(args.require_clean_git),
                migrations_dir=Path(args.migrations_dir) if args.migrations_dir.strip() else None,
            )
        )
        print(json.dumps(out, ensure_ascii=False))
        return 0 if out["ok"] else 2

    out = _run_async(
        _run_rollback_check(
            dsn=dsn,
            target_migrations_dir=Path(args.target_migrations_dir),
        )
    )
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
