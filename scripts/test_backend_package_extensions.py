"""Tests for package extension contracts and directory discovery (Plan B-1)."""
from __future__ import annotations

import ast
import importlib
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest

from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.packages.models import StartPackageRunRequest
from backend.domains.packages.repo import MemoryPackageRepo, StoredPackageConfig, StoredPackageRun
from backend.domains.packages.service import CodePackageService, LoadedPackageManifest, PackageExecution

BUSINESS_PACKAGE_IDS = {"drama_studio", "drama_episode", "story_video"}


class ExtensionContractTests(unittest.TestCase):
    def test_contract_shape_and_defaults(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, InputCompatibilityPolicy

        c = ExtensionContract(package_ids=("custom_pkg",))
        self.assertEqual(c.package_ids, ("custom_pkg",))
        self.assertFalse(c.user_state)
        self.assertFalse(c.asset_save)
        self.assertFalse(c.creation_fence)
        self.assertEqual(c.export_kinds, ())
        self.assertIsNone(c.export_video_filename)
        self.assertFalse(c.export_strict_video)
        self.assertIsNone(c.presentation_repair)
        self.assertEqual(c.input_compatibility, InputCompatibilityPolicy())
        self.assertIsNone(c.input_compatibility.default_action)
        self.assertEqual(dict(c.input_compatibility.action_aliases), {})
        self.assertEqual(c.input_compatibility.numeric_text_fields, frozenset())
        self.assertEqual(c.input_compatibility.json_text_fields, frozenset())
        self.assertEqual(c.input_compatibility.ratio_fields, frozenset())
        self.assertIsNone(c.confirm_outcome)
        with self.assertRaises(AttributeError):
            c.user_state = True  # frozen

    def test_business_contracts_declare_input_compatibility_policy(self) -> None:
        from backend.domains.packages.extensions.contract import InputCompatibilityPolicy
        from backend.domains.packages.extensions import discover_extensions

        reg = discover_extensions()
        drama = reg.for_package("drama_studio").input_compatibility
        self.assertEqual(drama.default_action, "run_segment")
        self.assertEqual(dict(drama.action_aliases), {
            "rebuild_episode": "assemble_episode",
            "adapt_source": "adapt_long_text",
            "audit_story": "review_story",
            "design_plan": "design_short_video",
            "generate_assets": "design_visual_assets",
            "produce_segment": "run_segment",
        })
        self.assertEqual(drama.numeric_text_fields, frozenset({"target_seconds"}))
        self.assertEqual(drama.json_text_fields, frozenset({"dialogue"}))
        self.assertEqual(drama.ratio_fields, frozenset({"ratio"}))
        self.assertEqual(reg.for_package("drama_episode").input_compatibility, InputCompatibilityPolicy())
        story = reg.for_package("story_video").input_compatibility
        self.assertEqual(story.default_action, "create_story_video")
        self.assertEqual(dict(story.action_aliases), {})
        self.assertEqual(story.numeric_text_fields, frozenset())
        self.assertEqual(story.json_text_fields, frozenset())
        self.assertEqual(story.ratio_fields, frozenset({"ratio", "cover_ratio"}))

    def test_business_contracts_declare_outcome_confirmation_callback(self) -> None:
        from backend.domains.packages.extensions import discover_extensions

        reg = discover_extensions()
        for package_id in ("drama_studio", "drama_episode"):
            contract = reg.for_package(package_id)
            self.assertIsNotNone(contract)
            self.assertTrue(callable(contract.confirm_outcome), package_id)
        self.assertIsNone(reg.for_package("story_video").confirm_outcome)

    def test_registry_lookup_conflict_and_empty(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        self.assertEqual(ExtensionRegistry(()).contracts(), ())
        self.assertIsNone(ExtensionRegistry(()).for_package("anything"))
        self.assertEqual(ExtensionRegistry(()).package_ids(), set())
        with self.assertRaises(ValueError):
            ExtensionRegistry((ExtensionContract(package_ids=()),))
        with self.assertRaises(ValueError):
            ExtensionRegistry((
                ExtensionContract(package_ids=("shared_pkg",)),
                ExtensionContract(package_ids=("other_pkg", "shared_pkg")),
            ))
        a = ExtensionContract(package_ids=("pkg_a", "pkg_a2"), user_state=True)
        b = ExtensionContract(package_ids=("pkg_b",))
        reg = ExtensionRegistry([a, b])
        self.assertIs(reg.for_package("pkg_a"), a)
        self.assertIs(reg.for_package("pkg_a2"), a)
        self.assertIsNone(reg.for_package("pkg_c"))
        self.assertEqual(reg.package_ids(), {"pkg_a", "pkg_a2", "pkg_b"})
        self.assertEqual(reg.contracts(), (a, b))


class ExtensionDiscoveryTests(unittest.TestCase):
    def _load_discovery_api(self):
        pkg = importlib.import_module("backend.domains.packages.extensions")
        return pkg.discover_extensions, pkg.get_default_extension_registry

    def _make_temp_dir(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def _run_in_temp_dir(self, root: Path, fn):
        ext_pkg = importlib.import_module("backend.domains.packages.extensions")
        old_path = list(ext_pkg.__path__)
        ext_pkg.__path__.insert(0, str(root))
        created = set()
        try:
            return fn()
        finally:
            ext_pkg.__path__[:] = old_path
            for name in list(sys.modules):
                prefix = "backend.domains.packages.extensions."
                if name.startswith(prefix) and name[len(prefix):] not in {"contract", "drama", "story_video"}:
                    created.add(name)
                    del sys.modules[name]

    def test_temp_directory_discovers_sorted_skips_helpers_and_contract(self) -> None:
        discover_extensions, _ = self._load_discovery_api()
        root = self._make_temp_dir()
        (root / "zeta_mod.py").write_text(
            "from .contract import ExtensionContract\n"
            "CONTRACTS = (ExtensionContract(package_ids=('pkg_z',)),)\n",
            encoding="utf-8",
        )
        (root / "alpha_mod.py").write_text(
            "from .contract import ExtensionContract\n"
            "CONTRACTS = (ExtensionContract(package_ids=('pkg_a1',)), ExtensionContract(package_ids=('pkg_a2',)))\n",
            encoding="utf-8",
        )
        (root / "helper_mod.py").write_text("HELPER = True\n", encoding="utf-8")
        (root / "_private_mod.py").write_text(
            "from .contract import ExtensionContract\n"
            "CONTRACTS = (ExtensionContract(package_ids=('pkg_hidden',)),)\n",
            encoding="utf-8",
        )
        # contract.py is skipped by discovery (never scanned/executed as extension).
        (root / "contract.py").write_text("BROKEN_SYNTAX( =\n", encoding="utf-8")
        reg = self._run_in_temp_dir(root, lambda: discover_extensions(root))
        self.assertEqual(reg.package_ids(), {"pkg_a1", "pkg_a2", "pkg_z"})
        self.assertEqual(
            [c.package_ids for c in reg.contracts()],
            [("pkg_a1",), ("pkg_a2",), ("pkg_z",)],
        )

    def test_duplicate_ids_in_temp_dir_raise_value_error(self) -> None:
        discover_extensions, _ = self._load_discovery_api()
        root = self._make_temp_dir()
        for name, pid in (("a_mod.py", "dup_pkg"), ("b_mod.py", "dup_pkg")):
            (root / name).write_text(
                f"from .contract import ExtensionContract\nCONTRACTS = (ExtensionContract(package_ids=('{pid}',)),)\n",
                encoding="utf-8",
            )
        with self.assertRaises(ValueError):
            self._run_in_temp_dir(root, lambda: discover_extensions(root))

    def test_broken_module_error_names_module(self) -> None:
        discover_extensions, _ = self._load_discovery_api()
        root = self._make_temp_dir()
        (root / "broken_ext.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
        with self.assertRaises(Exception) as ctx:
            self._run_in_temp_dir(root, lambda: discover_extensions(root))
        self.assertIn("broken_ext", str(ctx.exception))
        self.assertNotIn("backend.domains.packages.extensions.broken_ext", sys.modules)

    def test_explicit_directory_same_stem_dirs_do_not_share_cached_module(self) -> None:
        discover_extensions, _ = self._load_discovery_api()
        dir_a = self._make_temp_dir()
        dir_b = self._make_temp_dir()
        for root, tag, pid in ((dir_a, "A", "custom_dir_pkg_a"), (dir_b, "B", "custom_dir_pkg_b")):
            (root / "shared_ext.py").write_text(
                "from .contract import ExtensionContract\n"
                f"def _mark(pres):\n    pres['dir_tag'] = {tag!r}\n"
                f"CONTRACTS = (ExtensionContract(package_ids=({pid!r},), presentation_repair=_mark),)\n",
                encoding="utf-8",
            )
        before = set(sys.modules)
        try:
            reg_a = discover_extensions(dir_a)
            reg_b = discover_extensions(dir_b)  # same stem 'shared_ext', must NOT reuse dir A module
            self.assertEqual(reg_a.package_ids(), {"custom_dir_pkg_a"})
            self.assertEqual(reg_b.package_ids(), {"custom_dir_pkg_b"})
            seen: dict = {}
            reg_a.for_package("custom_dir_pkg_a").presentation_repair(seen)
            self.assertEqual(seen, {"dir_tag": "A"})
            seen = {}
            reg_b.for_package("custom_dir_pkg_b").presentation_repair(seen)
            self.assertEqual(seen, {"dir_tag": "B"})
        finally:
            for name in list(sys.modules):
                if name not in before and name.startswith("backend.domains.packages.extensions."):
                    del sys.modules[name]

    def test_explicit_directory_drama_stem_does_not_reuse_host_drama_module(self) -> None:
        discover_extensions, _ = self._load_discovery_api()
        host_drama = importlib.import_module("backend.domains.packages.extensions.drama")
        self.assertIn("backend.domains.packages.extensions.drama", sys.modules)
        root = self._make_temp_dir()
        (root / "drama.py").write_text(
            "from .contract import ExtensionContract\n"
            "CONTRACTS = (ExtensionContract(package_ids=('custom_dir_drama_pkg',), user_state=False),)\n",
            encoding="utf-8",
        )
        before = set(sys.modules)
        try:
            reg = discover_extensions(root)
            self.assertEqual(reg.package_ids(), {"custom_dir_drama_pkg"})
            self.assertIsNone(reg.for_package("drama_studio"))
            self.assertIs(sys.modules["backend.domains.packages.extensions.drama"], host_drama)
        finally:
            for name in list(sys.modules):
                if name not in before and name.startswith("backend.domains.packages.extensions."):
                    del sys.modules[name]

    def test_extensions_init_source_passes_snapshot_dynamic_import_check(self) -> None:
        from backend.hotupdate.loader import rewrite_backend_imports

        ext_init = Path(__file__).resolve().parent.parent / "backend" / "domains" / "packages" / "extensions" / "__init__.py"
        rewritten = rewrite_backend_imports(ext_init.read_text(encoding="utf-8"), "_zane_gen_test")
        self.assertIn("def discover_extensions(", rewritten)

    def test_default_directory_discovers_business_contracts_and_singleton(self) -> None:
        discover_extensions, get_default = self._load_discovery_api()
        reg = discover_extensions()
        self.assertEqual(reg.package_ids(), BUSINESS_PACKAGE_IDS)
        self.assertEqual(len(reg.contracts()), 3)
        self.assertIs(get_default(), get_default())
        self.assertIsNotNone(reg.for_package("drama_studio").presentation_repair)
        self.assertIsNone(reg.for_package("drama_episode").presentation_repair)
        for pkg_id in ("drama_studio", "drama_episode", "story_video"):
            c = reg.for_package(pkg_id)
            self.assertTrue(c.user_state, pkg_id)
            self.assertTrue(c.asset_save, pkg_id)
        self.assertTrue(reg.for_package("drama_studio").creation_fence)
        self.assertFalse(reg.for_package("drama_episode").creation_fence)
        self.assertFalse(reg.for_package("story_video").creation_fence)
        self.assertEqual(
            reg.for_package("drama_studio").export_kinds,
            ("episode-video", "video-keyframes", "split-storyboard-panels", "concat-segment-clips", "segment-audio"),
        )
        self.assertEqual(reg.for_package("drama_episode").export_kinds,
                         ("episode-video", "video-keyframes", "split-storyboard-panels", "concat-segment-clips"))
        self.assertTrue(callable(reg.for_package("drama_studio").export_handlers["segment-audio"]))
        self.assertNotIn("segment-audio",reg.for_package("drama_episode").export_handlers)
        self.assertEqual(reg.for_package("story_video").export_kinds, ("story-video", "story-timeline"))
        self.assertEqual(reg.for_package("drama_studio").export_video_filename, "episode.mp4")
        self.assertEqual(reg.for_package("drama_episode").export_video_filename, "episode.mp4")
        self.assertTrue(reg.for_package("drama_studio").export_strict_video)
        self.assertTrue(reg.for_package("drama_episode").export_strict_video)
        self.assertEqual(reg.for_package("story_video").export_video_filename, "story.mp4")
        self.assertFalse(reg.for_package("story_video").export_strict_video)

    def test_generation_namespace_discovery(self) -> None:
        from backend.hotupdate.loader import GenerationFinder

        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp)
            bdir = snap / "backend"
            pkg_dir = bdir / "domains" / "packages" / "extensions"
            pkg_dir.mkdir(parents=True)
            for init_path, src in (
                (bdir / "__init__.py", '"""snap backend"""\n'),
                (bdir / "domains" / "__init__.py", '"""snap domains"""\n'),
                (bdir / "domains" / "packages" / "__init__.py", '"""snap packages"""\n'),
            ):
                init_path.write_text(src, encoding="utf-8")

            real_ext_dir = Path(__file__).resolve().parent.parent / "backend" / "domains" / "packages" / "extensions"
            for fname in ("contract.py", "__init__.py"):
                (pkg_dir / fname).write_bytes((real_ext_dir / fname).read_bytes())
            (pkg_dir / "drama.py").write_text(textwrap.dedent("""\
                from .contract import ExtensionContract

                CONTRACTS = (
                    ExtensionContract(
                        package_ids=("drama_studio",),
                        user_state=True, asset_save=True, creation_fence=True,
                        export_kinds=("episode-video", "video-keyframes", "split-storyboard-panels", "concat-segment-clips"),
                        export_video_filename="episode.mp4", export_strict_video=True,
                        presentation_repair=lambda pres: None,
                    ),
                    ExtensionContract(
                        package_ids=("drama_episode",),
                        user_state=True, asset_save=True, creation_fence=False,
                        export_kinds=("episode-video", "video-keyframes", "split-storyboard-panels", "concat-segment-clips"),
                        export_video_filename="episode.mp4", export_strict_video=True,
                    ),
                )
                """), encoding="utf-8")
            (pkg_dir / "story_video.py").write_text(textwrap.dedent("""\
                from .contract import ExtensionContract

                CONTRACTS = (
                    ExtensionContract(
                        package_ids=("story_video",),
                        user_state=True, asset_save=True, creation_fence=False,
                        export_kinds=("story-video", "story-timeline"),
                        export_video_filename="story.mp4", export_strict_video=False,
                    ),
                )
                """), encoding="utf-8")

            prefix = "_zane_gen_ext_b1_test"
            finder = GenerationFinder(snap, prefix, {})
            sys.meta_path.insert(0, finder)
            try:
                ext_pkg = importlib.import_module(f"{prefix}.backend.domains.packages.extensions")
                self.assertTrue(ext_pkg.__name__.startswith(f"{prefix}.backend."))
                reg = ext_pkg.discover_extensions()
                self.assertEqual(reg.package_ids(), BUSINESS_PACKAGE_IDS)
                self.assertEqual(len(reg.contracts()), 3)
                c = reg.for_package("drama_studio")
                self.assertIsNotNone(c)
                self.assertEqual(c.export_video_filename, "episode.mp4")
                self.assertTrue(callable(c.presentation_repair))
                self.assertIn(f"{prefix}.backend.domains.packages.extensions.drama", sys.modules)
                self.assertIn(f"{prefix}.backend.domains.packages.extensions.story_video", sys.modules)
            finally:
                sys.meta_path.remove(finder)
                for name in list(sys.modules):
                    if name == prefix or name.startswith(f"{prefix}."):
                        del sys.modules[name]
            self.assertFalse(any(n == prefix or n.startswith(f"{prefix}.") for n in sys.modules))
            self.assertNotIn(finder, sys.meta_path)


class PlatformAstCleanlinessTests(unittest.TestCase):
    def test_no_business_package_names_in_platform_files(self) -> None:
        backend_root = Path(__file__).resolve().parent.parent / "backend" / "domains" / "packages"
        for fname in ("service.py", "runtime.py", "creation_fence.py", "input_validation.py"):
            with self.subTest(file=fname):
                tree = ast.parse((backend_root / fname).read_text(encoding="utf-8"), filename=fname)
                bad_consts = [
                    node.value for node in ast.walk(tree)
                    if isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and node.value in BUSINESS_PACKAGE_IDS
                ]
                bad_names = [
                    node.id for node in ast.walk(tree)
                    if isinstance(node, ast.Name) and node.id in BUSINESS_PACKAGE_IDS
                ]
                bad_attrs = [
                    node.attr for node in ast.walk(tree)
                    if isinstance(node, ast.Attribute) and node.attr in BUSINESS_PACKAGE_IDS
                ]
                self.assertEqual(bad_consts, [])
                self.assertEqual(bad_names, [])
                self.assertEqual(bad_attrs, [])

    def test_input_validation_has_no_business_policy_literals(self) -> None:
        path = Path(__file__).resolve().parent.parent / "backend" / "domains" / "packages" / "input_validation.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename="input_validation.py")
        literals = {
            node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        for token in (
            "drama_studio", "story_video", "drama_episode", "run_segment", "create_story_video",
            "rebuild_episode", "adapt_source", "audit_story", "design_plan",
            "generate_assets", "produce_segment", "target_seconds", "dialogue", "cover_ratio",
        ):
            self.assertNotIn(token, literals)
        for name in (
            "_ACTION_DEFAULTS", "_ACTION_ALIASES", "_NUMERIC_INPUTS",
            "_JSON_TEXT_INPUTS", "_RATIO_INPUTS",
        ):
            self.assertNotIn(name, names)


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


class _RecordingRepo(MemoryPackageRepo):
    def __init__(self) -> None:
        super().__init__()
        self.kv_writes: list[tuple[str, str, object]] = []
        self.configs: dict[str, StoredPackageConfig] = {}
        self.runs: dict[str, StoredPackageRun] = {}

    async def kv_set(self, package_id: str, kv_key: str, *, value, expected_revision):
        self.kv_writes.append((package_id, kv_key, value))
        return await super().kv_set(package_id, kv_key, value=value, expected_revision=expected_revision)

    async def get_config(self, package_id: str):
        return self.configs.get(package_id)

    async def get_package_run(self, package_run_id: str):
        return self.runs.get(package_run_id)


class _InlineWorker:
    def __init__(self, on_run=None) -> None:
        self.on_run = on_run

    async def invoke(self, method, payload, *, timeout_seconds, callbacks=None):
        if method == "run_package" and callbacks is not None and self.on_run is not None:
            result = await self.on_run(callbacks)
            return {"result": result or {"outputs": {}}}
        return {"result": {"outputs": {}}}


def _make_fence(owner_id: str = "owner1", package_id: str = "drama_studio"):
    from backend.domains.packages.creation_fence import CreationFence

    async def _reauth():
        return Principal(user_id=owner_id, username="o", role="user", enabled=True)

    return CreationFence(
        owner_id=owner_id, action="create_series", series="S", episode_no=None,
        shard="s1", series_shard="series_S", index_revision=0, index_value=None,
        series_revision=0, series_value=None, reauthorize=_reauth, package_id=package_id,
    )


class ServiceContractBehaviorTests(unittest.IsolatedAsyncioTestCase):
    def _service(self, extensions=None, worker=None):
        repo = _RecordingRepo()
        svc = CodePackageService(repo, js_worker=worker, extensions=extensions)
        return svc, repo

    async def test_user_state_real_package_ids_via_store(self) -> None:
        principal = Principal(user_id="user_1", username="u", role="admin", enabled=True, package_ids=("*",))
        for pkg_id in ("drama_studio", "drama_episode", "story_video"):
            async def do_kv(cb):
                await cb.store_set("state", {"v": 1}, {"expectedRevision": None})
                return {"outputs": {}}

            repo = _RecordingRepo()
            svc = CodePackageService(repo, js_worker=_InlineWorker(on_run=do_kv))
            svc._manifests[pkg_id] = _make_manifest(pkg_id)
            res = await svc.start_run(
                pkg_id,
                StartPackageRunRequest(packageRunId=f"r-{pkg_id}", inputs={}, asyncMode=False),
                principal=principal,
                enforce_package_acl=False,
            )
            self.assertEqual(res.status, "completed")
            self.assertEqual([k for (_, k, _) in repo.kv_writes], [f"{principal.user_id}/state"])

    async def test_user_state_custom_contract_and_plain_package(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        reg = ExtensionRegistry((ExtensionContract(package_ids=("my_ext_pkg",), user_state=True),))
        principal = Principal(user_id="user_2", username="u2", role="admin", enabled=True, package_ids=("*",))
        for pkg_id, expected_keys in (("my_ext_pkg", ["user_2/state"]), ("unlisted_pkg", ["state"])):
            repo = _RecordingRepo()

            async def do_kv(cb):
                await cb.store_set("state", {"ok": True}, {"expectedRevision": None})
                return {"outputs": {}}

            svc = CodePackageService(repo, js_worker=_InlineWorker(on_run=do_kv), extensions=reg)
            svc._manifests[pkg_id] = _make_manifest(pkg_id)
            res = await svc.start_run(
                pkg_id,
                StartPackageRunRequest(packageRunId=f"r-{pkg_id}", inputs={}, asyncMode=False),
                principal=principal,
                enforce_package_acl=False,
            )
            self.assertEqual(res.status, "completed")
            self.assertEqual([k for (_, k, _) in repo.kv_writes], expected_keys)

    async def test_worker_callbacks_creation_fence_gate_by_contract(self) -> None:
        principal = Principal(user_id="owner1", username="o", role="admin", enabled=True)
        for pkg_id, expected_ok in (
            ("drama_studio", True), ("drama_episode", False), ("story_video", False), ("custom_pkg", False),
        ):
            fence = _make_fence(owner_id="owner1", package_id=pkg_id)
            svc, _ = self._service()
            if expected_ok:
                cb = svc._build_worker_callbacks(
                    package_id=pkg_id, executors=[], execution=PackageExecution(pkg_id, "run_x", principal, "owner1"),
                    is_private_workbench=True, pricing={}, logs=[], charged_acc=[0], episode_fence=fence,
                )
                self.assertIsNotNone(cb)
            else:
                with self.assertRaises(ApiError) as ctx:
                    svc._build_worker_callbacks(
                        package_id=pkg_id, executors=[], execution=PackageExecution(pkg_id, "run_x", principal, "owner1"),
                        is_private_workbench=True, pricing={}, logs=[], charged_acc=[0], episode_fence=fence,
                    )
                self.assertEqual(ctx.exception.code, "EPISODE_SCOPE_REQUIRED")

    async def test_start_run_creation_fence_gate_by_contract(self) -> None:
        principal = Principal(user_id="owner1", username="owner1", role="admin", enabled=True)
        for pkg_id, allowed in (
            ("drama_studio", True), ("drama_episode", False), ("story_video", False), ("other_pkg", False),
        ):
            fence = _make_fence(owner_id="owner1", package_id=pkg_id)
            fence._staged["s1"] = (1, {"series": "S", "series_bible": "bible"})
            fence._staged["episode-state"] = (1, {"series": {"S": {"series": "S"}}, "seriesList": ["S"], "episodes": {}})
            svc, _ = self._service()
            svc._manifests[pkg_id] = _make_manifest(pkg_id)

            async def do_create(cb):
                return {"action": "create_series"}

            svc._worker = _InlineWorker(on_run=do_create)
            if allowed:
                # commit on MemoryPackageRepo requires credit_repo/ownership; patch commit to isolate admission gate.
                from unittest.mock import patch
                from backend.domains.packages.creation_fence import CreationFence

                async def fake_commit(self, repo, run_id, inputs, result, completion):
                    return await repo.finalize_package_run(
                        run_id, status="completed", billable=False, actual_charged_credits=0,
                        snapshot={"result": result},
                    )
                with patch.object(CreationFence, "commit", fake_commit):
                    res = await svc.start_run(
                        pkg_id,
                        StartPackageRunRequest(packageRunId=f"c-{pkg_id}", action="create_series", inputs={}, asyncMode=False),
                        principal=principal, enforce_package_acl=False,
                        operator_audit={"action": "create_series", "episodeRef": "ref1", "actorUserId": "owner1",
                                        "targetOwnerId": "owner1"}, episode_fence=fence,
                    )
                self.assertEqual(res.status, "completed")
            else:
                with self.assertRaises(ApiError) as ctx:
                    await svc.start_run(
                        pkg_id,
                        StartPackageRunRequest(packageRunId=f"c-{pkg_id}", action="create_series", inputs={}, asyncMode=False),
                        principal=principal, enforce_package_acl=False,
                        operator_audit={"action": "create_series", "episodeRef": "ref1", "actorUserId": "owner1",
                                        "targetOwnerId": "owner1"}, episode_fence=fence,
                    )
                self.assertEqual(ctx.exception.code, "EPISODE_SCOPE_REQUIRED")

    async def test_second_business_creation_descriptor_is_stored_and_accepted(self) -> None:
        from backend.domains.packages.creation_authorization import CreationAuthorization, SNAPSHOT_KEY
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        reg = ExtensionRegistry((ExtensionContract(package_ids=("board_pkg",), user_state=True, creation_fence=True),))
        principal = Principal(user_id="owner2", username="o", role="admin", enabled=True)
        descriptor = CreationAuthorization(
            package_id="board_pkg", owner_id="owner2", action="create_board",
            target_key="owner2/board_1", index_key="owner2/board-state",
            index_revision=0, guard_key=None, guard_revision=None,
            provenance_field="createdByOperatorRun", free=True,
        )

        class SecondBusinessFence:
            is_creation_fence = True
            owner_id = "owner2"
            package_id = "board_pkg"
            action = "create_board"
            commit_uncertain = False
            revision = 0

            async def reauthorize(self):
                return principal

            def authorization_descriptor(self):
                return descriptor

            async def get(self, key):
                return None

            async def set(self, key, value, opts):
                return {"revision": 1}

            async def commit(self, repo, run_id, inputs, result, completion):
                return await repo.finalize_package_run(
                    run_id, status="completed", billable=False, actual_charged_credits=0, snapshot=completion,
                )

        svc, repo = self._service(extensions=reg)
        svc._manifests["board_pkg"] = _make_manifest("board_pkg")
        svc._worker = _InlineWorker(on_run=lambda cb: cb.store_get("board_1"))
        res = await svc.start_run(
            "board_pkg",
            StartPackageRunRequest(packageRunId="board-run", action="create_board", inputs={}, asyncMode=False),
            principal=principal, enforce_package_acl=False,
            operator_audit={"action": "create_board", "episodeRef": "ref1", "actorUserId": "owner2",
                            "targetOwnerId": "owner2"},
            episode_fence=SecondBusinessFence(),
        )
        self.assertEqual(res.status, "completed")
        self.assertEqual(repo._runs["board-run"].snapshot[SNAPSHOT_KEY], descriptor.to_snapshot())

    def test_presentation_repair_only_for_drama_studio(self) -> None:
        ov = {
            "presentation": {
                "workspace": {
                    "multiTurn": {
                        "seriesFields": ["style", "series"],
                        "stageActions": [
                            {"action": "assemble_episode"},
                            {"action": "assemble_episode", "inputFields": ["idea"]},
                        ],
                    }
                }
            }
        }
        expected_pres = {
            "workspace": {
                "multiTurn": {
                    "seriesFields": ["series_bible", "style", "series"],
                    "stageActions": [
                        {"action": "assemble_episode", "inputFields": ["auto_subtitles"], "showInputFields": True},
                        {"action": "assemble_episode", "inputFields": ["idea", "auto_subtitles"], "showInputFields": True},
                    ],
                }
            }
        }
        svc, repo = self._service()
        for pkg_id, should_repair in (("drama_studio", True), ("drama_episode", False), ("story_video", False)):
            cfg = StoredPackageConfig(pkg_id, 3, ov, "2026-01-01T00:00:00Z")
            repo.configs[pkg_id] = cfg
            actual = svc._effective_summary(_make_manifest(pkg_id), cfg).presentation
            self.assertEqual(actual, expected_pres if should_repair else ov["presentation"])


class OutcomeConfirmationTests(unittest.IsolatedAsyncioTestCase):
    CUSTOM_PACKAGE = "custom_fence_pkg"
    SHARD = "ep_outcome_shard"
    SERIES_SHARD = "series_outcome_shard"
    KEY = "ep_outcome_key"
    RUN_ID = "run-outcome-1"

    def _custom_extensions(self, confirm):
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        return ExtensionRegistry((
            ExtensionContract(package_ids=(self.CUSTOM_PACKAGE,), user_state=True, confirm_outcome=confirm),
        ))

    async def _run_fenced(self, *, package_id, action, inputs, worker, ledger=None,
                          extensions=None, operator_audit=None, run_id=None, bump_seed=False):
        from backend.domains.packages.extensions import get_default_extension_registry
        from backend.domains.packages.service import EpisodeWriteFence

        reg = extensions if extensions is not None else get_default_extension_registry()
        contract = reg.for_package(package_id)
        storage_key = f"owner1/{self.SHARD}" if contract is not None and contract.user_state else self.SHARD
        repo = _RecordingRepo()
        seeded = {"key": self.KEY, **(ledger or {})}
        await repo.kv_set(package_id, storage_key, value=seeded, expected_revision=None)
        if bump_seed:
            await repo.kv_set(package_id, storage_key, value=seeded, expected_revision=1)

        async def reauthorize():
            return Principal(user_id="owner1", username="owner1", role="user", enabled=True)

        fence = EpisodeWriteFence(self.SHARD, self.SERIES_SHARD, self.KEY, 1, reauthorize)
        svc = CodePackageService(repo, js_worker=_InlineWorker(on_run=worker), extensions=reg)
        svc._manifests[package_id] = _make_manifest(package_id)
        principal = Principal(user_id="owner1", username="owner1", role="admin", enabled=True)
        audit = operator_audit if operator_audit is not None else {
            "action": action, "episodeRef": "ep_ref", "actorUserId": "admin1",
        }
        try:
            res = await svc.start_run(
                package_id,
                StartPackageRunRequest(packageRunId=run_id or self.RUN_ID, inputs=inputs, asyncMode=False),
                principal=principal,
                enforce_package_acl=False,
                operator_audit=audit,
                episode_fence=fence,
            )
        finally:
            await svc.shutdown()
        return res, repo, fence, storage_key

    async def test_custom_contract_outcome_callback_receives_platform_evidence(self) -> None:
        from backend.domains.packages.extensions.contract import OutcomeEvidence

        seen = []

        async def worker(cb):
            await cb.store_set(self.SHARD, {"key": self.KEY, "committed": "ok"}, {"expectedRevision": 1})
            return {
                "outputs": {"file": "/movie.mp4"},
                "action": "wrong_action",
                "mergedFile": "/fake.mp4",
                "ledger": {"committed": "evil"},
                "inputs": {"token": "evil"},
            }

        def confirm(evidence):
            seen.append(evidence)
            return (
                evidence.package_id == self.CUSTOM_PACKAGE
                and evidence.action == "custom_commit"
                and evidence.package_run_id == self.RUN_ID
                and evidence.inputs.get("token") == "ok"
                and evidence.ledger.get("committed") == "ok"
                and evidence.reported_file == "/movie.mp4"
            )

        res, _, fence, _ = await self._run_fenced(
            package_id=self.CUSTOM_PACKAGE,
            action="custom_commit",
            inputs={"token": "ok"},
            worker=worker,
            ledger={"committed": "old"},
            extensions=self._custom_extensions(confirm),
        )
        self.assertEqual(res.status, "completed", res.snapshot.get("error"))
        self.assertEqual(len(seen), 1)
        self.assertIsInstance(seen[0], OutcomeEvidence)
        self.assertEqual(seen[0].inputs, {"token": "ok"})
        self.assertEqual(seen[0].ledger, {"key": self.KEY, "committed": "ok"})
        self.assertEqual(fence.revision, 2)

    async def test_custom_contract_rejects_unknown_action_even_when_result_claims_valid_one(self) -> None:
        async def worker(cb):
            await cb.store_set(self.SHARD, {"key": self.KEY, "committed": "ok"}, {"expectedRevision": 1})
            return {
                "outputs": {"file": "/movie.mp4"},
                "action": "custom_commit",
                "ledger": {"committed": "ok"},
                "inputs": {"token": "ok"},
            }

        res, _, fence, _ = await self._run_fenced(
            package_id=self.CUSTOM_PACKAGE,
            action="unknown_action",
            inputs={"token": "ok"},
            worker=worker,
            ledger={"committed": "old"},
            extensions=self._custom_extensions(
                lambda evidence: evidence.action == "custom_commit" and evidence.ledger.get("committed") == "ok"
            ),
        )
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.snapshot["error"]["code"], "EPISODE_OUTCOME_UNCONFIRMED")
        self.assertEqual(fence.revision, 2)

    async def test_custom_contract_result_fields_cannot_replace_authoritative_inputs_or_ledger(self) -> None:
        async def bad_ledger(cb):
            await cb.store_set(self.SHARD, {"key": self.KEY, "committed": "bad"}, {"expectedRevision": 1})
            return {
                "outputs": {"file": "/movie.mp4"},
                "ledger": {"committed": "ok"},
                "inputs": {"token": "ok"},
            }

        res, _, fence, _ = await self._run_fenced(
            package_id=self.CUSTOM_PACKAGE,
            action="custom_commit",
            inputs={"token": "ok"},
            worker=bad_ledger,
            ledger={"committed": "old"},
            extensions=self._custom_extensions(
                lambda evidence: evidence.action == "custom_commit" and evidence.ledger.get("committed") == "ok"
            ),
        )
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.snapshot["error"]["code"], "EPISODE_OUTCOME_UNCONFIRMED")
        self.assertEqual(fence.revision, 2)

    async def test_truthy_non_boolean_confirmation_is_rejected(self) -> None:
        async def worker(cb):
            await cb.store_set(self.SHARD, {"key": self.KEY}, {"expectedRevision": 1})
            return {"outputs": {"file": "/movie.mp4"}}

        res, _, fence, _ = await self._run_fenced(
            package_id=self.CUSTOM_PACKAGE,
            action="custom_commit",
            inputs={"token": "ok"},
            worker=worker,
            ledger={"committed": "old"},
            extensions=self._custom_extensions(lambda _evidence: "yes"),
        )
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.snapshot["error"]["code"], "EPISODE_OUTCOME_UNCONFIRMED")
        self.assertEqual(fence.revision, 2)

    async def test_missing_contract_or_empty_outcome_policy_fails_closed(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        async def worker(cb):
            await cb.store_set(self.SHARD, {"key": self.KEY, "mergedFile": "/movie.mp4"}, {"expectedRevision": 1})
            return {"outputs": {"file": "/movie.mp4"}}

        # Contract exists but declares no confirm_outcome callback.
        res, _, fence, _ = await self._run_fenced(
            package_id="story_video", action="assemble_episode", inputs={}, worker=worker,
            ledger={"mergedFile": "/movie.mp4"},
        )
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.snapshot["error"]["code"], "EPISODE_OUTCOME_UNCONFIRMED")
        self.assertEqual(fence.revision, 2)

        res, _, fence, _ = await self._run_fenced(
            package_id="plain_pkg", action="assemble_episode", inputs={}, worker=worker,
            ledger={"mergedFile": "/movie.mp4"},
        )
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.snapshot["error"]["code"], "EPISODE_OUTCOME_UNCONFIRMED")
        self.assertEqual(fence.revision, 2)

        empty = ExtensionRegistry((ExtensionContract(package_ids=("empty_policy_pkg",), user_state=True),))
        res, _, fence, _ = await self._run_fenced(
            package_id="empty_policy_pkg", action="assemble_episode", inputs={}, worker=worker,
            ledger={"mergedFile": "/movie.mp4"}, extensions=empty,
        )
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.snapshot["error"]["code"], "EPISODE_OUTCOME_UNCONFIRMED")
        self.assertEqual(fence.revision, 2)

    async def test_drama_three_action_ledger_proofs_succeed(self) -> None:
        cases = [
            (
                "select_take",
                {"action": "select_take", "segment": "S1", "take_id": "second"},
                {"segments": {"S1": {"activeTakeId": "second"}}},
                {"outputs": {}},
            ),
            (
                "produce_segment",
                {"action": "run_segment", "segment": "S1"},
                {"segments": {"S1": {"takes": [{
                    "takeId": "t-new", "packageRunId": self.RUN_ID, "status": "completed",
                    "files": [{"url": "/new.mp4", "kind": "video"}],
                }]}}},
                {"outputs": {}},
            ),
            (
                "assemble_episode",
                {"action": "assemble_episode"},
                {"mergedFile": "/movie.mp4"},
                {"outputs": {"file": "/movie.mp4"}},
            ),
        ]
        for action, inputs, ledger, result in cases:
            with self.subTest(action=action):
                async def worker(cb, value=ledger, outcome=result):
                    await cb.store_set(self.SHARD, {"key": self.KEY, **value}, {"expectedRevision": 1})
                    return outcome

                res, _, fence, _ = await self._run_fenced(
                    package_id="drama_studio", action=action, inputs=inputs, worker=worker, ledger={"old": True},
                )
                self.assertEqual(res.status, "completed", res.snapshot.get("error"))
                self.assertEqual(fence.revision, 2)

    async def test_drama_proof_rejects_action_specific_ledger_mismatches_after_revision_advance(self) -> None:
        cases = [
            (
                "select_take",
                {"action": "select_take", "segment": "S1", "take_id": "second"},
                {"segments": {"S1": {"activeTakeId": "first"}}},
                {"outputs": {}},
            ),
            (
                "produce_segment",
                {"action": "run_segment", "segment": "S1"},
                {"segments": {"S1": {"takes": [{
                    "takeId": "t1", "packageRunId": "other-run", "status": "completed",
                    "files": [{"url": "/a.mp4"}],
                }]}}},
                {"outputs": {}},
            ),
            (
                "produce_segment",
                {"action": "run_segment", "segment": "S1"},
                {"segments": {"S1": {"takes": [{
                    "takeId": "t1", "packageRunId": self.RUN_ID, "status": "failed",
                    "files": [{"url": "/a.mp4"}],
                }]}}},
                {"outputs": {}},
            ),
            (
                "produce_segment",
                {"action": "run_segment", "segment": "S1"},
                {"segments": {"S1": {"takes": [{
                    "takeId": "t1", "packageRunId": self.RUN_ID, "status": "completed", "files": [],
                }]}}},
                {"outputs": {}},
            ),
            (
                "assemble_episode",
                {"action": "assemble_episode"},
                {"mergedFile": "/saved.mp4"},
                {"outputs": {"file": "/returned.mp4"}, "mergedFile": "/returned.mp4"},
            ),
        ]
        for index, (action, inputs, ledger, result) in enumerate(cases):
            with self.subTest(action=action, case=index):
                async def worker(cb, value=ledger, outcome=result):
                    await cb.store_set(self.SHARD, {"key": self.KEY, **value}, {"expectedRevision": 1})
                    return outcome

                res, _, fence, _ = await self._run_fenced(
                    package_id="drama_studio", action=action, inputs=inputs, worker=worker, ledger={"old": True},
                )
                self.assertEqual(res.status, "failed", res.snapshot)
                self.assertEqual(res.snapshot["error"]["code"], "EPISODE_OUTCOME_UNCONFIRMED")
                self.assertEqual(fence.revision, 2)

    async def test_drama_proof_rejects_unknown_actions_and_missing_fields(self) -> None:
        cases = [
            ("delete_series", "delete_series", {"action": "assemble_episode"}, {"mergedFile": "/movie.mp4"},
             {"outputs": {"file": "/movie.mp4"}}),
            ("", "", {"action": "assemble_episode"}, {"mergedFile": "/movie.mp4"},
             {"outputs": {"file": "/movie.mp4"}}),
            ("missing_key", "missing_key", {"action": "assemble_episode"}, {"mergedFile": "/movie.mp4"},
             {"outputs": {"file": "/movie.mp4"}}),
            ("select_take", "select_take", {"action": "select_take", "segment": "S1", "take_id": ""},
             {"segments": {"S1": {"activeTakeId": ""}}}, {"outputs": {}}),
            ("select_missing_take", "select_take", {"action": "select_take", "segment": "S1"},
             {"segments": {"S1": {}}}, {"outputs": {}}),
            ("produce_missing_segment", "produce_segment", {"action": "run_segment"},
             {"segments": {"S1": {"takes": [{
                 "packageRunId": self.RUN_ID, "status": "completed", "files": [{"url": "/a.mp4"}],
             }]}}}, {"outputs": {}}),
        ]
        for label, action, inputs, ledger, result in cases:
            with self.subTest(case=label):
                async def worker(cb, value=ledger, outcome=result):
                    await cb.store_set(self.SHARD, {"key": self.KEY, **value}, {"expectedRevision": 1})
                    return outcome

                audit = {"episodeRef": "ep_ref", "actorUserId": "admin1"}
                if action != "missing_key":
                    audit["action"] = action
                res, _, fence, _ = await self._run_fenced(
                    package_id="drama_studio", action=action, inputs=inputs, worker=worker,
                    ledger={"old": True}, operator_audit=audit,
                )
                self.assertEqual(res.status, "failed", res.snapshot)
                self.assertEqual(res.snapshot["error"]["code"], "EPISODE_OUTCOME_UNCONFIRMED")
                self.assertEqual(fence.revision, 2)

    async def test_drama_assemble_rejects_unknown_result_shapes(self) -> None:
        shapes = [
            {"outputs": {"file": "/other.mp4"}},
            {"outputs": {}},
            {"outputs": {"file": ""}},
            {"outputs": {"file": 123}},
            {"outputs": "not-a-dict"},
            {"file": "/movie.mp4"},
        ]
        for result in shapes:
            with self.subTest(result=result):
                async def worker(cb, outcome=result):
                    await cb.store_set(self.SHARD, {"key": self.KEY, "mergedFile": "/movie.mp4"},
                                       {"expectedRevision": 1})
                    return outcome

                res, _, fence, _ = await self._run_fenced(
                    package_id="drama_studio", action="assemble_episode", inputs={}, worker=worker,
                    ledger={"old": True},
                )
                self.assertEqual(res.status, "failed", res.snapshot)
                self.assertEqual(res.snapshot["error"]["code"], "EPISODE_OUTCOME_UNCONFIRMED")
                self.assertEqual(fence.revision, 2)

        async def non_object_worker(cb):
            await cb.store_set(self.SHARD, {"key": self.KEY, "mergedFile": "/movie.mp4"}, {"expectedRevision": 1})
            return ["unknown-result-shape"]

        res, _, fence, _ = await self._run_fenced(
            package_id="drama_studio", action="assemble_episode", inputs={}, worker=non_object_worker,
            ledger={"old": True},
        )
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.snapshot["error"]["code"], "PACKAGE_OUTPUT_INVALID")
        self.assertEqual(fence.revision, 2)

    async def test_fence_revision_mismatch_is_rejected_before_outcome_proof(self) -> None:
        async def worker(cb):
            await cb.store_get(self.SHARD)
            return {"outputs": {"file": "/movie.mp4"}}

        res, _, fence, _ = await self._run_fenced(
            package_id="drama_studio", action="assemble_episode", inputs={}, worker=worker,
            ledger={"mergedFile": "/movie.mp4"}, bump_seed=True,
        )
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.snapshot["error"]["code"], "EPISODE_REVISION_CHANGED")
        self.assertEqual(fence.revision, 1)

    async def test_drama_movie_result_with_storage_conflict_and_unchanged_revision_is_not_success(self) -> None:
        async def conflict_worker(cb):
            from backend.core.errors import ApiError

            try:
                await cb.store_set(self.SHARD, {"key": self.KEY, "mergedFile": "/new.mp4"}, {"expectedRevision": 99})
            except ApiError:
                pass
            return {"outputs": {"file": "/movie.mp4"}, "mergedFile": "/movie.mp4"}

        # The old ledger already contains the returned movie path, so the callback alone would
        # confirm; only the platform revision-advance gate can reject this conflicting save.
        res, _, fence, _ = await self._run_fenced(
            package_id="drama_studio", action="assemble_episode", inputs={}, worker=conflict_worker,
            ledger={"mergedFile": "/movie.mp4"},
        )
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.snapshot["error"]["code"], "EPISODE_OUTCOME_UNCONFIRMED")
        self.assertEqual(fence.revision, 1)


