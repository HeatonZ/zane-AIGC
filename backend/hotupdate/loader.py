"""Load a backend snapshot into a generation-specific import namespace."""
from __future__ import annotations

import ast
import importlib
import re
import sys
import tokenize
from collections.abc import Mapping, Sequence
from importlib.abc import Loader, MetaPathFinder
from importlib.machinery import ModuleSpec
from keyword import iskeyword
from pathlib import Path
from types import ModuleType

from backend.hotupdate.snapshot import HotUpdateError

_LINE_END = re.compile(rb"\r\n?|\n")
_FROM_START = re.compile(rb"from(?:[ \t\f]|\\(?:\r\n?|\n))+")
_DYNAMIC_IMPORTS = {"importlib": "import_module", "builtins": "__import__"}


def _is_backend(name: str) -> bool:
    return name == "backend" or name.startswith("backend.")


def _dynamic_import_names(tree: ast.Module) -> set[tuple[str, ...]]:
    names = {("__import__",), *_DYNAMIC_IMPORTS.items()}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in _DYNAMIC_IMPORTS:
                    names.add((alias.asname or alias.name, _DYNAMIC_IMPORTS[alias.name]))
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in _DYNAMIC_IMPORTS:
            for alias in node.names:
                if alias.name == _DYNAMIC_IMPORTS[node.module]:
                    names.add((alias.asname or alias.name,))
    return names


class _BackendImportRewriter(ast.NodeTransformer):
    def __init__(self, source: bytes, prefix: str, tree: ast.Module) -> None:
        self._source = source
        self._prefix = prefix
        self._line_starts = [0, *(match.end() for match in _LINE_END.finditer(source))]
        self._dynamic_names = _dynamic_import_names(tree)
        self._insertions: list[tuple[int, bytes]] = []

    def _prepend_prefix(self, offset: int) -> None:
        self._insertions.append((offset, f"{self._prefix}.".encode()))

    def visit_Import(self, node: ast.Import) -> ast.Import:
        for alias in node.names:
            if not _is_backend(alias.name):
                continue
            self._prepend_prefix(self._line_starts[alias.lineno - 1] + alias.col_offset)
            if alias.asname is None:
                # An unaliased dotted import loads the full name but binds only
                # its first component. Keep that binding without leaking the prefix.
                binding = " as backend"
                if alias.name != "backend":
                    binding += f", {self._prefix}.backend as backend"
                end = self._line_starts[alias.end_lineno - 1] + alias.end_col_offset
                self._insertions.append((end, binding.encode()))
        return node

    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.ImportFrom:
        if node.level == 0 and node.module and _is_backend(node.module):
            start = self._line_starts[node.lineno - 1] + node.col_offset
            match = _FROM_START.match(self._source, start)
            assert match is not None  # ast.parse already validated the from clause.
            self._prepend_prefix(match.end())
        return node

    def visit_Call(self, node: ast.Call) -> ast.Call:
        func = node.func
        name = ()
        if isinstance(func, ast.Name):
            name = (func.id,)
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            name = (func.value.id, func.attr)
        if name in self._dynamic_names:
            module = node.args[0] if node.args else next(
                (kw.value for kw in node.keywords if kw.arg == "name"), None
            )
            if isinstance(module, ast.Constant) and isinstance(module.value, str) and _is_backend(module.value):
                raise HotUpdateError(
                    code="HOT_UPDATE_DYNAMIC_IMPORT",
                    message=f"dynamic import of {module.value!r} on line {node.lineno}; use a static import",
                    stage="load",
                )
        return self.generic_visit(node)

    def rewritten_source(self) -> str:
        # AST columns are UTF-8 byte offsets. Splice at those offsets to keep
        # comments, string literals and line numbers intact.
        parts = []
        start = 0
        for offset, text in sorted(self._insertions):
            parts.extend((self._source[start:offset], text))
            start = offset
        parts.append(self._source[start:])
        return b"".join(parts).decode()


def rewrite_backend_imports(source: str, package_prefix: str) -> str:
    """Rewrite absolute backend imports and reject literal dynamic backend imports."""
    if not package_prefix.isidentifier() or iskeyword(package_prefix):
        raise ValueError(f"invalid generation package prefix: {package_prefix!r}")
    return _rewrite_source(source, package_prefix, "<unknown>")


