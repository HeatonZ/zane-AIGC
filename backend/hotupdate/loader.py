"""Load a backend snapshot into a generation-specific import namespace."""
from __future__ import annotations

import ast
import importlib
import re
import sys
import tokenize
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib.abc import Loader, MetaPathFinder
from importlib.machinery import ModuleSpec
from keyword import iskeyword
from pathlib import Path
from types import ModuleType

from backend.hotupdate.snapshot import HotUpdateError

_LINE_END = re.compile(rb"\r\n?|\n")
_FROM_START = re.compile(rb"from(?:[ \t\f]|\\(?:\r\n?|\n))+")
_DYNAMIC_IMPORTS = {"importlib": "import_module", "builtins": "__import__"}
_IMPLICIT_IMPORT_CALLS = {("__import__", None), *_DYNAMIC_IMPORTS.items()}


def _is_backend(name: str) -> bool:
    return name == "backend" or name.startswith("backend.")


@dataclass(frozen=True)
class _ClassBinding:
    import_members: frozenset[str | None] = frozenset()
    may_be_unbound: bool = True


_UNBOUND_CLASS_NAME = _ClassBinding()


class _ImportScope:
    def __init__(self, kind: str, parent: _ImportScope | None = None) -> None:
        self.kind = kind
        # Class locals are visible to the class body, not to scopes it defines.
        self.parent = parent.parent if parent is not None and parent.kind == "class" else parent
        self.module = parent.module if parent is not None else self
        self.bound: set[str] = set()
        self.globals: set[str] = set()
        self.nonlocals: set[str] = set()
        self.imports: set[tuple[str, str | None]] = set()
        self.class_bindings: dict[str, _ClassBinding] = {}
        self.optional_depth = 0

    def binding_for(self, name: str) -> _ImportScope:
        scope = self
        while scope.parent is not None:
            if name in scope.globals:
                return scope.module
            if name in scope.bound and name not in scope.nonlocals:
                return scope
            scope = scope.parent
        return scope


