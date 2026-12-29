"""Archive protocol equivalence, provider boundaries and real CPU-only runner checks."""
from __future__ import annotations

import ast
import asyncio
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID

from backend.core.errors import ApiError
from backend.engine.providers import comfyui, core, video_postproc

ROOT = Path(__file__).resolve().parents[1]
RUN_ID = UUID("11111111-2222-3333-4444-555555555555")


class MediaProtocolTests(unittest.TestCase):
    def test_exact_protocol_equivalence_and_order(self):
        helper = importlib.import_module("backend.engine.archived_media")
        for kind in ("image", "video", "audio"):
            for run_id in (RUN_ID, "run-中文"):
                for filenames in ([], ["first.png"], ["second.mp4", "first.png", "second.mp4"], ["空 格.wav"]):
                    with self.subTest(kind=kind, run_id=run_id, filenames=filenames):
                        expected = {
                            "kind": "media", "__zaneRuntime": "media", "mediaKind": kind,
                            "items": [
                                {"id": filename, "kind": kind,
                                 "locator": {"type": "url", "value": f"/api/v1/runs/{run_id}/media/{filename}"},
                                 "filename": filename}
                                for filename in filenames
                            ],
                        }
                        for actual in (helper.media_collection(kind, filenames, run_id),
                                       core._media_collection(kind, filenames, run_id),
                                       comfyui._media_collection(kind, filenames, run_id)):
                            self.assertEqual(actual, expected)
                            self.assertEqual(json.dumps(actual, ensure_ascii=False), json.dumps(expected, ensure_ascii=False))
                        if len(filenames) == 1:
                            self.assertEqual(core._media_value(kind, filenames[0], run_id), expected)
                            if kind == "video":
                                self.assertEqual(video_postproc._video_media_value(filenames[0], run_id), expected)

    def test_result_is_fresh_and_does_not_mutate_filenames(self):
        helper = importlib.import_module("backend.engine.archived_media")
        filenames = ["source.mp4"]
        first = helper.media_collection("video", filenames, RUN_ID)
        first["items"][0]["locator"]["value"] = "changed"
        first["items"].append({})
        second = helper.media_collection("video", filenames, RUN_ID)
        self.assertEqual(filenames, ["source.mp4"])
        self.assertEqual(len(second["items"]), 1)
        self.assertEqual(second["items"][0]["locator"]["value"], f"/api/v1/runs/{RUN_ID}/media/source.mp4")


class ArchivedInputTests(unittest.TestCase):
    def test_valid_input_shapes_match_tela_entry(self):
        helper = importlib.import_module("backend.engine.archived_media")
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary) / str(RUN_ID)
            upload = run_dir / "inputs/files/upload.png"
            output = run_dir / "outputs/media/result.png"
            for target in (upload, output):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"test")
            cases = [
                (None, []), ("", []), ([], []), ({"items": []}, []),
                (str(upload), [upload.resolve()]),
                ({"path": str(upload)}, [upload.resolve()]),
                ({"url": str(output)}, [output.resolve()]),
                ({"kind": "image", "locator": {"type": "path", "value": str(upload)}}, [upload.resolve()]),
                ({"mediaKind": "image", "locator": {"type": "url", "value": f"/api/v1/runs/{RUN_ID}/media/result.png"}}, [output.resolve()]),
                ({"items": [{"locator": {"type": "url", "value": f"/api/workflows/runs/{RUN_ID}/media/result.png"}}]}, [output.resolve()]),
                ([str(output), str(upload), str(output)], [output.resolve(), upload.resolve(), output.resolve()]),
                (f"/api/v1/runs/{RUN_ID}/media/result.png", [output.resolve()]),
                (f"/api/v1/self/runs/{RUN_ID}/media/result.png", [output.resolve()]),
                (f"http://127.0.0.1:8799/api/v1/runs/{RUN_ID}/media/result.png", [output.resolve()]),
                ({"url": f"/api/v1/runs/{RUN_ID}/media/result.png"}, [output.resolve()]),
                ([helper.media_collection("image", ["result.png"], RUN_ID)], [output.resolve()]),
            ]
            for value, expected in cases:
                with self.subTest(value=value):
                    self.assertEqual(helper.resolve_media_files(value, kind="image", run_dir=run_dir, max_items=3), expected)
                    self.assertEqual(core.TelaProvider._resolve_media_files(value, kind="image", run_dir=run_dir, max_items=3), expected)

    def test_invalid_inputs_preserve_error_code_status_and_message(self):
        helper = importlib.import_module("backend.engine.archived_media")
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary) / str(RUN_ID)
            outside = Path(temporary) / "other.png"
            outside.write_bytes(b"test")
            invalid = "Tela image 需要本次运行已归档的 image 媒体"
            escaped = "Tela image 媒体不在本次运行归档目录内"
            cases = [
                (["missing", "missing"], 1, "Tela image 媒体数量超限"),
                ("relative.png", 1, invalid), (str(outside), 1, escaped),
                (str(run_dir / "outputs/media/missing.png"), 1, escaped),
                (str(run_dir / "outputs/media"), 1, escaped),
                ({"kind": "video", "path": str(outside)}, 1, invalid),
                ({"locator": {"type": "url", "value": "/api/v1/runs/other/media/result.png"}}, 1, invalid),
                ({"locator": {"type": "url", "value": f"/api/v1/runs/{RUN_ID}/media/../other.png"}}, 1, invalid),
                ({"locator": {"type": "url", "value": "https://example.test/media.png"}}, 1, invalid),
                ({"locator": {"type": "path", "value": str(run_dir / "outputs/media/../../../other.png")}}, 1, escaped),
                ({"items": "not-list"}, 1, invalid), (42, 1, invalid),
            ]
            for value, max_items, message in cases:
                for resolve in (helper.resolve_media_files, core.TelaProvider._resolve_media_files):
                    with self.subTest(value=value, resolve=resolve):
                        with self.assertRaises(ApiError) as raised:
                            resolve(value, kind="image", run_dir=run_dir, max_items=max_items)
                        self.assertEqual((raised.exception.status_code, raised.exception.code, raised.exception.message),
                                         (400, "TELA_INVALID_INPUT", message))

    def test_symlink_escape_is_rejected(self):
        helper = importlib.import_module("backend.engine.archived_media")
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary) / str(RUN_ID)
            outside = Path(temporary) / "outside.png"
            outside.write_bytes(b"test")
            link = run_dir / "inputs/files/link.png"
            link.parent.mkdir(parents=True)
            try:
                link.symlink_to(outside)
            except OSError as error:
                self.skipTest(f"Host does not permit symlinks: {error}")
            with self.assertRaises(ApiError) as raised:
                helper.resolve_media_files(str(link), kind="image", run_dir=run_dir, max_items=1)
            self.assertEqual(raised.exception.code, "TELA_INVALID_INPUT")


