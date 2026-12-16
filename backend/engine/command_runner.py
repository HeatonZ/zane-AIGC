"""Provider-neutral Tela process execution with a restricted environment."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess

from backend.core.errors import ApiError


async def run_tela_command(command: list[str], *, timeout_seconds: float, cancel_event: asyncio.Event, cwd: Path) -> tuple[int, bytes, bytes]:
    allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "HOME", "LANG", "LC_ALL", "TELA_MODELS", "TELA_CACHE"}
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    env["TELA_MODELS"] = str(cwd)
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tela-process")
    process = subprocess.Popen(
        command,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    try:
        communicate_task = asyncio.get_running_loop().run_in_executor(executor, process.communicate)
        cancelled_task = asyncio.create_task(cancel_event.wait())
        try:
            done, _pending = await asyncio.wait(
                {communicate_task, cancelled_task},
                timeout=timeout_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if communicate_task not in done:
                error = ApiError(504, "TELA_PROCESS_TIMEOUT", "Tela CLI 执行超时") if cancelled_task not in done else ApiError(409, "RUN_CANCELLED", "Tela 任务已取消")
                raise error
            stdout, stderr = communicate_task.result()
            return process.returncode or 0, stdout or b"", (stderr or b"")[-8192:]
        finally:
            for task in (communicate_task, cancelled_task):
                if not task.done():
                    task.cancel()
            if communicate_task.done() and not communicate_task.cancelled() and not communicate_task.exception():
                communicate_task.result()
            await asyncio.gather(communicate_task, cancelled_task, return_exceptions=True)
    finally:
        try:
            if process.poll() is None:
                process.kill()
            try:
                await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(executor, process.wait), timeout=2)
            except asyncio.TimeoutError:
                pass
        finally:
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
            executor.shutdown(wait=False, cancel_futures=True)
