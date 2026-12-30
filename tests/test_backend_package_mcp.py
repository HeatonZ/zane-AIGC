"""Package-scoped Streamable HTTP MCP tests covering single-action, multi-stage stateful packages, and ACL isolation."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import tempfile
import unittest
from typing import Any

import httpx

from backend.app import create_app
from backend.contracts.registry import OperationResult
from backend.core.config import BackendSettings
from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.assets.repo import MemoryAssetRepo
from backend.domains.assets.service import AssetService
from backend.domains.credits.repo import MemoryCreditRepo
from backend.domains.credits.service import CreditService
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.service import CodePackageService

PACKAGES_ROOT = Path(__file__).resolve().parents[1] / "scene-packages"


class _StubRunService:
    """In-memory archived run media reader for testing view_run_image."""

    def __init__(self) -> None:
        self.files: dict[tuple[str, str], tuple[bytes, str]] = {
            ("run-123", "out.png"): (b"\x89PNG\r\n\x1a\nfake-png-bytes", "image/png"),
            ("run-big", "huge.png"): (b"x" * (4 * 1024 * 1024 + 16), "image/png"),
        }

    async def read_run_media(
        self,
        run_id_raw: str,
        filename: str,
        *,
        owner_scope: str | None = None,
    ) -> OperationResult:
        item = self.files.get((run_id_raw, filename))
        if item is None:
            raise ApiError(404, "OBJECT_NOT_FOUND", "运行媒体文件不存在")
        raw, mime = item
        return OperationResult(status_code=200, raw_body=raw, media_type=mime)


class _StubJsWorker:
    """In-memory worker recording package invocations without spawning external providers."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def invoke(self, method: str, params: dict[str, Any], *, timeout_seconds: float, callbacks: Any) -> dict[str, Any]:
        self.calls.append({"method": method, "params": params, "timeout": timeout_seconds})
        pkg_id = params["packageId"]
        inputs = params.get("inputs") or {}
        action = params.get("action") or inputs.get("action")
        if pkg_id == "drama_studio" and action == "create_series":
            await callbacks.store_set(
                "episode-state",
                {"series": {inputs.get("series", "demo"): {"bible": inputs.get("series_bible", "")}}},
                {},
            )
            return {"result": {"outputs": {"series": inputs.get("series"), "action": action}}}
        if inputs.get("prompt") == "oversized-image":
            return {"result": {"outputs": {"result": ["/api/v1/self/runs/run-big/media/huge.png"], "action": action}}}
        return {
            "result": {
                "outputs": {
                    "result": ["/api/v1/self/runs/run-123/media/out.png"],
                    "action": action,
                    "echoInputs": inputs,
                }
            }
        }


class PackageMcpTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="zane_pkg_mcp_")))
        self.credit_repo = MemoryCreditRepo()
        self.credit_service = CreditService(self.credit_repo)
        self.asset_service = AssetService(MemoryAssetRepo(), blob_root=self.root / "assets")
        self.pkg_repo = MemoryPackageRepo(credit_repo=self.credit_repo)
        self.worker = _StubJsWorker()
        self.run_service = _StubRunService()
        self.pkg_service = CodePackageService(
            self.pkg_repo,
            packages_root=PACKAGES_ROOT,
            js_worker=self.worker,  # type: ignore[arg-type]
        )

        self.user_ai = Principal("u-ai", "Alice", "user", True, package_ids=("ai_image",))
        self.user_multi = Principal(
            "u-multi", "Bob", "user", True, package_ids=("ai_image", "drama_studio", "story_video")
        )
        self.user_disabled = Principal("u-off", "Disabled", "user", False, package_ids=("ai_image",))
        self.admin = Principal("u-admin", "Admin", "admin", True)

        for uid in ("u-ai", "u-multi"):
            await self.credit_repo.apply_delta(
                user_id=uid,
                delta_units=5000,
                kind="adjustment",
                ref_type="test",
                ref_id=uid,
                idempotency_key=f"init-{uid}",
                actor_user_id=None,
                note="seed",
            )

        self.active_principal: Principal | None = self.user_ai
        settings = BackendSettings(source_root=PACKAGES_ROOT.parent, data_dir=self.root, release_id="test-rel")

        async def resolve_principal(_request: Any) -> Principal | None:
            return self.active_principal

        self.public_app = create_app(
            settings,
            auth_resolver=resolve_principal,
            run_service=self.run_service,  # type: ignore[arg-type]
            credit_service=self.credit_service,
            asset_service=self.asset_service,
            package_service=self.pkg_service,
            public_user_only=True,
            is_public_entry=True,
            local_only=False,
        )
        self.admin_app = create_app(
            settings,
            auth_resolver=resolve_principal,
            run_service=self.run_service,  # type: ignore[arg-type]
            credit_service=self.credit_service,
            asset_service=self.asset_service,
            package_service=self.pkg_service,
            public_user_only=False,
            is_public_entry=False,
            local_only=False,
        )
        self.pub_client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=self.public_app), base_url="http://public.test")
        )
        self.adm_client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=self.admin_app), base_url="http://admin.test")
        )

    async def rpc(self, client: httpx.AsyncClient, path: str, method: str, **params: Any) -> dict[str, Any]:
        resp = await client.post(path, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertIn("result", body, body)
        return body["result"]

    async def call_tool(
        self, client: httpx.AsyncClient, path: str, name: str, arguments: dict[str, Any], *, expect_error: str | None = None
    ) -> dict[str, Any]:
        result = await self.rpc(client, path, "tools/call", name=name, arguments=arguments)
        payload = result["structuredContent"]
        if expect_error is not None:
            self.assertTrue(result["isError"], payload)
            self.assertEqual(payload["error"]["code"], expect_error)
            return payload["error"]
        self.assertFalse(result["isError"], payload)
        return payload["data"]

    async def test_ai_image_single_action_mcp_and_public_root_binding(self) -> None:
        self.active_principal = self.user_ai

        # Public root /mcp auto-binds to the user's single CDK package (ai_image)
        init = await self.rpc(self.adm_client, "/mcp", "initialize")
        self.assertEqual(init["serverInfo"]["name"], "zane-package-ai_image")

        tools = {t["name"]: t for t in (await self.rpc(self.adm_client, "/mcp", "tools/list"))["tools"]}
        self.assertIn("generate_image", tools)
        self.assertIn("get_run_status", tools)
        self.assertIn("get_account_credits", tools)
        self.assertIn("upload_media", tools)
        self.assertIn("view_run_image", tools)
        self.assertIn("get_account_credits", tools)
        self.assertIn("upload_media", tools)

        # Strictly no admin or generic registry meta-tools exposed
        for forbidden in (
            "list_code_packages",
            "update_code_package_config",
            "reload_code_package",
            "list_assets",
            "list_own_packages",
            "start_own_package_run",
            "list_legacy_archive",
        ):
            self.assertNotIn(forbidden, tools)

        schema = tools["generate_image"]["inputSchema"]
        self.assertEqual(schema["required"], ["prompt"])
        self.assertFalse(schema["additionalProperties"])
        self.assertIn("clientRequestId", schema["properties"])
        self.assertIn("images", schema["properties"])
        self.assertEqual(schema["properties"]["images"]["type"], "array")
        self.assertIn("0.05", tools["generate_image"]["description"])

        # Resources only expose package-scoped URIs, never admin zane://guide/*
        resources = (await self.rpc(self.adm_client, "/mcp", "resources/list"))["resources"]
        uris = [r["uri"] for r in resources]
        self.assertEqual(uris, ["pkg://ai_image/info"])
        info_read = await self.rpc(self.adm_client, "/mcp", "resources/read", uri="pkg://ai_image/info")
        info_doc = json.loads(info_read["contents"][0]["text"])
        self.assertEqual(info_doc["packageId"], "ai_image")
        self.assertEqual(info_doc["tools"], ["generate_image"])

        # Auxiliary tools: estimate_cost, get_account_credits, upload_media
        cost = await self.call_tool(self.adm_client, "/mcp", "estimate_cost", {})
        self.assertTrue(cost["billable"])
        self.assertAlmostEqual(cost["costPlan"]["total"], 0.05)

        credits = await self.call_tool(self.adm_client, "/mcp", "get_account_credits", {})
        self.assertGreater(credits["available"], 0)

        uploaded = await self.call_tool(
            self.adm_client,
            "/mcp",
            "upload_media",
            {"fileName": "ref.png", "contentBase64": base64.b64encode(b"fake-png").decode("ascii"), "kind": "image"},
        )
        self.assertTrue(uploaded["previewUrl"])

        # Execute generate_image with idempotency key & check status + list_runs
        run = await self.call_tool(
            self.adm_client,
            "/mcp",
            "generate_image",
            {"prompt": "orange cat on windowsill", "images": [uploaded["previewUrl"]], "clientRequestId": "req-cat-1"},
        )
        self.assertEqual(run["packageRunId"], "req-cat-1")
        self.assertEqual(run["status"], "completed")
        # Idempotent replay rejects duplicate execution and does not invoke worker a second time
        await self.call_tool(
            self.adm_client,
            "/mcp",
            "generate_image",
            {"prompt": "orange cat on windowsill", "clientRequestId": "req-cat-1"},
            expect_error="PACKAGE_RUN_ALREADY_EXISTS",
        )
        self.assertEqual(len(self.worker.calls), 1)
        status = await self.call_tool(self.adm_client, "/mcp", "get_run_status", {"packageRunId": "req-cat-1"})
        self.assertEqual(status["status"], "completed")
        self.assertEqual(len(status["mediaOutputs"]), 1)
        self.assertEqual(status["mediaOutputs"][0]["media"][0]["url"], "/api/v1/self/runs/run-123/media/out.png")

        # view_run_image returns standard MCP multimodal image block alongside metadata
        img_rpc = await self.rpc(
            self.adm_client, "/mcp", "tools/call", name="view_run_image", arguments={"packageRunId": "req-cat-1"}
        )
        self.assertFalse(img_rpc["isError"], img_rpc)
        self.assertEqual(len(img_rpc["content"]), 2)
        self.assertEqual(img_rpc["content"][1]["type"], "image")
        self.assertEqual(img_rpc["content"][1]["mimeType"], "image/png")
        self.assertEqual(
            base64.b64decode(img_rpc["content"][1]["data"]),
            b"\x89PNG\r\n\x1a\nfake-png-bytes",
        )
        self.assertEqual(img_rpc["structuredContent"]["data"]["totalImages"], 1)

        # Out-of-range mediaIndex rejected cleanly
        await self.call_tool(
            self.adm_client,
            "/mcp",
            "view_run_image",
            {"packageRunId": "req-cat-1", "mediaIndex": 3},
            expect_error="RUN_IMAGE_NOT_FOUND",
        )

        # Oversized image (> 4 MiB) rejected with IMAGE_TOO_LARGE
        big_run = await self.call_tool(
            self.adm_client, "/mcp", "generate_image", {"prompt": "oversized-image", "clientRequestId": "req-big-1"}
        )
        await self.call_tool(
            self.adm_client,
            "/mcp",
            "view_run_image",
            {"packageRunId": big_run["packageRunId"]},
            expect_error="IMAGE_TOO_LARGE",
        )

        listed = await self.call_tool(self.adm_client, "/mcp", "list_runs", {"limit": 10})
        self.assertEqual(len(listed["items"]), 2)

        # Unknown argument rejected by the tool surface; a missing declared input is the
        # manifest contract's business, reported as the shared structured code.
        await self.call_tool(
            self.adm_client, "/mcp", "generate_image", {"prompt": "hi", "extraField": 1}, expect_error="INVALID_REQUEST"
        )
        missing_prompt = await self.call_tool(
            self.adm_client, "/mcp", "generate_image", {}, expect_error="PACKAGE_INPUT_INVALID"
        )
        self.assertEqual(missing_prompt["details"]["fieldPath"], "inputs.prompt")
        self.assertEqual(missing_prompt["details"]["actualType"], "missing")

    async def test_drama_regular_mcp_has_assets_and_one_complete_storyboard(self) -> None:
        self.active_principal = self.user_multi
        path = "/mcp/packages/drama_studio"
        listed = (await self.rpc(self.adm_client, path, "tools/list"))["tools"]
        tools = {tool["name"]: tool["inputSchema"] for tool in listed}
        self.assertIn("design_visual_assets", tools)
        self.assertIn("manage_assets", tools)
        self.assertIn("inspect_episode", tools)
        self.assertIn("reset_stale_segments", tools)
        self.assertIn("render_animatic", tools)
        self.assertIn("wait_run", tools)
        self.assertIn("view_asset_image", tools)
        by_name = {tool["name"]: tool for tool in listed}
        self.assertTrue(by_name["inspect_episode"]["annotations"]["readOnlyHint"])
        self.assertFalse(by_name["reset_stale_segments"]["annotations"]["readOnlyHint"])
        for idem_tool in ("inspect_episode", "create_series", "assemble_episode", "render_animatic"):
            self.assertTrue(by_name[idem_tool]["annotations"]["idempotentHint"], idem_tool)
        for non_idem_tool in (
            "produce_segment",
            "design_visual_assets",
            "generate_storyboard",
            "render_episode",
            "render_voice_tracks",
            "upscale_segment",
        ):
            self.assertFalse(by_name[non_idem_tool]["annotations"]["idempotentHint"], non_idem_tool)
        self.assertIn("0.5", by_name["generate_storyboard"]["description"])
        self.assertIn("dry_run", tools["produce_segment"]["properties"])
        self.assertTrue(
            {"raw_prompt", "custom_prompt", "prompt_mode"} <= tools["produce_segment"]["properties"].keys()
        )
        for override_tool in (
            "create_series",
            "update_series",
            "create_episode",
            "generate_storyboard",
            "render_episode",
        ):
            self.assertTrue(
                {"custom_prompt", "prompt_mode"} <= tools[override_tool]["properties"].keys(),
                override_tool,
            )
        self.assertIn("allow_partial", tools["assemble_episode"]["properties"])
        self.assertEqual(tools["assemble_episode"]["properties"]["require_reviewed"]["type"], "boolean")
        self.assertEqual(
            tools["review_segment"]["properties"]["review_scope"]["enum"],
            ["full", "agent_auto", "human_audio"],
        )
        self.assertEqual(
            tools["assemble_episode"]["properties"]["review_gate"]["enum"],
            ["none", "agent_auto", "full"],
        )
        self.assertEqual(tools["assemble_episode"]["properties"]["emit_otio"]["type"], "boolean")
        self.assertIn("export_editing_plan", tools)
        self.assertEqual(tools["export_editing_plan"]["properties"]["emit_otio"]["type"], "boolean")
        self.assertEqual(tools["export_editing_plan"]["required"], ["series", "episode_no"])
        export_tool_full = next(t for t in listed if t["name"] == "export_editing_plan")
        self.assertIs(export_tool_full["annotations"]["idempotentHint"], True)
        self.assertIn("neutral", tools["create_series"]["properties"]["format_preset"]["enum"])
        # Nested JSON Schema projection assertions (Phase 3B)
        dialogue_schema = tools["produce_segment"]["properties"]["dialogue"]
        self.assertEqual(dialogue_schema["type"], "array")
        self.assertIn("anyOf", dialogue_schema["items"])
        beats_schema = tools["produce_segment"]["properties"]["beats"]
        self.assertEqual(beats_schema["type"], "array")
        self.assertIn("duration_sec", beats_schema["items"]["properties"])
        shots_schema = tools["render_episode"]["properties"]["shots"]
        self.assertEqual(shots_schema["type"], "array")
        self.assertEqual(shots_schema["items"]["required"], ["segment"])
        clips_schema = tools["assemble_episode"]["properties"]["clips"]
        self.assertEqual(clips_schema["type"], "array")
        self.assertEqual(clips_schema["items"]["required"], ["segment"])
        sub_schema = tools["assemble_episode"]["properties"]["subtitle_style"]
        self.assertEqual(sub_schema["type"], "object")
        self.assertIn("fontSize", sub_schema["properties"])
        self.assertIn("segment", tools["generate_storyboard"]["properties"])
        # No real package manifest may reference undeclared inputs in mcp.actions.
        packages_root = Path(__file__).resolve().parents[1] / "scene-packages"
        for pkg_id in ("ai_image", "story_video", "drama_studio"):
            spec = json.loads((packages_root / pkg_id / "package.json").read_text(encoding="utf-8"))["zaneScenePackage"]
            declared_keys = {f["key"] for f in spec.get("inputs") or [] if isinstance(f, dict) and isinstance(f.get("key"), str)}
            for act in (spec.get("mcp") or {}).get("actions") or []:
                for key in [*(act.get("inputFields") or []), *(act.get("requiredFields") or [])]:
                    self.assertIn(key, declared_keys, f"{pkg_id}.{act.get('toolName')}.{key}")
        self.assertEqual(
            [tool["name"] for tool in listed if tool["name"].startswith("generate_storyboard")],
            ["generate_storyboard"],
        )
        self.assertEqual(tools["design_visual_assets"]["required"], ["series", "episode_no"])
        self.assertEqual(tools["manage_assets"]["required"], ["series"])
        self.assertEqual(tools["delete_episode"]["required"], ["series", "episode_no"])
        self.assertEqual(
            set(tools["delete_episode"]["properties"]),
            {"series", "episode_no", "clientRequestId", "asyncMode"},
        )
        self.assertTrue({"asset_mode", "asset_scope", "max_assets", "save_scope"} <=
                        tools["design_visual_assets"]["properties"].keys())
        self.assertTrue({"asset_op", "asset_type", "asset_version"} <= tools["manage_assets"]["properties"].keys())
        self.assertTrue({"storyboard_shots", "max_sheets", "sheet_offset", "start_segment"} <=
                        tools["generate_storyboard"]["properties"].keys())
        self.assertEqual(tools["generate_storyboard"]["properties"]["max_sheets"]["maximum"], 100)
        self.assertNotIn("design_short_video", tools)
        self.assertEqual(self.worker.calls, [])  # discovery must not submit any action

        base = {"series": "隔离制作", "episode_no": "1"}
        for tool, action, options in (
            ("design_visual_assets", "generate_assets", {"asset_mode": "hero_master", "max_assets": 2, "save_scope": "episode"}),
            ("manage_assets", "manage_assets", {"asset_op": "list", "asset_type": "character"}),
            ("generate_storyboard", "generate_storyboard", {"max_sheets": 2, "sheet_offset": 0, "start_segment": "s01"}),
            ("produce_segment", "run_segment", {"segment": "s01", "raw_prompt": "RAW ONLY", "prompt_mode": "replace"}),
            ("produce_segment", "run_segment", {
                "segment": "s01",
                "dialogue": [{"speaker": "林晚", "line": "开始", "mode": "dialogue"}, "林晚（内心）：冷静"],
                "beats": [{"action": "推门", "duration_sec": 3}],
            }),
            ("assemble_episode", "assemble_episode", {"require_reviewed": True}),
            ("assemble_episode", "assemble_episode", {
                "clips": [{"segment": "s01", "trim_start": 0, "duration_sec": 4}],
                "subtitle_style": {"position": "bottom", "fontSize": 40, "speakerPrefix": False},
            }),
        ):
            with self.subTest(tool=tool):
                await self.call_tool(self.adm_client, path, tool, {**base, **options})
                self.assertEqual(self.worker.calls[-1]["params"]["inputs"], {**base, **options, "action": action})

        count = len(self.worker.calls)
        # Invalid nested field type / missing nested required key -> PACKAGE_INPUT_INVALID.
        await self.call_tool(
            self.adm_client, path, "assemble_episode",
            {**base, "clips": [{"trim_start": 0}]},
            expect_error="PACKAGE_INPUT_INVALID",
        )
        await self.call_tool(
            self.adm_client, path, "assemble_episode",
            {**base, "subtitle_style": {"fontSize": "large"}},
            expect_error="PACKAGE_INPUT_INVALID",
        )
        # Missing declared input -> shared PACKAGE_INPUT_INVALID; undeclared key -> INVALID_REQUEST.
        await self.call_tool(self.adm_client, path, "delete_episode", {"series": base["series"]},
                             expect_error="PACKAGE_INPUT_INVALID")
        await self.call_tool(self.adm_client, path, "delete_episode", {**base, "asset_version": 1},
                             expect_error="INVALID_REQUEST")
        self.assertEqual(len(self.worker.calls), count)


    async def test_drama_studio_multi_stage_actions_and_state_resource(self) -> None:
        self.active_principal = self.user_multi
        path = "/mcp/packages/drama_studio"

        init = await self.rpc(self.adm_client, path, "initialize")
        self.assertEqual(init["serverInfo"]["name"], "zane-package-drama_studio")

        tools = {t["name"]: t for t in (await self.rpc(self.adm_client, path, "tools/list"))["tools"]}
        for expected in (
            "create_series",
            "create_episode",
            "update_episode",
            "review_story",
            "inspect_episode",
            "generate_storyboard",
            "review_segment",
            "produce_segment",
            "select_take",
            "upscale_segment",
            "assemble_episode",
            "upload_media",
            "view_run_image",
        ):
            self.assertIn(expected, tools)
        for removed in ("ideate_topics", "create_story", "adapt_long_text", "design_short_video"):
            self.assertNotIn(removed, tools)
        self.assertEqual(
            tools["select_take"]["inputSchema"]["required"],
            ["series", "episode_no", "segment", "take_id"],
        )
        # Non-billable planning action should not advertise generation fee; produce_segment should
        self.assertNotIn("0.5", tools["create_series"]["description"])
        self.assertIn("0.5", tools["produce_segment"]["description"])

        subtitles = tools["assemble_episode"]["inputSchema"]["properties"]["auto_subtitles"]
        self.assertEqual(subtitles["type"], "boolean")
        await self.call_tool(self.adm_client, path, "assemble_episode", {"series": "字幕验证", "episode_no": "1", "auto_subtitles": False})
        self.assertIs(self.worker.calls[-1]["params"]["inputs"]["auto_subtitles"], False)

        # An existing saved layout must retain its custom label/order, without making
        # it impossible for the ordinary user to enter mandatory series fields.
        legacy = {"layout": "workspace", "workspace": {"title": "自定义工坊", "multiTurn": {
            "seriesFields": ["style", "series"], "stageActions": [
                {"action": "assemble_episode", "label": "我的合片", "inputFields": ["clips"]}]}}}
        await self.pkg_repo.upsert_config("drama_studio", expected_revision=0, config={"presentation": legacy})
        effective = (await self.pkg_service.get_authorized_package_summary(self.user_multi, "drama_studio")).presentation
        self.assertEqual(effective["workspace"]["title"], "自定义工坊")
        mt = effective["workspace"]["multiTurn"]
        self.assertEqual(mt["seriesFields"], ["series_bible", "style", "series"])
        self.assertEqual(mt["stageActions"][0], {"action": "assemble_episode", "label": "我的合片", "inputFields": ["clips", "auto_subtitles"], "showInputFields": True})
        self.assertEqual((await self.pkg_repo.get_config("drama_studio")).config["presentation"], legacy)

        # State resource before initialization returns initialized=False gracefully
        res_list = (await self.rpc(self.adm_client, path, "resources/list"))["resources"]
        self.assertIn("pkg://drama_studio/state/episode-state", [r["uri"] for r in res_list])
        before = await self.rpc(
            self.adm_client, path, "resources/read", uri="pkg://drama_studio/state/episode-state"
        )
        before_doc = json.loads(before["contents"][0]["text"])
        self.assertFalse(before_doc["initialized"])

        # Calling create_series writes state; reading resource reflects it
        await self.call_tool(
            self.adm_client,
            path,
            "create_series",
            {"series": "猫老板", "series_bible": "赛博都市轻喜剧"},
        )
        after = await self.rpc(
            self.adm_client, path, "resources/read", uri="pkg://drama_studio/state/episode-state"
        )
        after_doc = json.loads(after["contents"][0]["text"])
        self.assertTrue(after_doc["initialized"])
        self.assertIn("猫老板", after_doc["value"]["series"])

        # Test wait_run, view_asset_image, and view_run_image with asset URL
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16 + b"IHDR" + b"\x00" * 8
        uploaded = await self.call_tool(
            self.adm_client,
            path,
            "upload_media",
            {
                "fileName": "anchor.png",
                "contentBase64": base64.b64encode(png_bytes).decode("ascii"),
                "kind": "image",
                "createId": "asset-anchor-1",
            },
        )
        asset_id = uploaded.get("asset", {}).get("assetId") or uploaded.get("assetId") or "asset-anchor-1"
        asset_img_rpc = await self.rpc(
            self.adm_client,
            path,
            "tools/call",
            name="view_asset_image",
            arguments={"assetId": asset_id, "version": 1},
        )
        self.assertFalse(asset_img_rpc["isError"], asset_img_rpc)
        self.assertEqual(asset_img_rpc["content"][1]["type"], "image")
        self.assertEqual(base64.b64decode(asset_img_rpc["content"][1]["data"]), png_bytes)

        wait_res = await self.call_tool(
            self.adm_client,
            path,
            "wait_run",
            {"packageRunId": submitted["packageRunId"] if "submitted" in locals() else (
                await self.call_tool(self.adm_client, path, "create_series", {"series": "等待测试", "series_bible": "世界观"})
            )["packageRunId"], "timeoutSeconds": 3},
        )
        self.assertEqual(wait_res["status"], "completed")
        self.assertFalse(wait_res["timedOut"])

        # Calling produce_segment routes to action="run_segment", select_take routes to action="select_take"
        await self.call_tool(
            self.adm_client,
            path,
            "produce_segment",
            {"series": "猫老板", "episode_no": "1", "segment": "s01", "brief": "开场特写"},
        )
        self.assertEqual(self.worker.calls[-1]["params"]["inputs"]["action"], "run_segment")

        await self.call_tool(
            self.adm_client,
            path,
            "select_take",
            {"series": "猫老板", "episode_no": "1", "segment": "s01", "take_id": "take-abc"},
        )
        self.assertEqual(self.worker.calls[-1]["params"]["inputs"]["action"], "select_take")
        self.assertEqual(self.worker.calls[-1]["params"]["inputs"]["take_id"], "take-abc")

    async def test_story_video_single_tool_with_media_upload(self) -> None:
        self.active_principal = self.user_multi
        path = "/mcp/packages/story_video"
        tools = {t["name"]: t for t in (await self.rpc(self.adm_client, path, "tools/list"))["tools"]}
        self.assertIn("create_story_video", tools)
        for retired_action in ("ideate_topics", "write_story", "adapt_source"):
            self.assertNotIn(retired_action, tools)
        for active_action in ("create_story", "review_story", "generate_assets"):
            self.assertIn(active_action, tools)
        # story_video declares image_list/audio_list inputs, so upload_media is projected
        self.assertIn("upload_media", tools)

        await self.call_tool(self.adm_client, path, "review_story", {"series": "回归系列"})
        self.assertEqual(self.worker.calls[-1]["params"]["inputs"]["action"], "review_story")
    async def test_acl_isolation_and_protocol_guards(self) -> None:
        # Unauthenticated -> 401
        self.active_principal = None
        r401 = await self.adm_client.post(
            "/mcp/packages/ai_image", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}
        )
        self.assertEqual(r401.status_code, 401)

        # Disabled account -> 401
        self.active_principal = self.user_disabled
        r_dis = await self.adm_client.post(
            "/mcp/packages/ai_image", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}
        )
        self.assertEqual(r_dis.status_code, 401)

        # Cross-package access denied -> 403
        self.active_principal = self.user_ai
        r403 = await self.adm_client.post(
            "/mcp/packages/drama_studio", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}
        )
        self.assertEqual(r403.status_code, 403)
        self.assertEqual(r403.json()["code"], "PACKAGE_ACCESS_DENIED")

        # Multi-package user hitting /mcp receives Base MCP (zero admin tools)
        self.active_principal = self.user_multi
        base_init = await self.rpc(self.adm_client, "/mcp", "initialize")
        self.assertEqual(base_init["serverInfo"]["name"], "zane-base-mcp")
        base_tools = {t["name"]: t for t in (await self.rpc(self.adm_client, "/mcp", "tools/list"))["tools"]}
        for expected in (
            "get_current_user",
            "list_packages",
            "get_run_status",
            "view_run_image",
            "get_account_credits",
            "upload_media",
            "list_my_assets",
        ):
            self.assertIn(expected, base_tools)
        for forbidden in ("list_code_packages", "update_code_package_config", "get_workbench", "list_assets"):
            self.assertNotIn(forbidden, base_tools)

        me = await self.call_tool(self.adm_client, "/mcp", "get_current_user", {})
        self.assertEqual(me["userId"], "u-multi")
        pkgs = await self.call_tool(self.adm_client, "/mcp", "list_packages", {})
        pkg_ids = {p["packageId"] for p in pkgs["packages"]}
        self.assertTrue({"ai_image", "drama_studio", "story_video"}.issubset(pkg_ids))
        self.assertIn("/mcp/packages/ai_image", {p["mcpPath"] for p in pkgs["packages"]})

        base_res = (await self.rpc(self.adm_client, "/mcp", "resources/list"))["resources"]
        self.assertEqual([r["uri"] for r in base_res], ["zane://packages"])
        pkg_res = await self.rpc(self.adm_client, "/mcp", "resources/read", uri="zane://packages")
        self.assertIn("ai_image", pkg_res["contents"][0]["text"])

        up = await self.call_tool(
            self.adm_client,
            "/mcp",
            "upload_media",
            {"fileName": "base.png", "contentBase64": base64.b64encode(b"base-img").decode("ascii"), "kind": "image"},
        )
        self.assertTrue(up["assetId"])
        my_assets = await self.call_tool(self.adm_client, "/mcp", "list_my_assets", {"limit": 10})
        self.assertTrue(any(item["assetId"] == up["assetId"] for item in my_assets["items"]))

        # Public entry does NOT expose MCP at all -> 404 PUBLIC_ENDPOINT_UNAVAILABLE
        self.active_principal = self.user_ai
        for pub_path in ("/mcp", "/mcp/packages/ai_image"):
            r_pub = await self.pub_client.post(
                pub_path, json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}
            )
            self.assertEqual(r_pub.status_code, 404, r_pub.text)
            self.assertEqual(r_pub.json()["code"], "PUBLIC_ENDPOINT_UNAVAILABLE")
        self.active_principal = self.admin

        # Private listener /mcp ALSO serves Base MCP with zero admin tools (admin MCP removed)
        adm_root_init = await self.rpc(self.adm_client, "/mcp", "initialize")
        self.assertEqual(adm_root_init["serverInfo"]["name"], "zane-base-mcp")
        adm_root_tools = {t["name"]: t for t in (await self.rpc(self.adm_client, "/mcp", "tools/list"))["tools"]}
        self.assertIn("list_packages", adm_root_tools)
        for forbidden in ("list_code_packages", "get_workbench", "list_users", "list_assets", "list_legacy_archive"):
            self.assertNotIn(forbidden, adm_root_tools)

        # Admin on private admin listener CAN debug /mcp/packages/ai_image and still sees zero admin tools there
        adm_tools = {t["name"]: t for t in (await self.rpc(self.adm_client, "/mcp/packages/ai_image", "tools/list"))["tools"]}
        self.assertIn("generate_image", adm_tools)
        self.assertNotIn("list_code_packages", adm_tools)

        # Unknown package -> 404
        r404 = await self.adm_client.post(
            "/mcp/packages/nonexistent_pkg", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}
        )
        self.assertEqual(r404.status_code, 404)

        # GET / DELETE -> 405
        for method in ("GET", "DELETE"):
            r405 = await self.adm_client.request(method, "/mcp/packages/ai_image")
            self.assertEqual(r405.status_code, 405)
            self.assertEqual(r405.headers.get("allow"), "POST")

    def test_extract_self_output_media_collects_produce_segment_asset_video_links(self) -> None:
        from backend.domains.packages.projections import _extract_self_output_media

        snapshot = {
            "result": {
                "outputs": {
                    "action": "run_segment",
                    "result": ["/api/v1/assets/mixed123/versions/1/media"],
                    "previewFrames": [
                        {"previewUrl": "/api/v1/assets/thumb1/versions/1/media", "position": "start"},
                    ],
                    "contactSheet": {"previewUrl": "/api/v1/assets/sheet1/versions/1/media"},
                    "receipt": {
                        "audioReceipt": {
                            "mixedRef": {"previewUrl": "/api/v1/assets/mixed123/versions/1/media"},
                            "rawRef": {"previewUrl": "/api/v1/assets/raw456/versions/1/media"},
                        }
                    },
                }
            }
        }
        media = _extract_self_output_media(snapshot)
        urls = [(item.url, item.kind) for item in media]
        self.assertEqual(
            urls,
            [
                ("/api/v1/assets/mixed123/versions/1/media", "video"),
                ("/api/v1/assets/raw456/versions/1/media", "video"),
            ],
        )

    def test_integer_field_projects_to_json_schema_integer(self) -> None:
        from backend.contracts.package_mcp_tools import _field_to_json_schema

        schema = _field_to_json_schema({
            "type": "integer",
            "minimum": 12,
            "maximum": 30,
            "defaultValue": 24,
            "label": "帧率",
        })
        self.assertEqual(schema["type"], "integer")
        self.assertEqual(schema["minimum"], 12)
        self.assertEqual(schema["maximum"], 30)
        self.assertEqual(schema["default"], 24)


if __name__ == "__main__":
    unittest.main()
