"""Security, filter, cursor, and lifecycle regression tests for diagnostic logging."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.core.log_buffer import (
    LogBuffer,
    LogCursorError,
    LogCursorStale,
    LogFilter,
    LogQueryError,
    build_filter,
    encode_cursor,
)
from backend.core.logging import (
    LogRuntime,
    LogWriter,
    bind_context,
    configure_logging,
    current_context,
    get_runtime,
    log,
    normalize_event,
    reset_logging_for_tests,
)
from backend.core.redaction import redact_error_text, redact_fields, redact_log_text


class RedactionTests(unittest.TestCase):
    def test_secret_key_variants_and_nested_are_redacted(self):
        fields, _ = redact_fields(
            {
                "apiKey": "sensitive-a",
                "api_key": "sensitive-b",
                "accessToken": "sensitive-c",
                "nested": {"privateKey": "sensitive-d", "cookie": "sensitive-e"},
                "Authorization": "Bearer sensitive-f",
            }
        )
        rendered = json.dumps(fields)
        for secret in ("sensitive-a", "sensitive-b", "sensitive-c", "sensitive-d", "sensitive-e", "sensitive-f"):
            self.assertNotIn(secret, rendered)

    def test_prompt_conversation_and_body_never_logged(self):
        fields, _ = redact_fields(
            {
                "prompt": "draw a private thing",
                "messages": [{"role": "user", "content": "private conversation"}],
                "responseBody": "private response body",
                "content": "private upstream body",
                "inputs": {"text": "private input"},
            }
        )
        rendered = json.dumps(fields)
        for secret in ("private thing", "private conversation", "private response body", "private upstream body", "private input"):
            self.assertNotIn(secret, rendered)

    def test_failure_text_is_redacted_but_locators_and_summary_survive(self):
        fields, _ = redact_fields({
            "errorCode": "EXTERNAL_CONNECT_ERROR", "status": 401,
            "stepId": "step-1", "runId": "run-1",
            "error": "private prompt text", "errorMessage": "private upstream body",
            "stack": "private traceback",
            "errorSummary": "步骤执行失败（EXTERNAL_CONNECT_ERROR）",
        })
        for key in ("error", "errorMessage", "stack"):
            self.assertEqual(fields[key], "[REDACTED]")
        self.assertEqual(fields["status"], 401)
        self.assertEqual(fields["stepId"], "step-1")
        self.assertEqual(fields["runId"], "run-1")
        self.assertIn("步骤执行失败", fields["errorSummary"])
        self.assertIn("EXTERNAL_CONNECT_ERROR", fields["errorSummary"])

    def test_json_operational_line_is_redacted_before_truncation(self):
        line = json.dumps(
            {"level": "error", "password": "secret value", "prompt": "private words", "note": "中" * 10000}
        )
        text, truncated = redact_log_text(line, limit=120)
        self.assertNotIn("secret value", text)
        self.assertNotIn("private words", text)
        self.assertTrue(truncated)
        self.assertLessEqual(len(text.encode("utf-8")), 120)

    def test_free_text_secret_and_urls_are_scrubbed(self):
        text, _ = redact_log_text(
            'connect failed password=hunter2 dsn=postgresql://user:pw@db.internal:5432/zane?token=abc '
            'Authorization: Bearer eyJhbGciOi.abc.def'
        )
        for secret in ("hunter2", "user:pw", "token=abc", "eyJhbGciOi"):
            self.assertNotIn(secret, text)

    def test_malformed_url_port_never_raises(self):
        text, _ = redact_log_text("postgresql://username:password@host:bad/db?token=abc")
        self.assertNotIn("username", text)
        self.assertNotIn("password", text)

    def test_budget_is_utf8_bytes_and_keeps_correlation(self):
        fields, truncated = redact_fields(
            {"big": ["中" * 3000] * 2000, "requestId": "req-1", "runId": "run-1"},
            max_bytes=600,
        )
        self.assertEqual(fields.get("requestId"), "req-1")
        self.assertEqual(fields.get("runId"), "run-1")
        self.assertLessEqual(
            len(json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode("utf-8")), 600
        )
        self.assertTrue(truncated)

    def test_client_error_text_still_hides_paths(self):
        cleaned = redact_error_text(r"failed at C:\Users\someone\secret\file.txt on 127.0.0.1:8799")
        self.assertNotIn("someone", cleaned)
        self.assertNotIn("127.0.0.1:8799", cleaned)

    def test_safe_count_metadata_survives_while_io_and_errors_stay_redacted(self):
        fields, _ = redact_fields({
            "outputCount": 0,
            "inputCount": 3,
            "output": "secret-out",
            "outputs": [{"k": "secret"}],
            "input": "secret-in",
            "inputs": {"prompt": "secret-prompt"},
            "outputPayload": {"data": "secret-payload"},
            "inputText": "secret-text",
            "error": "secret-err",
            "errorMessage": "secret-err-msg",
            "stack": "secret-stack",
        })
        self.assertEqual(fields["outputCount"], 0)
        self.assertEqual(fields["inputCount"], 3)
        for key in (
            "output", "outputs", "input", "inputs", "outputPayload",
            "inputText", "error", "errorMessage", "stack",
        ):
            self.assertEqual(fields[key], "[REDACTED]")

    def test_error_handlers_emit_scrubbed_summary_and_safe_validation_locs(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from pydantic import BaseModel
        from backend.core.errors import ApiError, install_error_handlers

        class _ValidationBody(BaseModel):
            apiKey: str
            limit: int

        runtime = configure_logging(db_enabled=False, stderr=False)
        try:
            app = FastAPI()
            install_error_handlers(app, redact_errors=True)

            @app.get("/api/boom")
            async def boom():
                raise ApiError(
                    400,
                    "BAD_UPSTREAM",
                    r"bad request to https://user:pw@example.com/x Bearer abc123 at C:\secret\file.py",
                )

            async def validate(body: _ValidationBody):
                return body.model_dump()

            validate.__annotations__["body"] = _ValidationBody
            app.post("/api/validate")(validate)

            client = TestClient(app)
            r1 = client.get("/api/boom")
            self.assertEqual(r1.status_code, 400)
            r2 = client.post("/api/validate", json={"apiKey": "top-secret-value", "limit": "not-an-int"})
            self.assertEqual(r2.status_code, 400)

            entries = runtime.buffer.query(LogFilter(event="http.error"), limit=10).entries
            boom_log = next(e for e in entries if e.fields.get("path") == "/api/boom")
            self.assertNotIn("error", boom_log.fields)
            self.assertIn("errorSummary", boom_log.fields)
            self.assertNotIn("pw@example.com", boom_log.fields["errorSummary"])
            self.assertNotIn("abc123", boom_log.fields["errorSummary"])
            self.assertNotIn("secret\\file.py", boom_log.fields["errorSummary"])

            val_log = next(e for e in entries if e.fields.get("path") == "/api/validate")
            self.assertNotIn("error", val_log.fields)
            self.assertEqual(val_log.fields.get("errorSummary"), "请求参数校验失败")
            self.assertEqual(val_log.fields.get("issueCount"), 1)
            self.assertEqual(val_log.fields.get("issueLocs"), ["body.limit"])
            self.assertNotIn("top-secret-value", json.dumps(val_log.fields))
            self.assertNotIn("not-an-int", json.dumps(val_log.fields))
        finally:
            reset_logging_for_tests()


class EventAndContextTests(unittest.TestCase):
    def tearDown(self):
        reset_logging_for_tests()

    def test_event_is_bounded_and_validated(self):
        self.assertEqual(normalize_event("run.step.completed"), "run.step.completed")
        self.assertEqual(normalize_event("bad\nevent Bearer abc"), "bad_event_Bearer_abc")
        self.assertTrue(normalize_event("9" + "x" * 500).startswith("9"))
        self.assertLessEqual(len(normalize_event("x" * 500)), 96)
        self.assertEqual(normalize_event("   "), "log.invalid_event")
        self.assertEqual(normalize_event("!!!"), "log.invalid_event")

    def test_level_named_field_does_not_collide(self):
        runtime = configure_logging(db_enabled=False, stderr=False)
        log("info", "test.field", level="kept-as-field", value=1)
        # Newest first: the record we just emitted is entries[0]. `configure_logging`
        # also emits `server.logging_configured`, so the tail is not our record.
        entries = runtime.buffer.query(LogFilter(event="test.field"), limit=10).entries
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].fields.get("level"), "kept-as-field")
        self.assertEqual(entries[0].level, "info")

    def test_context_fields_are_attached_and_reset(self):
        runtime = configure_logging(db_enabled=False, stderr=False)
        with bind_context(requestId="req-1", runId="run-1", stepId="step-1", sceneId="scene-1", packageRunId="pkg-1"):
            log("warn", "run.step.started")
        log("warn", "after.context")
        entries = runtime.buffer.query(LogFilter(), limit=10).entries
        inside = next(item for item in entries if item.event == "run.step.started")
        outside = next(item for item in entries if item.event == "after.context")
        self.assertEqual(inside.fields["requestId"], "req-1")
        self.assertEqual(inside.fields["stepId"], "step-1")
        self.assertEqual(inside.fields["packageRunId"], "pkg-1")
        self.assertNotIn("runId", outside.fields)
        self.assertEqual(current_context(), {})

    def test_configure_is_reused_across_listeners(self):
        first = configure_logging(db_enabled=False, stderr=False)
        second = configure_logging(db_enabled=False, stderr=False)
        self.assertIs(first, second)
        self.assertIs(get_runtime(), first)

    def test_hot_update_release_change_keeps_runtime_and_writer(self):
        """A new release must relabel in place, not stop and rebuild the writer.

        Admin, public, and hot-updated generations each call ``configure_logging``.
        If ``release_id`` were part of the reuse signature, activating a generation
        would close the writer the other listeners are still logging through.
        """
        from types import SimpleNamespace

        settings_a = SimpleNamespace(
            database_dsn="postgresql://postgres@127.0.0.1:1/absent", release_id="rel-a"
        )
        settings_b = SimpleNamespace(
            database_dsn="postgresql://postgres@127.0.0.1:1/absent", release_id="rel-b"
        )
        options = {
            "capacity": 100,
            "level": "info",
            "db_enabled": True,
            "max_rows": 1000,
            "retention_days": 1,
            "stderr": False,
        }
        with mock.patch.object(
            LogWriter,
            "_connect",
            side_effect=OSError("connection to postgresql://postgres@127.0.0.1:1/absent refused"),
        ):
            try:
                first = configure_logging(settings_a, **options)
                writer_before = first.writer
                self.assertIsNotNone(writer_before)
                self.assertEqual(first.release_id, "rel-a")

                second = configure_logging(settings_b, **options)
                self.assertIs(second, first)
                self.assertIs(second.writer, writer_before)
                self.assertEqual(second.release_id, "rel-b")
                self.assertEqual(writer_before.release_id, "rel-b")
                self.assertTrue(writer_before._thread.is_alive())
            finally:
                reset_logging_for_tests()


class FilterAndCursorTests(unittest.TestCase):
    def _buffer(self) -> LogBuffer:
        buffer = LogBuffer(capacity=50, epoch="epoch1")
        for index in range(10):
            buffer.append(
                time=f"2026-01-01T00:00:{index:02d}.000Z",
                level="error" if index % 2 else "info",
                event="run.step.completed" if index < 5 else "http.request",
                fields={
                    "requestId": f"req-{index}",
                    "runId": f"run-{index}",
                    "sceneId": "scene-a" if index < 5 else "scene-b",
                    "packageRunId": "pkg-1" if index < 5 else "pkg-2",
                },
            )
        return buffer

    def test_level_filter_is_a_floor(self):
        buffer = self._buffer()
        result = buffer.query(LogFilter(level="error"), limit=50)
        self.assertTrue(result.entries)
        self.assertTrue(all(entry.level == "error" for entry in result.entries))

    def test_filters_cover_identity_and_prefix(self):
        buffer = self._buffer()
        self.assertEqual(len(buffer.query(LogFilter(run_id="run-3"), limit=50).entries), 1)
        self.assertEqual(len(buffer.query(LogFilter(scene_id="scene-a"), limit=50).entries), 5)
        self.assertEqual(len(buffer.query(LogFilter(package_run_id="pkg-2"), limit=50).entries), 5)
        self.assertEqual(len(buffer.query(LogFilter(request_id="req-7"), limit=50).entries), 1)
        self.assertEqual(len(buffer.query(LogFilter(event="http."), limit=50).entries), 5)
        self.assertEqual(len(buffer.query(LogFilter(exclude_event="http."), limit=50).entries), 5)
        self.assertEqual(len(buffer.query(LogFilter(q="req-9"), limit=50).entries), 1)

    def test_cursor_pagination_does_not_duplicate_or_skip(self):
        buffer = self._buffer()
        seen: list[int] = []
        cursor = None
        while True:
            page = buffer.query(LogFilter(), limit=3, cursor=cursor)
            seen.extend(entry.sequence for entry in page.entries)
            if not page.has_more:
                break
            cursor = page.next_cursor
        self.assertEqual(sorted(seen, reverse=True), list(range(10, 0, -1)))

    def test_cursor_rejects_other_filter_and_other_store(self):
        buffer = self._buffer()
        page = buffer.query(LogFilter(), limit=3)
        with self.assertRaises(LogCursorError):
            buffer.query(LogFilter(level="error"), limit=3, cursor=page.next_cursor)
        foreign = encode_cursor(5, LogFilter().fingerprint(), "other-epoch")
        with self.assertRaises(LogCursorError):
            buffer.query(LogFilter(), limit=3, cursor=foreign)
        with self.assertRaises(LogCursorError):
            buffer.query(LogFilter(), limit=3, cursor="not-a-cursor")

    def test_purged_anchor_reports_stale(self):
        buffer = LogBuffer(capacity=5, epoch="epoch1")
        for index in range(10):
            buffer.append(time="2026-01-01T00:00:00.000Z", level="info", event="x", fields={"n": index})
        with self.assertRaises(LogCursorStale) as caught:
            buffer.query(LogFilter(), limit=2, cursor=encode_cursor(2, LogFilter().fingerprint(), "epoch1"))
        self.assertEqual(caught.exception.retained_from_sequence, 6)

    def test_invalid_filters_are_rejected(self):
        for params in (
            {"level": "debug"},
            {"event": "bad event"},
            {"runId": "x" * 300},
            {"since": "yesterday"},
            {"since": "2026-01-01T00:00:00"},
            {"q": "x" * 500},
        ):
            with self.assertRaises(LogQueryError):
                build_filter(params)
        self.assertIsNone(build_filter({}).level)


class WriterTests(unittest.TestCase):
    def test_offline_database_is_bounded_and_counted(self):
        with mock.patch.object(
            LogWriter,
            "_connect",
            side_effect=OSError("connection to postgresql://postgres@127.0.0.1:1/absent refused"),
        ):
            writer = LogWriter(
                "postgresql://postgres@127.0.0.1:1/absent",
                max_rows=100,
                retention_days=1,
                release_id="test",
                max_pending=10,
            )
            runtime = LogRuntime(
                capacity=10,
                level_floor="info",
                dsn=None,
                db_enabled=False,
                max_rows=10,
                retention_days=1,
                release_id="test",
                stderr=False,
            )
            for index in range(40):
                log_record = runtime.buffer.append(
                    time="2026-01-01T00:00:00.000Z", level="error", event="x", fields={"n": index}
                )
                writer.enqueue(log_record)
            self.assertEqual(writer.pending, 10)
            self.assertEqual(writer.dropped, 30)
            started = time.monotonic()
            writer.close(timeout=0.5)
            # close() is a *bounded* drain, not a guarantee that the writer thread is gone:
            # it may still be inside psycopg's connect (connect_timeout=2) when the join
            # budget expires. Assert the bound it does promise, then that it really exits.
            self.assertLess(time.monotonic() - started, 2.0)
            writer._thread.join(10.0)
            self.assertFalse(writer._thread.is_alive())
            self.assertGreaterEqual(writer.dropped, 40)
            # The writer must never print its DSN or password.
            self.assertNotIn("postgresql://", writer.last_error)
            self.assertIn("log insert failed", writer.last_error)

    def test_flush_waits_for_the_in_flight_batch_to_commit(self):
        """``flush()`` must not report success while a popped batch is still uncommitted.

        The writer removes records from ``pending`` before it writes them, so pending
        alone is not a completion signal: the in-flight count is what makes ``flush``
        mean "committed", not "handed to the writer thread".
        """
        import threading

        insert_started = threading.Event()
        allow_commit = threading.Event()

        class BlockingWriter(LogWriter):
            def _connect(self):  # no real database involved
                return object()

            def _insert(self, conn, batch):
                insert_started.set()
                allow_commit.wait(10.0)

        writer = BlockingWriter(
            "postgresql://postgres@127.0.0.1:1/absent",
            max_rows=100,
            retention_days=1,
            release_id="test",
        )
        try:
            runtime = LogRuntime(
                capacity=10, level_floor="info", dsn=None, db_enabled=False,
                max_rows=10, retention_days=1, release_id="test", stderr=False,
            )
            writer.enqueue(
                runtime.buffer.append(
                    time="2026-01-01T00:00:00.000Z", level="error", event="x", fields={"n": 1}
                )
            )
            self.assertTrue(insert_started.wait(5.0), "writer never started the batch")
            # Already popped from the queue but not committed. `pending` counts accepted
            # -not-committed records, so it still reports 1 via the in-flight batch:
            # flush must not succeed while that batch is uncommitted.
            self.assertEqual(writer._inflight, 1)
            self.assertEqual(writer.pending, 1)
            self.assertFalse(writer.flush(timeout=0.4))
            self.assertEqual(writer.inserted, 0)

            allow_commit.set()
            self.assertTrue(writer.flush(timeout=5.0))
            self.assertEqual(writer._inflight, 0)
            self.assertEqual(writer.inserted, 1)
        finally:
            allow_commit.set()
            writer.close(timeout=2.0)

    def test_flush_returns_false_when_nothing_can_be_written(self):
        with mock.patch.object(
            LogWriter,
            "_connect",
            side_effect=OSError("connection to postgresql://postgres@127.0.0.1:1/absent refused"),
        ):
            writer = LogWriter(
                "postgresql://postgres@127.0.0.1:1/absent",
                max_rows=100,
                retention_days=1,
                release_id="test",
            )
            runtime = LogRuntime(
                capacity=10, level_floor="info", dsn=None, db_enabled=False,
                max_rows=10, retention_days=1, release_id="test", stderr=False,
            )
            writer.enqueue(runtime.buffer.append(time="2026-01-01T00:00:00.000Z", level="error", event="x", fields={}))
            self.assertFalse(writer.flush(timeout=0.3))
            writer.close(timeout=0.5)


class OpsFileTests(unittest.TestCase):
    def test_bounded_tail_reads_only_window(self):
        from backend.domains.ops.routes import _bounded_tail

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "server.stdout.log"
            with path.open("wb") as handle:
                handle.write(b"\xef\xbb\xbf")
                for index in range(5000):
                    handle.write(f"line {index}\n".encode("utf-8"))
            lines, scanned_bytes, whole_file, file_bytes, line_window_truncated = _bounded_tail(
                path, max_bytes=4096, max_lines=20
            )
        self.assertFalse(whole_file)
        self.assertTrue(line_window_truncated)
        self.assertEqual(len(lines), 20)
        self.assertLessEqual(scanned_bytes, 4096)
        self.assertGreater(file_bytes, scanned_bytes)
        self.assertEqual(lines[-1], "line 4999")
        self.assertFalse(lines[0].startswith("\ufeff"))


class NoiseReductionTests(unittest.IsolatedAsyncioTestCase):
    async def test_polling_http_logs_suppressed_by_default_but_keep_errors_and_slow(self):
        from fastapi.testclient import TestClient
        from backend.app import create_app
        from backend.core.config import BackendSettings

        with tempfile.TemporaryDirectory() as tmp:
            runtime = configure_logging(db_enabled=False, stderr=False)
            try:
                from backend.core.local_access import local_owner_principal

                async def _admin(_req):
                    return local_owner_principal()

                settings = BackendSettings(data_dir=Path(tmp) / "data", source_root=Path(tmp) / "src")
                app = create_app(settings, local_only=False, auth_resolver=_admin)
                runtime = get_runtime()

                @app.get("/api/workspace/status")
                async def ws_status():
                    return {"ok": True}

                @app.get("/api/v1/self/runtime-release")
                async def runtime_rel():
                    return {"ok": True}

                @app.get("/api/v1/settings/task-concurrency")
                async def task_conc_err():
                    from backend.core.errors import ApiError
                    raise ApiError(500, "BOOM", "ops fail")

                client = TestClient(app, raise_server_exceptions=False)
                with mock.patch.dict("os.environ", {"ZANE_LOG_POLLING": "false"}):
                    self.assertEqual(client.get("/api/workspace/status").status_code, 200)
                    self.assertEqual(client.get("/api/v1/self/runtime-release").status_code, 200)
                    reqs = runtime.buffer.query(LogFilter(event="http.request"), limit=20).entries
                    self.assertEqual(len(reqs), 0)

                    # Errors on polling paths are ALWAYS logged.
                    self.assertEqual(client.get("/api/v1/settings/task-concurrency").status_code, 500)
                    reqs_err = runtime.buffer.query(LogFilter(event="http.request"), limit=20).entries
                    self.assertEqual(len(reqs_err), 1)
                    self.assertEqual(reqs_err[0].fields.get("status"), 500)

                    # Slow (>= 500ms) polling requests are ALWAYS logged.
                    tick = {"v": 10.0}
                    def _slow_clock():
                        val = tick["v"]
                        tick["v"] += 0.6
                        return val
                    with mock.patch("backend.app.time.perf_counter", side_effect=_slow_clock):
                        self.assertEqual(client.get("/api/workspace/status").status_code, 200)
                    reqs_slow = runtime.buffer.query(LogFilter(event="http.request"), limit=20).entries
                    self.assertEqual(len(reqs_slow), 2)
                    self.assertEqual(reqs_slow[0].fields.get("path"), "/api/workspace/status")

                # Opt-in ZANE_LOG_POLLING=true records fast 200 polling requests.
                with mock.patch.dict("os.environ", {"ZANE_LOG_POLLING": "true"}):
                    self.assertEqual(client.get("/api/workspace/status").status_code, 200)
                    reqs_opt = runtime.buffer.query(LogFilter(event="http.request"), limit=20).entries
                    self.assertEqual(len(reqs_opt), 3)
            finally:
                reset_logging_for_tests()

    async def test_step_skipped_log_gated_and_counted_on_run_completed(self):
        from uuid import uuid4
        from backend.engine.executor import WorkflowExecutor
        from backend.engine.queue_memory import MemoryRunStore
        from backend.engine.scheduler import ResourceScheduler

        class _NoopRegistry:
            def get(self, _cap):
                return None

        workflow = {
            "inputs": [],
            "steps": [
                {
                    "id": "skipped_branch",
                    "capabilityId": "core.code",
                    "startCondition": {
                        "match": "all",
                        "rules": [{"leftRef": "literal.x", "operator": "equals", "rightValue": "never", "valueSource": "literal"}],
                    },
                    "outputs": [],
                }
            ],
        }

        for enabled, expected_skip_logs in ((False, 0), (True, 1)):
            runtime = configure_logging(db_enabled=False, stderr=False)
            try:
                store = MemoryRunStore()
                rid = uuid4()
                await store.submit_run(
                    run_id=rid,
                    project_key="p",
                    scene_id="s",
                    scene_version=1,
                    owner_user_id=None,
                    package_run_id=None,
                    resumed_from_run_id=None,
                    rerun_from_run_id=None,
                    step_count=1,
                    max_reserved_credits=0,
                    submission={},
                    snapshot={"workflow": workflow, "inputValues": {}, "stepStates": {}},
                    max_active_runs_per_user=None,
                )
                claimed = await store.claim_next(project_key="p", claim_token=uuid4(), lease_seconds=30)
                assert claimed is not None
                executor = WorkflowExecutor(store, _NoopRegistry(), ResourceScheduler())
                with mock.patch.dict("os.environ", {"ZANE_LOG_SKIPPED_STEPS": "true" if enabled else "false"}):
                    finished = await executor.execute_claimed(claimed)
                self.assertEqual(finished.status, "completed")
                self.assertEqual(finished.snapshot["stepStates"]["skipped_branch"]["status"], "skipped")
                skip_logs = runtime.buffer.query(LogFilter(event="step.skipped"), limit=10).entries
                self.assertEqual(len(skip_logs), expected_skip_logs)
                done_logs = runtime.buffer.query(LogFilter(event="run.completed"), limit=10).entries
                self.assertEqual(done_logs[0].fields.get("skippedStepCount"), 1)
            finally:
                reset_logging_for_tests()


if __name__ == "__main__":
    unittest.main()
