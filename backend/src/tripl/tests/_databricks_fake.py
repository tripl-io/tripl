"""A Databricks adapter over a fake connection."""

from __future__ import annotations

import threading

from tripl.core.adapters.databricks import DatabricksAdapter
from tripl.core.adapters.databricks_types import declared_struct_paths
from tripl.core.warehouse_types import ComplexKind, classify_complex

_TYPES = {"time": "timestamp", "event_name": "string", "amount": "double"}


class FakeCursor:
    def __init__(self, conn: FakeConnection) -> None:
        self._conn = conn
        self.description: list[tuple[object, ...]] = []
        self.cancelled = False
        self.closed = False

    def execute(self, sql: str, parameters: dict[str, str] | None = None) -> None:
        self._conn.statements.append((sql, dict(parameters or {})))
        if self._conn.block is not None:
            # Stands in for a long statement: returns only once cancelled.
            self._conn.block.wait(5)
            if self.cancelled:
                raise RuntimeError("Operation canceled by the client")
        if self._conn.fail_on is not None and self._conn.fail_on in sql:
            raise RuntimeError("boom")
        answer = self._conn.answers.pop(0) if self._conn.answers else ([], [])
        self.description = [(name,) for name in answer[0]]
        self._rows = answer[1]

    def fetchall(self) -> list[tuple[object, ...]]:
        return list(self._rows)

    def cancel(self) -> None:
        self.cancelled = True
        if self._conn.block is not None:
            self._conn.block.set()

    def close(self) -> None:
        self.closed = True


class FakeConnection:
    def __init__(self) -> None:
        self.statements: list[tuple[str, dict[str, str]]] = []
        self.answers: list[tuple[list[str], list[tuple[object, ...]]]] = []
        self.block: threading.Event | None = None
        self.fail_on: str | None = None
        self.cursors: list[FakeCursor] = []

    def cursor(self) -> FakeCursor:
        cursor = FakeCursor(self)
        self.cursors.append(cursor)
        return cursor

    def close(self) -> None:
        return None

    @property
    def sql(self) -> list[str]:
        return [sql for sql, _params in self.statements]


def make_adapter(types: dict[str, str] | None = None) -> tuple[DatabricksAdapter, FakeConnection]:
    conn = FakeConnection()
    adapter = object.__new__(DatabricksAdapter)
    adapter._conn = conn
    column_types = dict(types or _TYPES)
    adapter._column_types = column_types
    adapter._allowed_columns = set(column_types)
    adapter._struct_paths = {
        name: declared_struct_paths(type_name)
        for name, type_name in column_types.items()
        if classify_complex(type_name) is ComplexKind.struct
    }
    adapter._catalog = "main"
    adapter._schema = "analytics"
    return adapter, conn
