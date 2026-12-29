from __future__ import annotations

import asyncio
import contextlib
import ctypes
import hashlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path
from types import SimpleNamespace
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import quote, urlencode

from backend.core.errors import ApiError
from backend.core.security import Principal
from backend.domains.packages.editing_plan import editing_plan_sha256
from backend.domains.packages.repo import MemoryPackageRepo
from backend.domains.packages.runtime import PackageRuntime
from backend.domains.packages.service import PackageExecution


def pid_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x1000, 0, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_uint32()
        return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
    finally:
        kernel.CloseHandle(handle)


class SlowSourceReader:
    def __init__(self, stream, started: threading.Event, closed: threading.Event, reads: list[int]) -> None:
        self.stream = stream
        self.started = started
        self.closed = closed
        self.reads = reads

    def __enter__(self):
        self.stream.__enter__()
        return self

    def __exit__(self, *args):
        try:
            return self.stream.__exit__(*args)
        finally:
            self.closed.set()

    def read(self, size: int) -> bytes:
        self.started.set()
        self.reads.append(size)
        time.sleep(0.04)
        return self.stream.read(min(size, 64 * 1024))


class ConcatBackendTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.trace = self.root / "peer.jsonl"
        self.owner = Principal("concat-owner", "Owner", "user", True, package_ids=("drama_studio",))
        self.execution = PackageExecution("drama_studio", "concat-run", self.owner, self.owner.user_id)
        repo = MemoryPackageRepo()
        parent = SimpleNamespace(package_id="drama_studio", owner_user_id=self.owner.user_id)
        lookup = mock.patch.object(repo, "get_package_run", mock.AsyncMock(return_value=parent))
        lookup.start()
        self.addCleanup(lookup.stop)
        self.sources = self.root / "runs" / "source-run" / "outputs" / "media"
        self.sources.mkdir(parents=True)
        self.source_one = self.sources / "one.mp4"
        self.source_two = self.sources / "two.mp4"
        self.source_one.write_bytes(b"\x00\x00\x00\x18ftypmp42source-one")
        self.source_two.write_bytes(b"\x00\x00\x00\x18ftypmp42source-two")
        self.urls = [f"/api/v1/runs/source-run/media/{quote(path.name)}" for path in (self.source_one, self.source_two)]
        child = SimpleNamespace(
            runId="source-run", status="completed", ownerUserId=self.owner.user_id, packageRunId="source-parent",
            outputs=[{"key": "result", "value": {"result": {"__zaneRuntime": "media", "mediaKind": "video", "items": [
                {"kind": "video", "locator": {"type": "url", "value": url}} for url in self.urls
            ]}}}], workflow={"steps": [{"id": "result", "outputs": []}]}, steps=[],
        )
        self.runtime = PackageRuntime(None, SimpleNamespace(get_run=mock.AsyncMock(return_value=child)), None, repo, data_dir=self.root)
        self.ffmpeg_calls: list[list[str]] = []
        self.qc_calls: list[list[str]] = []
        self.qc_stderr = ""
        self.probe_calls: list[Path] = []
        self.probe_overrides: dict[str, dict] = {}
        self.output_probe: dict | None = None
        self.peer_duration = 4.0
        for name in ("_ffmpeg_path", "_ffprobe_path"):
            patcher = mock.patch.object(self.runtime, name, mock.AsyncMock(return_value=name[1:7]))
            patcher.start()
            self.addCleanup(patcher.stop)
        process = mock.patch("backend.domains.packages.runtime.run_process", side_effect=self.fake_process)
        process.start()
        self.addCleanup(process.stop)
        episode_process = mock.patch(
            "backend.domains.packages.episode_video_export.run_process", side_effect=self.fake_process,
        )
        episode_process.start()
        self.addCleanup(episode_process.stop)
        materialize = mock.patch.object(self.runtime, "_materialize_story_media", side_effect=self.fake_materialize)
        materialize.start()
        self.addCleanup(materialize.stop)
        self.target = self.runtime._export_path(self.execution.package_run_id, "episode.mp4")

    def command(self, mode: str = "done", *, delay: float = 0, child: bool = False) -> str:
        command = [sys.executable, str(Path(__file__).parent / "fixtures" / "fake_concat_mcp.py"),
                   "--trace", str(self.trace), "--mode", mode, "--delay", str(delay),
                   "--media-duration", str(self.peer_duration)]
        if child:
            command.append("--spawn-child")
        return json.dumps(command)

    def plan(self, **changes) -> dict:
        return {"kind": "episode-video", "title": "Concat test", "exportBackend": "concat",
                "audioLimiter": False, "segments": [{"runId": "source-run", "files": list(self.urls)}], **changes}

    def probe(self, path: Path) -> dict:
        if path.parent.name == "concat":
            if self.output_probe is not None:
                return self.output_probe
            document = path.parent / "document.json"
            if document.is_file():
                timeline = json.loads(document.read_bytes())
                duration = sum(
                    float(clip.get("duration", 0)) for clip in timeline.get("clips", [])
                    if isinstance(clip, dict) and clip.get("kind", "video") == "video"
                )
                if duration > 0:
                    return {
                        "format": {"duration": str(duration)},
                        "streams": [{"index": 0, "codec_type": "video", "width": 720, "height": 1280,
                                     "avg_frame_rate": "24/1", "r_frame_rate": "24/1"},
                                    {"index": 1, "codec_type": "audio", "codec_name": "aac"}],
                    }
            return {
                "format": {"duration": "8.0"},
                "streams": [{"index": 0, "codec_type": "video", "width": 720, "height": 1280,
                             "avg_frame_rate": "24/1", "r_frame_rate": "24/1"},
                            {"index": 1, "codec_type": "audio", "codec_name": "aac"}],
            }
        return self.probe_overrides.get(path.name) or {
            "format": {"duration": "4.0"},
            "streams": [{"index": 0, "codec_type": "video", "width": 720, "height": 1280,
                         "avg_frame_rate": "24/1", "r_frame_rate": "24/1"},
                        {"index": 1, "codec_type": "audio", "codec_name": "aac"}],
        }
    async def fake_process(self, command, **_kwargs):
        if "ffprob" in Path(command[0]).name:
            path = Path(command[-1])
            self.probe_calls.append(path)
            if "-show_entries" in command:
                return 0, b"4.0\n", b""
            return 0, json.dumps(self.probe(path)).encode(), b""
        if any("blackdetect" in part for part in command):
            self.qc_calls.append(command)
            return 0, b"", self.qc_stderr.encode()
        self.ffmpeg_calls.append(command)
        output = Path(command[-1])
        if str(output) != "-":
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"\x00\x00\x00\x18ftypmp42FFMPEG")
        return 0, b"", b""

    async def fake_materialize(self, _reference, _kind, _execution, directory, name):
        path = directory / f"{name}.wav"
        path.write_bytes(b"audio")
        return path

    async def compose(self, plan: dict | None = None, *, mode: str = "done", execution=None, child: bool = False, delay: float = 0) -> dict:
        with mock.patch.dict(os.environ, {"CONCAT_MCP_COMMAND": self.command(mode, delay=delay, child=child)}):
            return await self.runtime.write_export(plan or self.plan(), execution or self.execution)

    def events(self) -> list[dict]:
        if not self.trace.exists():
            return []
        return [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]

    def require_backend(self) -> None:
        self.assertIsNotNone(importlib.util.find_spec("backend.domains.packages.concat_backend"), "Concat host backend is not implemented")

    async def wait_event(self, event: str) -> None:
        async def wait() -> None:
            while not any(item["event"] == event for item in self.events()):
                await asyncio.sleep(0.01)
        await asyncio.wait_for(wait(), 3)

    @contextlib.contextmanager
    def slow_source_copy(self):
        self.source_one.write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(1024 * 1024))
        started = threading.Event()
        closed = threading.Event()
        reads: list[int] = []
        original_open = Path.open

        def open_file(path, mode="r", *args, **kwargs):
            stream = original_open(path, mode, *args, **kwargs)
            if path == self.source_one and mode == "rb":
                return SlowSourceReader(stream, started, closed, reads)
            return stream

        with mock.patch.object(Path, "open", open_file):
            yield started, closed, reads

    async def wait_copy_started(self, started: threading.Event) -> None:
        async def wait() -> None:
            while not started.is_set():
                await asyncio.sleep(0.005)
        await asyncio.wait_for(wait(), 3)

    async def assert_clean(self) -> None:
        self.assertEqual(list(self.runtime._export_root.rglob(".concat-job-*")), [])
        self.assertEqual(list(self.runtime._export_root.rglob(".concat-backup-*")), [])
        self.assertEqual(list(self.runtime._export_root.rglob("*.tmp")), [])
        self.assertEqual(list(self.runtime._export_root.rglob("*.part")), [])
        pids = {item["pid"] for item in self.events()} | {item["childPid"] for item in self.events() if "childPid" in item}
        for _attempt in range(40):
            if not any(pid_alive(pid) for pid in pids):
                break
            await asyncio.sleep(0.05)
        self.assertFalse(any(pid_alive(pid) for pid in pids), f"leaked process tree: {pids}")

    def previous_export(self, name: str, existing: bool, *, emit: bool):
        execution = PackageExecution("drama_studio", name, self.owner, self.owner.user_id)
        target = self.runtime._export_path(name, "episode.mp4")
        target.parent.mkdir(parents=True)
        snapshots = {"episode.mp4": b"previous-output", "edit_result.json": b"previous-receipt"}
        if emit:
            snapshots["editing_plan_v1.json"] = b"previous-plan"
        if existing:
            for filename, content in snapshots.items():
                (target.parent / filename).write_bytes(content)
            if emit:
                media_dir = target.parent / "editing_media"
                media_dir.mkdir()
                (media_dir / "previous.mp4").write_bytes(b"previous-media")
        self.target = target
        return execution, target, snapshots

    def assert_previous_export(self, target: Path, snapshots: dict[str, bytes], existing: bool, *, emit: bool) -> None:
        for filename, content in snapshots.items():
            if existing:
                self.assertEqual((target.parent / filename).read_bytes(), content)
            else:
                self.assertFalse((target.parent / filename).exists(), filename)
        if emit:
            media_dir = target.parent / "editing_media"
            if existing:
                self.assertEqual({path.name: path.read_bytes() for path in media_dir.iterdir()},
                                 {"previous.mp4": b"previous-media"})
            else:
                self.assertFalse(media_dir.exists())

    async def test_default_plan_uses_concat_and_explicit_ffmpeg_stays_ffmpeg(self) -> None:
        default_plan = self.plan()
        del default_plan["exportBackend"]
        result = await self.compose(default_plan)
        self.assertEqual(result.get("exportBackend"), "concat")
        self.assertEqual(result["mode"], "concat")
        self.assertNotIn("fallbackReason", result)
        self.assertTrue(self.trace.exists())
        self.assertEqual(self.ffmpeg_calls, [])
        receipt = json.loads((self.target.parent / "edit_result.json").read_bytes())
        self.assertEqual(receipt["exportBackend"], "concat")

        self.ffmpeg_calls.clear()
        self.trace.unlink(missing_ok=True)
        self.target.unlink(missing_ok=True)
        (self.target.parent / "edit_result.json").unlink(missing_ok=True)
        plan = self.plan()
        plan["exportBackend"] = "ffmpeg"
        result = await self.compose(plan)
        self.assertEqual(result.get("exportBackend"), "ffmpeg")
        self.assertEqual(result["mode"], "concat_copy")
        self.assertNotIn("fallbackReason", result)
        self.assertFalse(self.trace.exists())
        receipt = self.target.parent / "edit_result.json"
        self.assertEqual(result["editResult"], {"url": result["url"] + "?" + urlencode({"file": receipt.name}),
                                                 "sha256": hashlib.sha256(receipt.read_bytes()).hexdigest()})
        self.assertEqual(json.loads(receipt.read_bytes())["outputSha256"], hashlib.sha256(self.target.read_bytes()).hexdigest())
        self.assertFalse((self.target.parent / "editing_plan_v1.json").exists())
        await self.assert_clean()

    async def test_concat_success_uses_isolated_plan_roots_and_never_composes_ffmpeg(self) -> None:
        with mock.patch.dict(os.environ, {"CONCAT_MCP_ROOTS": str(self.root / "not-allowed")}):
            result = await self.compose()
            self.assertEqual(os.environ["CONCAT_MCP_ROOTS"], str(self.root / "not-allowed"))
        self.assertEqual(result.get("exportBackend"), "concat")
        self.assertEqual(self.ffmpeg_calls, [])
        self.assertNotIn("fallbackReason", result)
        self.assertEqual(self.target.read_bytes(), b"\x00\x00\x00\x18ftypmp42FAKE:" + self.source_one.read_bytes() + b"|" + self.source_two.read_bytes())
        events = self.events()
        created = next(item for item in events if item["event"] == "project_create")
        root = Path(created["root"])
        self.assertEqual(root.parent, self.target.parent)
        self.assertTrue(root.name.startswith(".concat-job-"))
        self.assertEqual(created["arguments"]["location"], str(root))
        self.assertEqual(created["arguments"]["video"], {"width": 720, "height": 1280, "rateNum": 24, "rateDen": 1, "colorSpace": "sdr"})
        self.assertEqual(sum(item["event"] == "media_import" for item in events), 2)
        self.assertEqual(sum(item["event"] == "clips_add_sequence" for item in events), 1)
        self.assertEqual(sum(item["event"] == "export_wait" for item in events), 2)
        receipt_path = self.target.parent / "edit_result.json"
        receipt = json.loads(receipt_path.read_bytes())
        self.assertEqual(result["editResult"]["sha256"], hashlib.sha256(receipt_path.read_bytes()).hexdigest())
        self.assertEqual(receipt["planSchema"], "zane.editing_plan/v1")
        self.assertRegex(receipt["planSha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(receipt["output"], str(self.target.resolve()))
        self.assertEqual(receipt["outputMtime"], self.target.stat().st_mtime)
        self.assertEqual(receipt["outputSha256"], hashlib.sha256(self.target.read_bytes()).hexdigest())
        self.assertEqual(receipt["concatVersion"], "0.2.14")
        self.assertEqual(receipt["concatBuildCommit"], "ef21b1520bb7")
        self.assertIn("ef21b1520bb7", receipt["concatBuildCommitSource"])
        self.assertIn("documentation", receipt["concatBuildCommitSource"])
        self.assertEqual(receipt["exportBackend"], "concat")
        self.assertTrue(receipt["ffprobe"]["streams"])
        self.assertEqual(len(receipt["timelineSnapshot"]["clips"]), 2)
        self.assertTrue(any(path.parent == root / "concat" for path in self.probe_calls))
        self.assertNotIn("editingPlan", result)
        await self.assert_clean()

    async def test_saved_project_is_closed_and_reopened_before_final_timeline_validation(self) -> None:
        result = await self.compose(self.plan(exportBackendFallback=False))
        self.assertEqual(result["exportBackend"], "concat")
        events = [item["event"] for item in self.events()]
        save = events.index("project_save")
        close = events.index("project_close", save)
        reopen = events.index("project_open", close)
        final_read = next(index for index in range(reopen + 1, len(events)) if events[index] == "timeline_read")
        export = events.index("export_start", final_read)
        self.assertLess(save, close)
        self.assertLess(close, reopen)
        self.assertLess(reopen, final_read)
        self.assertLess(final_read, export)
        close_arguments = next(item["arguments"] for item in self.events() if item["event"] == "project_close")
        self.assertIs(close_arguments.get("save"), False)
        self.assertEqual(self.ffmpeg_calls, [])
        await self.assert_clean()

    async def test_fake_peer_rejects_saved_timeline_until_the_project_is_reopened(self) -> None:
        from backend.domains.packages import concat_backend
        job_root = self.target.parent / ".concat-job-reopen-protocol"
        self.target.parent.mkdir(parents=True, exist_ok=True)
        job_root.mkdir()
        project = job_root / "concat"
        project.mkdir()
        client = concat_backend._McpClient(job_root)
        try:
            with mock.patch.dict(os.environ, {"CONCAT_MCP_COMMAND": self.command()}):
                await client.start()
                welcome = await client.request("initialize", {
                    "protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "reopen-test", "version": "1"},
                })
                self.assertEqual(welcome["serverInfo"]["version"], "0.2.14")
                await client.notify("notifications/initialized")
                await client.tool("project_create", {
                    "location": str(job_root), "name": "concat",
                    "video": {"width": 720, "height": 1280, "rateNum": 24, "rateDen": 1, "colorSpace": "sdr"},
                })
                await client.tool("project_save", {"path": str(project)})
                with self.assertRaises(concat_backend.ConcatBackendError) as caught:
                    await client.tool("timeline_read", {"path": str(project)})
                self.assertIn("not_reopened", str(caught.exception))
                await client.tool("project_close", {"path": str(project), "save": False})
                await client.tool("project_open", {"path": str(project)})
                reopened = await client.tool("timeline_read", {"path": str(project)})
                self.assertEqual(reopened["timeline"]["clips"], [])
        finally:
            await client.close()
            shutil.rmtree(job_root, ignore_errors=True)

    async def test_text_captions_are_sent_as_one_batch_using_real_mcp_style_schema(self) -> None:
        result = await self.compose(self.plan(overlays=[
            {"type": "text", "text": "one", "startSec": 0.1, "endSec": 1.0},
            {"text": "two", "startSec": 4.0, "endSec": 6.0},
        ]))
        self.assertEqual(result.get("exportBackend"), "concat")
        batches = [item["arguments"] for item in self.events() if item["event"] == "captions_add"]
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0]["captions"], [{"start": 0.1, "end": 1.0, "text": "one"}, {"start": 4.0, "end": 6.0, "text": "two"}])
        self.assertEqual(batches[0]["offsetY"], 0.34)
        await self.assert_clean()

    async def test_trimmed_video_and_native_text_clips_share_a_complete_validated_snapshot(self) -> None:
        result = await self.compose(self.plan(exportBackendFallback=False, segments=[{
            "runId": "source-run", "files": self.urls, "trimStart": 0.5, "trimEnd": 2.25,
        }], overlays=[{"type": "text", "text": "native caption", "startSec": 0, "endSec": 1}]))
        self.assertEqual(result["exportBackend"], "concat")
        clips = json.loads((self.target.parent / "edit_result.json").read_bytes())["timelineSnapshot"]["clips"]
        video = [clip for clip in clips if clip["kind"] == "video"]
        captions = [clip for clip in clips if clip["kind"] == "text"]
        self.assertEqual([(clip["start"], clip["duration"], clip["sourceStart"]) for clip in video], [(0, 1.75, 0.5), (1.75, 1.75, 0.5)])
        self.assertEqual([(clip["start"], clip["duration"], clip["text"]) for clip in captions], [(0, 1, "native caption")])
        self.assertEqual(len(clips), 3)
        self.assertEqual(self.ffmpeg_calls, [])
        await self.assert_clean()

    async def test_unknown_malformed_or_unplanned_caption_clips_fail_instead_of_silently_exporting(self) -> None:
        for mode in ("extra-invalid-clip", "extra-unknown-clip", "unexpected-text-clip", "caption-missing", "caption-mismatch"):
            with self.subTest(mode=mode):
                overlays = [{"text": "expected", "startSec": 0, "endSec": 1}] if mode.startswith("caption-") else []
                result = await self.compose(self.plan(overlays=overlays), mode=mode)
                self.assertEqual(result["exportBackend"], "ffmpeg")
                self.assertEqual(result["fallbackReason"], "concat_failed:timeline_mismatch")
                await self.assert_clean()

    async def test_emit_editing_plan_true_keeps_a_persistent_downloadable_bundle(self) -> None:
        result = await self.compose(self.plan(emitEditingPlan=True))
        self.assertEqual(result.get("exportBackend"), "concat")
        self.assertIn("editingPlan", result)
        path = self.target.parent / "editing_plan_v1.json"
        plan = json.loads(path.read_bytes())
        self.assertEqual(result["editingPlan"]["sha256"], editing_plan_sha256(plan))
        self.assertEqual(plan["project"]["dir"], str(self.target.parent.resolve()))
        self.assertTrue(all(Path(media["path"]).is_file() for media in plan["media"]))
        await self.assert_clean()

    async def test_native_concat_persistent_plan_has_no_manual_roots_transfer_warning(self) -> None:
        with mock.patch.dict(os.environ, {"CONCAT_MCP_ROOTS": ""}):
            result = await self.compose(self.plan(emitEditingPlan=True))
        self.assertEqual(result.get("exportBackend"), "concat")
        warnings = result["editingPlan"]["warnings"]
        self.assertFalse(any("CONCAT_MCP_ROOTS" in warning or "planSha256" in warning for warning in warnings), warnings)
        await self.assert_clean()

    async def test_ffmpeg_transferable_editing_plan_keeps_manual_roots_transfer_warning(self) -> None:
        with mock.patch.dict(os.environ, {"CONCAT_MCP_ROOTS": ""}):
            result = await self.compose(self.plan(exportBackend="ffmpeg", emitEditingPlan=True, audioLimiter=False))
        self.assertEqual(result.get("exportBackend"), "ffmpeg")
        warnings = result["editingPlan"]["warnings"]
        self.assertTrue(any("CONCAT_MCP_ROOTS" in warning and "planSha256" in warning for warning in warnings), warnings)
        await self.assert_clean()

    async def test_native_concat_receipt_includes_ffmpeg_qc_block_without_changing_output(self) -> None:
        self.qc_stderr = (
            "[blackdetect @ 0x1] black_start:0.5 black_end:0.75 black_duration:0.25\n"
            "[freezedetect @ 0x1] freeze_start: 1\n"
            "[freezedetect @ 0x1] freeze_duration: 0.7\n"
            "[freezedetect @ 0x1] freeze_end: 1.7\n"
            "[volumedetect @ 0x1] mean_volume: -20.0 dB\n"
            "[volumedetect @ 0x1] max_volume: -3.0 dB\n"
        )
        result = await self.compose(self.plan(exportBackendFallback=False))
        self.assertEqual(result.get("exportBackend"), "concat")
        expected = b"\x00\x00\x00\x18ftypmp42FAKE:" + self.source_one.read_bytes() + b"|" + self.source_two.read_bytes()
        self.assertEqual(self.target.read_bytes(), expected)
        qc = result.get("qc")
        self.assertIsInstance(qc, dict)
        self.assertEqual(qc["blackFrames"], [{"startSec": 0.5, "endSec": 0.75, "durationSec": 0.25}])
        self.assertEqual(len(qc["freezeFrames"]), 1)
        self.assertEqual(qc["freezeFrames"][0]["durationSec"], 0.7)
        self.assertEqual(qc["audio"]["meanVolumeDb"], -20.0)
        self.assertEqual(qc["audio"]["maxVolumeDb"], -3.0)
        self.assertTrue(qc["warnings"])
        receipt = json.loads((self.target.parent / "edit_result.json").read_bytes())
        self.assertEqual(receipt["qc"], qc)
        self.assertEqual(len(self.qc_calls), 1)
        self.assertEqual(self.ffmpeg_calls, [])
        await self.assert_clean()

    async def test_native_concat_marks_31ms_audio_tail_truncation_and_fails_qc(self) -> None:
        self.output_probe = {
            "format": {"duration": "4.000000"},
            "streams": [
                {"index": 0, "codec_type": "video", "duration": "4.000000", "width": 720, "height": 1280,
                 "avg_frame_rate": "24/1", "r_frame_rate": "24/1"},
                {"index": 1, "codec_type": "audio", "codec_name": "aac", "duration": "3.969000"},
            ],
        }
        with self.assertRaises(ApiError) as caught:
            await self.compose(self.plan(
                exportBackendFallback=False,
                segments=[{"runId": "source-run", "files": [self.urls[0]]}],
            ))
        self.assertEqual(caught.exception.status_code, 502)
        self.assertIn("concat_failed:audio_tail_truncated", caught.exception.message)
        receipt = json.loads((self.target.parent / "edit_result.json").read_bytes())
        self.assertEqual(receipt["audioTailTruncatedMs"], 31)
        self.assertIs(receipt["releaseBlocked"], True)
        self.assertIs(receipt["qc"]["passed"], False)
        self.assertIs(receipt["qc"]["releaseBlocked"], True)
        self.assertEqual(receipt["qc"]["warningCount"], 1)
        self.assertIn("31ms", receipt["qc"]["warnings"][0])
        self.assertEqual(receipt["exportBackend"], "concat")
        self.assertEqual(receipt["effectiveJCutSec"], [0])
        self.assertEqual(receipt["effectiveLCutSec"], [0])
        self.assertIs(receipt["audioLimiter"], False)
        await self.assert_clean()
        await self.assert_clean()

    async def test_ffmpeg_nle_qc_result_and_receipt_remain_unchanged(self) -> None:
        result = await self.compose(self.plan(exportBackend="ffmpeg", audioLimiter=True))
        self.assertEqual(result.get("exportBackend"), "ffmpeg")
        self.assertIsInstance(result.get("qc"), dict)
        receipt = json.loads((self.target.parent / "edit_result.json").read_bytes())
        self.assertNotIn("qc", receipt)
        await self.assert_clean()

    async def test_persistent_bundle_uses_frozen_job_media_when_the_original_archive_changes(self) -> None:
        original_bytes = self.source_one.read_bytes()
        original = self.runtime._write_editing_plan_receipt
        calls = 0

        async def build(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                self.source_one.write_bytes(b"changed-after-job-snapshot")
            return await original(*args, **kwargs)

        with mock.patch.object(self.runtime, "_write_editing_plan_receipt", side_effect=build):
            result = await self.compose(self.plan(emitEditingPlan=True))
        self.assertEqual(result["exportBackend"], "concat")
        self.assertIn(original_bytes, self.target.read_bytes())
        plan = json.loads((self.target.parent / "editing_plan_v1.json").read_bytes())
        self.assertEqual(Path(plan["media"][0]["path"]).read_bytes(), original_bytes)
        self.assertEqual(plan["media"][0]["sha256"], hashlib.sha256(original_bytes).hexdigest())
        await self.assert_clean()

    async def test_unexpressible_or_mixed_text_styles_fall_back_instead_of_changing_the_look(self) -> None:
        cases = [
            [{"position": "top_left", "fontSize": 50, "color": "#ff3366"}],
            [{"position": "bottom", "fontSize": 48}, {"position": "bottom", "fontSize": 50}],
            [{"color": "#ff3366"}, {"color": "#00ff00"}],
            [{"position": "bottom"}, {"position": "center"}],
            [{"position": "top"}, {"position": "bottom"}],
            [{"color": "red"}],
        ]
        for styles in cases:
            overlays = [{"type": "text", "text": f"cue {index}", "startSec": index, "endSec": index + 0.5, **style}
                        for index, style in enumerate(styles)]
            with self.subTest(styles=styles):
                result = await self.compose(self.plan(overlays=overlays))
                self.assertEqual(result.get("exportBackend"), "ffmpeg")
                self.assertEqual(result.get("fallbackReason"), "unsupported_feature:overlay_style")
        self.assertFalse(self.trace.exists())
        await self.assert_clean()

    async def test_shared_subtitle_style_is_preserved_in_mcp_and_the_persistent_plan(self) -> None:
        result = await self.compose(self.plan(emitEditingPlan=True, overlays=[
            {"type": "text", "text": "first", "startSec": 0, "endSec": 1,
             "position": "center", "fontSize": 50, "color": "#FF3366"},
            {"type": "text", "text": "second", "startSec": 4, "endSec": 5,
             "position": "CENTER", "fontSize": 50, "color": "#ff3366"},
        ]))
        self.assertEqual(result.get("exportBackend"), "concat")
        batch = next(item["arguments"] for item in self.events() if item["event"] == "captions_add")
        self.assertEqual(batch["style"]["fontSize"], 50 / 1280)
        self.assertEqual(batch["style"]["color"], "#ff3366")
        self.assertEqual(batch["offsetY"], 0)
        plan = json.loads((self.target.parent / "editing_plan_v1.json").read_bytes())
        self.assertEqual(plan["captions"]["style"]["fontSize"], 50 / 1280)
        self.assertEqual(plan["captions"]["style"]["color"], "#ff3366")
        self.assertEqual(plan["captions"]["style"]["offsetY"], 0)
        self.assertFalse(any("样式差异" in warning for warning in result["editingPlan"]["warnings"]))
        await self.assert_clean()

    async def test_top_edge_text_falls_back_without_guessing_caption_block_placement(self) -> None:
        result = await self.compose(self.plan(overlays=[
            {"text": "first", "startSec": 0, "endSec": 1, "position": "top", "fontSize": 40, "color": "#abcdef"},
            {"text": "second", "startSec": 4, "endSec": 5, "position": "TOP", "fontSize": 40, "color": "#ABCDEF"},
        ]))
        self.assertEqual(result["exportBackend"], "ffmpeg")
        self.assertEqual(result["fallbackReason"], "unsupported_feature:overlay_style")
        self.assertFalse(self.trace.exists())
        await self.assert_clean()

    async def test_default_and_explicit_equivalent_text_styles_remain_expressible(self) -> None:
        result = await self.compose(self.plan(overlays=[
            {"text": "default", "startSec": 0, "endSec": 1},
            {"text": "explicit", "startSec": 1, "endSec": 2,
             "position": "BOTTOM", "fontSize": 54, "color": "#FFFFFF"},
            {"text": "empty defaults", "startSec": 2, "endSec": 3,
             "position": "", "fontSize": 0, "color": ""},
        ]))
        self.assertEqual(result["exportBackend"], "concat")
        batch = next(item["arguments"] for item in self.events() if item["event"] == "captions_add")
        self.assertEqual(batch["style"]["fontSize"], 54 / 1280)
        self.assertEqual(batch["style"]["color"], "#ffffff")
        self.assertEqual(batch["offsetY"], 0.34)
        await self.assert_clean()

    async def test_mixed_text_styles_with_fallback_false_preserve_the_previous_artifacts(self) -> None:
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"previous-output")
        receipt = self.target.parent / "edit_result.json"
        receipt.write_bytes(b"previous-receipt")
        with self.assertRaises(ApiError) as caught:
            await self.compose(self.plan(exportBackendFallback=False, overlays=[
                {"text": "first", "startSec": 0, "endSec": 1, "fontSize": 48},
                {"text": "second", "startSec": 1, "endSec": 2, "fontSize": 50},
            ]))
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("unsupported_feature:overlay_style", caught.exception.message)
        self.assertEqual(self.target.read_bytes(), b"previous-output")
        self.assertEqual(receipt.read_bytes(), b"previous-receipt")
        self.assertEqual(self.ffmpeg_calls, [])
        self.assertFalse(self.trace.exists())
        await self.assert_clean()

    async def test_unsupported_features_fall_back_with_exact_reasons(self) -> None:
        cases = [
            ({"audioLimiter": True}, "audioLimiter"), ({"audioLimiter": None}, "audioLimiter"),
            ({"audioLimiter": 0}, "audioLimiter"), ({"bgmAudio": {"assetId": "a", "assetVersion": 1}}, "bgmAudio"),
            ({"sfxTracks": [{"audio": "a"}]}, "sfxTracks"), ({"dubTracks": [{"audio": "a"}]}, "dubTracks"),
            ({"fxEvents": [{"type": "shake"}]}, "fxEvents"),
            ({"segments": [{"runId": "source-run", "files": self.urls, "jCutSec": 0.1}]}, "jCutSec"),
            ({"segments": [{"runId": "source-run", "files": self.urls, "lCutSec": 0.1}]}, "lCutSec"),
            ({"overlays": [{"type": "stamp", "text": "stamp"}]}, "overlay_type"),
            ({"overlays": [{"type": "inner_monologue", "text": "voice"}]}, "overlay_type"),
            ({"overlays": [{"type": "number", "text": "10"}]}, "overlay_type"),
            ({"keepOriginalAudio": False}, "keepOriginalAudio"), ({"originalVolume": 0.5}, "originalVolume"),
        ]
        for changes, feature in cases:
            with self.subTest(feature=feature, changes=changes):
                result = await self.compose(self.plan(**changes))
                self.assertEqual(result.get("exportBackend"), "ffmpeg")
                self.assertEqual(result.get("fallbackReason"), f"unsupported_feature:{feature}")
        plan = self.plan()
        del plan["audioLimiter"]
        result = await self.compose(plan)
        self.assertEqual(result.get("fallbackReason"), "unsupported_feature:audioLimiter")
        self.assertFalse(self.trace.exists())

    async def test_supported_neighbors_keep_concat_enabled(self) -> None:
        result = await self.compose(self.plan(keepOriginalAudio=True, originalVolume=1, sfxTracks=[], dubTracks=[], fxEvents=[],
                                               segments=[{"runId": "source-run", "files": self.urls, "jCutSec": 0, "lCutSec": 0, "trimStart": 0, "trimEnd": 4}]))
        self.assertEqual(result.get("exportBackend"), "concat")
        await self.assert_clean()

    async def test_native_trim_uses_tail_then_head_deltas_with_ripple_and_no_ffmpeg_or_fixed_compensation(self) -> None:
        try:
            result = await self.compose(self.plan(exportBackendFallback=False, segments=[{
                "runId": "source-run", "files": self.urls, "trimStart": 0.5, "trimEnd": 2.25,
            }]))
        except Exception as error:
            self.fail(f"native trim must succeed without FFmpeg: {error}")
        self.assertEqual(result["exportBackend"], "concat")
        self.assertNotIn("fallbackReason", result)
        trims = [item["arguments"] for item in self.events() if item["event"] == "clip_trim"]
        self.assertEqual([(item["clipId"], item["edge"], item["delta"], item["ripple"]) for item in trims], [
            ("c1", "end", -1.75, True), ("c1", "start", 0.5, True),
            ("c2", "end", -1.75, True), ("c2", "start", 0.5, True),
        ])
        receipt = json.loads((self.target.parent / "edit_result.json").read_bytes())
        self.assertEqual([(item["start"], item["duration"], item["sourceStart"]) for item in receipt["timelineSnapshot"]["clips"]], [
            (0, 1.75, 0.5), (1.75, 1.75, 0.5),
        ])
        self.assertEqual(result.get("effectiveJCutSec"), [0, 0])
        self.assertEqual(result.get("effectiveLCutSec"), [0, 0])
        self.assertIs(result["audioLimiter"], False)
        self.assertEqual(self.ffmpeg_calls, [])
        await self.assert_clean()

    async def test_native_head_only_tail_only_duration_and_full_clip_neighbors(self) -> None:
        for trim, expected in (
            ({"trimStart": 0.1}, [("start", 0.1)]),
            ({"trimEnd": 3.9}, [("end", -0.1)]),
            ({"durationSec": 3.9}, [("end", -0.1)]),
            ({"trimStart": 0, "trimEnd": 4}, []),
        ):
            start = len(self.events())
            with self.subTest(trim=trim):
                result = await self.compose(self.plan(exportBackendFallback=False, segments=[{
                    "runId": "source-run", "files": [self.urls[0]], **trim,
                }]))
                self.assertEqual(result["exportBackend"], "concat")
                trims = [item["arguments"] for item in self.events()[start:] if item["event"] == "clip_trim"]
                self.assertEqual([(item["edge"], round(item["delta"], 6)) for item in trims], expected)
                self.assertTrue(all(item["ripple"] is True for item in trims))
                self.assertEqual(self.ffmpeg_calls, [])
                await self.assert_clean()

    async def test_native_trim_repeated_media_has_independent_ids_and_persistent_plan_matches_trimmed_timeline(self) -> None:
        result = await self.compose(self.plan(emitEditingPlan=True, exportBackendFallback=False, segments=[
            {"runId": "source-run", "files": [self.urls[0]], "trimStart": 0.5, "trimEnd": 2.25},
            {"runId": "source-run", "files": [self.urls[0]], "trimStart": 1, "durationSec": 2},
        ]))
        self.assertEqual(result["exportBackend"], "concat")
        plan = json.loads((self.target.parent / "editing_plan_v1.json").read_bytes())
        self.assertEqual([(item["start"], item["sourceIn"], item["sourceOut"]) for item in plan["clips"]], [
            (0, 0.5, 2.25), (1.75, 1, 3),
        ])
        self.assertEqual(len(plan["media"]), 1)
        self.assertEqual(result["editingPlan"]["sha256"], editing_plan_sha256(plan))
        receipt = json.loads((self.target.parent / "edit_result.json").read_bytes())
        clips = receipt["timelineSnapshot"]["clips"]
        self.assertEqual([(item["id"], item["start"], item["duration"], item["sourceStart"]) for item in clips], [
            ("c1", 0, 1.75, 0.5), ("c2", 1.75, 2, 1),
        ])
        self.assertEqual(clips[0]["media"], clips[1]["media"])
        self.assertEqual(self.ffmpeg_calls, [])
        await self.assert_clean()

    async def test_native_trim_failure_busy_and_timeout_follow_the_fallback_switch(self) -> None:
        for mode, reason, status in (("trim-failed", "concat_failed:clip_trim_refused", 502),
                                     ("trim-locked", "concat_busy", 503), ("trim-timeout", "concat_timeout", 504)):
            plan = self.plan(segments=[{"runId": "source-run", "files": [self.urls[0]], "trimStart": 0.5}])
            with self.subTest(mode=mode), mock.patch("backend.domains.packages.episode_video_export._COMPOSE_TIMEOUT_SECONDS", 2.0):
                result = await self.compose(plan, mode=mode, child=True)
                self.assertEqual(result["exportBackend"], "ffmpeg")
                self.assertEqual(result["fallbackReason"], reason)
                calls_before = len(self.ffmpeg_calls)
                self.target.write_bytes(b"previous-output")
                (self.target.parent / "edit_result.json").write_bytes(b"previous-receipt")
                with self.assertRaises(ApiError) as caught:
                    await self.compose({**plan, "exportBackendFallback": False}, mode=mode)
                self.assertEqual(caught.exception.status_code, status)
                self.assertIn(reason, caught.exception.message)
                self.assertEqual(self.target.read_bytes(), b"previous-output")
                self.assertEqual((self.target.parent / "edit_result.json").read_bytes(), b"previous-receipt")
                self.assertEqual(len(self.ffmpeg_calls), calls_before)
                await self.assert_clean()

    async def test_native_sequence_invalid_ids_media_or_timing_never_silently_exports(self) -> None:
        for mode, reason in (("missing-clip-id", "concat_failed:clip_ids"),
                             ("duplicate-clip-id", "concat_failed:clip_ids"),
                             ("wrong-media-order", "concat_failed:timeline_mismatch"),
                             ("timeline-mismatch", "concat_failed:timeline_mismatch")):
            with self.subTest(mode=mode):
                try:
                    result = await self.compose(mode=mode)
                except Exception as error:
                    self.fail(f"invalid native timeline must return a bounded fallback: {error}")
                self.assertEqual(result["exportBackend"], "ffmpeg")
                self.assertEqual(result["fallbackReason"], reason)
                await self.assert_clean()
        result = await self.compose(mode="shuffled-timeline")
        self.assertEqual(result["exportBackend"], "concat")
        await self.assert_clean()

    async def test_initial_native_media_or_timing_mismatch_is_rejected_before_any_trim(self) -> None:
        for mode in ("initial-wrong-media", "initial-timeline-mismatch"):
            with self.subTest(mode=mode):
                start = len(self.events())
                with self.assertRaises(ApiError) as caught:
                    await self.compose(self.plan(exportBackendFallback=False, segments=[{
                        "runId": "source-run", "files": self.urls, "trimStart": 0.5, "trimEnd": 2.25,
                    }]), mode=mode)
                self.assertIn("concat_failed:timeline_mismatch", caught.exception.message)
                self.assertFalse(any(item["event"] == "clip_trim" for item in self.events()[start:]))
                self.assertEqual(self.ffmpeg_calls, [])
                await self.assert_clean()

    async def test_effective_jl_seconds_and_limiter_are_reported_for_each_resolved_ffmpeg_clip(self) -> None:
        plan = self.plan(segments=[
            {"runId": "source-run", "files": [self.urls[0]], "trimStart": 0.5, "trimEnd": 3, "lCutSec": 0.3},
            {"runId": "source-run", "files": [self.urls[1]], "trimStart": 1, "trimEnd": 3, "jCutSec": 0.2},
        ])
        result = await self.compose(plan)
        self.assertEqual(result["exportBackend"], "ffmpeg")
        self.assertEqual(result["fallbackReason"], "unsupported_feature:lCutSec")
        self.assertEqual(result.get("effectiveJCutSec"), [0, 0.2])
        self.assertEqual(result.get("effectiveLCutSec"), [0.3, 0])
        self.assertIs(result["audioLimiter"], False)
        limited = await self.compose({**plan, "audioLimiter": True})
        self.assertEqual(limited["fallbackReason"], "unsupported_feature:audioLimiter")
        self.assertIs(limited["audioLimiter"], True)
        self.assertEqual(limited.get("effectiveJCutSec"), [0, 0.2])
        default = self.plan(exportBackend="ffmpeg")
        result = await self.compose(default)
        self.assertEqual(result.get("effectiveJCutSec"), [0, 0])
        self.assertEqual(result.get("effectiveLCutSec"), [0, 0])
        self.assertIs(result["audioLimiter"], False)
        await self.assert_clean()

    async def test_omitted_backend_and_j_cut_use_concat_with_three_zero_effective_values(self) -> None:
        plan = self.plan(segments=[
            {"runId": "source-run", "files": [self.urls[0]]},
            {"runId": "source-run", "files": [self.urls[1]]},
            {"runId": "source-run", "files": [self.urls[0]]},
        ])
        plan.pop("exportBackend")

        result = await self.compose(plan)

        self.assertEqual(result["exportBackend"], "concat")
        self.assertEqual(result["effectiveJCutSec"], [0, 0, 0])
        self.assertEqual(result["effectiveLCutSec"], [0, 0, 0])
        self.assertNotIn("fallbackReason", result)
        self.assertEqual(self.ffmpeg_calls, [])
        receipt = json.loads((self.target.parent / "edit_result.json").read_bytes())
        self.assertEqual(receipt["exportBackend"], "concat")
        self.assertEqual(receipt["effectiveJCutSec"], [0, 0, 0])
        self.assertEqual(receipt["effectiveLCutSec"], [0, 0, 0])
        await self.assert_clean()

    async def test_omitted_backend_with_explicit_j_or_l_cut_falls_back_to_ffmpeg(self) -> None:
        plan = self.plan(keepOriginalAudio=True, segments=[
            {"runId": "source-run", "files": [self.urls[0]], "trimEnd": 3, "lCutSec": 0.3},
            {"runId": "source-run", "files": [self.urls[1]], "trimEnd": 3, "jCutSec": 0.2},
        ])
        plan.pop("exportBackend")

        result = await self.compose(plan)

        self.assertEqual(result["exportBackend"], "ffmpeg")
        self.assertIn(result["fallbackReason"], ("unsupported_feature:jCutSec", "unsupported_feature:lCutSec"))
        self.assertEqual(result["effectiveJCutSec"], [0, 0.2])
        self.assertEqual(result["effectiveLCutSec"], [0.3, 0])
        self.assertTrue(self.ffmpeg_calls)
        receipt = json.loads((self.target.parent / "edit_result.json").read_bytes())
        self.assertEqual(receipt["exportBackend"], "ffmpeg")
        self.assertEqual(receipt["fallbackReason"], result["fallbackReason"])
        self.assertEqual(receipt["effectiveJCutSec"], [0, 0.2])
        self.assertEqual(receipt["effectiveLCutSec"], [0.3, 0])
        self.assertIs(receipt["audioLimiter"], False)
        await self.assert_clean()

    async def test_native_segment_without_audio_is_rejected(self) -> None:
        self.probe_overrides["one.mp4"] = {"format": {"duration": "4"}, "streams": [
            {"index": 0, "codec_type": "video", "width": 720, "height": 1280, "r_frame_rate": "24/1"},
        ]}
        plan = self.plan(exportBackend="ffmpeg", segments=[
            {"runId": "source-run", "files": [self.urls[0]], "audioMode": "native"},
        ])
        with self.assertRaises(ApiError) as caught:
            await self.compose(plan)
        self.assertEqual(caught.exception.code, "H3_NATIVE_AUDIO_MISSING")
        self.assertEqual(caught.exception.status_code, 400)
        self.assertFalse(self.target.exists())

    async def test_native_segment_keeps_original_audio_in_ffmpeg_graph(self) -> None:
        plan = self.plan(exportBackend="ffmpeg", segments=[
            {"runId": "source-run", "files": [self.urls[0]], "audioMode": "native"},
        ])
        result = await self.compose(plan)
        self.assertEqual(result.get("exportBackend"), "ffmpeg")
        self.assertEqual(result["clipAudio"][0]["mode"], "native")
        self.assertTrue(result["clipAudio"][0]["keepOriginalAudio"])
        self.assertFalse(result["clipAudio"][0]["mutedOriginal"])
        command = self.ffmpeg_calls[-1]
        self.assertIn("[acat]", command)
        self.assertNotIn("-an", command)

    async def test_native_segment_keeps_original_audio_in_concat_plan(self) -> None:
        result = await self.compose(self.plan(emitEditingPlan=True, segments=[
            {"runId": "source-run", "files": [self.urls[0]], "audioMode": "native"},
        ]))
        self.assertEqual(result["exportBackend"], "concat")
        plan = json.loads((self.target.parent / "editing_plan_v1.json").read_bytes())
        self.assertEqual(plan["clips"][0]["audio"], "keep")
        self.assertTrue(plan["media"][0]["hasAudio"])

    async def test_effective_jl_for_verified_mixed_clip_follows_per_clip_keep_audio(self) -> None:
        ticket = {"packageRunId": "source-parent", "ticket": "a" * 32, "dialogueFingerprint": "fp-1"}
        plan = self.plan(exportBackend="ffmpeg", keepOriginalAudio=False, segments=[
            {"runId": "source-run", "files": [self.urls[0]], "audioMode": "raw", "trimStart": 0, "trimEnd": 2},
            {"runId": "source-run", "files": [self.urls[1]], "audioMode": "external", "audioTicket": ticket,
             "trimStart": 0, "trimEnd": 2, "jCutSec": 0.2, "lCutSec": 0.3},
            {"runId": "source-run", "files": [self.urls[0]], "audioMode": "raw", "trimStart": 0, "trimEnd": 2},
        ])
        verify = mock.AsyncMock(return_value={"dialogueFingerprint": "fp-1"})
        with mock.patch("backend.domains.packages.episode_video_export.verify_mixed_clip", verify):
            result = await self.compose(plan)
        self.assertEqual(result["exportBackend"], "ffmpeg")
        self.assertEqual(result.get("effectiveJCutSec"), [0, 0.2, 0])
        self.assertEqual(result.get("effectiveLCutSec"), [0, 0.1, 0])
        await self.assert_clean()

    async def test_final_native_timeline_validation_rejects_identity_source_media_or_timing_before_export(self) -> None:
        for mode, reason in (("final-swapped-ids", "concat_failed:clip_ids"),
                             ("final-timeline-mismatch", "concat_failed:timeline_mismatch"),
                             ("final-source-mismatch", "concat_failed:timeline_mismatch"),
                             ("final-media-mismatch", "concat_failed:timeline_mismatch")):
            with self.subTest(mode=mode):
                start = len(self.events())
                with self.assertRaises(ApiError) as caught:
                    await self.compose(self.plan(exportBackendFallback=False, segments=[{
                        "runId": "source-run", "files": self.urls, "trimStart": 0.5, "trimEnd": 2.25,
                    }]), mode=mode)
                self.assertIn(reason, caught.exception.message)
                self.assertEqual(caught.exception.status_code, 502)
                self.assertFalse(any(item["event"] == "export_start" for item in self.events()[start:]))
                self.assertEqual(self.ffmpeg_calls, [])
                self.assertFalse(self.target.exists())
                await self.assert_clean()

    async def test_untrusted_timeline_count_and_nonfinite_or_overflow_numbers_are_bounded_failures(self) -> None:
        for mode in ("wrong-clip-count", "non-finite-start", "huge-start"):
            with self.subTest(mode=mode):
                result = await self.compose(mode=mode)
                self.assertEqual(result["exportBackend"], "ffmpeg")
                self.assertEqual(result["fallbackReason"], "concat_failed:timeline_mismatch")
                await self.assert_clean()

    async def test_canvas_mismatch_and_invalid_editing_plan_fall_back_instead_of_500(self) -> None:
        self.probe_overrides["two.mp4"] = {"format": {"duration": "4"}, "streams": [
            {"index": 0, "codec_type": "video", "width": 1080, "height": 1920, "r_frame_rate": "24/1"}, {"index": 1, "codec_type": "audio"},
        ]}
        result = await self.compose()
        self.assertEqual(result.get("fallbackReason"), "unsupported_feature:canvas_mismatch")
        self.probe_overrides["two.mp4"] = {"format": {"duration": "4"}, "streams": [
            {"index": 0, "codec_type": "video", "width": 720, "height": 1280, "r_frame_rate": "0/0"}, {"index": 1, "codec_type": "audio"},
        ]}
        result = await self.compose()
        self.assertEqual(result.get("fallbackReason"), "unsupported_feature:editing_plan_invalid")
        self.assertFalse(self.trace.exists())
        await self.assert_clean()

    async def test_v1_timeline_limits_fall_back_without_limiting_legacy_ffmpeg(self) -> None:
        result = await self.compose(self.plan(segments=[{"runId": "source-run", "files": [self.urls[0]]}] * 16))
        self.assertEqual(result.get("exportBackend"), "ffmpeg")
        self.assertEqual(result.get("fallbackReason"), "unsupported_feature:editing_plan_invalid")

    async def test_no_original_audio_falls_back_before_starting_concat(self) -> None:
        for path in (self.source_one, self.source_two):
            self.probe_overrides[path.name] = {"format": {"duration": "4"}, "streams": [
                {"index": 0, "codec_type": "video", "width": 720, "height": 1280, "r_frame_rate": "24/1"},
            ]}
        result = await self.compose()
        self.assertEqual(result.get("fallbackReason"), "unsupported_feature:no_original_audio")
        self.assertFalse(self.trace.exists())
        await self.assert_clean()

    async def test_missing_concat_and_start_failure_have_explicit_unavailable_errors(self) -> None:
        for command in (str(self.root / "missing-concat.exe"), json.dumps([str(self.root / "missing"), "argument"])):
            with self.subTest(command=command), mock.patch.dict(os.environ, {"CONCAT_MCP_COMMAND": command}):
                result = await self.runtime.write_export(self.plan(), self.execution)
                self.assertEqual(result.get("fallbackReason"), "concat_unavailable")
                with self.assertRaises(ApiError) as caught:
                    await self.runtime.write_export(self.plan(exportBackendFallback=False), self.execution)
                self.assertEqual(caught.exception.status_code, 503)
                self.assertIn("concat_unavailable", caught.exception.message)
        await self.assert_clean()

    async def test_tool_busy_and_project_lock_are_classified_as_concat_busy(self) -> None:
        for mode in ("busy", "locked"):
            with self.subTest(mode=mode):
                result = await self.compose(mode=mode)
                self.assertEqual(result.get("exportBackend"), "ffmpeg")
                self.assertEqual(result.get("fallbackReason"), "concat_busy")
                with self.assertRaises(ApiError) as caught:
                    await self.compose(self.plan(exportBackendFallback=False), mode=mode)
                self.assertEqual(caught.exception.status_code, 503)
                self.assertIn("concat_busy", caught.exception.message)
                await self.assert_clean()

    async def test_export_failed_and_protocol_failures_have_short_failed_reasons(self) -> None:
        for mode in ("failed", "invalid-json", "rpc-error", "oversized", "empty-output"):
            with self.subTest(mode=mode):
                result = await self.compose(mode=mode)
                self.assertEqual(result.get("exportBackend"), "ffmpeg")
                self.assertTrue(str(result.get("fallbackReason")).startswith("concat_failed:"), result)
                self.assertLessEqual(len(result["fallbackReason"]), 120)
                await self.assert_clean()

    async def test_text_content_without_structured_content_is_supported(self) -> None:
        result = await self.compose(mode="text-only")
        self.assertEqual(result.get("exportBackend"), "concat")
        await self.assert_clean()

    async def test_unsupported_with_fallback_false_raises_before_exporting(self) -> None:
        with self.assertRaises(ApiError) as caught:
            await self.compose(self.plan(audioLimiter=True, exportBackendFallback=False))
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("unsupported_feature:audioLimiter", caught.exception.message)
        self.assertEqual(self.ffmpeg_calls, [])
        self.assertFalse(self.target.exists())

    async def test_invalid_host_backend_never_silently_uses_ffmpeg(self) -> None:
        for backend in (None, "", "bad", [], True):
            with self.subTest(backend=backend):
                with self.assertRaises(ApiError) as caught:
                    await self.compose(self.plan(exportBackend=backend))
                self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(self.ffmpeg_calls, [])

    async def test_invalid_ffprobe_rejects_concat_output_and_preserves_previous_target(self) -> None:
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"previous-output")
        receipt = self.target.parent / "edit_result.json"
        receipt.write_bytes(b"previous-receipt")
        for invalid in ({"format": {"duration": "0"}, "streams": [{"codec_type": "video"}]},
                        {"format": {"duration": "4"}, "streams": [{"codec_type": "audio"}]},
                        {"format": {"duration": "NaN"}, "streams": [{"codec_type": "video"}]}):
            self.output_probe = invalid
            with self.subTest(probe=invalid):
                with self.assertRaises(ApiError) as caught:
                    await self.compose(self.plan(exportBackendFallback=False))
                self.assertIn("concat_failed:", caught.exception.message)
                self.assertEqual(self.target.read_bytes(), b"previous-output")
                self.assertEqual(receipt.read_bytes(), b"previous-receipt")
                await self.assert_clean()

    async def test_output_and_receipt_publish_only_via_temporary_atomic_replacement(self) -> None:
        self.require_backend()
        from backend.domains.packages import concat_backend
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"old-output")
        receipt = self.target.parent / "edit_result.json"
        receipt.write_bytes(b"old-receipt")
        original_replace = os.replace
        publications: list[str] = []

        def replace(source, destination):
            destination = Path(destination)
            if destination in (self.target, receipt):
                self.assertNotEqual(Path(source), destination)
                self.assertEqual(Path(source).parent, destination.parent)
                self.assertTrue(Path(source).is_file())
                if destination == self.target:
                    self.assertEqual(self.target.read_bytes(), b"old-output")
                    self.assertTrue(any(path.parent.name == "concat" for path in self.probe_calls))
                publications.append(destination.name)
            return original_replace(source, destination)

        with mock.patch.object(concat_backend.os, "replace", side_effect=replace):
            result = await self.compose()
        self.assertEqual(result["exportBackend"], "concat")
        self.assertEqual(publications, ["episode.mp4", "edit_result.json"])
        await self.assert_clean()

    async def test_timeout_falls_back_and_reaps_the_entire_process_tree_and_job(self) -> None:
        with mock.patch("backend.domains.packages.episode_video_export._COMPOSE_TIMEOUT_SECONDS", 0.7):
            result = await self.compose(mode="timeout", child=True)
        self.assertEqual(result.get("fallbackReason"), "concat_timeout")
        self.assertEqual(result.get("exportBackend"), "ffmpeg")
        self.assertTrue(any("childPid" in item for item in self.events()))
        await self.assert_clean()

    async def test_timeout_with_fallback_false_is_a_504_without_a_final_output(self) -> None:
        with mock.patch("backend.domains.packages.episode_video_export._COMPOSE_TIMEOUT_SECONDS", 0.7):
            with self.assertRaises(ApiError) as caught:
                await self.compose(self.plan(exportBackendFallback=False), mode="timeout", child=True)
        self.assertEqual(caught.exception.status_code, 504)
        self.assertIn("concat_timeout", caught.exception.message)
        self.assertFalse(self.target.exists())
        await self.assert_clean()

    async def test_cancellation_propagates_without_fallback_and_cleans_descendants(self) -> None:
        self.require_backend()
        task = asyncio.create_task(self.compose(mode="timeout", child=True))
        await self.wait_event("export_wait")
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.ffmpeg_calls, [])
        self.assertFalse(self.target.exists())
        await self.assert_clean()

    async def test_execution_cancel_callback_interrupts_stdio_and_cleans_the_job(self) -> None:
        self.require_backend()
        cancelled = False
        execution = PackageExecution("drama_studio", "concat-run", self.owner, self.owner.user_id,
                                     is_cancel_requested=lambda: cancelled)
        task = asyncio.create_task(self.compose(mode="timeout", child=True, execution=execution))
        await self.wait_event("export_wait")
        cancelled = True
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
        self.assertEqual(self.ffmpeg_calls, [])
        await self.assert_clean()

    async def test_parent_eof_still_reaps_descendants_and_falls_back(self) -> None:
        self.require_backend()
        result = await self.compose(mode="eof", child=True)
        self.assertTrue(result["fallbackReason"].startswith("concat_failed:"))
        self.assertTrue(any("childPid" in item for item in self.events()))
        await self.assert_clean()

    async def test_two_concurrent_runs_are_serial_and_keep_their_media_and_job_roots_separate(self) -> None:
        execution_two = PackageExecution("drama_studio", "concat-run-two", self.owner, self.owner.user_id)
        plan_one = self.plan(segments=[{"runId": "source-run", "files": [self.urls[0]]}])
        plan_two = self.plan(segments=[{"runId": "source-run", "files": [self.urls[1]]}])
        with mock.patch.dict(os.environ, {"CONCAT_MCP_COMMAND": self.command(delay=0.04)}):
            result_one, result_two = await asyncio.gather(
                self.runtime.write_export(plan_one, self.execution), self.runtime.write_export(plan_two, execution_two),
            )
        self.assertEqual(result_one.get("exportBackend"), "concat")
        self.assertEqual(result_two.get("exportBackend"), "concat")
        target_two = self.runtime._export_path(execution_two.package_run_id, "episode.mp4")
        self.assertTrue(self.target.read_bytes().endswith(self.source_one.read_bytes()))
        self.assertTrue(target_two.read_bytes().endswith(self.source_two.read_bytes()))
        events = self.events()
        starts = [index for index, item in enumerate(events) if item["event"] == "started"]
        self.assertEqual(len(starts), 2)
        self.assertNotEqual(events[starts[0]]["root"], events[starts[1]]["root"])
        self.assertTrue(all(item["root"] == events[starts[0]]["root"] for item in events[:starts[1]]))
        self.assertTrue(all(item["root"] == events[starts[1]]["root"] for item in events[starts[1]:]))
        await self.assert_clean()

    async def test_ffmpeg_does_not_wait_on_the_concat_lock(self) -> None:
        self.require_backend()
        active = asyncio.create_task(self.compose(mode="timeout"))
        await self.wait_event("export_wait")
        execution_two = PackageExecution("drama_studio", "ffmpeg-parallel", self.owner, self.owner.user_id)
        plan = self.plan(exportBackend="ffmpeg")
        result = await asyncio.wait_for(self.runtime.write_export(plan, execution_two), 1)
        self.assertEqual(result.get("exportBackend"), "ffmpeg")
        self.assertFalse(active.done())
        active.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await active
        await self.assert_clean()

    async def test_concat_fallback_ffmpeg_observes_callback_cancellation_without_residue(self) -> None:
        started = asyncio.Event()
        observed = {"event": None, "cancelled": False}
        base_process = self.fake_process

        async def process(command, **kwargs):
            if "ffprob" in Path(command[0]).name:
                return await base_process(command, **kwargs)
            event = kwargs.get("cancel_event")
            observed["event"] = event
            started.set()
            for _attempt in range(500):
                if event is not None and event.is_set():
                    observed["cancelled"] = True
                    raise ApiError(409, "RUN_CANCELLED", "视频后处理已取消")
                await asyncio.sleep(0.01)
            raise AssertionError("ffmpeg fallback never received cancellation")

        cancelled = False
        execution = PackageExecution("drama_studio", "fallback-cancel", self.owner, self.owner.user_id,
                                     is_cancel_requested=lambda: cancelled)
        with mock.patch("backend.domains.packages.episode_video_export.run_process", side_effect=process):
            pending = asyncio.create_task(self.compose(self.plan(audioLimiter=True), execution=execution))
            await asyncio.wait_for(started.wait(), 5)
            cancelled = True
            cancelled_at = time.monotonic()
            with self.assertRaises(ApiError) as caught:
                await asyncio.wait_for(pending, 3)
            self.assertEqual(caught.exception.status_code, 409)
            self.assertEqual(caught.exception.code, "RUN_CANCELLED")
            self.assertLess(time.monotonic() - cancelled_at, 2)
        self.assertTrue(observed["cancelled"])
        self.assertIsInstance(observed["event"], asyncio.Event)
        self.assertFalse(self.target.exists())
        self.assertFalse((self.target.parent / "edit_result.json").exists())
        await self.assert_clean()

    async def test_cancel_while_waiting_for_the_lock_creates_no_job_and_preserves_lock_owner(self) -> None:
        await self.runtime._concat_lock.acquire()
        try:
            pending = asyncio.create_task(self.compose())
            await asyncio.sleep(0.05)
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
            self.assertTrue(self.runtime._concat_lock.locked())
            self.assertFalse(self.trace.exists())
            self.assertEqual(self.ffmpeg_calls, [])
            await self.assert_clean()
        finally:
            self.runtime._concat_lock.release()

    async def test_execution_cancel_callback_also_interrupts_lock_wait(self) -> None:
        cancelled = False
        execution = PackageExecution("drama_studio", "concat-run", self.owner, self.owner.user_id,
                                     is_cancel_requested=lambda: cancelled)
        await self.runtime._concat_lock.acquire()
        try:
            pending = asyncio.create_task(self.compose(execution=execution))
            await asyncio.sleep(0.05)
            cancelled = True
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(pending, 1)
            self.assertTrue(self.runtime._concat_lock.locked())
            self.assertEqual(self.ffmpeg_calls, [])
            self.assertFalse(self.trace.exists())
        finally:
            self.runtime._concat_lock.release()

    async def test_lock_wait_timeout_is_busy_and_does_not_block_ffmpeg_fallback(self) -> None:
        await self.runtime._concat_lock.acquire()
        try:
            with mock.patch("backend.domains.packages.episode_video_export._COMPOSE_TIMEOUT_SECONDS", 0.1):
                result = await self.compose()
                self.assertEqual(result["fallbackReason"], "concat_busy")
                self.assertEqual(result["exportBackend"], "ffmpeg")
                with self.assertRaises(ApiError) as caught:
                    await self.compose(self.plan(exportBackendFallback=False))
                self.assertEqual(caught.exception.status_code, 503)
            self.assertTrue(self.runtime._concat_lock.locked())
            self.assertFalse(self.trace.exists())
            await self.assert_clean()
        finally:
            self.runtime._concat_lock.release()

    async def test_cancel_during_plan_preparation_removes_copied_media_before_spawn(self) -> None:
        started = asyncio.Event()
        original = self.runtime._write_editing_plan_receipt

        async def build(*args, **kwargs):
            await original(*args, **kwargs)
            started.set()
            await asyncio.Event().wait()

        with mock.patch.object(self.runtime, "_write_editing_plan_receipt", side_effect=build):
            pending = asyncio.create_task(self.compose())
            await asyncio.wait_for(started.wait(), 2)
            self.assertTrue(list(self.target.parent.rglob("editing_media")))
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
        self.assertFalse(self.trace.exists())
        self.assertFalse(self.target.exists())
        await self.assert_clean()

    async def test_cancel_during_media_copy_is_responsive_and_joins_before_job_cleanup(self) -> None:
        for callback in (False, True):
            cancelled = False
            execution = PackageExecution("drama_studio", "concat-run", self.owner, self.owner.user_id,
                                         is_cancel_requested=(lambda: cancelled) if callback else None)
            with self.subTest(callback=callback), self.slow_source_copy() as (started, closed, reads):
                began = time.monotonic()
                pending = asyncio.create_task(self.compose(self.plan(exportBackendFallback=False), execution=execution))
                await self.wait_copy_started(started)
                if callback:
                    cancelled = True
                else:
                    pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                self.assertTrue(closed.is_set(), "copy returned while its source reader was still owned by a thread")
                self.assertLess(time.monotonic() - began, 2.0, "copy blocked cancellation until the entire file completed")
                self.assertLess(len(reads), 10, "cancellation did not stop the copy at a chunk boundary")
                self.assertFalse(self.target.exists())
                self.assertEqual(self.ffmpeg_calls, [])
                self.assertFalse(self.trace.exists())
                await self.assert_clean()

    async def test_ffmpeg_progresses_while_concat_is_copying_media_off_loop(self) -> None:
        with self.slow_source_copy() as (started, closed, _reads):
            pending = asyncio.create_task(self.compose(self.plan(exportBackendFallback=False)))
            try:
                await self.wait_copy_started(started)
                execution = PackageExecution("drama_studio", "ffmpeg-during-copy", self.owner, self.owner.user_id)
                result = await asyncio.wait_for(self.runtime.write_export(self.plan(exportBackend="ffmpeg"), execution), 1)
                was_copying = not closed.is_set()
            finally:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            self.assertEqual(result["exportBackend"], "ffmpeg")
            self.assertTrue(was_copying, "ffmpeg could only make progress after the blocking Concat copy finished")
            self.assertTrue(closed.is_set())
            await self.assert_clean()

    async def test_media_copy_timeout_stops_before_spawn_and_preserves_previous_artifacts(self) -> None:
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"previous-output")
        receipt = self.target.parent / "edit_result.json"
        receipt.write_bytes(b"previous-receipt")
        with self.slow_source_copy() as (_started, closed, reads), \
             mock.patch("backend.domains.packages.episode_video_export._COMPOSE_TIMEOUT_SECONDS", 0.12):
            began = time.monotonic()
            with self.assertRaises(ApiError) as caught:
                await self.compose(self.plan(exportBackendFallback=False))
            self.assertEqual(caught.exception.status_code, 504)
            self.assertIn("concat_timeout", caught.exception.message)
            self.assertTrue(closed.is_set())
            self.assertLess(time.monotonic() - began, 0.5)
            self.assertLess(len(reads), 10)
        self.assertEqual(self.target.read_bytes(), b"previous-output")
        self.assertEqual(receipt.read_bytes(), b"previous-receipt")
        self.assertFalse(self.trace.exists())
        self.assertEqual(self.ffmpeg_calls, [])
        await self.assert_clean()

    async def test_cancel_and_timeout_during_output_validation_share_cleanup_and_preserve_old_file(self) -> None:
        original = self.runtime._probe_media_info
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"previous-output")
        for cancel in (True, False):
            started = asyncio.Event()

            async def probe(path):
                if path.parent.name == "concat":
                    started.set()
                    await asyncio.Event().wait()
                return await original(path)

            with self.subTest(cancel=cancel), mock.patch.object(self.runtime, "_probe_media_info", side_effect=probe), \
                 mock.patch("backend.domains.packages.episode_video_export._COMPOSE_TIMEOUT_SECONDS", 0.9):
                pending = asyncio.create_task(self.compose(self.plan(exportBackendFallback=False), child=True))
                await asyncio.wait_for(started.wait(), 2)
                if cancel:
                    pending.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await pending
                else:
                    with self.assertRaises(ApiError) as caught:
                        await pending
                    self.assertEqual(caught.exception.status_code, 504)
                self.assertEqual(self.target.read_bytes(), b"previous-output")
                self.assertEqual(self.ffmpeg_calls, [])
                await self.assert_clean()

    async def test_probe_api_error_is_a_concat_failure_and_can_fall_back(self) -> None:
        original = self.runtime._probe_media_info

        async def probe(path):
            if path.parent.name == "concat":
                raise ApiError(503, "PACKAGE_COMPOSITION_UNAVAILABLE", "ffprobe unavailable")
            return await original(path)

        with mock.patch.object(self.runtime, "_probe_media_info", side_effect=probe):
            try:
                result = await self.compose()
            except Exception as error:
                self.fail(f"probe failure escaped instead of falling back: {type(error).__name__}")
        self.assertEqual(result["exportBackend"], "ffmpeg")
        self.assertTrue(result["fallbackReason"].startswith("concat_failed:"))
        await self.assert_clean()

    async def test_malformed_tool_content_falls_back_instead_of_raising_a_type_error(self) -> None:
        try:
            result = await self.compose(mode="content-null")
        except Exception as error:
            self.fail(f"malformed MCP result escaped instead of falling back: {type(error).__name__}")
        self.assertEqual(result["exportBackend"], "ffmpeg")
        self.assertTrue(result["fallbackReason"].startswith("concat_failed:"))
        await self.assert_clean()

    async def test_repeated_cancellation_waits_for_tree_cleanup_before_returning(self) -> None:
        from backend.domains.packages import concat_backend
        started = threading.Event()
        finished = threading.Event()
        self.addAsyncCleanup(asyncio.to_thread, finished.wait, 3)
        original = concat_backend._McpClient._kill_tree

        def delayed(client):
            started.set()
            time.sleep(0.3)
            result = original(client)
            finished.set()
            return result

        with mock.patch.object(concat_backend._McpClient, "_kill_tree", delayed):
            pending = asyncio.create_task(self.compose(mode="timeout", child=True))
            await self.wait_event("export_wait")
            for _attempt in range(10):
                pending.cancel()
                await asyncio.sleep(0.005)
            while not started.is_set():
                await asyncio.sleep(0.01)
            pending.cancel()
            try:
                await pending
            except asyncio.CancelledError:
                pass
            except Exception as error:
                self.fail(f"repeated cancel lost cancellation: {type(error).__name__}")
            else:
                self.fail("repeated cancel unexpectedly completed")
            self.assertTrue(finished.is_set(), "cancellation returned before process-tree cleanup completed")
            await self.assert_clean()

    async def test_large_stderr_is_drained_without_blocking_protocol_or_leaking_resources(self) -> None:
        with mock.patch("backend.domains.packages.episode_video_export._COMPOSE_TIMEOUT_SECONDS", 3):
            result = await self.compose(mode="stderr-flood")
        self.assertEqual(result["exportBackend"], "concat")
        await self.assert_clean()

    async def test_initialize_timeout_has_the_same_cleanup_contract(self) -> None:
        with mock.patch("backend.domains.packages.episode_video_export._COMPOSE_TIMEOUT_SECONDS", 0.7):
            result = await self.compose(mode="init-timeout")
        self.assertEqual(result["fallbackReason"], "concat_timeout")
        self.assertEqual(result["exportBackend"], "ffmpeg")
        await self.assert_clean()

    async def test_malformed_server_info_is_a_bounded_fallback_not_an_attribute_error(self) -> None:
        for mode in ("bad-server-info", "bad-server-info-string", "bad-server-info-number", "bad-server-info-null"):
            with self.subTest(mode=mode):
                try:
                    result = await self.compose(mode=mode)
                except Exception as error:
                    self.fail(f"malformed serverInfo escaped: {type(error).__name__}")
                self.assertEqual(result["exportBackend"], "ffmpeg")
                self.assertTrue(result["fallbackReason"].startswith("concat_failed:"), result)
                self.assertLessEqual(len(result["fallbackReason"]), 120)
                await self.assert_clean()
                self.target.write_bytes(b"previous-output")
                receipt = self.target.parent / "edit_result.json"
                receipt.write_bytes(b"previous-receipt")
                calls_before = len(self.ffmpeg_calls)
                try:
                    await self.compose(self.plan(exportBackendFallback=False), mode=mode)
                except ApiError as error:
                    self.assertEqual(error.status_code, 502)
                    self.assertIn("concat_failed:", error.message)
                except Exception as error:
                    self.fail(f"malformed serverInfo escaped without a bounded error: {type(error).__name__}")
                else:
                    self.fail("malformed serverInfo unexpectedly exported")
                self.assertEqual(self.target.read_bytes(), b"previous-output")
                self.assertEqual(receipt.read_bytes(), b"previous-receipt")
                self.assertEqual(len(self.ffmpeg_calls), calls_before)
                await self.assert_clean()

    async def test_output_replace_failure_never_overwrites_the_previous_output_or_receipt(self) -> None:
        from backend.domains.packages import concat_backend
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"previous-output")
        receipt = self.target.parent / "edit_result.json"
        receipt.write_bytes(b"previous-receipt")
        original = os.replace

        def replace(source, destination):
            if Path(destination) == self.target:
                raise PermissionError("target is in use")
            return original(source, destination)

        with mock.patch.object(concat_backend.os, "replace", side_effect=replace):
            with self.assertRaises(ApiError) as caught:
                await self.compose(self.plan(exportBackendFallback=False))
        self.assertIn("concat_failed:", caught.exception.message)
        self.assertEqual(self.target.read_bytes(), b"previous-output")
        self.assertEqual(receipt.read_bytes(), b"previous-receipt")
        await self.assert_clean()

    async def test_second_receipt_replacement_failure_rolls_back_existing_or_absent_output(self) -> None:
        from backend.domains.packages import concat_backend
        self.target.parent.mkdir(parents=True)
        receipt = self.target.parent / "edit_result.json"
        original = os.replace

        def replace(source, destination):
            if Path(destination) == receipt:
                raise PermissionError("receipt is locked")
            return original(source, destination)

        for existing in (True, False):
            if existing:
                self.target.write_bytes(b"previous-output")
                receipt.write_bytes(b"previous-receipt")
            else:
                self.target.unlink(missing_ok=True)
                receipt.unlink(missing_ok=True)
            with self.subTest(existing=existing), mock.patch.object(concat_backend.os, "replace", side_effect=replace):
                with self.assertRaises(ApiError) as caught:
                    await self.compose(self.plan(exportBackendFallback=False))
                self.assertEqual(caught.exception.status_code, 502)
                self.assertIn("concat_failed:", caught.exception.message)
                if existing:
                    self.assertEqual(self.target.read_bytes(), b"previous-output")
                    self.assertEqual(receipt.read_bytes(), b"previous-receipt")
                else:
                    self.assertFalse(self.target.exists())
                    self.assertFalse(receipt.exists())
                self.assertEqual(self.ffmpeg_calls, [])
                await self.assert_clean()

    async def test_receipt_publication_failure_can_fall_back_to_a_consistent_ffmpeg_pair(self) -> None:
        from backend.domains.packages import concat_backend
        original = os.replace
        failed = False

        def replace(source, destination):
            nonlocal failed
            if Path(destination) == self.target.parent / "edit_result.json" and not failed:
                failed = True
                raise PermissionError("receipt lock released before fallback")
            return original(source, destination)

        with mock.patch.object(concat_backend.os, "replace", side_effect=replace):
            result = await self.compose()
        self.assertEqual(result["exportBackend"], "ffmpeg")
        self.assertTrue(result["fallbackReason"].startswith("concat_failed:"))
        self.assertEqual(self.target.read_bytes(), b"\x00\x00\x00\x18ftypmp42FFMPEG")
        receipt_path = self.target.parent / "edit_result.json"
        receipt = json.loads(receipt_path.read_bytes())
        self.assertEqual(receipt["exportBackend"], "ffmpeg")
        self.assertEqual(receipt["outputSha256"], hashlib.sha256(self.target.read_bytes()).hexdigest())
        self.assertEqual(result["editResult"]["sha256"], hashlib.sha256(receipt_path.read_bytes()).hexdigest())
        await self.assert_clean()

    async def test_publication_rollback_preserves_existing_artifacts_without_hardlinks(self) -> None:
        from backend.domains.packages import concat_backend
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"previous-output")
        receipt = self.target.parent / "edit_result.json"
        receipt.write_bytes(b"previous-receipt")
        original = os.replace

        def replace(source, destination):
            if Path(destination) == receipt:
                raise PermissionError("receipt is locked")
            return original(source, destination)

        with mock.patch.object(concat_backend.os, "link", side_effect=OSError("hardlinks unsupported")), \
             mock.patch.object(concat_backend.os, "replace", side_effect=replace):
            with self.assertRaises(ApiError) as caught:
                await self.compose(self.plan(exportBackendFallback=False))
        self.assertIn("concat_failed:", caught.exception.message)
        self.assertEqual(self.target.read_bytes(), b"previous-output")
        self.assertEqual(receipt.read_bytes(), b"previous-receipt")
        await self.assert_clean()

    async def test_persistent_plan_preparation_failure_is_classified_before_any_publication(self) -> None:
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"previous-output")
        receipt = self.target.parent / "edit_result.json"
        receipt.write_bytes(b"previous-receipt")
        plan_path = self.target.parent / "editing_plan_v1.json"
        plan_path.write_bytes(b"previous-plan")
        original = self.runtime._write_editing_plan_receipt
        calls = 0

        async def build(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise ApiError(503, "PROBE_FAILED", "persistent source probe failed")
            return await original(*args, **kwargs)

        with mock.patch.object(self.runtime, "_write_editing_plan_receipt", side_effect=build):
            with self.assertRaises(ApiError) as caught:
                await self.compose(self.plan(emitEditingPlan=True, exportBackendFallback=False))
        self.assertEqual(caught.exception.code, "PACKAGE_COMPOSITION_FAILED")
        self.assertIn("concat_failed:editing_plan_probe_failed", caught.exception.message)
        self.assertEqual(self.target.read_bytes(), b"previous-output")
        self.assertEqual(receipt.read_bytes(), b"previous-receipt")
        self.assertEqual(plan_path.read_bytes(), b"previous-plan")
        self.assertEqual(self.ffmpeg_calls, [])
        self.assertFalse(self.trace.exists())
        await self.assert_clean()

    async def test_persistent_plan_operational_failure_with_fallback_true_reaches_ffmpeg(self) -> None:
        original = self.runtime._write_editing_plan_receipt
        calls = 0

        async def build(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise ApiError(503, "PROBE_FAILED", "persistent source probe failed once")
            return await original(*args, **kwargs)

        with mock.patch.object(self.runtime, "_write_editing_plan_receipt", side_effect=build):
            try:
                result = await self.compose(self.plan(emitEditingPlan=True))
            except Exception as error:
                self.fail(f"persistent plan failure escaped instead of falling back: {type(error).__name__}")
        self.assertEqual(result["exportBackend"], "ffmpeg")
        self.assertEqual(result["fallbackReason"], "concat_failed:editing_plan_probe_failed")
        self.assertEqual(self.target.read_bytes(), b"\x00\x00\x00\x18ftypmp42FFMPEG")
        plan = json.loads((self.target.parent / "editing_plan_v1.json").read_bytes())
        self.assertEqual(result["editingPlan"]["sha256"], editing_plan_sha256(plan))
        self.assertTrue(all(Path(media["path"]).is_file() for media in plan["media"]))
        self.assertFalse(self.trace.exists())
        await self.assert_clean()

    async def test_native_concat_persistent_plan_ignores_external_concat_roots_env(self) -> None:
        with mock.patch.dict(os.environ, {"CONCAT_MCP_ROOTS": str(self.root / "outside-export")}):
            result = await self.compose(self.plan(emitEditingPlan=True, exportBackendFallback=False))
        self.assertEqual(result["exportBackend"], "concat")
        self.assertNotIn("fallbackReason", result)
        self.assertTrue((self.target.parent / "editing_plan_v1.json").is_file())
        self.assertFalse(any("CONCAT_MCP_ROOTS" in warning for warning in result["editingPlan"]["warnings"]))
        await self.assert_clean()

    async def test_persistent_plan_replacement_failure_rolls_back_the_whole_export_bundle(self) -> None:
        from backend.domains.packages import concat_backend
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"previous-output")
        receipt = self.target.parent / "edit_result.json"
        receipt.write_bytes(b"previous-receipt")
        plan_path = self.target.parent / "editing_plan_v1.json"
        plan_path.write_bytes(b"previous-plan")
        media_dir = self.target.parent / "editing_media"
        media_dir.mkdir()
        (media_dir / "previous.mp4").write_bytes(b"previous-media")
        original = os.replace

        def replace(source, destination):
            if Path(destination) == plan_path:
                raise PermissionError("persistent plan locked")
            return original(source, destination)

        with mock.patch.object(concat_backend.os, "replace", side_effect=replace):
            try:
                await self.compose(self.plan(emitEditingPlan=True, exportBackendFallback=False))
            except ApiError as error:
                self.assertIn("concat_failed:", error.message)
            except Exception as error:
                self.fail(f"persistent publication failure escaped without a Concat reason: {type(error).__name__}")
            else:
                self.fail("locked persistent plan unexpectedly published")
        self.assertEqual(self.target.read_bytes(), b"previous-output")
        self.assertEqual(receipt.read_bytes(), b"previous-receipt")
        self.assertEqual(plan_path.read_bytes(), b"previous-plan")
        self.assertEqual({path.name: path.read_bytes() for path in media_dir.iterdir()}, {"previous.mp4": b"previous-media"})
        await self.assert_clean()

    async def test_cleanup_timeout_rolls_back_previous_or_absent_persistent_export_artifacts(self) -> None:
        from backend.domains.packages import concat_backend
        original = concat_backend._McpClient.close
        for existing in (True, False):
            execution, target, snapshots = self.previous_export(f"close-timeout-{existing}", existing, emit=True)
            started = asyncio.Event()
            calls = 0

            async def slow_close(client):
                nonlocal calls
                calls += 1
                await original(client)
                if calls == 1:
                    started.set()
                    await asyncio.Event().wait()

            real_wait = asyncio.wait
            deadline_calls = 0
            observed_timeouts = []

            async def gated_wait(tasks, *, timeout=None, **kwargs):
                nonlocal deadline_calls
                deadline_calls += 1
                observed_timeouts.append(timeout)
                if deadline_calls == 1:
                    return await real_wait(tasks, timeout=None, **kwargs)
                pending = asyncio.create_task(real_wait(tasks, timeout=None, **kwargs))
                gate = asyncio.create_task(started.wait())
                done, _ = await real_wait({pending, gate}, return_when=asyncio.FIRST_COMPLETED)
                if gate in done:
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
                    return await real_wait(tasks, timeout=timeout, **kwargs)
                gate.cancel()
                await asyncio.gather(gate, return_exceptions=True)
                return pending.result()

            with self.subTest(existing=existing), mock.patch.object(concat_backend._McpClient, "close", slow_close), \
                 mock.patch.object(concat_backend.asyncio, "wait", gated_wait), \
                 mock.patch("backend.domains.packages.episode_video_export._COMPOSE_TIMEOUT_SECONDS", 0.8):
                pending = asyncio.create_task(self.compose(
                    self.plan(exportBackendFallback=False, emitEditingPlan=True), execution=execution, child=True, delay=0.5,
                ))
                await asyncio.wait_for(started.wait(), 8)
                self.assertIn(b"FAKE:", target.read_bytes(), "timeout did not exercise the post-publication phase")
                with self.assertRaises(ApiError) as caught:
                    await asyncio.wait_for(pending, 2)
                self.assertEqual(caught.exception.status_code, 504)
                self.assertIn("concat_timeout", caught.exception.message)
                self.assertEqual(observed_timeouts, [0.8, 0.8])
                self.assert_previous_export(target, snapshots, existing, emit=True)
                self.assertEqual(self.ffmpeg_calls, [])
                await self.assert_clean()

    async def test_cancel_during_cleanup_rolls_back_previous_or_absent_persistent_export_artifacts(self) -> None:
        from backend.domains.packages import concat_backend
        original = concat_backend._McpClient.close
        for existing in (True, False):
            execution, target, snapshots = self.previous_export(f"close-cancel-{existing}", existing, emit=True)
            started = asyncio.Event()
            calls = 0

            async def slow_close(client):
                nonlocal calls
                calls += 1
                await original(client)
                if calls == 1:
                    started.set()
                    await asyncio.Event().wait()

            with self.subTest(existing=existing), mock.patch.object(concat_backend._McpClient, "close", slow_close):
                pending = asyncio.create_task(self.compose(
                    self.plan(emitEditingPlan=True), execution=execution, child=True,
                ))
                await asyncio.wait_for(started.wait(), 2)
                self.assertIn(b"FAKE:", target.read_bytes(), "cancellation did not exercise the post-publication phase")
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                self.assert_previous_export(target, snapshots, existing, emit=True)
                self.assertEqual(self.ffmpeg_calls, [])
                await self.assert_clean()

    async def test_process_cleanup_failure_rolls_back_or_falls_back_without_leaking_artifacts(self) -> None:
        from backend.domains.packages import concat_backend
        original = concat_backend._McpClient.close
        for existing in (True, False):
            for fallback in (True, False):
                execution, target, snapshots = self.previous_export(f"close-error-{existing}-{fallback}", existing, emit=True)
                calls = 0

                async def fail_close(client):
                    nonlocal calls
                    calls += 1
                    await original(client)
                    if calls == 1:
                        raise concat_backend.ConcatBackendError("concat_failed:process_tree_cleanup")

                with self.subTest(existing=existing, fallback=fallback), \
                     mock.patch.object(concat_backend._McpClient, "close", fail_close):
                    if fallback:
                        result = await self.compose(self.plan(emitEditingPlan=True), execution=execution, child=True)
                        self.assertEqual(result["exportBackend"], "ffmpeg")
                        self.assertEqual(result["fallbackReason"], "concat_failed:process_tree_cleanup")
                        self.assertEqual(target.read_bytes(), b"\x00\x00\x00\x18ftypmp42FFMPEG")
                        receipt = json.loads((target.parent / "edit_result.json").read_bytes())
                        self.assertEqual(receipt["exportBackend"], "ffmpeg")
                        self.assertEqual(receipt["outputSha256"], hashlib.sha256(target.read_bytes()).hexdigest())
                    else:
                        calls_before = len(self.ffmpeg_calls)
                        with self.assertRaises(ApiError) as caught:
                            await self.compose(self.plan(emitEditingPlan=True, exportBackendFallback=False),
                                               execution=execution, child=True)
                        self.assertIn("concat_failed:process_tree_cleanup", caught.exception.message)
                        self.assert_previous_export(target, snapshots, existing, emit=True)
                        self.assertEqual(len(self.ffmpeg_calls), calls_before)
                    await self.assert_clean()

    async def test_job_cleanup_failure_rolls_back_or_falls_back_even_after_the_job_was_removed(self) -> None:
        from backend.domains.packages import concat_backend
        original = concat_backend._remove_job
        for existing in (True, False):
            for fallback in (True, False):
                execution, target, snapshots = self.previous_export(f"job-error-{existing}-{fallback}", existing, emit=True)
                calls = 0

                async def fail_remove(root, export_root):
                    nonlocal calls
                    calls += 1
                    await original(root, export_root)
                    if calls == 1:
                        raise concat_backend.ConcatBackendError("concat_failed:job_cleanup")

                with self.subTest(existing=existing, fallback=fallback), \
                     mock.patch.object(concat_backend, "_remove_job", side_effect=fail_remove):
                    if fallback:
                        result = await self.compose(self.plan(emitEditingPlan=True), execution=execution)
                        self.assertEqual(result["exportBackend"], "ffmpeg")
                        self.assertEqual(result["fallbackReason"], "concat_failed:job_cleanup")
                        self.assertEqual(target.read_bytes(), b"\x00\x00\x00\x18ftypmp42FFMPEG")
                        self.assertEqual(json.loads((target.parent / "edit_result.json").read_bytes())["exportBackend"], "ffmpeg")
                    else:
                        calls_before = len(self.ffmpeg_calls)
                        with self.assertRaises(ApiError) as caught:
                            await self.compose(self.plan(emitEditingPlan=True, exportBackendFallback=False), execution=execution)
                        self.assertIn("concat_failed:job_cleanup", caught.exception.message)
                        self.assert_previous_export(target, snapshots, existing, emit=True)
                        self.assertEqual(len(self.ffmpeg_calls), calls_before)
                    await self.assert_clean()

    async def test_partial_backup_disposal_retries_without_reverting_committed_artifacts(self) -> None:
        from backend.domains.packages import concat_backend
        execution, target, _snapshots = self.previous_export("backup-disposal-transient", True, emit=True)
        original = concat_backend.shutil.rmtree
        attempts = 0

        def remove(path, *args, **kwargs):
            nonlocal attempts
            if Path(path).name.startswith(".concat-backup-"):
                attempts += 1
                if attempts == 1:
                    (Path(path) / "0").unlink()
                    raise PermissionError("transient backup cleanup lock")
            return original(path, *args, **kwargs)

        with mock.patch.object(concat_backend.shutil, "rmtree", side_effect=remove):
            try:
                result = await self.compose(self.plan(emitEditingPlan=True, exportBackendFallback=False), execution=execution)
            except Exception as error:
                self.fail(f"partial disposal changed a committed export into {type(error).__name__}")
        self.assertEqual(result["exportBackend"], "concat")
        self.assertIn(b"FAKE:", target.read_bytes())
        self.assertEqual(attempts, 2)
        receipt = json.loads((target.parent / "edit_result.json").read_bytes())
        self.assertEqual(receipt["outputSha256"], hashlib.sha256(target.read_bytes()).hexdigest())
        persistent = json.loads((target.parent / "editing_plan_v1.json").read_bytes())
        self.assertEqual(result["editingPlan"]["sha256"], editing_plan_sha256(persistent))
        self.assertEqual(self.ffmpeg_calls, [])
        await self.assert_clean()

    async def test_permanent_postcommit_backup_lock_keeps_a_consistent_export_and_reports_gc_warning(self) -> None:
        from backend.domains.packages import concat_backend
        execution, target, snapshots = self.previous_export("backup-disposal-permanent", True, emit=False)
        original = concat_backend.shutil.rmtree
        attempts = 0

        def remove(path, *args, **kwargs):
            nonlocal attempts
            if Path(path).name.startswith(".concat-backup-"):
                attempts += 1
                (Path(path) / "0").unlink(missing_ok=True)
                raise PermissionError("persistent backup cleanup lock")
            return original(path, *args, **kwargs)

        messages = io.StringIO()
        with mock.patch.object(concat_backend.shutil, "rmtree", side_effect=remove), \
             contextlib.redirect_stderr(messages):
            try:
                result = await self.compose(self.plan(exportBackendFallback=False), execution=execution)
            except Exception as error:
                self.fail(f"postcommit disposal triggered rollback or fallback: {type(error).__name__}")
        self.assertEqual(result["exportBackend"], "concat")
        self.assertEqual(attempts, 3)
        self.assertIn("concat_failed:backup_cleanup", messages.getvalue())
        self.assertIn(b"FAKE:", target.read_bytes())
        receipt_path = target.parent / "edit_result.json"
        receipt = json.loads(receipt_path.read_bytes())
        self.assertEqual(receipt["outputSha256"], hashlib.sha256(target.read_bytes()).hexdigest())
        self.assertEqual(result["editResult"]["sha256"], hashlib.sha256(receipt_path.read_bytes()).hexdigest())
        self.assertEqual(self.ffmpeg_calls, [])
        self.assertEqual(list(target.parent.glob(".concat-job-*")), [])
        backups = list(target.parent.glob(".concat-backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "1").read_bytes(), snapshots["edit_result.json"])
        self.assertTrue(backups[0].resolve().is_relative_to(self.runtime._export_root))
        original(backups[0])
        await self.assert_clean()

    async def test_failed_rollback_preserves_backups_and_can_retry_only_unrestored_artifacts(self) -> None:
        from backend.domains.packages import concat_backend
        execution, target, snapshots = self.previous_export("cleanup-rollback-recovery", True, emit=False)
        original_close = concat_backend._McpClient.close
        original_publication = concat_backend._Publication
        original_replace = os.replace
        publications = []
        closes = 0

        def publication(root):
            created = original_publication(root)
            publications.append(created)
            return created

        async def close(client):
            nonlocal closes
            closes += 1
            await original_close(client)
            if closes == 1:
                raise concat_backend.ConcatBackendError("concat_failed:process_tree_cleanup")

        def replace(source, destination):
            if Path(source).parent.name.startswith(".concat-backup-") and Path(destination) == target:
                raise PermissionError("old output cannot be restored yet")
            return original_replace(source, destination)

        with mock.patch.object(concat_backend, "_Publication", side_effect=publication), \
             mock.patch.object(concat_backend._McpClient, "close", close), \
             mock.patch.object(concat_backend.os, "replace", side_effect=replace):
            with self.assertRaises(ApiError) as caught:
                await self.compose(self.plan(exportBackendFallback=False), execution=execution)
        self.assertIn("concat_failed:publication_rollback", caught.exception.message)
        self.assertTrue(caught.exception.message.endswith("concat_failed:publication_rollback"))
        backups = list(target.parent.glob(".concat-backup-*"))
        self.assertEqual(len(backups), 1, "failed rollback erased recoverable previous artifacts")
        self.assertEqual((backups[0] / "0").read_bytes(), snapshots["episode.mp4"])
        self.assertEqual((target.parent / "edit_result.json").read_bytes(), snapshots["edit_result.json"])
        self.assertEqual(list(target.parent.glob(".concat-job-*")), [])
        self.assertEqual(self.ffmpeg_calls, [])
        publications[0].rollback()
        publications[0].discard()
        self.assert_previous_export(target, snapshots, True, emit=False)
        await self.assert_clean()

    async def test_replacement_failure_and_failed_rollback_keep_recovery_material(self) -> None:
        from backend.domains.packages import concat_backend
        execution, target, snapshots = self.previous_export("replacement-rollback-recovery", True, emit=False)
        original_publication = concat_backend._Publication
        original_replace = os.replace
        publications = []

        def publication(root):
            created = original_publication(root)
            publications.append(created)
            return created

        def replace(source, destination):
            if Path(destination) == target.parent / "edit_result.json":
                raise PermissionError("cannot publish receipt")
            if Path(source).parent.name.startswith(".concat-backup-") and Path(destination) == target:
                raise PermissionError("cannot restore previous video yet")
            return original_replace(source, destination)

        with mock.patch.object(concat_backend, "_Publication", side_effect=publication), \
             mock.patch.object(concat_backend.os, "replace", side_effect=replace):
            with self.assertRaises(ApiError) as caught:
                await self.compose(self.plan(exportBackendFallback=False), execution=execution)
        self.assertIn("concat_failed:publication_rollback", caught.exception.message)
        self.assertTrue(caught.exception.message.endswith("concat_failed:publication_rollback"))
        backups = list(target.parent.glob(".concat-backup-*"))
        self.assertEqual(len(backups), 1, "publication failure erased its failed-rollback backups")
        self.assertEqual((backups[0] / "0").read_bytes(), snapshots["episode.mp4"])
        self.assertEqual((target.parent / "edit_result.json").read_bytes(), snapshots["edit_result.json"])
        self.assertEqual(self.ffmpeg_calls, [])
        publications[0].rollback()
        publications[0].discard()
        self.assert_previous_export(target, snapshots, True, emit=False)
        await self.assert_clean()

    async def test_failed_backup_disposal_after_rollback_does_not_mask_the_original_cleanup_error(self) -> None:
        from backend.domains.packages import concat_backend
        execution, target, snapshots = self.previous_export("rollback-gc-warning", True, emit=False)
        original_close = concat_backend._McpClient.close
        original_remove = concat_backend.shutil.rmtree
        closes = 0

        async def close(client):
            nonlocal closes
            closes += 1
            await original_close(client)
            if closes == 1:
                raise concat_backend.ConcatBackendError("concat_failed:process_tree_cleanup")

        def remove(path, *args, **kwargs):
            if Path(path).name.startswith(".concat-backup-"):
                raise PermissionError("rollback backup GC is locked")
            return original_remove(path, *args, **kwargs)

        messages = io.StringIO()
        with mock.patch.object(concat_backend._McpClient, "close", close), \
             mock.patch.object(concat_backend.shutil, "rmtree", side_effect=remove), \
             contextlib.redirect_stderr(messages):
            try:
                await self.compose(self.plan(exportBackendFallback=False), execution=execution)
            except ApiError as error:
                self.assertIn("concat_failed:process_tree_cleanup", error.message)
            except Exception as error:
                self.fail(f"backup disposal masked the original error: {type(error).__name__}")
            else:
                self.fail("failed process cleanup unexpectedly succeeded")
        self.assert_previous_export(target, snapshots, True, emit=False)
        self.assertIn("concat_failed:backup_cleanup", messages.getvalue())
        self.assertEqual(self.ffmpeg_calls, [])
        for root in target.parent.glob(".concat-backup-*"):
            self.assertTrue(root.resolve().is_relative_to(self.runtime._export_root))
            original_remove(root)
        await self.assert_clean()

    async def test_postcommit_cancel_callback_and_deadline_cannot_turn_success_into_fallback_or_rollback(self) -> None:
        from backend.domains.packages import concat_backend
        original = concat_backend._Publication.discard
        deadline = 3.0
        for mode in ("task", "callback", "deadline"):
            cancelled = False
            execution, target, _snapshots = self.previous_export(f"postcommit-{mode}", True, emit=False)
            execution = PackageExecution("drama_studio", execution.package_run_id, self.owner, self.owner.user_id,
                                         is_cancel_requested=lambda: cancelled)
            injected = False
            started = 0.0

            def discard(publication):
                nonlocal cancelled, injected
                original(publication)
                if not injected:
                    injected = True
                    if mode == "task":
                        pending.cancel()
                    elif mode == "callback":
                        cancelled = True
                    else:
                        # Block past the deadline measured from the start of
                        # this compose, without assuming how fast the fake
                        # export itself is. The publication commit has
                        # already happened before discard runs.
                        time.sleep(max(deadline - (time.monotonic() - started), 0.0) + 0.2)

            with self.subTest(mode=mode), mock.patch.object(concat_backend._Publication, "discard", discard), \
                 mock.patch("backend.domains.packages.episode_video_export._COMPOSE_TIMEOUT_SECONDS", deadline):
                started = time.monotonic()
                pending = asyncio.create_task(self.compose(self.plan(exportBackendFallback=False), execution=execution))
                try:
                    result = await pending
                except BaseException as error:
                    self.fail(f"committed export became {type(error).__name__} in {mode} mode")
                self.assertTrue(injected)
                self.assertEqual(result["exportBackend"], "concat")
                self.assertNotIn("fallbackReason", result)
                self.assertIn(b"FAKE:", target.read_bytes())
                receipt = json.loads((target.parent / "edit_result.json").read_bytes())
                self.assertEqual(receipt["outputSha256"], hashlib.sha256(target.read_bytes()).hexdigest())
                self.assertEqual(self.ffmpeg_calls, [])
                await self.assert_clean()

    async def test_materialized_concat_assets_are_cleaned_inside_the_job_before_publication_commits(self) -> None:
        from backend.domains.packages import concat_backend
        materialized: list[Path] = []
        original_remove = concat_backend.shutil.rmtree

        async def materialize(_reference, _kind, _execution, directory, name):
            path = directory / f"{name}.mp4"
            path.write_bytes(self.source_one.read_bytes())
            materialized.append(path)
            return path

        def remove(path, *args, **kwargs):
            if Path(path).name.startswith(".nle-"):
                raise PermissionError("postcommit legacy workspace cleanup is locked")
            return original_remove(path, *args, **kwargs)

        with mock.patch.object(self.runtime, "_materialize_story_media", side_effect=materialize), \
             mock.patch.object(concat_backend.shutil, "rmtree", side_effect=remove):
            try:
                result = await self.compose(self.plan(exportBackendFallback=False, segments=[{
                    "runId": "source-run", "files": ["/api/v1/self/assets/synthetic/versions/1/media"],
                }]))
            except Exception as error:
                self.fail(f"materialized asset cleanup escaped the commit boundary: {type(error).__name__}")
        root = Path(next(item["root"] for item in self.events() if item["event"] == "started"))
        self.assertTrue(materialized)
        self.assertTrue(all(path.is_relative_to(root) and not path.exists() for path in materialized))
        self.assertEqual(result["exportBackend"], "concat")
        self.assertEqual(self.ffmpeg_calls, [])
        await self.assert_clean()

    async def test_failed_rollback_still_allows_the_required_ffmpeg_fallback_and_keeps_recovery_material(self) -> None:
        from backend.domains.packages import concat_backend
        execution, target, snapshots = self.previous_export("rollback-ffmpeg-fallback", True, emit=False)
        original_close = concat_backend._McpClient.close
        original_replace = os.replace
        closes = 0

        async def close(client):
            nonlocal closes
            closes += 1
            await original_close(client)
            if closes == 1:
                raise concat_backend.ConcatBackendError("concat_failed:process_tree_cleanup")

        def replace(source, destination):
            if Path(source).parent.name.startswith(".concat-backup-") and Path(destination) == target:
                raise PermissionError("old output restore is locked")
            return original_replace(source, destination)

        with mock.patch.object(concat_backend._McpClient, "close", close), \
             mock.patch.object(concat_backend.os, "replace", side_effect=replace):
            result = await self.compose(self.plan(), execution=execution)
        self.assertEqual(result["exportBackend"], "ffmpeg")
        self.assertEqual(result["fallbackReason"], "concat_failed:publication_rollback")
        self.assertEqual(target.read_bytes(), b"\x00\x00\x00\x18ftypmp42FFMPEG")
        receipt = json.loads((target.parent / "edit_result.json").read_bytes())
        self.assertEqual(receipt["exportBackend"], "ffmpeg")
        self.assertEqual(receipt["outputSha256"], hashlib.sha256(target.read_bytes()).hexdigest())
        backups = list(target.parent.glob(".concat-backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "0").read_bytes(), snapshots["episode.mp4"])
        self.assertEqual(list(target.parent.glob(".concat-job-*")), [])
        self.assertTrue(backups[0].resolve().is_relative_to(self.runtime._export_root))
        concat_backend.shutil.rmtree(backups[0])
        await self.assert_clean()

    async def test_timeout_and_cancel_keep_the_original_outcome_when_rollback_is_locked(self) -> None:
        from backend.domains.packages import concat_backend
        original_close = concat_backend._McpClient.close
        original_publication = concat_backend._Publication
        original_replace = os.replace
        for cancel in (True, False):
            execution, target, snapshots = self.previous_export(f"rollback-lock-{cancel}", True, emit=False)
            started = asyncio.Event()
            closes = 0
            publications = []

            def publication(root):
                created = original_publication(root)
                publications.append(created)
                return created

            async def close(client):
                nonlocal closes
                closes += 1
                await original_close(client)
                if closes == 1:
                    started.set()
                    await asyncio.Event().wait()

            def replace(source, destination):
                if Path(source).parent.name.startswith(".concat-backup-") and Path(destination) == target:
                    raise PermissionError("prior output restore is locked")
                return original_replace(source, destination)

            with self.subTest(cancel=cancel), mock.patch.object(concat_backend, "_Publication", side_effect=publication), \
                 mock.patch.object(concat_backend._McpClient, "close", close), \
                 mock.patch.object(concat_backend.os, "replace", side_effect=replace), \
                 mock.patch("backend.domains.packages.episode_video_export._COMPOSE_TIMEOUT_SECONDS", 2.0):
                pending = asyncio.create_task(self.compose(self.plan(exportBackendFallback=False), execution=execution))
                await asyncio.wait_for(started.wait(), 2)
                if cancel:
                    pending.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await pending
                else:
                    with self.assertRaises(ApiError) as caught:
                        await pending
                    self.assertEqual(caught.exception.status_code, 504)
                    self.assertIn("concat_timeout", caught.exception.message)
                self.assertEqual(list(target.parent.glob(".concat-job-*")), [])
                backups = list(target.parent.glob(".concat-backup-*"))
                self.assertEqual(len(backups), 1)
                self.assertEqual((backups[0] / "0").read_bytes(), snapshots["episode.mp4"])
                self.assertEqual((target.parent / "edit_result.json").read_bytes(), snapshots["edit_result.json"])
                self.assertEqual(self.ffmpeg_calls, [])
            publications[0].rollback()
            publications[0].discard()
            self.assert_previous_export(target, snapshots, True, emit=False)
            await self.assert_clean()

    async def test_new_persistent_plan_publication_failure_removes_all_new_artifacts(self) -> None:
        from backend.domains.packages import concat_backend
        original = os.replace

        def replace(source, destination):
            if Path(destination) == self.target.parent / "editing_plan_v1.json":
                raise PermissionError("persistent plan locked")
            return original(source, destination)

        with mock.patch.object(concat_backend.os, "replace", side_effect=replace):
            with self.assertRaises(ApiError) as caught:
                await self.compose(self.plan(emitEditingPlan=True, exportBackendFallback=False))
        self.assertIn("concat_failed:", caught.exception.message)
        self.assertFalse(self.target.exists())
        self.assertFalse((self.target.parent / "edit_result.json").exists())
        self.assertFalse((self.target.parent / "editing_plan_v1.json").exists())
        self.assertFalse((self.target.parent / "editing_media").exists())
        await self.assert_clean()

    async def test_cancel_or_timeout_in_persistent_plan_preparation_publishes_nothing(self) -> None:
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"previous-output")
        receipt = self.target.parent / "edit_result.json"
        receipt.write_bytes(b"previous-receipt")
        original = self.runtime._write_editing_plan_receipt
        for cancel in (True, False):
            started = asyncio.Event()
            calls = 0

            async def build(*args, **kwargs):
                nonlocal calls
                calls += 1
                result = await original(*args, **kwargs)
                if calls == 2:
                    started.set()
                    await asyncio.Event().wait()
                return result

            with self.subTest(cancel=cancel), mock.patch.object(self.runtime, "_write_editing_plan_receipt", side_effect=build), \
                 mock.patch("backend.domains.packages.episode_video_export._COMPOSE_TIMEOUT_SECONDS", 0.9):
                pending = asyncio.create_task(self.compose(self.plan(emitEditingPlan=True, exportBackendFallback=False)))
                await asyncio.wait_for(started.wait(), 2)
                if cancel:
                    pending.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await pending
                else:
                    with self.assertRaises(ApiError) as caught:
                        await pending
                    self.assertEqual(caught.exception.status_code, 504)
                self.assertEqual(self.target.read_bytes(), b"previous-output")
                self.assertEqual(receipt.read_bytes(), b"previous-receipt")
                self.assertFalse((self.target.parent / "editing_plan_v1.json").exists())
                self.assertFalse((self.target.parent / "editing_media").exists())
                self.assertFalse(self.trace.exists())
                await self.assert_clean()

    async def test_receipt_stage_failure_prevents_output_publication(self) -> None:
        from backend.domains.packages import concat_backend
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"previous-output")
        with mock.patch.object(concat_backend, "_stage_receipt", side_effect=OSError("disk full")):
            with self.assertRaises(ApiError) as caught:
                await self.compose(self.plan(exportBackendFallback=False))
        self.assertIn("concat_failed:", caught.exception.message)
        self.assertEqual(self.target.read_bytes(), b"previous-output")
        await self.assert_clean()

    async def test_quoted_command_override_is_executed_without_a_shell(self) -> None:
        command = f'"{sys.executable}" "{Path(__file__).parent / "fixtures" / "fake_concat_mcp.py"}" --trace "{self.trace}"'
        with mock.patch.dict(os.environ, {"CONCAT_MCP_COMMAND": command}):
            result = await self.runtime.write_export(self.plan(), self.execution)
        self.assertEqual(result["exportBackend"], "concat")
        await self.assert_clean()

    async def test_v1_sixty_second_neighbor_and_clip_count_boundary(self) -> None:
        result = await self.compose(self.plan(segments=[{"runId": "source-run", "files": [self.urls[0]]}] * 15))
        self.assertEqual(result["exportBackend"], "concat")
        self.probe_overrides["one.mp4"] = {"format": {"duration": "0.5"}, "streams": [
            {"index": 0, "codec_type": "video", "width": 720, "height": 1280, "r_frame_rate": "24/1"}, {"index": 1, "codec_type": "audio"},
        ]}
        self.peer_duration = 0.5
        for count, backend in ((60, "concat"), (61, "ffmpeg")):
            with self.subTest(count=count):
                result = await self.compose(self.plan(segments=[{"runId": "source-run", "files": [self.urls[0]]}] * count))
                self.assertEqual(result["exportBackend"], backend)
                if count == 61:
                    self.assertEqual(result["fallbackReason"], "unsupported_feature:editing_plan_invalid")
        await self.assert_clean()

    async def test_v1_caption_limit_falls_back_instead_of_silently_dropping_cues(self) -> None:
        result = await self.compose(self.plan(overlays=[
            {"type": "text", "text": f"cue-{index}", "startSec": 0, "endSec": 1} for index in range(151)
        ]))
        self.assertEqual(result["exportBackend"], "ffmpeg")
        self.assertEqual(result["fallbackReason"], "unsupported_feature:editing_plan_invalid")
        self.assertFalse(self.trace.exists())
        await self.assert_clean()

    async def test_partial_job_directory_creation_failure_cleans_up_and_falls_back(self) -> None:
        original = Path.mkdir

        def mkdir(path, *args, **kwargs):
            if path.name == "concat" and path.parent.name.startswith(".concat-job-"):
                original(path.parent, parents=True, exist_ok=True)
                raise OSError("cannot create project directory")
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, "mkdir", mkdir):
            try:
                result = await self.compose()
            except Exception as error:
                self.fail(f"job creation escaped instead of falling back: {type(error).__name__}")
        self.assertEqual(result["exportBackend"], "ffmpeg")
        self.assertTrue(result["fallbackReason"].startswith("concat_failed:"))
        await self.assert_clean()

    async def test_transient_job_cleanup_lock_is_retried_after_the_tree_exits(self) -> None:
        from backend.domains.packages import concat_backend
        original = concat_backend.shutil.rmtree
        attempts = 0

        def remove(path, *args, **kwargs):
            nonlocal attempts
            if Path(path).name.startswith(".concat-job-"):
                attempts += 1
                if attempts == 1:
                    raise PermissionError("transient closed handle")
            return original(path, *args, **kwargs)

        with mock.patch.object(concat_backend.shutil, "rmtree", side_effect=remove):
            try:
                result = await self.compose()
            except Exception as error:
                self.fail(f"transient cleanup lock escaped instead of retrying: {type(error).__name__}")
        self.assertEqual(result["exportBackend"], "concat")
        self.assertGreaterEqual(attempts, 2)
        await self.assert_clean()

    async def test_source_probe_api_failure_or_timeout_can_fall_back(self) -> None:
        for status, reason in ((503, "concat_failed:editing_plan_probe_failed"), (504, "concat_timeout")):
            with self.subTest(status=status), mock.patch.object(
                self.runtime, "_probe_media_info", side_effect=ApiError(status, "PROBE_FAILED", "probe failed"),
            ):
                try:
                    result = await self.compose()
                except Exception as error:
                    self.fail(f"source probe escaped instead of falling back: {type(error).__name__}")
                self.assertEqual(result["exportBackend"], "ffmpeg")
                self.assertEqual(result["fallbackReason"], reason)
                await self.assert_clean()

    async def test_parent_lookup_uses_the_same_concat_deadline_not_an_unbounded_preflight(self) -> None:
        started = asyncio.Event()

        async def lookup(_run_id):
            started.set()
            await asyncio.Event().wait()

        with mock.patch.object(self.runtime._packages, "get_package_run", side_effect=lookup), \
             mock.patch("backend.domains.packages.episode_video_export._COMPOSE_TIMEOUT_SECONDS", 0.1):
            try:
                await asyncio.wait_for(self.compose(self.plan(exportBackendFallback=False)), 1)
            except ApiError as error:
                self.assertEqual(error.status_code, 504)
                self.assertIn("concat_timeout", error.message)
            except TimeoutError:
                self.fail("parent lookup escaped the concat deadline")
            else:
                self.fail("parent lookup unexpectedly completed")
        self.assertTrue(started.is_set())
        self.assertFalse(self.trace.exists())
        self.assertEqual(self.ffmpeg_calls, [])

    async def test_execution_cancellation_also_interrupts_parent_lookup(self) -> None:
        started = asyncio.Event()
        cancelled = False

        async def lookup(_run_id):
            started.set()
            await asyncio.Event().wait()

        execution = PackageExecution("drama_studio", "concat-run", self.owner, self.owner.user_id,
                                     is_cancel_requested=lambda: cancelled)
        with mock.patch.object(self.runtime._packages, "get_package_run", side_effect=lookup):
            pending = asyncio.create_task(self.compose(self.plan(exportBackendFallback=False), execution=execution))
            await asyncio.wait_for(started.wait(), 1)
            cancelled = True
            try:
                await asyncio.wait_for(pending, 1)
            except asyncio.CancelledError:
                pass
            except TimeoutError:
                self.fail("parent lookup ignored the execution cancellation callback")
            else:
                self.fail("cancelled parent lookup unexpectedly completed")
        self.assertFalse(self.trace.exists())
        self.assertEqual(self.ffmpeg_calls, [])

    async def test_non_array_overlays_fall_back_as_invalid_plans_not_500_or_silent_loss(self) -> None:
        for overlays in (42, {}, "not-an-array"):
            with self.subTest(overlays=overlays):
                try:
                    result = await self.compose(self.plan(overlays=overlays))
                except Exception as error:
                    self.fail(f"invalid overlay container escaped instead of falling back: {type(error).__name__}")
                self.assertEqual(result["exportBackend"], "ffmpeg")
                self.assertEqual(result["fallbackReason"], "unsupported_feature:editing_plan_invalid")
                await self.assert_clean()


class ConcatAudioTailTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ffmpeg = shutil.which("ffmpeg")
        self.ffprobe = shutil.which("ffprobe")
        if not self.ffmpeg or not self.ffprobe:
            self.skipTest("ffmpeg and ffprobe are required for audio-tail fixtures")
        self.owner = Principal("tail-owner", "Owner", "user", True, package_ids=("drama_studio",))
        self.execution = PackageExecution("drama_studio", "tail-run", self.owner, self.owner.user_id)
        self.sources = self.root / "runs" / "source-run" / "outputs" / "media"
        self.sources.mkdir(parents=True)
        self.source = self.sources / "tail-source.mp4"
        repo = MemoryPackageRepo()
        parent = SimpleNamespace(package_id="drama_studio", owner_user_id=self.owner.user_id)
        lookup = mock.patch.object(repo, "get_package_run", mock.AsyncMock(return_value=parent))
        lookup.start()
        self.addCleanup(lookup.stop)
        child = SimpleNamespace(
            runId="source-run", status="completed", ownerUserId=self.owner.user_id, packageRunId="source-parent",
            outputs=[{"key": "result", "value": {"result": {"__zaneRuntime": "media", "mediaKind": "video", "items": [
                {"kind": "video", "locator": {"type": "url", "value": f"/api/v1/runs/source-run/media/{self.source.name}"}}
            ]}}}], workflow={"steps": [{"id": "result", "outputs": []}]}, steps=[],
        )
        self.runtime = PackageRuntime(
            None, SimpleNamespace(get_run=mock.AsyncMock(return_value=child)), None, repo, data_dir=self.root,
        )
        self.target = self.runtime._export_path(self.execution.package_run_id, "episode.mp4")

    def make_source(self, *, silent_tail: bool = False) -> None:
        command = [
            self.ffmpeg, "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=24:d=8",
        ]
        if silent_tail:
            command += ["-f", "lavfi", "-i", "sine=frequency=443:sample_rate=48000:duration=7.969"]
            command += ["-af", "apad=whole_dur=8"]
        else:
            command += ["-f", "lavfi", "-i", "sine=frequency=443:sample_rate=48000:duration=8"]
        command += [
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", "-ac", "2", str(self.source),
        ]
        subprocess.run(command, check=True, capture_output=True)

    def make_truncated_output(self, path: Path, *, audio_seconds: float = 7.969) -> None:
        video_only = self.root / "video-only.mp4"
        audio_only = self.root / "audio-only.m4a"
        subprocess.run([
            self.ffmpeg, "-v", "error", "-y", "-i", str(self.source), "-an", "-c:v", "copy", str(video_only),
        ], check=True, capture_output=True)
        subprocess.run([
            self.ffmpeg, "-v", "error", "-y", "-i", str(self.source), "-vn", "-t", str(audio_seconds),
            "-c:a", "aac", "-ar", "48000", "-ac", "2", str(audio_only),
        ], check=True, capture_output=True)
        subprocess.run([
            self.ffmpeg, "-v", "error", "-y", "-i", str(video_only), "-i", str(audio_only),
            "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-movflags", "+faststart", str(path),
        ], check=True, capture_output=True)

    def command(self, output_template: Path) -> str:
        return json.dumps([
            sys.executable, str(Path(__file__).parent / "fixtures" / "fake_concat_mcp.py"),
            "--trace", str(self.root / "peer.jsonl"), "--mode", "done", "--delay", "0",
            "--media-duration", "8.0", "--output-template", str(output_template),
        ])

    def probe_streams(self, path: Path) -> dict:
        raw = subprocess.check_output([
            self.ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path),
        ])
        return json.loads(raw.decode("utf-8"))

    def audio_duration(self, path: Path) -> float:
        probe = self.probe_streams(path)
        audio = next(stream for stream in probe["streams"] if stream.get("codec_type") == "audio")
        return float(audio.get("duration") or probe["format"]["duration"])

    def decode_audio(self, path: Path, start: float, seconds: float) -> bytes:
        return subprocess.check_output([
            self.ffmpeg, "-v", "error", "-ss", f"{start:.6f}", "-t", f"{seconds:.6f}",
            "-i", str(path), "-vn", "-f", "s16le", "-ar", "48000", "-ac", "1", "-",
        ])

    @staticmethod
    def rms_dbfs(pcm: bytes) -> float:
        count = len(pcm) // 2
        if count == 0:
            return float("-inf")
        samples = struct.unpack("<" + "h" * count, pcm[:count * 2])
        rms = math.sqrt(sum(float(sample) * float(sample) for sample in samples) / count)
        return 20 * math.log10(rms / 32768.0) if rms > 0 else float("-inf")

    @staticmethod
    def best_correlation(left: bytes, right: bytes, max_lag: int = 4096) -> float:
        left_samples = struct.unpack("<" + "h" * (len(left) // 2), left[:len(left) // 2 * 2])
        right_samples = struct.unpack("<" + "h" * (len(right) // 2), right[:len(right) // 2 * 2])
        if not left_samples or not right_samples:
            return 0.0
        best = 0.0
        for lag in range(-max_lag, max_lag + 1):
            left_start = max(0, lag)
            right_start = max(0, -lag)
            overlap = min(len(left_samples) - left_start, len(right_samples) - right_start)
            if overlap < max(1, min(len(left_samples), len(right_samples)) // 2):
                continue
            x = left_samples[left_start:left_start + overlap]
            y = right_samples[right_start:right_start + overlap]
            mean_x = sum(x) / overlap
            mean_y = sum(y) / overlap
            numerator = sum((a - mean_x) * (b - mean_y) for a, b in zip(x, y))
            denominator = math.sqrt(sum((a - mean_x) ** 2 for a in x) * sum((b - mean_y) ** 2 for b in y))
            if denominator:
                best = max(best, numerator / denominator)
        return best

    async def compose_direct(self, plan: dict, output_template: Path) -> dict:
        with mock.patch.dict(os.environ, {"CONCAT_MCP_COMMAND": self.command(output_template)}):
            return await self.runtime._concat_export(plan, self.execution, plan["segments"])

    async def test_real_source_tail_fills_truncated_concat_master_and_receipt(self) -> None:
        self.make_source()
        output_template = self.root / "truncated.mp4"
        self.make_truncated_output(output_template)
        before_audio = self.audio_duration(output_template)
        self.assertLess(before_audio, 8.0 - 0.02)
        result = await self.compose_direct(
            {"kind": "episode-video", "title": "tail", "exportBackend": "concat", "audioLimiter": False,
             "segments": [{"runId": "source-run", "files": [f"/api/v1/runs/source-run/media/{self.source.name}"]}]},
            output_template,
        )
        self.assertEqual(result["exportBackend"], "concat")
        after_audio = self.audio_duration(self.target)
        self.assertGreaterEqual(after_audio, 8.0 - 0.002)
        receipt = json.loads((self.target.parent / "edit_result.json").read_bytes())
        pad_ms = receipt["audioTailPadMs"]
        self.assertGreaterEqual(pad_ms, 20)
        self.assertLessEqual(pad_ms, 40)
        self.assertEqual(result["audioTailPadMs"], pad_ms)
        source = receipt["audioTailPadSource"]
        self.assertEqual(source["method"], "last-clip-source-audio")
        self.assertGreater(source["sourceRmsDbfs"], -40)
        source_tail = self.decode_audio(self.source, source["sourceStartSec"], source["sourceEndSec"] - source["sourceStartSec"])
        output_tail = self.decode_audio(self.target, source["sourceStartSec"], source["sourceEndSec"] - source["sourceStartSec"])
        self.assertGreater(self.rms_dbfs(output_tail), -40)
        self.assertGreater(self.best_correlation(source_tail, output_tail), 0.65)
        self.assertIn("qc", receipt)
        self.assertFalse(receipt["qc"]["releaseBlocked"])

    async def test_silent_or_missing_tail_fails_closed_with_blocking_receipt(self) -> None:
        self.make_source(silent_tail=True)
        output_template = self.root / "truncated-silent.mp4"
        self.make_truncated_output(output_template)
        from backend.domains.packages.concat_backend import ConcatBackendError
        with self.assertRaises(ConcatBackendError) as caught:
            await self.compose_direct(
                {"kind": "episode-video", "title": "tail", "exportBackend": "concat", "audioLimiter": False,
                 "segments": [{"runId": "source-run", "files": [f"/api/v1/runs/source-run/media/{self.source.name}"]}]},
                output_template,
            )
        self.assertEqual(caught.exception.reason, "concat_failed:audio_tail_truncated")
        receipt = json.loads((self.target.parent / "edit_result.json").read_bytes())
        self.assertGreaterEqual(receipt["audioTailTruncatedMs"], 20)
        self.assertLessEqual(receipt["audioTailTruncatedMs"], 40)
        self.assertTrue(receipt["releaseBlocked"])
        self.assertFalse(receipt["qc"]["passed"])
        self.assertTrue(receipt["qc"]["releaseBlocked"])


if __name__ == "__main__":
    unittest.main()
