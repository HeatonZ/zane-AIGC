"""Control-flow checks; real row locks/competing transactions are checked on a disposable PostgreSQL DB."""
from contextlib import contextmanager
from dataclasses import replace
import json
import unittest
from unittest.mock import MagicMock

from qwen_reader.route import ApiError, DOCUMENT_KEY
from qwen_reader.write_repository import make_writer, TrustedWrite, ValidatedSettings


INITIAL = ValidatedSettings(0, False, "S:/synthetic/python.exe", "S:/synthetic/runner.py",
                            "S:/synthetic/models", "cpu", 18)


def persisted(revision):
    return {"id": "qwen-tts", "revision": revision, "enabled": False,
            "pythonPath": INITIAL.python_path, "runnerPath": INITIAL.runner_path,
            "modelPath": INITIAL.model_path, "device": "cpu", "timeoutSeconds": 18}


def traced(answers, grants=(True, True), prepared=INITIAL):
    # A call recorder, not a SQL or concurrency emulator; return values come from the test.
    log = []
    conn, cur = MagicMock(), MagicMock()
    conn.info.transaction_status.name = "IDLE"
    @contextmanager
    def transaction():
        log.append("begin")
        try:
            yield
        except BaseException:
            log.append("rollback")
            raise
        else:
            log.append("commit")
    conn.transaction.side_effect = transaction
    conn.cursor.return_value.__enter__.return_value = cur
    cur.execute.side_effect = lambda sql, *params: log.append((sql, params))
    cur.fetchone.side_effect = answers
    conn.close.side_effect = lambda: log.append("close")
    def connect():
        log.append("connect")
        return conn
    outcomes = iter(grants)
    def authorize():
        log.append("authorize")
        out = next(outcomes)
        if isinstance(out, BaseException):
            raise out
        return out
    def validated():
        log.append("validate")
        return prepared
    return make_writer(connect), TrustedWrite(authorize, validated), log


