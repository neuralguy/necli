"""Build reusable Python project indexes for repository diagnostics

Objects:
    _INDEX_CACHE - Reuses parsed project indexes while the Python source tree is unchanged

Classes:
    SourceFile - Holds parsed Python source with token and parent-node indexes
        load - Reads and parses one Python source file
        module_name - Returns the dotted module name derived from the source root
        package_name - Returns the dotted package containing the module
        _index_parents - Records parent nodes for every parsed AST child
        line_text - Returns one source line without its newline terminator
        preceding_comment - Returns the nearest adjacent comment token
        comments - Returns all comment tokens in the source file
    FunctionDefInfo - Describes a project function or method definition
    ProjectIndex - Stores parsed files, symbols, imports, calls, and references
        build - Parses project Python files and constructs semantic indexes
        _build - Populates symbol, import, call, and reference indexes
        _index_definitions - Indexes module functions and class methods
        _index_imports - Indexes module dependencies and imported symbol bindings
        symbol_reference_count - Returns known local and imported references to a symbol
        symbol_consumer_modules - Returns modules that load a symbol
        resolve_import_from - Resolves a relative or absolute import to a dotted module name
        import_would_cycle - Reports whether an import edge would close a known project cycle
        _best_known_module - Resolves an import target to the most specific parsed module
        resolve_local_callable - Resolves a call to a known project function or same-class method

Functions:
    _python_paths - Returns Python files eligible for project diagnostics
    _project_signature - Builds the filesystem signature used to invalidate cached indexes
    get_project_index - Returns a current cached semantic index for a Python source root
    call_name - Returns a dotted best-effort name for a call target expression
"""

from __future__ import annotations

import ast
import io
import tokenize
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from config.constants import is_ignored_dir


@dataclass(slots=True)
class SourceFile:
    """Hold parsed Python source with text, token, and parent-node indexes"""

    path: Path
    root: Path
    text: str
    tree: ast.Module
    tokens: list[tokenize.TokenInfo]
    lines: list[str]
    parents: dict[ast.AST, ast.AST] = field(default_factory=dict)

    @classmethod
    def load(cls, *, path: Path, root: Path) -> SourceFile:
        """Read and parse one Python source file"""
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(source=text, filename=str(path), type_comments=True)
        tokens = list(tokenize.generate_tokens(readline=io.StringIO(text).readline))
        source = cls(
            path=path,
            root=root,
            text=text,
            tree=tree,
            tokens=tokens,
            lines=text.splitlines(keepends=True),
        )
        source._index_parents()
        return source

    @property
    def module_name(self) -> str:
        """Return the dotted module name derived from the source root"""
        relative = self.path.relative_to(self.root).with_suffix("")
        parts = list(relative.parts)

        if parts and parts[-1] == "__init__":
            parts.pop()

        return ".".join(parts)

    @property
    def package_name(self) -> str:
        """Return the dotted package containing the module"""
        module = self.module_name

        if "." not in module:
            return ""

        return module.rsplit(".", 1)[0]

    def _index_parents(self) -> None:
        """Record parent nodes for every parsed AST child"""

        for parent in ast.walk(self.tree):
            for child in ast.iter_child_nodes(parent):
                self.parents[child] = parent

        return None

    def line_text(self, line: int) -> str:
        """Return one source line without its newline terminator"""
        return self.lines[line - 1].rstrip("\r\n")

    def preceding_comment(self, line: int) -> tokenize.TokenInfo | None:
        """Return the nearest adjacent comment token"""
        candidates = [
            token
            for token in self.tokens
            if token.type == tokenize.COMMENT and token.start[0] in {line, line - 1}
        ]

        if not candidates:
            return None

        return max(candidates, key=lambda token: token.start)

    def comments(self) -> list[tokenize.TokenInfo]:
        """Return all comment tokens in the source file"""
        return [token for token in self.tokens if token.type == tokenize.COMMENT]


@dataclass(slots=True)
class FunctionDefInfo:
    """Describe a project function or method definition"""

    module: str
    name: str
    qualified_name: str
    node: ast.FunctionDef | ast.AsyncFunctionDef
    class_name: str | None
    path: Path