class RuntimeContractBehaviorTests(unittest.IsolatedAsyncioTestCase):
    def _runtime(self, extensions=None, tmp: Path | None = None):
        from backend.domains.packages.runtime import PackageRuntime

        if tmp is None:
            t = tempfile.TemporaryDirectory()
            self.addCleanup(t.cleanup)
            tmp = Path(t.name)
        repo = _RecordingRepo()
        rt = PackageRuntime(None, None, None, repo, data_dir=tmp, extensions=extensions)
        return rt, repo

    async def test_save_asset_gate_by_contract(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        reg = ExtensionRegistry((ExtensionContract(package_ids=("asset_pkg",), asset_save=True),))
        rt, _ = self._runtime(extensions=reg)

        async def fake_source(run_id, execution):
            raise ApiError(404, "REACHED_SOURCE", "reached source")

        rt._source_run = fake_source
        for pkg_id, should_pass_gate in (
            ("asset_pkg", True), ("drama_studio", False), ("drama_episode", False), ("story_video", False), ("other", False),
        ):
            execution = PackageExecution(pkg_id, "run1", None, "u1")
            with self.assertRaises(ApiError) as ctx:
                await rt.save_asset({"source": {"runId": "r1", "outputKey": "k"}}, None, execution)
            if should_pass_gate:
                self.assertEqual(ctx.exception.code, "REACHED_SOURCE")
            else:
                self.assertEqual(ctx.exception.code, "INVALID_ASSET_REFERENCE")
        rt_def, _ = self._runtime()
        rt_def._source_run = fake_source
        for pkg_id in ("drama_studio", "drama_episode", "story_video"):
            with self.assertRaises(ApiError) as ctx:
                await rt_def.save_asset(
                    {"source": {"runId": "r1", "outputKey": "k"}}, None, PackageExecution(pkg_id, "run1", None, "u1")
                )
            self.assertEqual(ctx.exception.code, "REACHED_SOURCE", pkg_id)

    async def test_write_export_dispatch_matrix(self) -> None:
        from dataclasses import replace

        from backend.domains.packages.extensions import get_default_extension_registry
        from backend.domains.packages.extensions.contract import ExtensionRegistry

        calls = []

        def make_handler(tag):
            async def _handler(plan, execution):
                calls.append((tag, execution.package_id))
                return {"via": tag}
            return _handler

        async def story_handler(runtime, plan, execution):
            return await make_handler("story-video")(plan, execution)

        default_reg = get_default_extension_registry()
        story_base = default_reg.for_package("story_video")
        other_contracts = [c for c in default_reg.contracts() if "story_video" not in c.package_ids]
        reg = ExtensionRegistry((*other_contracts, replace(story_base, export_handlers={"story-video": story_handler})))
        rt, repo = self._runtime(extensions=reg)

        rt._compose_episode = make_handler("episode-video")
        rt._extract_video_keyframes = make_handler("video-keyframes")
        rt._split_storyboard_panels = make_handler("split-storyboard-panels")
        rt._concat_segment_clips = make_handler("concat-segment-clips")

        repo.runs["prun1"] = StoredPackageRun(
            package_run_id="prun1", package_id="story_video", owner_user_id="u1", status="running",
            max_reserved_credits=0, settled_credits=0, revision=1, snapshot={}, created_at="t", updated_at="t",
        )

        async def fake_export_source(source, kind, execution):
            return b"img-bytes", ".png"

        rt._export_source = fake_export_source

        with tempfile.TemporaryDirectory() as tmp:
            rt._export_root = Path(tmp)

            for pid in ("drama_studio", "drama_episode"):
                ex = PackageExecution(pid, "prun1", None, "u1")
                for kind, tag in (
                    ("episode-video", "episode-video"),
                    ("video-keyframes", "video-keyframes"),
                    ("split-storyboard-panels", "split-storyboard-panels"),
                    ("concat-segment-clips", "concat-segment-clips"),
                ):
                    out = await rt.write_export({"kind": kind}, ex)
                    self.assertEqual(out, {"via": tag})
                for kind in ("story-video", "story-timeline", "unknown"):
                    with self.assertRaises(ApiError) as ctx:
                        await rt.write_export({"kind": kind}, ex)
                    self.assertEqual(ctx.exception.code, "INVALID_EXPORT_PLAN")

            ex_story = PackageExecution("story_video", "prun1", None, "u1")
            out = await rt.write_export({"kind": "story-video"}, ex_story)
            self.assertEqual(out, {"via": "story-video"})
            for kind in ("episode-video", "video-keyframes", "split-storyboard-panels", "concat-segment-clips", "nope"):
                with self.assertRaises(ApiError) as ctx:
                    await rt.write_export({"kind": kind}, ex_story)
                self.assertEqual(ctx.exception.code, "INVALID_EXPORT_PLAN")

            tl = await rt.write_export({"kind": "story-timeline", "images": ["img"], "srt": "s", "fcpxml": "x"}, ex_story)
            self.assertIn("/api/v1/self/packages/story_video/runs/prun1/export", tl["bundle"]["path"])

            ex_other = PackageExecution("other_pkg", "prun1", None, "u1")
            for kind in ("episode-video", "story-video", "story-timeline"):
                with self.assertRaises(ApiError) as ctx:
                    await rt.write_export({"kind": kind}, ex_other)
                self.assertEqual(ctx.exception.code, "INVALID_EXPORT_PLAN")

            with self.assertRaises(ApiError) as ctx:
                await rt.write_export(None, ex_story)  # type: ignore[arg-type]
            self.assertEqual(ctx.exception.code, "INVALID_EXPORT_PLAN")
            with self.assertRaises(ApiError) as ctx:
                await rt.write_export({"kind": "story-timeline"}, PackageExecution("story_video", None, None, "u1"))
            self.assertEqual(ctx.exception.code, "INVALID_EXPORT_PLAN")

    async def test_write_export_unmapped_contract_kind_rejected(self) -> None:
        from backend.domains.packages.extensions.contract import ExtensionContract, ExtensionRegistry

        reg = ExtensionRegistry((
            ExtensionContract(
                package_ids=("custom_export_pkg",),
                export_kinds=("brand-new-kind", "story-timeline"),
            ),
        ))
        rt, repo = self._runtime(extensions=reg)
        repo.runs["prun_custom"] = StoredPackageRun(
            package_run_id="prun_custom", package_id="custom_export_pkg", owner_user_id="u1", status="running",
            max_reserved_credits=0, settled_credits=0, revision=1, snapshot={}, created_at="t", updated_at="t",
        )

        async def fake_export_source(source, kind, execution):
            return b"img-bytes", ".png"

        rt._export_source = fake_export_source
        ex = PackageExecution("custom_export_pkg", "prun_custom", None, "u1")
        with self.assertRaises(ApiError) as ctx:
            await rt.write_export(
                {
                    "kind": "brand-new-kind",
                    "images": [{"runId": "r1", "outputKey": "k"}],
                    "srt": "1\n00:00:00,000 --> 00:00:01,000\nhi\n",
                    "fcpxml": "<fcpxml/>",
                },
                ex,
            )
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(ctx.exception.code, "INVALID_EXPORT_PLAN")

        tl = await rt.write_export(
            {"kind": "story-timeline", "images": [{"runId": "r1", "outputKey": "k"}], "srt": "s", "fcpxml": "<fcpxml/>"},
            ex,
        )
        self.assertIn("/api/v1/self/packages/custom_export_pkg/runs/prun_custom/export", tl["bundle"]["path"])

    async def test_read_export_three_branches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rt, repo = self._runtime(tmp=Path(tmp))
            export_base = Path(tmp) / "package-exports"
            pr = Principal(user_id="u1", username="u", role="user", enabled=True)
            run_by_pkg = {
                "drama_studio": "prun_studio",
                "drama_episode": "prun_episode",
                "story_video": "prun_story",
                "other_pkg": "prun_other",
            }
            for pkg_id, run_id in run_by_pkg.items():
                repo.runs[run_id] = StoredPackageRun(
                    package_run_id=run_id, package_id=pkg_id, owner_user_id="u1", status="completed",
                    max_reserved_credits=0, settled_credits=0, revision=1, snapshot={}, created_at="t", updated_at="t",
                )
                run_dir = export_base / run_id
                run_dir.mkdir(parents=True)
                (run_dir / "story-edit-package.zip").write_bytes(b"zip-bytes")
            for pkg_id in ("drama_studio", "drama_episode"):
                (export_base / run_by_pkg[pkg_id] / "episode.mp4").write_bytes(b"ep-video-bytes")
            (export_base / run_by_pkg["story_video"] / "story.mp4").write_bytes(b"story-video-bytes")

            for pkg_id in ("drama_studio", "drama_episode", "story_video"):
                res = await rt.read_export(pkg_id, run_by_pkg[pkg_id], pr)
                self.assertEqual(res.media_type, "video/mp4", pkg_id)

            (export_base / run_by_pkg["story_video"] / "story.mp4").unlink()
            res = await rt.read_export("story_video", run_by_pkg["story_video"], pr)
            self.assertEqual(res.media_type, "application/zip")

            # story-edit-package.zip is still present; strict drama contracts must 404 on missing mp4.
            (export_base / run_by_pkg["drama_studio"] / "episode.mp4").unlink()
            (export_base / run_by_pkg["drama_episode"] / "episode.mp4").unlink()
            for pkg_id in ("drama_studio", "drama_episode"):
                run_id = run_by_pkg[pkg_id]
                with self.assertRaises(ApiError) as ctx:
                    await rt.read_export(pkg_id, run_id, pr)
                self.assertEqual(ctx.exception.status_code, 404, pkg_id)
                self.assertEqual(ctx.exception.code, "OBJECT_NOT_FOUND", pkg_id)

            res = await rt.read_export("other_pkg", run_by_pkg["other_pkg"], pr)
            self.assertEqual(res.media_type, "application/zip")


class CreationFenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_commit_uses_configured_package_id_and_rejects_empty(self) -> None:
        from backend.domains.packages.creation_fence import CreationFence

        async def reauth():
            return Principal(user_id="u1", username="u", role="user", enabled=True)

        recorded = []

        class FakeRepo:
            async def create_private_ledger(self, package_id, **kwargs):
                recorded.append(package_id)
                return package_id

        for pid in ("custom_ledger_pkg", "", "drama_episode"):
            fence = CreationFence(
                owner_id="u1", action="create_series", series="S", episode_no=None,
                shard="s1", series_shard="series_S", index_revision=0, index_value=None,
                series_revision=0, series_value=None, reauthorize=reauth, package_id=pid,
            )
            fence._staged["s1"] = (1, {"series": "S", "series_bible": "bible"})
            fence._staged["episode-state"] = (1, {"series": {"S": {"series": "S"}}, "seriesList": ["S"], "episodes": {}})
            if not pid:
                with self.assertRaises(ValueError):
                    await fence.commit(FakeRepo(), "run1", {"series_bible": "bible"}, {"action": "create_series"}, {})
            else:
                out = await fence.commit(FakeRepo(), "run1", {"series_bible": "bible"}, {"action": "create_series"}, {})
                self.assertEqual(out, pid)
        self.assertEqual(recorded, ["custom_ledger_pkg", "drama_episode"])

    def test_creation_fence_default_package_id_empty(self) -> None:
        from backend.domains.packages.creation_fence import CreationFence

        async def reauth():
            return Principal(user_id="u1", username="u", role="user", enabled=True)

        fence = CreationFence(
            owner_id="u1", action="create_series", series="S", episode_no=None,
            shard="s1", series_shard="series_S", index_revision=0, index_value=None,
            series_revision=0, series_value=None, reauthorize=reauth,
        )
        self.assertEqual(fence.package_id, "")

    def test_drama_creation_descriptor_rejects_unknown_action(self) -> None:
        from backend.domains.packages.creation_fence import CreationFence

        async def reauth():
            return Principal(user_id="u1", username="u", role="user", enabled=True)

        fence = CreationFence(
            owner_id="u1", action="delete_series", series="S", episode_no=None,
            shard="s1", series_shard="series_S", index_revision=0, index_value=None,
            series_revision=0, series_value=None, reauthorize=reauth, package_id="drama_studio",
        )
        with self.assertRaises(ApiError) as ctx:
            fence.authorization_descriptor()
        self.assertEqual((ctx.exception.status_code, ctx.exception.code), (403, "EPISODE_SCOPE_REQUIRED"))


if __name__ == "__main__":
    unittest.main()
