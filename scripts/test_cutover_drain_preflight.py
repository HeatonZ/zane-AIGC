"""Exercise read-only cutover reporting without connecting to a service."""
from __future__ import annotations

from contextlib import asynccontextmanager, redirect_stdout
import io
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from scripts import cutover_control


class _FixtureDatabase:
    """Execute the aggregate SQL over isolated fixtures; emulate only to_regclass."""

    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("ATTACH DATABASE ':memory:' AS public")
        self.conn.create_function("to_regclass", 1, self._regclass)
        self.conn.executescript("""
            CREATE TABLE public.schema_migrations (version INTEGER, checksum TEXT);
            INSERT INTO public.schema_migrations VALUES (1, 'fixture-checksum');
            CREATE TABLE public.runs (status TEXT, project_key TEXT, owner_user_id TEXT);
            CREATE TABLE public.code_package_runs (status TEXT);
        """)
        self.reads: list[str] = []
        self._result: sqlite3.Cursor | None = None
        self.fail_open = False
        self.fail_observation = False
        self.closed = False

    def _regclass(self, name: str) -> str | None:
        table = name.rsplit(".", 1)[1]
        row = self.conn.execute("SELECT name FROM public.sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
        return name if row is not None else None

    async def open(self) -> None:
        if self.fail_open:
            raise OSError("fixture-secret connection detail")

    async def close(self) -> None:
        self.closed = True

    @asynccontextmanager
    async def read_only_tx(self):
        yield self

    async def execute(self, query: str) -> None:
        self.reads.append(query)
        if not query.lstrip().startswith("SELECT"):
            raise AssertionError("preflight must not execute writes")
        if self.fail_observation and "UNION ALL" in query:
            raise OSError("fixture-secret SELECT error")
        self._result = self.conn.execute(query)

    async def fetchone(self):
        assert self._result is not None
        return self._result.fetchone()

    async def fetchall(self):
        assert self._result is not None
        return self._result.fetchall()

    def workflow(self, status: str | None, project: str = "a", owner: str = "one") -> None:
        self.conn.execute("INSERT INTO public.runs VALUES (?, ?, ?)", (status, project, owner))

    def package(self, status: str | None) -> None:
        self.conn.execute("INSERT INTO public.code_package_runs VALUES (?)", (status,))


class CutoverDrainPreflightTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.db = _FixtureDatabase()
        self.addCleanup(self.db.conn.close)
        git = patch.object(cutover_control, "_git_info", return_value=("frozen-head", True))
        migrations = patch.object(cutover_control, "check_schema_compatibility", return_value=[])
        database = patch.object(cutover_control, "Database", return_value=self.db)
        for mock in (git, migrations, database):
            mock.start()
            self.addCleanup(mock.stop)

    async def observe(self):
        result = await cutover_control._run_preflight(
            dsn="synthetic-only", sqlite_path=None, repo_root=Path("."), require_clean_git=True, migrations_dir=None,
        )
        self.assertFalse(result["pgDrainObservation"]["admissionFenced"])
        self.assertEqual(result["pgDrainObservation"]["kind"], "read_only_snapshot")
        self.assertTrue(self.db.closed)
        return result

    def assert_single_aggregate(self) -> None:
        queries = [q for q in self.db.reads if "COUNT(*)" in q]
        self.assertEqual(len(queries), 1)
        for marker in ("FROM public.runs", "UNION ALL", "FROM public.code_package_runs"):
            self.assertIn(marker, queries[0])

    async def test_terminal_rows_are_not_confused_with_admission_fence(self):
        for state in ("completed", "failed", "cancelled", "stale"):
            self.db.workflow(state)
        for state in ("completed", "failed"):
            self.db.package(state)
        result = await self.observe()
        self.assertTrue(result["ok"])
        self.assertEqual(result["pgActiveRuns"], {})
        self.assertEqual(result["pgActivePackageRuns"], {})
        self.assertEqual(result["pgDrainObservation"]["status"], "no_nonterminal_rows_observed")
        self.assert_single_aggregate()

    async def test_all_unfinished_workflows_are_counted_across_projects_and_owners(self):
        for state in ("queued", "running", "cancelling", "waiting"):
            self.db.workflow(state)
        self.db.workflow("waiting", project="b", owner="two")
        self.db.package("completed")
        result = await self.observe()
        self.assertFalse(result["ok"])
        self.assertEqual(result["pgActiveRuns"], {"queued": 1, "running": 1, "cancelling": 1, "waiting": 2})
        self.assertEqual(result["pgActivePackageRuns"], {})
        self.assertEqual(result["pgDrainObservation"]["status"], "busy")
        self.assertTrue(any(issue.startswith("PG_ACTIVE_RUNS:") for issue in result["issues"]))
        self.assert_single_aggregate()

    async def test_running_parent_blocks_even_after_its_child_is_terminal(self):
        self.db.workflow("completed")
        self.db.package("running")
        result = await self.observe()
        self.assertFalse(result["ok"])
        self.assertEqual(result["pgActiveRuns"], {})
        self.assertEqual(result["pgActivePackageRuns"], {"running": 1})
        self.assertEqual(result["pgDrainObservation"]["status"], "busy")
        self.assertTrue(any(issue.startswith("PG_ACTIVE_PACKAGE_RUNS:") for issue in result["issues"]))
        self.assert_single_aggregate()

    async def test_unknown_states_are_blocking_and_original_values_are_not_returned(self):
        self.db.workflow("fixture-private-status")
        self.db.workflow(None)
        self.db.package("running")
        self.db.package("fixture-private-status")
        self.db.package(None)
        result = await self.observe()
        self.assertFalse(result["ok"])
        self.assertEqual(result["pgDrainObservation"]["status"], "unknown")
        self.assertEqual(result["pgDrainObservation"]["reason"], "unrecognized_status")
        self.assertEqual(result["pgActiveRuns"], {"unknown": 2})
        self.assertEqual(result["pgActivePackageRuns"], {"running": 1, "unknown": 2})
        self.assertNotIn("fixture-private-status", json.dumps(result))
        self.assert_single_aggregate()

    async def test_missing_package_table_has_null_counts_not_zero(self):
        self.db.conn.execute("DROP TABLE public.code_package_runs")
        result = await self.observe()
        self.assertFalse(result["ok"])
        self.assertEqual(result["pgDrainObservation"]["status"], "unknown")
        self.assertEqual(result["pgDrainObservation"]["missingTables"], ["code_package_runs"])
        self.assertIsNone(result["pgActiveRuns"])
        self.assertIsNone(result["pgActivePackageRuns"])
        self.assertIn("PG_DRAIN_UNKNOWN:missing_tables", result["issues"])
        self.assertFalse(any("UNION ALL" in query for query in self.db.reads))

    async def test_missing_workflow_table_blocks_even_if_package_table_is_readable(self):
        self.db.conn.execute("DROP TABLE public.runs")
        self.db.package("running")
        result = await self.observe()
        self.assertFalse(result["ok"])
        self.assertEqual(result["pgDrainObservation"]["missingTables"], ["runs"])
        self.assertIsNone(result["pgActiveRuns"])
        self.assertIsNone(result["pgActivePackageRuns"])

    async def test_query_failure_cannot_look_like_idle_or_disclose_db_details(self):
        self.db.fail_observation = True
        result = await self.observe()
        self.assertFalse(result["ok"])
        self.assertEqual(result["pgDrainObservation"]["status"], "unknown")
        self.assertEqual(result["pgDrainObservation"]["reason"], "read_failed")
        self.assertIsNone(result["pgActiveRuns"])
        self.assertIsNone(result["pgActivePackageRuns"])
        self.assertNotIn("fixture-secret", json.dumps(result))

    async def test_existing_uninitialized_schema_blocker_is_preserved(self):
        self.db.conn.execute("DROP TABLE public.schema_migrations")
        result = await self.observe()
        self.assertFalse(result["ok"])
        self.assertIn("SCHEMA_UNINITIALIZED", result["issues"])
        self.assertEqual(result["pgDrainObservation"]["status"], "no_nonterminal_rows_observed")

    def test_preflight_cli_returns_machine_readable_failure_when_database_cannot_open(self):
        self.db.fail_open = True
        with redirect_stdout(io.StringIO()) as stdout:
            exit_code = cutover_control.main(["preflight", "--dsn", "synthetic-only"])
        result = json.loads(stdout.getvalue())
        self.assertEqual(exit_code, 2)
        self.assertFalse(result["ok"])
        self.assertEqual(result["pgDrainObservation"]["status"], "unknown")
        self.assertIsNone(result["pgActivePackageRuns"])
        self.assertNotIn("fixture-secret", stdout.getvalue())
        self.assertTrue(self.db.closed)


if __name__ == "__main__":
    unittest.main()
