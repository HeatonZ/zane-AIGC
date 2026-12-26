"""Extension package discovery via directory scanning (hot-update safe)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

from .contract import ExtensionContract, ExtensionRegistry

__all__ = [
    "ExtensionContract",
    "ExtensionRegistry",
    "discover_extensions",
    "get_default_extension_registry",
]

_DEFAULT_CONTRACT_FILENAMES = frozenset({"contract.py"})
_default_registry: ExtensionRegistry | None = None


def discover_extensions(directory: Path | None = None) -> ExtensionRegistry:
    """Scan an extension directory for modules exporting ``CONTRACTS``.

    Uses ``importlib.util.find_spec`` + ``module_from_spec`` + ``exec_module`` so
    snapshot loading (``GenerationFinder`` + ``_SnapshotLoader``) handles relative
    imports and rejects dynamic imports. Never calls ``importlib.import_module``.
    """
    root = Path(directory).resolve() if directory is not None else Path(__file__).resolve().parent
    files = sorted(
        p for p in root.iterdir()
        if p.is_file() and p.suffix == ".py" and not p.stem.startswith("_")
        and p.name not in _DEFAULT_CONTRACT_FILENAMES
    )
    if not files:
        return ExtensionRegistry(())

    # When scanning an explicit directory, let ``find_spec(f"{__package__}.{stem}")``
    # resolve inside it by temporarily prepending it to this package's __path__.
    pkg_module = sys.modules[__package__]
    search_path = getattr(pkg_module, "__path__", None)
    restore_path: list[str] | None = None
    if directory is not None and isinstance(search_path, list) and str(root) not in search_path:
        restore_path = list(search_path)
        search_path.insert(0, str(root))

    collected: list[ExtensionContract] = []
    try:
        for file_path in files:
            fullname = f"{__package__}.{file_path.stem}"
            try:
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
    finally:
        if restore_path is not None and isinstance(search_path, list):
            search_path[:] = restore_path

    return ExtensionRegistry(collected)


def get_default_extension_registry() -> ExtensionRegistry:
    """Lazily construct and cache the process-wide default extension registry."""
    global _default_registry
    if _default_registry is None:
        _default_registry = discover_extensions()
    return _default_registry
