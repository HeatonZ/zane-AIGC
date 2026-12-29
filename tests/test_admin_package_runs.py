from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from backend.core.errors import ApiError
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.service import CodePackageService
from backend.domains.runs.models import SubmitRunRequest
from backend.domains.runs.service import RunService
from backend.engine.queue import MemoryRunStore


class AdminPackageRunsTest(unittest.TestCase):
    def test_drama_studio_manifest_exposes_admin_runs_registration(self) -> None:
        repo = MemoryPackageRepo()
        pkg_root = Path(__file__).resolve().parents[1] / "scene-packages"
        svc = CodePackageService(repo, packages_root=pkg_root)
        listed = asyncio.run(svc.list_admin_packages())
        drama = next((p for p in listed.packages if p.packageId == "drama_studio"), None)
        self.assertIsNotNone(drama)
        assert drama is not None
        self.assertTrue(drama.adminRuns.get("enabled"))
        self.assertEqual(drama.adminRuns.get("label"), "短剧工坊")
        self.assertEqual(drama.adminRuns.get("uiEntry"), "admin-ui/index.html")

        story = next((p for p in listed.packages if p.packageId == "story_video"), None)
        self.assertIsNotNone(story)
        assert story is not None
        self.assertTrue(story.adminRuns.get("enabled"))
        self.assertEqual(story.adminRuns.get("label"), "故事分镜工坊")
        self.assertEqual(story.adminRuns.get("uiEntry"), "admin-ui/index.html")

    def test_admin_runs_projects_via_package_hook_and_links_child_runs(self) -> None:
        async def _run() -> None:
            pkg_repo = MemoryPackageRepo()
            run_store = MemoryRunStore()
            run_svc = RunService(run_store)

            async def _read_children(package_run_id: str) -> list[dict]:
                listed = await run_svc.list_runs(package_run_id=package_run_id, limit=50)
                return [item.model_dump(mode="json") for item in listed.items]

            pkg_root = Path(__file__).resolve().parents[1] / "scene-packages"
            pkg_svc = CodePackageService(
                pkg_repo,
                packages_root=pkg_root,
                child_runs_reader=_read_children,
            )

            pr_id = "pkg-run-admin-test-1"
            await pkg_repo.create_package_run(
                package_run_id=pr_id,
                package_id="drama_studio",
                owner_user_id="admin",
                billable=False,
                max_reserved_credits=0,
                snapshot={
                    "inputs": {
                        "action": "run_segment",
                        "series": "青云志",
                        "episode_no": "2",
                        "segment": "s03",
                        "brief": "雨夜屋檐对峙",
                    },
                    "logs": [{"level": "info", "message": "segment started", "fields": {"segment": "s03"}}],
                },
            )
            await pkg_repo.finalize_package_run(
                pr_id,
                status="completed",
                billable=False,
                actual_charged_credits=0,
                snapshot={
                    "inputs": {
                        "action": "run_segment",
                        "series": "青云志",
                        "episode_no": "2",
                        "segment": "s03",
                        "brief": "雨夜屋檐对峙",
                    },
                    "result": {
                        "episodeId": "ep-2",
                        "takeId": "take-3",
                        "receipt": {"mode": "video_i2v", "targetSeconds": 10, "visualVerified": False},
                    },
                    "logs": [{"level": "info", "message": "segment started", "fields": {"segment": "s03"}}],
                },
            )

            # Submit one linked child run and one unrelated run
            child_id = str(uuid4())
            other_id = str(uuid4())
            await run_svc.submit_run(
                SubmitRunRequest(
                    runId=child_id,
                    sceneId="story_storyboard",
                    runTitle="分镜子任务",
                    workflow={"name": "分镜流程", "steps": [], "inputs": []},
                    inputValues={},
                ),
                owner_user_id="admin",
                enforce_user_cap=False,
                package_run_id=pr_id,
            )
            await run_svc.submit_run(
                SubmitRunRequest(
                    runId=other_id,
                    sceneId="story_storyboard",
                    runTitle="无关任务",
                    workflow={"name": "分镜流程", "steps": [], "inputs": []},
                    inputValues={},
                ),
                owner_user_id="admin",
                enforce_user_cap=False,
                package_run_id="other-pkg-run",
            )
            filtered = await run_svc.list_runs(package_run_id=pr_id, limit=20)
            self.assertEqual([r.runId for r in filtered.items], [child_id])

            # Verify list_admin_runs invokes drama_studio projection
            listed = await pkg_svc.list_admin_runs("drama_studio", limit=20)
            self.assertTrue(listed.projectedByPackage)
            self.assertEqual(len(listed.items), 1)
            self.assertEqual(listed.items[0].view.title, "青云志 · 第2集 · s03 · 分段出片")

            # Verify get_admin_run attaches childRuns and renders sections
            detail = await pkg_svc.get_admin_run("drama_studio", pr_id)
            self.assertTrue(detail.projectedByPackage)
            self.assertEqual([c.runId for c in detail.childRuns], [child_id])
            self.assertIn("1 个子场景运行", detail.view.subtitle)
            self.assertTrue(any(s.title == "本段拍摄简报" for s in detail.view.sections))
            self.assertEqual(len(detail.logs), 1)

        asyncio.run(_run())

    def test_admin_runs_falls_back_when_package_omits_projection_hook(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                pkg_dir = Path(tmp) / "plain_pkg"
                pkg_dir.mkdir(parents=True)
                (pkg_dir / "package.json").write_text(
                    json.dumps(
                        {
                            "zaneScenePackage": {
                                "title": "普通包",
                                "version": "1.0.0",
                                "adminRuns": {"enabled": True, "label": "普通包任务"},
                            }
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                (pkg_dir / "index.mjs").write_text(
                    "export default function() { return { async run() { return { ok: true }; } }; }\n",
                    encoding="utf-8",
                )
                repo = MemoryPackageRepo()
                svc = CodePackageService(repo, packages_root=Path(tmp))
                await repo.create_package_run(
                    package_run_id="plain-run-1",
                    package_id="plain_pkg",
                    owner_user_id="admin",
                    billable=False,
                    max_reserved_credits=0,
                    snapshot={"inputs": {"prompt": "hello"}},
                )
                listed = await svc.list_admin_runs("plain_pkg", limit=10)
                self.assertFalse(listed.projectedByPackage)
                self.assertEqual(len(listed.items), 1)
                self.assertEqual(listed.items[0].packageRunId, "plain-run-1")
                self.assertTrue(any(f.label == "prompt" and f.value == "hello" for f in listed.items[0].view.summaryFields))

        asyncio.run(_run())

    def test_read_admin_ui_asset_serves_contained_files_and_blocks_traversal(self) -> None:
        async def _run() -> None:
            repo = MemoryPackageRepo()
            pkg_root = Path(__file__).resolve().parents[1] / "scene-packages"
            svc = CodePackageService(repo, packages_root=pkg_root)

            html_res = await svc.read_admin_ui_asset("drama_studio", "index.html")
            self.assertEqual(html_res.media_type, "text/html; charset=utf-8")
            self.assertEqual(html_res.headers.get("X-Frame-Options"), "SAMEORIGIN")
            self.assertEqual(html_res.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertIn(b"app.mjs", html_res.raw_body or b"")

            js_res = await svc.read_admin_ui_asset("drama_studio", "app.mjs")
            self.assertEqual(js_res.media_type, "application/javascript; charset=utf-8")
            self.assertIn(b"zane:open-workflow-run", js_res.raw_body or b"")

            head_res = await svc.read_admin_ui_asset("drama_studio", "index.html", method="HEAD")
            self.assertEqual(head_res.raw_body, b"")

            with self.assertRaises(ApiError) as ctx:
                await svc.read_admin_ui_asset("drama_studio", "../index.mjs")
            self.assertEqual(ctx.exception.status_code, 403)

            with self.assertRaises(ApiError) as ctx2:
                await svc.read_admin_ui_asset("drama_studio", "missing.js")
            self.assertEqual(ctx2.exception.status_code, 404)

            with tempfile.TemporaryDirectory() as tmp:
                pkg_dir = Path(tmp) / "no_ui_pkg"
                pkg_dir.mkdir(parents=True)
                (pkg_dir / "package.json").write_text(
                    json.dumps(
                        {
                            "zaneScenePackage": {
                                "title": "无 UI 包",
                                "version": "1.0.0",
                                "adminRuns": {"enabled": True, "label": "无 UI 包"},
                            }
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                (pkg_dir / "index.mjs").write_text("export default () => ({ async run() { return {}; } });\n", encoding="utf-8")
                svc2 = CodePackageService(MemoryPackageRepo(), packages_root=Path(tmp))
                with self.assertRaises(ApiError) as ctx3:
                    await svc2.read_admin_ui_asset("no_ui_pkg", "index.html")
                self.assertEqual(ctx3.exception.status_code, 404)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
