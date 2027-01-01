"""Tests for contract-declared export handlers and action labels (no platform story_video names)."""
from __future__ import annotations

import ast
import asyncio
from copy import deepcopy
from dataclasses import replace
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

# Independent golden fixture from service.py at 041478f (not the moved contributions).
LEGACY_ACTION_LABELS = {
    "create_series": "建剧",
    "update_series": "更新全局设定",
    "delete_series": "删除系列",
    "ideate_topics": "爆款选题",
    "write_story": "内置编剧",
    "create_story": "故事创作",
    "update_story": "更新故事",
    "delete_story": "删除故事",
    "adapt_source": "长文改编",
    "adapt_long_text": "长文改编",
    "create_episode": "建集",
    "design_plan": "短视频策划",
    "design_short_video": "短视频策划",
    "generate_assets": "视觉定妆",
    "manage_assets": "资产管理",
    "design_visual_assets": "视觉定妆",
    "generate_storyboard": "分镜设计",
    "produce_frame": "静帧出图",
    "select_frame_take": "静帧选片",
    "generate_cover": "封面出图",
    "select_cover_take": "封面选片",
    "synthesize_voice": "旁白配音",
    "generate_bgm": "配套音乐",
    "assemble_story": "成片合成",
    "run_segment": "分段出片",
    "select_take": "选片",
    "upscale_segment": "超分增强",
    "rebuild_episode": "整集拼片",
    "assemble_episode": "整集拼片",
}
# ugc_commerce (PR #453) adds AI live-action commerce labels and deliberately
# reuses three shared action keys. The registry aggregates last-wins, and
# ugc_commerce.py sorts last on disk, so these values win in reg.action_labels().
UGC_ACTION_LABELS = {
    "upsert_creator": "保存达人档案",
    "generate_creator_anchor": "生成达人锚点",
    "select_creator_anchor": "切换达人锚点",
    "delete_creator": "删除达人",
    "list_creators": "达人库列表",
    "upsert_product": "保存商品档案",
    "delete_product": "删除商品",
    "list_products": "商品库列表",
    "inspect_product": "查看商品矩阵",
    "create_video": "新建带货视频",
    "update_video": "更新带货视频",
    "delete_video": "删除带货视频",
    "inspect_video": "查看视频进度",
    "generate_keyframe": "生成首帧",
    "generate_keyframes": "批量生成首帧",
    "select_keyframe_take": "首帧选版",
    "produce_clip": "单镜出片",
    "render_video": "整条出片",
    "select_take": "视频选版",
    "upscale_clip": "超分增强",
    "upscale_video": "整条超分补帧",
    "synthesize_voice": "生成音色/配音",
    "generate_bgm": "生成配乐",
    "assemble_video": "合成成片",
    "export_editing_plan": "导出剪辑工程",
}
DRAMA_ACTIONS = (
    "create_series", "update_series", "delete_series", "ideate_topics", "create_story",
    "adapt_source", "adapt_long_text", "create_episode", "design_plan", "design_short_video",
    "generate_assets", "manage_assets", "design_visual_assets", "generate_storyboard", "run_segment",
    "select_take", "upscale_segment", "rebuild_episode", "assemble_episode",
)
STORY_ACTIONS = (
    "create_series", "update_series", "delete_series", "ideate_topics", "write_story",
    "create_story", "update_story", "delete_story", "adapt_source", "generate_assets", "manage_assets",
    "produce_frame", "select_frame_take", "generate_cover", "select_cover_take",
    "synthesize_voice", "generate_bgm", "assemble_story",
)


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

    def test_service_has_no_migrated_business_action_labels(self) -> None:
        path = Path(__file__).resolve().parent.parent / "backend" / "domains" / "packages" / "service.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        # Business action keys still used by write/creation fences are explicitly out of A2 scope.
        migrated = set(LEGACY_ACTION_LABELS.values())
        hits: list[tuple[str, int, str]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in migrated:
                hits.append(("const", node.lineno, node.value))
            elif isinstance(node, ast.Name) and node.id in migrated:
                hits.append(("name", node.lineno, node.id))
            elif isinstance(node, ast.Attribute) and node.attr in migrated:
                hits.append(("attr", node.lineno, node.attr))
            elif isinstance(node, ast.FunctionDef) and node.name in migrated:
                hits.append(("func", node.lineno, node.name))
        self.assertEqual(hits, [])


class ActionLabelOwnershipTests(unittest.TestCase):
    def test_business_contracts_own_all_migrated_labels(self) -> None:
        from backend.domains.packages.extensions import get_default_extension_registry

        reg = get_default_extension_registry()
        expected_drama = {action: LEGACY_ACTION_LABELS[action] for action in DRAMA_ACTIONS}
        expected_drama_studio = {**expected_drama, "render_animatic": "静态预演"}
        expected_story = {
            **{action: LEGACY_ACTION_LABELS[action] for action in STORY_ACTIONS},
            "produce_frame": "分镜出图",
            "select_frame_take": "分镜选片",
            "create_story_video": "一键直出",
        }
        self.assertEqual(dict(reg.for_package("drama_studio").action_labels), expected_drama_studio)
        self.assertEqual(dict(reg.for_package("drama_episode").action_labels), expected_drama)
        self.assertEqual(dict(reg.for_package("story_video").action_labels), expected_story)
        self.assertEqual(dict(reg.for_package("ugc_commerce").action_labels), UGC_ACTION_LABELS)
        self.assertEqual(
            reg.action_labels(),
            {
                **LEGACY_ACTION_LABELS,
                "render_animatic": "静态预演",
                "produce_frame": "分镜出图",
                "select_frame_take": "分镜选片",
                "create_story_video": "一键直出",
                **UGC_ACTION_LABELS,
            },
        )

    def test_shared_actions_keep_one_old_value_across_contracts(self) -> None:
        from backend.domains.packages.extensions import get_default_extension_registry

        reg = get_default_extension_registry()
        drama = reg.for_package("drama_studio").action_labels
        story = reg.for_package("story_video").action_labels
        shared = set(drama) & set(story)
        self.assertEqual(shared, {
            "create_series", "update_series", "delete_series", "ideate_topics",
            "create_story", "adapt_source", "generate_assets", "manage_assets",
        })
        for action in shared:
            self.assertEqual(drama[action], story[action], action)

    def test_registry_overlay_keeps_later_contract_wins(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        reg = ExtensionRegistry((
            ExtensionContract(package_ids=("first",), action_labels={"shared": "先", "first_only": "一"}),
            ExtensionContract(package_ids=("second",), action_labels={"shared": "后", "second_only": "二"}),
        ))
        self.assertEqual(reg.action_labels(), {"shared": "后", "first_only": "一", "second_only": "二"})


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


def _legacy_series_title(inputs: dict, action_label: str) -> str | None:
    """The exact short-drama series stitching the platform used to own."""
    series = str(inputs.get("series") or "").strip()
    if not series:
        return None
    episode_no = str(inputs.get("episode_no") or "").strip()
    segment = str(inputs.get("segment") or "").strip()
    head = f"{series} 第{episode_no}集" if episode_no else series
    tail_parts = [part for part in (segment, action_label) if part]
    return f"{head} · {' '.join(tail_parts)}" if tail_parts else head


def _legacy_derive_package_run_title(
    snapshot: dict | None, *, package_id: str, fallback: str = "", action_labels: dict | None = None
) -> str:
    """Independent copy of the pre-projection platform title algorithm (golden evidence)."""
    snap = snapshot if isinstance(snapshot, dict) else {}
    explicit = str(snap.get("title") or "").strip()
    if explicit and explicit != package_id:
        return explicit[:200]
    inputs = snap.get("inputs") if isinstance(snap.get("inputs"), dict) else {}
    action = str(inputs.get("action") or "").strip()
    labels = LEGACY_ACTION_LABELS if action_labels is None else action_labels
    action_label = labels.get(action, action)
    series_title = _legacy_series_title(inputs, action_label)
    if series_title is not None:
        return series_title[:200]
    if action_label and fallback:
        return f"{fallback} · {action_label}"[:200]
    return (fallback or explicit or package_id)[:200]


DRAMA_TITLE_MATRIX: tuple[dict | str | None, ...] = (
    {"title": "中文标题"},
    {"title": " 间隔标题 "},
    {"title": "drama_studio", "inputs": {"series": "旧剧", "episode_no": "1", "segment": "s01", "action": "run_segment"}},
    {"title": "标" * 201},
    {"inputs": {"series": "旧剧", "episode_no": "1", "segment": "s01", "action": "run_segment"}},
    {"inputs": {"series": "旧剧", "episode_no": "1", "action": "design_short_video"}},
    {"inputs": {"series": "旧剧", "episode_no": "1", "segment": "s01"}},
    {"inputs": {"series": "旧剧", "episode_no": "1"}},
    {"inputs": {"series": "旧剧"}},
    {"inputs": {"series": " 旧剧 ", "episode_no": " 3 ", "segment": " s01 ", "action": " run_segment "}},
    {"inputs": {"series": "旧剧", "episode_no": "", "segment": "s01", "action": "run_segment"}},
    {"inputs": {"series": "旧剧", "episode_no": None, "segment": None, "action": "run_segment"}},
    {"inputs": {"series": "旧剧", "episode_no": 2, "segment": 3, "action": "run_segment"}},
    {"inputs": {"series": "旧剧", "episode_no": True, "segment": False, "action": "run_segment"}},
    {"inputs": {"series": 123, "episode_no": 1.5, "action": "run_segment"}},
    {"inputs": {"series": "剧" * 250, "episode_no": "1", "segment": "s01", "action": "run_segment"}},
    {"inputs": {"episode_no": "1", "segment": "s01", "action": "run_segment"}},
    {"inputs": {"series": "   ", "episode_no": "1", "action": "run_segment"}},
    {"inputs": {"action": "run_segment"}},
    {"inputs": {}},
    {"inputs": ["series", "episode_no"]},
    {"inputs": None},
    None,
    "bad",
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
        self.assertIsNone(c1.title_projection)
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


class ActionLabelHelperCompatibilityTests(unittest.TestCase):
    def test_helper_without_labels_keeps_exact_legacy_map(self) -> None:
        from backend.domains.packages.service import _derive_package_run_title

        for action, label in LEGACY_ACTION_LABELS.items():
            with self.subTest(action=action):
                self.assertEqual(
                    _derive_package_run_title(
                        {"inputs": {"action": action}},
                        package_id="drama_studio",
                        fallback="短剧工坊",
                    ),
                    f"短剧工坊 · {label}",
                )
        self.assertEqual(
            _derive_package_run_title(
                {"inputs": {"action": "create_story_video"}}, package_id="story_video", fallback="故事视频"
            ),
            "故事视频 · create_story_video",
        )

    def test_helper_explicit_labels_and_empty_labels_do_not_fall_back(self) -> None:
        from backend.domains.packages.service import _derive_package_run_title

        self.assertEqual(
            _derive_package_run_title(
                {"inputs": {"action": "run_segment"}}, package_id="p", fallback="容器", action_labels={}
            ),
            "容器 · run_segment",
        )
        self.assertEqual(
            _derive_package_run_title(
                {"inputs": {"action": "run_segment"}}, package_id="p", fallback="容器", action_labels={"run_segment": "化身"}
            ),
            "容器 · 化身",
        )

    def test_helper_missing_or_blank_action_uses_raw_action(self) -> None:
        from backend.domains.packages.service import _derive_package_run_title

        for action in ("", " ", "unknown-action"):
            with self.subTest(action=repr(action)):
                snap = {
                    "title": "drama_studio",
                    "inputs": {"action": action, "series": " 旧剧 ", "episode_no": " 3 ", "segment": " s01 "},
                }
                expected = "旧剧 第3集 · s01" if not action.strip() else f"旧剧 第3集 · s01 {action.strip()}"
                self.assertEqual(
                    _derive_package_run_title(snap, package_id="drama_studio", fallback="容器"), expected
                )
        self.assertEqual(
            _derive_package_run_title(None, package_id="p", fallback="容器"), "容器"
        )
        self.assertEqual(
            _derive_package_run_title("bad", package_id="p", fallback=""), "p"
        )

    def test_helper_keeps_explicit_title_and_200_boundary(self) -> None:
        from backend.domains.packages.service import _derive_package_run_title

        exact = "字" * 200
        self.assertEqual(
            _derive_package_run_title({"title": "字" * 199}, package_id="p", fallback="容器"), "字" * 199
        )
        self.assertEqual(
            _derive_package_run_title({"title": exact}, package_id="p", fallback="容器"), exact
        )
        self.assertEqual(
            _derive_package_run_title({"title": exact + "超"}, package_id="p", fallback="容器"), exact,
        )
        self.assertEqual(
            _derive_package_run_title({"title": "drama_studio", "inputs": {"series": "旧剧", "action": "create_series"}},
                                       package_id="drama_studio", fallback="容器"),
            "旧剧 · 建剧",
        )
        two_hundred = "标" * 200
        self.assertEqual(
            _derive_package_run_title(
                {"inputs": {"action": "x"}}, package_id="p", fallback="容",
                action_labels={"x": two_hundred},
            ),
            ("容 · " + two_hundred)[:200],
        )

    def test_helper_explicit_title_wins_and_long_series_is_bounded(self) -> None:
        from backend.domains.packages.service import _derive_package_run_title

        self.assertEqual(
            _derive_package_run_title(
                {"title": " 自定义标题 ", "inputs": {"action": "run_segment"}},
                package_id="p", fallback="容器",
            ),
            "自定义标题",
        )
        self.assertEqual(
            _derive_package_run_title(
                {"inputs": {"series": "剧" * 250, "episode_no": "1", "segment": "s01", "action": "run_segment"}},
                package_id="drama_studio", fallback="容器",
            ),
            ("剧" * 250 + " 第1集 · s01 分段出片")[:200],
        )

    def test_title_fallback_and_labels_unknown_action(self) -> None:
        from backend.domains.packages.service import _derive_package_run_title

        self.assertEqual(
            _derive_package_run_title(
                {"inputs": {"action": "run_segment"}}, package_id="pkg",
                fallback="", action_labels=LEGACY_ACTION_LABELS,
            ),
            "pkg",
        )
        self.assertEqual(
            _derive_package_run_title(
                {"inputs": {"action": "mystery"}}, package_id="pkg",
                fallback="容器", action_labels=LEGACY_ACTION_LABELS,
            ),
            "容器 · mystery",
        )
        self.assertEqual(
            _derive_package_run_title(
                {"inputs": {"action": "run_segment"}}, package_id="pkg",
                fallback="容器", action_labels={"run_segment": ""},
            ),
            "容器",
        )


class TitleProjectionTests(unittest.TestCase):
    """The platform owns explicit-title precedence, the 200 cap and generic fallback only."""

    def test_drama_contracts_expose_projection_matching_legacy_bytes(self) -> None:
        from backend.domains.packages.extensions import get_default_extension_registry

        reg = get_default_extension_registry()
        for package_id in ("drama_studio", "drama_episode"):
            with self.subTest(package_id=package_id):
                contract = reg.for_package(package_id)
                self.assertIsNotNone(contract)
                projection = contract.title_projection
                self.assertIsNotNone(projection)
                for snap in DRAMA_TITLE_MATRIX:
                    inputs = snap.get("inputs") if isinstance(snap, dict) else None
                    inputs = inputs if isinstance(inputs, dict) else {}
                    for action_label in ("分段出片", "unknown action", ""):
                        with self.subTest(snap=snap, action_label=action_label):
                            self.assertEqual(
                                projection(inputs, action_label),
                                _legacy_series_title(inputs, action_label),
                            )

    def test_drama_helper_output_is_byte_identical_to_legacy_algorithm(self) -> None:
        from backend.domains.packages.extensions import get_default_extension_registry
        from backend.domains.packages.service import _derive_package_run_title

        reg = get_default_extension_registry()
        for package_id in ("drama_studio", "drama_episode"):
            for snap in DRAMA_TITLE_MATRIX:
                for labels in (None, {"run_segment": "分段出片", "design_short_video": "短视频策划", "create_series": "建剧"}):
                    with self.subTest(package_id=package_id, snap=snap, labels=labels):
                        self.assertEqual(
                            _derive_package_run_title(
                                snap, package_id=package_id, fallback="短剧工坊",
                                action_labels=labels, extensions=reg,
                            ),
                            _legacy_derive_package_run_title(
                                snap, package_id=package_id, fallback="短剧工坊",
                                action_labels=labels,
                            ),
                        )

    def test_package_without_projection_ignores_series_fields(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionRegistry
        from backend.domains.packages.service import _derive_package_run_title

        self.assertEqual(
            _derive_package_run_title(
                {"title": "third_party", "inputs": {
                    "series": "旧剧", "episode_no": "1", "segment": "s01", "action": "run_segment"}},
                package_id="third_party", fallback="第三方", action_labels=LEGACY_ACTION_LABELS,
                extensions=ExtensionRegistry(()),
            ),
            "第三方 · 分段出片",
        )
        self.assertEqual(
            _derive_package_run_title(
                {"inputs": {"series": "旧剧", "episode_no": "1"}},
                package_id="third_party", fallback="第三方", action_labels={},
                extensions=ExtensionRegistry(()),
            ),
            "第三方",
        )

    def test_projection_error_or_empty_result_uses_generic_fallback(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry
        from backend.domains.packages.service import _derive_package_run_title

        def raise_projection(inputs, action_label):
            raise RuntimeError("projection boom")

        cases = {
            "raise": raise_projection,
            "empty": lambda inputs, action_label: "",
            "blank": lambda inputs, action_label: "   ",
            "none": lambda inputs, action_label: None,
            "non-str": lambda inputs, action_label: 42,
        }
        snap = {"inputs": {"series": "旧剧", "episode_no": "1", "segment": "s01", "action": "run_segment"}}
        for name, projection in cases.items():
            with self.subTest(case=name):
                reg = ExtensionRegistry((ExtensionContract(package_ids=("flaky",), title_projection=projection),))
                self.assertEqual(
                    _derive_package_run_title(
                        snap, package_id="flaky", fallback="容器",
                        action_labels={"run_segment": "动作"}, extensions=reg,
                    ),
                    "容器 · 动作",
                )
        reg = ExtensionRegistry((ExtensionContract(
            package_ids=("capped",), title_projection=lambda inputs, action_label: "扩" * 250,
        ),))
        self.assertEqual(
            _derive_package_run_title(
                {"inputs": {}}, package_id="capped", fallback="容器",
                action_labels={}, extensions=reg,
            ),
            "扩" * 200,
        )


class PlatformTitleAlgorithmAstTests(unittest.TestCase):
    def test_title_helper_source_has_no_business_fields(self) -> None:
        path = Path(__file__).resolve().parent.parent / "backend" / "domains" / "packages" / "projections.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        helper = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "_derive_package_run_title"
        )
        business_fields = {"series", "episode_no", "segment"}
        hits: list[tuple[str, int, str]] = []
        for node in ast.walk(helper):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value in business_fields or "第" in node.value:
                    hits.append(("const", node.lineno, node.value))
            elif isinstance(node, ast.Name) and node.id in business_fields:
                hits.append(("name", node.lineno, node.id))
            elif isinstance(node, ast.Attribute) and node.attr in business_fields:
                hits.append(("attr", node.lineno, node.attr))
        self.assertEqual(hits, [])


class TitleProjectionServiceTests(unittest.IsolatedAsyncioTestCase):
    def _service(self, extensions=None):
        repo = _FakeRepo()
        svc = CodePackageService(repo, js_worker=_FakeWorker(), extensions=extensions)
        return svc, repo

    async def test_non_drama_start_and_read_titles_ignore_series_fields(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionRegistry

        svc, repo = self._service(extensions=ExtensionRegistry(()))
        svc._manifests["third_party"] = _make_manifest("third_party")
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))
        inputs = {"action": "run_segment", "series": "旧剧", "episode_no": "1", "segment": "s01"}
        res = await svc.start_run(
            "third_party",
            StartPackageRunRequest(packageRunId="prun_third_title", inputs=inputs, asyncMode=False),
            principal=principal, enforce_package_acl=False,
        )
        self.assertEqual(res.packageRun["title"], "Title third_party · 分段出片")
        self.assertEqual(repo.runs["prun_third_title"].snapshot["title"], "Title third_party · 分段出片")

        repo.runs["prun_third_legacy"] = _stored_run(
            "prun_third_legacy", "third_party", snapshot={"inputs": inputs}
        )
        got = await svc.get_run("third_party", "prun_third_legacy", principal=principal, owner_scope=None)
        self.assertEqual(got.packageRun["title"], "third_party · 分段出片")

    async def test_drama_start_title_uses_extension_projection(self) -> None:
        svc, repo = self._service()
        svc._manifests["drama_studio"] = _make_manifest("drama_studio")
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))
        inputs = {"action": "run_segment", "series": "旧剧", "episode_no": "1", "segment": "s01"}
        res = await svc.start_run(
            "drama_studio",
            StartPackageRunRequest(packageRunId="prun_drama_title", inputs=inputs, asyncMode=False),
            principal=principal, enforce_package_acl=False,
        )
        self.assertEqual(res.packageRun["title"], "旧剧 第1集 · s01 分段出片")
        self.assertEqual(repo.runs["prun_drama_title"].snapshot["title"], "旧剧 第1集 · s01 分段出片")


class ActionLabelResponseHelperTests(unittest.TestCase):
    def test_no_labels_response_and_admin_helpers_preserve_legacy_titles(self) -> None:
        from backend.domains.packages.service import _default_admin_run_view, _to_run_response

        labels = {**LEGACY_ACTION_LABELS, "create_story_video": "create_story_video"}
        for package_id in ("drama_studio", "drama_episode", "story_video", "third_party"):
            for action, label in labels.items():
                with self.subTest(package_id=package_id, action=action):
                    snap = {"inputs": {"action": action}}
                    row = replace(_stored_run("prun_helper", package_id, snapshot=snap), status="completed")
                    response = _to_run_response(row, billable=False, title="容器")
                    view = _default_admin_run_view(row, fallback_title="容器")
                    self.assertEqual(response.packageRun["title"], f"容器 · {label}")
                    self.assertEqual(view.title, f"容器 · {label}")
                    self.assertEqual(response.snapshot, snap)
                    self.assertEqual(row.snapshot, snap)


class _UnsupportedAdminWorker:
    async def invoke(self, method, payload, *, timeout_seconds, callbacks=None):
        if method == "present_admin_runs":
            raise RuntimeError("projection unavailable")
        return {"result": {"outputs": {}}}


class _MissingAdminViewWorker:
    async def invoke(self, method, payload, *, timeout_seconds, callbacks=None):
        return {"supported": True, "views": [None]}


class _NoAdminWorker:
    async def invoke(self, method, payload, *, timeout_seconds, callbacks=None):
        if method == "present_admin_runs":
            return {"result": {"supported": False}}
        return {"result": {"outputs": {}}}


class ActionLabelServiceCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    def _service(self, extensions=None, worker=None):
        repo = _FakeRepo()
        svc = CodePackageService(repo, js_worker=worker or _FakeWorker(), extensions=extensions)

        async def drain_tasks():
            tasks = list(svc._active_tasks.values())
            if svc._heartbeat_task is not None:
                tasks.append(svc._heartbeat_task)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

        self.addAsyncCleanup(drain_tasks)
        return svc, repo

    async def test_default_and_custom_registry_outputs_are_equivalent(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        current_labels = {
            **LEGACY_ACTION_LABELS,
            "produce_frame": "分镜出图",
            "select_frame_take": "分镜选片",
            # ugc_commerce sorts last in extension discovery, so its shared-key
            # labels win the default registry's last-wins aggregation.
            "synthesize_voice": "生成音色/配音",
            "generate_bgm": "生成配乐",
            "select_take": "视频选版",
        }
        custom = ExtensionRegistry((
            ExtensionContract(package_ids=("third_party",), action_labels=LEGACY_ACTION_LABELS),
        ))
        svc_default, _ = self._service()
        svc_custom, _ = self._service(extensions=custom)
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))
        svc_default._manifests["third_party"] = _make_manifest("third_party")
        svc_custom._manifests["third_party"] = _make_manifest("third_party")
        for idx, action in enumerate(LEGACY_ACTION_LABELS):
            with self.subTest(action=action):
                res_default = await svc_default.start_run(
                    "third_party",
                    StartPackageRunRequest(
                        packageRunId=f"prun_eq_{idx}", inputs={"action": action}, asyncMode=False
                    ),
                    principal=principal, enforce_package_acl=False,
                )
                self.assertEqual(res_default.packageRun["title"], f"Title third_party · {current_labels[action]}")
                res_custom = await svc_custom.start_run(
                    "third_party",
                    StartPackageRunRequest(
                        packageRunId=f"prun_eq_{idx}", inputs={"action": action}, asyncMode=False
                    ),
                    principal=principal, enforce_package_acl=False,
                )
                self.assertEqual(res_custom.packageRun["title"], f"Title third_party · {LEGACY_ACTION_LABELS[action]}")

    async def test_service_without_declared_action_labels_does_not_error(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        reg = ExtensionRegistry((ExtensionContract(package_ids=("plain_pkg",)),))
        svc, _ = self._service(extensions=reg)
        svc._manifests["plain_pkg"] = _make_manifest("plain_pkg")
        svc._manifests["other_plain"] = _make_manifest("other_plain")
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))
        for idx, (pkg_id, action, expected) in enumerate((
            ("plain_pkg", "never_declared", "Title plain_pkg · never_declared"),
            ("plain_pkg", "run_segment", "Title plain_pkg · 分段出片"),
            ("other_plain", "", "Title other_plain"),
            ("other_plain", "  ", "Title other_plain"),
        )):
            res = await svc.start_run(
                pkg_id,
                StartPackageRunRequest(
                    packageRunId=f"prun_plain_{idx}", inputs={"action": action}, asyncMode=False
                ),
                principal=principal, enforce_package_acl=False,
            )
            self.assertEqual(res.packageRun["title"], expected)

    async def test_service_custom_override_and_later_contract_order(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        reg = ExtensionRegistry((
            ExtensionContract(package_ids=("p_one",), action_labels={"run_segment": "第一", "create_series": "第一建剧"}),
            ExtensionContract(package_ids=("p_two",), action_labels={"run_segment": "第二"}),
        ))
        svc, _ = self._service(extensions=reg)
        svc._manifests["p_two"] = _make_manifest("p_two")
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))
        res = await svc.start_run(
            "p_two",
            StartPackageRunRequest(packageRunId="prun_order", inputs={"action": "run_segment"}, asyncMode=False),
            principal=principal, enforce_package_acl=False,
        )
        self.assertEqual(res.packageRun["title"], "Title p_two · 第二")
        self.assertEqual(svc._action_labels["create_series"], "第一建剧")

    async def test_custom_contribution_before_builtins_keeps_legacy_key_override(self) -> None:
        from backend.domains.packages.extensions import get_default_extension_registry
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        defaults = get_default_extension_registry()
        custom = ExtensionContract(
            package_ids=("custom_first",),
            action_labels={"run_segment": "专属出片", "create_story_video": "自定义直出"},
        )
        reg = ExtensionRegistry((custom, *defaults.contracts()))
        svc, repo = self._service(extensions=reg)
        svc._manifests["custom_first"] = _make_manifest("custom_first")
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))

        legacy = _stored_run(
            "prun_custom_first", "custom_first",
            snapshot={"title": "custom_first", "inputs": {"action": "run_segment"}},
        )
        repo.runs[legacy.package_run_id] = legacy
        got = await svc.get_run("custom_first", "prun_custom_first", principal=principal, owner_scope=None)
        self.assertEqual(got.packageRun["title"], "custom_first · 专属出片")

        started = await svc.start_run(
            "custom_first", StartPackageRunRequest(
                packageRunId="prun_custom_first_start", inputs={"action": "run_segment"}, asyncMode=False
            ),
            principal=principal, enforce_package_acl=False,
        )
        self.assertEqual(started.packageRun["title"], "Title custom_first · 专属出片")
        self.assertEqual(svc._action_labels["run_segment"], "专属出片")
        # Newer contribution-only labels still follow ordinary last-wins.
        self.assertEqual(svc._action_labels["create_story_video"], "一键直出")

    async def test_custom_contribution_after_builtins_overrides_both_key_sets(self) -> None:
        from backend.domains.packages.extensions import get_default_extension_registry
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        defaults = get_default_extension_registry()
        custom = ExtensionContract(
            package_ids=("custom_last",),
            action_labels={"run_segment": "最后出片", "create_story_video": "最后直出"},
        )
        reg = ExtensionRegistry((*defaults.contracts(), custom))
        svc, _ = self._service(extensions=reg)
        svc._manifests["custom_last"] = _make_manifest("custom_last")
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))
        for idx, (action, expected) in enumerate((
            ("run_segment", "Title custom_last · 最后出片"),
            ("create_story_video", "Title custom_last · 最后直出"),
        )):
            res = await svc.start_run(
                "custom_last", StartPackageRunRequest(
                    packageRunId=f"prun_custom_last_{idx}", inputs={"action": action}, asyncMode=False
                ),
                principal=principal, enforce_package_acl=False,
            )
            self.assertEqual(res.packageRun["title"], expected)

    async def test_custom_only_registry_using_default_package_id_is_still_custom(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        reg = ExtensionRegistry((
            ExtensionContract(package_ids=("third_party",), action_labels={"run_segment": "先"}),
            ExtensionContract(package_ids=("drama_studio",), action_labels={"run_segment": "分段出片"}),
        ))
        svc, repo = self._service(extensions=reg)
        svc._manifests["drama_studio"] = _make_manifest("drama_studio")
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))
        legacy = _stored_run(
            "prun_custom_pkg_id", "drama_studio",
            snapshot={"title": "drama_studio", "inputs": {"action": "run_segment"}},
        )
        repo.runs[legacy.package_run_id] = legacy
        got = await svc.get_run("drama_studio", "prun_custom_pkg_id", principal=principal, owner_scope=None)
        self.assertEqual(got.packageRun["title"], "drama_studio · 分段出片")
        started = await svc.start_run(
            "drama_studio", StartPackageRunRequest(
                packageRunId="prun_custom_pkg_start", inputs={"action": "run_segment"}, asyncMode=False
            ),
            principal=principal, enforce_package_acl=False,
        )
        self.assertEqual(started.packageRun["title"], "Title drama_studio · 分段出片")

    async def test_old_record_titles_do_not_regress_across_read_paths(self) -> None:
        svc, repo = self._service()
        svc._manifests["drama_studio"] = _make_manifest("drama_studio")
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))
        old_snapshot = {
            "title": "旧剧 第1集 · s01 分段出片",
            "inputs": {"series": "旧剧", "episode_no": "1", "segment": "s01", "action": "run_segment"},
        }
        old_row = _stored_run("prun_old_title", "drama_studio", snapshot=deepcopy(old_snapshot))
        object.__setattr__(old_row, "status", "completed")
        repo.runs[old_row.package_run_id] = old_row
        legacy = _stored_run(
            "prun_old_legacy", "drama_studio",
            snapshot={"title": "drama_studio", "inputs": {"action": "assemble_episode"}},
        )
        repo.runs[legacy.package_run_id] = legacy

        got = await svc.get_run("drama_studio", "prun_old_title", principal=principal, owner_scope=None)
        self.assertEqual(got.packageRun["title"], old_snapshot["title"])
        self.assertEqual(got.snapshot, old_snapshot)
        legacy_got = await svc.get_run("drama_studio", "prun_old_legacy", principal=principal, owner_scope=None)
        self.assertEqual(legacy_got.packageRun["title"], "drama_studio · 整集拼片")
        listed = await svc.list_runs("drama_studio", principal=principal, owner_scope="u1")
        titles = {r.packageRunId: r.packageRun["title"] for r in listed.items}
        self.assertEqual(titles, {"prun_old_title": old_snapshot["title"], "prun_old_legacy": "drama_studio · 整集拼片"})

        admin = await svc.list_admin_runs("drama_studio")
        admin_titles = {item.packageRunId: item.view.title for item in admin.items}
        self.assertEqual(admin_titles, {
            "prun_old_title": old_snapshot["title"], "prun_old_legacy": "Title drama_studio · 整集拼片",
        })
        detail = await svc.get_admin_run("drama_studio", "prun_old_title")
        self.assertEqual(detail.view.title, old_snapshot["title"])
        detail_legacy = await svc.get_admin_run("drama_studio", "prun_old_legacy")
        self.assertEqual(detail_legacy.view.title, "Title drama_studio · 整集拼片")
        # No read path rewrites the stored snapshot.
        self.assertEqual(repo.runs["prun_old_title"].snapshot, old_snapshot)

    async def test_start_get_list_admin_cancel_fast_paths_use_migrated_labels(self) -> None:
        svc, repo = self._service()
        svc._manifests["drama_studio"] = _make_manifest("drama_studio")
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))

        started = await svc.start_run(
            "drama_studio",
            StartPackageRunRequest(
                packageRunId="prun_fast_start", inputs={"action": "run_segment"}, asyncMode=False
            ),
            principal=principal, enforce_package_acl=False,
        )
        self.assertEqual(started.packageRun["title"], "Title drama_studio · 分段出片")
        self.assertEqual(repo.runs["prun_fast_start"].snapshot["title"], "Title drama_studio · 分段出片")

        repo.runs["prun_fast_legacy"] = _stored_run(
            "prun_fast_legacy", "drama_studio",
            snapshot={"title": "drama_studio", "inputs": {"action": "assemble_episode"}},
        )
        got = await svc.get_run("drama_studio", "prun_fast_legacy", principal=principal, owner_scope=None)
        self.assertEqual(got.packageRun["title"], "drama_studio · 整集拼片")

        listed = await svc.list_runs("drama_studio", principal=principal, owner_scope="u1")
        self.assertEqual(
            {r.packageRunId: r.packageRun["title"] for r in listed.items},
            {"prun_fast_start": "Title drama_studio · 分段出片", "prun_fast_legacy": "drama_studio · 整集拼片"},
        )

        admin = await svc.list_admin_runs("drama_studio")
        self.assertEqual(
            {item.packageRunId: item.view.title for item in admin.items},
            {"prun_fast_start": "Title drama_studio · 分段出片", "prun_fast_legacy": "Title drama_studio · 整集拼片"},
        )
        detail = await svc.get_admin_run("drama_studio", "prun_fast_legacy")
        self.assertEqual(detail.view.title, "Title drama_studio · 整集拼片")

        for run_id, status in (("prun_fast_done", "completed"), ("prun_fast_failed", "failed")):
            row = _stored_run(
                run_id, "drama_studio",
                snapshot={"title": "drama_studio", "inputs": {"action": "assemble_episode"}},
            )
            object.__setattr__(row, "status", status)
            repo.runs[run_id] = row
            cancelled = await svc.cancel_run("drama_studio", run_id, principal=principal, owner_scope="u1")
            self.assertEqual(cancelled.packageRun["title"], "Title drama_studio · 整集拼片")
            self.assertEqual(cancelled.status, status)

        cancelled_running = await svc.cancel_run(
            "drama_studio", "prun_fast_legacy", principal=principal, owner_scope="u1"
        )
        self.assertEqual(cancelled_running.packageRun["title"], "Title drama_studio · 整集拼片")
        self.assertIsNotNone(repo.runs["prun_fast_legacy"].cancel_requested_at)
        self.assertEqual(cancelled_running.status, "running")

    async def test_admin_projection_errors_and_missing_views_keep_fallback_title(self) -> None:
        for worker, supported, expected in (
            (_UnsupportedAdminWorker(), False, "Title drama_studio · 分段出片"),
            (_MissingAdminViewWorker(), True, "Title drama_studio · 分段出片"),
            (_NoAdminWorker(), False, "Title drama_studio · 分段出片"),
        ):
            with self.subTest(worker=type(worker).__name__):
                svc, _ = self._service(worker=worker)
                svc._manifests["drama_studio"] = _make_manifest("drama_studio")
                row = _stored_run(
                    "prun_admin_fallback", "drama_studio",
                    snapshot={"title": "drama_studio", "inputs": {"action": "run_segment"}},
                )
                projected, views = await svc._project_admin_runs(svc._manifests["drama_studio"], [row])
                self.assertEqual(projected, supported)
                self.assertEqual(views[0].title, expected)

    async def test_disabled_or_empty_labels_contract_still_title_package(self) -> None:
        svc, repo = self._service()
        svc._manifests["story_video"] = _make_manifest("story_video")
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))
        for run_id, action, expected in (
            ("prun_story_run", "create_story", "Title story_video · 故事创作"),
            ("prun_story_video", "create_story_video", "Title story_video · 一键直出"),
        ):
            res = await svc.start_run(
                "story_video",
                StartPackageRunRequest(packageRunId=run_id, inputs={"action": action}, asyncMode=False),
                principal=principal, enforce_package_acl=False,
            )
            self.assertEqual(res.packageRun["title"], expected)
            self.assertEqual(repo.runs[run_id].snapshot["title"], expected)


    def _custom_legacy_fixture(self, *, status="completed", title=None):
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        reg = ExtensionRegistry((ExtensionContract(
            package_ids=("custom_label_pkg",), action_labels={"select_take": "专属选片"},
        ),))
        svc, repo = self._service(extensions=reg)
        svc._manifests["custom_label_pkg"] = _make_manifest("custom_label_pkg")
        snapshot = {"inputs": {"action": "select_take"}}
        if title is not None:
            snapshot["title"] = title
        row = replace(_stored_run("prun_custom_path", "custom_label_pkg", snapshot=snapshot), status=status)
        repo.runs[row.package_run_id] = row
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))
        return svc, repo, principal, row

    async def test_custom_labels_reach_get_and_self_get_legacy_paths(self) -> None:
        for title in (None, "custom_label_pkg", "旧中文标题"):
            with self.subTest(title=title):
                svc, repo, principal, row = self._custom_legacy_fixture(title=title)
                got = await svc.get_run(row.package_id, row.package_run_id, principal=principal, owner_scope="u1")
                own = await svc.get_self_run_by_id(principal, row.package_run_id)
                self.assertEqual(got.packageRun["title"],
                                 "旧中文标题" if title == "旧中文标题" else "custom_label_pkg · 专属选片")
                self.assertEqual(own.title,
                                 "旧中文标题" if title == "旧中文标题" else "Title custom_label_pkg · 专属选片")
                self.assertEqual(own.packageRun, got.packageRun)
                self.assertEqual(got.snapshot, row.snapshot)
                self.assertEqual(repo.runs[row.package_run_id], row)
                self.assertEqual((got.status, got.revision, got.billable), ("completed", 1, False))

    async def test_custom_labels_reach_list_and_self_list_legacy_paths(self) -> None:
        for title in (None, "custom_label_pkg", "旧中文标题"):
            with self.subTest(title=title):
                svc, repo, principal, row = self._custom_legacy_fixture(title=title)
                listed = await svc.list_runs(row.package_id, principal=principal, owner_scope="u1")
                own = await svc.list_self_runs_all(principal, package_id=row.package_id)
                self.assertEqual([item.packageRun["title"] for item in listed.items],
                                 ["旧中文标题" if title == "旧中文标题" else "custom_label_pkg · 专属选片"])
                self.assertEqual([item.title for item in own.items],
                                 ["旧中文标题" if title == "旧中文标题" else "Title custom_label_pkg · 专属选片"])
                self.assertEqual((listed.hasMore, listed.nextCursor, own.hasMore, own.nextCursor),
                                 (False, None, False, None))
                self.assertEqual(repo.runs[row.package_run_id], row)

    async def test_custom_labels_reach_all_admin_projection_branches(self) -> None:
        for output, projected, want in (
            ({"supported": False}, False, "Title custom_label_pkg · 专属选片"),
            (RuntimeError("fixture projection error"), False, "Title custom_label_pkg · 专属选片"),
            ({"supported": True, "views": []}, True, "Title custom_label_pkg · 专属选片"),
            ({"supported": True, "views": [None]}, True, "Title custom_label_pkg · 专属选片"),
            ({"supported": True, "views": [{}]}, True, "Title custom_label_pkg · 专属选片"),
            ({"supported": True, "views": [{"title": ""}]}, True, "Title custom_label_pkg · 专属选片"),
            ({"supported": True, "views": [{"title": "投影标题"}]}, True, "投影标题"),
        ):
            with self.subTest(output=output):
                svc, repo, _, row = self._custom_legacy_fixture()

                async def project(method, payload, *, timeout_seconds, callbacks=None):
                    if isinstance(output, Exception):
                        raise output
                    return deepcopy(output)

                svc._worker.invoke = project
                supported, views = await svc._project_admin_runs(svc._manifests[row.package_id], [row])
                listed = await svc.list_admin_runs(row.package_id)
                detail = await svc.get_admin_run(row.package_id, row.package_run_id)
                self.assertEqual((supported, listed.projectedByPackage, detail.projectedByPackage),
                                 (projected, projected, projected))
                self.assertEqual((views[0].title, listed.items[0].view.title, detail.view.title), (want, want, want))
                self.assertEqual(repo.runs[row.package_run_id], row)

    async def test_custom_labels_reach_cancel_terminal_path(self) -> None:
        for status in ("completed", "failed"):
            with self.subTest(status=status):
                svc, repo, principal, row = self._custom_legacy_fixture(status=status)
                res = await svc.cancel_run(row.package_id, row.package_run_id, principal=principal, owner_scope="u1")
                self.assertEqual(res.packageRun["title"], "Title custom_label_pkg · 专属选片")
                self.assertEqual((res.status, res.revision, res.cancelRequestedAt), (status, 1, None))
                self.assertEqual(repo.runs[row.package_run_id], row)

    async def test_custom_labels_reach_cancel_running_and_repeat_path(self) -> None:
        svc, repo, principal, row = self._custom_legacy_fixture(status="running")
        first = await svc.cancel_run(row.package_id, row.package_run_id, principal=principal, owner_scope="u1", reason="first")
        second = await svc.cancel_run(row.package_id, row.package_run_id, principal=principal, owner_scope="u1", reason="second")
        self.assertEqual(first.packageRun["title"], "Title custom_label_pkg · 专属选片")
        self.assertEqual(second.packageRun["title"], "Title custom_label_pkg · 专属选片")
        self.assertEqual((first.status, second.status, first.cancelReason, second.cancelReason),
                         ("running", "running", "first", "first"))
        self.assertIsNotNone(first.cancelRequestedAt)
        self.assertEqual(first.cancelRequestedAt, second.cancelRequestedAt)
        self.assertEqual(repo.runs[row.package_run_id].snapshot, row.snapshot)

    async def test_custom_labels_reach_cancel_terminal_race_path(self) -> None:
        svc, repo, principal, row = self._custom_legacy_fixture(status="running")

        async def terminal_race(run_id, reason):
            repo.runs[run_id] = replace(repo.runs[run_id], status="completed")
            return None

        repo.request_package_run_cancel = terminal_race
        res = await svc.cancel_run(row.package_id, row.package_run_id, principal=principal, owner_scope="u1")
        self.assertEqual(res.packageRun["title"], "Title custom_label_pkg · 专属选片")
        self.assertEqual(res.status, "completed")
        self.assertEqual(res.snapshot, row.snapshot)

    async def test_custom_labels_reach_cancel_local_task_fallback_path(self) -> None:
        svc, repo, principal, row = self._custom_legacy_fixture(status="running")

        async def pending():
            await asyncio.Event().wait()

        task = asyncio.create_task(pending())
        svc._active_tasks[row.package_run_id] = task
        res = await svc.cancel_run(row.package_id, row.package_run_id, principal=principal, owner_scope="u1")
        self.assertTrue(task.cancelled())
        self.assertEqual(res.packageRun["title"], "Title custom_label_pkg · 专属选片")
        self.assertEqual(res.status, "running")
        self.assertEqual(repo.runs[row.package_run_id].snapshot, row.snapshot)

    async def test_default_drama_episode_and_story_fast_paths_and_async_start(self) -> None:
        for package_id, action, label in (
            ("drama_episode", "assemble_episode", "整集拼片"),
            ("story_video", "assemble_story", "成片合成"),
        ):
            with self.subTest(package_id=package_id):
                svc, repo = self._service()
                svc._manifests[package_id] = _make_manifest(package_id)
                principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))
                res = await svc.start_run(
                    package_id, StartPackageRunRequest(packageRunId="prun_async", inputs={"action": action}, asyncMode=True),
                    principal=principal, enforce_package_acl=False,
                )
                self.assertEqual(res.packageRun["title"], f"Title {package_id} · {label}")
                self.assertEqual(res.status, "running")
                await svc._active_tasks["prun_async"]
                row = replace(_stored_run("prun_legacy", package_id, snapshot={"inputs": {"action": action}}), status="completed")
                repo.runs[row.package_run_id] = row
                got = await svc.get_run(package_id, row.package_run_id, principal=principal, owner_scope="u1")
                listed = await svc.list_runs(package_id, principal=principal, owner_scope="u1")
                admin = await svc.get_admin_run(package_id, row.package_run_id)
                cancelled = await svc.cancel_run(package_id, row.package_run_id, principal=principal, owner_scope="u1")
                self.assertEqual(got.packageRun["title"], f"{package_id} · {label}")
                self.assertEqual({item.packageRunId: item.packageRun["title"] for item in listed.items}[row.package_run_id],
                                 f"{package_id} · {label}")
                self.assertEqual((admin.view.title, cancelled.packageRun["title"]),
                                 (f"Title {package_id} · {label}", f"Title {package_id} · {label}"))
                self.assertEqual(repo.runs[row.package_run_id], row)

    async def test_empty_registry_preserves_old_fallback_without_new_story_label(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionRegistry

        svc, _ = self._service(extensions=ExtensionRegistry(()))
        svc._manifests["plain_pkg"] = _make_manifest("plain_pkg")
        principal = Principal(user_id="u1", username="u", role="admin", enabled=True, package_ids=("*",))
        for idx, (action, want) in enumerate((
            ("run_segment", "Title plain_pkg · 分段出片"),
            ("manage_assets", "Title plain_pkg · 资产管理"),
            ("create_story_video", "Title plain_pkg · create_story_video"),
        )):
            res = await svc.start_run(
                "plain_pkg", StartPackageRunRequest(packageRunId=f"prun_empty_{idx}", inputs={"action": action}, asyncMode=False),
                principal=principal, enforce_package_acl=False,
            )
            self.assertEqual(res.packageRun["title"], want)


if __name__ == "__main__":
    unittest.main()
