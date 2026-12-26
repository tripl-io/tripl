"""The imports between the modules of a package, read with ``ast`` from the source."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple


class Import(NamedTuple):
    source: str
    target: str
    deferred: bool


def _is_type_checking(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    name = test.attr if isinstance(test, ast.Attribute) else getattr(test, "id", None)
    return name == "TYPE_CHECKING"


def _walk(node: ast.AST, deferred: bool = False) -> Iterator[tuple[ast.stmt, bool]]:
    """Import statements that run, flagged when they sit inside a function."""
    if isinstance(node, ast.Import | ast.ImportFrom):
        yield node, deferred
        return
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        deferred = True
    children = node.orelse if _is_type_checking(node) else ast.iter_child_nodes(node)
    for child in children:
        yield from _walk(child, deferred)


def read_imports(package_dir: Path) -> tuple[set[str], set[Import]]:
    """Every module of the package outside ``tests``, and the imports between them."""
    files: dict[str, Path] = {}
    for path in package_dir.rglob("*.py"):
        parts = path.relative_to(package_dir).with_suffix("").parts
        if parts[0] == "tests":
            continue
        if parts[-1] == "__init__":
            parts = parts[:-1]
        files[".".join((package_dir.name, *parts))] = path

    imports: set[Import] = set()
    for module, path in files.items():
        package = module.split(".")
        if path.name != "__init__.py":
            package = package[:-1]
        for node, deferred in _walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            else:
                assert isinstance(node, ast.ImportFrom)
                base = node.module or ""
                if node.level:
                    parent = package[: len(package) - node.level + 1]
                    base = ".".join([*parent, *([base] if base else [])])
                targets = [
                    f"{base}.{alias.name}" if f"{base}.{alias.name}" in files else base
                    for alias in node.names
                ]
            imports.update(
                Import(module, target, deferred)
                for target in targets
                if target in files and target != module
            )
    return set(files), imports
