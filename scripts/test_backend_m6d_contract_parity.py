"""M6d regression tests for frontend-backend live contract parity, legacy tolerance, MIME, and BOM config."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
import uuid

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import create_app
from backend.core.config import BackendSettings
from backend.domains.assets.repo import MemoryAssetRepo, StoredClipSelection
from backend.domains.assets.service import AssetService
from backend.domains.auth.models import CreateUserRequest
from backend.domains.auth.repo import MemoryAuthRepo
from backend.domains.auth.service import AuthService
from backend.domains.credits.models import CreateRedeemBatchRequest
from backend.domains.credits.repo import MemoryCreditRepo
from backend.domains.credits.service import CreditService
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.service import CodePackageService
from backend.domains.runs.service import RunService
from backend.domains.scenes.repo import MemorySceneRepo
from backend.domains.scenes.service import SceneService
from backend.domains.settings.repo import MemorySettingsRepo
from backend.domains.settings.service import QwenTtsSettingsService
from backend.domains.settings.system_service import ConnectionSettingsUpdate, SystemSettingsService
from backend.engine.executor import WorkflowExecutor
from backend.engine.providers.core import build_default_provider_registry
from backend.engine.queue import MemoryRunStore
from backend.engine.scheduler import ResourceScheduler
from scripts import watch_production_v2


def _make_package(pkg_root: Path, pkg_id: str = "alpha_pkg") -> None:
    pdir = pkg_root / pkg_id
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "index.mjs").write_text("export async function run() { return { ok: true }; }\n", encoding="utf-8")
    (pdir / "package.json").write_text(
        json.dumps(
            {
                "name": pkg_id,
                "version": "1.0.0",
                "zaneScenePackage": {
                    "title": "Alpha Service",
                    "version": "1.0.0",
                    "entry": "index.mjs",
                    "executor": {"sceneId": "sc-1", "versionId": "1"},
                    "inputs": [{"key": "prompt", "label": "Prompt", "type": "text", "required": True}],
                },
            }
        ),
        encoding="utf-8",
    )


class TestM6dContractParity(unittest.TestCase):
    def test_full_frontend_contract_parity_suite(self) -> None:
        async def run() -> None:
            with tempfile.TemporaryDirectory(prefix="m6d-data-") as tmp:
                base = Path(tmp)
                data_dir = base / "data"
                data_dir.mkdir(parents=True, exist_ok=True)
                proj_dir = base / "project"
                proj_dir.mkdir(parents=True, exist_ok=True)
                pkg_root = base / "packages"
                _make_package(pkg_root)

                auth_repo = MemoryAuthRepo()
                auth_svc = AuthService(auth_repo)
                credit_repo = MemoryCreditRepo()
                credit_svc = CreditService(credit_repo)
                settings_repo = MemorySettingsRepo()
                qwen_svc = QwenTtsSettingsService(settings_repo)
                scheduler = ResourceScheduler()
                sys_svc = SystemSettingsService(
                    settings_repo, qwen_service=qwen_svc, scheduler=scheduler, data_dir=data_dir
                )
                await sys_svc.put_connections(
                    ConnectionSettingsUpdate(
                        comfyuiBaseUrl="http://127.0.0.1:8188",
                        projectDirectory=str(proj_dir),
                        workflowTimeoutMinutes=30,
                    )
                )

                scene_repo = MemorySceneRepo()
                scene_svc = SceneService(scene_repo, settings_repo=settings_repo)
                asset_repo = MemoryAssetRepo()
                run_store = MemoryRunStore(credit_repo=credit_repo)
                asset_svc = AssetService(asset_repo, blob_root=data_dir / "assets", run_store=run_store)
                executor = WorkflowExecutor(run_store, build_default_provider_registry(), scheduler)
                run_svc = RunService(run_store, executor=executor, settings_repo=settings_repo)
                pkg_repo = MemoryPackageRepo(credit_repo=credit_repo)
                pkg_svc = CodePackageService(pkg_repo, packages_root=pkg_root)

                admin = await auth_svc.create_user(
                    CreateUserRequest(
                        username="adm1",
                        displayName="Admin",
                        password="password-1234",
                        role="admin",
                        sceneIds=["sc-1"],
                        packageIds=["alpha_pkg"],
                    ),
                    actor_id=None,
                )
                adm_tok = (await auth_svc.create_api_token(admin.id, "adm")).token
                u1 = await auth_svc.create_user(
                    CreateUserRequest(
                        username="usr1",
                        displayName="User1",
                        password="password-1234",
                        role="user",
                        sceneIds=["sc-1"],
                        packageIds=["alpha_pkg"],
                    ),
                    actor_id=admin.id,
                )
                u1_tok = (await auth_svc.create_api_token(u1.id, "u1")).token
                u2 = await auth_svc.create_user(
                    CreateUserRequest(
                        username="usr_foreign",
                        displayName="Foreign User",
                        password="password-1234",
                        role="user",
                        sceneIds=["sc-1"],
                        packageIds=["alpha_pkg"],
                    ),
                    actor_id=admin.id,
                )
                u2_tok = (await auth_svc.create_api_token(u2.id, "u2")).token
                adm_h = {"Authorization": f"Bearer {adm_tok}"}
                u1_h = {"Authorization": f"Bearer {u1_tok}"}
                u2_h = {"Authorization": f"Bearer {u2_tok}"}

                app = create_app(
                    BackendSettings(data_dir=data_dir, source_root=ROOT),
                    manage_db_lifecycle=False,
                    auth_service=auth_svc,
                    credit_service=credit_svc,
                    settings_service=qwen_svc,
                    system_settings_service=sys_svc,
                    scene_service=scene_svc,
                    asset_service=asset_svc,
                    run_service=run_svc,
                    package_service=pkg_svc,
                    local_only=False,
                )

                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://127.0.0.1:8799",
                ) as ac:
                    # 1. Users mutation + /password compat
                    r_u = await ac.post(
                        "/api/v1/users",
                        headers=adm_h,
                        json={"username": "usr2", "displayName": "U2", "password": "password-1234", "role": "user"},
                    )
                    self.assertEqual(r_u.status_code, 200)
                    u2_body = r_u.json()
                    self.assertEqual(u2_body["user"]["username"], "usr2")
                    r_pw = await ac.post(
                        f"/api/v1/users/{u2_body['id']}/password",
                        headers=adm_h,
                        json={"revision": u2_body["revision"], "password": "new-password-999"},
                    )
                    self.assertEqual(r_pw.status_code, 200)
                    self.assertEqual(r_pw.json()["user"]["revision"], 2)

                    # 2. Packages GET /api/v1/packages + PATCH + POST 410 preservation
                    r_pkgs = await ac.get("/api/v1/packages", headers=adm_h)
                    self.assertEqual(r_pkgs.status_code, 200)
                    pkgs = r_pkgs.json()
                    self.assertEqual(pkgs["codePackages"][0]["packageId"], "alpha_pkg")
                    self.assertEqual(pkgs["codePackages"][0]["status"], "ok")
                    self.assertEqual(pkgs["codePackages"][0]["manifest"]["title"], "Alpha Service")
                    r_410 = await ac.post("/api/v1/packages", headers=adm_h, json={})
                    self.assertEqual((r_410.status_code, r_410.json()["code"]), (410, "CONFIG_PACKAGE_RETIRED"))

                    r_patch_pkg = await ac.patch(
                        "/api/v1/code-packages/alpha_pkg",
                        headers=adm_h,
                        json={
                            "revision": 0,
                            "enabled": True,
                            "executor": {"sceneId": "sc-1", "versionId": "2"},
                            "inputs": [{"key": "prompt", "label": "Updated Prompt"}],
                        },
                    )
                    self.assertEqual(r_patch_pkg.status_code, 200)
                    self.assertEqual(r_patch_pkg.json()["package"]["revision"], 1)
                    self.assertEqual(r_patch_pkg.json()["package"]["config"]["inputs"][0]["label"], "Updated Prompt")

                    # Package run compat inputs + runInputs
                    await pkg_repo.create_package_run(
                        package_run_id="pr-u1",
                        package_id="alpha_pkg",
                        owner_user_id=u1.id,
                        billable=False,
                        max_reserved_credits=0,
                        snapshot={"inputValues": {"prompt": "hello world"}},
                    )
                    r_prin = await ac.get("/api/v1/self/package-runs/pr-u1/inputs", headers=u1_h)
                    self.assertEqual(r_prin.status_code, 200)
                    self.assertEqual(r_prin.json()["inputs"][0]["value"], "hello world")

                    # 3. Credits batches counts + reconciliation totals/accounts
                    batch_id = "batch-m6d"
                    await credit_svc.create_batch(
                        CreateRedeemBatchRequest(batchId=batch_id, name="Test Batch", faceValue=50, count=2, packageId="alpha_pkg"),
                        actor_id=admin.id,
                    )
                    r_batches = await ac.get("/api/v1/redeem-batches", headers=adm_h)
                    b0 = r_batches.json()["batches"][0]
                    self.assertEqual((b0["unused"], b0["redeemed"], b0["voided"]), (2, 0, 0))
                    r_codes = await ac.get(f"/api/v1/redeem-batches/{batch_id}/codes", headers=adm_h)
                    c_json = r_codes.json()
                    self.assertEqual(c_json["counts"]["unused"], 2)
                    self.assertTrue(c_json["recoverable"])
                    r_rec = await ac.get("/api/v1/settings/credits/reconciliation", headers=adm_h)
                    self.assertEqual(r_rec.status_code, 200)
                    self.assertIn("totals", r_rec.json())
                    self.assertIsInstance(r_rec.json()["accounts"], list)

                    # 4. Assets page/envelope/versions/preview & MIME detection
                    r_up = await ac.post(
                        "/api/v1/assets/upload?createId=ast-img-1&kind=image&category=character&group=hero",
                        headers={**adm_h, "X-File-Name": "hero.png", "Content-Type": "application/octet-stream"},
                        content=b"\x89PNG\r\n\x1a\nfake",
                    )
                    self.assertEqual(r_up.status_code, 200)
                    up_json = r_up.json()
                    self.assertEqual(up_json["reference"]["assetId"], "ast-img-1")
                    self.assertTrue(up_json["asset"]["versionsOmitted"])

                    r_apage = await ac.get("/api/v1/assets?category=character", headers=adm_h)
                    ap = r_apage.json()
                    self.assertEqual(ap["schemaVersion"], 1)
                    self.assertEqual(ap["assets"][0]["id"], "ast-img-1")
                    self.assertEqual(ap["assets"][0]["category"], "character")
                    self.assertEqual(ap["assets"][0]["group"], "hero")
                    self.assertGreaterEqual(ap["total"], 1)

                    r_aproj = await ac.get("/api/v1/assets/projects", headers=adm_h)
                    self.assertEqual(r_aproj.json()["projects"][0]["count"], 1)

                    r_aver_p = await ac.get("/api/v1/assets/ast-img-1/versions", headers=adm_h)
                    self.assertEqual(r_aver_p.json()["schemaVersion"], 1)
                    self.assertEqual(r_aver_p.json()["versions"][0]["reference"]["assetId"], "ast-img-1")
                    r_aver_1 = await ac.get("/api/v1/assets/ast-img-1/versions/1", headers=adm_h)
                    self.assertEqual(r_aver_1.json()["version"]["version"], 1)
                    r_prev = await ac.get("/api/v1/assets/ast-img-1/versions/1/preview", headers=adm_h)
                    self.assertEqual(r_prev.status_code, 200)
                    self.assertEqual(r_prev.headers["content-type"], "image/png")

                    # Legacy asset missing mimeType -> inferred from originalName/filename
                    legacy_blob = data_dir / "assets" / "blobs" / "legacy.jpg"
                    legacy_blob.parent.mkdir(parents=True, exist_ok=True)
                    legacy_blob.write_bytes(b"\xff\xd8\xff\xe0fakejpg")
                    await asset_repo.upsert_uploaded_asset(
                        asset_id="ast-legacy",
                        project="default",
                        owner_user_id=None,
                        kind="image",
                        blob_relpath="",
                        version_record={
                            "version": 1,
                            "filename": "legacy.jpg",
                            "bytes": 11,
                            "sha256": "0" * 64,
                            "createdAt": datetime.now(timezone.utc).isoformat(),
                        },
                        name="Legacy Shot",
                        expected_revision=None,
                    )
                    r_leg_media = await ac.get("/api/v1/assets/ast-legacy/versions/1/media", headers=adm_h)
                    self.assertEqual(r_leg_media.status_code, 200)
                    self.assertEqual(r_leg_media.headers["content-type"], "image/jpeg")

                    # 5. Legacy migrated clip selection (no selectionShotId) must NOT 500
                    asset_repo._selections["sel-legacy"] = StoredClipSelection(
                        selection_id="sel-legacy",
                        owner_user_id=None,
                        revision=2,
                        payload={
                            "id": "sel-legacy",
                            "name": "Legacy Selection",
                            "shots": [{"index": 1, "value": "clip.mp4", "choice": {"shotId": "s1", "source": {"runId": "r1"}}}],
                        },
                        updated_at=datetime.now(timezone.utc).isoformat(),
                    )
                    r_clips = await ac.get("/api/v1/clip-selections", headers=adm_h)
                    self.assertEqual(r_clips.status_code, 200)
                    self.assertEqual(r_clips.json()["selections"][0]["id"], "sel-legacy")
                    self.assertEqual(r_clips.json()["selections"][0]["shots"][0]["selectionShotId"], "s1")
                    r_cands = await ac.get("/api/v1/clip-selections/sel-legacy/candidates", headers=adm_h)
                    self.assertEqual(r_cands.status_code, 200)
                    self.assertEqual(r_cands.json()["shots"][0]["shotId"], "s1")
                    r_cpatch = await ac.patch(
                        "/api/v1/clip-selections/sel-legacy",
                        headers=adm_h,
                        json={"revision": 2, "name": "Renamed"},
                    )
                    self.assertEqual(r_cpatch.status_code, 200)
                    self.assertEqual(r_cpatch.json()["selection"]["name"], "Renamed")

                    clip_run_id = str(uuid.uuid4())
                    await run_store.submit_run(
                        run_id=uuid.UUID(clip_run_id),
                        project_key=str(proj_dir),
                        scene_id="sc-1",
                        scene_version=1,
                        owner_user_id=u1.id,
                        package_run_id=None,
                        resumed_from_run_id=None,
                        rerun_from_run_id=None,
                        step_count=1,
                        max_reserved_credits=0,
                        submission={"inputValues": {"shots": [{"prompt": "a"}, {"prompt": "b"}]}},
                        snapshot={
                            "workflow": {
                                "sceneId": "sc-1",
                                "steps": [{"id": "clip-step", "execution": {"mode": "for_each", "sourceRef": "input.shots"}}],
                            },
                            "stepStates": {},
                        },
                    )
                    r_new_clip = await ac.post(
                        "/api/v1/clip-selections",
                        headers=adm_h,
                        json={
                            "selectionId": "sel-derived",
                            "sourceRunId": clip_run_id,
                            "stepId": "clip-step",
                            "outputKey": "video",
                            "name": "Derived Selection",
                        },
                    )
                    self.assertEqual(r_new_clip.status_code, 200)
                    derived_shots = r_new_clip.json()["selection"]["shots"]
                    self.assertEqual(len(derived_shots), 2)
                    self.assertEqual([s["value"]["prompt"] for s in derived_shots], ["a", "b"])

                    r_other = await ac.get("/api/v1/assets?limit=10", headers=adm_h)
                    self.assertEqual(r_other.status_code, 200)
                    self.assertTrue(all(a["kind"] in ("image", "video", "audio", "other") for a in r_other.json()["assets"]))
                    await ac.post(
                        "/api/v1/scenes",
                        headers=adm_h,
                        json={"sceneId": "sc-1", "name": "Scene 1", "scene": {"id": "sc-1", "title": "Scene 1"}, "workflow": {"sceneId": "sc-1", "steps": []}},
                    )
                    r_sdiff = await ac.get("/api/v1/scenes/sc-1/draft/diff", headers=adm_h)
                    self.assertEqual(r_sdiff.status_code, 200)
                    sd = r_sdiff.json()
                    self.assertEqual(len(sd["revision"]), 64)
                    self.assertIsNone(sd["baseline"])
                    self.assertEqual(sd["comparisonBasis"], "publication-ready")
                    first_cid = sd["changes"][0]["changeId"]
                    r_sdv = await ac.get(
                        f"/api/v1/scenes/sc-1/draft/diff/value?revision={sd['revision']}&changeId={first_cid}&side=after&offset=0",
                        headers=adm_h,
                    )
                    self.assertEqual(r_sdv.status_code, 200)

                    r_td = await ac.post(
                        "/api/v1/task-drafts",
                        headers=adm_h,
                        json={"draftId": "td-1", "sceneId": "sc-1", "title": "TD 1"},
                    )
                    self.assertEqual(r_td.json()["nextAction"], "get_task_draft")
                    self.assertEqual(r_td.json()["draft"]["id"], "td-1")
                    r_ud = await ac.post(
                        "/api/v1/self/drafts",
                        headers=u1_h,
                        json={"draftId": "ud-1", "sceneId": "sc-1", "title": "UD 1"},
                    )
                    self.assertEqual(r_ud.json()["draft"]["userId"], u1.id)

                    # 7. Runs parity: runs list, detail, rerun/preview, SSE delta-v1, run media & traversal block
                    rid = str(uuid.uuid4())
                    media_dir = proj_dir / ".zane" / "runs" / rid / "outputs" / "media"
                    media_dir.mkdir(parents=True, exist_ok=True)
                    (media_dir / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\nrunshot")
                    await run_store.submit_run(
                        run_id=uuid.UUID(rid),
                        project_key=str(proj_dir),
                        scene_id="sc-1",
                        scene_version=1,
                        owner_user_id=u1.id,
                        package_run_id=None,
                        resumed_from_run_id=None,
                        rerun_from_run_id=None,
                        step_count=1,
                        max_reserved_credits=0,
                        submission={"inputValues": {"prompt": "hi"}, "runTitle": "My Run"},
                        snapshot={
                            "workflow": {"sceneId": "sc-1", "name": "Scene 1", "steps": [{"id": "st1", "name": "Step 1"}]},
                            "stepStates": {"st1": {"status": "completed", "outputs": {"image": {"file": "outputs/media/shot.png"}}}},
                            "outputs": [{"key": "image", "type": "image", "value": {"file": "outputs/media/shot.png"}}],
                        },
                    )
                    r_runs = await ac.get("/api/v1/runs?limit=10&sceneId=sc-1&q=My%20Run", headers=adm_h)
                    self.assertEqual(r_runs.status_code, 200)
                    rj = r_runs.json()
                    self.assertEqual(rj["projectDirectory"], str(proj_dir))
                    self.assertEqual(rj["runs"][0]["runId"], rid)
                    self.assertEqual(rj["runs"][0]["workflowName"], "Scene 1")

                    r_rm = await ac.get(f"/api/v1/runs/{rid}/media/shot.png", headers=adm_h)
                    self.assertEqual(r_rm.status_code, 200)
                    self.assertEqual(r_rm.headers["content-type"], "image/png")

                    r_rom = await ac.get(f"/api/v1/runs/{rid}/output-media?outputKey=image&mediaIndex=0", headers=adm_h)
                    self.assertEqual(r_rom.status_code, 200)
                    self.assertEqual(r_rom.headers["content-type"], "image/png")

                    dict_snapshot_run = str(uuid.uuid4())
                    dict_media_dir = proj_dir / ".zane" / "runs" / dict_snapshot_run / "outputs" / "media"
                    dict_media_dir.mkdir(parents=True, exist_ok=True)
                    (dict_media_dir / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\nrunshot")
                    await run_store.submit_run(
                        run_id=uuid.UUID(dict_snapshot_run),
                        project_key=str(proj_dir),
                        scene_id="sc-1",
                        scene_version=1,
                        owner_user_id=u1.id,
                        package_run_id=None,
                        resumed_from_run_id=None,
                        rerun_from_run_id=None,
                        step_count=1,
                        max_reserved_credits=0,
                        submission={"inputValues": {"prompt": "hi"}},
                        snapshot={
                            "workflow": {"sceneId": "sc-1", "steps": [{"id": "st1"}]},
                            "stepStates": {"st1": {"status": "completed", "outputs": {"image": {"file": "outputs/media/shot.png"}}}},
                            "outputs": {"st1": {"image": {"file": "outputs/media/shot.png"}}},
                        },
                    )
                    r_dict_detail = await ac.get(f"/api/v1/runs/{dict_snapshot_run}", headers=adm_h)
                    self.assertEqual(r_dict_detail.status_code, 200)
                    self.assertEqual(r_dict_detail.json()["outputs"][0]["key"], "st1")
                    r_dict_rom = await ac.get(
                        f"/api/v1/runs/{dict_snapshot_run}/output-media?stepId=st1&outputKey=image&mediaIndex=0", headers=adm_h
                    )
                    self.assertEqual(r_dict_rom.status_code, 200)

                    r_foreign_clip = await ac.post(
                        "/api/v1/self/clip-selections",
                        headers=u2_h,
                        json={
                            "selectionId": "sel-foreign",
                            "sourceRunId": clip_run_id,
                            "stepId": "clip-step",
                            "outputKey": "video",
                            "name": "Foreign Selection",
                        },
                    )
                    self.assertEqual(r_foreign_clip.status_code, 404)

                    # Verify rerun preview & SSE delta-v1 on /events after terminal transition
                    claim_run_id = str(uuid.uuid4())
                    claim_tok = uuid.uuid4()
                    await run_store.submit_run(
                        run_id=uuid.UUID(claim_run_id),
                        project_key=str(proj_dir),
                        scene_id="sc-1",
                        scene_version=1,
                        owner_user_id=u1.id,
                        package_run_id=None,
                        resumed_from_run_id=None,
                        rerun_from_run_id=None,
                        step_count=1,
                        max_reserved_credits=0,
                        submission={"inputValues": {"prompt": "hi"}},
                        snapshot={
                            "workflow": {"sceneId": "sc-1", "steps": [{"id": "clip-step", "name": "Step 1"}]},
                            "stepStates": {},
                        },
                    )
                    claimed = await run_store.claim_next(str(proj_dir), claim_tok, 30)
                    assert claimed is not None
                    claim_run_id = str(claimed.run_id)
                    await run_store.finalize_run(
                        claimed.run_id,
                        claim_tok,
                        status="completed",
                        actual_charged_credits=0,
                        output_count=0,
                        run_snapshot=claimed.snapshot,
                    )
                    r_step_overrides = await ac.post(
                        f"/api/v1/runs/{claim_run_id}/rerun/preview",
                        headers=adm_h,
                        json={"changes": {"stepOverrides": [{"stepId": "clip-step", "promptTemplate": "edited"}]}},
                    )
                    self.assertEqual(r_step_overrides.status_code, 200, r_step_overrides.text)
                    self.assertEqual(r_step_overrides.json()["steps"][0]["stepId"], "clip-step")
                    self.assertEqual(r_step_overrides.json()["steps"][0]["action"], "run")

                    r_prev_rerun = await ac.post(
                        f"/api/v1/runs/{claim_run_id}/rerun/preview",
                        headers=adm_h,
                        json={"changes": {"rerunSteps": [{"stepId": "clip-step"}]}},
                    )
                    self.assertEqual(r_prev_rerun.status_code, 200)
                    self.assertEqual(r_prev_rerun.json()["steps"][0]["stepId"], "clip-step")
                    r_bad_rm = await ac.get(f"/api/v1/runs/{rid}/media/..%2Fsecret.png", headers=adm_h)
                    self.assertIn(r_bad_rm.status_code, (400, 404))

                    r_sse = await ac.get(f"/api/v1/runs/{claim_run_id}/events?format=delta-v1", headers=adm_h)
                    self.assertEqual(r_sse.status_code, 200)
                    self.assertIn("text/event-stream", r_sse.headers["content-type"])
                    self.assertIn('"format": "delta-v1"', r_sse.text)
                    await r_sse.aclose()

        asyncio.run(run())

    def test_watchdog_config_reads_utf8_bom_and_styles_has_no_google_fonts(self) -> None:
        css = (ROOT / "src" / "styles.css").read_text(encoding="utf-8")
        self.assertNotIn("fonts.googleapis.com", css)

        cfg_parent = Path(tempfile.gettempdir()) / f"m6d-bom-{uuid.uuid4().hex[:8]}"
        cfg_parent.mkdir(parents=True, exist_ok=True)
        cfg_file = cfg_parent / "watchdog.json"
        try:
            cfg_file.write_bytes(b"\xef\xbb\xbf" + json.dumps({"adminPort": 8799}).encode("utf-8"))
            ns = watch_production_v2._apply_config_defaults(
                watch_production_v2.build_parser(),
                ["--config-file", str(cfg_file), "--check-only"],
            )
            self.assertEqual(ns.admin_port, 8799)
        finally:
            cfg_file.unlink(missing_ok=True)
            cfg_parent.rmdir()


if __name__ == "__main__":
    unittest.main()
