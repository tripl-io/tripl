"""A private constant in an adapter module has a reader, so editing it has an effect."""

import ast
from pathlib import Path

import pytest

import tripl.core.adapters as adapters

_MODULES = sorted(Path(adapters.__path__[0]).glob("*.py"))


def _names_read(tree: ast.Module) -> set[str]:
    read: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            read.add(node.id)
        elif isinstance(node, ast.Attribute):
            read.add(node.attr)
    return read


def _private_constants(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        names |= {t.id for t in targets if isinstance(t, ast.Name)}
    return {n for n in names if n.startswith("_") and not n.startswith("__")}


@pytest.mark.parametrize("path", _MODULES, ids=lambda path: path.stem)
def test_every_private_constant_is_read_in_its_module_or_imported(path: Path) -> None:
    trees = {module: ast.parse(module.read_text(encoding="utf-8")) for module in _MODULES}
    imported = {
        alias.name
        for tree in trees.values()
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == f"tripl.core.adapters.{path.stem}"
        for alias in node.names
    }

    unread = _private_constants(trees[path]) - _names_read(trees[path]) - imported

    assert not unread, f"{path.name} defines constants nothing reads: {sorted(unread)}"
