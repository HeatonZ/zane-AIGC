"""Live PostgreSQL 19.0 end-to-end integration tests across M0-M3 repositories.

Automatically skips cleanly when psycopg/psycopg_pool or local PG19 initdb/pg_ctl binaries are absent
so default non-PG test suites stay green. Run with a psycopg-enabled Python interpreter to execute live PG19 checks.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import unittest
from uuid import uuid4

from backend.core.db import Database
from backend.core.errors import ApiError
from backend.core.log_buffer import LogFilter
from backend.core.logging import LogRuntime, LogWriter
from backend.core.security import LoginLimiter
from backend.domains.ops.log_query import query_system_logs_db
from backend.domains.assets.repo import PostgresAssetRepo
from backend.domains.auth.models import CreateUserRequest
from backend.domains.auth.repo import PostgresAuthRepo
from backend.domains.auth.service import AuthService
from backend.domains.credits.models import CreateRedeemBatchRequest
from backend.domains.credits.repo import PostgresCreditRepo
from backend.domains.credits.service import CreditService
from backend.domains.packages.repo import PostgresPackageRepo
from backend.domains.scenes.repo import PostgresSceneRepo
from backend.domains.settings.repo import PostgresSettingsRepo
from backend.engine.contracts import ExternalReceiptState
from backend.engine.queue import PostgresRunStore
from backend.migrations.runner import apply_migrations

try:
    import psycopg  # type: ignore[import-not-found]  # noqa: F401
    import psycopg_pool  # type: ignore[import-not-found]  # noqa: F401

    HAS_PSYCOPG = True
except Exception:
    HAS_PSYCOPG = False


def _find_pg_bin(exe: str) -> str | None:
    found = shutil.which(exe)
    if found:
        return found
    for candidate_dir in (
        Path(r"F:\soft\PostgreSQL\bin"),
        Path(r"C:\Program Files\PostgreSQL\19\bin"),
        Path(r"D:\Program Files\PostgreSQL\19\bin"),
    ):
        cand = candidate_dir / exe
        if cand.is_file():
            return str(cand)
    return None


INITDB = _find_pg_bin("initdb.exe")
PG_CTL = _find_pg_bin("pg_ctl.exe")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _run_async(coro):
    # psycopg async on Windows requires SelectorEventLoop.
    loop_factory = getattr(asyncio, "SelectorEventLoop", None)
    if loop_factory is not None:
        with asyncio.Runner(loop_factory=loop_factory) as runner:
            return runner.run(coro)
    return asyncio.run(coro)


@unittest.skipUnless(HAS_PSYCOPG and INITDB and PG_CTL, "requires psycopg==3.3.10, psycopg_pool, and local PostgreSQL 19 initdb/pg_ctl")
class LivePostgres19IntegrationTests(unittest.TestCase):
    _tmp_dir: tempfile.TemporaryDirectory[str] | None = None
    _pgdata: Path | None = None
    _port: int = 0
    _dsn: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        assert INITDB and PG_CTL
        cls._tmp_dir = tempfile.TemporaryDirectory(prefix="zane_pg19_test_")
        base = Path(cls._tmp_dir.name)
        cls._pgdata = base / "pgdata"
        pwfile = base / "pw.txt"
        pwfile.write_text("zane_test_pw\n", encoding="utf-8")
        cls._port = _free_port()

        subprocess.run(
            [
                INITDB,
                "-D",
                str(cls._pgdata),
                "-U",
                "postgres",
                "-A",
                "trust",
                "-E",
                "UTF8",
                "--no-locale",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        pg_log = base / "pg19.log"
        # Do not capture stdout/stderr on pg_ctl start (Windows postgres.exe inherits pipe handles).
        proc = subprocess.run(
            [
                PG_CTL,
                "-D",
                str(cls._pgdata),
                "-l",
                str(pg_log),
                "-w",
                "-t",
                "30",
                "-o",
                f"-h 127.0.0.1 -p {cls._port} -F",
                "start",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if proc.returncode != 0:
            log_txt = pg_log.read_text(encoding="utf-8", errors="replace") if pg_log.is_file() else ""
            raise RuntimeError(f"pg_ctl start failed ({proc.returncode}):\n{log_txt}")
        cls._dsn = f"postgresql://postgres@127.0.0.1:{cls._port}/postgres"

        async def migrate() -> None:
            db = Database(cls._dsn, min_size=1, max_size=4)
            await db.open()
            try:
                async with db.write_tx() as cur:
                    v1 = await apply_migrations(cur)
                    assert v1 == [1, 2, 3], f"expected initial migrations [1, 2, 3], got {v1}"
                # Idempotent second run applies nothing
                async with db.write_tx() as cur:
                    v2 = await apply_migrations(cur)
                    assert v2 == [], f"expected no pending migrations, got {v2}"
            finally:
                await db.close()

        _run_async(migrate())

    @classmethod
    def tearDownClass(cls) -> None:
        if PG_CTL and cls._pgdata and cls._pgdata.exists():
            subprocess.run(
                [PG_CTL, "-D", str(cls._pgdata), "-m", "immediate", "stop"],
                check=False,
                capture_output=True,
                text=True,
            )
        if cls._tmp_dir is not None:
            cls._tmp_dir.cleanup()

    def test_end_to_end_live_pg19_m0_m1_m2_m3_workflows(self) -> None:
        async def scenario() -> None:
            db = Database(self._dsn, min_size=2, max_size=6)
            await db.open()
            try:
                auth_repo = PostgresAuthRepo(db)
                credit_repo = PostgresCreditRepo(db)
                settings_repo = PostgresSettingsRepo(db)
                scene_repo = PostgresSceneRepo(db)
                asset_repo = PostgresAssetRepo(db)
                run_store = PostgresRunStore(db)

                auth_svc = AuthService(auth_repo, credit_port=credit_repo, login_limiter=LoginLimiter())
                credit_svc = CreditService(credit_repo)

                # 1) M1 Auth + trigger + pin_identity/pin_admin
                admin = await auth_svc.create_user(
                    CreateUserRequest(username="pgadmin", displayName="PG Admin", password="AdminPassword1!", role="admin"),
                    actor_id=None,
                )
                u1 = await auth_svc.create_user(
                    CreateUserRequest(username="pguser1", displayName="PG User1", password="UserPassword1!", role="user", sceneIds=["s-live"]),
                    actor_id=admin.id,
                )
                _, adm_cookie = await auth_svc.login("pgadmin", "AdminPassword1!", client_ip="127.0.0.1")
                _, u1_cookie = await auth_svc.login("pguser1", "UserPassword1!", client_ip="127.0.0.1")

                from backend.core.security import hash_token

                async with db.write_tx() as cur:
                    adm_pin = await auth_repo.pin_admin_in_tx(cur, hash_token(adm_cookie), admin.id)
                    self.assertEqual((adm_pin[0], adm_pin[1]), (admin.id, "OK"))
                    non_adm = await auth_repo.pin_admin_in_tx(cur, hash_token(u1_cookie), None)
                    self.assertEqual(non_adm[1], "ADMIN_REQUIRED")

                # 2) M1 Credits: missing credit_accounts row (expected_revision=0) -> revision=1 + CDK redeem/void + Qwen settings
                applied, entry, rev = await credit_repo.apply_delta(
                    user_id=u1.id,
                    delta_units=800,
                    kind="adjust",
                    ref_type="user",
                    ref_id=u1.id,
                    idempotency_key="live-seed-u1",
                    actor_user_id=admin.id,
                    note="live grant",
                    expected_revision=0,
                )
                self.assertTrue(applied)
                self.assertEqual((entry.balance_after_units, rev), (800, 1))

                exp = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat().replace("+00:00", "Z")
                batch_res = await credit_svc.create_batch(
                    CreateRedeemBatchRequest(batchId="live-b1", name="实库卡密", faceValue=2.0, count=1, expiresAt=exp),
                    actor_id=admin.id,
                )
                self.assertTrue(batch_res.created)
                redeem_res = await credit_svc.redeem(u1.id, batch_res.codes[0])
                self.assertEqual(redeem_res.balance.balance, 10.0)  # 1000 li

                s_upd = await settings_repo.put_checked(
                    "qwen-tts",
                    0,
                    {"enabled": True, "pythonPath": "/usr/bin/python3", "runnerPath": "/runner.py", "modelPath": "/models", "device": "cpu", "timeoutSeconds": 20},
                )
                self.assertEqual(s_upd.revision, 1)

                # 3) M2 Scenes concurrent updates + concurrent same publication_id publish race + Assets & Clips
                await scene_repo.create_preset("p-live", "LivePreset", {"v": ["a"]})
                await scene_repo.create_scene(
                    "s-live",
                    "Live Scene",
                    1,
                    {"scene": {"title": "Live"}, "workflow": {"sceneId": "s-live", "inputs": [{"key": "x", "optionPresetId": "p-live"}], "steps": [{"id": "st1", "name": "St1", "kind": "code"}]}},
                )
                await scene_repo.create_scene("s-live-2", "Live Scene 2", 2, {"scene": {"title": "L2"}, "workflow": {"sceneId": "s-live-2", "steps": []}})

                up1, up2 = await asyncio.gather(
                    scene_repo.update_scene("s-live", expected_revision=1, name="Live v2", sort_order=None, draft=None),
                    scene_repo.update_scene("s-live-2", expected_revision=1, name="Live2 v2", sort_order=None, draft=None),
                )
                self.assertEqual((up1.revision, up2.revision), (2, 2))

                pub_a, pub_b = await asyncio.gather(
                    scene_repo.publish_scene("s-live", expected_revision=2, publication_id="pub-live-race", published_by=admin.id),
                    scene_repo.publish_scene("s-live", expected_revision=2, publication_id="pub-live-race", published_by=admin.id),
                )
                self.assertEqual(sum(1 for x in (pub_a[0], pub_b[0]) if x), 1)

                a_row = await asset_repo.upsert_uploaded_asset(
                    asset_id="asset-live-1",
                    project="live-proj",
                    owner_user_id=u1.id,
                    kind="video",
                    blob_relpath="asset-live-1/clip.mp4",
                    version_record={"relpath": "asset-live-1/clip.mp4", "filename": "clip.mp4", "sizeBytes": 16},
                    name="LiveClip",
                    expected_revision=None,
                )
                self.assertEqual(a_row.revision, 1)

                # 4) M3 Runs: failed paid submit rolls back atomically; SKIP LOCKED concurrent claim; external receipt race; settle + outbox
                fail_rid = uuid4()
                with self.assertRaises(ApiError) as low_err:
                    await run_store.submit_run(
                        run_id=fail_rid,
                        project_key="live",
                        scene_id="s-live",
                        scene_version=1,
                        owner_user_id=u1.id,
                        package_run_id=None,
                        resumed_from_run_id=None,
                        rerun_from_run_id=None,
                        step_count=1,
                        max_reserved_credits=5000,
                        submission={},
                        snapshot={"workflow": {"steps": []}, "stepStates": {}},
                    )
                self.assertEqual(low_err.exception.code, "CREDIT_INSUFFICIENT")
                self.assertIsNone(await run_store.get_run(fail_rid))

                rid_a, rid_b = uuid4(), uuid4()
                await run_store.submit_run(
                    run_id=rid_a,
                    project_key="live",
                    scene_id="s-live",
                    scene_version=1,
                    owner_user_id=u1.id,
                    package_run_id=None,
                    resumed_from_run_id=None,
                    rerun_from_run_id=None,
                    step_count=1,
                    max_reserved_credits=400,
                    submission={},
                    snapshot={"workflow": {"steps": [{"id": "s1", "capability": "core.code"}]}, "stepStates": {}},
                )
                await run_store.submit_run(
                    run_id=rid_b,
                    project_key="live",
                    scene_id="s-live",
                    scene_version=1,
                    owner_user_id=u1.id,
                    package_run_id=None,
                    resumed_from_run_id=None,
                    rerun_from_run_id=None,
                    step_count=1,
                    max_reserved_credits=0,
                    submission={},
                    snapshot={"workflow": {"steps": []}, "stepStates": {}},
                )
                c1, c2 = await asyncio.gather(
                    run_store.claim_next("live", uuid4(), 30),
                    run_store.claim_next("live", uuid4(), 30),
                )
                assert c1 is not None and c2 is not None
                self.assertNotEqual(c1.run_id, c2.run_id)

                # External receipt concurrent race on exact (run_id, step_id, item_key)
                w1, w2 = await asyncio.gather(
                    run_store.begin_external_submit(c1.run_id, "s1", "single", provider="core.comfyui"),
                    run_store.begin_external_submit(c1.run_id, "s1", "single", provider="core.comfyui"),
                )
                self.assertEqual(sum(1 for won, _ in (w1, w2) if won), 1)

                # Waiting review -> approve -> re-claim -> finalize refund-only
                run_with_tok = c1 if c1.run_id == rid_a else c2
                run_other = c2 if c1.run_id == rid_a else c1
                assert run_with_tok.claim_token is not None and run_other.claim_token is not None

                await run_store.create_subscription(
                    subscription_id="live-sub-1",
                    owner_user_id=u1.id,
                    project_key="live",
                    run_kind="scene",
                    run_id=str(rid_a),
                    statuses=["waiting", "completed"],
                    context={},
                )
                await run_store.enter_waiting(
                    rid_a,
                    run_with_tok.claim_token,
                    review_id="rev-live",
                    step_id="s1",
                    step_index=0,
                    step_snapshot={"status": "waiting"},
                    run_snapshot={"workflow": {"steps": []}, "stepStates": {}},
                )
                await run_store.resolve_review(rid_a, review_id="rev-live", decision="approve", actor_user_id=admin.id, note="ok")
                reclaimed = await run_store.claim_next("live", uuid4(), 30)
                assert reclaimed is not None and reclaimed.run_id == rid_a and reclaimed.claim_token is not None
                done_a = await run_store.finalize_run(
                    rid_a,
                    reclaimed.claim_token,
                    status="completed",
                    actual_charged_credits=150,
                    output_count=1,
                    run_snapshot={"workflow": {"steps": []}, "stepStates": {}},
                )
                self.assertEqual((done_a.status, done_a.settled_credits), ("completed", 150))
                # u1 balance: 1000 - 400 + 250 = 850 li (8.50 yuan)
                self.assertEqual((await credit_svc.balance(u1.id)).balance, 8.5)

                # Cancel running run_other -> cancelling -> worker finalizes cleanly satisfying PG CHECK constraint
                await run_store.request_cancel(run_other.run_id, reason="stop")
                done_b = await run_store.finalize_run(
                    run_other.run_id,
                    run_other.claim_token,
                    status="completed",
                    actual_charged_credits=0,
                    output_count=0,
                    run_snapshot={"workflow": {"steps": []}, "stepStates": {}},
                )
                self.assertEqual(done_b.status, "cancelled")

                # Force lease expiry on a fresh run and verify recover_expired -> 'stale'
                rid_s = uuid4()
                await run_store.submit_run(
                    run_id=rid_s,
                    project_key="live-stale",
                    scene_id="s-live",
                    scene_version=1,
                    owner_user_id=None,
                    package_run_id=None,
                    resumed_from_run_id=None,
                    rerun_from_run_id=None,
                    step_count=0,
                    max_reserved_credits=0,
                    submission={},
                    snapshot={"workflow": {"steps": []}, "stepStates": {}},
                )
                cs = await run_store.claim_next("live-stale", uuid4(), 5)
                assert cs is not None
                async with db.write_tx() as cur:
                    await cur.execute("UPDATE runs SET lease_until = clock_timestamp() - interval '10 seconds' WHERE run_id = %s", (str(rid_s),))
                self.assertEqual(await run_store.recover_expired("live-stale"), 1)
                stale_row = await run_store.get_run(rid_s)
                assert stale_row is not None
                self.assertEqual((stale_row.status, stale_row.claim_token, stale_row.lease_until), ("stale", None, None))

                # Outbox claim & delivery + ledger reconciliation
                obx = await run_store.claim_outbox(limit=10)
                self.assertEqual([o.event_status for o in obx], ["waiting", "completed"])
                for o in obx:
                    assert o.claim_token is not None
                    await run_store.record_outbox_attempt(o.outbox_id, o.claim_token, outcome="delivered")

                # 5) M4 Code packages: configs CAS, KV CAS, single-tx reserve rollback & refund-only settle, legacy archive
                pkg_repo = PostgresPackageRepo(db)
                cfg1 = await pkg_repo.upsert_config("drama_pilot", expected_revision=0, config={"enabled": True})
                self.assertEqual(cfg1.revision, 1)
                kv1 = await pkg_repo.kv_set("drama_pilot", "k1", value={"ok": True}, expected_revision=0)
                self.assertEqual(kv1.revision, 1)

                with self.assertRaises(ApiError) as pkg_low:
                    await pkg_repo.create_package_run(
                        package_run_id="pg-pkg-low",
                        package_id="drama_pilot",
                        owner_user_id=u1.id,
                        billable=True,
                        max_reserved_credits=5000,
                        snapshot={},
                    )
                self.assertEqual(pkg_low.exception.code, "CREDIT_INSUFFICIENT")
                self.assertIsNone(await pkg_repo.get_package_run("pg-pkg-low"))

                await pkg_repo.create_package_run(
                    package_run_id="pg-pkg-1",
                    package_id="drama_pilot",
                    owner_user_id=u1.id,
                    billable=True,
                    max_reserved_credits=300,
                    snapshot={"inputs": {}},
                )
                fin_pkg = await pkg_repo.finalize_package_run(
                    "pg-pkg-1",
                    status="completed",
                    billable=True,
                    actual_charged_credits=120,
                    snapshot={"result": {"ok": True}},
                )
                self.assertEqual((fin_pkg.status, fin_pkg.settled_credits), ("completed", 120))
                # Duplicate finalize on already terminal run is idempotent and keeps status/settled_credits/revision
                fin_dup = await pkg_repo.finalize_package_run(
                    "pg-pkg-1",
                    status="failed",
                    billable=True,
                    actual_charged_credits=300,
                    snapshot={"overwritten": True},
                )
                self.assertEqual((fin_dup.status, fin_dup.settled_credits, fin_dup.revision), ("completed", 120, fin_pkg.revision))

                # Concurrent duplicate create_package_run must yield 1 success + 1 409 PACKAGE_RUN_ALREADY_EXISTS (never 500 UniqueViolation)
                race_res = await asyncio.gather(
                    pkg_repo.create_package_run(
                        package_run_id="pg-pkg-race",
                        package_id="drama_pilot",
                        owner_user_id=u1.id,
                        billable=True,
                        max_reserved_credits=200,
                        snapshot={"inputs": {"race": 1}},
                    ),
                    pkg_repo.create_package_run(
                        package_run_id="pg-pkg-race",
                        package_id="drama_pilot",
                        owner_user_id=u1.id,
                        billable=True,
                        max_reserved_credits=200,
                        snapshot={"inputs": {"race": 2}},
                    ),
                    return_exceptions=True,
                )
                ok_races = [r for r in race_res if not isinstance(r, BaseException)]
                err_races = [r for r in race_res if isinstance(r, ApiError)]
                self.assertEqual(len(ok_races), 1)
                self.assertEqual(len(err_races), 1)
                self.assertEqual(err_races[0].code, "PACKAGE_RUN_ALREADY_EXISTS")
                fin_race = await pkg_repo.finalize_package_run(
                    "pg-pkg-race",
                    status="completed",
                    billable=True,
                    actual_charged_credits=0,
                    snapshot={"result": {"race": "done"}},
                )
                self.assertEqual((fin_race.status, fin_race.settled_credits), ("completed", 0))
                # u1 balance after M3 (850) - 300 + 180 refund = 730 li (7.30 yuan) after full race refund
                self.assertEqual((await credit_svc.balance(u1.id)).balance, 7.3)

                await pkg_repo.put_archive(
                    kind="package_run",
                    archive_id="pg-arch-1",
                    owner_user_id=u1.id,
                    created_at="2026-12-09T00:00:00Z",
                    snapshot={"legacy": True},
                )
                got_arch = await pkg_repo.get_archive("package_run", "pg-arch-1")
                self.assertIsNotNone(got_arch)

                rec = await credit_svc.reconciliation()
                self.assertTrue(rec.healthy)
                self.assertGreaterEqual(rec.totals["accounts"], 1)
                self.assertGreaterEqual(len(rec.accounts), 1)
                batches_list = await credit_svc.list_batches()
                self.assertGreaterEqual(batches_list.batches[0].redeemed, 1)
                batch_codes = await credit_svc.list_codes(batches_list.batches[0].batchId)
                self.assertGreaterEqual(batch_codes.counts["redeemed"], 1)

                filtered_assets = await asset_repo.list_assets(
                    project="live-proj",
                    owner_user_id=u1.id,
                    archived=None,
                    kind="video",
                    q="LiveClip",
                    category="material",
                    group="",
                    tag=None,
                    limit=10,
                    after_updated_at=None,
                    after_asset_id=None,
                )
                self.assertGreaterEqual(len(filtered_assets), 1)
                self.assertGreaterEqual(
                    await asset_repo.count_assets(project="live-proj", category="material", q="LiveClip"), 1
                )
                filtered_runs = await run_store.list_runs(
                    project_key=None,
                    owner_user_id=None,
                    status=None,
                    scene_id="s-live",
                    query=str(rid_a),
                    limit=10,
                    after_created_at=None,
                    after_run_id=None,
                )
                self.assertEqual(len(filtered_runs), 1)
            finally:
                await db.close()

        _run_async(scenario())

    def test_system_logs_persist_filter_and_cursor(self) -> None:
        """Durable log rows survive the writer, filter by identity, and page by keyset."""

        async def scenario() -> None:
            db = Database(self._dsn, min_size=1, max_size=4)
            await db.open()
            runtime = LogRuntime(
                capacity=50,
                level_floor="info",
                dsn=None,
                db_enabled=False,
                max_rows=1000,
                retention_days=1,
                release_id="pg-test",
                stderr=False,
            )
            writer = LogWriter(
                self._dsn,
                max_rows=1000,
                retention_days=1,
                release_id="pg-test",
            )
            try:
                stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
                for index in range(5):
                    record = runtime.buffer.append(
                        time=stamp,
                        level="error" if index % 2 else "info",
                        event="test.pg",
                        fields={
                            "runId": "run-1",
                            "sceneId": "scene-1",
                            "requestId": "req-1",
                            "n": index,
                        },
                    )
                    writer.enqueue(record)
                self.assertTrue(writer.flush(timeout=10.0))

                first = await query_system_logs_db(
                    db, LogFilter(event="test.pg"), limit=2, cursor=None, max_rows=1000
                )
                self.assertEqual(first["total"], 5)
                self.assertEqual(len(first["entries"]), 2)
                self.assertTrue(first["hasMore"])
                self.assertIsNotNone(first["nextCursor"])

                second = await query_system_logs_db(
                    db, LogFilter(event="test.pg"), limit=2, cursor=first["nextCursor"], max_rows=1000
                )
                first_sequences = {entry["sequence"] for entry in first["entries"]}
                second_sequences = {entry["sequence"] for entry in second["entries"]}
                self.assertFalse(first_sequences & second_sequences)

                errors = await query_system_logs_db(
                    db, LogFilter(event="test.pg", level="error"), limit=10, cursor=None, max_rows=1000
                )
                self.assertTrue(errors["entries"])
                self.assertTrue(all(entry["level"] == "error" for entry in errors["entries"]))

                by_run = await query_system_logs_db(
                    db, LogFilter(run_id="run-1"), limit=10, cursor=None, max_rows=1000
                )
                self.assertGreaterEqual(by_run["total"], 5)

                by_request = await query_system_logs_db(
                    db, LogFilter(request_id="req-1"), limit=10, cursor=None, max_rows=1000
                )
                self.assertGreaterEqual(by_request["total"], 5)
            finally:
                writer.close(timeout=5.0)
                await db.close()

        _run_async(scenario())


if __name__ == "__main__":
    unittest.main()
