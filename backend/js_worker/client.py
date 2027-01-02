"""Python host supervising isolated, env-sanitized single-use Bun JS Worker subprocesses."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any

from backend.core.errors import ApiError
from backend.core.logging import log
from backend.core.security import resolve_contained_path
from backend.js_worker import process_limits

_RUNNER_MJS = Path(__file__).resolve().parent / "runner.mjs"
_MAX_LIST_ENTRIES = 500
_MAX_READ_TEXT_BYTES = 1024 * 1024
_MAX_PATH_LEN = 1024
# Unified JSON-RPC frame budget for both IPC directions (the whole line
# including its trailing newline, measured in UTF-8 bytes). Oversized frames
# fail immediately with WORKER_PROTOCOL_ERROR instead of blocking until timeout.
# A full 4 MiB serialized KV value must fit with its JSON-RPC envelope.
_MAX_WORKER_FRAME_BYTES = 4 * 1024 * 1024 + 64 * 1024
# Single-line JSON-RPC control notification (no id) asking the worker to abort
# its current invocation; the worker keeps answering on the same stdout pipe.
_CANCEL_FRAME_METHOD = "$/cancel"
_CANCEL_FRAME_REQUEST_ID = "main"
# Give the worker a bounded grace period to run signal-listener cleanup before
# the host falls back to terminating the Bun process.
_CANCEL_GRACE_SECONDS = 1.5

#: Log event recorded exactly once per fail-closed Job Object installation failure.
_JOB_GUARD_EVENTS = {
    process_limits.JOB_GUARD_UNSUPPORTED: "js_worker.job_guard_unsupported",
    process_limits.JOB_GUARD_CREATE_FAILED: "js_worker.job_guard_create_failed",
    process_limits.JOB_GUARD_ASSIGN_FAILED: "js_worker.job_guard_assign_failed",
}

#: Structured error codes for worker spawn and process-tree termination failures.
WORKER_SPAWN_FAILED = "WORKER_SPAWN_FAILED"
WORKER_TERMINATE_FAILED = "WORKER_TERMINATE_FAILED"
_WORKER_SPAWN_FAILED_EVENT = "js_worker.worker_spawn_failed"


def _append_cleanup_diagnostic(exc: BaseException, diagnostic: str) -> None:
    """Preserve the primary error code/reason while surfacing a cleanup failure."""
    note = f"清理诊断：{diagnostic}"
    if isinstance(exc, JsWorkerError):
        message = f"{exc.message}；{note}"
        exc.message = message
        exc.args = (message,)
        return
    try:
        exc.add_note(note)
    except Exception:
        pass


def _log_job_guard_failure(
    code: str,
    reason: str,
    *,
    winerror: int | None = None,
    memory_limit_mb: int | None = None,
    pid: int | None = None,
) -> None:
    fields: dict[str, Any] = {"code": code, "reason": reason}
    if winerror is not None:
        fields["winerror"] = winerror
    if memory_limit_mb is not None:
        fields["memoryLimitMb"] = memory_limit_mb
    if pid is not None:
        fields["pid"] = pid
    log("error", _JOB_GUARD_EVENTS.get(code, "js_worker.job_guard_failed"), **fields)


class JsWorkerError(RuntimeError):
    """Structured error surfaced by the restricted Bun JS Worker."""

    def __init__(
        self, code: str, message: str, *, reason: str | None = None, run_id: str | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.reason = reason if reason is not None else message
        # 失败子场景运行 ID。包层（runBoundScene）把它挂在 Error.sceneRunId 上，
        # worker 在错误帧里带回；回执据此显示「失败原因码 · 子运行 ID」。
        self.run_id = run_id


def resolve_bun_executable(explicit: str | None = None) -> str:
    """Locate the local bun binary without modifying workspace state."""
    if explicit and Path(explicit).is_file():
        return str(Path(explicit))
    found = shutil.which("bun")
    if found:
        return found
    candidate = Path.home() / ".bun" / "bin" / ("bun.exe" if os.name == "nt" else "bun")
    if candidate.is_file():
        return str(candidate)
    raise ApiError(503, "BUN_NOT_AVAILABLE", "未找到 Bun 运行时，无法启动 JS Worker")


def _terminate_process_tree(proc: subprocess.Popen) -> None:
    """Terminate ``proc`` and every descendant, then reap it (blocking helper).

    Used on the fail-closed path before the Job Object handle is closed: the
    just-spawned worker has no guard yet, so ``taskkill /T /F`` is the only
    reliable way to take down the whole tree. Success requires ``taskkill`` to
    exit 0 *and* ``proc.wait``/``poll`` to confirm the root exited. ``Popen.kill``
    only cleans up the root process and never turns a tree-kill failure into
    success; any unconfirmed termination raises ``WORKER_TERMINATE_FAILED``.
    """
    pid = getattr(proc, "pid", "?")
    reasons: list[str] = []
    try:
        polled = proc.poll()
    except Exception as exc:
        polled = None
        reasons.append(f"proc.poll 检查进程状态异常（{type(exc).__name__}: {exc}）")
    if polled is not None and not reasons:
        return

    tree_kill_ok = False
    if os.name == "nt":
        try:
            completed = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
        except Exception as exc:
            reasons.append(f"taskkill 执行异常（{type(exc).__name__}: {exc}）")
        else:
            if completed.returncode == 0:
                tree_kill_ok = True
            else:
                reasons.append(f"taskkill /T /F 返回非零退出码 {completed.returncode}")
    else:
        tree_kill_ok = True

    wait_failed = False
    if tree_kill_ok:
        try:
            proc.wait(timeout=5)
        except Exception as exc:
            wait_failed = True
            reasons.append(f"proc.wait 确认退出失败（{type(exc).__name__}: {exc}）")
        else:
            try:
                still_alive = proc.poll() is None
            except Exception as exc:
                still_alive = True
                reasons.append(f"proc.poll 确认退出异常（{type(exc).__name__}: {exc}）")
            if still_alive:
                wait_failed = True
                reasons.append("proc.wait 返回但进程仍在运行（poll 未退出）")

    if not tree_kill_ok or wait_failed or reasons:
        try:
            if proc.poll() is None:
                try:
                    proc.kill()
                except Exception as exc:
                    reasons.append(f"root proc.kill 清理异常（{type(exc).__name__}: {exc}）")
        except Exception as exc:
            reasons.append(f"proc.poll 检查进程状态异常（{type(exc).__name__}: {exc}）")
        try:
            proc.wait(timeout=5)
        except Exception as exc:
            reasons.append(f"root proc.wait 确认退出失败（{type(exc).__name__}: {exc}）")
        else:
            try:
                if proc.poll() is None:
                    reasons.append("root proc.kill 后进程仍在运行（poll 未退出）")
            except Exception as exc:
                reasons.append(f"proc.poll 确认退出异常（{type(exc).__name__}: {exc}）")

    if reasons:
        message = f"无法确认进程树已终止（pid={pid}）：{'；'.join(reasons)}"
        raise JsWorkerError(WORKER_TERMINATE_FAILED, message, reason=message)


def _close_worker_streams(proc: subprocess.Popen) -> None:
    """Close the worker's stdio pipes, reporting any stream that fails to close."""
    problems: list[str] = []
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(proc, name, None)
        if stream is None or not hasattr(stream, "close"):
            continue
        try:
            stream.close()
        except Exception as exc:
            problems.append(f"关闭 worker {name} 失败（{type(exc).__name__}: {exc}）")
    if problems:
        message = f"关闭 JS Worker stdio 失败：{'；'.join(problems)}"
        raise JsWorkerError("WORKER_STREAM_CLOSE_FAILED", message, reason=message)


