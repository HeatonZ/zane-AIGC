"""Automated & pre-deploy PostgreSQL backup CLI with atomic writes, verification, and retention."""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

HERE = Path(__file__).resolve().parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from backend.core.errors import redact_error_text  # noqa: E402
from scripts.watch_production_v2 import load_child_environment  # noqa: E402

_LABEL_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_SAFE_DB_RE = re.compile(r"[^A-Za-z0-9_.-]+")


class BackupError(RuntimeError):
    """Structured backup failure whose message is safe to print."""


def ensure_outside_source_root(path: Path, *, name: str, source_root: Path = HERE) -> Path:
    resolved = path.expanduser().resolve()
    src = source_root.resolve()
    if resolved == src or resolved.is_relative_to(src):
        raise BackupError(f"{name} must reside outside source root")
    return resolved


def validate_label(label: str) -> str:
    cleaned = label.strip()
    if not _LABEL_RE.fullmatch(cleaned):
        raise BackupError("label must match [A-Za-z0-9_-]{1,32}")
    return cleaned


def load_config_defaults(config_file: str, *, source_root: Path = HERE) -> dict[str, str]:
    if not config_file.strip():
        return {}
    cfg_path = ensure_outside_source_root(Path(config_file), name="config_file", source_root=source_root)
    if not cfg_path.is_file():
        raise BackupError(f"config_file not found: {cfg_path}")
    try:
        loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise BackupError(f"failed to parse config_file: {exc}") from exc
    if not isinstance(loaded, dict):
        raise BackupError("config_file must contain a JSON object")
    out: dict[str, str] = {}
    for key in ("databaseDsn", "dataDir", "envFile", "pgDump", "pgRestore", "backupDir"):
        val = loaded.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val.strip()
    return out


def dsn_to_pg_env(dsn: str, base_env: dict[str, str] | None = None) -> tuple[dict[str, str], str]:
    """Extract PG* connection env vars from a PostgreSQL URI so secrets stay out of argv."""
    raw = dsn.strip()
    if not raw:
        raise BackupError("database DSN is required (--database-dsn, --config-file, or ZANE_DATABASE_DSN)")
    parsed = urlsplit(raw)
    if parsed.scheme not in ("postgresql", "postgres"):
        raise BackupError("database DSN must use postgresql:// or postgres:// scheme")
    if not parsed.hostname:
        raise BackupError("database DSN is missing host")
    dbname = unquote(parsed.path.lstrip("/"))
    if not dbname:
        raise BackupError("database DSN is missing database name")

    env = dict(base_env if base_env is not None else os.environ)
    # Remove any inherited connection overrides that could silently redirect pg_dump.
    for key in ("PGHOST", "PGPORT", "PGUSER", "PGPASSWORD", "PGDATABASE", "PGSSLMODE", "PGCONNECT_TIMEOUT"):
        env.pop(key, None)

    env["PGHOST"] = parsed.hostname
    if parsed.port is not None:
        env["PGPORT"] = str(parsed.port)
    if parsed.username is not None:
        env["PGUSER"] = unquote(parsed.username)
    if parsed.password is not None:
        env["PGPASSWORD"] = unquote(parsed.password)
    env["PGDATABASE"] = dbname

    query = parse_qs(parsed.query, keep_blank_values=False)
    if "sslmode" in query and query["sslmode"]:
        env["PGSSLMODE"] = query["sslmode"][-1]
    if "connect_timeout" in query and query["connect_timeout"]:
        env["PGCONNECT_TIMEOUT"] = query["connect_timeout"][-1]
    return env, dbname


