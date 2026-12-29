"""Constants, helper functions, and request schemas for SystemSettingsService."""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from backend.engine.scheduler import resolve_step_limits

from .repo import SettingsRepository


_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_MCP_ENV_RE = re.compile(r"^MCP_[A-Z0-9_]{1,124}$")
_TELA_DIRS = ("diffusion_models", "text_encoders", "vae", "loras")
_WEBHOOK_FORMATS = [
    {"id": "discord", "label": "Discord", "maxChars": 1900},
    {"id": "slack", "label": "Slack", "maxChars": 2900},
    {"id": "feishu", "label": "飞书自定义机器人", "maxChars": 3500},
    {"id": "generic", "label": "通用 JSON", "maxChars": 1900},
]
_WEBHOOK_EVENTS = [
    "run.queued",
    "run.started",
    "run.waiting",
    "run.completed",
    "run.failed",
    "run.cancelled",
    "run.stale",
    "step.failed",
    "step.completed_with_errors",
    "review.approve",
    "review.redo",
]
_DEFAULT_WEBHOOK_EVENTS = ["run.waiting", "run.completed", "run.failed", "run.cancelled", "run.stale"]


def _webhook_aggregate_seconds(value: Any) -> int:
    """Clamp persisted or legacy aggregate windows to the advertised 5–300 contract."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 30
    return parsed if 5 <= parsed <= 300 else 30


def _webhook_events(value: Any) -> list[str]:
    """Filter saved events to the whitelist in the canonical fixed order."""
    if not isinstance(value, list):
        return list(_DEFAULT_WEBHOOK_EVENTS)
    selected = set(value)
    return [event for event in _WEBHOOK_EVENTS if event in selected]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _mask_secret(secret: str) -> tuple[str, str]:
    if not secret:
        return "", ""
    last4 = secret[-4:] if len(secret) >= 4 else secret
    return f"****{last4}", last4


def _mask_url(url: str) -> str:
    if not url:
        return ""
    parsed = urlsplit(url)
    host = parsed.netloc or "webhook"
    return f"{parsed.scheme or 'https'}://{host}/****"


class ConnectionSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    comfyuiBaseUrl: str = ""
    projectDirectory: str = ""
    workflowTimeoutMinutes: int = Field(default=30, ge=1, le=240)


class TelaLoraModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file: str = ""
    strength: float = Field(default=1.0, ge=-5.0, le=5.0)


class TelaUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    enabled: bool = False
    executablePath: str = ""
    modelsPath: str = ""
    checkpoints: dict[str, str] = Field(default_factory=dict)
    loras: dict[str, TelaLoraModel] = Field(default_factory=dict)
    textEncoder: str = ""
    videoVae: str = ""
    videoVaeDecoder: str = ""
    audioVae: str = ""
    imageVae: str = ""
    device: int = Field(default=0, ge=0, le=32)
    vramBudget: Literal["auto", "6gb", "8gb", "12gb", "14gb", "16gb"] = "auto"
    timeoutMinutes: int = Field(default=30, ge=1, le=240)
    serveEnabled: bool = True
    serveIdleFreeSeconds: int = Field(default=1800, ge=0, le=3600)


class TaskConcurrencyUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    maxActiveGpuSteps: int | None = Field(default=None, ge=1, le=32)
    maxActiveGeneralSteps: int | None = Field(default=None, ge=1, le=32)
    maxActiveRuns: int | None = Field(default=None, ge=1, le=32)
    generalMaxActiveRuns: int | None = Field(default=None, ge=1, le=32)


class LocalExportUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    root: str = Field(default="", max_length=1024)


class NotificationWebhookUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    enabled: bool | None = None
    url: str | None = Field(default=None, max_length=2048)
    webhookFormat: Literal["discord", "slack", "feishu", "generic"] | None = None
    events: list[str] | None = None
    aggregateSeconds: int | None = Field(default=None, ge=5, le=300)


class DirectLlmCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    providerId: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    protocol: Literal["openai-chat", "anthropic"]
    baseUrl: str = Field(min_length=1, max_length=2048)
    allowLoopback: bool = False
    apiKey: str | None = Field(default=None, max_length=2048)
    apiKeyEnv: str | None = Field(default=None, max_length=128)
    models: list[str] = Field(default_factory=list, max_length=200)
    enabled: bool = True


class DirectLlmUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    name: str = Field(min_length=1, max_length=120)
    protocol: Literal["openai-chat", "anthropic"]
    baseUrl: str = Field(min_length=1, max_length=2048)
    allowLoopback: bool = False
    apiKey: str | None = Field(default=None, max_length=2048)
    apiKeyEnv: str | None = Field(default=None, max_length=128)
    models: list[str] | None = Field(default=None, max_length=200)
    enabled: bool = True


class DeleteWithRevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)


class McpServerCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    serverId: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=1, max_length=2048)
    tokenEnv: str | None = Field(default=None, max_length=128)
    enabled: bool = True


class McpServerUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=1, max_length=2048)
    tokenEnv: str | None = Field(default=None, max_length=128)
    enabled: bool = True


async def apply_saved_step_limits(scheduler: Any | None, repo: Any) -> None:
    """Apply saved (or env-default) step caps to a host-owned scheduler.

    The scheduler is shared across hot-update generations, so this runs exactly once
    at host startup against the authoritative settings repo — never per generation
    build, which would reset an operator's live change to a stale snapshot.
    """
    if scheduler is None:
        return
    row = await repo.get("task-concurrency")
    saved = row.value if row else {}
    gpu, gen = resolve_step_limits()
    scheduler.configure(
        gpu_limit=int(saved.get("maxActiveGpuSteps") or gpu),
        general_limit=int(saved.get("maxActiveGeneralSteps") or gen),
    )
