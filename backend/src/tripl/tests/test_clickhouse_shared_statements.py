"""ClickHouse runs the statements of ``DialectSqlAdapter`` in its own spelling.

What the shared statements must get from it: ``multiIf`` / ``if`` where the
others write CASE, ``LIMIT n BY`` for the ranking window, ``GROUP BY ALL``, the
``-If`` aggregates that read as a gap when nothing matched, and a UTC bucket.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from tripl.core.adapters.base import AggregateSpec, FieldContractExpectation
from tripl.core.adapters.clickhouse import ClickHouseAdapter
from tripl.models.domain_enums import MetricAggregation

_BASE = "SELECT * FROM events"
_FROM = datetime(2026, 4, 1, tzinfo=UTC)
_TO = datetime(2026, 4, 2, tzinfo=UTC)
_NAIVE_BUCKET = datetime(2026, 4, 1, 6)
_COUNT = AggregateSpec(key="k", aggregation=MetricAggregation.count, column=None, filter_sql=None)
_TYPES = {"ts": "DateTime", "country": "String", "amount": "Int64", "props": "JSON"}


class _Result:
    def __init__(self, rows: list[list[object]]) -> None:
        self.column_names = [f"c{i}" for i in range(len(rows[0]))] if rows else []
        self.result_rows = rows


class _Client:
    """Answers the ranking query with one kept value, everything else with ``rows``."""

    def __init__(self, rows: list[list[object]]) -> None:
        self.sql: list[str] = []
        self._rows = rows

    def query(self, sql: str) -> _Result:
        self.sql.append(sql)
        return _Result([["country", "it's"]] if " BY _breakdown_column" in sql else self._rows)


def _adapter(rows: list[list[object]] | None = None) -> tuple[ClickHouseAdapter, _Client]:
    adapter = ClickHouseAdapter.primed(_TYPES)
    client = _Client(rows or [])
    adapter._client = client  # type: ignore[assignment]
    return adapter, client


def _counts(adapter: ClickHouseAdapter) -> list[tuple[object, ...]]:
    return adapter.get_time_bucketed_counts(_BASE, "ts", "1h", ["country"], [], None, _FROM, _TO)[
        -1
    ]


def _aggregate(adapter: ClickHouseAdapter) -> list[tuple[object, ...]]:
    return adapter.get_time_bucketed_multi_aggregate(_BASE, "ts", "1h", [_COUNT], _FROM, _TO)[-1]


def _aggregate_breakdown(adapter: ClickHouseAdapter) -> list[tuple[object, ...]]:
    return adapter.get_time_bucketed_multi_aggregate_breakdown(
        _BASE, "ts", "1h", "country", [_COUNT], _FROM, _TO, values_limit=2
    )[-1]


def _breakdown_counts(adapter: ClickHouseAdapter) -> list[tuple[object, ...]]:
    return adapter.get_time_bucketed_breakdown_counts_multi(
        _BASE, "ts", "1h", ["country", "amount"], ["country", "amount"], [], None, _FROM, _TO, 2
    )[-1]


_BUCKETED = [_counts, _aggregate, _aggregate_breakdown, _breakdown_counts]


@pytest.mark.parametrize("read", _BUCKETED, ids=lambda read: read.__name__)
def test_every_bucketed_statement_returns_an_aware_utc_bucket(
    read: Callable[[ClickHouseAdapter], list[tuple[object, ...]]],
) -> None:
    adapter, _client = _adapter([[_NAIVE_BUCKET, "x", 0, 1]])
    assert read(adapter) == [(_NAIVE_BUCKET.replace(tzinfo=UTC), "x", 0, 1)]


@pytest.mark.parametrize("read", _BUCKETED, ids=lambda read: read.__name__)
def test_no_statement_is_spelled_with_case_or_a_ranking_window(
    read: Callable[[ClickHouseAdapter], list[tuple[object, ...]]],
) -> None:
    adapter, client = _adapter()
    read(adapter)
    assert not [sql for sql in client.sql if "CASE " in sql or "OVER (" in sql]


def test_a_breakdown_ranks_with_limit_by_and_folds_with_if() -> None:
    adapter, client = _adapter()
    _breakdown_counts(adapter)
    ranking, counts = client.sql
    assert ranking.endswith(
        "ORDER BY _breakdown_column, _cnt DESC, _breakdown_value LIMIT 1 BY _breakdown_column"
    )
    raw = "ifNull(toString(`country`), '')"
    assert f"if({raw} IN ('it\\'s'), {raw}, 'Other') AS __bd_value_0" in counts
    assert (
        "multiIf(GROUPING(__bd_value_0) = 0, 'country', GROUPING(__bd_value_1) = 0, 'amount', '')"
        " AS _breakdown_column"
    ) in counts


def test_nested_columns_are_grouped_by_all_and_carry_no_alias() -> None:
    adapter, client = _adapter()
    adapter.get_full_breakdown(_BASE, ["country"], ["props"], {"props": ["user.city"]})
    assert client.sql == [
        "SELECT `country`, arraySort(JSONAllPaths(`props`)), "
        "toJSONString(`props`.`user`.`city`), count(*) AS _cnt "
        f"FROM ({_BASE}) AS _src GROUP BY ALL ORDER BY _cnt DESC LIMIT 50000"
    ]


@pytest.mark.parametrize("aggregation", list(MetricAggregation), ids=lambda a: a.value)
def test_every_filtered_aggregate_is_null_when_no_row_matches(
    aggregation: MetricAggregation,
) -> None:
    adapter, _client = _adapter()
    column = None if aggregation is MetricAggregation.count else "amount"
    sql = adapter._spec_aggregate_sql(
        AggregateSpec(key="k", aggregation=aggregation, column=column, filter_sql="amount > 1")
    )
    if aggregation is MetricAggregation.count:
        assert sql == "NULLIF(countIf(amount > 1), 0)"
        return
    function = "uniqExact" if aggregation is MetricAggregation.count_distinct else aggregation.value
    assert sql == f"if(countIf(amount > 1) = 0, NULL, {function}If(`amount`, amount > 1))"


def test_a_contract_on_a_missing_column_is_skipped_and_the_rest_still_run() -> None:
    adapter, client = _adapter([[2, 4, "<NULL>"]])
    gone = FieldContractExpectation("gone", "required_null_violation", 0.0)
    kept = FieldContractExpectation("country", "required_null_violation", 0.0)
    [violation] = adapter.validate_field_contracts(_BASE, [gone, kept])
    assert (violation.field_name, violation.bad_count, violation.total_count) == ("country", 2, 4)
    assert adapter.take_skipped_field_contracts() == [gone]
    assert client.sql == [
        "SELECT countIf(`country` IS NULL) AS _bad_0, count(*) AS _total_0, "
        f"anyIf('<NULL>', `country` IS NULL) AS _sample_0 FROM ({_BASE}) AS _src"
    ]


@pytest.mark.parametrize("key", ["a`b", "a b", "a\n", "1a", ""])
def test_an_aggregate_key_outside_the_identifier_grammar_is_refused(key: str) -> None:
    adapter, client = _adapter()
    spec = AggregateSpec(key=key, aggregation=MetricAggregation.count, column=None, filter_sql=None)
    with pytest.raises(ValueError, match="Invalid identifier"):
        adapter.get_time_bucketed_multi_aggregate(_BASE, "ts", "1h", [spec], _FROM, _TO)
    assert client.sql == []