@dataclass(slots=True)
class ProjectIndex:
    """Store parsed files, symbols, imports, calls, and references"""

    root: Path
    files: dict[Path, SourceFile]
    by_module: dict[str, SourceFile]
    functions: dict[str, FunctionDefInfo] = field(default_factory=dict)
    module_functions: dict[tuple[str, str], FunctionDefInfo] = field(default_factory=dict)
    methods: dict[tuple[str, str, str], FunctionDefInfo] = field(default_factory=dict)
    imports: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    from_imports: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)
    name_loads: dict[tuple[str, str], int] = field(default_factory=Counter)
    wildcard_imports: set[str] = field(default_factory=set)
    parse_errors: dict[Path, str] = field(default_factory=dict)

    @classmethod
    def build(cls, *, root: Path, project_root: Path, paths: tuple[Path, ...]) -> ProjectIndex:
        """Parse project Python files and construct semantic indexes"""
        root = root.resolve()
        project_root = project_root.resolve()
        files: dict[Path, SourceFile] = {}
        parse_errors: dict[Path, str] = {}

        for path in paths:
            if path.is_relative_to(root):
                source_root = root
            else:
                source_root = project_root

            try:
                files[path] = SourceFile.load(path=path, root=source_root)
            except (OSError, SyntaxError, UnicodeDecodeError) as error:
                parse_errors[path] = f"{type(error).__name__}: {error}"
                continue

        index = cls(
            root=root,
            files=files,
            by_module={source.module_name: source for source in files.values()},
            parse_errors=parse_errors,
        )
        index._build()
        return index

    def _build(self) -> None:
        """Populate symbol, import, call, and reference indexes"""

        for source in self.files.values():
            self._index_definitions(source=source)
            self._index_imports(source=source)

            for node in ast.walk(source.tree):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    self.name_loads[(source.module_name, node.id)] += 1

        return None

    def _index_definitions(self, *, source: SourceFile) -> None:
        """Index module functions and class methods"""
        module = source.module_name

        for node in source.tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                info = FunctionDefInfo(
                    module=module,
                    name=node.name,
                    qualified_name=f"{module}.{node.name}",
                    node=node,
                    class_name=None,
                    path=source.path,
                )
                self.functions[info.qualified_name] = info
                self.module_functions[(module, node.name)] = info

            if isinstance(node, ast.ClassDef):
                for child in node.body:
                    if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        continue

                    info = FunctionDefInfo(
                        module=module,
                        name=child.name,
                        qualified_name=f"{module}.{node.name}.{child.name}",
                        node=child,
                        class_name=node.name,
                        path=source.path,
                    )
                    self.functions[info.qualified_name] = info
                    self.methods[(module, node.name, child.name)] = info

        return None

    def _index_imports(self, *, source: SourceFile) -> None:
        """Index module dependencies and imported symbol bindings"""
        module = source.module_name

        for node in source.tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.imports[module].add(alias.name)

            if isinstance(node, ast.ImportFrom):
                imported_module = self.resolve_import_from(source=source, node=node)

                if imported_module:
                    self.imports[module].add(imported_module)

                for alias in node.names:
                    if alias.name == "*":
                        if imported_module:
                            self.wildcard_imports.add(imported_module)

                        continue

                    local_name = alias.asname or alias.name
                    self.from_imports[(module, local_name)] = (imported_module, alias.name)

        return None

    def symbol_reference_count(
        self, *, module: str, name: str, consumer_root: Path | None = None
    ) -> int:
        """Return known local and imported references to a symbol"""
        local = self.name_loads.get((module, name), 0)

        if consumer_root is not None:
            source = self.by_module.get(module)

            if source is None or not source.path.is_relative_to(consumer_root):
                local = 0

        external = 0

        for (consumer, local_name), (origin_module, origin_name) in self.from_imports.items():
            if origin_module != module or origin_name != name:
                continue

            if consumer_root is not None:
                consumer_source = self.by_module.get(consumer)

                if consumer_source is None or not consumer_source.path.is_relative_to(
                    consumer_root
                ):
                    continue

            external += self.name_loads.get((consumer, local_name), 0)

        return local + external

    def symbol_consumer_modules(
        self, *, module: str, name: str, consumer_root: Path | None = None
    ) -> set[str]:
        """Return modules that load a symbol"""
        consumers: set[str] = set()

        if self.name_loads.get((module, name), 0):
            source = self.by_module.get(module)

            if consumer_root is None or (
                source is not None and source.path.is_relative_to(consumer_root)
            ):
                consumers.add(module)

        for (consumer, local_name), (origin_module, origin_name) in self.from_imports.items():
            if origin_module != module or origin_name != name:
                continue

            if consumer_root is not None:
                consumer_source = self.by_module.get(consumer)

                if consumer_source is None or not consumer_source.path.is_relative_to(
                    consumer_root
                ):
                    continue

            if self.name_loads.get((consumer, local_name), 0):
                consumers.add(consumer)

        return consumers

    def resolve_import_from(self, *, source: SourceFile, node: ast.ImportFrom) -> str:
        """Resolve a relative or absolute import to a dotted module name"""

        if node.level == 0:
            return node.module or ""

        if source.package_name:
            package_parts = source.package_name.split(".")
        else:
            package_parts = []

        ascent = node.level - 1

        if ascent > len(package_parts):
            return node.module or ""

        if ascent:
            package_parts = package_parts[:-ascent]

        if node.module:
            package_parts.extend(node.module.split("."))

        return ".".join(part for part in package_parts if part)

    def import_would_cycle(self, *, importer: str, imported: str) -> bool:
        """Report whether an import edge would close a known project cycle"""
        target = self._best_known_module(name=imported)

        if not target:
            return False

        stack = [target]
        seen: set[str] = set()

        while stack:
            current = stack.pop()

            if current == importer:
                return True

            if current in seen:
                continue

            seen.add(current)

            for dependency in self.imports.get(current, set()):
                known = self._best_known_module(name=dependency)

                if known:
                    stack.append(known)

        return False

    def _best_known_module(self, *, name: str) -> str | None:
        """Resolve an import target to the most specific parsed module"""
        candidate = name

        while candidate:
            if candidate in self.by_module:
                return candidate

            if "." not in candidate:
                break

            candidate = candidate.rsplit(".", 1)[0]

        return None

    def resolve_local_callable(
        self,
        *,
        source: SourceFile,
        call: ast.Call,
        class_name: str | None,
    ) -> FunctionDefInfo | None:
        """Resolve a call to a known project function or same-class method"""

        if isinstance(call.func, ast.Name):
            direct = self.module_functions.get((source.module_name, call.func.id))

            if direct:
                return direct

            imported = self.from_imports.get((source.module_name, call.func.id))

            if imported:
                origin_module, origin_name = imported
                return self.module_functions.get((origin_module, origin_name))

        if (
            class_name
            and isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name)
            and call.func.value.id in {"self", "cls"}
        ):
            return self.methods.get((source.module_name, class_name, call.func.attr))

        return None


