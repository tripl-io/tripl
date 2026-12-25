"""A Trino adapter over a fake connection."""

from __future__ import annotations

from tripl.core.adapters.trino import TrinoAdapter
from tripl.core.adapters.trino_sql import quote_literal

_TYPES = {
    "time": "timestamp(6) with time zone",
    "naive": "timestamp(3)",
    "d": "date",
    "event_name": "varchar",
    "amount": "double",
    "props": "json",
    "tags": "array(varchar)",
}


class DriverError(Exception):
    def __init__(self, msg: str, error_name: str) -> None:
        super().__init__(msg)
        self.error_name = error_name


class FakeCursor:
    def __init__(self, conn: FakeConnection) -> None:
        self._conn = conn
        self.description: list[tuple[object, ...]] = []
        self._rows: list[tuple[object, ...]] = []

    def execute(self, sql: str, params: object = None) -> None:
        assert params is None, "values are rendered as literals, never bound"
        self._conn.sql.append(sql)
        if self._conn.raise_error is not None:
            raise self._conn.raise_error
        if self._conn.refused is not None and quote_literal(self._conn.refused) in sql:
            raise DriverError("undefined group option", "INVALID_FUNCTION_ARGUMENT")
        names, rows = self._conn.answers.pop(0) if self._conn.answers else ([], [])
        self.description = [(name, type_name) for name, type_name in names]
        self._rows = rows

    def fetchall(self) -> list[tuple[object, ...]]:
        return list(self._rows)

    def close(self) -> None:
        return None


class FakeConnection:
    def __init__(self) -> None:
        self.sql: list[str] = []
        self.answers: list[tuple[list[tuple[str, str]], list[tuple[object, ...]]]] = []
        self.raise_error: Exception | None = None
        self.refused: str | None = None

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def close(self) -> None:
        return None


def make_adapter(types: dict[str, str] | None = None) -> tuple[TrinoAdapter, FakeConnection]:
    conn = FakeConnection()
    adapter = object.__new__(TrinoAdapter)
    adapter._conn = conn
    column_types = dict(_TYPES if types is None else types)
    adapter._column_types = column_types
    adapter._allowed_columns = set(column_types)
    adapter._catalog = "hive"
    adapter._schema = "events"
    return adapter, conn
