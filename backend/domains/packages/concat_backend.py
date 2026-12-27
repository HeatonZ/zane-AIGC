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
from typing import Any
from uuid import uuid4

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


def unsupported_feature(plan: dict[str, Any]) -> str | None:
    if plan.get("audioLimiter") is not False:
        return "audioLimiter"
    for field in ("bgmAudio", "sfxTracks", "dubTracks", "fxEvents"):
        if plan.get(field):
            return field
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


async def with_deadline(
    operation: Awaitable[Any],
    timeout_seconds: float,
    is_cancel_requested: Callable[[], bool] | None = None,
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
        if watcher is not None and watcher in done:
            watcher.result()
            raise asyncio.CancelledError()
        if task not in done:
            raise TimeoutError()
        return task.result()
    finally:
        for pending in tasks:
            if not pending.done():
                pending.cancel()
        cleanup = asyncio.gather(*tasks, return_exceptions=True)
        cancelled = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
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


def _check_job(root: Path, export_root: Path) -> None:
    if root.is_symlink() or root.resolve().parent != export_root.resolve() or not root.name.startswith(".concat-job-"):
        raise ConcatBackendError("concat_failed:invalid_job_root")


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
            if clip.get("sourceIn", 0) > 0 or clip["sourceOut"] < by_id[clip["media"]]["duration"]:
                raise ConcatBackendError("unsupported_feature:clip_trim")
        if not any(clip["audio"] == "keep" and clip.get("volume", 1) > 0 for clip in plan["clips"]):
            raise ConcatBackendError("unsupported_feature:no_original_audio")
    except (ValueError, KeyError, TypeError) as error:
        raise ConcatBackendError("unsupported_feature:editing_plan_invalid") from error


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


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _receipt_document(
    target: Path, output: Path, *, backend: str, plan_schema: str | None, plan_sha256: str | None,
    output_sha256: str, probe: dict[str, Any], timeline: dict[str, Any] | None,
    concat_version: str | None = None,
) -> dict[str, Any]:
    return {
        "planSchema": plan_schema, "planSha256": plan_sha256, "output": str(target.resolve()),
        "outputMtime": output.stat().st_mtime, "outputSha256": output_sha256,
        "concatVersion": concat_version, "concatBuildCommit": BUILD_COMMIT if backend == "concat" else None,
        "concatBuildCommitSource": BUILD_COMMIT_SOURCE if backend == "concat" else None,
        "ffprobe": probe, "timelineSnapshot": timeline, "exportBackend": backend,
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
    probe: dict[str, Any], timeline: dict[str, Any] | None = None,
) -> dict[str, str]:
    document = _receipt_document(
        target, target, backend=backend, plan_schema=plan_schema, plan_sha256=plan_sha256,
        output_sha256=file_sha256(target), probe=probe, timeline=timeline,
    )
    temporary, digest = _stage_receipt(target, document)
    try:
        os.replace(temporary, target.parent / "edit_result.json")
    finally:
        temporary.unlink(missing_ok=True)
    return {"url": f"{base_url}?file=edit_result.json", "sha256": digest}


async def export_episode(
    target: Path,
    base_url: str,
    build_plan: Callable[[Path, Path], Awaitable[dict[str, Any]]],
    probe_output: Callable[[Path], Awaitable[dict[str, Any]]],
    *,
    timeout_seconds: float = 1200,
    is_cancel_requested: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    async def export() -> dict[str, Any]:
        export_root = target.parent.resolve()
        job_root = export_root / f".concat-job-{uuid4().hex}"
        project_dir = job_root / "concat"
        temporary = export_root / f".episode-{uuid4().hex}.part"
        receipt_temp: Path | None = None
        client = _McpClient(job_root)
        try:
            _check_job(job_root, export_root)
            project_dir.mkdir(parents=True, exist_ok=False)
            plan = await build_plan(project_dir / "episode.mp4", job_root)
            _validate_plan(plan, job_root, project_dir)
            await client.start()
            welcome = await client.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                "clientInfo": {"name": "zane-package-export", "version": "1"},
            })
            if welcome.get("protocolVersion") != PROTOCOL_VERSION:
                raise ConcatBackendError("concat_failed:protocol_version")
            version = (welcome.get("serverInfo") or {}).get("version")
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
            if plan.get("captions"):
                captions = plan["captions"]
                style = {key: value for key, value in captions["style"].items() if key not in {"offsetY", "fontPath"}}
                await client.tool("captions_add", {"path": str(project_dir), "captions": captions["cues"], "style": style,
                                                   "offsetY": captions["style"].get("offsetY", 0.34)})
            await client.tool("project_save", {"path": str(project_dir)})
            snapshot = (await client.tool("timeline_read", {"path": str(project_dir)})).get("timeline")
            if not isinstance(snapshot, dict):
                raise ConcatBackendError("concat_failed:missing_timeline")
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
            digest = hashlib.sha256()
            with output.open("rb") as reader, temporary.open("xb") as writer:
                while chunk := reader.read(1024 * 1024):
                    writer.write(chunk)
                    digest.update(chunk)
                    await asyncio.sleep(0)
                writer.flush()
                os.fsync(writer.fileno())
            shutil.copystat(output, temporary)
            document = _receipt_document(
                target, temporary, backend="concat", plan_schema=plan["schema"], plan_sha256=editing_plan_sha256(plan),
                output_sha256=digest.hexdigest(), probe=probe, timeline=snapshot, concat_version=version,
            )
            receipt_temp, receipt_digest = _stage_receipt(target, document)
            if is_cancel_requested is not None and is_cancel_requested():
                raise asyncio.CancelledError()
            os.replace(temporary, target)
            os.replace(receipt_temp, export_root / "edit_result.json")
            return {
                "url": base_url, "segments": len(plan["clips"]), "mode": "concat", "durationSec": duration,
                "audioLimiter": False, "exportBackend": "concat",
                "editResult": {"url": f"{base_url}?file=edit_result.json", "sha256": receipt_digest},
            }
        except (OSError, ValueError) as error:
            raise ConcatBackendError("concat_failed:export_io") from error
        finally:
            try:
                await client.close()
            finally:
                temporary.unlink(missing_ok=True)
                if receipt_temp is not None:
                    receipt_temp.unlink(missing_ok=True)
                await _remove_job(job_root, export_root)

    try:
        return await with_deadline(export(), timeout_seconds, is_cancel_requested)
    except TimeoutError as error:
        raise ConcatBackendError("concat_timeout") from error
