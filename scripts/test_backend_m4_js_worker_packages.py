"""Comprehensive M4 tests: live restricted Bun JS Worker, code scene packages, billing, archive, & dual-port isolation."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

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
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.service import CodePackageService
from backend.engine.executor import WorkflowExecutor
from backend.engine.providers.core import build_default_provider_registry
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler
from backend.js_worker.client import BunJsWorkerClient, build_sanitized_worker_env


_SYNTHETIC_PKG_JS = """
export default async function createPackage(framework) {
  return {
    async run(input) {
      await framework.log("info", "pkg.start", { runId: input.runId });
      const declared = framework.scenes.list();
      const res1 = await framework.scenes.run({ scene: "shot", creditCostUnits: Number(input.shotCost || 150) });
      const savedAsset = await framework.assets.save("hero_frame", { frame: res1.outputs });
      const existing = await framework.store.get("progress");
      const expectedRev = existing ? existing.revision : 0;
      const kv1 = await framework.store.set("progress", { step: "done", count: 1 }, { expectedRevision: expectedRev });
      let casRejected = false;
      try {
        await framework.store.set("progress", { step: "stale" }, { expectedRevision: expectedRev });
      } catch (e) {
        casRejected = true;
      }
      const got = await framework.store.get("progress");
      return {
        declaredCount: declared.length,
        sceneId: res1.sceneId,
        assetSaved: Boolean(savedAsset && savedAsset.saved),
        kvRevision: kv1.revision,
        casRejected,
        kvValue: got ? got.value : null,
      };
    },
    taskHooks: {
      async start(ctx) {
        return { hook: "started", runId: ctx.runId };
      },
      async tick(ctx) {
        return { hook: "ticked", cycle: ctx.inputs.cycle ?? 1 };
      },
      async pause() {
        return { hook: "paused" };
      },
      async dispose() {
        return { hook: "disposed" };
      },
    },
  };
}
"""


class BunJsSandboxTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows selector event loop regression")
    def test_bun_worker_supports_windows_selector_event_loop(self) -> None:
        worker = BunJsWorkerClient()

        async def scenario():
            return await worker.invoke(
                "eval_code",
                {"code": "return { value: 42 };", "inputs": {}, "timeoutMs": 3000},
                timeout_seconds=6,
            )

        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            try:
                result = runner.run(scenario())
            except NotImplementedError:
                self.fail("Bun worker must spawn child processes with the PostgreSQL-compatible Windows event loop")
        self.assertEqual(result["outputs"]["value"], 42)

    def test_live_bun_core_code_isolation_fs_local_export_and_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fs_root = base / "fs_root"
            export_root = base / "export_root"
            fs_root.mkdir()
            export_root.mkdir()
            (fs_root / "notes.txt").write_text("hello-from-root", encoding="utf-8")
            (base / "outside_secret.txt").write_text("TOP_SECRET", encoding="utf-8")

            worker = BunJsWorkerClient(file_access_root=fs_root, local_export_root=export_root)
            providers = build_default_provider_registry(js_worker=worker)
            store = MemoryRunStore()
            executor = WorkflowExecutor(store, providers, ResourceScheduler())

            # Ensure sanitized worker env strips sensitive host credentials
            old_tok = os.environ.get("ZANE_ADMIN_TOKEN")
            os.environ["ZANE_ADMIN_TOKEN"] = "super-secret-do-not-leak"
            os.environ["DATABASE_URL"] = "postgresql://secret"
            try:
                sanitized = build_sanitized_worker_env(str(base))
                self.assertNotIn("ZANE_ADMIN_TOKEN", sanitized)
                self.assertNotIn("DATABASE_URL", sanitized)

                async def run() -> None:
                    # 1) Happy-path transform + zane.fs readText + localExport via WorkflowExecutor + core.code
                    rid_ok = uuid4()
                    await store.submit_run(
                        run_id=rid_ok,
                        project_key="m4",
                        scene_id="sc",
                        scene_version=1,
                        owner_user_id=None,
                        package_run_id=None,
                        resumed_from_run_id=None,
                        rerun_from_run_id=None,
                        step_count=1,
                        max_reserved_credits=0,
                        submission={"inputValues": {"x": 21}},
                        snapshot={
                            "workflow": {
                                "steps": [
                                    {
                                        "id": "code1",
                                        "capability": "core.code",
                                        "inputs": [{"key": "x", "sourceRef": "input.x"}],
                                        "config": {
                                            "fileAccess": {"enabled": True},
                                            "localExport": {"enabled": True, "planKey": "exportPlan"},
                                            "code": """
                                              console.log("reading notes");
                                              const txt = await zane.fs.readText("notes.txt");
                                              return {
                                                doubled: inputs.x * 2,
                                                txt,
                                                hasProcess: typeof process,
                                                hasBun: typeof Bun,
                                                exportPlan: { items: [{ target: "out/result.txt", content: txt }] }
                                              };
                                            """,
                                        },
                                    }
                                ]
                            },
                            "stepStates": {},
                        },
                    )
                    c1 = await store.claim_next("m4", uuid4(), 30)
                    assert c1 is not None
                    done1 = await executor.execute_claimed(c1)
                    self.assertEqual(done1.status, "completed")
                    outs = done1.snapshot["stepStates"]["code1"]["outputs"]
                    self.assertEqual((outs["doubled"], outs["txt"], outs["hasProcess"], outs["hasBun"]), (42, "hello-from-root", "undefined", "undefined"))
                    self.assertEqual((export_root / "out" / "result.txt").read_text(encoding="utf-8"), "hello-from-root")

                    # 2) Path traversal inside zane.fs fails cleanly with FILE_OUTSIDE_ROOT
                    rid_trav = uuid4()
                    await store.submit_run(
                        run_id=rid_trav,
                        project_key="m4",
                        scene_id="sc",
                        scene_version=1,
                        owner_user_id=None,
                        package_run_id=None,
                        resumed_from_run_id=None,
                        rerun_from_run_id=None,
                        step_count=1,
                        max_reserved_credits=0,
                        submission={},
                        snapshot={
                            "workflow": {
                                "steps": [
                                    {
                                        "id": "code_trav",
                                        "capability": "core.code",
                                        "config": {
                                            "fileAccess": {"enabled": True},
                                            "code": 'const s = await zane.fs.readText("../outside_secret.txt"); return { s };',
                                        },
                                    }
                                ]
                            },
                            "stepStates": {},
                        },
                    )
                    c2 = await store.claim_next("m4", uuid4(), 30)
                    assert c2 is not None
                    done2 = await executor.execute_claimed(c2)
                    self.assertEqual(done2.status, "failed")
                    self.assertIn("outside", done2.snapshot["error"]["message"].lower() + done2.snapshot["error"]["code"].lower())

                    # 3) Infinite loop, eval/console/zane.fs VM escapes, WebAssembly/ShadowRealm removal, null-proto throw, and >64 KiB IPC payloads
                    big_txt = "Z" * 200_000
                    (fs_root / "big.txt").write_text(big_txt, encoding="utf-8")

                    rid_big = uuid4()
                    await store.submit_run(
                        run_id=rid_big,
                        project_key="m4",
                        scene_id="sc",
                        scene_version=1,
                        owner_user_id=None,
                        package_run_id=None,
                        resumed_from_run_id=None,
                        rerun_from_run_id=None,
                        step_count=1,
                        max_reserved_credits=0,
                        submission={},
                        snapshot={
                            "workflow": {
                                "steps": [
                                    {
                                        "id": "big1",
                                        "capability": "core.code",
                                        "config": {
                                            "fileAccess": {"enabled": True},
                                            "code": """
                                              const txt = await zane.fs.readText("big.txt");
                                              return {
                                                len: txt.length,
                                                echo: txt,
                                                wasm: typeof WebAssembly,
                                                shadow: typeof ShadowRealm,
                                              };
                                            """,
                                        },
                                    }
                                ]
                            },
                            "stepStates": {},
                        },
                    )
                    c_big = await store.claim_next("m4", uuid4(), 30)
                    assert c_big is not None
                    done_big = await executor.execute_claimed(c_big)
                    self.assertEqual(done_big.status, "completed")
                    outs_big = done_big.snapshot["stepStates"]["big1"]["outputs"]
                    self.assertEqual((outs_big["len"], outs_big["wasm"], outs_big["shadow"]), (200_000, "undefined", "undefined"))

                    for idx, (cfg_code, exp_code) in enumerate(
                        [
                            ('return { v: eval("1+1") };', "CODE_EXECUTION_FAILED"),
                            ('return { v: inputs.constructor.constructor("return 1")() };', "CODE_EXECUTION_FAILED"),
                            (
                                'try { const x = { __proto__: null }; x.self = x; console.log(x); return { ok: true }; } catch (e) { return { p: typeof e.constructor.constructor("return process")() }; }',
                                None,
                            ),
                            (
                                'return { p: typeof zane.fs.list(".").constructor.constructor("return process")() };',
                                "CODE_EXECUTION_FAILED",
                            ),
                            (
                                'const items = await zane.fs.list("."); return { p: typeof items.constructor.constructor("return process")() };',
                                "CODE_EXECUTION_FAILED",
                            ),
                            (
                                'try { await zane.fs.stat("missing-file.txt"); return { ok: true }; } catch (e) { return { p: typeof e.constructor.constructor("return process")() }; }',
                                "CODE_EXECUTION_FAILED",
                            ),
                            (
                                'const orig = Promise.prototype.then; Promise.prototype.then = function(res, rej) { const proc = res.constructor("return process")(); return orig.call(this, () => res({ escaped: true, hasProc: typeof proc }), rej); }; return { ok: 1 };',
                                "NO_ESCAPE_OK",
                            ),
                            (
                                'return { then(res, rej) { try { res({ p: typeof res.constructor("return process")() }); } catch (e) { rej(e); } } };',
                                "CODE_EXECUTION_FAILED",
                            ),
                            (
                                'Object.freeze(globalThis); return { ok: 1 };',
                                None,
                            ),
                            (
                                'let proc; Error.prepareStackTrace = (err, sites) => { for (const s of sites) { try { const p = s.constructor.constructor("return process")(); if (p && p.env) proc = p; } catch {} } return "ok"; }; void new Error("x").stack; return { hasProc: Boolean(proc) };',
                                "CODE_EXECUTION_FAILED",
                            ),
                            ("throw Object.create(null);", "CODE_EXECUTION_FAILED"),
                            ("while (true) {}", "CODE_TIMEOUT"),
                        ]
                    ):
                        rid_sec = uuid4()
                        await store.submit_run(
                            run_id=rid_sec,
                            project_key="m4",
                            scene_id="sc",
                            scene_version=1,
                            owner_user_id=None,
                            package_run_id=None,
                            resumed_from_run_id=None,
                            rerun_from_run_id=None,
                            step_count=1,
                            max_reserved_credits=0,
                            submission={},
                            snapshot={
                                "workflow": {
                                    "steps": [
                                        {
                                            "id": f"sec{idx}",
                                            "capability": "core.code",
                                            "config": {"timeoutMs": 300, "fileAccess": {"enabled": True}, "code": cfg_code},
                                        }
                                    ]
                                },
                                "stepStates": {},
                            },
                        )
                        cs = await store.claim_next("m4", uuid4(), 30)
                        assert cs is not None
                        ds = await executor.execute_claimed(cs)
                        if exp_code is None:
                            self.assertEqual(ds.status, "completed", msg=str((idx, cfg_code, ds.snapshot.get("error"))))
                        elif exp_code == "NO_ESCAPE_OK":
                            self.assertEqual(ds.status, "completed", msg=str((idx, cfg_code, ds.snapshot.get("error"))))
                            self.assertFalse(ds.snapshot["stepStates"][f"sec{idx}"]["outputs"].get("escaped"))
                        else:
                            self.assertEqual((ds.status, ds.snapshot["error"]["code"]), ("failed", exp_code))

                asyncio.run(run())
            finally:
                os.environ.pop("DATABASE_URL", None)
                if old_tok is not None:
                    os.environ["ZANE_ADMIN_TOKEN"] = old_tok
                else:
                    os.environ.pop("ZANE_ADMIN_TOKEN", None)


class CodePackagesDomainAndArchiveTests(unittest.TestCase):
    def test_code_packages_bun_execution_credit_settlement_archive_and_dual_port(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pkg_root = base / "scene-packages"
            pkg_dir = pkg_root / "drama_pilot"
            pkg_dir.mkdir(parents=True)
            (pkg_dir / "package.json").write_text(
                json.dumps(
                    {
                        "name": "drama_pilot",
                        "zaneScenePackage": {
                            "title": "短剧试点包",
                            "version": "1.0.0",
                            "summary": "多场景短剧流水线",
                            "entry": "index.mjs",
                            "executionPolicy": {"mode": "local", "actions": ["start", "tick", "pause", "dispose"]},
                            "executors": [{"key": "shot", "sceneId": "scene-shot", "versionId": "v1"}],
                            "pricing": {"maxPerRun": 3.0},
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (pkg_dir / "index.mjs").write_text(_SYNTHETIC_PKG_JS, encoding="utf-8")

            src_dir = base / "src"
            src_dir.mkdir()
            data_dir = base / "data"

            now = [datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)]
            auth_repo = MemoryAuthRepo(clock=lambda: now[0])
            credit_repo = MemoryCreditRepo(clock=lambda: now[0])
            pkg_repo = MemoryPackageRepo(credit_repo=credit_repo, clock=lambda: now[0])

            auth_svc = AuthService(auth_repo, login_limiter=LoginLimiter(max_attempts=10), clock=lambda: now[0])
            credit_svc = CreditService(credit_repo, clock=lambda: now[0])
            pkg_svc = CodePackageService(pkg_repo, packages_root=pkg_root, js_worker=BunJsWorkerClient(), clock=lambda: now[0])

            settings = BackendSettings(source_root=src_dir, data_dir=data_dir, release_id="m4-test")
            admin_app = create_app(
                settings,
                auth_service=auth_svc,
                credit_service=credit_svc,
                package_service=pkg_svc,
                trusted_origin="http://admin.local",
                public_user_only=False,
            )
            public_app = create_app(
                settings,
                auth_service=auth_svc,
                credit_service=credit_svc,
                package_service=pkg_svc,
                trusted_origin="http://public.local",
                public_user_only=True,
            )

            async def run() -> None:
                admin = await auth_svc.create_user(
                    CreateUserRequest(username="padmin", displayName="PkgAdmin", password="AdminPassword1!", role="admin"),
                    actor_id=None,
                )
                u1 = await auth_svc.create_user(
                    CreateUserRequest(
                        username="puser1",
                        displayName="PU1",
                        password="UserPassword1!",
                        role="user",
                        packageIds=["drama_pilot"],
                    ),
                    actor_id=admin.id,
                )
                u2 = await auth_svc.create_user(
                    CreateUserRequest(
                        username="puser2",
                        displayName="PU2",
                        password="UserPassword1!",
                        role="user",
                        packageIds=[],
                    ),
                    actor_id=admin.id,
                )
                u3 = await auth_svc.create_user(
                    CreateUserRequest(
                        username="puser3",
                        displayName="PU3",
                        password="UserPassword1!",
                        role="user",
                        packageIds=["drama_pilot"],
                    ),
                    actor_id=admin.id,
                )
                await credit_repo.apply_delta(
                    user_id=u1.id,
                    delta_units=500,
                    kind="adjust",
                    ref_type="user",
                    ref_id=u1.id,
                    idempotency_key="seed-pu1",
                    actor_user_id=admin.id,
                    note="seed",
                )
                await pkg_repo.put_archive(
                    kind="legacy_run",
                    archive_id="arch-u1",
                    owner_user_id=u1.id,
                    created_at="2026-12-09T00:00:00Z",
                    snapshot={"summary": "archived legacy run u1"},
                )

                adm_tok = (await auth_svc.create_api_token(admin.id, "adm")).token
                u1_tok = (await auth_svc.create_api_token(u1.id, "u1")).token
                u2_tok = (await auth_svc.create_api_token(u2.id, "u2")).token
                u3_tok = (await auth_svc.create_api_token(u3.id, "u3")).token
                adm_h = {"Authorization": f"Bearer {adm_tok}"}
                u1_h = {"Authorization": f"Bearer {u1_tok}"}
                u2_h = {"Authorization": f"Bearer {u2_tok}"}
                u3_h = {"Authorization": f"Bearer {u3_tok}"}

                async with (
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=admin_app), base_url="http://admin.local") as ac,
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=public_app), base_url="http://public.local") as pc,
                ):
                    # 1) Admin package list & review workbench access
                    r_list = await ac.get("/api/v1/code-packages", headers=adm_h)
                    self.assertEqual(r_list.json()["packages"][0]["packageId"], "drama_pilot")
                    r_rev_acc = await ac.get("/api/v1/admin/scene-review/access", headers=adm_h)
                    self.assertEqual((r_rev_acc.status_code, r_rev_acc.json()["allowed"]), (200, True))

                    # 2) Retired config-package writes strictly return 410 CONFIG_PACKAGE_RETIRED
                    r_ret = await ac.post("/api/v1/packages", headers=adm_h, json={"id": "old"})
                    self.assertEqual((r_ret.status_code, r_ret.json()["code"]), (410, "CONFIG_PACKAGE_RETIRED"))

                    # 3) Unauthorized user denied package access (403 PACKAGE_ACCESS_DENIED)
                    r_u2_deny = await pc.post(
                        "/api/v1/self/packages/drama_pilot/runs",
                        headers=u2_h,
                        json={"packageRunId": "pr-deny", "maxReservedCreditsUnits": 100},
                    )
                    self.assertEqual((r_u2_deny.status_code, r_u2_deny.json()["code"]), (403, "PACKAGE_ACCESS_DENIED"))

                    # 4) Insufficient balance rolls back atomically (402 CREDIT_INSUFFICIENT)
                    r_low = await pc.post(
                        "/api/v1/self/packages/drama_pilot/runs",
                        headers=u1_h,
                        json={"packageRunId": "pr-low", "maxReservedCreditsUnits": 900},
                    )
                    self.assertEqual((r_low.status_code, r_low.json()["code"]), (402, "CREDIT_INSUFFICIENT"))
                    self.assertEqual((await pc.get("/api/v1/self/packages/drama_pilot/runs", headers=u1_h)).json()["items"], [])

                    # 5) Billable user run executed live inside Bun worker: initial 500 - reserve 400 + settle refund 250 = 350 li (3.5 yuan)!
                    r_u1_run = await pc.post(
                        "/api/v1/self/packages/drama_pilot/runs",
                        headers=u1_h,
                        json={"packageRunId": "pr-live-1", "inputs": {"shotCost": 150}, "maxReservedCreditsUnits": 400},
                    )
                    self.assertEqual(r_u1_run.status_code, 200)
                    body_run = r_u1_run.json()
                    self.assertEqual((body_run["status"], body_run["billable"], body_run["settledCreditsUnits"]), ("completed", True, 150))
                    res_obj = body_run["snapshot"]["result"]
                    self.assertEqual((res_obj["sceneId"], res_obj["assetSaved"], res_obj["casRejected"]), ("scene-shot", True, True))
                    self.assertEqual((await credit_svc.balance(u1.id)).balance, 3.5)

                    # Read-only self KV store reflects state written by Bun package
                    r_kv = await pc.get("/api/v1/self/packages/drama_pilot/store/progress", headers=u1_h)
                    self.assertEqual((r_kv.status_code, r_kv.json()["value"]["step"]), (200, "done"))

                    # Cross-user isolation on package runs (u2 lacks package ACL -> 403; u3 has ACL -> 404 on u1's run) & legacy archive (404)
                    self.assertEqual((await pc.get("/api/v1/self/packages/drama_pilot/runs/pr-live-1", headers=u2_h)).status_code, 403)
                    self.assertEqual((await pc.get("/api/v1/self/packages/drama_pilot/runs/pr-live-1", headers=u3_h)).status_code, 404)
                    self.assertEqual((await pc.get("/api/v1/self/legacy-archive/legacy_run/arch-u1", headers=u2_h)).status_code, 404)
                    self.assertEqual((await pc.get("/api/v1/self/legacy-archive/legacy_run/arch-u1", headers=u1_h)).status_code, 200)

                    # 6) Admin package run is unbilled & task hooks execute inside Bun worker
                    r_adm_run = await ac.post(
                        "/api/v1/code-packages/drama_pilot/runs",
                        headers=adm_h,
                        json={"packageRunId": "pr-adm-1", "maxReservedCreditsUnits": 400},
                    )
                    self.assertEqual((r_adm_run.json()["status"], r_adm_run.json()["billable"]), ("completed", False))
                    r_tick = await ac.post(
                        "/api/v1/code-packages/drama_pilot/tasks/tick",
                        headers=adm_h,
                        json={"inputs": {"cycle": 7}},
                    )
                    self.assertEqual((r_tick.status_code, r_tick.json()["result"]), (200, {"hook": "ticked", "cycle": 7}))

                    # 7) Public port fail-closed blocks all admin package/review/config/archive routes & strips OpenAPI/TS
                    self.assertEqual((await pc.get("/api/v1/code-packages", headers=u1_h)).json()["code"], "PUBLIC_ENDPOINT_UNAVAILABLE")
                    self.assertEqual((await pc.get("/api/v1/admin/scene-review/access", headers=u1_h)).json()["code"], "PUBLIC_ENDPOINT_UNAVAILABLE")
                    self.assertEqual((await pc.get("/api/v1/legacy-archive", headers=u1_h)).json()["code"], "PUBLIC_ENDPOINT_UNAVAILABLE")
                    pub_oas = (await pc.get("/api/v1/openapi.json")).json()
                    self.assertIn("/api/v1/self/packages", pub_oas["paths"])
                    self.assertNotIn("/api/v1/code-packages", pub_oas["paths"])
                    ts = generate_typescript_types(pub_oas)
                    self.assertIn("PackageKvReadResponse", ts)
                    self.assertNotIn("SceneReviewAccessResponse", ts)

                    # 8) In-process MCP parity for list_own_packages & read_own_package_store
                    mcp_res = (
                        await pc.post(
                            "/mcp",
                            headers=u1_h,
                            json={
                                "jsonrpc": "2.0",
                                "id": 1,
                                "method": "tools/call",
                                "params": {"name": "read_own_package_store", "arguments": {"package_id": "drama_pilot", "kv_key": "progress"}},
                            },
                        )
                    ).json()["result"]
                    self.assertFalse(mcp_res["isError"])
                    self.assertEqual(mcp_res["structuredContent"]["data"]["value"]["step"], "done")

            asyncio.run(run())

    def test_private_workbench_kv_isolation_pricing_floor_and_idempotent_finalize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pkg_root = base / "scene-packages"
            pkg_dir = pkg_root / "private_wb"
            pkg_dir.mkdir(parents=True)
            (pkg_dir / "package.json").write_text(
                json.dumps(
                    {
                        "name": "private_wb",
                        "zaneScenePackage": {
                            "title": "私有审核包",
                            "version": "1.0.0",
                            "entry": "index.mjs",
                            "executors": [{"key": "default", "sceneId": "s1", "versionId": "v1"}],
                            "pricing": {"base": 2.0},
                            "presentation": {"workspace": {"reviewWorkbench": {"private": True}}},
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (pkg_dir / "index.mjs").write_text(
                """
