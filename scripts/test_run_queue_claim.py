"""Two default control-flow tests; verify_disposable() is the separate real PostgreSQL concurrency gate."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier
import unittest
from unittest.mock import MagicMock
from uuid import UUID, uuid4

from run_queue_pilot.repository import Conflict, Queue


class QueueControlTests(unittest.TestCase):
    def test_rejects_invalid_identity_input_and_lease_without_connecting(self):
        connect, pid, rid, token = MagicMock(), uuid4(), uuid4(), uuid4()
        q = Queue(connect)
        for call in (lambda: q.enqueue(None, rid, 1), lambda: q.enqueue(pid, "run", 1),
                     lambda: q.enqueue(pid, rid, True), lambda: q.enqueue(pid, rid, 1000001),
                     lambda: q.claim_next(pid, token, 0), lambda: q.claim_next(pid, token, 301),
                     lambda: q.complete(pid, rid, None), lambda: q.get_claim(pid, None)):
            with self.assertRaises(ValueError):
                call()
        connect.assert_not_called()

    def test_ack_failure_is_sanitized_never_retried_and_connection_closed(self):
        conn, pid, rid = MagicMock(), uuid4(), uuid4()
        conn.info.transaction_status.name = "IDLE"
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = (pid, rid, 6, "queued", None, None)
        conn.transaction.return_value.__exit__.side_effect = OSError("private-connection-sentinel")
        connect = MagicMock(return_value=conn)
        with self.assertRaisesRegex(RuntimeError, "not confirmed") as error:
            Queue(connect).enqueue(pid, rid, 6)
        self.assertNotIn("sentinel", str(error.exception))
        connect.assert_called_once_with()
        conn.close.assert_called_once_with()


def verify_disposable(connect, fixture_connect, nonce):
    """Explicitly injected loopback PostgreSQL fixture only; schema.sql must be applied in a fresh UUID-named DB.

    App and fixture factories supply exclusive connections to the same temporary database. The latter alone may
    align timestamps or expire fixture tokens. No DSN is discovered, no DDL is run, and nothing is deleted.
    """
    check = unittest.TestCase()
    check.assertIs(type(nonce), UUID)
    for factory in (connect, fixture_connect):
        with factory() as c, c.cursor() as cur:
            cur.execute("SELECT current_database(), host(inet_server_addr())")
            database, bound = cur.fetchone()
            check.assertEqual(database, "zane_queue_test_" + nonce.hex)
            check.assertIn(bound, ("127.0.0.1", "::1"))
            cur.execute("SELECT 1 FROM run_queue_pilot.jobs LIMIT 1")
            check.assertIsNone(cur.fetchone())

    def parallel(*calls):
        gate = Barrier(2, timeout=12)
        def attempt(fn):
            gate.wait()
            try:
                return fn()
            except Conflict:
                return "conflict"
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(attempt, calls))

    def fixture(sql, params):
        with fixture_connect() as c:
            c.execute(sql, params)

    q, pid, rid = Queue(connect), uuid4(), uuid4()
    submitted = parallel(lambda: q.enqueue(pid, rid, 1), lambda: q.enqueue(pid, rid, 2))
    check.assertEqual(submitted.count("conflict"), 1)
    check.assertEqual(q.get(pid, rid), next(x for x in submitted if x != "conflict"))
    check.assertEqual(q.enqueue(uuid4(), rid, 3).input_value, 3)  # Same run ID in a different synthetic project.
    both = parallel(lambda: q.claim_next(pid, uuid4(), 60), lambda: q.claim_next(pid, uuid4(), 60))
    check.assertEqual(both.count(None), 1)
    held = next(x for x in both if x is not None)
    check.assertEqual(q.get_claim(pid, held.claim_token), held)
    check.assertEqual(q.recover_expired(pid), 0)
    with check.assertRaises(Conflict):
        q.complete(pid, rid, uuid4())

    ids = sorted((uuid4(), uuid4()))
    for key in reversed(ids):
        q.enqueue(pid, key, 7)
    fixture("UPDATE run_queue_pilot.jobs SET enqueued_at='2030-01-01T00:00:00Z' "
            "WHERE project_id=%s AND status='queued'", (pid,))
    fixture("UPDATE run_queue_pilot.jobs SET lease_until=clock_timestamp()-interval '1 second' "
            "WHERE project_id=%s AND run_id=%s", (pid, rid))
    restarted = Queue(connect)
    with check.assertRaises(Conflict):
        restarted.complete(pid, rid, held.claim_token)  # A timestamp in the past already fences completion.
    check.assertEqual(restarted.recover_expired(pid), 1)
    check.assertEqual(restarted.recover_expired(pid), 0)
    check.assertEqual(restarted.get(pid, rid).status, "stale")
    check.assertEqual(restarted.get(pid, rid).input_value, held.input_value)
    with check.assertRaises(Conflict):
        restarted.complete(pid, rid, held.claim_token)
    with check.assertRaises(Conflict):
        restarted.claim_next(pid, held.claim_token, 60)
    check.assertEqual([restarted.claim_next(pid, uuid4(), 60).run_id for _ in ids], ids)
    check.assertIsNone(restarted.claim_next(pid, uuid4(), 60))

    # Inject faults immediately before or after the real commit. Reconcile only through a fresh read.
    class Fault:
        def __init__(self, after):
            self.connection, self.after = connect(), after
        def __getattr__(self, key):
            return getattr(self.connection, key)
        @contextmanager
        def transaction(self):
            with self.connection.transaction():
                yield
                if not self.after:
                    raise OSError("synthetic rollback")
            raise OSError("synthetic lost acknowledgement")

    for after in (False, True):
        project, run, token = uuid4(), uuid4(), uuid4()
        q.enqueue(project, run, 8)
        broken = Queue(lambda: Fault(after))
        with check.assertRaisesRegex(RuntimeError, "not confirmed"):
            broken.claim_next(project, token, 60)
        acquired = q.get_claim(project, token)
        check.assertEqual(q.get(project, run).status, "running" if after else "queued")
        check.assertEqual(acquired is not None, after)
        if not after:
            # A separate explicitly authorized attempt, only after proving this injected rollback; never automatic.
            q.claim_next(project, uuid4(), 60)
        owner = q.get(project, run)
        with check.assertRaisesRegex(RuntimeError, "not confirmed"):
            broken.complete(project, run, owner.claim_token)
        current = q.get_claim(project, owner.claim_token)
        check.assertEqual(current.status, "completed" if after else "running")
        check.assertEqual(current.input_value, 8)
        check.assertIsNone(q.claim_next(project, uuid4(), 60))
        if after:
            with check.assertRaises(Conflict):
                q.complete(project, run, owner.claim_token)


if __name__ == "__main__":
    unittest.main()
