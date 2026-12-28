"""Strongly typed backend settings and deployment/loopback safety validation."""
from __future__ import annotations

from ipaddress import ip_address
from pathlib import Path
import re

from pydantic import BaseModel, Field, model_validator

_RELEASE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")


def is_loopback_host(host: str) -> bool:
    """Return True if host is an explicit loopback address or localhost."""
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


class BackendSettings(BaseModel):
    """Runtime settings for the unified ASGI backend."""

    host: str = "127.0.0.1"
    port: int = Field(default=0, ge=0, le=65535)
    public_host: str | None = None
    public_port: int | None = Field(default=None, ge=0, le=65535)
    allow_lan_ingress: bool = False
    database_dsn: str | None = None
    data_dir: Path
    source_root: Path
    release_id: str = "dev"
    bun_executable: str | None = None
    is_production: bool = False
    pool_min_size: int = Field(default=1, ge=1, le=32)
    pool_max_size: int = Field(default=12, ge=1, le=64)
    engine_pool_min_size: int = Field(default=1, ge=1, le=32)
    engine_pool_max_size: int = Field(default=6, ge=1, le=64)
    lock_timeout_ms: int = Field(default=2000, ge=100, le=60000)
    statement_timeout_ms: int = Field(default=5000, ge=100, le=120000)
    transaction_timeout_ms: int = Field(default=10000, ge=500, le=300000)

    @model_validator(mode="after")
    def _validate_invariants(self) -> "BackendSettings":
        if not _RELEASE_ID_RE.fullmatch(self.release_id):
            raise ValueError("release_id must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
        if self.pool_max_size < self.pool_min_size:
            raise ValueError("pool_max_size must be >= pool_min_size")
        if self.engine_pool_max_size < self.engine_pool_min_size:
            raise ValueError("engine_pool_max_size must be >= engine_pool_min_size")
        src_resolved = self.source_root.resolve()
        data_resolved = self.data_dir.resolve()
        if data_resolved == src_resolved or data_resolved.is_relative_to(src_resolved):
            raise ValueError("data_dir must reside outside source_root to keep source tree clean")
        if self.public_port is not None and not self.allow_lan_ingress:
            if not is_loopback_host(self.host) or (
                self.public_host is not None and not is_loopback_host(self.public_host)
            ):
                raise ValueError("non-loopback listener with public_port requires allow_lan_ingress=True")
        elif self.public_host is not None and not is_loopback_host(self.public_host) and not self.allow_lan_ingress:
            raise ValueError("non-loopback public_host requires allow_lan_ingress=True")
        return self
