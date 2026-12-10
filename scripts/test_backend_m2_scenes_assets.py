"""Comprehensive M2 unit, ASGI, concurrency, Range media, quota, MCP, and PG SQL contract tests."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

import httpx

from backend.app import create_app
from backend.contracts.openapi import generate_typescript_types
from backend.core.config import BackendSettings
from backend.core.db import Database
from backend.core.errors import ApiError
from backend.core.security import LoginLimiter, UploadQuotaLimiter
from backend.domains.assets.repo import MemoryAssetRepo, PostgresAssetRepo
from backend.domains.assets.service import AssetService
from backend.domains.auth.models import CreateUserRequest
from backend.domains.auth.repo import MemoryAuthRepo
from backend.domains.auth.service import AuthService
from backend.domains.credits.repo import MemoryCreditRepo
from backend.domains.credits.service import CreditService
from backend.domains.scenes.repo import MemorySceneRepo, PostgresSceneRepo
from backend.domains.scenes.service import SceneService

ROOT = Path(__file__).resolve().parents[1]


class _SqlRecorderCursor:
    def __init__(self, answers: list[object]) -> None:
        self.answers = list(answers)
        self.queries: list[tuple[str, tuple[object, ...]]] = []

    async def execute(self, sql: str, params=()) -> None:
        self.queries.append((" ".join(sql.split()), tuple(params)))

    async def fetchone(self):
        return self.answers.pop(0) if self.answers else None

    async def fetchall(self):
        return self.answers.pop(0) if self.answers else []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class _SqlRecorderTx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class _SqlRecorderConn:
    def __init__(self, cur: _SqlRecorderCursor) -> None:
        self._cur = cur

    def transaction(self):
        return _SqlRecorderTx()

    def cursor(self):
        return self._cur

    async def close(self) -> None:
        pass


def _build_m2_stack(
    tmp_dir: str,
    *,
    max_uploads: int = 30,
    max_bytes: int = 250 * 1024 * 1024,
    trusted_origin: str = "http://admin.local",
):
    now = [datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)]
    auth_repo = MemoryAuthRepo(clock=lambda: now[0])
    credit_repo = MemoryCreditRepo(clock=lambda: now[0])
    scene_repo = MemorySceneRepo(clock=lambda: now[0])
    asset_repo = MemoryAssetRepo(clock=lambda: now[0])

    auth_svc = AuthService(auth_repo, login_limiter=LoginLimiter(max_attempts=10), clock=lambda: now[0])
    credit_svc = CreditService(credit_repo, clock=lambda: now[0])
    scene_svc = SceneService(scene_repo)
    data_dir = Path(tmp_dir) / "runtime_data"
    asset_svc = AssetService(
        asset_repo,
        blob_root=data_dir / "assets" / "blobs",
        upload_quota=UploadQuotaLimiter(window_seconds=60.0, max_uploads=max_uploads, max_bytes=max_bytes),
        clock=lambda: now[0],
    )
    source_root = Path(tmp_dir) / "source_tree"
    source_root.mkdir(parents=True, exist_ok=True)
    settings = BackendSettings(source_root=source_root, data_dir=data_dir, release_id="m2-test")
    admin_app = create_app(
        settings,
        auth_service=auth_svc,
        credit_service=credit_svc,
        scene_service=scene_svc,
        asset_service=asset_svc,
        trusted_origin=trusted_origin,
        public_user_only=False,
    )
    public_app = create_app(
        settings,
        auth_service=auth_svc,
        credit_service=credit_svc,
        scene_service=scene_svc,
        asset_service=asset_svc,
        trusted_origin="http://public.local",
        public_user_only=True,
    )
    return source_root, data_dir, auth_svc, scene_svc, asset_svc, admin_app, public_app


class ScenesAndDraftsDomainTests(unittest.TestCase):
    def test_concurrent_scenes_immutable_publish_idempotency_diff_and_portal_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _src, _data, auth_svc, _scene_svc, _asset_svc, admin_app, public_app = _build_m2_stack(tmp)

            async def run() -> None:
                admin = await auth_svc.create_user(
                    CreateUserRequest(username="sadmin", displayName="SceneAdmin", password="AdminPassword1!", role="admin"),
                    actor_id=None,
                )
                u1 = await auth_svc.create_user(
                    CreateUserRequest(
                        username="suser1",
                        displayName="User1",
                        password="UserPassword1!",
                        role="user",
                        sceneIds=["scene-a"],
                    ),
                    actor_id=admin.id,
                )
                u2 = await auth_svc.create_user(
                    CreateUserRequest(
                        username="suser2",
                        displayName="User2",
                        password="UserPassword1!",
                        role="user",
                        sceneIds=[],
                    ),
                    actor_id=admin.id,
                )
                adm_tok = (await auth_svc.create_api_token(admin.id, "adm")).token
                _, adm_cookie = await auth_svc.login("sadmin", "AdminPassword1!", client_ip="127.0.0.1")
                u1_tok = (await auth_svc.create_api_token(u1.id, "u1")).token
                u2_tok = (await auth_svc.create_api_token(u2.id, "u2")).token
                adm_h = {"Authorization": f"Bearer {adm_tok}"}
                u1_h = {"Authorization": f"Bearer {u1_tok}"}
                u2_h = {"Authorization": f"Bearer {u2_tok}"}

                async with (
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=admin_app), base_url="http://admin.local") as ac,
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=public_app), base_url="http://public.local") as pc,
                ):
                    # Create preset + 2 scenes
                    r_p = await ac.post(
                        "/api/v1/option-presets",
                        headers=adm_h,
                        json={"presetId": "ratio-preset", "name": "画幅", "payload": {"options": ["16:9", "9:16"]}},
                    )
                    self.assertEqual(r_p.status_code, 200)

                    wf_a = {
                        "sceneId": "scene-a",
                        "inputs": [{"key": "ratio", "type": "select", "optionPresetId": "ratio-preset"}],
                        "steps": [{"id": "s1", "name": "Render", "kind": "comfyui"}],
                    }
                    r_a = await ac.post(
                        "/api/v1/scenes",
                        headers=adm_h,
                        json={"sceneId": "scene-a", "name": "Scene A", "sortOrder": 1, "scene": {"title": "甲", "summary": "首版"}, "workflow": wf_a},
                    )
                    r_b = await ac.post(
                        "/api/v1/scenes",
                        headers=adm_h,
                        json={"sceneId": "scene-b", "name": "Scene B", "sortOrder": 2, "scene": {"title": "乙"}, "workflow": {"steps": [{"id": "b1", "name": "B1", "kind": "llm"}]}},
                    )
                    self.assertEqual((r_a.status_code, r_b.status_code), (200, 200))

                    # Concurrent edits to scene-a and scene-b both succeed independently
                    res_a, res_b = await asyncio.gather(
                        ac.patch("/api/v1/scenes/scene-a", headers=adm_h, json={"revision": 1, "name": "Scene A v2"}),
                        ac.patch("/api/v1/scenes/scene-b", headers=adm_h, json={"revision": 1, "name": "Scene B v2"}),
                    )
                    self.assertEqual((res_a.status_code, res_a.json()["revision"]), (200, 2))
                    self.assertEqual((res_b.status_code, res_b.json()["revision"]), (200, 2))

                    # Stale revision on scene-a conflicts
                    r_stale = await ac.patch("/api/v1/scenes/scene-a", headers=adm_h, json={"revision": 1, "name": "Stale"})
                    self.assertEqual((r_stale.status_code, r_stale.json()["code"]), (409, "SCENE_REVISION_CONFLICT"))

                    # Workflow publishedScene / sceneId mismatch validation
                    r_bad_wf = await ac.patch(
                        "/api/v1/scenes/scene-a",
                        headers=adm_h,
                        json={"revision": 2, "workflow": {"sceneId": "scene-a", "publishedScene": True, "steps": [{"id": "s1", "name": "R", "kind": "llm"}]}},
                    )
                    self.assertEqual((r_bad_wf.status_code, r_bad_wf.json()["code"]), (400, "INVALID_SCENE_DRAFT"))

                    # Deleting referenced option preset must be blocked (409 OPTION_PRESET_IN_USE)
                    r_del_p = await ac.delete("/api/v1/option-presets/ratio-preset?revision=1", headers=adm_h)
                    self.assertEqual((r_del_p.status_code, r_del_p.json()["code"]), (409, "OPTION_PRESET_IN_USE"))

                    # Publish scene-a idempotently with publicationId="pub-a-1"
                    r_pub1 = await ac.post(
                        "/api/v1/scenes/scene-a/publish",
                        headers=adm_h,
                        json={"revision": 2, "publicationId": "pub-a-1"},
                    )
                    self.assertEqual(r_pub1.status_code, 200)
                    self.assertTrue(r_pub1.json()["created"])
                    self.assertEqual(r_pub1.json()["version"]["version"], 1)

                    # Replaying same publicationId returns created=False and same v1
                    r_pub_replay = await ac.post(
                        "/api/v1/scenes/scene-a/publish",
                        headers=adm_h,
                        json={"revision": 2, "publicationId": "pub-a-1"},
                    )
                    self.assertEqual((r_pub_replay.status_code, r_pub_replay.json()["created"], r_pub_replay.json()["version"]["version"]), (200, False, 1))

                    # Reusing pub-a-1 for scene-b conflicts
                    r_pub_conflict = await ac.post(
                        "/api/v1/scenes/scene-b/publish",
                        headers=adm_h,
                        json={"revision": 2, "publicationId": "pub-a-1"},
                    )
                    self.assertEqual((r_pub_conflict.status_code, r_pub_conflict.json()["code"]), (409, "PUBLICATION_ID_CONFLICT"))

                    # Mutating preset & draft after publish leaves published v1 snapshot completely immutable!
                    r_p_upd = await ac.patch(
                        "/api/v1/option-presets/ratio-preset",
                        headers=adm_h,
                        json={"revision": 1, "payload": {"options": ["1:1"]}},
                    )
                    self.assertEqual(r_p_upd.status_code, 200)
                    await ac.patch(
                        "/api/v1/scenes/scene-a",
                        headers=adm_h,
                        json={"revision": 2, "scene": {"title": "草稿已改", "summary": "新版"}, "workflow": {"steps": [{"id": "s1", "name": "RenderNew", "kind": "comfyui"}]}},
                    )

                    r_v1 = await ac.get("/api/v1/scenes/scene-a/versions/1", headers=adm_h)
                    self.assertEqual(r_v1.json()["snapshot"]["scene"]["title"], "甲")
                    self.assertEqual(r_v1.json()["snapshot"]["optionPresets"][0]["payload"], {"options": ["16:9", "9:16"]})

                    # Diff draft against v1
                    r_diff = await ac.get("/api/v1/scenes/scene-a/diff?version=1", headers=adm_h)
                    self.assertFalse(r_diff.json()["equal"])
                    self.assertTrue(any(c["path"] == "scene.title" for c in r_diff.json()["changes"]))

                    # Public portal: u1 sees only published scene-a; never scene-b; u2 denied scene-a
                    r_u1_list = await pc.get("/api/v1/self/scenes", headers=u1_h)
                    self.assertEqual([item["sceneId"] for item in r_u1_list.json()["items"]], ["scene-a"])
                    r_u1_det = await pc.get("/api/v1/self/scenes/scene-a", headers=u1_h)
                    self.assertEqual((r_u1_det.status_code, r_u1_det.json()["title"]), (200, "甲"))
                    r_u2_deny = await pc.get("/api/v1/self/scenes/scene-a", headers=u2_h)
                    self.assertEqual((r_u2_deny.status_code, r_u2_deny.json()["code"]), (403, "SCENE_ACCESS_DENIED"))

                    # User drafts: owner isolation + favorites-first pagination + CAS
                    r_d1 = await pc.post("/api/v1/self/drafts", headers=u1_h, json={"draftId": "d1", "sceneId": "scene-a", "title": "普通草稿"})
                    r_d2 = await pc.post("/api/v1/self/drafts", headers=u1_h, json={"draftId": "d2", "sceneId": "scene-a", "title": "未收藏2"})
                    self.assertEqual((r_d1.status_code, r_d2.status_code), (200, 200))
                    await pc.patch("/api/v1/self/drafts/d1/favorite", headers=u1_h, json={"revision": 1, "isFavorite": True})
                    p1 = (await pc.get("/api/v1/self/drafts?limit=1", headers=u1_h)).json()
                    self.assertEqual((p1["items"][0]["draftId"], p1["hasMore"]), ("d1", True))
                    p2 = (await pc.get(f"/api/v1/self/drafts?limit=1&cursor={p1['nextCursor']}", headers=u1_h)).json()
                    self.assertEqual(p2["items"][0]["draftId"], "d2")
                    # u2 cannot read u1's draft
                    self.assertEqual((await pc.get("/api/v1/self/drafts/d1", headers=u2_h)).status_code, 404)

                    # Admin task drafts
                    r_td = await ac.post("/api/v1/task-drafts", headers=adm_h, json={"draftId": "td1", "sceneId": "scene-a", "title": "管理草稿", "summary": "摘要"})
                    self.assertEqual((r_td.status_code, r_td.json()["revision"]), (200, 1))
                    r_td_fav = await ac.patch("/api/v1/task-drafts/td1/favorite", headers=adm_h, json={"revision": 1, "isFavorite": True})
                    self.assertTrue(r_td_fav.json()["isFavorite"])

                    # In-process MCP calls: diff_scene with query arg + Cookie CSRF guard
                    mcp_diff = (
                        await ac.post(
                            "/mcp",
                            headers=adm_h,
                            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "diff_scene", "arguments": {"scene_id": "scene-a", "version": 1}}},
                        )
                    ).json()["result"]
                    self.assertFalse(mcp_diff["isError"])
                    self.assertFalse(mcp_diff["structuredContent"]["data"]["equal"])

                    mcp_csrf_bad = (
                        await ac.post(
                            "/mcp",
                            headers={"Cookie": f"{auth_svc.session_cookie_name}={adm_cookie}", "Origin": "http://evil.example"},
                            json={
                                "jsonrpc": "2.0",
                                "id": 2,
                                "method": "tools/call",
                                "params": {"name": "create_option_preset", "arguments": {"presetId": "p-bad", "name": "Bad", "payload": {}}},
                            },
                        )
                    ).json()["result"]
                    self.assertTrue(mcp_csrf_bad["isError"])
                    self.assertEqual(mcp_csrf_bad["structuredContent"]["error"]["code"], "INVALID_REQUEST_ORIGIN")

                    # Dual-port isolation blocks admin scene/preset/task-draft endpoints on public listener & strips OpenAPI/TS
                    self.assertEqual((await pc.get("/api/v1/scenes", headers=u1_h)).json()["code"], "PUBLIC_ENDPOINT_UNAVAILABLE")
                    self.assertEqual((await pc.get("/api/v1/task-drafts", headers=u1_h)).json()["code"], "PUBLIC_ENDPOINT_UNAVAILABLE")
                    pub_oas = (await pc.get("/api/v1/openapi.json")).json()
                    self.assertNotIn("/api/v1/scenes", pub_oas["paths"])
                    self.assertIn("/api/v1/self/scenes", pub_oas["paths"])
                    ts = generate_typescript_types(pub_oas)
                    self.assertIn("AvailableSceneListResponse", ts)
                    self.assertNotIn("SaveTaskDraftRequest", ts)

            asyncio.run(run())


class AssetsAndClipSelectionsTests(unittest.TestCase):
    def test_upload_quota_containment_owner_isolation_range_etag_and_clips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source_root, data_dir, auth_svc, _scene_svc, _asset_svc, admin_app, public_app = _build_m2_stack(
                tmp, max_uploads=2, max_bytes=128
            )

            async def run() -> None:
                admin = await auth_svc.create_user(
                    CreateUserRequest(username="aadmin", displayName="AssetAdmin", password="AdminPassword1!", role="admin"),
                    actor_id=None,
                )
                u1 = await auth_svc.create_user(
                    CreateUserRequest(username="auser1", displayName="A1", password="UserPassword1!", role="user"),
                    actor_id=admin.id,
                )
                u2 = await auth_svc.create_user(
                    CreateUserRequest(username="auser2", displayName="A2", password="UserPassword1!", role="user"),
                    actor_id=admin.id,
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
                    payload = b"0123456789ABCDEF"
                    r_up = await pc.post(
                        "/api/v1/self/assets/upload?assetId=clip-01&kind=video&project=drama-1&name=Shot1",
                        headers={**u1_h, "X-File-Name": "shot%20one.mp4", "Content-Type": "application/octet-stream"},
                        content=payload,
                    )
                    self.assertEqual(r_up.status_code, 200)
                    body = r_up.json()
                    self.assertEqual((body["assetId"], body["revision"], body["currentVersion"]), ("clip-01", 1, 1))
                    # Blobs stored strictly under data_dir, zero files under source_root
                    self.assertEqual(list(source_root.rglob("*")), [])
                    self.assertTrue(any((data_dir / "assets" / "blobs").rglob("*shot_one.mp4")))

                    # Static route ordering check: /projects before /{asset_id}
                    r_proj = await pc.get("/api/v1/self/assets/projects", headers=u1_h)
                    self.assertEqual(r_proj.status_code, 200)
                    self.assertEqual(r_proj.json()["projects"][0]["project"], "drama-1")

                    # Upload quota enforcement: 2nd upload ok, 3rd exceeds max_uploads=2 -> 429 + Retry-After
                    r_up2 = await pc.post(
                        "/api/v1/self/assets/upload?assetId=clip-02&kind=image",
                        headers={**u1_h, "X-File-Name": "img.png"},
                        content=b"PNGDATA",
                    )
                    self.assertEqual(r_up2.status_code, 200)
                    r_up3 = await pc.post(
                        "/api/v1/self/assets/upload?assetId=clip-03&kind=image",
                        headers={**u1_h, "X-File-Name": "img2.png"},
                        content=b"PNG2",
                    )
                    self.assertEqual((r_up3.status_code, r_up3.json()["code"]), (429, "UPLOAD_QUOTA_EXCEEDED"))
                    self.assertTrue(int(r_up3.headers.get("retry-after", "0")) >= 1)

                    # Owner isolation: u2 gets 404 on metadata and media bytes
                    self.assertEqual((await pc.get("/api/v1/self/assets/clip-01", headers=u2_h)).status_code, 404)
                    self.assertEqual((await pc.get("/api/v1/assets/clip-01/versions/1/media", headers=u2_h)).status_code, 404)

                    # Range reads: 200, 206 byte slice, suffix range, open-ended range, 416, HEAD, ETag 304
                    media_url = "/api/v1/assets/clip-01/versions/1/media"
                    r_full = await pc.get(media_url, headers=u1_h)
                    self.assertEqual((r_full.status_code, r_full.content), (200, payload))
                    self.assertEqual(r_full.headers.get("accept-ranges"), "bytes")
                    self.assertEqual(r_full.headers.get("x-content-type-options"), "nosniff")
                    self.assertEqual(r_full.headers.get("content-security-policy"), "default-src 'none'; sandbox")
                    etag = r_full.headers["etag"]

                    r_304 = await pc.get(media_url, headers={**u1_h, "If-None-Match": etag})
                    self.assertEqual(r_304.status_code, 304)

                    r_head = await pc.head(media_url, headers=u1_h)
                    self.assertEqual((r_head.status_code, r_head.content, r_head.headers.get("content-length")), (200, b"", "16"))

                    r_206 = await pc.get(media_url, headers={**u1_h, "Range": "bytes=2-5"})
                    self.assertEqual((r_206.status_code, r_206.content, r_206.headers.get("content-range")), (206, b"2345", "bytes 2-5/16"))

                    r_suf = await pc.get(media_url, headers={**u1_h, "Range": "bytes=-4"})
                    self.assertEqual((r_suf.status_code, r_suf.content, r_suf.headers.get("content-range")), (206, b"CDEF", "bytes 12-15/16"))

                    r_open = await pc.get(media_url, headers={**u1_h, "Range": "bytes=12-"})
                    self.assertEqual((r_open.status_code, r_open.content), (206, b"CDEF"))

                    r_416 = await pc.get(media_url, headers={**u1_h, "Range": "bytes=99-120"})
                    self.assertEqual((r_416.status_code, r_416.headers.get("content-range")), (416, "bytes */16"))

                    # Admin can manage assets on admin listener, public blocks admin asset routes
                    r_adm_get = await ac.get("/api/v1/assets/clip-01", headers=adm_h)
                    self.assertEqual(r_adm_get.status_code, 200)
                    r_adm_upd = await ac.patch("/api/v1/assets/clip-01", headers=adm_h, json={"revision": 1, "archived": True})
                    self.assertTrue(r_adm_upd.json()["archived"])
                    self.assertEqual((await pc.get("/api/v1/assets", headers=u1_h)).json()["code"], "PUBLIC_ENDPOINT_UNAVAILABLE")

                    # Clip selections: validation, CAS, owner isolation
                    r_bad_clip = await pc.post(
                        "/api/v1/self/clip-selections",
                        headers=u1_h,
                        json={"selectionId": "sel-1", "shots": [{"index": 2, "selectionShotId": "sh2"}]},
                    )
                    self.assertEqual((r_bad_clip.status_code, r_bad_clip.json()["code"]), (400, "INVALID_CLIP_SELECTION"))

                    r_clip = await pc.post(
                        "/api/v1/self/clip-selections",
                        headers=u1_h,
                        json={
                            "selectionId": "sel-1",
                            "title": "Cut 1",
                            "shots": [{"index": 1, "selectionShotId": "sh1", "assetId": "clip-01", "assetVersion": 1}],
                        },
                    )
                    self.assertEqual((r_clip.status_code, r_clip.json()["revision"]), (200, 1))
                    self.assertEqual((await pc.get("/api/v1/self/clip-selections/sel-1", headers=u2_h)).status_code, 404)
                    r_clip_del = await pc.delete("/api/v1/self/clip-selections/sel-1?revision=1", headers=u1_h)
                    self.assertTrue(r_clip_del.json()["deleted"])

            asyncio.run(run())


class PostgresM2SqlContractTests(unittest.TestCase):
    def test_postgres_scene_and_asset_repos_match_0001_schema(self) -> None:
        scene_cur = _SqlRecorderCursor(
            answers=[
                None,  # SELECT scene_versions WHERE publication_id = %s -> not found
                ("scene-a", "Scene A", 1, 2, "a" * 64, {"scene": {"title": "A"}, "workflow": {"steps": []}}, "2026-12-10T00:00:00Z"),
                (1,),  # COALESCE(MAX(version), 0) + 1
                ("scene-a", 1, "pub-1", "b" * 64, {"scene": {"title": "A"}, "workflow": {"steps": []}, "optionPresets": []}, "admin1", "2026-12-10T00:00:00Z"),
            ]
        )
        scene_repo = PostgresSceneRepo(Database(async_connect_factory=lambda: asyncio.sleep(0, result=_SqlRecorderConn(scene_cur))))

        asset_cur = _SqlRecorderCursor(
            answers=[
                None,  # SELECT ... FROM assets WHERE asset_id = %s FOR UPDATE
                ("a1", "proj1", "u1", "video", False, "a1/test.mp4", {"name": "Clip", "currentVersion": 1, "versions": [{"version": 1}]}, 1, "2026-12-10T00:00:00Z", "2026-12-10T00:00:00Z"),
                None,  # SELECT owner_user_id, revision FROM clip_selections WHERE selection_id = %s FOR UPDATE
                ("cs1", "u1", 1, {"title": "S1", "shots": []}, "2026-12-10T00:00:00Z"),
            ]
        )
        asset_repo = PostgresAssetRepo(Database(async_connect_factory=lambda: asyncio.sleep(0, result=_SqlRecorderConn(asset_cur))))

        async def run() -> None:
            created, ver = await scene_repo.publish_scene("scene-a", expected_revision=2, publication_id="pub-1", published_by="admin1")
            self.assertTrue(created)
            self.assertEqual(ver.version, 1)
            asset_row = await asset_repo.upsert_uploaded_asset(
                asset_id="a1",
                project="proj1",
                owner_user_id="u1",
                kind="video",
                blob_relpath="a1/test.mp4",
                version_record={"relpath": "a1/test.mp4", "filename": "test.mp4", "sizeBytes": 10},
                name="Clip",
                expected_revision=None,
            )
            self.assertEqual((asset_row.asset_id, asset_row.revision), ("a1", 1))
            clip_row = await asset_repo.save_clip_selection(
                "cs1", owner_user_id="u1", expected_revision=None, payload={"title": "S1", "shots": []}
            )
            self.assertEqual((clip_row.selection_id, clip_row.revision), ("cs1", 1))

        asyncio.run(run())
        scene_sql = "\n".join(q[0] for q in scene_cur.queries)
        asset_sql = "\n".join(q[0] for q in asset_cur.queries)
        self.assertIn("FROM scene_versions WHERE publication_id = %s", scene_sql)
        self.assertIn("FROM scenes WHERE scene_id = %s FOR UPDATE", scene_sql)
        self.assertIn("INSERT INTO scene_versions", scene_sql)
        self.assertIn("FROM assets WHERE asset_id = %s FOR UPDATE", asset_sql)
        self.assertIn("INSERT INTO assets", asset_sql)
        self.assertIn("INSERT INTO clip_selections", asset_sql)


if __name__ == "__main__":
    unittest.main()
