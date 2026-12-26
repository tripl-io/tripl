"""Which foreign functions the dialect lint refuses on each engine, and what it says."""

import pytest

from tripl.core.adapters.measure_validator import SqlDialect, lint_dialect_sql

_CALLS = {
    "toStartOfInterval": "toStartOfInterval(ts, INTERVAL 1 DAY)",
    "countIf": "countIf(x)",
    "parseDateTime64BestEffort": "parseDateTime64BestEffort(x)",
    "date_bin": "date_bin(a, ts, b)",
    "TIMESTAMP_TRUNC": "TIMESTAMP_TRUNC(ts, DAY)",
    "TIMESTAMP_BUCKET": "TIMESTAMP_BUCKET(ts, a)",
    "TIME_SLICE": "TIME_SLICE(ts, 1, 'DAY')",
    "date_trunc('part')": "date_trunc('day', ts)",
    "FILTER": "count(*) FILTER (WHERE x)",
    "`name`": "`my column`",
}

#: Each entry was checked on a live engine. A call absent here either resolves
#: there or was never checked, so adding one needs that check first.
_LACKS = {
    SqlDialect.clickhouse: {"date_bin", "TIMESTAMP_TRUNC", "TIMESTAMP_BUCKET"},
    SqlDialect.bigquery: {
        "toStartOfInterval",
        "parseDateTime64BestEffort",
        "date_bin",
        "date_trunc('part')",
    },
    SqlDialect.databricks: {
        "toStartOfInterval",
        "countIf",
        "parseDateTime64BestEffort",
        "date_bin",
        "TIMESTAMP_TRUNC",
        "TIMESTAMP_BUCKET",
    },
    SqlDialect.snowflake: {
        "toStartOfInterval",
        "countIf",
        "parseDateTime64BestEffort",
        "date_bin",
        "TIMESTAMP_TRUNC",
        "TIMESTAMP_BUCKET",
        "`name`",
    },
    SqlDialect.postgres: {
        "toStartOfInterval",
        "countIf",
        "parseDateTime64BestEffort",
        "TIMESTAMP_TRUNC",
        "TIMESTAMP_BUCKET",
        "`name`",
    },
    SqlDialect.greenplum: {
        "toStartOfInterval",
        "countIf",
        "parseDateTime64BestEffort",
        "date_bin",
        "TIMESTAMP_TRUNC",
        "`name`",
    },
    SqlDialect.redshift: {
        "toStartOfInterval",
        "countIf",
        "parseDateTime64BestEffort",
        "date_bin",
        "TIMESTAMP_TRUNC",
        "FILTER",
        "`name`",
    },
    SqlDialect.trino: _CALLS.keys() - {"date_trunc('part')", "FILTER"},
    SqlDialect.athena: _CALLS.keys() - {"date_trunc('part')", "FILTER"},
}

_ENGINE_NAMES = {
    SqlDialect.clickhouse: "ClickHouse",
    SqlDialect.bigquery: "BigQuery",
    SqlDialect.databricks: "Databricks",
    SqlDialect.snowflake: "Snowflake",
    SqlDialect.postgres: "PostgreSQL",
    SqlDialect.greenplum: "Greenplum",
    SqlDialect.redshift: "Redshift",
    SqlDialect.trino: "Trino",
    SqlDialect.athena: "Athena",
}


@pytest.mark.parametrize("dialect", list(SqlDialect))
def test_each_engine_refuses_exactly_what_it_lacks(dialect: SqlDialect) -> None:
    messages = {name: lint_dialect_sql(f"SELECT {sql}", dialect) for name, sql in _CALLS.items()}
    refused = {name: message for name, message in messages.items() if message is not None}
    assert refused.keys() == _LACKS[dialect]
    others = set(_ENGINE_NAMES.values()) - {_ENGINE_NAMES[dialect]}
    for name, message in refused.items():
        assert _ENGINE_NAMES[dialect] in message, name
        assert "{" not in message, name
        # The hint is this engine's own; only the function's owner may be another one.
        hint = message.partition(". ")[2]
        assert not [other for other in others if other in hint], name


@pytest.mark.parametrize(
    ("dialect", "call", "message"),
    [
        (
            SqlDialect.clickhouse,
            "TIMESTAMP_TRUNC",
            "TIMESTAMP_TRUNC is a BigQuery function and does not exist on ClickHouse. "
            "Use toStartOfInterval(<time column>, INTERVAL 1 DAY, 'UTC') for a ClickHouse source.",
        ),
        (
            SqlDialect.bigquery,
            "date_trunc('part')",
            "BigQuery (GoogleSQL) has no date_trunc('<part>', <timestamp>): its DATE_TRUNC "
            "takes (date_expr, date_part), not a leading string. "
            "Use TIMESTAMP_TRUNC(<time column>, DAY, 'UTC') for a BigQuery source.",
        ),
        (
            SqlDialect.databricks,
            "parseDateTime64BestEffort",
            "parseDateTime64BestEffort is a ClickHouse function and does not exist on "
            "Databricks. Use a typed literal such as TIMESTAMP '2026-01-01 00:00:00+00:00'.",
        ),
        (
            SqlDialect.snowflake,
            "parseDateTime64BestEffort",
            "parseDateTime64BestEffort is a ClickHouse function and does not exist on "
            "Snowflake. Use a typed value such as '2026-01-01 00:00:00 +00:00'::TIMESTAMP_TZ.",
        ),
        (
            SqlDialect.postgres,
            "countIf",
            "countIf is a ClickHouse function and does not exist on PostgreSQL. "
            "Use count(*) FILTER (WHERE <condition>).",
        ),
        (
            SqlDialect.greenplum,
            "date_bin",
            "date_bin was added in PostgreSQL 14 and does not exist on Greenplum. "
            "Use date_trunc('day', <time column>) for a Greenplum source.",
        ),
        (
            SqlDialect.redshift,
            "FILTER",
            "Redshift has no aggregate FILTER (WHERE ...) clause. Fold the condition "
            "into the aggregate instead: count(CASE WHEN <condition> THEN 1 END).",
        ),
        (
            SqlDialect.athena,
            "`name`",
            'Athena does not accept back-quoted identifiers. Use double quotes: "my column".',
        ),
    ],
)
def test_the_message_of_each_kind_of_rule(dialect: SqlDialect, call: str, message: str) -> None:
    assert lint_dialect_sql(f"SELECT {_CALLS[call]}", dialect) == message