class QwenWriteTests(unittest.TestCase):
    def test_no_auth_or_validated_full_document_means_no_connection(self):
        connect = MagicMock(side_effect=AssertionError("no connection should be opened"))
        writer = make_writer(connect)
        for request, status in ((None, 403), (True, 403), (TrustedWrite(lambda: "admin", None), 403),
                                (TrustedWrite(lambda: True, None), 400),
                                (TrustedWrite(lambda: True, lambda: {"revision": 0}), 400)):
            with self.subTest(status=status), self.assertRaises(ApiError) as err:
                writer(request)
            self.assertEqual(err.exception.status, status)
        for bad in (replace(INITIAL, revision=True), replace(INITIAL, enabled=1),
                    replace(INITIAL, python_path="relative"), replace(INITIAL, model_path="/a\0b"),
                    replace(INITIAL, runner_path="/untrimmed "), replace(INITIAL, device=" cpu"),
                    replace(INITIAL, device="c\0pu"), replace(INITIAL, device="x\ud800"),
                    replace(INITIAL, runner_path="/model\udfff"), replace(INITIAL, timeout_seconds=0)):
            with self.assertRaises(ApiError) as err:
                writer(TrustedWrite(lambda: True, lambda: bad))
            self.assertEqual(err.exception.code, "QWEN_TTS_INVALID_CONFIG")
        connect.assert_not_called()

    def test_new_and_existing_both_lock_before_reauthorization_and_persist_only_eight_keys(self):
        for rev, locked, verb in ((0, None, "INSERT"), (1, (1,), "UPDATE")):
            data = persisted(rev + 1)
            writer, ctx, log = traced([locked, (data,)], prepared=replace(INITIAL, revision=rev))
            self.assertEqual(writer(ctx), data)
            self.assertEqual(log[:4], ["authorize", "validate", "connect", "begin"])
            sql = [(i, x[0], x[1]) for i, x in enumerate(log) if isinstance(x, tuple)]
            rowlock = next(i for i, stmt, p in sql if "FOR UPDATE" in stmt)
            self.assertTrue(any(i < rowlock and "pg_advisory_xact_lock" in stmt for i, stmt, _ in sql))
            self.assertEqual(log[rowlock + 1], "authorize")
            _, stmt, params = next(x for x in sql if x[1].startswith(verb))
            bound, = params
            self.assertEqual(tuple(bound[:3] if rev == 0 else bound[1:4]), DOCUMENT_KEY)
            self.assertEqual(json.loads(bound[-1] if rev == 0 else bound[0]), data)
            if rev:
                self.assertEqual(bound[-1], rev)
                self.assertIn("jsonb_typeof(snapshot_json) = 'object'", stmt)
            else:
                self.assertIn("DO NOTHING RETURNING", stmt)
            self.assertEqual(log[-2:], ["commit", "close"])
        # Valid supplementary Unicode reaches the usual commit path exactly; it is not stripped or replaced.
        value = replace(INITIAL, model_path="/synthetic/🎵", device="cpu🌙")
        saved = {**persisted(1), "modelPath": value.model_path, "device": value.device}
        writer, ctx, log = traced([None, (saved,)], prepared=value)
        self.assertEqual(writer(ctx), saved)
        self.assertEqual(log[-2:], ["commit", "close"])

    def test_waiting_writer_reauthorized_before_conflict_and_all_failed_transactions_unwind(self):
        # Row lock acquired (only SELECT 1 so far), but grant withdrawn. No DML or revision disclosure.
        writer, ctx, log = traced([(1,)], grants=(True, False), prepared=replace(INITIAL, revision=29))
        with self.assertRaises(ApiError) as err:
            writer(ctx)
        self.assertEqual((err.exception.status, err.exception.code), (403, "ADMIN_REQUIRED"))
        self.assertFalse(any(isinstance(x, tuple) and "snapshot_json" in x[0] for x in log))
        self.assertEqual(log[-2:], ["rollback", "close"])
        # Missing row and a non-zero revision must never INSERT; existing stale and lost first-create races are 409.
        for rev, answers in ((3, [None]), (3, [(1,), None]), (0, [None, None])):
            writer, ctx, log = traced(answers, prepared=replace(INITIAL, revision=rev))
            with self.assertRaises(ApiError) as err:
                writer(ctx)
            self.assertEqual(err.exception.code, "RESOURCE_REVISION_CONFLICT")
            if rev and len(answers) == 1:
                self.assertFalse(any(isinstance(x, tuple) and x[0].startswith("INSERT") for x in log))
            self.assertEqual(log[-2:], ["rollback", "close"])
        for answers, grants, exception in (([(1,)], (True, RuntimeError("SECRET-fixture")), ApiError),
                                            ([None, RuntimeError("SECRET-fixture")], (True, True), RuntimeError)):
            writer, ctx, log = traced(answers, grants)
            with self.assertRaises(exception) as err:
                writer(ctx)
            self.assertNotIn("SECRET", str(err.exception))
            self.assertEqual(log.count("connect"), 1)
            self.assertEqual(log[-2:], ["rollback", "close"])


def verify_corrupt_pg_fixture(app_connect, run_uuid, *, array=False):
    """Optional real-PG regression, explicit injection only. A disposable fixture must preseed
    this exact UUID marker as a JSON string (or one-element array). Never opens an ambient DSN,
    seeds a row, or attempts a write unless the existing snapshot matches that isolated fixture.
    """
    from uuid import UUID
    marker = "qwen-write-nonobject:" + str(UUID(str(run_uuid), version=4))
    expected = [marker] if array else marker
    def snapshot():
        with app_connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT snapshot_json FROM zane_pilot.production_documents "
                        "WHERE project_directory=%s AND collection=%s AND id=%s", DOCUMENT_KEY)
            return cur.fetchone()
    if snapshot() != (expected,):
        raise AssertionError("dedicated unreadable fixture was not preseeded; refused to write")
    try:
        make_writer(app_connect)(TrustedWrite(lambda: True, lambda: INITIAL))
    except ApiError as exc:
        if (exc.status, exc.code) != (409, "RESOURCE_REVISION_CONFLICT"):
            raise
    else:
        raise AssertionError("invalid stored snapshot was overwritten")
    if snapshot() != (expected,):
        raise AssertionError("fresh connection did not find the original sentinel")


if __name__ == "__main__":
    unittest.main()
