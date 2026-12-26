"""BigQuery runs the statements of ``DialectSqlAdapter`` in its own spelling.

What the shared statements must get from it: no dotted result name, a REPEATED
column grouped as JSON text and read back as a list, GoogleSQL literals, and
counts (never a verdict) for the field contracts.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime

import pytest

from tripl.core.adapters.base import AggregateSpec, FieldContractExpectation
from tripl.core.adapters.bigquery import BigQueryAdapter
from tripl.core.adapters.errors import WarehouseCapabilityError
from tripl.models.domain_enums import MetricAggregation

_BASE = "SELECT * FROM events"
_FROM = datetime(2026, 4, 1, tzinfo=UTC)
_TO = datetime(2026, 4, 2, tzinfo=UTC)
_COUNT = AggregateSpec(key="k", aggregation=MetricAggregation.count)
_TYPES = {
    "ts": "TIMESTAMP",
    "d": "DATE",
    "country": "STRING",
    "tags": "STRING",
    "props": "JSON",
    "usr": "RECORD",
}


class _Row:
    def __init__(self, cells: tuple[object, ...]) -> None:
        self._cells = cells

    def values(self) -> tuple[object, ...]:
        return self._cells


class _Result:
    schema: list[object] = []

    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def result(self, **_kwargs: object) -> _Result:
        return self

    def __iter__(self) -> Iterator[_Row]:
        return iter(_Row(row) for row in self._rows)


class _Client:
    """Answers the ranking query with one kept value, everything else with ``rows``."""

    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.sql: list[str] = []
        self._rows = rows

    def query(self, sql: str) -> _Result:
        self.sql.append(sql)
        return _Result([("country", "it's\n")] if "ROW_NUMBER()" in sql else self._rows)


def _adapter(rows: list[tuple[object, ...]] | None = None) -> tuple[BigQueryAdapter, _Client]:
    adapter = BigQueryAdapter.primed(_TYPES)
    adapter._struct_paths = {"usr": {"id": True}}
    adapter._repeated_columns = {"tags"}
    client = _Client(rows or [])
    adapter._client = client  # type: ignore[assignment]
    return adapter, client


_PATHS = {"props": ["a.b"], "usr": ["id"]}
_NESTED = ["props", "usr"]

_Read = Callable[[BigQueryAdapter], object]


def _full(adapter: BigQueryAdapter) -> object:
    return adapter.get_full_breakdown(_BASE, ["country", "tags"], _NESTED, _PATHS)[-1]


def _counts(adapter: BigQueryAdapter) -> object:
    return adapter.get_time_bucketed_counts(
        _BASE, "ts", "1h", ["country", "tags"], _NESTED, _PATHS, _FROM, _TO
    )[-1]


def _breakdown_counts(adapter: BigQueryAdapter) -> object:
    return adapter.get_time_bucketed_breakdown_counts_multi(
        _BASE, "ts", "1h", ["country"], ["country", "tags"], _NESTED, _PATHS, _FROM, _TO, 2
    )[-1]


_GROUPED: list[tuple[_Read, tuple[object, ...]]] = [
    (_full, ()),
    (_counts, (_FROM,)),
    (_breakdown_counts, (_FROM, "country", "x", 0)),
]


@pytest.mark.parametrize(
    ("read", "lead"), _GROUPED, ids=lambda value: getattr(value, "__name__", "")
)
def test_array_cells_read_back_as_lists(read: _Read, lead: tuple[object, ...]) -> None:
    cells = ("it", '["t"]', '["a.b"]', '["id"]', '{"x":1}', "7", 3)
    adapter, _ = _adapter([(*lead, *cells)])
    assert read(adapter) == [(*lead, "it", ["t"], ["a.b"], ["id"], '{"x":1}', "7", 3)]


@pytest.mark.parametrize(
    ("read", "_lead"), _GROUPED, ids=lambda value: getattr(value, "__name__", "")
)
def test_no_grouped_statement_names_a_result_with_a_dot(
    read: _Read, _lead: tuple[object, ...]
) -> None:
    adapter, client = _adapter()
    read(adapter)
    sql = client.sql[-1]
    assert "`props.a.b`" not in sql
    assert "`usr.id`" not in sql
    assert "TO_JSON_STRING(JSON_QUERY(`props`, '$.a.b')) AS __nv_0" in sql
    assert "TO_JSON_STRING(`usr`.`id`) AS __nv_1" in sql
    # The array itself is never a grouping key.
    assert "TO_JSON_STRING(`tags`)" in sql


def _aggregate_breakdown(adapter: BigQueryAdapter, time_column: str = "ts") -> object:
    return adapter.get_time_bucketed_multi_aggregate_breakdown(
        _BASE, time_column, "1h", "country", [_COUNT], _FROM, _TO, values_limit=2
    )


def _date_breakdown_counts(adapter: BigQueryAdapter) -> object:
    return adapter.get_time_bucketed_breakdown_counts_multi(
        _BASE, "d", "1h", ["country"], ["country"], [], None, _FROM, _TO, 2
    )


@pytest.mark.parametrize("read", [_aggregate_breakdown, _breakdown_counts])
def test_a_kept_value_is_escaped_into_the_fold(read: _Read) -> None:
    adapter, client = _adapter()
    read(adapter)
    assert "IN ('it\\'s\\n')" in client.sql[-1]


@pytest.mark.parametrize(
    "read",
    [lambda adapter: _aggregate_breakdown(adapter, "d"), _date_breakdown_counts],
    ids=["aggregate", "counts"],
)
def test_an_impossible_interval_is_refused_before_any_billed_job(read: _Read) -> None:
    adapter, client = _adapter()
    with pytest.raises(WarehouseCapabilityError, match="cannot be bucketed at '1h'"):
        read(adapter)
    assert client.sql == []


@pytest.mark.parametrize("cell", [date(2026, 4, 1), datetime(2026, 4, 1), _FROM])
def test_every_time_family_reads_back_as_an_aware_utc_bucket(cell: object) -> None:
    adapter, _ = _adapter([(cell, 5)])
    _names, rows = adapter.get_time_bucketed_multi_aggregate(
        _BASE, "ts", "1d", [_COUNT], _FROM, _TO
    )
    assert rows == [(_FROM, 5)]
    assert rows[0][0].tzinfo is not None  # type: ignore[attr-defined]


@pytest.mark.parametrize("key", ["a`b", "a b", "k.x", "a\n", ""])
def test_an_aggregate_key_bigquery_cannot_name_is_refused(key: str) -> None:
    adapter, client = _adapter()
    spec = AggregateSpec(key=key, aggregation=MetricAggregation.count)
    with pytest.raises(ValueError, match="Invalid identifier"):
        adapter.get_time_bucketed_multi_aggregate(_BASE, "ts", "1h", [spec], _FROM, _TO)
    assert client.sql == []


@pytest.mark.parametrize(
    ("contract", "bad"),
    [
        (
            FieldContractExpectation("country", "required_null_violation", 0.5),
            "`country` IS NULL",
        ),
        (
            FieldContractExpectation("country", "enum_violation", 0.5, enum_options=("a'",)),
            "`country` IS NOT NULL AND IFNULL(CAST(`country` AS STRING), '') NOT IN ('a\\'')",
        ),
        (
            FieldContractExpectation("props.a", "regex_violation", 0.5, regex="^\\d$"),
            "JSON_VALUE(`props`, '$.a') IS NOT NULL AND NOT "
            "REGEXP_CONTAINS(IFNULL(JSON_VALUE(`props`, '$.a'), ''), '^\\\\d$')",
        ),
        (
            FieldContractExpectation("usr.id", "range_violation", 0.5, min_value=1.0),
            "CAST(`usr`.`id` AS STRING) IS NOT NULL AND "
            "(SAFE_CAST(IFNULL(CAST(`usr`.`id` AS STRING), '') AS FLOAT64) IS NULL OR "
            "SAFE_CAST(IFNULL(CAST(`usr`.`id` AS STRING), '') AS FLOAT64) < 1.0)",
        ),
    ],
    ids=["required", "enum", "regex", "range"],
)
def test_a_contract_is_counted_in_sql_and_judged_in_python(
    contract: FieldContractExpectation, bad: str
) -> None:
    for bad_count, fires in ((5, False), (6, True)):
        adapter, client = _adapter([(bad_count, 10, "x")])
        violations = adapter.validate_field_contracts(_BASE, [contract])
        assert [v.bad_count for v in violations] == ([bad_count] if fires else [])
        assert f"SELECT COUNTIF({bad}) AS _bad_0, COUNT" in client.sql[-1]
        assert "STRUCT(" not in client.sql[-1]
        assert "0.5" not in client.sql[-1]
