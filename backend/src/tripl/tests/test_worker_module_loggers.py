"""Every module logger in the worker package is used.

Ruff does not report an unused module global, so a logger whose last call moved
to another module would stay behind unnoticed.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import tripl.worker

_WORKER = Path(tripl.worker.__file__).parent


def _names(tree: ast.Module, context: type[ast.expr_context]) -> set[str]:
    return {
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, context)
    }


@pytest.mark.parametrize(
    "path", sorted(_WORKER.rglob("*.py")), ids=lambda path: str(path.relative_to(_WORKER))
)
def test_a_module_logger_is_used(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))

    assert "logger" not in _names(tree, ast.Store) - _names(tree, ast.Load)
