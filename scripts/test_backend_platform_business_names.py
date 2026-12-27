"""Tests for contract-declared export handlers and action labels (no platform story_video names)."""
from __future__ import annotations

import ast
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.packages.models import StartPackageRunRequest
from backend.domains.packages.repo import MemoryPackageRepo, StoredPackageRun
from backend.domains.packages.service import CodePackageService, LoadedPackageManifest, PackageExecution

FORBIDDEN_TOKENS = ("story-video", "story_video", "story.mp4", "story_video_compose", "create_story_video")


def _business_identifier_hits(path: Path) -> list[tuple[str, object]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    hits: list[tuple[str, object]] = []

    def has_token(value: str) -> bool:
        return any(tok in value for tok in FORBIDDEN_TOKENS)

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and has_token(node.value):
            hits.append(("const", node.lineno, node.value))
        elif isinstance(node, ast.Name) and has_token(node.id):
            hits.append(("name", node.lineno, node.id))
        elif isinstance(node, ast.Attribute) and has_token(node.attr):
            hits.append(("attr", node.lineno, node.attr))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and has_token(node.name):
            hits.append(("func", node.lineno, node.name))
        elif isinstance(node, ast.ImportFrom) and node.module and has_token(node.module):
            hits.append(("importfrom", node.lineno, node.module))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if has_token(alias.name):
                    hits.append(("import", node.lineno, alias.name))
    return hits


class PlatformBusinessNameAstTests(unittest.TestCase):
    def test_runtime_and_service_have_no_story_video_identifiers(self) -> None:
        root = Path(__file__).resolve().parent.parent / "backend" / "domains" / "packages"
        for fname in ("runtime.py", "service.py"):
            with self.subTest(file=fname):
                self.assertEqual(_business_identifier_hits(root / fname), [])


def _make_manifest(package_id: str) -> LoadedPackageManifest:
    return LoadedPackageManifest(
        package_id=package_id,
        title=f"Title {package_id}",
        version="1.0.0",
        summary="",
        description="",
        entry_path=Path("index.mjs"),
        executors=[{"key": "main", "sceneId": "sc1", "versionId": "1"}],
        inputs=[],
        pricing={},
        presentation={},
        admin_runs={},
        mcp={},
        has_task_hooks=False,
        loaded_at="2026-01-01T00:00:00Z",
    )


def _stored_run(run_id: str, package_id: str, *, owner: str = "u1", snapshot: dict | None = None) -> StoredPackageRun:
    return StoredPackageRun(
        package_run_id=run_id,
        package_id=package_id,
        owner_user_id=owner,
        status="running",
        max_reserved_credits=0,
        settled_credits=0,
        revision=1,
        snapshot={} if snapshot is None else snapshot,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )


class _FakeRepo(MemoryPackageRepo):
    def __init__(self) -> None:
        super().__init__()
        self.runs = self._runs


class _FakeWorker:
    async def invoke(self, method, payload, *, timeout_seconds, callbacks=None):
        if method == "present_admin_runs":
            return {"result": {"supported": False}}
        return {"result": {"outputs": {}}}


class ExtensionFieldContractTests(unittest.TestCase):
    def test_new_fields_default_to_independent_empty_mappings(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract

        c1 = ExtensionContract(package_ids=("p1",))
        c2 = ExtensionContract(package_ids=("p2",))
        self.assertEqual(dict(c1.export_handlers), {})
        self.assertEqual(dict(c1.action_labels), {})
        c1.export_handlers["k"] = lambda runtime, plan, execution: None  # type: ignore[assignment]
        c1.action_labels["a"] = "A"
        self.assertEqual(dict(c2.export_handlers), {})
        self.assertEqual(dict(c2.action_labels), {})

    def test_registry_aggregates_action_labels(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        reg = ExtensionRegistry((
            ExtensionContract(package_ids=("a",), action_labels={"act_one": "标签一"}),
            ExtensionContract(package_ids=("b",)),
        ))
        self.assertEqual(reg.action_labels(), {"act_one": "标签一"})
        self.assertEqual(ExtensionRegistry(()).action_labels(), {})


class StoryVideoExportContractBehaviorTests(unittest.IsolatedAsyncioTestCase):
    def _runtime(self, extensions=None, tmp: Path | None = None):
        from backend.domains.packages.runtime import PackageRuntime

        if tmp is None:
            t = tempfile.TemporaryDirectory()
            self.addCleanup(t.cleanup)
            tmp = Path(t.name)
        repo = _FakeRepo()
        rt = PackageRuntime(None, None, None, repo, data_dir=tmp, extensions=extensions)
        return rt, repo, tmp

    def _seed_story_parent(self, repo: _FakeRepo, *, owner: str = "u1", run_id: str = "prun1") -> None:
        repo.runs[run_id] = _stored_run(run_id, "story_video", owner=owner)

    def _install_fake_media(self, rt) -> None:
        async def fake_ffmpeg_path() -> str:
            return "ffmpeg"

        async def fake_materialize(source, kind, execution, work_dir, stem):
            suffix = ".png" if kind == "image" else ".wav"
            dest = Path(work_dir) / f"{stem}{suffix}"
            dest.write_bytes(b"media")
            return dest

        async def fake_duration(path) -> float:
            return 3.0

        rt._ffmpeg_path = fake_ffmpeg_path
        rt._materialize_story_media = fake_materialize
        rt._probe_audio_duration = fake_duration

    def _patch_story_process(self, calls: list, *, rc: int = 0, ftyp: bool = True, require_ass: bool = True):
        from unittest import mock

        import backend.domains.packages.story_video_export as sv_export

        async def fake_run_process(args, *, cwd, timeout_seconds, cancel_event=None, env=None, stdin_bytes=None):
            calls.append(list(args))
            ass_path = Path(cwd) / "subtitles.ass"
            filter_script = None
            for index, arg in enumerate(args):
                if arg == "-filter_complex_script" and index + 1 < len(args):
                    filter_script = Path(args[index + 1])
                    break
            if filter_script is None or not filter_script.is_file():
                return 4, b"", b"missing filter_complex_script"
            filter_text = filter_script.read_text(encoding="utf-8")
            if require_ass:
                if not ass_path.is_file():
                    return 3, b"", b"missing subtitles.ass"
                if "ass=" not in filter_text:
                    return 4, b"", b"filter script missing ass="
            else:
                # These two assertions must happen before write_export removes cwd.
                if ass_path.exists():
                    return 4, b"", b"unexpected subtitles.ass"
                if "ass=" in filter_text:
                    return 4, b"", b"unexpected ass= filter"
            if rc != 0:
                return rc, b"", b"ffmpeg boom"
            Path(args[-1]).write_bytes(b"\x00\x00\x00\x18ftypmp42data" if ftyp else b"not-an-mp4")
            return 0, b"", b""

        return mock.patch.object(sv_export, "run_process", fake_run_process)

    async def test_contract_export_handler_dispatched_only_for_declared_kinds(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        calls: list[tuple[object, dict, object]] = []

        async def custom_handler(runtime, plan, execution):
            calls.append((runtime, plan, execution))
            return {"via": "custom-kind", "value": plan.get("value")}

        async def undeclared_handler(runtime, plan, execution):
            return {"via": "should-not-run"}

        reg = ExtensionRegistry((
            ExtensionContract(
                package_ids=("custom_pkg",),
                export_kinds=("custom-kind", "story-timeline"),
                export_handlers={"custom-kind": custom_handler, "unlisted-kind": undeclared_handler},
            ),
        ))
        rt, _, _ = self._runtime(extensions=reg)
        ex = PackageExecution("custom_pkg", "prun_custom", None, "u1")

        out = await rt.write_export({"kind": "custom-kind", "value": 42}, ex)
        self.assertEqual(out, {"via": "custom-kind", "value": 42})
        self.assertEqual(len(calls), 1)
        self.assertIs(calls[0][0], rt)
        self.assertEqual(calls[0][1], {"kind": "custom-kind", "value": 42})
        self.assertIs(calls[0][2], ex)

        # Declared in export_handlers but NOT in export_kinds must still be rejected.
        with self.assertRaises(ApiError) as ctx:
            await rt.write_export({"kind": "unlisted-kind"}, ex)
        self.assertEqual(ctx.exception.code, "INVALID_EXPORT_PLAN")

        # In export_kinds but neither a platform handler nor an export_handlers entry nor story-timeline -> 400.
        reg_missing = ExtensionRegistry((
            ExtensionContract(package_ids=("missing_pkg",), export_kinds=("orphan-kind",)),
        ))
        rt2, _, _ = self._runtime(extensions=reg_missing)
        with self.assertRaises(ApiError) as ctx:
            await rt2.write_export({"kind": "orphan-kind"}, PackageExecution("missing_pkg", "prun2", None, "u1"))
        self.assertEqual(ctx.exception.code, "INVALID_EXPORT_PLAN")

    async def test_default_story_video_contract_routes_to_business_handler(self) -> None:
        rt, repo, _ = self._runtime()
        self._seed_story_parent(repo)
        self._install_fake_media(rt)
        calls: list = []
        ex = PackageExecution("story_video", "prun1", None, "u1")
        plan = {
            "kind": "story-video",
            "images": ["img-a", "img-b"],
            "narrationAudios": ["voice-a"],
            "ratio": "16:9",
            "fps": 24,
            "bgmAudio": "bgm-a",
            "cues": ["你好"],
        }
        with self._patch_story_process(calls):
            out = await rt.write_export(plan, ex)

        self.assertEqual(len(calls), 1)
        self.assertEqual(out["width"], 1920)
        self.assertEqual(out["height"], 1080)
        self.assertEqual(out["duration"], 3.0)
        self.assertEqual(out["imageCount"], 2)
        self.assertEqual(out["narrationCount"], 1)
        self.assertEqual(out["subtitleCount"], 1)
        self.assertTrue(out["hasBgm"])
        self.assertEqual(out["cues"], [{"start": 0.0, "end": 3.0, "text": "你好"}])
        self.assertEqual(out["url"], "/api/v1/self/packages/story_video/runs/prun1/export")

        pr = Principal(user_id="u1", username="u", role="user", enabled=True)
        completed = _stored_run("prun1", "story_video", owner="u1")
        object.__setattr__(completed, "status", "completed")
        repo.runs["prun1"] = completed
        served = await rt.read_export("story_video", "prun1", pr)
        self.assertEqual(served.media_type, "video/mp4")
        self.assertIn(b"ftyp", served.raw_body[:16])

    async def test_story_video_export_can_skip_burning_subtitles(self) -> None:
        rt, repo, _ = self._runtime()
        self._seed_story_parent(repo)
        self._install_fake_media(rt)
        calls: list = []
        ex = PackageExecution("story_video", "prun1", None, "u1")
        plan = {
            "kind": "story-video",
            "images": ["img-a"],
            "narrationAudios": ["voice-a"],
            "cues": ["你好"],
            "subtitleBurn": False,
        }
        with self._patch_story_process(calls, require_ass=False):
            out = await rt.write_export(plan, ex)

        self.assertEqual(len(calls), 1)
        self.assertEqual(out["subtitleCount"], 1)
        self.assertFalse(out["burnSubtitles"])
        self.assertEqual(out["cues"], [{"start": 0.0, "end": 3.0, "text": "你好"}])
        self.assertFalse(any("ass=" in str(arg) for arg in calls[0]))

    async def test_story_video_export_error_codes_and_gates(self) -> None:
        rt, repo, _ = self._runtime()
        self._seed_story_parent(repo)
        self._install_fake_media(rt)
        ex = PackageExecution("story_video", "prun1", None, "u1")
        base = {"images": ["i1"], "narrationAudios": ["n1"]}

        for bad in (
            {"kind": "story-video", **base, "images": []},
            {"kind": "story-video", **base, "narrationAudios": []},
            {"kind": "story-video", **base, "fps": 5},
            {"kind": "story-video", **base, "fps": 90},
        ):
            with self.assertRaises(ApiError) as ctx:
                await rt.write_export(bad, ex)
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertEqual(ctx.exception.code, "INVALID_EXPORT_PLAN")

        repo.runs["prun_other_owner"] = _stored_run("prun_other_owner", "story_video", owner="other")
        with self.assertRaises(ApiError) as ctx:
            await rt.write_export(
                {"kind": "story-video", **base},
                PackageExecution("story_video", "prun_other_owner", None, "u1"),
            )
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(ctx.exception.code, "OBJECT_NOT_FOUND")

        calls: list = []
        with self._patch_story_process(calls, rc=1):
            with self.assertRaises(ApiError) as ctx:
                await rt.write_export({"kind": "story-video", **base}, ex)
        self.assertEqual(ctx.exception.status_code, 502)
        self.assertEqual(ctx.exception.code, "PACKAGE_COMPOSITION_FAILED")
        self.assertEqual(len(calls), 1)

        calls2: list = []
        with self._patch_story_process(calls2, ftyp=False):
            with self.assertRaises(ApiError) as ctx:
                await rt.write_export({"kind": "story-video", **base}, ex)
        self.assertEqual(ctx.exception.status_code, 502)
        self.assertEqual(ctx.exception.code, "PACKAGE_COMPOSITION_FAILED")

        calls3: list = []
        with self._patch_story_process(calls3):
            with self.assertRaises(ApiError) as ctx:
                await rt.write_export(
                    {"kind": "story-video", **base},
                    PackageExecution("drama_studio", "prun1", None, "u1"),
                )
        self.assertEqual(ctx.exception.code, "INVALID_EXPORT_PLAN")
        self.assertEqual(calls3, [])

    async def test_story_timeline_zip_fallback_and_read_fallback(self) -> None:
        rt, repo, _ = self._runtime()
        self._seed_story_parent(repo)
        ex = PackageExecution("story_video", "prun1", None, "u1")

        async def fake_export_source(source, kind, execution):
            return f"data-{source}".encode(), ".png" if kind == "image" else ".mp3"

        rt._export_source = fake_export_source
        out = await rt.write_export(
            {"kind": "story-timeline", "images": ["a", "b"], "srt": "1\n00:00:00,000 --> 00:00:01,000\nhi", "fcpxml": "<fcpxml/>", "audio": "n"},
            ex,
        )
        self.assertIn("/api/v1/self/packages/story_video/runs/prun1/export", out["bundle"]["path"])
        zip_path = rt._export_path("prun1")
        with ZipFile(zip_path) as zf:
            self.assertEqual(zf.read("subtitles.srt"), b"1\n00:00:00,000 --> 00:00:01,000\nhi")
            self.assertEqual(zf.read("image-1.png"), b"data-a")
            self.assertTrue(any(name.startswith("narration") for name in zf.namelist()))

        pr = Principal(user_id="u1", username="u", role="user", enabled=True)
        repo.runs["prun1"] = StoredPackageRun(
            package_run_id="prun1", package_id="story_video", owner_user_id="u1", status="completed",
            max_reserved_credits=0, settled_credits=0, revision=1, snapshot={}, created_at="t", updated_at="t",
        )
        served = await rt.read_export("story_video", "prun1", pr)
        self.assertEqual(served.media_type, "application/zip")

        # Custom contract declaring story-timeline without export_handlers also uses zip fallback.
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        reg = ExtensionRegistry((
            ExtensionContract(package_ids=("custom_tl",), export_kinds=("story-timeline",)),
        ))
        rt2, repo2, _ = self._runtime(extensions=reg)
        repo2.runs["prun2"] = _stored_run("prun2", "custom_tl")
        rt2._export_source = fake_export_source
        ex2 = PackageExecution("custom_tl", "prun2", None, "u1")
        out2 = await rt2.write_export(
            {"kind": "story-timeline", "images": ["x"], "srt": "s", "fcpxml": "f"}, ex2
        )
        self.assertEqual(out2["entries"][:2], ["subtitles.srt", "timeline.fcpxml"])


class ActionLabelBehaviorTests(unittest.IsolatedAsyncioTestCase):
    def _service(self, extensions=None):
        repo = _FakeRepo()
        svc = CodePackageService(repo, js_worker=_FakeWorker(), extensions=extensions)
        return svc, repo

    async def test_create_story_video_title_via_service_methods(self) -> None:
        svc, repo = self._service()
        svc._manifests["story_video"] = _make_manifest("story_video")
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))

        res = await svc.start_run(
            "story_video",
            StartPackageRunRequest(
                packageRunId="prun_sv_title",
                inputs={"action": "create_story_video"},
                asyncMode=False,
            ),
            principal=principal,
            enforce_package_acl=False,
        )
        self.assertEqual(res.packageRun["title"], "Title story_video · 一键直出")
        self.assertEqual(repo.runs["prun_sv_title"].snapshot.get("title"), "Title story_video · 一键直出")

        got = await svc.get_run("story_video", "prun_sv_title", principal=principal, owner_scope=None)
        self.assertEqual(got.packageRun["title"], "Title story_video · 一键直出")

        # Legacy snapshot where title equals package_id must still derive the label via get_run.
        repo.runs["prun_sv_legacy"] = _stored_run(
            "prun_sv_legacy",
            "story_video",
            snapshot={"title": "story_video", "inputs": {"action": "create_story_video"}},
        )
        legacy = await svc.get_run("story_video", "prun_sv_legacy", principal=principal, owner_scope=None)
        self.assertEqual(legacy.packageRun["title"], "story_video · 一键直出")

        # list_runs path uses _to_run_response too.
        listed = await svc.list_runs("story_video", principal=principal, owner_scope="u1")
        titles = {item.packageRunId: item.packageRun["title"] for item in listed.items}
        self.assertEqual(titles.get("prun_sv_legacy"), "story_video · 一键直出")

        # Admin projection fallback path uses _default_admin_run_view / _derive_package_run_title.
        _, views = await svc._project_admin_runs(
            svc._manifests["story_video"], [repo.runs["prun_sv_legacy"]]
        )
        self.assertEqual(views[0].title, "Title story_video · 一键直出")

        # cancel_run fast path for non-running rows uses _to_run_response with action_labels.
        done_row = _stored_run(
            "prun_sv_done",
            "story_video",
            snapshot={"title": "story_video", "inputs": {"action": "create_story_video"}},
        )
        object.__setattr__(done_row, "status", "completed")
        repo.runs["prun_sv_done"] = done_row
        cancelled = await svc.cancel_run("story_video", "prun_sv_done", principal=principal, owner_scope="u1")
        self.assertEqual(cancelled.packageRun["title"], "Title story_video · 一键直出")

    async def test_other_action_labels_and_custom_contract_labels(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        reg = ExtensionRegistry((
            ExtensionContract(
                package_ids=("custom_label_pkg",),
                action_labels={"bespoke_action": "专属动作", "create_series": "自定义建剧"},
            ),
        ))
        svc, _ = self._service(extensions=reg)
        svc._manifests["custom_label_pkg"] = _make_manifest("custom_label_pkg")
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))

        async def start_title(pkg_id: str, run_id: str, action: str) -> str:
            res = await svc.start_run(
                pkg_id,
                StartPackageRunRequest(packageRunId=run_id, inputs={"action": action}, asyncMode=False),
                principal=principal,
                enforce_package_acl=False,
            )
            return res.packageRun["title"]

        self.assertEqual(await start_title("custom_label_pkg", "prun_l1", "bespoke_action"), "Title custom_label_pkg · 专属动作")
        self.assertEqual(await start_title("custom_label_pkg", "prun_l2", "create_series"), "Title custom_label_pkg · 自定义建剧")
        self.assertEqual(await start_title("custom_label_pkg", "prun_l3", "assemble_story"), "Title custom_label_pkg · 成片合成")
        self.assertEqual(await start_title("custom_label_pkg", "prun_l4", "run_segment"), "Title custom_label_pkg · 分段出片")
        self.assertEqual(await start_title("custom_label_pkg", "prun_l5", "unmapped_action_xyz"), "Title custom_label_pkg · unmapped_action_xyz")


if __name__ == "__main__":
    unittest.main()