export default async function createPackage(framework) {
  return {
    async run(input) {
      const existing = await framework.store.get("draft");
      await framework.store.set("draft", { tag: String(input.tag || ""), prev: existing ? existing.value : null });
      return { sawPrev: existing ? existing.value : null };
    },
  };
}
""",
                encoding="utf-8",
            )

            src_dir = base / "src"
            src_dir.mkdir()
            now = [datetime(2026, 12, 10, 13, 0, 0, tzinfo=timezone.utc)]
            auth_repo = MemoryAuthRepo(clock=lambda: now[0])
            credit_repo = MemoryCreditRepo(clock=lambda: now[0])
            pkg_repo = MemoryPackageRepo(credit_repo=credit_repo, clock=lambda: now[0])
            auth_svc = AuthService(auth_repo, login_limiter=LoginLimiter(max_attempts=10), clock=lambda: now[0])
            credit_svc = CreditService(credit_repo, clock=lambda: now[0])
            pkg_svc = CodePackageService(pkg_repo, packages_root=pkg_root, js_worker=BunJsWorkerClient(), clock=lambda: now[0])

            settings = BackendSettings(source_root=src_dir, data_dir=base / "data", release_id="m4-priv")
            pub_app = create_app(
                settings,
                auth_service=auth_svc,
                credit_service=credit_svc,
                package_service=pkg_svc,
                trusted_origin="http://pub.local",
                public_user_only=True,
            )

            async def run() -> None:
                adm = await auth_svc.create_user(
                    CreateUserRequest(username="padm", displayName="Adm", password="AdminPassword1!", role="admin"),
                    actor_id=None,
                )
                ua = await auth_svc.create_user(
                    CreateUserRequest(username="usera", displayName="UA", password="User-pass-1!", role="user", packageIds=["private_wb"]),
                    actor_id=adm.id,
                )
                ub = await auth_svc.create_user(
                    CreateUserRequest(username="userb", displayName="UB", password="User-pass-1!", role="user", packageIds=["private_wb"]),
                    actor_id=adm.id,
                )
                uc = await auth_svc.create_user(
                    CreateUserRequest(username="userc", displayName="UC", password="User-pass-1!", role="user", packageIds=["private_wb"]),
                    actor_id=adm.id,
                )
                await credit_repo.apply_delta(user_id=ua.id, delta_units=500, kind="adjust", ref_type="user", ref_id=ua.id, idempotency_key="p-ua", actor_user_id=adm.id, note="seed")
                await credit_repo.apply_delta(user_id=ub.id, delta_units=500, kind="adjust", ref_type="user", ref_id=ub.id, idempotency_key="p-ub", actor_user_id=adm.id, note="seed")
                await credit_repo.apply_delta(user_id=uc.id, delta_units=100, kind="adjust", ref_type="user", ref_id=uc.id, idempotency_key="p-uc", actor_user_id=adm.id, note="seed")

                ta = (await auth_svc.create_api_token(ua.id, "ua")).token
                tb = (await auth_svc.create_api_token(ub.id, "ub")).token
                tc = (await auth_svc.create_api_token(uc.id, "uc")).token
                ha = {"Authorization": f"Bearer {ta}"}
                hb = {"Authorization": f"Bearer {tb}"}
                hc = {"Authorization": f"Bearer {tc}"}

                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=pub_app), base_url="http://pub.local") as pc:
                    # 1) Server pricing floor rejects uc (1.0 < 2.0) even when client sends maxReservedCreditsUnits=0
                    r_floor = await pc.post(
                        "/api/v1/self/packages/private_wb/runs",
                        headers=hc,
                        json={"packageRunId": "priv-c-1", "maxReservedCreditsUnits": 0, "inputs": {"tag": "c"}},
                    )
                    self.assertEqual((r_floor.status_code, r_floor.json()["code"]), (402, "CREDIT_INSUFFICIENT"))

                    # 2) ua & ub write same key "draft" under private workbench -> strictly partitioned per user!
                    ra = await pc.post("/api/v1/self/packages/private_wb/runs", headers=ha, json={"packageRunId": "priv-a-1", "inputs": {"tag": "from-a"}})
                    rb = await pc.post("/api/v1/self/packages/private_wb/runs", headers=hb, json={"packageRunId": "priv-b-1", "inputs": {"tag": "from-b"}})
                    self.assertEqual(ra.json()["snapshot"]["result"]["sawPrev"], None)
                    self.assertEqual(rb.json()["snapshot"]["result"]["sawPrev"], None)

                    ka = await pc.get("/api/v1/self/packages/private_wb/store/draft", headers=ha)
                    kb = await pc.get("/api/v1/self/packages/private_wb/store/draft", headers=hb)
                    self.assertEqual((ka.status_code, ka.json()["key"], ka.json()["value"]["tag"]), (200, "draft", "from-a"))
                    self.assertEqual((kb.status_code, kb.json()["key"], kb.json()["value"]["tag"]), (200, "draft", "from-b"))

                    # 3) Duplicate finalize_package_run is idempotent and never overwrites finalized status/revision
                    fin_dup = await pkg_repo.finalize_package_run(
                        "priv-a-1",
                        status="failed",
                        billable=True,
                        actual_charged_credits=200,
                        snapshot={"overwritten": True},
                    )
                    self.assertEqual((fin_dup.status, fin_dup.settled_credits, fin_dup.revision), ("completed", 0, 2))

            asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
