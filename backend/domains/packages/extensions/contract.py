"""Extension capability contracts for code scene packages (no third-party deps)."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ExtensionContract:
    """Declares which platform capabilities a business package opts into."""

    package_ids: tuple[str, ...]
    user_state: bool = False
    asset_save: bool = False
    creation_fence: bool = False
    export_kinds: tuple[str, ...] = ()
    export_video_filename: str | None = None
    export_strict_video: bool = False
    presentation_repair: Callable[[dict], None] | None = None


class ExtensionRegistry:
    """Immutable lookup of contracts by package id; duplicate ids fail fast."""

    def __init__(self, contracts: Iterable[ExtensionContract]) -> None:
        items = tuple(contracts)
        by_package: dict[str, ExtensionContract] = {}
        for contract in items:
            if not contract.package_ids:
                raise ValueError("extension contract must declare at least one package_id")
            for package_id in contract.package_ids:
                if package_id in by_package:
                    raise ValueError(f"duplicate extension package_id: {package_id}")
                by_package[package_id] = contract
        self._contracts = items
        self._by_package = by_package

    def for_package(self, package_id: str) -> ExtensionContract | None:
        return self._by_package.get(package_id)

    def contracts(self) -> tuple[ExtensionContract, ...]:
        return self._contracts

    def package_ids(self) -> set[str]:
        return set(self._by_package)