def find_pg_tool(explicit: str, env_var: str, binary_name: str, *, sibling_of: Path | None = None) -> Path | None:
    exe = f"{binary_name}.exe" if os.name == "nt" and not binary_name.endswith(".exe") else binary_name
    if explicit.strip():
        candidate = Path(explicit.strip()).expanduser()
        return candidate if candidate.is_file() else None
    env_val = os.environ.get(env_var, "").strip()
    if env_val:
        candidate = Path(env_val).expanduser()
        return candidate if candidate.is_file() else None
    if sibling_of is not None:
        sib = sibling_of.parent / exe
        if sib.is_file():
            return sib
    on_path = shutil.which(binary_name) or shutil.which(exe)
    if on_path:
        return Path(on_path)
    if os.name == "nt":
        roots = [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PostgreSQL",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "PostgreSQL",
        ]
        for drive in ("C:", "D:", "E:", "F:"):
            roots.append(Path(f"{drive}\\soft\\PostgreSQL"))
        for root in roots:
            direct = root / "bin" / exe
            if direct.is_file():
                return direct
            if root.is_dir():
                for child in sorted(root.iterdir(), reverse=True):
                    cand = child / "bin" / exe
                    if cand.is_file():
                        return cand
    return None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def prune_old_backups(
    backup_dir: Path,
    *,
    label: str,
    ext: str,
    keep_count: int,
    keep_days: int,
    now_ts: float | None = None,
) -> list[Path]:
    """Delete only `<label>-*.<ext>` backups that exceed both keep_count and keep_days."""
    if keep_count < 0 or keep_days < 0:
        raise BackupError("keep_count and keep_days must be non-negative")
    if not backup_dir.is_dir():
        return []
    now = time.time() if now_ts is None else now_ts
    cutoff = now - (keep_days * 86400.0)
    prefix = f"{label}-"
    suffix = f".{ext}"
    candidates = [
        p for p in backup_dir.iterdir()
        if p.is_file() and p.name.startswith(prefix) and p.name.endswith(suffix) and not p.name.endswith(".tmp")
    ]
    # Sort newest first by (mtime, filename) so retention is deterministic.
    candidates.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    deleted: list[Path] = []
    for index, path in enumerate(candidates):
        if index < keep_count:
            continue
        if keep_days > 0 and path.stat().st_mtime >= cutoff:
            continue
        path.unlink(missing_ok=True)
        sidecar = Path(f"{path}.sha256")
        sidecar.unlink(missing_ok=True)
        deleted.append(path)
    return deleted


