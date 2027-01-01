"""Host-only Concat 0.2.14 stdio exports; no package worker process capability.

CONCAT_MCP_COMMAND accepts an executable path, a quoted command, or a JSON argv
array (useful for offline peers). Arguments --mcp headless are always appended.
The build reference is documentation, not a commit reported by the running MCP:
https://github.com/jub0t/Concat/blob/ef21b1520bb7/docs/MCP.md
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import threading
from typing import Any
from uuid import uuid4

from backend.core.logging import log
from backend.js_worker.process_limits import JobObjectGuard, assign_process, create_job_object

from .editing_plan import editing_plan_sha256, validate_editing_plan

DEFAULT_COMMAND = "C:/Users/Windows11/AppData/Local/Programs/Concat/concat.exe"
PROTOCOL_VERSION = "2025-06-18"
BUILD_COMMIT = "ef21b1520bb7"
BUILD_COMMIT_SOURCE = (
    "documentation: https://github.com/jub0t/Concat/blob/ef21b1520bb7/docs/MCP.md; "
    "MCP reports version only, not the build commit"
)
_MAX_FRAME_BYTES = 8 * 1024 * 1024
_MAX_STDERR_BYTES = 4096
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


class ConcatBackendError(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ExportCommit:
    def __init__(self) -> None:
        self.result: dict[str, Any] | None = None


def unsupported_feature(plan: dict[str, Any]) -> str | None:
    if plan.get("audioLimiter") is not False:
        return "audioLimiter"
    for field in ("bgmAudio", "sfxTracks", "dubTracks", "fxEvents"):
        if plan.get(field):
            return field
    if plan.get("targetWidth") or plan.get("targetHeight"):
        return "targetResolution"
    for segment in plan.get("segments", []):
        if not isinstance(segment, dict):
            continue
        for field in ("jCutSec", "lCutSec"):
            value = segment.get(field)
            if isinstance(value, (int, float)) and value > 0:
                return field
    overlays = plan.get("overlays")
    if overlays is not None and not isinstance(overlays, list):
        return "editing_plan_invalid"
    for overlay in overlays or []:
        if isinstance(overlay, dict) and str(overlay.get("type") or "text").strip().lower() != "text":
            return "overlay_type"
    if plan.get("keepOriginalAudio") is False:
        return "keepOriginalAudio"
    if plan.get("originalVolume", 1) != 1:
        return "originalVolume"
    return None


def shared_caption_style(overlays: list[Any], canvas: dict[str, Any]) -> dict[str, Any]:
    styles: list[tuple[str, int, str]] = []
    height = canvas["height"]
    default_size = max(24, round(height * 0.042))
    for overlay in overlays:
        if not isinstance(overlay, dict) or not str(overlay.get("text") or "").strip():
            continue
        position = str(overlay.get("position") or "bottom").strip().lower()
        if position not in {"bottom", "center"}:
            raise ConcatBackendError("unsupported_feature:overlay_style")
        raw_size = overlay.get("fontSize")
        if isinstance(raw_size, (int, float)):
            if not math.isfinite(raw_size):
                raise ConcatBackendError("unsupported_feature:overlay_style")
            font_size = int(raw_size)
            font_size = max(16, min(160, font_size)) if font_size else default_size
        else:
            font_size = default_size
        color = overlay.get("color")
        color = color.strip().lower() if isinstance(color, str) and color.strip() else "#ffffff"
        if re.fullmatch(r"#[0-9a-f]{6}(?:[0-9a-f]{2})?", color) is None:
            raise ConcatBackendError("unsupported_feature:overlay_style")
        styles.append((position, font_size, color))
    if not styles or any(style != styles[0] for style in styles[1:]):
        raise ConcatBackendError("unsupported_feature:overlay_style")
    position, font_size, color = styles[0]
    return {"fontSize": font_size / height, "color": color, "offsetY": 0.34 if position == "bottom" else 0}


async def with_deadline(
    operation: Awaitable[Any],
    timeout_seconds: float,
    is_cancel_requested: Callable[[], bool] | None = None,
    *,
    commit: ExportCommit | None = None,
) -> Any:
    task = asyncio.ensure_future(operation)

    async def watch_cancel() -> None:
        while not is_cancel_requested():
            await asyncio.sleep(0.05)

    watcher = asyncio.create_task(watch_cancel()) if is_cancel_requested is not None else None
    tasks = {task, watcher} - {None}
    try:
        if is_cancel_requested is not None and is_cancel_requested():
            raise asyncio.CancelledError()
        done, _pending = await asyncio.wait(tasks, timeout=timeout_seconds, return_when=asyncio.FIRST_COMPLETED)
        if commit is not None and commit.result is not None:
            return commit.result
        if watcher is not None and watcher in done:
            watcher.result()
            raise asyncio.CancelledError()
        if task not in done:
            if is_cancel_requested is not None and is_cancel_requested():
                raise asyncio.CancelledError()
            if commit is not None:
                # The publication commit can complete on the same loop turn
                # as the deadline. Yield only a few scheduler turns, never a
                # wall-clock grace period, so normal timeout latency remains
                # bounded.
                for _ in range(3):
                    if commit.result is not None:
                        return commit.result
                    await asyncio.sleep(0)
                if commit.result is not None:
                    return commit.result
            if task.done():
                with contextlib.suppress(BaseException):
                    task.result()
            raise TimeoutError()
        return task.result()
    except asyncio.CancelledError:
        if commit is not None and commit.result is not None:
            return commit.result
        raise
    finally:
        for pending in tasks:
            if not pending.done() and not (pending is task and commit is not None and commit.result is not None):
                pending.cancel()
        cleanup = asyncio.gather(*tasks, return_exceptions=True)
        cancelled = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                cancelled = True
        if cancelled and (commit is None or commit.result is None):
            raise asyncio.CancelledError()


def _command() -> list[str]:
    configured = os.environ.get("CONCAT_MCP_COMMAND", "").strip() or DEFAULT_COMMAND
    try:
        if configured.startswith("["):
            arguments = json.loads(configured)
        elif Path(configured.strip('"')).is_file():
            arguments = [configured.strip('"')]
        else:
            arguments = shlex.split(configured, posix=os.name != "nt")
            if os.name == "nt":
                arguments = [argument.strip('"') for argument in arguments]
    except (OSError, ValueError):
        raise ConcatBackendError("concat_unavailable") from None
    if not isinstance(arguments, list) or not arguments or any(not isinstance(value, str) or not value for value in arguments):
        raise ConcatBackendError("concat_unavailable")
    return [*arguments, "--mcp", "headless"]


def _tool_failure(tool: str, payload: Any) -> ConcatBackendError:
    error = payload.get("error", payload) if isinstance(payload, dict) else {}
    code = str(error.get("code") or "failed") if isinstance(error, dict) else "failed"
    message = str(error.get("message") or "") if isinstance(error, dict) else str(error)
    if code.lower() == "busy" or any(word in message.lower() for word in ("busy", "locked", "already open", "in use", "sharing violation")):
        return ConcatBackendError("concat_busy")
    short_code = re.sub(r"[^A-Za-z0-9_-]", "_", code)[:40] or "failed"
    return ConcatBackendError(f"concat_failed:{tool}_{short_code}")


class _McpClient:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.process: subprocess.Popen | None = None
        self.guard: JobObjectGuard | None = None
        self.stderr_task: asyncio.Task | None = None
        self.stderr_tail = b""
        self.request_id = 0

    async def start(self) -> None:
        try:
            command = _command()
            self.guard = create_job_object()
            self.process = subprocess.Popen(
                command, cwd=self.root, env={**os.environ, "CONCAT_MCP_ROOTS": str(self.root)},
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=_NO_WINDOW, start_new_session=os.name != "nt",
            )
            assign_process(self.guard, self.process)
            self.stderr_task = asyncio.create_task(asyncio.to_thread(self._drain_stderr))
        except Exception as error:
            raise ConcatBackendError("concat_unavailable") from error

    def _drain_stderr(self) -> None:
        while chunk := self.process.stderr.read(4096):
            self.stderr_tail = (self.stderr_tail + chunk)[-_MAX_STDERR_BYTES:]

    def _write(self, message: dict[str, Any]) -> None:
        content = json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"
        if len(content) > _MAX_FRAME_BYTES:
            raise ConcatBackendError("concat_failed:request_too_large")
        self.process.stdin.write(content)
        self.process.stdin.flush()

    async def notify(self, method: str) -> None:
        await asyncio.to_thread(self._write, {"jsonrpc": "2.0", "method": method})

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.request_id += 1
        request_id = self.request_id
        try:
            await asyncio.to_thread(self._write, {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
            while True:
                raw = await asyncio.to_thread(self.process.stdout.readline, _MAX_FRAME_BYTES + 1)
                if not raw:
                    raise ConcatBackendError("concat_failed:stdio_closed")
                if len(raw) > _MAX_FRAME_BYTES or not raw.endswith(b"\n"):
                    raise ConcatBackendError("concat_failed:response_too_large")
                try:
                    response = json.loads(raw)
                except (ValueError, UnicodeError):
                    raise ConcatBackendError("concat_failed:invalid_json") from None
                if not isinstance(response, dict) or response.get("jsonrpc") != "2.0":
                    raise ConcatBackendError("concat_failed:invalid_response")
                if "id" not in response and isinstance(response.get("method"), str):
                    continue
                if response.get("id") != request_id:
                    raise ConcatBackendError("concat_failed:unexpected_response_id")
                if "error" in response:
                    raise _tool_failure(method.replace("/", "_"), response)
                result = response.get("result")
                if not isinstance(result, dict):
                    raise ConcatBackendError("concat_failed:invalid_result")
                return result
        except (OSError, ValueError) as error:
            raise ConcatBackendError("concat_failed:stdio_io") from error

    async def tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = await self.request("tools/call", {"name": name, "arguments": arguments})
        payload = result.get("structuredContent")
        if not isinstance(payload, dict):
            content = result.get("content")
            if not isinstance(content, list):
                raise ConcatBackendError(f"concat_failed:{name}_invalid_content")
            texts = [item["text"] for item in content if isinstance(item, dict) and item.get("type") == "text"
                     and isinstance(item.get("text"), str)]
            try:
                payload = json.loads("\n".join(texts))
            except (ValueError, TypeError):
                raise _tool_failure(name, {"message": "\n".join(texts)}) from None
        if result.get("isError") is True or isinstance(payload, dict) and "error" in payload:
            raise _tool_failure(name, payload)
        if not isinstance(payload, dict):
            raise ConcatBackendError(f"concat_failed:{name}_invalid_result")
        return payload

    def _kill_tree(self) -> None:
        process = self.process
        try:
            if process is not None:
                if os.name == "nt":
                    if process.poll() is None:
                        killed = subprocess.run(
                            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=_NO_WINDOW, timeout=10, check=False,
                        )
                        if killed.returncode != 0 and self.guard is None:
                            raise ConcatBackendError("concat_failed:process_tree_cleanup")
                else:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
        finally:
            if self.guard is not None:
                self.guard.close()
            if process is not None:
                process.wait(timeout=5)

    async def close(self) -> None:
        try:
            await asyncio.to_thread(self._kill_tree)
        except Exception as error:
            raise ConcatBackendError("concat_failed:process_tree_cleanup") from error
        finally:
            if self.stderr_task is not None:
                await self.stderr_task
            if self.process is not None:
                for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
                    if stream is not None:
                        stream.close()


def _check_temporary_root(root: Path, export_root: Path, prefix: str) -> None:
    if root.is_symlink() or root.resolve().parent != export_root.resolve() or not root.name.startswith(prefix):
        raise ConcatBackendError("concat_failed:invalid_job_root")


def _check_job(root: Path, export_root: Path) -> None:
    _check_temporary_root(root, export_root, ".concat-job-")


async def _remove_job(root: Path, export_root: Path) -> None:
    for attempt in range(3):
        _check_job(root, export_root)
        if not root.exists():
            return
        try:
            shutil.rmtree(root)
            return
        except OSError as error:
            if attempt == 2:
                raise ConcatBackendError("concat_failed:job_cleanup") from error
            await asyncio.sleep(0.05)


def _validate_plan(plan: dict[str, Any], root: Path, project: Path) -> None:
    try:
        validate_editing_plan(plan)
        if Path(plan["project"]["dir"]).resolve() != project:
            raise ValueError("invalid project directory")
        if any(not Path(media["path"]).resolve().is_relative_to(root) for media in plan["media"]):
            raise ValueError("media outside job root")
        by_id = {media["id"]: media for media in plan["media"]}
        for clip in plan["clips"]:
            if clip["sourceOut"] > by_id[clip["media"]]["duration"]:
                raise ValueError("clip outside media duration")
        if not any(clip["audio"] == "keep" and clip.get("volume", 1) > 0 for clip in plan["clips"]):
            raise ConcatBackendError("unsupported_feature:no_original_audio")
    except (ValueError, KeyError, TypeError) as error:
        raise ConcatBackendError("unsupported_feature:editing_plan_invalid") from error


def _validated_timeline(
    snapshot: Any, plan: dict[str, Any], imported: dict[str, str], *, trimmed: bool,
    clip_ids: list[str] | None = None,
) -> dict[str, Any]:
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("clips"), list):
        raise ConcatBackendError("concat_failed:missing_timeline")
    all_clips = snapshot["clips"]
    if any(not isinstance(clip, dict) or clip.get("kind", "video") not in ("video", "text") for clip in all_clips):
        raise ConcatBackendError("concat_failed:timeline_mismatch")
    clips = [clip for clip in all_clips if clip.get("kind", "video") == "video"]
    if len(clips) != len(plan["clips"]):
        raise ConcatBackendError("concat_failed:timeline_mismatch")
    ids = [clip.get("id") for clip in all_clips]
    if any(not isinstance(value, str) or not value.strip() for value in ids) or len(set(ids)) != len(ids):
        raise ConcatBackendError("concat_failed:clip_ids")

    def number(value: Any) -> float:
        try:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError("invalid timeline number")
            return float(value)
        except (OverflowError, TypeError, ValueError) as error:
            raise ConcatBackendError("concat_failed:timeline_mismatch") from error

    clips = sorted(clips, key=lambda clip: number(clip.get("start")))
    if clip_ids is not None and [clip["id"] for clip in clips] != clip_ids:
        raise ConcatBackendError("concat_failed:clip_ids")
    canvas = plan["project"]["canvas"]
    tolerance = canvas["rateDen"] / canvas["rateNum"] + 0.001
    texts = sorted([clip for clip in all_clips if clip.get("kind") == "text"],
                   key=lambda clip: (number(clip.get("start")), number(clip.get("duration")), str(clip.get("text"))))
    cues = sorted((plan.get("captions") or {}).get("cues", []) if trimmed else [],
                  key=lambda cue: (cue["start"], cue["end"] - cue["start"], cue["text"]))
    if len(texts) != len(cues):
        raise ConcatBackendError("concat_failed:timeline_mismatch")
    for text, cue in zip(texts, cues, strict=True):
        if (text.get("text") != cue["text"] or abs(number(text.get("start")) - cue["start"]) > tolerance
                or abs(number(text.get("duration")) - (cue["end"] - cue["start"])) > tolerance):
            raise ConcatBackendError("concat_failed:timeline_mismatch")
    media_by_id = {media["id"]: media for media in plan["media"]}
    cursor = 0.0
    for actual, expected in zip(clips, plan["clips"], strict=True):
        source_start = expected.get("sourceIn", 0) if trimmed else 0.0
        duration = expected["sourceOut"] - source_start if trimmed else media_by_id[expected["media"]]["duration"]
        start = expected["start"] if trimmed else cursor
        if actual.get("media") != imported[expected["media"]]:
            raise ConcatBackendError("concat_failed:timeline_mismatch")
        for value, desired in ((actual.get("start"), start), (actual.get("duration"), duration),
                               (actual.get("sourceStart", 0), source_start)):
            if abs(number(value) - desired) > tolerance:
                raise ConcatBackendError("concat_failed:timeline_mismatch")
        if "end" in actual and abs(number(actual["end"]) - start - duration) > tolerance:
            raise ConcatBackendError("concat_failed:timeline_mismatch")
        cursor = start + duration
    if "duration" in snapshot and abs(number(snapshot["duration"]) - cursor) > tolerance:
        raise ConcatBackendError("concat_failed:timeline_mismatch")
    return {**snapshot, "clips": sorted(all_clips, key=lambda clip: number(clip.get("start")))}


def _output_duration(probe: dict[str, Any]) -> float:
    try:
        streams = probe.get("streams", [])
        video = next(item for item in streams if isinstance(item, dict) and item.get("codec_type") == "video")
        duration = float((probe.get("format") or {}).get("duration") or video.get("duration") or 0)
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("invalid duration")
        if not any(isinstance(item, dict) and item.get("codec_type") == "audio" for item in streams):
            raise ValueError("missing original audio")
        return duration
    except (AttributeError, StopIteration, TypeError, ValueError) as error:
        raise ConcatBackendError("concat_failed:output_probe_invalid") from error


def _audio_tail_blocking_qc(
    qc: dict[str, Any] | None,
    probe: dict[str, Any],
    truncated_ms: int,
    warning: str | None,
) -> dict[str, Any]:
    message = warning or f"音轨尾部比视频短 {truncated_ms}ms；真实源尾不可恢复，发布已阻断"
    base = qc if isinstance(qc, dict) else None
    if base is None:
        streams = probe.get("streams") if isinstance(probe.get("streams"), list) else []
        audio_exists = any(isinstance(stream, dict) and stream.get("codec_type") == "audio" for stream in streams)
        base = {
            "passed": False, "warningCount": 1, "warnings": [message], "probe": {},
            "blackFrames": [], "freezeFrames": [], "silenceGaps": [],
            "audio": {
                "hasAudio": audio_exists, "meanVolumeDb": None, "maxVolumeDb": None, "clippingRisk": False,
            },
        }
    warnings = list(base.get("warnings")) if isinstance(base.get("warnings"), list) else []
    if message not in warnings:
        warnings.append(message)
    return {
        **base,
        "passed": False,
        "releaseBlocked": True,
        "warningCount": len(warnings),
        "warnings": warnings,
        "audioTailTruncatedMs": truncated_ms,
    }

def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


async def copy_media(source: Path, destination: Path) -> str:
    stopped = threading.Event()

    def copy() -> str:
        digest = hashlib.sha256()
        if stopped.is_set():
            raise asyncio.CancelledError()
        with source.open("rb") as reader, destination.open("xb") as writer:
            while True:
                if stopped.is_set():
                    raise asyncio.CancelledError()
                chunk = reader.read(1024 * 1024)
                if stopped.is_set():
                    raise asyncio.CancelledError()
                if not chunk:
                    break
                writer.write(chunk)
                digest.update(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        return digest.hexdigest()

    worker = asyncio.create_task(asyncio.to_thread(copy))
    try:
        return await asyncio.shield(worker)
    finally:
        stopped.set()
        cancelled = False
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError()


def _receipt_document(
    target: Path, output: Path, *, backend: str, plan_schema: str | None, plan_sha256: str | None,
    output_sha256: str, probe: dict[str, Any], timeline: dict[str, Any] | None,
    concat_version: str | None = None, qc: dict[str, Any] | None = None,
    result_fields: dict[str, Any] | None = None, audio_tail_truncated_ms: int | None = None,
) -> dict[str, Any]:
    return {
        "planSchema": plan_schema, "planSha256": plan_sha256, "output": str(target.resolve()),
        "outputMtime": output.stat().st_mtime, "outputSha256": output_sha256,
        "concatVersion": concat_version, "concatBuildCommit": BUILD_COMMIT if backend == "concat" else None,
        "concatBuildCommitSource": BUILD_COMMIT_SOURCE if backend == "concat" else None,
        "ffprobe": probe, "timelineSnapshot": timeline, "exportBackend": backend,
        **({"qc": qc} if qc is not None else {}),
        **({"audioTailTruncatedMs": audio_tail_truncated_ms} if audio_tail_truncated_ms is not None else {}),
        **(result_fields or {}),
    }


def _stage_receipt(target: Path, document: dict[str, Any]) -> tuple[Path, str]:
    temporary = target.parent / f".edit_result-{uuid4().hex}.tmp"
    try:
        raw = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        with temporary.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        return temporary, hashlib.sha256(raw).hexdigest()
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def write_edit_result(
    target: Path, base_url: str, *, backend: str, plan_schema: str | None, plan_sha256: str | None,
    probe: dict[str, Any], timeline: dict[str, Any] | None = None, result_fields: dict[str, Any] | None = None,
) -> dict[str, str]:
    document = _receipt_document(
        target, target, backend=backend, plan_schema=plan_schema, plan_sha256=plan_sha256,
        output_sha256=file_sha256(target), probe=probe, timeline=timeline, result_fields=result_fields,
    )
    temporary, digest = _stage_receipt(target, document)
    try:
        os.replace(temporary, target.parent / "edit_result.json")
    finally:
        temporary.unlink(missing_ok=True)
    return {"url": f"{base_url}?file=edit_result.json", "sha256": digest}


class _Publication:
    def __init__(self, export_root: Path) -> None:
        self.export_root = export_root
        self.backup_dir = export_root / f".concat-backup-{uuid4().hex}"
        _check_temporary_root(self.backup_dir, export_root, ".concat-backup-")
        self.backup_dir.mkdir(exist_ok=False)
        self.previous: dict[Path, Path | None] = {}
        self.published: list[Path] = []
        self.created_dirs: list[Path] = []
        self.state = "rollback_pending"

    def rollback(self) -> None:
        if self.state == "committed":
            raise ConcatBackendError("concat_failed:publication_committed")
        rollback_errors: list[OSError] = []
        for destination in reversed(self.published.copy()):
            try:
                backup = self.previous[destination]
                if backup is None:
                    destination.unlink(missing_ok=True)
                else:
                    os.replace(backup, destination)
            except OSError as error:
                rollback_errors.append(error)
            else:
                self.published.remove(destination)
        for directory in reversed(self.created_dirs.copy()):
            try:
                directory.rmdir()
            except FileNotFoundError:
                self.created_dirs.remove(directory)
            except OSError as error:
                rollback_errors.append(error)
            else:
                self.created_dirs.remove(directory)
        if rollback_errors:
            self.state = "rollback_failed"
            log("warn", "package.concat.publication_rollback", packageRunId=self.export_root.name,
                backup=self.backup_dir.name, reason="concat_failed:publication_rollback")
            raise ConcatBackendError("concat_failed:publication_rollback") from rollback_errors[0]
        self.state = "rolled_back"

    def commit(self) -> None:
        if self.state != "rollback_pending":
            raise ConcatBackendError("concat_failed:publication_state")
        self.state = "committed"

    def discard(self) -> None:
        if self.state not in ("committed", "rolled_back"):
            raise ConcatBackendError("concat_failed:publication_rollback_pending")
        for attempt in range(3):
            try:
                _check_temporary_root(self.backup_dir, self.export_root, ".concat-backup-")
                shutil.rmtree(self.backup_dir)
                return
            except FileNotFoundError:
                return
            except (OSError, ConcatBackendError):
                if attempt == 2:
                    log("warn", "package.concat.backup_cleanup", packageRunId=self.export_root.name,
                        backup=self.backup_dir.name, reason="concat_failed:backup_cleanup")


async def _publish_artifacts(
    artifacts: list[tuple[Path, Path]],
    job_root: Path,
    export_root: Path,
    is_cancel_requested: Callable[[], bool] | None,
) -> _Publication:
    _check_job(job_root, export_root)
    publication = _Publication(export_root)
    try:
        for index, (staged, destination) in enumerate(artifacts):
            if (destination in publication.previous or destination.is_symlink() or staged.is_symlink()
                    or not destination.resolve().is_relative_to(export_root)
                    or not staged.resolve().is_relative_to(export_root) or not staged.is_file()):
                raise ConcatBackendError("concat_failed:invalid_publication_path")
            if not destination.parent.exists():
                destination.parent.mkdir()
                publication.created_dirs.append(destination.parent)
            if destination.exists():
                backup = publication.backup_dir / str(index)
                try:
                    os.link(destination, backup)
                except OSError:
                    await copy_media(destination, backup)
                    shutil.copystat(destination, backup)
                publication.previous[destination] = backup
            else:
                publication.previous[destination] = None
        if is_cancel_requested is not None and is_cancel_requested():
            raise asyncio.CancelledError()
        for staged, destination in artifacts:
            os.replace(staged, destination)
            publication.published.append(destination)
        return publication
    except BaseException:
        publication.rollback()
        publication.discard()
        raise


async def export_episode(
    target: Path,
    base_url: str,
    build_plan: Callable[[Path, Path], Awaitable[dict[str, Any]]],
    probe_output: Callable[[Path], Awaitable[dict[str, Any]]],
    *,
    timeout_seconds: float = 1200,
    is_cancel_requested: Callable[[], bool] | None = None,
    qc_output: Callable[[Path, Path], Awaitable[dict[str, Any] | None]] | None = None,
    finalize_output: Callable[
        [Path, dict[str, Any], Path, dict[str, Any]], Awaitable[dict[str, Any]]
    ] | None = None,
    prepare_publication: Callable[
        [dict[str, Any], Path], Awaitable[tuple[list[tuple[Path, Path]], dict[str, Any]]]
    ] | None = None,
    commit: ExportCommit | None = None,
) -> dict[str, Any]:
    commit = commit if commit is not None else ExportCommit()

    async def export() -> dict[str, Any]:
        export_root = target.parent.resolve()
        job_root = export_root / f".concat-job-{uuid4().hex}"
        project_dir = job_root / "concat"
        temporary = export_root / f".episode-{uuid4().hex}.part"
        receipt_temp: Path | None = None
        client = _McpClient(job_root)
        publication: _Publication | None = None
        client_closed = False
        job_removed = False
        completed = False

        async def cleanup() -> None:
            nonlocal client_closed, job_removed
            try:
                if not client_closed:
                    await client.close()
                    client_closed = True
            finally:
                temporary.unlink(missing_ok=True)
                if receipt_temp is not None:
                    receipt_temp.unlink(missing_ok=True)
                if not job_removed:
                    await _remove_job(job_root, export_root)
                    job_removed = True

        try:
            _check_job(job_root, export_root)
            project_dir.mkdir(parents=True, exist_ok=False)
            plan = await build_plan(project_dir / "episode.mp4", job_root)
            _validate_plan(plan, job_root, project_dir)
            additional_artifacts, result_fields = await prepare_publication(plan, job_root) if prepare_publication else ([], {})
            await client.start()
            welcome = await client.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                "clientInfo": {"name": "zane-package-export", "version": "1"},
            })
            if welcome.get("protocolVersion") != PROTOCOL_VERSION:
                raise ConcatBackendError("concat_failed:protocol_version")
            server_info = welcome.get("serverInfo")
            version = server_info.get("version") if isinstance(server_info, dict) else None
            if not isinstance(version, str) or not version:
                raise ConcatBackendError("concat_failed:missing_version")
            await client.notify("notifications/initialized")
            await client.tool("project_create", {"location": str(job_root), "name": "concat", "video": plan["project"]["canvas"]})
            imported: dict[str, str] = {}
            for media in plan["media"]:
                await client.tool("media_probe", {"path": media["path"]})
                result = await client.tool("media_import", {"path": str(project_dir), "file": media["path"]})
                created = result.get("createdId")
                if not isinstance(created, str) or not created:
                    raise ConcatBackendError("concat_failed:media_import_missing_id")
                imported[media["id"]] = created
            await client.tool("clips_add_sequence", {
                "path": str(project_dir), "mediaIds": [imported[clip["media"]] for clip in plan["clips"]], "start": 0.0,
            })
            initial = _validated_timeline(
                (await client.tool("timeline_read", {"path": str(project_dir)})).get("timeline"),
                plan, imported, trimmed=False,
            )
            clip_ids = [clip["id"] for clip in initial["clips"]]
            media_by_id = {media["id"]: media for media in plan["media"]}
            for clip_id, clip in zip(clip_ids, plan["clips"], strict=True):
                tail_delta = clip["sourceOut"] - media_by_id[clip["media"]]["duration"]
                if tail_delta < 0:
                    await client.tool("clip_trim", {"path": str(project_dir), "clipId": clip_id,
                                                    "edge": "end", "delta": tail_delta, "ripple": True})
                source_in = clip.get("sourceIn", 0)
                if source_in > 0:
                    await client.tool("clip_trim", {"path": str(project_dir), "clipId": clip_id,
                                                    "edge": "start", "delta": source_in, "ripple": True})
            if plan.get("captions"):
                captions = plan["captions"]
                style = {key: value for key, value in captions["style"].items() if key not in {"offsetY", "fontPath"}}
                await client.tool("captions_add", {"path": str(project_dir), "captions": captions["cues"], "style": style,
                                                   "offsetY": captions["style"].get("offsetY", 0.34)})
            await client.tool("project_save", {"path": str(project_dir)})
            await client.tool("project_close", {"path": str(project_dir), "save": False})
            await client.tool("project_open", {"path": str(project_dir)})
            snapshot = _validated_timeline(
                (await client.tool("timeline_read", {"path": str(project_dir)})).get("timeline"),
                plan, imported, trimmed=True, clip_ids=clip_ids,
            )
            output = project_dir / "episode.mp4"
            started = await client.tool("export_start", {"path": str(project_dir), "output": str(output),
                                                         "codec": "h264", "crf": 20, "preset": "medium"})
            job = started.get("job")
            if not isinstance(job, str) or not job:
                raise ConcatBackendError("concat_failed:export_missing_job")
            while True:
                status = await client.tool("export_wait", {"job": job, "timeoutSeconds": min(5.0, timeout_seconds)})
                if status.get("state") == "done":
                    break
                if status.get("state") != "running":
                    raise _tool_failure("export", status)
                await asyncio.sleep(0.01)
            if not output.is_file() or output.stat().st_size <= 0 or output.is_symlink():
                raise ConcatBackendError("concat_failed:output_missing")
            try:
                probe = await probe_output(output)
            except TimeoutError as error:
                raise ConcatBackendError("concat_timeout") from error
            except Exception as error:
                reason = "concat_timeout" if getattr(error, "status_code", None) == 504 else "concat_failed:output_probe_failed"
                raise ConcatBackendError(reason) from error
            duration = _output_duration(probe)
            tail_info: dict[str, Any] = {}
            if finalize_output is not None:
                tail_info = await finalize_output(output, plan, project_dir, probe)
                if isinstance(tail_info.get("probe"), dict) and tail_info["probe"]:
                    probe = tail_info["probe"]
                duration = _output_duration(probe)
            tail_fields = {
                key: tail_info[key]
                for key in ("audioTailPadMs", "audioTailPadSource", "audioTailTruncatedMs", "releaseBlocked")
                if key in tail_info
            }
            truncated_ms = tail_info.get("audioTailTruncatedMs")
            blocking_reason = tail_info.get("releaseBlockingReason") if tail_info.get("releaseBlocked") else None
            qc: dict[str, Any] | None = None
            if qc_output is not None:
                try:
                    qc = await qc_output(output, project_dir)
                except Exception:
                    qc = None
            if qc is not None:
                qc = {**qc, "releaseBlocked": False}
            if blocking_reason is not None and isinstance(truncated_ms, int):
                qc = _audio_tail_blocking_qc(
                    qc, probe, truncated_ms,
                    str(tail_info.get("blockingWarning") or "") or None,
                )
            digest = await copy_media(output, temporary)
            shutil.copystat(output, temporary)
            document = _receipt_document(
                target, temporary, backend="concat", plan_schema=plan["schema"], plan_sha256=editing_plan_sha256(plan),
                output_sha256=digest, probe=probe, timeline=snapshot, concat_version=version, qc=qc,
                result_fields={
                    "audioLimiter": False, "effectiveJCutSec": [0] * len(plan["clips"]),
                    "effectiveLCutSec": [0] * len(plan["clips"]), **tail_fields, **result_fields,
                },
            )
            receipt_temp, receipt_digest = _stage_receipt(target, document)
            if is_cancel_requested is not None and is_cancel_requested():
                raise asyncio.CancelledError()
            publication = await _publish_artifacts(
                [(temporary, target), (receipt_temp, export_root / "edit_result.json"), *additional_artifacts],
                job_root, export_root, is_cancel_requested,
            )
            await cleanup()
            if is_cancel_requested is not None and is_cancel_requested():
                raise asyncio.CancelledError()
            if blocking_reason is not None:
                publication.commit()
                completed = True
                publication.discard()
                raise ConcatBackendError(blocking_reason)
            result = {
                "url": base_url, "segments": len(plan["clips"]), "mode": "concat", "durationSec": duration,
                "audioLimiter": False, "exportBackend": "concat",
                "effectiveJCutSec": [0] * len(plan["clips"]), "effectiveLCutSec": [0] * len(plan["clips"]),
                "editResult": {"url": f"{base_url}?file=edit_result.json", "sha256": receipt_digest},
                **({"qc": qc} if qc is not None else {}),
                **tail_fields,
                **result_fields,
            }
            publication.commit()
            commit.result = result
            completed = True
            publication.discard()
            return result
        except (OSError, ValueError) as error:
            raise ConcatBackendError("concat_failed:export_io") from error
        finally:
            if not completed:
                try:
                    if publication is not None:
                        publication.rollback()
                finally:
                    try:
                        await cleanup()
                    finally:
                        if publication is not None and publication.state == "rolled_back":
                            publication.discard()

    try:
        return await with_deadline(export(), timeout_seconds, is_cancel_requested, commit=commit)
    except TimeoutError as error:
        raise ConcatBackendError("concat_timeout") from error
