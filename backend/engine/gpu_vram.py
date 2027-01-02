"""VRAM inspection, model memory estimation, and GPU OOM detection helpers."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import inspect
import math
import os
from pathlib import Path
import re
import subprocess
from typing import Any

from .contracts import ProviderOutcome

DEFAULT_VRAM_HEADROOM_MB = 2048
MIN_VRAM_HEADROOM_MB = 512
MAX_VRAM_HEADROOM_MB = 16384
SKIP_YIELD_ENV = "ZANE_GPU_SKIP_YIELD_WHEN_ENOUGH_VRAM"
VRAM_HEADROOM_ENV = "ZANE_GPU_VRAM_HEADROOM_MB"

_FALSEY_ENV_VALUES = frozenset({"0", "false", "off", "no"})
_MAX_MODEL_DIR_FILES = 512
_STDERR_TAIL_CHARS = 400

_GPU_OOM_RE = re.compile(
    r"(?:"
    r"out\s+of\s+memory"
    r"|cuda_error_out_of_memory"
    r"|cudaerror(?:memoryallocation|outofmemory)"
    r"|cublas_status_alloc_failed"
    r"|ggml_cuda_[^\n]*alloc[^\n]*failed"
    r"|failed\s+to\s+allocate[^\n]*(?:cuda|vram|gpu|buffer)"
    r"|cudamalloc[^\n]*failed"
    r"|vk_error_out_of_device_memory"
    r"|hiperroroutofmemory"
    r"|insufficient[^\n]*vram"
    r"|显存不足"
    r")",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class GpuVramRequirement:
    """Per-invocation VRAM footprint declaration for conditional GPU yield."""

    device: int | None
    required_mb: int | None
    allow_skip_yield: bool = False
    retry_on_oom: bool = False
    cpu_only: bool = False
    label: str = ""


def is_skip_yield_enabled() -> bool:
    """Whether lightweight GPU steps may skip yielding when VRAM is sufficient."""
    raw = os.environ.get(SKIP_YIELD_ENV)
    if raw is None:
        return True
    return raw.strip().lower() not in _FALSEY_ENV_VALUES


def resolve_vram_headroom_mb() -> int:
    """Return safety VRAM headroom in MiB from env, falling back to 2048 MiB."""
    raw = os.environ.get(VRAM_HEADROOM_ENV)
    if raw is None or not str(raw).strip():
        return DEFAULT_VRAM_HEADROOM_MB
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_VRAM_HEADROOM_MB
    if MIN_VRAM_HEADROOM_MB <= value <= MAX_VRAM_HEADROOM_MB:
        return value
    return DEFAULT_VRAM_HEADROOM_MB


def resolve_physical_gpu_index(logical_device: int) -> int | None:
    """Map a logical CUDA device index to a physical nvidia-smi GPU index.

    Fails closed (returns None) for negative indices, UUIDs, or out-of-range
    ``CUDA_VISIBLE_DEVICES`` entries so we never read the wrong card's VRAM.
    """
    if isinstance(logical_device, bool) or logical_device < 0:
        return None
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    if visible is None or not visible.strip():
        return logical_device
    entries = [part.strip() for part in visible.split(",") if part.strip()]
    if logical_device >= len(entries):
        return None
    token = entries[logical_device]
    try:
        physical = int(token)
    except ValueError:
        return None
    return physical if physical >= 0 else None


def query_free_vram_mb(device: int, *, timeout_seconds: float = 2.0) -> int | None:
    """Query dedicated free VRAM in MiB via nvidia-smi; returns None on any failure."""
    physical_index = resolve_physical_gpu_index(device)
    if physical_index is None:
        return None
    try:
        completed = subprocess.run(
            ["nvidia-smi", "--query-gpu=index,memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0 or not completed.stdout:
        return None
    for line in completed.stdout.splitlines():
        parts = line.split(",")
        if len(parts) < 2:
            continue
        try:
            idx = int(parts[0].strip())
        except ValueError:
            continue
        if idx != physical_index:
            continue
        try:
            free_mb = int(float(parts[1].strip()))
        except ValueError:
            return None
        return free_mb if free_mb >= 0 else None
    return None


async def async_query_free_vram_mb(device: int, *, timeout_seconds: float = 2.0) -> int | None:
    """Run ``query_free_vram_mb`` off the event loop."""
    return await asyncio.to_thread(query_free_vram_mb, device, timeout_seconds=timeout_seconds)


def query_total_vram_mb(device: int, *, timeout_seconds: float = 2.0) -> int | None:
    """Query total physical VRAM in MiB via nvidia-smi; returns None on any failure."""
    physical_index = resolve_physical_gpu_index(device)
    if physical_index is None:
        return None
    try:
        completed = subprocess.run(
            ["nvidia-smi", "--query-gpu=index,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0 or not completed.stdout:
        return None
    for line in completed.stdout.splitlines():
        parts = line.split(",")
        if len(parts) < 2:
            continue
        try:
            idx = int(parts[0].strip())
        except ValueError:
            continue
        if idx != physical_index:
            continue
        try:
            total_mb = int(float(parts[1].strip()))
        except ValueError:
            return None
        return total_mb if total_mb >= 0 else None
    return None


async def async_query_total_vram_mb(device: int, *, timeout_seconds: float = 2.0) -> int | None:
    """Run ``query_total_vram_mb`` off the event loop."""
    return await asyncio.to_thread(query_total_vram_mb, device, timeout_seconds=timeout_seconds)


def estimate_model_vram_mb(
    model_path: Path | str | None,
    *,
    multiplier: float = 1.4,
    overhead_mb: int = 512,
    min_mb: int = 1024,
) -> int | None:
    """Conservatively estimate required VRAM in MiB from a model file or directory."""
    if not model_path:
        return None
    try:
        path = Path(model_path)
        if path.is_file():
            total_bytes = path.stat().st_size
        elif path.is_dir():
            total_bytes = 0
            count = 0
            for entry in path.rglob("*"):
                if not entry.is_file():
                    continue
                count += 1
                if count > _MAX_MODEL_DIR_FILES:
                    return None
                total_bytes += entry.stat().st_size
        else:
            return None
    except OSError:
        return None
    if total_bytes <= 0:
        return None
    model_mb = math.ceil(total_bytes / (1024 * 1024))
    return max(min_mb, int(math.ceil(model_mb * multiplier)) + overhead_mb)


def is_gpu_oom_text(text: str | None) -> bool:
    """Return True if diagnostic text indicates a GPU/VRAM allocation failure."""
    if not text:
        return False
    return _GPU_OOM_RE.search(text) is not None


def is_gpu_oom_outcome(outcome: ProviderOutcome) -> bool:
    """Return True if a failed ProviderOutcome looks like a GPU OOM error."""
    if outcome.status != "failed":
        return False
    return is_gpu_oom_text(outcome.error_message)


def format_process_stderr_detail(raw_stderr: str, sanitizer: Callable[[str], str]) -> str:
    """Sanitize process stderr while keeping a tail OOM marker visible after truncation."""
    detail = sanitizer(raw_stderr)
    if is_gpu_oom_text(raw_stderr) and not is_gpu_oom_text(detail):
        return sanitizer(raw_stderr[-_STDERR_TAIL_CHARS:])
    return detail


async def resolve_gpu_vram_requirement(
    provider: Any,
    config: dict[str, Any],
    inputs: dict[str, Any],
) -> GpuVramRequirement | None:
    """Invoke a provider's optional ``gpu_vram_requirement`` hook fail-closed."""
    fn = getattr(provider, "gpu_vram_requirement", None)
    if not callable(fn):
        return None
    try:
        result = fn(config, inputs)
        if inspect.isawaitable(result):
            result = await result
    except asyncio.CancelledError:
        raise
    except Exception:
        return None
    return result if isinstance(result, GpuVramRequirement) else None
