"""Collect the statements the shared test engine executes."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator

from sqlalchemy import event

from tripl.tests.conftest import engine


@contextlib.contextmanager
def captured_sql() -> Iterator[list[str]]:
    """Collect every statement the test engine executes inside the block."""
    statements: list[str] = []

    def _record(
        _conn: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _record)
    try:
        yield statements
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _record)