_INDEX_CACHE: dict[tuple[Path, Path], tuple[tuple[tuple[str, int, int], ...], ProjectIndex]] = {}


def _python_paths(*, root: Path) -> tuple[Path, ...]:
    """Return Python files eligible for project diagnostics"""
    paths: list[Path] = []

    for path in root.rglob("*.py"):
        relative = path.relative_to(root)

        if any(is_ignored_dir(name=part) for part in relative.parts[:-1]):
            continue

        paths.append(path.resolve())

    return tuple(sorted(paths))


def _project_signature(*, paths: tuple[Path, ...], root: Path) -> tuple[tuple[str, int, int], ...]:
    """Build the filesystem signature used to invalidate cached indexes"""
    signature: list[tuple[str, int, int]] = []

    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            signature.append((path.relative_to(root).as_posix(), -1, -1))
            continue

        signature.append((path.relative_to(root).as_posix(), stat.st_mtime_ns, stat.st_size))

    return tuple(signature)


def get_project_index(*, root: Path, project_root: Path) -> ProjectIndex:
    """Return a current cached semantic index for a Python source root"""
    root = root.resolve()
    project_root = project_root.resolve()
    paths = _python_paths(root=project_root)
    signature = _project_signature(paths=paths, root=project_root)
    cache_key = (root, project_root)
    cached = _INDEX_CACHE.get(cache_key)

    if cached is not None and cached[0] == signature:
        return cached[1]

    index = ProjectIndex.build(root=root, project_root=project_root, paths=paths)
    _INDEX_CACHE[cache_key] = (signature, index)
    return index


def call_name(*, node: ast.AST) -> str | None:
    """Return a dotted best-effort name for a call target expression"""

    if isinstance(node, ast.Name):
        return node.id

    if isinstance(node, ast.Attribute):
        parent = call_name(node=node.value)

        if parent:
            return f"{parent}.{node.attr}"

        return node.attr

    return None
