"""Fast pure unit tests for scripts/backup_pg.py (no real PostgreSQL required)."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import backup_pg  # noqa: E402


class BackupPgUnitTests(unittest.TestCase):
    def test_dsn_to_pg_env_extracts_credentials_without_exposing_to_argv(self) -> None:
        env, dbname = backup_pg.dsn_to_pg_env(
            "postgresql://zane_user:s3cr%40t!@127.0.0.1:5433/zane_drama?sslmode=require&connect_timeout=10",
            base_env={"PATH": os.environ.get("PATH", ""), "PGHOST": "stale-host", "PGPASSWORD": "stale"},
        )
        self.assertEqual(dbname, "zane_drama")
        self.assertEqual(env["PGHOST"], "127.0.0.1")
        self.assertEqual(env["PGPORT"], "5433")
        self.assertEqual(env["PGUSER"], "zane_user")
        self.assertEqual(env["PGPASSWORD"], "s3cr@t!")
        self.assertEqual(env["PGDATABASE"], "zane_drama")
        self.assertEqual(env["PGSSLMODE"], "require")
        self.assertEqual(env["PGCONNECT_TIMEOUT"], "10")

    def test_rejects_paths_inside_source_root(self) -> None:
        with self.assertRaises(backup_pg.BackupError):
            backup_pg.ensure_outside_source_root(ROOT / "backups", name="backup_dir", source_root=ROOT)
        with self.assertRaises(backup_pg.BackupError):
            backup_pg.load_config_defaults(str(ROOT / "package.json"), source_root=ROOT)

    def test_load_config_defaults_reads_bom_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "prod.json"
            cfg.write_text(
                json.dumps(
                    {
                        "databaseDsn": "postgresql://u:p@127.0.0.1:5432/zane",
                        "dataDir": str(Path(tmp) / "data"),
                        "envFile": str(Path(tmp) / "prod.env"),
                    }
                ),
                encoding="utf-8-sig",
            )
            loaded = backup_pg.load_config_defaults(str(cfg), source_root=ROOT)
            self.assertEqual(loaded["databaseDsn"], "postgresql://u:p@127.0.0.1:5432/zane")
            self.assertEqual(loaded["dataDir"], str(Path(tmp) / "data"))
            self.assertEqual(loaded["envFile"], str(Path(tmp) / "prod.env"))

    def test_atomic_backup_writes_verified_dump_and_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup_dir = root / "backups"
            pg_dump = root / "pg_dump.exe"
            pg_restore = root / "pg_restore.exe"
            pg_dump.write_text("stub", encoding="utf-8")
            pg_restore.write_text("stub", encoding="utf-8")

            recorded_cmds: list[list[str]] = []
            recorded_envs: list[dict[str, str]] = []

            def fake_run(cmd, *, env=None, **_kwargs):
                recorded_cmds.append(list(cmd))
                recorded_envs.append(dict(env or {}))
                if Path(cmd[0]) == pg_dump:
                    file_arg = next(arg for arg in cmd if arg.startswith("--file="))
                    tmp_out = Path(file_arg.removeprefix("--file="))
                    tmp_out.write_bytes(b"PGDMP-test-payload")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch("scripts.backup_pg.subprocess.run", side_effect=fake_run):
                receipt = backup_pg.run_backup(
                    dsn="postgresql://user:supersecret@127.0.0.1:5432/zane_drama",
                    backup_dir=backup_dir,
                    label="predeploy",
                    fmt="custom",
                    pg_dump_path=pg_dump,
                    pg_restore_path=pg_restore,
                    keep_count=5,
                    keep_days=7,
                    verify=True,
                    dry_run=False,
                    base_env={},
                    source_root=ROOT,
                )

            self.assertTrue(receipt["ok"])
            self.assertTrue(receipt["verified"])
            final_path = Path(receipt["path"])
            sha_path = Path(receipt["sha256Path"])
            self.assertTrue(final_path.is_file())
            self.assertTrue(sha_path.is_file())
            self.assertEqual(list(backup_dir.glob("*.tmp")), [])
            self.assertEqual(final_path.read_bytes(), b"PGDMP-test-payload")
            expected_sha = hashlib.sha256(b"PGDMP-test-payload").hexdigest()
            self.assertEqual(receipt["sha256"], expected_sha)
            self.assertIn(expected_sha, sha_path.read_text(encoding="utf-8"))
            self.assertEqual(len(recorded_cmds), 2)
            self.assertNotIn("supersecret", " ".join(recorded_cmds[0]))
            self.assertEqual(recorded_envs[0]["PGPASSWORD"], "supersecret")

    def test_failed_pg_dump_removes_tmp_and_redacts_dsn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup_dir = root / "backups"
            pg_dump = root / "pg_dump.exe"
            pg_dump.write_text("stub", encoding="utf-8")

            def fake_run(cmd, **_kwargs):
                file_arg = next(arg for arg in cmd if arg.startswith("--file="))
                Path(file_arg.removeprefix("--file=")).write_bytes(b"partial")
                return subprocess.CompletedProcess(
                    cmd,
                    1,
                    stdout="",
                    stderr="connection to postgresql://user:my_pw@127.0.0.1:5432/zane failed",
                )

            with mock.patch("scripts.backup_pg.subprocess.run", side_effect=fake_run):
                with self.assertRaises(backup_pg.BackupError) as caught:
                    backup_pg.run_backup(
                        dsn="postgresql://user:my_pw@127.0.0.1:5432/zane",
                        backup_dir=backup_dir,
                        label="auto",
                        fmt="custom",
                        pg_dump_path=pg_dump,
                        pg_restore_path=None,
                        keep_count=5,
                        keep_days=7,
                        verify=False,
                        dry_run=False,
                        base_env={},
                        source_root=ROOT,
                    )
            self.assertNotIn("my_pw", str(caught.exception))
            self.assertEqual(list(backup_dir.glob("*")), [])

    def test_prune_old_backups_respects_count_days_and_label(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            backup_dir = Path(tmp)
            now = 2_000_000_000.0
            files_ages = [
                ("auto-db-01.dump", 1),
                ("auto-db-02.dump", 2),
                ("auto-db-03.dump", 20),
                ("auto-db-04.dump", 30),
                ("predeploy-db-01.dump", 60),
            ]
            for name, age_days in files_ages:
                target = backup_dir / name
                target.write_bytes(b"data")
                sidecar = Path(f"{target}.sha256")
                sidecar.write_text("abc\n", encoding="utf-8")
                mtime = now - age_days * 86400.0
                os.utime(target, (mtime, mtime))
                os.utime(sidecar, (mtime, mtime))

            deleted = backup_pg.prune_old_backups(
                backup_dir,
                label="auto",
                ext="dump",
                keep_count=2,
                keep_days=14,
                now_ts=now,
            )
            self.assertEqual(sorted(p.name for p in deleted), ["auto-db-03.dump", "auto-db-04.dump"])
            self.assertTrue((backup_dir / "auto-db-01.dump").is_file())
            self.assertTrue((backup_dir / "auto-db-02.dump").is_file())
            self.assertFalse((backup_dir / "auto-db-03.dump.sha256").exists())
            self.assertFalse((backup_dir / "auto-db-04.dump.sha256").exists())
            # Unrelated label must never be deleted by auto retention.
            self.assertTrue((backup_dir / "predeploy-db-01.dump").is_file())
            self.assertTrue((backup_dir / "predeploy-db-01.dump.sha256").is_file())

    def test_cli_dry_run_outputs_json_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pg_dump = root / "pg_dump.exe"
            pg_dump.write_text("stub", encoding="utf-8")
            cfg = root / "prod.json"
            cfg.write_text(
                json.dumps(
                    {
                        "databaseDsn": "postgresql://u:p@127.0.0.1:5432/zane",
                        "dataDir": str(root / "data"),
                    }
                ),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = backup_pg.main(["--config-file", str(cfg), "--pg-dump", str(pg_dump), "--dry-run"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["ok"])
            self.assertTrue(payload["dryRun"])
            self.assertEqual(payload["database"], "zane")


if __name__ == "__main__":
    unittest.main()
