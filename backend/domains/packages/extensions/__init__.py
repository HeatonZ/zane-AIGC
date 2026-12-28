"""Extension package discovery via directory scanning (hot-update safe)."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import sys

from .contract import ExtensionContract, ExtensionRegistry, InputCompatibilityPolicy

__all__ = [
    "ExtensionContract",
    "ExtensionRegistry",
    "InputCompatibilityPolicy",
    "discover_extensions",
    "get_default_extension_registry",
    "get_legacy_action_labels",
]

_DEFAULT_CONTRACT_FILENAMES = frozenset({"contract.py"})
_default_registry: ExtensionRegistry | None = None


def discover_extensions(directory: Path | None = None) -> ExtensionRegistry:
    """Scan an extension directory for modules exporting ``CONTRACTS``.

    Default directory uses ``importlib.util.find_spec`` + ``module_from_spec`` +
    ``exec_module`` so snapshot loading (``GenerationFinder`` + ``_SnapshotLoader``)
    handles relative imports and rejects dynamic imports. Explicit directories load
    directly from file paths with isolated names so cached ``sys.modules`` entries
    never leak across directories. Never calls ``importlib.import_module``.
    """
    root = Path(directory).resolve() if directory is not None else Path(__file__).resolve().parent
    files = sorted(
        p for p in root.iterdir()
        if p.is_file() and p.suffix == ".py" and not p.stem.startswith("_")
        and p.name not in _DEFAULT_CONTRACT_FILENAMES
    )
    if not files:
        return ExtensionRegistry(())

    collected: list[ExtensionContract] = []
    for file_path in files:
        if directory is None:
            fullname = f"{__package__}.{file_path.stem}"
            spec = None
        else:
            digest = hashlib.sha256(f"{root}\0{file_path}".encode("utf-8")).hexdigest()[:16]
            fullname = f"{__name__}._custom_{digest}_{file_path.stem}"
            spec = importlib.util.spec_from_file_location(fullname, str(file_path))
        try:
            if spec is None:
                spec = importlib.util.find_spec(fullname)
            if spec is None or spec.loader is None:
                raise ImportError(f"cannot find module spec for {fullname}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
        except BaseException as exc:
            sys.modules.pop(fullname, None)
            raise RuntimeError(f"failed to load extension module {fullname}: {exc}") from exc
        contracts = getattr(module, "CONTRACTS", None)
        if contracts is not None:
            collected.extend(contracts)

    return ExtensionRegistry(collected)


def get_default_extension_registry() -> ExtensionRegistry:
    """Lazily construct and cache the process-wide default extension registry."""
    global _default_registry
    if _default_registry is None:
        _default_registry = discover_extensions()
    return _default_registry


def get_legacy_action_labels() -> dict[str, str]:
    """Preserve the pre-contribution helper/custom-registry label set.

    This historical compatibility composition is intentionally separate from
    registry discovery: newer labels only come from the injected registry.
    Imports stay lazy to avoid the service/runtime/business-extension cycle.
    """
    from .drama import LEGACY_ACTION_LABELS as drama_labels
    from .story_video import LEGACY_ACTION_LABELS as story_labels

    return {**drama_labels, **story_labels}
