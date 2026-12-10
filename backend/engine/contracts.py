"""Core capability taxonomy, external task receipt states, and engine protocols."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

# Only the 7 active core capabilities exist in the redesigned backend.
# The 11 retired legacy capabilities are restricted to read-only historical archive migration.
CORE_CAPABILITY_IDS: tuple[str, ...] = (
    "core.comfyui",
    "core.llm",
    "core.http_request",
    "core.mcp_tool",
    "core.tela",
    "core.qwen_tts",
    "core.code",
)


class ExternalReceiptState(StrEnum):
    """Idempotent submission lifecycle preventing blind retries on lost responses."""

    SUBMITTING = "submitting"
    SUBMITTED = "submitted"
    COMPLETED = "completed"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class StepResult:
    """Normalized execution output returned by every capability provider."""

    outputs: dict[str, Any]
    receipt_state: ExternalReceiptState = ExternalReceiptState.COMPLETED
    external_id: str | None = None


class CapabilityProvider(Protocol):
    """Unified interface implemented by all 7 core capability executors in M3+."""

    capability_id: str

    async def validate_config(self, config: dict[str, Any]) -> None: ...

    async def execute(self, run_id: UUID, step_id: str, inputs: dict[str, Any], config: dict[str, Any]) -> StepResult: ...


class RunQueuePort(Protocol):
    """PostgreSQL lease-based run queue contract (extended in M3)."""

    async def claim_next(self, project_key: str, claim_token: UUID, lease_seconds: int) -> dict[str, Any] | None: ...

    async def complete(self, run_id: UUID, claim_token: UUID) -> bool: ...

    async def recover_expired(self, project_key: str) -> int: ...
