"""Extension capability contracts for code scene packages (no third-party deps)."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

ExportHandler = Callable[[Any, dict[str, Any], Any], Awaitable[dict[str, Any]]]
TitleProjection = Callable[[Mapping[str, Any], str], str | None]


@dataclass(frozen=True, slots=True)
class AdminMcpContribution:
    """Declares an admin-only MCP endpoint, HTTP scope prefixes and key resolution."""

    endpoint: str
    path_prefixes: tuple[str, ...]
    tool_names: frozenset[str]
    scoped_tools: Callable[[Any], frozenset[str]]
    resolve_key: Callable[[str | None], str | None]
    key_header: str
    doc_source: str
    doc_note: str
    register_operations: Callable[[Any, Any, Any], None]


@dataclass(frozen=True, slots=True)
class InputCompatibilityPolicy:
    """Per-package legacy input compatibility declared by an extension contract.

    Empty by default: no default action, no aliases and no field conversions.
    Conversions only apply to top-level inputs of the declared package.
    """

    default_action: str | None = None
    action_aliases: Mapping[str, str] = field(default_factory=dict)
    numeric_text_fields: frozenset[str] = frozenset()
    json_text_fields: frozenset[str] = frozenset()
    ratio_fields: frozenset[str] = frozenset()
    auto_j_cut_fields: frozenset[str] = frozenset()
    empty_select_defaults: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class OutcomeEvidence:
    """Platform-computed evidence for confirming one fenced business-ledger write.

    `package_id`, `action`, `package_run_id`, `inputs` and `ledger` are platform
    authoritative values. `reported_file` is the only value derived from worker
    output: a non-empty string from `result.outputs.file`, otherwise `None`.
    """

    package_id: str
    action: str
    package_run_id: str
    inputs: Mapping[str, Any]
    ledger: Mapping[str, Any]
    reported_file: str | None = None


@dataclass(frozen=True, slots=True)
class ExtensionContract:
    """Declares which platform capabilities a business package opts into.

    `title_projection(inputs, action_label)` may return a business-specific run
    title; an empty result or an exception falls back to the platform title.
    """

    package_ids: tuple[str, ...]
    user_state: bool = False
    asset_save: bool = False
    creation_fence: bool = False
    export_kinds: tuple[str, ...] = ()
    export_video_filename: str | None = None
    export_strict_video: bool = False
    presentation_repair: Callable[[dict], None] | None = None
    admin_mcp: AdminMcpContribution | None = None
    export_handlers: Mapping[str, ExportHandler] = field(default_factory=dict)
    action_labels: Mapping[str, str] = field(default_factory=dict)
    title_projection: TitleProjection | None = None
    input_compatibility: InputCompatibilityPolicy = field(default_factory=InputCompatibilityPolicy)
    confirm_outcome: Callable[[OutcomeEvidence], bool] | None = None


class ExtensionRegistry:
    """Immutable lookup of contracts by package id; duplicate ids fail fast."""

    def __init__(self, contracts: Iterable[ExtensionContract]) -> None:
        items = tuple(contracts)
        by_package: dict[str, ExtensionContract] = {}
        admin_items: list[AdminMcpContribution] = []
        admin_endpoints: set[str] = set()
        for contract in items:
            if not contract.package_ids:
                raise ValueError("extension contract must declare at least one package_id")
            for package_id in contract.package_ids:
                if package_id in by_package:
                    raise ValueError(f"duplicate extension package_id: {package_id}")
                by_package[package_id] = contract
            if contract.admin_mcp is not None:
                if contract.admin_mcp.endpoint in admin_endpoints:
                    raise ValueError(f"duplicate admin mcp endpoint: {contract.admin_mcp.endpoint}")
                admin_endpoints.add(contract.admin_mcp.endpoint)
                admin_items.append(contract.admin_mcp)
        self._contracts = items
        self._by_package = by_package
        self._admin_contributions = tuple(admin_items)

    def for_package(self, package_id: str) -> ExtensionContract | None:
        return self._by_package.get(package_id)

    def contracts(self) -> tuple[ExtensionContract, ...]:
        return self._contracts

    def package_ids(self) -> set[str]:
        return set(self._by_package)

    def admin_contributions(self) -> tuple[AdminMcpContribution, ...]:
        return self._admin_contributions

    def action_labels(self) -> dict[str, str]:
        labels: dict[str, str] = {}
        for contract in self._contracts:
            labels.update(contract.action_labels)
        return labels
