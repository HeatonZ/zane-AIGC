"""Tests for event-driven run wakeups, connection-level PG timeouts, and dual-pool config."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import time
import unittest
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

from backend.core.config import BackendSettings
from backend.core.db import Database
from backend.domains.runs.service import RunService
from backend.engine.dispatcher import RunDispatcher, RunTarget
from backend.engine.queue import MemoryRunStore


class _CountingMemoryRunStore(MemoryRunStore):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.claim_calls = 0
        self.recover_calls = 0
        self.get_run_calls = 0

    async def claim_next(self, project_key: str, claim_token: UUID, lease_seconds: int):
        self.claim_calls += 1
        return await super().claim_next(project_key, claim_token, lease_seconds)

    async def recover_expired(self, project_key: str, *, limit: int = 32) -> int:
        self.recover_calls += 1
        return await super().recover_expired(project_key, limit=limit)

    async def get_run(self, run_id: UUID):
        self.get_run_calls += 1
        return await super().get_run(run_id)


async def _submit_sample(store: MemoryRunStore, run_id: UUID | None = None) -> UUID:
    rid = run_id or uuid4()
    await store.submit_run(
        run_id=rid,
        project_key="default",
        scene_id="scene-demo",
        scene_version=1,
        owner_user_id="local",
        package_run_id=None,
        resumed_from_run_id=None,
        rerun_from_run_id=None,
        step_count=1,
        max_reserved_credits=0,
        submission={"inputs": {}},
        snapshot={"steps": []},
    )
    return rid


class RunWakeupTests(unittest.IsolatedAsyncioTestCase):
    async def test_notifier_wakes_and_cleans_up_subscriptions(self) -> None:
        now = [datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)]
        store = MemoryRunStore(clock=lambda: now[0])
        rid = uuid4()

        async with store.subscribe_queued() as q_ev, store.subscribe_run(rid) as r_ev:
            self.assertFalse(q_ev.is_set())
            self.assertFalse(r_ev.is_set())

            await _submit_sample(store, rid)
            self.assertTrue(q_ev.is_set())
            self.assertTrue(r_ev.is_set())

            q_ev.clear()
            r_ev.clear()
            token = uuid4()
            claimed = await store.claim_next("default", token, 10)
            self.assertIsNotNone(claimed)
            self.assertTrue(r_ev.is_set())
            self.assertFalse(q_ev.is_set())

            r_ev.clear()
            await store.enter_waiting(
                rid, token, review_id="rev-1", step_id="s1", step_index=0, step_snapshot={}, run_snapshot={}
            )
            self.assertTrue(r_ev.is_set())

            q_ev.clear()
            r_ev.clear()
            await store.resolve_review(
                rid, review_id="rev-1", decision="approve", actor_user_id="local", note="ok"
            )
            self.assertTrue(r_ev.is_set())
            self.assertTrue(q_ev.is_set())

            r_ev.clear()
            token2 = uuid4()
            await store.claim_next("default", token2, 5)
            r_ev.clear()
            now[0] += timedelta(seconds=10)
            recovered = await store.recover_expired("default")
            self.assertEqual(recovered, 1)
            self.assertTrue(r_ev.is_set())

        self.assertEqual(len(store._notifier._queued_waiters), 0)
        self.assertNotIn(rid, store._notifier._run_waiters)

    async def test_dispatcher_idle_avoids_polling_and_wakes_immediately_on_submit(self) -> None:
        store = _CountingMemoryRunStore()
        executed = asyncio.Event()

        class _Executor:
            async def execute_claimed(self, claimed: Any) -> None:
                executed.set()

        dispatcher = RunDispatcher(
            store,
            lambda: RunTarget(executor=_Executor()),
            idle_poll_interval=5.0,
            recover_interval=10.0,
        )
        await dispatcher.start()
        try:
            await asyncio.sleep(0.12)
            # Idle loop should have checked once and gone to sleep, not polled every 50ms.
            self.assertLessEqual(store.claim_calls, 2)
            self.assertEqual(store.recover_calls, 1)

            started_at = time.monotonic()
            await _submit_sample(store)
            await asyncio.wait_for(executed.wait(), timeout=0.5)
            elapsed = time.monotonic() - started_at
            self.assertLess(elapsed, 0.3, "submit_run should wake dispatcher immediately")
        finally:
            await dispatcher.stop()

    async def test_sse_stream_is_event_driven_with_no_busy_polling(self) -> None:
        store = _CountingMemoryRunStore()
        svc = RunService(store)
        rid = await _submit_sample(store)

        frames: list[str] = []

        async def _consume() -> None:
            async for chunk in svc.stream_run_sse(
                str(rid), owner_scope="local", poll_interval_seconds=0.01, fallback_poll_seconds=5.0
            ):
                frames.append(chunk.decode("utf-8"))

        task = asyncio.create_task(_consume())
        try:
            await asyncio.sleep(0.12)
            # Initial require_owned_run + 1 post-subscribe check = 2 calls; no 10ms busy loop.
            self.assertLessEqual(store.get_run_calls, 3)

            token = uuid4()
            await store.claim_next("default", token, 30)
            await store.finalize_run(
                rid, token, status="completed", actual_charged_credits=0, output_count=1, run_snapshot={"done": True}
            )
            await asyncio.wait_for(task, timeout=0.5)
        finally:
            if not task.done():
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        joined = "".join(frames)
        self.assertIn("event: snapshot", joined)
        self.assertIn("event: done", joined)
        self.assertNotIn(rid, store._notifier._run_waiters)


class DatabaseTimeoutAndPoolConfigTests(unittest.IsolatedAsyncioTestCase):
    async def test_pooled_connections_use_session_options_and_skip_redundant_sets(self) -> None:
        executed_sql: list[str] = []

        class _FakeCursor:
            async def __aenter__(self) -> "_FakeCursor":
                return self

            async def __aexit__(self, *args: Any) -> None:
                return None

            async def execute(self, sql: str, params: Any = None) -> None:
                executed_sql.append(sql)

        class _FakeTx:
            async def __aenter__(self) -> None:
                return None

            async def __aexit__(self, *args: Any) -> None:
                return None

        class _FakeConn:
            def transaction(self) -> _FakeTx:
                return _FakeTx()

            def cursor(self) -> _FakeCursor:
                return _FakeCursor()

            async def close(self) -> None:
                return None

        class _FakePool:
            def __init__(self, **kwargs: Any) -> None:
                self.kwargs = kwargs

            async def open(self, wait: bool = True) -> None:
                return None

            async def close(self) -> None:
                return None

            @asynccontextmanager
            async def connection(self):
                yield _FakeConn()

        captured: dict[str, Any] = {}

        def _pool_factory(**kwargs: Any) -> _FakePool:
            captured.update(kwargs)
            return _FakePool(**kwargs)

        db = Database(
            "postgresql://example/test",
            min_size=2,
            max_size=6,
            lock_timeout_ms=1500,
            statement_timeout_ms=4000,
            transaction_timeout_ms=8000,
        )
        with patch("psycopg_pool.AsyncConnectionPool", side_effect=_pool_factory):
            await db.open()

        self.assertEqual(captured["min_size"], 2)
        self.assertEqual(captured["max_size"], 6)
        opts = captured["kwargs"]["options"]
        self.assertIn("-c lock_timeout=1500ms", opts)
        self.assertIn("-c statement_timeout=4000ms", opts)
        self.assertIn("-c transaction_timeout=8000ms", opts)

        async with db.write_tx() as cur:
            await cur.execute("SELECT 1")
        self.assertEqual(executed_sql, ["SELECT 1"])

        executed_sql.clear()
        async with db.read_only_tx() as cur:
            await cur.execute("SELECT 2")
        self.assertEqual(executed_sql, ["SET TRANSACTION READ ONLY", "SELECT 2"])
        await db.close()

        # Non-pool factory path retains SET LOCAL statements for isolated unit-test doubles.
        executed_sql.clear()
        factory_db = Database(async_connect_factory=lambda: asyncio.sleep(0, result=_FakeConn()))
        async with factory_db.write_tx() as cur:
            await cur.execute("SELECT 3")
        self.assertTrue(any("SET LOCAL lock_timeout" in s for s in executed_sql))

    def test_backend_settings_engine_pool_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            data = root / "data"
            src.mkdir()
            data.mkdir()
            s = BackendSettings(source_root=src, data_dir=data)
            self.assertEqual(s.pool_max_size, 12)
            self.assertEqual(s.engine_pool_min_size, 1)
            self.assertEqual(s.engine_pool_max_size, 6)
            with self.assertRaises(ValueError):
                BackendSettings(source_root=src, data_dir=data, engine_pool_min_size=8, engine_pool_max_size=4)


if __name__ == "__main__":
    unittest.main()
