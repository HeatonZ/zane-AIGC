"""CLI entrypoint for offline SQLite -> PostgreSQL migration and reconciliation verification."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.migration.sqlite_to_pg import MigrationPreflightError, migrate_sqlite_to_pg, verify_migration


def _run_async(coro):
    loop_factory = getattr(asyncio, "SelectorEventLoop", None)
    if loop_factory is not None:
        with asyncio.Runner(loop_factory=loop_factory) as runner:
            return runner.run(coro)
    return asyncio.run(coro)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Migrate legacy SQLite metadata DB to PostgreSQL 19 and reconcile.")
    parser.add_argument("--sqlite", required=True, help="Path to legacy metadata SQLite database file (opened read-only).")
    parser.add_argument("--dsn", default=os.environ.get("ZANE_DATABASE_DSN", ""), help="PostgreSQL 19 DSN.")
    parser.add_argument("--connections-json", default="", help="Optional legacy connections.json path.")
    parser.add_argument(
        "--allow-stale-inflight",
        action="store_true",
        help="Allow migrating active running/cancelling runs by marking them stale without auto-retrying.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Validate & simulate migration without committing.")
    parser.add_argument("--verify-only", action="store_true", help="Only run full reconciliation against PG.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    dsn = args.dsn.strip()
    if not dsn:
        print(json.dumps({"ok": False, "error": "Missing --dsn or ZANE_DATABASE_DSN"}))
        return 2
    sqlite_path = Path(args.sqlite)
    conn_json = Path(args.connections_json) if args.connections_json.strip() else None

    try:
        if args.verify_only:
            result = _run_async(
                verify_migration(
                    sqlite_path,
                    dsn,
                    allow_stale_inflight=args.allow_stale_inflight,
                    connections_json=conn_json,
                )
            )
        else:
            result = _run_async(
                migrate_sqlite_to_pg(
                    sqlite_path,
                    dsn,
                    allow_stale_inflight=args.allow_stale_inflight,
                    connections_json=conn_json,
                    dry_run=args.dry_run,
                )
            )
    except MigrationPreflightError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1

    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