def _rewrite_source(source: str, prefix: str, filename: str) -> str:
    tree = ast.parse(source, filename=filename)
    rewriter = _BackendImportRewriter(source.encode(), prefix, tree)
    rewriter.visit(tree)
    return rewriter.rewritten_source()


class _SnapshotLoader(Loader):
    def __init__(self, source: Path, prefix: str) -> None:
        self._source = source
        self._prefix = prefix

    def exec_module(self, module: ModuleType) -> None:
        with tokenize.open(self._source) as stream:
            source = stream.read()
        filename = str(self._source)
        rewritten = _rewrite_source(source, self._prefix, filename)
        exec(compile(rewritten, filename, "exec", dont_inherit=True), module.__dict__)


class _AliasLoader(Loader):
    def __init__(self, target: ModuleType) -> None:
        self._target = target

    def exec_module(self, module: ModuleType) -> None:
        # Replacing the temporary module preserves the host module's import
        # metadata and lets importlib bind the alias on the generation parent.
        sys.modules[module.__name__] = self._target


class GenerationFinder(MetaPathFinder):
    """Resolve only one generation's pure-Python backend tree and host aliases."""

    def __init__(self, snapshot_root: Path, prefix: str, aliases: Mapping[str, ModuleType]) -> None:
        self._backend_root = snapshot_root.resolve() / "backend"
        self.prefix = prefix
        self._aliases = dict(aliases)

    def find_spec(
        self, fullname: str, path: Sequence[str] | None = None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        if fullname == self.prefix:
            return ModuleSpec(fullname, None, is_package=True)
        prefix, _, name = fullname.partition(".")
        if prefix != self.prefix or not _is_backend(name):
            return None
        parts = name.split(".")
        if not all(part.isidentifier() for part in parts):
            return None

        alias = self._aliases.get(fullname, self._aliases.get(name))
        if alias is not None:
            return ModuleSpec(fullname, _AliasLoader(alias), is_package=hasattr(alias, "__path__"))

        directory = self._backend_root.joinpath(*parts[1:])
        package_file = directory / "__init__.py"
        module_file = directory.with_suffix(".py") if len(parts) > 1 else None
        if package_file.is_file():
            source, is_package = package_file, True
        elif module_file is not None and module_file.is_file():
            source, is_package = module_file, False
        elif directory.is_dir() and directory.resolve().is_relative_to(self._backend_root):
            return ModuleSpec(fullname, None, is_package=True)
        else:
            return None
        if not source.resolve().is_relative_to(self._backend_root):
            return None
        # Empty package search locations keep other finders from accidentally
        # importing snapshot bytecode or native extensions via PathFinder.
        spec = ModuleSpec(fullname, _SnapshotLoader(source, self.prefix), origin=str(source), is_package=is_package)
        spec.has_location = True
        return spec


class GenerationLoader:
    """Manage one namespace; the caller is responsible for snapshot verification."""

    def __init__(
        self, snapshot_root: Path, generation_id: str, aliases: Mapping[str, ModuleType] | None = None
    ) -> None:
        self._prefix = f"_zane_gen_{generation_id}"
        if not self._prefix.isidentifier():
            raise ValueError(f"invalid generation id: {generation_id!r}")
        self._finder = GenerationFinder(snapshot_root, self._prefix, aliases or {})
        self._registered = False

    def _owns_name(self, name: str) -> bool:
        return name == self._prefix or name.startswith(f"{self._prefix}.")

    def load_build_module(self) -> ModuleType:
        if not self._registered:
            if any(self._owns_name(name) for name in sys.modules):
                raise HotUpdateError(
                    code="HOT_UPDATE_GENERATION_COLLISION",
                    message=f"generation namespace already in use: {self._prefix}",
                    stage="load",
                )
            sys.meta_path.insert(0, self._finder)
            self._registered = True
        try:
            return importlib.import_module(f"{self._prefix}.backend.runtime.build")
        except BaseException:
            self.unload()
            raise

    def unload(self) -> None:
        if not self._registered:
            return
        sys.meta_path.remove(self._finder)
        for name in tuple(sys.modules):
            if self._owns_name(name):
                sys.modules.pop(name, None)
        self._registered = False