class ProviderBoundaryTests(unittest.TestCase):
    def test_video_postproc_has_no_reverse_core_import(self):
        tree = ast.parse((ROOT / "backend/engine/providers/video_postproc.py").read_text(encoding="utf-8"))
        forbidden = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                forbidden.extend(alias.name for alias in node.names if alias.name == "backend.engine.providers.core")
            elif isinstance(node, ast.ImportFrom):
                if node.module == "backend.engine.providers.core" or (node.level == 1 and node.module == "core"):
                    forbidden.append(node.module)
                if node.module in (None, "backend.engine.providers"):
                    forbidden.extend(alias.name for alias in node.names if alias.name == "core")
        self.assertEqual(forbidden, [], "core -> video_postproc must not have a reverse import, including lazy imports")

    def test_video_postproc_has_no_tela_cli_runner(self):
        code = """
import sys
from backend.engine.providers.video_postproc import VideoPostprocessHost
assert not hasattr(VideoPostprocessHost(), '_tela_runner')
assert 'backend.engine.command_runner' not in sys.modules
assert 'backend.engine.providers.core' not in sys.modules
"""
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_llm_and_http_do_not_call_tela_private_media_parser(self):
        for provider in (core.DirectLlmProvider, core.HttpRequestProvider):
            import inspect
            tree = ast.parse(inspect.getsource(provider))
            calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                     and isinstance(node.func.value, ast.Name) and node.func.value.id == "TelaProvider"
                     and node.func.attr == "_resolve_media_files"]
            self.assertEqual(calls, [], provider.__name__)

    def test_provider_registry_assembly_in_both_import_orders(self):
        for first in ("core", "video_postproc"):
            code = f"""
import importlib
importlib.import_module('backend.engine.providers.{first}')
from backend.engine.providers.core import build_default_provider_registry
registry = build_default_provider_registry()
for capability in ('core.llm', 'core.http_request', 'core.tela', 'core.comfyui', 'core.code'):
    assert registry.get(capability).capability_id == capability
"""
            result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)


class TelaRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_child_preserves_environment_allowlist_and_stderr_bound(self):
        runner = importlib.import_module("backend.engine.command_runner").run_tela_command
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {
            "ZANE_ADMIN_TOKEN": "not-for-child", "DATABASE_URL": "not-for-child", "HTTPS_PROXY": "not-for-child",
            "CUDA_HOME": "not-for-child", "TELA_MODELS": "overridden", "LANG": "C",
        }):
            code = "import json,os,sys; print(json.dumps(dict(os.environ))); sys.stderr.write('x'*9000); sys.exit(7)"
            status, stdout, stderr = await runner([sys.executable, "-I", "-c", code], cwd=Path(temporary),
                                                  timeout_seconds=10, cancel_event=asyncio.Event())
            self.assertEqual(status, 7)
            child_env = json.loads(stdout)
            self.assertEqual(child_env["TELA_MODELS"], temporary)
            self.assertEqual(child_env["LANG"], "C")
            for key in ("ZANE_ADMIN_TOKEN", "DATABASE_URL", "HTTPS_PROXY", "CUDA_HOME"):
                self.assertNotIn(key, child_env)
            self.assertEqual(stderr, b"x" * 8192)

    async def test_real_child_timeout_and_cancellation_preserve_errors(self):
        runner = importlib.import_module("backend.engine.command_runner").run_tela_command
        for cancelled, expected in ((False, (504, "TELA_PROCESS_TIMEOUT", "Tela CLI 执行超时")),
                                    (True, (409, "RUN_CANCELLED", "Tela 任务已取消"))):
            with self.subTest(cancelled=cancelled), tempfile.TemporaryDirectory() as temporary:
                event = asyncio.Event()
                if cancelled:
                    event.set()
                with self.assertRaises(ApiError) as raised:
                    await runner([sys.executable, "-I", "-c", "import time; time.sleep(30)"], cwd=Path(temporary),
                                 timeout_seconds=0.2, cancel_event=event)
                self.assertEqual((raised.exception.status_code, raised.exception.code, raised.exception.message), expected)


if __name__ == "__main__":
    unittest.main()
