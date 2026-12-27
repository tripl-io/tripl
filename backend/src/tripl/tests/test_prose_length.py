"""Comments and docstrings state a constraint, not a history, so they stay short."""

from __future__ import annotations

import ast
import io
import tokenize
from collections.abc import Iterator
from pathlib import Path

import tripl

PACKAGE_ROOT = Path(tripl.__file__).parent
MAX_LINES = 16
# The contract between the warehouse engines, which the adapters and the docs point to.
LONG_CONTRACTS = {"core/adapters/base.py:BaseAdapter"}


def _docstrings(source: str) -> Iterator[tuple[str, int]]:
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            and ast.get_docstring(node) is not None
        ):
            text = node.body[0]
            assert text.end_lineno is not None
            yield getattr(node, "name", "module"), text.end_lineno - text.lineno + 1


def _comment_blocks(source: str) -> Iterator[tuple[str, int]]:
    lines = [
        token.start[0]
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT and token.line.lstrip().startswith("#")
    ]
    start = previous = 0
    for line in [*lines, -1]:
        if line == previous + 1:
            previous = line
            continue
        if start:
            yield f"line {start}", previous - start + 1
        start = previous = line


def _too_long(source: str, path: str) -> list[str]:
    blocks = [*_docstrings(source), *_comment_blocks(source)]
    return [
        f"{path}:{name} has {length} lines"
        for name, length in blocks
        if length > MAX_LINES and f"{path}:{name}" not in LONG_CONTRACTS
    ]


def test_no_long_comments_or_docstrings() -> None:
    found = []
    for file in sorted(PACKAGE_ROOT.rglob("*.py")):
        path = file.relative_to(PACKAGE_ROOT).as_posix()
        if not path.startswith("tests/"):
            found += _too_long(file.read_text(encoding="utf-8"), path)
    assert not found, (
        "Keep the rule and what breaks without it; move history to the commit message:\n"
        + "\n".join(found)
    )


def test_long_blocks_are_found() -> None:
    body = "\n".join(["    line"] * MAX_LINES)
    docstring = f'def f():\n    """First\n{body}\n    """\n'
    assert _too_long(docstring, "a.py") == [f"a.py:f has {MAX_LINES + 2} lines"]
    comment = "x = 1\n" + "# line\n" * (MAX_LINES + 1)
    assert _too_long(comment, "a.py") == [f"a.py:line 2 has {MAX_LINES + 1} lines"]
    assert not _too_long("# line\n" * MAX_LINES + "x = 1\n# line\n", "a.py")