class _DynamicImportCheck(ast.NodeVisitor):
    """Check direct import calls and lexical import aliases, not runtime data flow."""

    def __init__(self) -> None:
        self._scope = _ImportScope("module")
        self._calls: list[tuple[_ImportScope, ast.Call, str, str | None, _ClassBinding]] = []
        self._imports: list[tuple[_ImportScope, str, str | None]] = []

    def _bind(self, name: str, import_members: tuple[str | None, ...] = (), *, delete: bool = False) -> None:
        scope = self._scope
        scope.bound.add(name)
        self._imports.extend((scope, name, member) for member in import_members)
        if scope.kind == "class":
            # Live bindings are separate from the set of names assigned anywhere
            # in the class, which affects the fallback lookup but not its timing.
            current = _ClassBinding(frozenset(import_members), delete)
            if scope.optional_depth:
                previous = scope.class_bindings.get(name, _UNBOUND_CLASS_NAME)
                current = _ClassBinding(
                    current.import_members | previous.import_members,
                    current.may_be_unbound or previous.may_be_unbound,
                )
            scope.class_bindings[name] = current

    def generic_visit(self, node: ast.AST) -> None:
        scope = self._scope
        optional = scope.kind == "class" and isinstance(node, (
            ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.TryStar, ast.Match,
            ast.With, ast.AsyncWith, ast.BoolOp, ast.IfExp,
        ))
        # A conditional write must not mask an import on paths that skip it.
        if optional:
            scope.optional_depth += 1
        try:
            super().generic_visit(node)
        finally:
            if optional:
                scope.optional_depth -= 1

    def _visit_body(self, kind: str, body: Sequence[ast.AST], bound: Sequence[str] = ()) -> None:
        enclosing = self._scope
        self._scope = _ImportScope(kind, enclosing)
        self._scope.bound.update(bound)
        for child in body:
            self.visit(child)
        self._scope = enclosing

    @staticmethod
    def _parameters(args: ast.arguments) -> list[str]:
        return [arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg)
                if arg is not None]

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        # Decorators, defaults and annotations are not evaluated in the body scope.
        for child in (*node.decorator_list, node.args, *node.type_params):
            self.visit(child)
        if node.returns is not None:
            self.visit(node.returns)
        self._visit_body("function", node.body, self._parameters(node.args))
        self._bind(node.name)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.visit(node.args)
        self._visit_body("function", [node.body], self._parameters(node.args))

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for child in (*node.decorator_list, *node.type_params, *node.bases, *node.keywords):
            self.visit(child)
        self._visit_body("class", node.body)
        self._bind(node.name)

    def _visit_comprehension(self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp) -> None:
        first, *rest = node.generators
        self.visit(first.iter)  # The outermost iterable is evaluated outside the comprehension scope.
        result = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
        self._visit_body("comprehension", [first.target, *first.ifs, *rest, *result])

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _visit_comprehension

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        for target in node.targets:
            self.visit(target)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)
            self.visit(node.target)
        elif isinstance(node.target, ast.Name):
            # An annotation without a value declares the name without binding it.
            self._scope.bound.add(node.target.id)
        else:
            self.visit(node.target)
        self.visit(node.annotation)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.target, ast.Name):
            self.visit(node.value)
            self.visit(node.target)
        else:
            self.generic_visit(node)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        if self._scope.kind == "class":
            self._bind(node.target.id)
            return
        scope = self._scope
        while scope.kind == "comprehension" and scope.parent is not None:
            scope = scope.parent
        scope.bound.add(node.target.id)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self._bind(node.id, delete=isinstance(node.ctx, ast.Del))

    def visit_Global(self, node: ast.Global) -> None:
        self._scope.globals.update(node.names)

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self._scope.nonlocals.update(node.names)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.type is not None:
            self.visit(node.type)
        if node.name is not None:
            self._bind(node.name)
        for child in node.body:
            self.visit(child)
        if node.name is not None:
            self._bind(node.name, delete=True)

    def visit_MatchAs(self, node: ast.MatchAs | ast.MatchStar) -> None:
        self.generic_visit(node)
        if node.name is not None:
            self._bind(node.name)

    visit_MatchStar = visit_MatchAs

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        self.generic_visit(node)
        if node.rest is not None:
            self._bind(node.rest)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            module = alias.name if alias.asname else alias.name.split(".", 1)[0]
            members = (_DYNAMIC_IMPORTS[module],) if module in _DYNAMIC_IMPORTS else ()
            self._bind(alias.asname or module, members)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            dynamic = node.level == 0 and alias.name == _DYNAMIC_IMPORTS.get(node.module)
            self._bind(alias.asname or alias.name, (None,) if dynamic else ())

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Name):
            self._record_call(node, func.id, None)
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            self._record_call(node, func.value.id, func.attr)
        self.generic_visit(node)

    def _record_call(self, node: ast.Call, name: str, member: str | None) -> None:
        before = self._scope.class_bindings.get(name, _UNBOUND_CLASS_NAME)
        self._calls.append((self._scope, node, name, member, before))

    @staticmethod
    def _is_import_call(scope: _ImportScope, name: str, member: str | None, before: _ClassBinding) -> bool:
        binding = scope.binding_for(name)
        if binding.kind == "class":
            if member in before.import_members:
                return True
            if not before.may_be_unbound:
                return False
            # For a class-local name not yet bound at runtime, LOAD_NAME falls
            # back to globals and builtins, not to an enclosing function local.
            binding = scope.module
        callee = (name, member)
        return callee in binding.imports or (name not in binding.bound and callee in _IMPLICIT_IMPORT_CALLS)

    def check(self, tree: ast.Module) -> None:
        self.visit(tree)
        for scope, name, member in self._imports:
            binding = scope.binding_for(name)
            if binding.kind != "class":
                binding.bound.add(name)
                binding.imports.add((name, member))
        for scope, call, name, member, before in self._calls:
            if not self._is_import_call(scope, name, member, before):
                continue
            module = call.args[0] if call.args else next(
                (kw.value for kw in call.keywords if kw.arg == "name"), None
            )
            # Allow literal external/relative names. A computed name cannot be
            # proven safe statically, so reject it before executing the snapshot.
            if isinstance(module, ast.Constant) and isinstance(module.value, str):
                if not _is_backend(module.value):
                    continue
                detail = repr(module.value)
            else:
                detail = "a non-literal module name"
            raise HotUpdateError(
                code="HOT_UPDATE_DYNAMIC_IMPORT",
                message=f"dynamic import of {detail} on line {call.lineno}; use a static import",
                stage="load",
            )


class _BackendImportRewriter(ast.NodeTransformer):
    def __init__(self, source: bytes, prefix: str) -> None:
        self._source = source
        self._prefix = prefix
        self._line_starts = [0, *(match.end() for match in _LINE_END.finditer(source))]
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
    """Rewrite absolute backend imports and reject backend or computed dynamic names."""
    if not package_prefix.isidentifier() or iskeyword(package_prefix):
        raise ValueError(f"invalid generation package prefix: {package_prefix!r}")
    return _rewrite_source(source, package_prefix, "<unknown>")


def _rewrite_source(source: str, prefix: str, filename: str) -> str:
    tree = ast.parse(source, filename=filename)
    _DynamicImportCheck().check(tree)
    rewriter = _BackendImportRewriter(source.encode(), prefix)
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
            if hasattr(alias, "__path__"):
                raise HotUpdateError(
                    code="HOT_UPDATE_INVALID_ALIAS",
                    message=f"package alias is not supported: {fullname}; alias leaf modules only",
                    stage="load",
                )
            return ModuleSpec(fullname, _AliasLoader(alias))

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
            if any(self._owns_name(name) for name in sys.modules.copy()):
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
