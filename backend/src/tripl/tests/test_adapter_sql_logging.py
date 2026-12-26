"""Adapters keep user SQL out of INFO logs.

A base query or fact-table SQL can embed warehouse credentials in a table
function (ClickHouse ``s3(url, key, secret)``, ``remote(host, db.t, user, pass)``)
or PII column names. ``sql_common`` states the rule: query logs go to DEBUG
through ``truncate_sql``, so the full statement never lands at INFO, the
default log level.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest

from tripl.core.adapters import bigquery, clickhouse, dialect_sql_adapter
from tripl.core.adapters.clickhouse import ClickHouseAdapter

_SQL_NAMES = {"sql", "path_sql", "sample_sql", "base_query"}


def _names_in(node: ast.AST) -> set[str]:
    return {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}


@pytest.mark.parametrize(
    "module",
    [clickhouse, bigquery, dialect_sql_adapter],
    ids=["clickhouse", "bigquery", "dialect_sql_adapter"],
)
def test_no_info_or_warning_log_carries_a_statement(module: object) -> None:
    source = Path(module.__file__).read_text()  # type: ignore[attr-defined]
    offenders: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "logger"
            and node.func.attr in {"info", "warning", "error", "exception"}
        ):
            continue
        if any(_names_in(arg) & _SQL_NAMES for arg in node.args):
            offenders.append(node.lineno)
    assert offenders == [], f"statement logged above DEBUG at lines {offenders}"


class _Result:
    column_names = ["v"]
    result_rows: list[tuple[object, ...]] = []


class _Client:
    def query(self, sql: str) -> _Result:
        return _Result()


def test_clickhouse_preview_does_not_put_an_embedded_secret_in_info_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    adapter = object.__new__(ClickHouseAdapter)
    adapter._client = _Client()  # type: ignore[assignment]
    caplog.set_level(logging.INFO, logger="tripl.core.adapters")

    adapter.get_preview_rows(
        "SELECT * FROM s3('https://b/x.parquet', 'AKIAEXAMPLE', 'SECRETKEY')", 5
    )

    assert "SECRETKEY" not in caplog.text
