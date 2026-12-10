"""Comprehensive M3 tests: engine, receipt ambiguity, leases, carry, rerun, GPU RW-lock, SSE, outbox, MCP."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from uuid import UUID, uuid4

import httpx

from backend.app import create_app
from backend.contracts.openapi import generate_typescript_types
from backend.core.config import BackendSettings
from backend.core.security import LoginLimiter
from backend.domains.auth.models import CreateUserRequest
from backend.domains.auth.repo import MemoryAuthRepo
from backend.domains.auth.service import AuthService
from backend.domains.credits.repo import MemoryCreditRepo
from backend.domains.credits.service import CreditService
from backend.domains.runs.service import RunService
from backend.engine.contracts import (
    CORE_CAPABILITY_IDS,
    ExternalReceiptRecord,
    ExternalReceiptState,
    ProviderContext,
    ProviderOutcome,
    ProviderRegistry,
    validate_capability_id,
)
from backend.engine.executor import WorkflowExecutor, diff_run_wire
from backend.engine.http_client import ExternalTransportError, SafeHttpClient
from backend.engine.providers.core import (
    ComfyUiProvider,
    DirectLlmProvider,
    HttpRequestProvider,
    build_default_provider_registry,
)
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler

ROOT = Path(__file__).resolve().parents[1]


class _FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


class _FlakyExternalProvider:
    capability_id = "core.http_request"
    gpu_mode = "none"
    external_receipt_required = True

    def __init__(self) -> None:
        self.submits = 0
        self.polls = 0
        self.mode = "unknown_first"

    async def validate_config(self, config: dict) -> None:
        pass

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        if ctx.existing_receipt is not None:
            self.polls += 1
            if self.mode == "still_unknown":
                return ProviderOutcome(
                    status="failed",
                    external_id=ctx.existing_receipt.external_id,
                    outcome_unknown=True,
                    error_code="STILL_UNKNOWN",
                    error_message="poll returned unknown",
                    receipt_state=ExternalReceiptState.UNKNOWN,
                )
            return ProviderOutcome(
                status="completed",
                outputs={"ok": True, "viaPoll": True},
                external_id=ctx.existing_receipt.external_id or "ext-123",
                receipt_state=ExternalReceiptState.COMPLETED,
            )

        self.submits += 1
        if self.mode == "unknown_first":
            return ProviderOutcome(
                status="failed",
                external_id="ext-123",
                outcome_unknown=True,
                error_code="EXTERNAL_OUTCOME_UNKNOWN",
                error_message="read timeout after POST",
                receipt_state=ExternalReceiptState.UNKNOWN,
            )
        return ProviderOutcome(status="failed", outcome_unknown=False, error_code="BAD_INPUT", error_message="hard 400")


class _FallbackTrackerProvider:
    capability_id = "core.llm"
    gpu_mode = "none"
    external_receipt_required = False

    def __init__(self) -> None:
        self.calls = 0

    async def validate_config(self, config: dict) -> None:
        pass

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome:
        self.calls += 1
        return ProviderOutcome(status="completed", outputs={"fallbackUsed": True, "text": "fb"})


def _build_m3_stack(tmp_dir: str):
    clk = _FakeClock()
    auth_repo = MemoryAuthRepo(clock=clk)
    credit_repo = MemoryCreditRepo(clock=clk)
    auth_svc = AuthService(auth_repo, login_limiter=LoginLimiter(max_attempts=10), clock=clk)
    credit_svc = CreditService(credit_repo, clock=clk)
    store = MemoryRunStore(credit_repo=credit_repo, clock=clk)
    providers = build_default_provider_registry()
    scheduler = ResourceScheduler()
    executor = WorkflowExecutor(store, providers, scheduler)
    run_svc = RunService(store, executor=executor, max_active_runs_per_user=2)

    src = Path(tmp_dir) / "src"
    src.mkdir(parents=True, exist_ok=True)
    data = Path(tmp_dir) / "data"
    settings = BackendSettings(source_root=src, data_dir=data, release_id="m3-test")
    admin_app = create_app(
        settings,
        auth_service=auth_svc,
        credit_service=credit_svc,
        run_service=run_svc,
        trusted_origin="http://admin.local",
        public_user_only=False,
    )
    public_app = create_app(
        settings,
        auth_service=auth_svc,
        credit_service=credit_svc,
        run_service=run_svc,
        trusted_origin="http://public.local",
        public_user_only=True,
    )
    return clk, auth_repo, credit_repo, auth_svc, credit_svc, store, providers, scheduler, executor, run_svc, admin_app, public_app


class EnginePrimitivesAndReceiptsTests(unittest.TestCase):
    def test_7_capabilities_http_client_ssrf_redirects_and_gpu_scheduler(self) -> None:
        self.assertEqual(len(CORE_CAPABILITY_IDS), 7)
        with self.assertRaises(Exception) as ret_err:
            validate_capability_id("media.video_concat")
        self.assertEqual(ret_err.exception.status_code, 410)

        async def run() -> None:
            # SafeHttpClient: redirect blocked + read timeout on POST marks outcome_unknown=True
            async def handler(request: httpx.Request) -> httpx.Response:
                if request.url.path == "/redirect":
                    return httpx.Response(302, headers={"Location": "http://127.0.0.1/evil"})
                if request.url.path == "/timeout":
                    raise httpx.ReadTimeout("socket dropped after submit", request=request)
                return httpx.Response(200, json={"ok": True})

            client = SafeHttpClient(
                transport=httpx.MockTransport(handler),
                resolver=lambda _h, _p: ["93.184.216.34"],
            )
            try:
                with self.assertRaises(ExternalTransportError) as redir_err:
                    await client.request("GET", "https://example.com/redirect")
                self.assertEqual((redir_err.exception.code, redir_err.exception.outcome_unknown), ("REDIRECT_BLOCKED", False))

                with self.assertRaises(ExternalTransportError) as unk_err:
                    await client.request("POST", "https://example.com/timeout", json_body={"a": 1})
                self.assertEqual((unk_err.exception.code, unk_err.exception.outcome_unknown), ("EXTERNAL_OUTCOME_UNKNOWN", True))
            finally:
                await client.aclose()

            # ResourceScheduler: shared ComfyUI concurrent + writer-priority exclusive calls on_before_exclusive
            events: list[str] = []
            sched = ResourceScheduler(
                comfy_per_base_url_limit=2,
                on_before_exclusive=lambda: asyncio.sleep(0, result=events.append("vram_released")) and asyncio.sleep(0),
            )
            # Clean async hook helper
            released: list[str] = []

            async def release_hook() -> None:
                released.append("released")

            sched2 = ResourceScheduler(comfy_per_base_url_limit=2, on_before_exclusive=release_hook)

            async def shared_task(name: str) -> None:
                async with sched2.acquire_gpu("shared", base_url="http://comfy1:8188"):
                    released.append(f"{name}_start")
                    await asyncio.sleep(0.02)
                    released.append(f"{name}_end")

            async def excl_task() -> None:
                await asyncio.sleep(0.005)
                async with sched2.acquire_gpu("exclusive"):
                    released.append("excl_start")
                    await asyncio.sleep(0.01)
                    released.append("excl_end")

            await asyncio.gather(shared_task("c1"), shared_task("c2"), excl_task())
            # Both shared finished before exclusive ran; vram_released ran strictly right before excl_start
            excl_idx = released.index("excl_start")
            self.assertEqual(released[excl_idx - 1], "released")
            self.assertLess(released.index("c1_end"), excl_idx)
            self.assertLess(released.index("c2_end"), excl_idx)

        asyncio.run(run())

    def test_external_receipt_blocks_retry_and_fallback_on_unknown_and_polls_on_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clk, _ar, credit_repo, _as, _cs, store, _p, sched, _ex, _rs, _aa, _pa = _build_m3_stack(tmp)

            async def run() -> None:
                flaky = _FlakyExternalProvider()
                fb = _FallbackTrackerProvider()
                reg = ProviderRegistry()
                reg.register(flaky)
                reg.register(fb)
                exec_ = WorkflowExecutor(store, reg, sched)

                wf_unknown = {
                    "steps": [
                        {
                            "id": "s1",
                            "capability": "core.http_request",
                            "execution": {"itemRetries": 3},
                            "fallback": {"capability": "core.llm"},
                        }
                    ]
                }
                rid1 = uuid4()
                await store.submit_run(
                    run_id=rid1,
                    project_key="p1",
                    scene_id="sc1",
                    scene_version=1,
                    owner_user_id=None,
                    package_run_id=None,
                    resumed_from_run_id=None,
                    rerun_from_run_id=None,
                    step_count=1,
                    max_reserved_credits=0,
                    submission={},
                    snapshot={"workflow": wf_unknown, "stepStates": {}},
                )
                claimed1 = await store.claim_next("p1", uuid4(), 30)
                assert claimed1 is not None
                out1 = await exec_.execute_claimed(claimed1)
                self.assertEqual(out1.status, "failed")
                # Strictly 1 submit attempt (itemRetries blocked) and 0 fallback calls!
                self.assertEqual(flaky.submits, 1)
                self.assertEqual(fb.calls, 0)

                # Simultaneous duplicate begin_external_submit on same (run_id, step, item) -> 1 winner + 1 existing receipt
                rid2 = uuid4()
                won_a, _ = await store.begin_external_submit(rid2, "s1", "single", provider="core.http_request")
                won_b, rec_b = await store.begin_external_submit(rid2, "s1", "single", provider="core.http_request")
                self.assertTrue(won_a)
                self.assertFalse(won_b)
                self.assertEqual(rec_b.state, ExternalReceiptState.SUBMITTING)

                # Unambiguous failure (outcome_unknown=False) DOES invoke fallback cleanly
                flaky.mode = "hard_400"
                wf_hard_fail = {
                    "steps": [
                        {
                            "id": "s1",
                            "capability": "core.http_request",
                            "execution": {"itemRetries": 1},
                            "fallback": {"capability": "core.llm"},
                        }
                    ]
                }
                rid3 = uuid4()
                await store.submit_run(
                    run_id=rid3,
                    project_key="p1",
                    scene_id="sc1",
                    scene_version=1,
                    owner_user_id=None,
                    package_run_id=None,
                    resumed_from_run_id=None,
                    rerun_from_run_id=None,
                    step_count=1,
                    max_reserved_credits=0,
                    submission={},
                    snapshot={"workflow": wf_hard_fail, "stepStates": {}},
                )
                claimed3 = await store.claim_next("p1", uuid4(), 30)
                assert claimed3 is not None
                out3 = await exec_.execute_claimed(claimed3)
                self.assertEqual(out3.status, "completed")
                # 1 submit from unknown_first + 2 attempts (initial + itemRetries=1) from hard_400
                self.assertEqual(flaky.submits, 3)
                self.assertEqual(fb.calls, 1)

                # Built-in HTTP providers must NEVER re-POST when existing_receipt has external_id=None
                http_calls = 0

                async def counting_handler(request: httpx.Request) -> httpx.Response:
                    nonlocal http_calls
                    http_calls += 1
                    return httpx.Response(200, json={"ok": True})

                safe_http = SafeHttpClient(
                    transport=httpx.MockTransport(counting_handler),
                    resolver=lambda _h, _p: ["93.184.216.34"],
                )
                try:
                    no_id_rec = ExternalReceiptRecord(
                        run_id=uuid4(),
                        step_id="s1",
                        item_key="single",
                        provider="core.http_request",
                        external_id=None,
                        state=ExternalReceiptState.UNKNOWN,
                    )
                    for prov, cfg in (
                        (ComfyUiProvider(safe_http), {"baseUrl": "https://example.com"}),
                        (DirectLlmProvider(safe_http), {"endpoint": "https://example.com/v1"}),
                        (HttpRequestProvider(safe_http), {"url": "https://example.com/hook"}),
                    ):
                        res = await prov.execute(
                            ProviderContext(
                                run_id=no_id_rec.run_id,
                                step_id="s1",
                                item_key="single",
                                inputs={},
                                config=cfg,
                                cancel_event=asyncio.Event(),
                                existing_receipt=no_id_rec,
                            )
                        )
                        self.assertEqual((res.status, res.outcome_unknown, res.receipt_state), ("failed", True, ExternalReceiptState.UNKNOWN))
                    self.assertEqual(http_calls, 0)
                finally:
                    await safe_http.aclose()

            asyncio.run(run())


class RunLifecycleCreditRerunSseAndOutboxTests(unittest.TestCase):
    def test_reserve_rollback_for_each_carry_review_cancel_rerun_sse_and_outbox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clk, _ar, credit_repo, auth_svc, credit_svc, store, _p, _sc, exec_, _rs, admin_app, public_app = _build_m3_stack(tmp)

            async def run() -> None:
                admin = await auth_svc.create_user(
                    CreateUserRequest(username="radmin", displayName="RunAdmin", password="AdminPassword1!", role="admin"),
                    actor_id=None,
                )
                u1 = await auth_svc.create_user(
                    CreateUserRequest(username="ruser1", displayName="RU1", password="UserPassword1!", role="user"),
                    actor_id=admin.id,
                )
                u2 = await auth_svc.create_user(
                    CreateUserRequest(username="ruser2", displayName="RU2", password="UserPassword1!", role="user"),
                    actor_id=admin.id,
                )
                await credit_repo.apply_delta(
                    user_id=u1.id,
                    delta_units=1000,
                    kind="adjust",
                    ref_type="user",
                    ref_id=u1.id,
                    idempotency_key="seed-u1",
                    actor_user_id=admin.id,
                    note="seed",
                )
                adm_tok = (await auth_svc.create_api_token(admin.id, "adm")).token
                u1_tok = (await auth_svc.create_api_token(u1.id, "u1")).token
                u2_tok = (await auth_svc.create_api_token(u2.id, "u2")).token
                adm_h = {"Authorization": f"Bearer {adm_tok}"}
                u1_h = {"Authorization": f"Bearer {u1_tok}"}
                u2_h = {"Authorization": f"Bearer {u2_tok}"}

                async with (
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=admin_app), base_url="http://admin.local") as ac,
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=public_app), base_url="http://public.local") as pc,
                ):
                    # 1) Paid submission insufficient credits -> 402 CREDIT_INSUFFICIENT with shortfall, zero run created
                    r_no_cred = await pc.post(
                        "/api/v1/self/runs",
                        headers=u2_h,
                        json={"runId": str(uuid4()), "sceneId": "sc1", "maxReservedCreditsUnits": 500, "workflow": {"steps": [{"id": "s1", "capability": "core.code"}]}},
                    )
                    self.assertEqual((r_no_cred.status_code, r_no_cred.json()["code"]), (402, "CREDIT_INSUFFICIENT"))
                    self.assertEqual((await pc.get("/api/v1/self/runs", headers=u2_h)).json()["items"], [])

                    # 2) Submit for_each + carry + review + final step with maxReservedCreditsUnits=600
                    wf = {
                        "steps": [
                            {
                                "id": "gen_shots",
                                "capability": "core.code",
                                "unitCredits": 100,
                                "execution": {
                                    "mode": "for_each",
                                    "sourceRef": "input.shots",
                                    "carry": {"initialSourceRef": "input.seed", "outputKey": "val"},
                                },
                                "inputs": [{"key": "val", "sourceRef": "item"}],
                            },
                            {"id": "human_gate", "kind": "review", "reviewId": "rev-1"},
                            {
                                "id": "final_cut",
                                "capability": "core.tela",
                                "unitCredits": 200,
                                "inputs": [{"key": "shots", "sourceRef": "step.gen_shots.outputs.items"}],
                            },
                        ]
                    }
                    rid = str(uuid4())
                    r_sub = await pc.post(
                        "/api/v1/self/runs",
                        headers=u1_h,
                        json={
                            "runId": rid,
                            "projectKey": "p-main",
                            "sceneId": "sc1",
                            "maxReservedCreditsUnits": 600,
                            "inputValues": {"shots": ["a", "b"], "seed": "s0"},
                            "workflow": wf,
                        },
                    )
                    self.assertEqual((r_sub.status_code, r_sub.json()["status"]), (200, "queued"))
                    self.assertEqual((await credit_svc.balance(u1.id)).balance, 4.0)  # 1000 - 600 = 400 li = 4.0 yuan

                    # Create wake subscription for waiting & completed
                    r_wsub = await pc.post(
                        "/api/v1/self/run-subscriptions",
                        headers=u1_h,
                        json={
                            "subscriptionId": "sub-1",
                            "projectKey": "p-main",
                            "runId": rid,
                            "statuses": ["waiting", "completed"],
                        },
                    )
                    self.assertTrue(r_wsub.json()["created"])

                    # Cross-user isolation on self run
                    self.assertEqual((await pc.get(f"/api/v1/self/runs/{rid}", headers=u2_h)).status_code, 404)
                    self.assertEqual((await pc.get(f"/api/v1/self/runs/{rid}/stream", headers=u2_h)).status_code, 404)

                    # Claim and run until waiting gate
                    claimed = await store.claim_next("p-main", uuid4(), 30)
                    assert claimed is not None
                    paused = await exec_.execute_claimed(claimed)
                    self.assertEqual((paused.status, paused.review_id), ("waiting", "rev-1"))

                    # Approve review -> re-queued -> claim & finish
                    r_rev = await pc.post(
                        f"/api/v1/self/runs/{rid}/review",
                        headers=u1_h,
                        json={"reviewId": "rev-1", "decision": "approve", "note": "looks good"},
                    )
                    self.assertEqual(r_rev.json()["status"], "queued")

                    claimed2 = await store.claim_next("p-main", uuid4(), 30)
                    assert claimed2 is not None
                    finished = await exec_.execute_claimed(claimed2)
                    # Total cost: 2 items * 100 + 1 final * 200 = 400 li -> refunds 200 li -> balance = 600 li (6.0 yuan)
                    self.assertEqual((finished.status, finished.settled_credits), ("completed", 400))
                    self.assertEqual((await credit_svc.balance(u1.id)).balance, 6.0)

                    # Outbox captured both 'waiting' and 'completed' transitions & delivers via SKIP LOCKED
                    obx = await store.claim_outbox(limit=10)
                    self.assertEqual([o.event_status for o in obx], ["waiting", "completed"])
                    for item in obx:
                        assert item.claim_token is not None
                        done_obx = await store.record_outbox_attempt(item.outbox_id, item.claim_token, outcome="delivered")
                        self.assertEqual(done_obx.status, "delivered")

                    # SSE stream on completed run emits snapshot + done
                    r_sse = await pc.get(f"/api/v1/self/runs/{rid}/stream", headers=u1_h)
                    self.assertEqual(r_sse.status_code, 200)
                    self.assertIn("event: snapshot", r_sse.text)
                    self.assertIn("event: done", r_sse.text)

                    # delta-v1 diff sanity
                    ops = diff_run_wire({"runId": rid, "status": "queued", "steps": []}, {"runId": rid, "status": "completed", "steps": [{"stepId": "s1", "status": "completed"}]})
                    self.assertTrue(len(ops) >= 2)

                    # Partial rerun targeting ONLY final_cut reuses gen_shots (billable=False) and bills ONLY final_cut (200)
                    r_plan = await ac.post(
                        f"/api/v1/runs/{rid}/rerun/plan",
                        headers=adm_h,
                        json={"targetStepIds": ["final_cut"]},
                    )
                    self.assertEqual(r_plan.json()["reusedStepIds"], ["gen_shots", "human_gate"])
                    self.assertEqual(r_plan.json()["rerunStepIds"], ["final_cut"])

                    rerun_id = str(uuid4())
                    r_rerun = await ac.post(
                        f"/api/v1/runs/{rid}/rerun",
                        headers=adm_h,
                        json={"runId": rerun_id, "targetStepIds": ["final_cut"]},
                    )
                    self.assertEqual(r_rerun.status_code, 200)
                    claimed_rr = await store.claim_next("p-main", uuid4(), 30)
                    assert claimed_rr is not None
                    done_rr = await exec_.execute_claimed(claimed_rr)
                    self.assertEqual(done_rr.status, "completed")
                    # Reused gen_shots was NOT re-charged; snapshot chargedUnits only counts final_cut=200
                    self.assertEqual(done_rr.snapshot["chargedUnits"], 200)

                    # Lease expiry transitions running -> stale (never requeued)
                    stale_id = uuid4()
                    await store.submit_run(
                        run_id=stale_id,
                        project_key="p-stale",
                        scene_id="sc1",
                        scene_version=1,
                        owner_user_id=None,
                        package_run_id=None,
                        resumed_from_run_id=None,
                        rerun_from_run_id=None,
                        step_count=1,
                        max_reserved_credits=0,
                        submission={},
                        snapshot={"workflow": {"steps": []}, "stepStates": {}},
                    )
                    c_stale = await store.claim_next("p-stale", uuid4(), 10)
                    assert c_stale is not None
                    clk.now = clk.now + timedelta(seconds=15)
                    recovered = await store.recover_expired("p-stale")
                    self.assertEqual(recovered, 1)
                    stale_row = await store.get_run(stale_id)
                    assert stale_row is not None
                    self.assertEqual((stale_row.status, stale_row.claim_token), ("stale", None))
                    self.assertIsNone(await store.claim_next("p-stale", uuid4(), 10))

                    # Cooperative cancel on queued run refunds full reserved credits; dual-port isolation & MCP parity
                    c_id = str(uuid4())
                    await pc.post(
                        "/api/v1/self/runs",
                        headers=u1_h,
                        json={"runId": c_id, "sceneId": "sc1", "maxReservedCreditsUnits": 300, "workflow": {"steps": []}},
                    )
                    self.assertEqual((await credit_svc.balance(u1.id)).balance, 3.0)
                    r_can = await pc.post(f"/api/v1/self/runs/{c_id}/cancel", headers=u1_h, json={"reason": "abort"})
                    self.assertEqual(r_can.json()["status"], "cancelled")
                    self.assertEqual((await credit_svc.balance(u1.id)).balance, 6.0)

                    # Retired capability ID returns 410 LEGACY_CAPABILITY_RETIRED across admin & self routes
                    r_ret_adm = await ac.post(
                        "/api/v1/runs",
                        headers=adm_h,
                        json={"runId": str(uuid4()), "sceneId": "sc1", "workflow": {"steps": [{"id": "s1", "capability": "media.video_concat"}]}},
                    )
                    r_ret_self = await pc.post(
                        "/api/v1/self/runs",
                        headers=u1_h,
                        json={"runId": str(uuid4()), "sceneId": "sc1", "workflow": {"steps": [{"id": "s1", "capability": "comfyui.txt2img"}]}},
                    )
                    self.assertEqual((r_ret_adm.status_code, r_ret_adm.json()["code"]), (410, "LEGACY_CAPABILITY_RETIRED"))
                    self.assertEqual((r_ret_self.status_code, r_ret_self.json()["code"]), (410, "LEGACY_CAPABILITY_RETIRED"))

                    # Invalid provider config during execution fails cleanly and refunds reserved credits
                    bad_cfg_id = str(uuid4())
                    await pc.post(
                        "/api/v1/self/runs",
                        headers=u1_h,
                        json={
                            "runId": bad_cfg_id,
                            "projectKey": "p-badcfg",
                            "sceneId": "sc1",
                            "maxReservedCreditsUnits": 200,
                            "workflow": {"steps": [{"id": "s1", "capability": "core.comfyui", "config": {"baseUrl": 123}}]},
                        },
                    )
                    self.assertEqual((await credit_svc.balance(u1.id)).balance, 4.0)
                    claimed_bad = await store.claim_next("p-badcfg", uuid4(), 30)
                    assert claimed_bad is not None
                    failed_bad = await exec_.execute_claimed(claimed_bad)
                    self.assertEqual((failed_bad.status, failed_bad.settled_credits), ("failed", 0))
                    self.assertEqual((await credit_svc.balance(u1.id)).balance, 6.0)

                    # Public port blocks admin run/rerun routes + SSE stream and strips OpenAPI/TS
                    self.assertEqual((await pc.get("/api/v1/runs", headers=u1_h)).json()["code"], "PUBLIC_ENDPOINT_UNAVAILABLE")
                    self.assertEqual((await pc.get(f"/api/v1/runs/{rid}/stream", headers=u1_h)).json()["code"], "PUBLIC_ENDPOINT_UNAVAILABLE")
                    pub_oas = (await pc.get("/api/v1/openapi.json")).json()
                    self.assertIn("/api/v1/self/runs", pub_oas["paths"])
                    self.assertNotIn("/api/v1/runs/{run_id}/rerun", pub_oas["paths"])
                    ts = generate_typescript_types(pub_oas)
                    self.assertNotIn("ExecuteRerunRequest", ts)

                    # In-process MCP tool call for get_own_run
                    mcp_res = (
                        await pc.post(
                            "/mcp",
                            headers=u1_h,
                            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_own_run", "arguments": {"run_id": rid}}},
                        )
                    ).json()["result"]
                    self.assertFalse(mcp_res["isError"])
                    self.assertEqual(mcp_res["structuredContent"]["data"]["status"], "completed")

            asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
