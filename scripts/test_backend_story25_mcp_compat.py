"""Regression tests for the story25 legacy-name MCP compatibility layer.

Verifies that the old tool names are registered on the shared OperationRegistry
with the right access level and that the submit adapter performs the required
translation: publicationId -> int version, version snapshot -> workflow, and
client runId -> SubmitRunRequest.
"""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.contracts.registry import OperationRegistry, OperationResult
from backend.domains.compat.models import (
    LandRunMediaCompatRequest,
    PrepareOwnSceneCompatRequest,
    SubmitOwnSceneCompatRequest,
    SubmitSceneCompatRequest,
    WaitRunCompatRequest,
)
from backend.domains.compat.routes import register_compat_routes
from backend.domains.runs.models import SubmitRunRequest
from backend.domains.runs.service import RunService  # noqa: F401 - documents the real dependency type
from backend.domains.scenes.service import SceneService  # noqa: F401


RUN_ID = "11111111-1111-4111-8111-111111111111"


class _VersionItem:
    def __init__(self, version: int, publication_id: str) -> None:
        self.version = version
        self.publicationId = publication_id
        self.contentHash = "abc"
        self.publishedBy = "admin"
        self.publishedAt = "2026-12-13T00:00:00Z"


class _StubSceneService:
    def __init__(self) -> None:
        self.workflow = {"sceneId": "scene-1", "name": "wf", "steps": []}
        self.snapshot = {"workflow": self.workflow}

    @staticmethod
    def authorize_scene(principal, scene_id: str) -> None:
        if principal.role != "admin" and scene_id not in principal.scene_ids:
            from backend.core.errors import ApiError

            raise ApiError(403, "SCENE_ACCESS_DENIED", "当前账号未被授权使用该场景")

    async def list_versions(self, scene_id: str, *, limit: int = 20, cursor: str | None = None):
        return SimpleNamespace(items=[_VersionItem(3, "pub-xyz"), _VersionItem(2, "pub-old")])

    async def get_version(self, scene_id: str, version: int):
        return SimpleNamespace(snapshot=self.snapshot, version=version)


class _StubRunService:
    def __init__(self) -> None:
        self.submitted: SubmitRunRequest | None = None
        self.owner_user_id: str | None = None
        self.enforce_user_cap: bool | None = None
        self.principal = None
        self.get_run_calls = 0

    async def submit_run(self, req, *, owner_user_id, enforce_user_cap, principal=None):
        self.submitted = req
        self.owner_user_id = owner_user_id
        self.enforce_user_cap = enforce_user_cap
        self.principal = principal
        return SimpleNamespace(
            runId=req.runId,
            status="queued",
            sceneId=req.sceneId,
            createdAt="2026-12-13T00:00:00Z",
        )

    async def get_run(self, run_id: str):
        self.get_run_calls += 1
        # Terminal status so wait_run returns immediately.
        return SimpleNamespace(
            runId=run_id,
            status="completed",
            sceneId="scene-1",
            stepCount=1,
            outputCount=1,
            error=None,
            pendingReview=None,
            outputs=[{"key": "out-1", "value": "hello"}],
            steps=[{"stepId": "st-1", "name": "step", "status": "completed", "outputs": [], "items": []}],
        )

    async def read_run_output_media(self, run_id, *, output_key, media_index=0, step_id=None,
                                    owner_scope=None, method="GET", **kwargs):
        return OperationResult(
            raw_body=b"\xff\xd8\xfffake-image-bytes",
            media_type="image/jpeg",
        )


class _StubSystemSettings:
    def __init__(self, root: str) -> None:
        self._root = root

    async def get_local_export(self):
        return {"root": self._root, "configured": bool(self._root)}


class _Ctx:
    def __init__(self, *, admin: bool = True) -> None:
        self.principal = SimpleNamespace(
            user_id="user-1",
            role="admin" if admin else "member",
            enabled=True,
            scene_ids=("scene-1",),
        )
        self.public_user_only = False
        self.query_params: dict[str, str] = {}
        self.path_params: dict[str, str] = {}
        self.method = "GET"
        self.sec_fetch_site = "same-site"
        self.auth_source = "token"
        self.origin = None
        self.host = "127.0.0.1"
        self.actor_header = None
        self.accept_header = None


def _registry():
    registry = OperationRegistry()
    scenes = _StubSceneService()
    runs = _StubRunService()
    register_compat_routes(registry, scenes, runs, release_id="test-release")
    return registry, scenes, runs