def run_backup(
    *,
    dsn: str,
    backup_dir: Path,
    label: str,
    fmt: str,
    pg_dump_path: Path,
    pg_restore_path: Path | None,
    keep_count: int,
    keep_days: int,
    verify: bool,
    dry_run: bool,
    base_env: dict[str, str] | None = None,
    source_root: Path = HERE,
) -> dict[str, Any]:
    started = time.monotonic()
    clean_label = validate_label(label)
    if fmt not in ("custom", "plain"):
        raise BackupError(f"unsupported format: {fmt}")
    resolved_dir = ensure_outside_source_root(backup_dir, name="backup_dir", source_root=source_root)
    pg_env, dbname = dsn_to_pg_env(dsn, base_env=base_env)
    safe_db = _SAFE_DB_RE.sub("_", dbname).strip("._") or "db"
    stamp = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d-%H%M%S")
    ext = "dump" if fmt == "custom" else "sql"
    final_path = resolved_dir / f"{clean_label}-{safe_db}-{stamp}.{ext}"
    tmp_path = resolved_dir / f"{final_path.name}.tmp"

    if dry_run:
        return {
            "ok": True,
            "dryRun": True,
            "label": clean_label,
            "database": dbname,
            "format": fmt,
            "path": str(final_path),
            "pgDump": str(pg_dump_path),
            "pgRestore": str(pg_restore_path) if pg_restore_path else None,
            "keepCount": keep_count,
            "keepDays": keep_days,
        }

    resolved_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(pg_dump_path),
        f"--format={fmt}",
        "--no-owner",
        "--no-privileges",
        f"--file={tmp_path}",
    ]
    if fmt == "custom":
        cmd.append("--compress=6")

    try:
        proc = subprocess.run(
            cmd,
            env=pg_env,
            capture_output=True,
            text=True,
            timeout=1800,
            check=False,
        )
        if proc.returncode != 0:
            detail = redact_error_text((proc.stderr or proc.stdout or "").strip())
            raise BackupError(f"pg_dump failed (exit {proc.returncode}): {detail or 'no output'}")
        if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            raise BackupError("pg_dump produced an empty or missing backup file")

        verified = False
        if verify and fmt == "custom" and pg_restore_path is not None:
            vproc = subprocess.run(
                [str(pg_restore_path), "--list", str(tmp_path)],
                env=pg_env,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if vproc.returncode != 0:
                detail = redact_error_text((vproc.stderr or vproc.stdout or "").strip())
                raise BackupError(f"pg_restore --list verification failed: {detail or 'no output'}")
            verified = True

        digest = _sha256_file(tmp_path)
        size_bytes = tmp_path.stat().st_size
        os.replace(tmp_path, final_path)
        sha_path = Path(f"{final_path}.sha256")
        sha_path.write_text(f"{digest}  {final_path.name}\n", encoding="utf-8")
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    pruned = prune_old_backups(
        resolved_dir,
        label=clean_label,
        ext=ext,
        keep_count=keep_count,
        keep_days=keep_days,
    )
    return {
        "ok": True,
        "label": clean_label,
        "database": dbname,
        "format": fmt,
        "path": str(final_path),
        "sha256Path": str(sha_path),
        "sizeBytes": size_bytes,
        "sha256": digest,
        "verified": verified,
        "prunedCount": len(pruned),
        "durationMs": round((time.monotonic() - started) * 1000.0, 1),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Create and verify a PostgreSQL backup outside the source tree.")
    parser.add_argument("--config-file", default="", help="External JSON config file (e.g. watch_production_v2 config)")
    parser.add_argument("--env-file", default="", help="Optional external KEY=value env file")
    parser.add_argument("--database-dsn", default="", help="PostgreSQL DSN (fallback: config databaseDsn or ZANE_DATABASE_DSN)")
    parser.add_argument("--backup-dir", default="", help="Output directory outside source root (default: <dataDir>/backups/auto)")
    parser.add_argument("--label", default="auto", help="Filename prefix label, e.g. auto or predeploy")
    parser.add_argument("--format", choices=("custom", "plain"), default="custom", help="pg_dump format (default: custom)")
    parser.add_argument("--pg-dump", default="", help="Explicit path to pg_dump executable")
    parser.add_argument("--pg-restore", default="", help="Explicit path to pg_restore executable")
    parser.add_argument("--keep-count", type=int, default=14, help="Minimum newest backups to keep per label (default: 14)")
    parser.add_argument("--keep-days", type=int, default=14, help="Minimum days to retain per label (default: 14)")
    parser.add_argument("--no-verify", action="store_true", help="Skip pg_restore --list verification")
    parser.add_argument("--dry-run", action="store_true", help="Validate inputs and print planned receipt without dumping")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config_defaults(args.config_file) if args.config_file else {}
        env_file = args.env_file.strip() or cfg.get("envFile", "")
        child_env = load_child_environment(env_file, dict(os.environ)) if env_file else dict(os.environ)
        dsn = args.database_dsn.strip() or cfg.get("databaseDsn", "") or child_env.get("ZANE_DATABASE_DSN", "")

        backup_dir_raw = args.backup_dir.strip() or cfg.get("backupDir", "")
        if not backup_dir_raw:
            data_dir_raw = cfg.get("dataDir", "").strip() or child_env.get("ZANE_DATA_DIR", "").strip()
            if not data_dir_raw:
                raise BackupError("backup directory is required (--backup-dir or --config-file with dataDir)")
            backup_dir_raw = str(Path(data_dir_raw).expanduser() / "backups" / "auto")

        pg_dump = find_pg_tool(args.pg_dump or cfg.get("pgDump", ""), "ZANE_PG_DUMP", "pg_dump")
        if pg_dump is None:
            raise BackupError("pg_dump executable not found (pass --pg-dump or set ZANE_PG_DUMP)")
        pg_restore = find_pg_tool(
            args.pg_restore or cfg.get("pgRestore", ""),
            "ZANE_PG_RESTORE",
            "pg_restore",
            sibling_of=pg_dump,
        )

        receipt = run_backup(
            dsn=dsn,
            backup_dir=Path(backup_dir_raw),
            label=args.label,
            fmt=args.format,
            pg_dump_path=pg_dump,
            pg_restore_path=pg_restore,
            keep_count=args.keep_count,
            keep_days=args.keep_days,
            verify=not args.no_verify,
            dry_run=args.dry_run,
            base_env=child_env,
        )
        print(json.dumps(receipt, ensure_ascii=False))
        return 0
    except (BackupError, ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": redact_error_text(str(exc))}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
