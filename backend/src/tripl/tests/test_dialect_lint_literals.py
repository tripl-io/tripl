"""The dialect lint judges SQL code, never the values inside quoted spans."""

from __future__ import annotations

import pytest

from tripl.core.adapters.measure_validator import SqlDialect, lint_dialect_sql

_TEXTS = [
    "Run `make`",
    "a`b",
    "call date_bin(x)",
    "countIf(x)",
    "toStartOfInterval(ts)",
    "TIMESTAMP_TRUNC(ts, DAY)",
    "TIMESTAMP_BUCKET(ts)",
    "parseDateTime64BestEffort(s)",
    "date_trunc(day, ts)",
]


@pytest.mark.parametrize("dialect", list(SqlDialect))
@pytest.mark.parametrize("text", _TEXTS)
def test_a_value_inside_a_literal_is_never_flagged(dialect: SqlDialect, text: str) -> None:
    assert lint_dialect_sql(f"event_name = '{text}'", dialect) is None


@pytest.mark.parametrize(
    ("dialect", "sql"),
    [
        (SqlDialect.postgres, "`event_name` = 'x'"),
        (SqlDialect.snowflake, "`event_name` = 'x'"),
        (SqlDialect.redshift, "date_bin('1 day', ts, ts) > ts"),
        (SqlDialect.bigquery, "date_trunc('day', ts) > ts"),
    ],
)
def test_code_next_to_a_literal_is_still_flagged(dialect: SqlDialect, sql: str) -> None:
    assert lint_dialect_sql(sql, dialect) is not None