class Story25McpCompatTests(unittest.TestCase):
    def test_all_eight_legacy_tools_registered_with_correct_access(self):
        registry, _, _ = _registry()
        expected = {
            "get_workbench": "admin",
            "prepare_own_scene": "authenticated",
            "submit_scene": "admin",
            "submit_own_scene": "authenticated",
            "wait_run": "admin",
            "get_run_outputs": "admin",
            "get_step_result": "admin",
            "land_run_media": "admin",
        }
        for name, access in expected.items():
            op = registry.get_by_mcp(name)
            self.assertIsNotNone(op, f"missing mcp tool {name}")
            self.assertEqual(op.access, access, f"wrong access for {name}")
        defs = registry.mcp_tool_definitions()
        names = {d["name"] for d in defs}
        self.assertTrue(set(expected).issubset(names))

    def test_prepare_scene_resolves_publication_id(self):
        registry, _, _ = _registry()
        op = registry.get_by_mcp("prepare_own_scene")
        body = PrepareOwnSceneCompatRequest(sceneId="scene-1", versionId="pub-xyz", inputValues={})
        result = asyncio.run(op.handler(_Ctx(admin=False), body))
        self.assertTrue(result.valid)
        self.assertEqual(result.version, 3)
        self.assertEqual(result.versionId, "pub-xyz")
        self.assertEqual(result.nextAction, "confirm_then_submit_own_scene")

    def test_submit_scene_translates_snapshot_and_run_id(self):
        registry, scenes, runs = _registry()
        op = registry.get_by_mcp("submit_own_scene")
        body = SubmitOwnSceneCompatRequest(
            sceneId="scene-1",
            versionId="pub-xyz",
            inputValues={"prompt": "a cat"},
            runId=RUN_ID,
            maxReservedCreditsUnits=10,
        )
        result = asyncio.run(op.handler(_Ctx(admin=False), body))
        self.assertEqual(result.runId, RUN_ID)
        self.assertEqual(result.version, 3)
        self.assertEqual(result.status, "queued")
        # Verify translation into SubmitRunRequest.
        self.assertIsNotNone(runs.submitted)
        self.assertEqual(runs.submitted.sceneVersion, 3)
        self.assertEqual(runs.submitted.workflow, scenes.workflow)
        self.assertEqual(runs.submitted.inputValues, {"prompt": "a cat"})
        self.assertEqual(runs.submitted.maxReservedCreditsUnits, 10)
        self.assertEqual(runs.owner_user_id, "user-1")
        self.assertTrue(runs.enforce_user_cap)

    def test_admin_submit_scene_uses_admin_path(self):
        registry, scenes, runs = _registry()
        op = registry.get_by_mcp("submit_scene")
        body = SubmitSceneCompatRequest(
            sceneId="scene-1", versionId="pub-old", inputValues={}, runId=RUN_ID
        )
        result = asyncio.run(op.handler(_Ctx(admin=True), body))
        self.assertEqual(result.version, 2)  # admin accepts a historical version
        self.assertFalse(runs.enforce_user_cap)
        # Single-tenant local mode: every submission bills the fixed owner, so
        # the compat admin path is owner-scoped too (no free runs).
        self.assertEqual(runs.owner_user_id, "user-1")
        self.assertEqual(runs.submitted.sceneVersion, 2)
        self.assertEqual(runs.submitted.workflow, scenes.workflow)

    def test_submit_scene_rejects_bad_run_id(self):
        registry, _, runs = _registry()
        op = registry.get_by_mcp("submit_own_scene")
        body = SubmitOwnSceneCompatRequest(sceneId="scene-1", versionId="pub-xyz", runId="not-a-uuid")
        with self.assertRaises(Exception):
            asyncio.run(op.handler(_Ctx(admin=False), body))
        self.assertIsNone(runs.submitted)

    def test_wait_run_returns_terminal_status_immediately(self):
        registry, _, runs = _registry()
        op = registry.get_by_mcp("wait_run")
        body = WaitRunCompatRequest(runId=RUN_ID, timeoutSeconds=20)
        result = asyncio.run(op.handler(_Ctx(), body))
        self.assertEqual(result.status, "completed")
        self.assertFalse(result.timedOut)
        self.assertEqual(runs.get_run_calls, 1)

    def test_land_run_media_writes_inside_root_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = OperationRegistry()
            scenes = _StubSceneService()
            runs = _StubRunService()
            settings = _StubSystemSettings(tmp)
            register_compat_routes(registry, scenes, runs, settings, release_id="t")
            op = registry.get_by_mcp("land_run_media")
            body = LandRunMediaCompatRequest(
                runId=RUN_ID, outputKey="out-1", target="saved/image.jpg", onConflict="skip"
            )
            first = asyncio.run(op.handler(_Ctx(), body))
            self.assertEqual(first.status, "written")
            self.assertTrue(Path(first.path).is_file())
            self.assertEqual(first.mediaKind, "image")
            second = asyncio.run(op.handler(_Ctx(), body))
            self.assertEqual(second.status, "skipped_identical")
            # Overwrite on disk with different content; skip must describe disk file.
            disk_content = b"DIFFERENT-DISK-CONTENT"
            Path(first.path).write_bytes(disk_content)
            third = asyncio.run(op.handler(_Ctx(), body))
            self.assertEqual(third.status, "skipped_existing")
            self.assertEqual(third.mediaBytes, len(disk_content))
            self.assertEqual(third.sha256, __import__("hashlib").sha256(disk_content).hexdigest())

    def test_own_scene_rejects_unauthorized_scene(self):
        registry, _, _ = _registry()
        op = registry.get_by_mcp("submit_own_scene")
        ctx = _Ctx(admin=False)
        ctx.principal.scene_ids = ("other-scene",)  # scene-1 not authorized
        body = SubmitOwnSceneCompatRequest(
            sceneId="scene-1", versionId="pub-xyz", inputValues={}, runId=RUN_ID
        )
        with self.assertRaises(Exception) as ctx_err:
            asyncio.run(op.handler(ctx, body))
        self.assertEqual(getattr(ctx_err.exception, "code", None), "SCENE_ACCESS_DENIED")

    def test_land_run_media_rejects_root_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            fresh = OperationRegistry()
            settings = _StubSystemSettings(tmp)
            register_compat_routes(fresh, _StubSceneService(), _StubRunService(), settings, release_id="t")
            op = fresh.get_by_mcp("land_run_media")
            body = LandRunMediaCompatRequest(
                runId=RUN_ID, outputKey="out-1", target=".", onConflict="skip"
            )
            with self.assertRaises(Exception) as ctx:
                asyncio.run(op.handler(_Ctx(), body))
            self.assertEqual(getattr(ctx.exception, "code", None), "LOCAL_EXPORT_OUTSIDE_ROOT")

    def test_land_run_media_rejects_path_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            fresh = OperationRegistry()
            settings = _StubSystemSettings(tmp)
            register_compat_routes(fresh, _StubSceneService(), _StubRunService(), settings, release_id="t")
            op = fresh.get_by_mcp("land_run_media")
            body = LandRunMediaCompatRequest(
                runId=RUN_ID, outputKey="out-1", target="../escape.jpg", onConflict="skip"
            )
            with self.assertRaises(Exception) as ctx:
                asyncio.run(op.handler(_Ctx(), body))
            exc = ctx.exception
            self.assertEqual(getattr(exc, "code", None), "LOCAL_EXPORT_OUTSIDE_ROOT")


    def test_mcp_tools_call_does_not_pop_body_fields(self):
        """End-to-end JSON-RPC tools/call: proves P0 path-param pop cannot drop body fields.

        The retired implementation used {sceneId}/{runId} path placeholders that
        collide with body field names; mcp.py pops path params from arguments before
        model_validate, so required fields went missing. All compat ops now use
        static paths; this test drives the real MCP router to prove the fix.
        """
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from backend.contracts.mcp import create_mcp_router
        from backend.core.security import Principal, RequestContext
        from backend.contracts.registry import path_parameter_names

        scenes = _StubSceneService()
        runs = _StubRunService()
        registry = OperationRegistry()
        register_compat_routes(registry, scenes, runs, release_id="t")

        # Guard: every compat op must be path-param free.
        self.assertTrue(all(not path_parameter_names(op.path) for op in registry.operations))

        admin = Principal(
            user_id="admin-1", username="admin", role="admin", enabled=True
        )

        async def resolver(request):
            return RequestContext(
                request_id="mcp-test",
                principal=admin,
                method="POST",
                auth_source="bearer",
            )

        app = FastAPI()
        app.include_router(create_mcp_router(registry, resolver, release_id="t"))
        client = TestClient(app)
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "submit_own_scene",
                "arguments": {
                    "sceneId": "scene-1",
                    "versionId": "pub-xyz",
                    "inputValues": {"prompt": "a cat"},
                    "runId": RUN_ID,
                    "maxReservedCreditsUnits": 5,
                },
            },
        }
        response = client.post("/mcp", json=payload, headers={"Accept": "application/json"})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        result = body["result"]
        structured = result["structuredContent"]
        self.assertTrue(structured["ok"], f"tools/call failed: {structured}")
        self.assertEqual(structured["data"]["runId"], RUN_ID)
        self.assertEqual(structured["data"]["version"], 3)
        self.assertIsNotNone(runs.submitted)
        self.assertEqual(runs.submitted.sceneVersion, 3)


if __name__ == "__main__":
    unittest.main()
