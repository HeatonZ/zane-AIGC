"""Regression tests for PostgresCreditRepo batch creation and code lookup."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import unittest

from backend.domains.credits.repo import PostgresCreditRepo, StoredBatch


class _FakeCursor:
    def __init__(self, *, fetchone_queue: list[object], fetchall_queue: list[list[tuple[object, ...]]]) -> None:
        self.executed: list[tuple[str, tuple[object, ...] | None]] = []
        self._fetchone_queue = list(fetchone_queue)
        self._fetchall_queue = list(fetchall_queue)

    async def execute(self, sql: str, params: tuple[object, ...] | None = None) -> None:
        self.executed.append((sql, params))

    async def fetchone(self) -> object:
        if not self._fetchone_queue:
            return None
        return self._fetchone_queue.pop(0)

    async def fetchall(self) -> list[tuple[object, ...]]:
        if not self._fetchall_queue:
            return []
        return self._fetchall_queue.pop(0)


class _FakeDb:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    @asynccontextmanager
    async def write_tx(self):
        yield self._cursor

    @asynccontextmanager
    async def read_only_tx(self):
        yield self._cursor


class PostgresCreditRepoTest(unittest.IsolatedAsyncioTestCase):
    async def test_create_batch_inserts_each_code_wallet_and_ledger_entry(self) -> None:
        now = datetime(2026, 12, 31, 8, 0, 0, tzinfo=timezone.utc)
        batch = StoredBatch(
            batch_id="batch-1",
            name="测试批次",
            face_value_units=100,
            code_count=2,
            package_id="drama_studio",
            expires_at=None,
            created_by="admin-1",
            created_at="2026-12-31T08:00:00Z",
        )
        codes = [
            ("code-1", "hash-1", "AAAA-1111"),
            ("code-2", "hash-2", "BBBB-2222"),
        ]
        cursor = _FakeCursor(
            fetchone_queue=[
                (now,),
                ("batch-1", "测试批次", 100, 2, "drama_studio", None, "admin-1", now),
            ],
            fetchall_queue=[
                [
                    ("code-1", "batch-1", "hash-1", "AAAA-1111", "active", None, None, None, None, None, 0),
                    ("code-2", "batch-1", "hash-2", "BBBB-2222", "active", None, None, None, None, None, 0),
                ]
            ],
        )
        repo = PostgresCreditRepo(_FakeDb(cursor))  # type: ignore[arg-type]

        created, stored_batch, stored_codes = await repo.create_batch(batch, codes)

        self.assertTrue(created)
        self.assertEqual(stored_batch.batch_id, "batch-1")
        self.assertEqual([c.code_id for c in stored_codes], ["code-1", "code-2"])

        code_inserts = [params for sql, params in cursor.executed if "INSERT INTO redeem_codes" in sql]
        self.assertEqual(
            code_inserts,
            [
                ("code-1", "batch-1", "hash-1", "AAAA-1111"),
                ("code-2", "batch-1", "hash-2", "BBBB-2222"),
            ],
        )
        wallet_inserts = [params for sql, params in cursor.executed if "INSERT INTO credit_accounts" in sql]
        self.assertEqual(wallet_inserts, [("card:code-1", 100), ("card:code-2", 100)])
        ledger_inserts = [params for sql, params in cursor.executed if "INSERT INTO credit_entries" in sql]
        self.assertEqual(len(ledger_inserts), 2)
        self.assertEqual(ledger_inserts[0][1], "card:code-1")
        self.assertEqual(ledger_inserts[1][1], "card:code-2")

    async def test_create_batch_duplicate_batch_id_skips_code_inserts(self) -> None:
        now = datetime(2026, 12, 31, 8, 0, 0, tzinfo=timezone.utc)
        batch = StoredBatch(
            batch_id="batch-dup",
            name="重复批次",
            face_value_units=0,
            code_count=1,
            package_id=None,
            expires_at=None,
            created_by="admin-1",
            created_at="2026-12-31T08:00:00Z",
        )
        cursor = _FakeCursor(
            fetchone_queue=[
                None,
                ("batch-dup", "重复批次", 0, 1, None, None, "admin-1", now),
            ],
            fetchall_queue=[
                [("code-1", "batch-dup", "hash-1", "AAAA-1111", "active", None, None, None, None, None, 0)]
            ],
        )
        repo = PostgresCreditRepo(_FakeDb(cursor))  # type: ignore[arg-type]

        created, stored_batch, stored_codes = await repo.create_batch(batch, [("code-1", "hash-1", "AAAA-1111")])

        self.assertFalse(created)
        self.assertEqual(stored_batch.batch_id, "batch-dup")
        self.assertEqual(len(stored_codes), 1)
        self.assertFalse(any("INSERT INTO redeem_codes" in sql for sql, _ in cursor.executed))
        self.assertFalse(any("INSERT INTO credit_accounts" in sql for sql, _ in cursor.executed))

    async def test_get_code_by_id_returns_none_when_missing(self) -> None:
        cursor = _FakeCursor(fetchone_queue=[None], fetchall_queue=[])
        repo = PostgresCreditRepo(_FakeDb(cursor))  # type: ignore[arg-type]

        result = await repo.get_code_by_id("missing-code")

        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
