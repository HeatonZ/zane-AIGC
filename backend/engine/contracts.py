"""Core capability taxonomy, external task receipt states, provider protocol, and capability registry."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol
from uuid import UUID
import weakref

from backend.core.errors import ApiError

# 跨 generation 共享的 tela serve 让渡注册表。contracts 是 hot-update protected
# 模块（所有 generation 单一身份），因此这里的对象被新旧 generation 共同可见。
# 元素为实现了 async yield_gpu() 的对象；弱引用不阻止其 GC。用于热更新 retain 期
# 内让新 generation 能停掉旧 generation 仍驻留的 serve，避免双模型占 GPU/OOM。
TELA_SERVE_YIELDERS: "weakref.WeakSet[Any]" = weakref.WeakSet()
# 进程内跨 generation 的单例租约持有者；跨进程由操作系统命名互斥锁约束。
TELA_PROCESS_LEASE: dict[str, Any] = {"holder": None}

# Only the 12 active core capabilities exist in the redesigned backend.
# The 11 retired legacy capabilities are restricted to read-only historical archive migration.
CORE_CAPABILITY_IDS: tuple[str, ...] = (
    "core.comfyui",
    "core.llm",
    "core.http_request",
    "core.mcp_tool",
    "core.tela",
    "core.music",
    "core.audiocpp_tts",
    "core.audiocpp_asr",
    "core.video_interpolate",
    "core.blender",
    "core.code",
    "core.scene",
)

RETIRED_CAPABILITY_PREFIXES: tuple[str, ...] = (
    "media.video_concat",
    "comfyui.",
    "llm.",
    "tts.",
    "legacy.",
    "compat.",
)

GpuMode = Literal["none", "shared", "exclusive"]


class ExternalReceiptState(StrEnum):
    """Idempotent submission lifecycle preventing blind retries on lost responses."""

    SUBMITTING = "submitting"
    SUBMITTED = "submitted"
    COMPLETED = "completed"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ExternalReceiptRecord:
    """Persisted external task receipt preventing duplicate billable submissions."""

    run_id: UUID
    step_id: str
    item_key: str
    provider: str
    external_id: str | None
    state: ExternalReceiptState
    payload: dict[str, Any] = field(default_factory=dict)
    updated_at: str = ""


@dataclass(frozen=True, slots=True)
class ProviderOutcome:
    """Normalized execution output or bounded failure returned by capability providers."""

    status: Literal["completed", "failed", "submitted"]
    outputs: dict[str, Any] = field(default_factory=dict)
    external_id: str | None = None
    outcome_unknown: bool = False
    error_code: str | None = None
    error_message: str | None = None
    receipt_state: ExternalReceiptState = ExternalReceiptState.COMPLETED


@dataclass(frozen=True, slots=True)
class StepResult:
    """Compatibility summary returned by simple capability executors."""

    outputs: dict[str, Any]
    receipt_state: ExternalReceiptState = ExternalReceiptState.COMPLETED
    external_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderContext:
    """Invocation context delivered to capability adapters by WorkflowExecutor."""

    run_id: UUID
    step_id: str
    item_key: str
    inputs: dict[str, Any]
    config: dict[str, Any]
    cancel_event: asyncio.Event
    existing_receipt: ExternalReceiptRecord | None = None
    output_ports: tuple[dict[str, Any], ...] = ()
    call_stack: tuple[str, ...] = ()

class CapabilityProvider(Protocol):
    """Unified interface implemented by all 7 core capability executors."""

    capability_id: str
    gpu_mode: GpuMode
    external_receipt_required: bool

    async def validate_config(self, config: dict[str, Any]) -> None: ...

    async def execute(self, ctx: ProviderContext) -> ProviderOutcome: ...


def resolve_gpu_mode(provider: CapabilityProvider, config: dict[str, Any]) -> GpuMode:
    """Pick the GPU pool for one invocation, honouring per-config escalation.

    `core.code` is a CPU adapter by default, but a step that declares the
    `video_postprocess` host operation runs an 8 GiB class RelayVSR inference.
    Providers expose `gpu_mode_for(config)` when the pool depends on the step
    config; everything else keeps its static `gpu_mode`.
    """
    resolver = getattr(provider, "gpu_mode_for", None)
    if callable(resolver):
        resolved = resolver(config)
        if resolved in ("none", "shared", "exclusive"):
            return resolved
    return provider.gpu_mode


class RunQueuePort(Protocol):
    """PostgreSQL lease-based run queue contract."""

    async def claim_next(self, project_key: str, claim_token: UUID, lease_seconds: int) -> dict[str, Any] | None: ...

    async def complete(self, run_id: UUID, claim_token: UUID) -> bool: ...

    async def recover_expired(self, project_key: str) -> int: ...


def validate_capability_id(capability_id: str) -> str:
    """Ensure only the canonical core capabilities can run on the new backend."""
    if capability_id in CORE_CAPABILITY_IDS:
        return capability_id
    if any(capability_id == p or capability_id.startswith(p) for p in RETIRED_CAPABILITY_PREFIXES):
        raise ApiError(410, "LEGACY_CAPABILITY_RETIRED", f"历史兼容能力已退役，仅支持只读归档: {capability_id}")
    raise ApiError(400, "UNSUPPORTED_CAPABILITY", f"未知或不开放的核心能力: {capability_id}")


def normalize_capability_id(raw_capability: str) -> str:
    """Resolve short aliases like 'comfyui' to 'core.comfyui' while keeping dotted retired IDs intact for 410."""
    if "." not in raw_capability and f"core.{raw_capability}" in CORE_CAPABILITY_IDS:
        return validate_capability_id(f"core.{raw_capability}")
    return validate_capability_id(raw_capability)


_NON_PROVIDER_KINDS = frozenset({"capability", "review"})


def step_capability_id(step: dict[str, Any]) -> str | None:
    """Resolve a workflow step's capability ID across current and scene-set contracts.

    Current runs carry ``capability``; scene drafts carry ``capabilityId`` with
    ``kind: "capability"`` describing the step shape; archives may only carry
    ``kind: "core.*"``. Shape markers are never treated as capability IDs.
    Returns ``None`` for non-provider steps such as review.
    """
    for key in ("capability", "capabilityId"):
        raw = step.get(key)
        if isinstance(raw, str) and raw.strip():
            return normalize_capability_id(raw.strip())
    kind = step.get("kind")
    if isinstance(kind, str) and kind.strip() and kind.strip() not in _NON_PROVIDER_KINDS:
        return normalize_capability_id(kind.strip())
    return None


class ProviderRegistry:
    """Registry strictly limited to the canonical CORE_CAPABILITY_IDS."""
    def __init__(self) -> None:
        self._providers: dict[str, CapabilityProvider] = {}

    def register(self, provider: CapabilityProvider) -> None:
        cap_id = validate_capability_id(provider.capability_id)
        if cap_id in self._providers:
            raise ValueError(f"Duplicate capability provider: {cap_id}")
        self._providers[cap_id] = provider

    def get(self, capability_id: str) -> CapabilityProvider:
        cap_id = validate_capability_id(capability_id)
        provider = self._providers.get(cap_id)
        if provider is None:
            raise ApiError(503, "CAPABILITY_UNAVAILABLE", f"能力适配器尚未装配: {cap_id}")
        return provider

    @property
    def registered_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._providers.keys()))
