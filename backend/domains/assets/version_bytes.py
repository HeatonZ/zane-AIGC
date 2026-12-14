"""Bounded byte payload for one exact asset version."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AssetVersionBytes:
    """Authoritative bytes and metadata for `assetId + assetVersion`."""

    asset_id: str
    version: int
    filename: str
    mime_type: str
    sha256: str
    content: bytes