def build_sanitized_worker_env(temp_dir: str) -> dict[str, str]:
    """Construct a minimal subprocess environment with zero DB/admin/proxy credentials."""
    allowed_system_keys = (
        ("SYSTEMROOT", "COMSPEC", "WINDIR", "OS", "PATHEXT", "PATH")
        if os.name == "nt"
        else ("PATH", "LANG", "LC_ALL")
    )
    env: dict[str, str] = {}
    for key in allowed_system_keys:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    env["TEMP"] = temp_dir
    env["TMP"] = temp_dir
    env["TMPDIR"] = temp_dir
    env["BUN_NO_COLOR"] = "1"
    return env


@dataclass(frozen=True, slots=True)
class WorkerCallbacks:
    """Host capabilities mediated by Python on behalf of untrusted code steps or packages."""

    scene_run: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None
    asset_save: Callable[[Any, Any], Awaitable[dict[str, Any]]] | None = None
    store_get: Callable[[str], Awaitable[dict[str, Any] | None]] | None = None
    store_set: Callable[[str, Any, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None
    log: Callable[[str, str, dict[str, Any]], Awaitable[None]] | None = None
    local_export: Callable[[Any], Awaitable[dict[str, Any]]] | None = None


class BunJsWorkerClient:
    """Executes core.code and scene-packages in isolated single-use Bun child processes."""

    def __init__(
        self,
        *,
        bun_executable: str | None = None,
        file_access_root: Path | None = None,
        local_export_root: Path | None = None,
        memory_limit_mb: int | None = None,
    ) -> None:
        self._bun_explicit = bun_executable
        self._file_access_root = file_access_root.resolve() if file_access_root is not None else None
        self._local_export_root = local_export_root.resolve() if local_export_root is not None else None
        self._memory_limit_mb = memory_limit_mb

    def set_file_access_root(self, new_root: Path | None) -> None:
        """Atomically update the root directory exposed to host.fs callbacks."""
        self._file_access_root = new_root.resolve() if new_root is not None else None

    def _resolve_fs_path(self, rel_path: str) -> Path:
        if self._file_access_root is None:
            raise JsWorkerError("FILE_ACCESS_DISABLED", "未配置文件访问根目录，禁止读取主机文件")
        if not isinstance(rel_path, str) or len(rel_path) > _MAX_PATH_LEN:
            raise JsWorkerError("FILE_OUTSIDE_ROOT", "文件路径长度或类型无效")
        if rel_path in ("", "."):
            return self._file_access_root
        try:
            return resolve_contained_path(self._file_access_root, rel_path)
        except ApiError as err:
            code = "FILE_OUTSIDE_ROOT" if err.code in ("PATH_OUTSIDE_ROOT", "INVALID_PATH") else err.code
            raise JsWorkerError(code, err.message) from err

    async def _handle_callback(self, method: str, params: dict[str, Any], callbacks: WorkerCallbacks) -> Any:
        if method == "host.fs.list":
            target = self._resolve_fs_path(str(params.get("path", ".")))
            if not target.is_dir():
                raise JsWorkerError("FILE_NOT_FOUND", "请求目录不存在")
            entries = sorted(p.name for p in target.iterdir())
            if len(entries) > _MAX_LIST_ENTRIES:
                raise JsWorkerError("FILE_LIST_TOO_LARGE", "目录条目超过 500 个上限")
            return [{"name": name, "isDir": (target / name).is_dir()} for name in entries]

        if method == "host.fs.stat":
            target = self._resolve_fs_path(str(params.get("path", "")))
            if not target.exists():
                raise JsWorkerError("FILE_NOT_FOUND", "文件不存在")
            st = target.stat()
            return {"size": st.st_size, "isFile": target.is_file(), "isDir": target.is_dir()}

        if method == "host.fs.readText":
            target = self._resolve_fs_path(str(params.get("path", "")))
            if not target.is_file():
                raise JsWorkerError("FILE_NOT_FOUND", "文件不存在")
            size = target.stat().st_size
            if size > _MAX_READ_TEXT_BYTES:
                raise JsWorkerError("FILE_TOO_LARGE", "文件超过 1 MiB 只读上限")
            try:
                return target.read_text(encoding="utf-8")
            except UnicodeDecodeError as exc:
                raise JsWorkerError("INVALID_FILE_ENCODING", "文件不是有效的 UTF-8 文本") from exc

        if method == "host.localExport.writePlan":
            plan = params.get("plan")
            if callbacks.local_export is not None:
                return await callbacks.local_export(plan)
            if self._local_export_root is None:
                raise JsWorkerError("LOCAL_EXPORT_DISABLED", "未配置本地导出根目录，禁止写出文件")
            if not isinstance(plan, dict) or not isinstance(plan.get("items"), list):
                raise JsWorkerError("INVALID_CODE_OUTPUT", "localExport plan 必须包含 items 数组")
            written: list[dict[str, str]] = []
            for item in plan["items"]:
                if not isinstance(item, dict):
                    raise JsWorkerError("INVALID_CODE_OUTPUT", "导出项必须为对象")
                tgt = str(item.get("target") or "")
                try:
                    resolved = resolve_contained_path(self._local_export_root, tgt)
                except ApiError as err:
                    raise JsWorkerError("LOCAL_EXPORT_OUTSIDE_ROOT", err.message) from err
                resolved.parent.mkdir(parents=True, exist_ok=True)
                content = str(item.get("content") or "")
                resolved.write_text(content, encoding="utf-8")
                written.append({"target": tgt, "status": "written"})
            return {"items": written}

        if method == "host.scenes.run":
            if callbacks.scene_run is None:
                raise JsWorkerError("SCENE_HOST_UNAVAILABLE", "场景运行宿主未装配")
            return await callbacks.scene_run(params.get("input") or {})

        if method == "host.assets.save":
            if callbacks.asset_save is None:
                raise JsWorkerError("ASSET_HOST_UNAVAILABLE", "素材保存宿主未装配")
            return await callbacks.asset_save(params.get("nameOrInput"), params.get("mediaValue"))

        if method == "host.store.get":
            if callbacks.store_get is None:
                raise JsWorkerError("STORE_HOST_UNAVAILABLE", "KV 存储宿主未装配")
            return await callbacks.store_get(str(params.get("key") or ""))

        if method == "host.store.set":
            if callbacks.store_set is None:
                raise JsWorkerError("STORE_HOST_UNAVAILABLE", "KV 存储宿主未装配")
            return await callbacks.store_set(
                str(params.get("key") or ""),
                params.get("value"),
                params.get("options") if isinstance(params.get("options"), dict) else {},
            )

        if method == "host.log":
            if callbacks.log is not None:
                await callbacks.log(
                    str(params.get("level") or "info"),
                    str(params.get("message") or ""),
                    params.get("fields") if isinstance(params.get("fields"), dict) else {},
                )
            return None

        raise JsWorkerError("UNKNOWN_HOST_METHOD", f"未知宿主回调: {method}")

    def _create_job_guard(self) -> process_limits.JobObjectGuard | None:
        """Install the Job Object guard, or raise when it cannot be installed.

        A host without Windows Job Objects at all (non-Windows) runs the worker
        unguarded -- but that skip is logged explicitly, never silent. On a
        Windows host every failure is fatal for this invocation: the caller
        terminates the worker instead of letting it run without the guard.
        """
        if not process_limits.platform_supports_job_objects():
            log(
                "warn",
                "js_worker.job_guard_unsupported",
                platform=os.name,
                reason="当前平台没有 Windows Job Object，本次 worker 无资源护栏运行",
            )
            return None
        memory_limit_mb = process_limits.resolve_memory_limit_mb(self._memory_limit_mb)
        try:
            guard = process_limits.create_job_object(memory_limit_mb)
        except process_limits.JobGuardError as err:
            _log_job_guard_failure(
                err.code,
                err.reason,
                winerror=err.winerror,
                memory_limit_mb=memory_limit_mb,
            )
            message = f"无法为 JS Worker 安装 Job Object 资源护栏，本次调用已终止：{err.reason}"
            raise JsWorkerError(err.code, message, reason=err.reason) from err
        except Exception as exc:
            reason = f"create_job_object 意外异常（{type(exc).__name__}: {exc}）"
            _log_job_guard_failure(
                process_limits.JOB_GUARD_CREATE_FAILED,
                reason,
                memory_limit_mb=memory_limit_mb,
            )
            message = f"无法为 JS Worker 安装 Job Object 资源护栏，本次调用已终止：{reason}"
            raise JsWorkerError(
                process_limits.JOB_GUARD_CREATE_FAILED, message, reason=reason
            ) from exc
        if guard is None:
            reason = "create_job_object 在 Windows 上返回 None（未取得 Job Object 句柄）"
            _log_job_guard_failure(
                process_limits.JOB_GUARD_CREATE_FAILED,
                reason,
                memory_limit_mb=memory_limit_mb,
            )
            message = f"无法为 JS Worker 安装 Job Object 资源护栏，本次调用已终止：{reason}"
            raise JsWorkerError(process_limits.JOB_GUARD_CREATE_FAILED, message, reason=reason)
        return guard

    async def _spawn_guarded_worker(
        self, bun_bin: str, env: dict[str, str]
    ) -> tuple[subprocess.Popen, process_limits.JobObjectGuard | None]:
        """Spawn the Bun worker and attach it to its Job Object, or fail closed.

        ``Popen`` and ``assign`` share one ``try/finally`` ownership boundary:
        only a fully guarded worker is handed off to the caller. Any failure or
        cancellation performs synchronous, bounded cleanup (terminate tree, close
        stdio, close job handle) without interruptible ``await`` before the
        primary error escapes. ``Popen`` failures and unexpected ``assign``
        failures are surfaced as structured ``JsWorkerError`` and logged once.
        """
        guard = self._create_job_guard()
        proc: subprocess.Popen | None = None
        handed_off = False
        primary: JsWorkerError | None = None
        primary_event: str | None = None
        primary_reason: str | None = None
        primary_winerror: int | None = None
        try:
            try:
                proc = subprocess.Popen(
                    [bun_bin, "run", str(_RUNNER_MJS)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
            except Exception as exc:
                reason = f"Popen 启动 JS Worker 失败（{type(exc).__name__}: {exc}）"
                primary = JsWorkerError(WORKER_SPAWN_FAILED, reason, reason=reason)
                primary_event = _WORKER_SPAWN_FAILED_EVENT
                primary_reason = reason
                raise primary from exc

            try:
                assigned = process_limits.assign_process(guard, proc)
            except process_limits.JobGuardError as err:
                message = f"无法把 JS Worker 挂载到 Job Object 资源护栏：{err.reason}"
                primary = JsWorkerError(err.code, message, reason=err.reason)
                primary_event = _JOB_GUARD_EVENTS.get(err.code, "js_worker.job_guard_failed")
                primary_reason = err.reason
                primary_winerror = err.winerror
                raise primary from err
            except Exception as exc:
                reason = (
                    f"assign_process 挂载 worker 异常（{type(exc).__name__}: {exc}）"
                )
                message = f"无法把 JS Worker 挂载到 Job Object 资源护栏：{reason}"
                primary = JsWorkerError(
                    process_limits.JOB_GUARD_ASSIGN_FAILED, message, reason=reason
                )
                primary_event = _JOB_GUARD_EVENTS[process_limits.JOB_GUARD_ASSIGN_FAILED]
                primary_reason = reason
                raise primary from exc
            if assigned is not None and assigned is not True:
                reason = (
                    f"assign_process 返回 {assigned!r}，"
                    "未确认 worker 已挂载到 Job Object 资源护栏"
                )
                message = f"无法把 JS Worker 挂载到 Job Object 资源护栏：{reason}"
                primary = JsWorkerError(
                    process_limits.JOB_GUARD_ASSIGN_FAILED, message, reason=reason
                )
                primary_event = _JOB_GUARD_EVENTS[process_limits.JOB_GUARD_ASSIGN_FAILED]
                primary_reason = reason
                raise primary

            handed_off = True
            return proc, guard
        finally:
            if not handed_off:
                diagnostics: list[str] = []
                termination_ok = True
                if proc is not None:
                    try:
                        _terminate_process_tree(proc)
                    except BaseException as exc:
                        termination_ok = False
                        diagnostics.append(str(exc) or type(exc).__name__)
                    try:
                        _close_worker_streams(proc)
                    except BaseException as exc:
                        diagnostics.append(str(exc) or type(exc).__name__)
                try:
                    process_limits.close_job(guard)
                except BaseException as exc:
                    diagnostics.append(str(exc) or type(exc).__name__)
                if primary is not None:
                    message = primary.message
                    if proc is not None:
                        if termination_ok:
                            message = f"{message}；已终止该 worker"
                        else:
                            message = (
                                f"{message}；无法确认 worker（pid={proc.pid}）进程树已终止，"
                                "请立即检查该进程"
                            )
                    if diagnostics:
                        message = f"{message}；清理诊断：{'；'.join(diagnostics)}"
                    primary.message = message
                    primary.args = (message,)
                    log(
                        "error",
                        primary_event or "js_worker.worker_failed",
                        code=primary.code,
                        reason=primary_reason or primary.reason,
                        **(
                            {"winerror": primary_winerror}
                            if primary_winerror is not None
                            else {}
                        ),
                        **({"pid": proc.pid} if proc is not None else {}),
                    )
                elif diagnostics:
                    active = sys.exc_info()[1]
                    if active is not None:
                        _append_cleanup_diagnostic(active, "；".join(diagnostics))

    async def invoke(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout_seconds: float = 15.0,
        callbacks: WorkerCallbacks | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        """Run one isolated single-use Bun worker invocation and enforce cleanup on exit."""
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError("Run cancelled before Bun worker spawn")
        bun_bin = resolve_bun_executable(self._bun_explicit)
        cb = callbacks or WorkerCallbacks()

        with tempfile.TemporaryDirectory(prefix="zane_bun_env_") as tmp_env_dir:
            env = build_sanitized_worker_env(tmp_env_dir)
            proc, job_guard = await self._spawn_guarded_worker(bun_bin, env)

            try:
                stderr_task = asyncio.create_task(asyncio.to_thread(proc.stderr.read)) if proc.stderr is not None else None

                async def _readline() -> bytes:
                    assert proc.stdout is not None
                    # readline returns at a newline, at `limit` bytes or at EOF, so
                    # an oversized frame is rejected from the first budget+1 bytes
                    # instead of waiting for a fixed-size read to fill.
                    line = await asyncio.to_thread(proc.stdout.readline, _MAX_WORKER_FRAME_BYTES + 1)
                    if len(line) > _MAX_WORKER_FRAME_BYTES:
                        raise JsWorkerError("WORKER_PROTOCOL_ERROR", "JS→Python Worker 帧超过 4 MiB + 64 KiB（4259840 字节，含换行）上限")
                    return line

                stdin_lock = asyncio.Lock()

                async def _write_line(payload: dict[str, Any]) -> None:
                    assert proc.stdin is not None
                    line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
                    if len(line) > _MAX_WORKER_FRAME_BYTES:
                        raise JsWorkerError("WORKER_PROTOCOL_ERROR", "Python→JS Worker 帧超过 4 MiB + 64 KiB（4259840 字节，含换行）上限")
                    async with stdin_lock:
                        await asyncio.to_thread(proc.stdin.write, line)
                        await asyncio.to_thread(proc.stdin.flush)

                async def _communicate() -> dict[str, Any]:
                    assert proc.stdin is not None and proc.stdout is not None
                    await _write_line({"jsonrpc": "2.0", "id": "main", "method": method, "params": params})

                    while True:
                        line_bytes = await _readline()
                        if not line_bytes:
                            stderr_txt = ""
                            if stderr_task is not None:
                                stderr_txt = (await stderr_task).decode("utf-8", errors="replace").strip()
                            raise JsWorkerError("WORKER_EXITED", f"JS Worker 意外退出: {stderr_txt or 'EOF'}")
                        if not line_bytes.endswith(b"\n"):
                            raise JsWorkerError("WORKER_PROTOCOL_ERROR", "JS Worker 返回了不完整的 JSON-RPC 帧")
                        try:
                            msg = json.loads(line_bytes.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                            raise JsWorkerError("WORKER_PROTOCOL_ERROR", "JS Worker 返回了无效的 JSON-RPC 帧") from exc
                        if msg.get("id") == "main" and ("result" in msg or "error" in msg):
                            if "error" in msg:
                                err = msg["error"]
                                raise JsWorkerError(
                                    str(err.get("code") or "WORKER_ERROR"),
                                    str(err.get("message") or "Worker error"),
                                    run_id=str(err["runId"]) if isinstance(err.get("runId"), str) and err["runId"] else None,
                                )
                            res = msg.get("result")
                            return res if isinstance(res, dict) else {"value": res}

                        if msg.get("method"):
                            cb_id = msg.get("id")
                            try:
                                cb_res = await self._handle_callback(str(msg["method"]), msg.get("params") or {}, cb)
                                reply = {"jsonrpc": "2.0", "id": cb_id, "result": cb_res}
                            except JsWorkerError as werr:
                                reply = {"jsonrpc": "2.0", "id": cb_id, "error": {"code": werr.code, "message": werr.message}}
                            except ApiError as aerr:
                                reply = {"jsonrpc": "2.0", "id": cb_id, "error": {"code": aerr.code, "message": aerr.message}}
                            except Exception as exc:
                                reply = {"jsonrpc": "2.0", "id": cb_id, "error": {"code": "HOST_CALLBACK_FAILED", "message": str(exc)}}
                            await _write_line(reply)

                comm_task = asyncio.create_task(_communicate())
                cancel_task = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
                tasks = {comm_task} | ({cancel_task} if cancel_task is not None else set())

                async def _graceful_cancel() -> None:
                    # The whole notification path (stdin lock, blocked pipe write and
                    # JS cleanup) shares one hard deadline: a reader that is not
                    # draining stdin must never extend cancellation past the grace.
                    loop = asyncio.get_running_loop()
                    deadline = loop.time() + _CANCEL_GRACE_SECONDS
                    try:
                        await asyncio.wait_for(
                            _write_line({
                                "jsonrpc": "2.0",
                                "method": _CANCEL_FRAME_METHOD,
                                "params": {"requestId": _CANCEL_FRAME_REQUEST_ID},
                            }),
                            timeout=_CANCEL_GRACE_SECONDS,
                        )
                    except Exception:
                        return
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        return
                    await asyncio.wait({comm_task}, timeout=remaining)

                try:
                    done, _pending = await asyncio.wait(
                        tasks,
                        timeout=timeout_seconds,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                except asyncio.CancelledError:
                    if not comm_task.done():
                        await _graceful_cancel()
                    raise
                else:
                    if cancel_event is not None and cancel_event.is_set():
                        await _graceful_cancel()
                        raise asyncio.CancelledError("Run cancelled during Bun worker execution")
                    if comm_task not in done:
                        raise JsWorkerError("CODE_TIMEOUT", "JS Worker 执行超时")
                    return comm_task.result()
                finally:
                    for task in tasks:
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                primary_error = sys.exc_info()[1]
                cleanup_diagnostics: list[str] = []
                if stderr_task is not None and not stderr_task.done():
                    stderr_task.cancel()
                    await asyncio.gather(stderr_task, return_exceptions=True)
                if proc.poll() is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    except OSError as exc:
                        cleanup_diagnostics.append(
                            f"root proc.kill 清理异常（{type(exc).__name__}: {exc}）"
                        )
                wait_task = asyncio.create_task(asyncio.to_thread(proc.wait))
                try:
                    await asyncio.wait_for(wait_task, timeout=2.0)
                except Exception as exc:
                    cleanup_diagnostics.append(
                        f"root proc.wait 确认退出失败（{type(exc).__name__}: {exc}）"
                    )
                    wait_task.cancel()
                    await asyncio.gather(wait_task, return_exceptions=True)
                for stream_name, stream in (
                    ("stdin", proc.stdin),
                    ("stdout", proc.stdout),
                    ("stderr", proc.stderr),
                ):
                    if stream is not None and hasattr(stream, "close"):
                        try:
                            await asyncio.to_thread(stream.close)
                        except Exception as exc:
                            cleanup_diagnostics.append(
                                f"关闭 worker {stream_name} 失败（{type(exc).__name__}: {exc}）"
                            )
                # Closing the job handle terminates any descendant processes that
                # survived the worker (KILL_ON_JOB_CLOSE); idempotent and a no-op
                # on non-Windows or when no guard was created. Its failure must
                # not be swallowed: without a primary error it becomes a
                # structured failure; with one it is appended as a diagnostic.
                close_error: BaseException | None = None
                try:
                    process_limits.close_job(job_guard)
                except process_limits.JobGuardError as exc:
                    close_error = exc
                    cleanup_diagnostics.append(
                        f"关闭 Job Object 护栏句柄失败（{exc.code}）：{exc.reason}"
                    )
                except BaseException as exc:
                    close_error = exc
                    cleanup_diagnostics.append(
                        f"关闭 Job Object 护栏句柄异常（{type(exc).__name__}: {exc}）"
                    )
                if cleanup_diagnostics:
                    diagnostic = "；".join(cleanup_diagnostics)
                    if primary_error is not None:
                        _append_cleanup_diagnostic(primary_error, diagnostic)
                    else:
                        code = (
                            close_error.code
                            if isinstance(close_error, process_limits.JobGuardError)
                            else "WORKER_CLEANUP_FAILED"
                        )
                        reason = (
                            close_error.reason
                            if isinstance(close_error, process_limits.JobGuardError)
                            else diagnostic
                        )
                        message = f"清理 JS Worker 失败：{diagnostic}"
                        error = JsWorkerError(code, message, reason=reason)
                        if close_error is not None:
                            raise error from close_error
                        raise error
