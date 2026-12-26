"""PostgreSQL, Greenplum and Redshift send the statements every SQL dialect shares."""

from __future__ import annotations

from collections import namedtuple
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from tripl.core.adapters.base import AggregateSpec, FieldContractExpectation
from tripl.core.adapters.greenplum import GreenplumAdapter
from tripl.core.adapters.postgres import PostgresAdapter
from tripl.core.adapters.redshift import RedshiftAdapter
from tripl.models.domain_enums import MetricAggregation

_BASE = "SELECT * FROM events"
_FROM = datetime(2026, 4, 1, 9, 30, tzinfo=UTC)
_TO = datetime(2026, 4, 2, 9, 30, tzinfo=UTC)
_FAMILY = [PostgresAdapter, GreenplumAdapter, RedshiftAdapter]
_COUNT = [AggregateSpec(key="n", aggregation=MetricAggregation.count)]

_Column = namedtuple("_Column", ["name", "type_code"])


class _Cursor:
    """Describes a ``LIMIT 0`` read as one DATE and one text column; answers ``rows`` otherwise."""

    description: list[_Column] = []

    def __init__(self, conn: _Conn) -> None:
        self._conn = conn

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def execute(self, sql: str) -> None:
        self._conn.sql.append(sql)
        if sql.endswith("LIMIT 0"):
            self.description = [_Column("d", 1082), _Column("country", 25)]

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._conn.rows


class _Conn:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.sql: list[str] = []
        self.rows = rows

    def cursor(self) -> _Cursor:
        return _Cursor(self)


def _adapter(
    cls: type[PostgresAdapter],
    column_types: dict[str, str],
    rows: list[tuple[object, ...]] | None = None,
) -> tuple[PostgresAdapter, _Conn]:
    conn = _Conn(rows or [])
    adapter = cls.primed(column_types)
    adapter._conn = conn
    adapter._type_names = {1082: "date", 25: "text"}
    return adapter, conn


def _contract(field: str, drift_type: str) -> FieldContractExpectation:
    return FieldContractExpectation(
        field, drift_type, 0.0, enum_options=("a",), regex="^a$", min_value=0.0
    )


@pytest.mark.parametrize("cls", _FAMILY)
@pytest.mark.parametrize("field", ["gone", "gone.plan"])
@pytest.mark.parametrize(
    "drift_type",
    ["required_null_violation", "enum_violation", "regex_violation", "range_violation"],
)
def test_a_contract_on_a_column_the_query_stopped_returning_costs_only_itself(
    cls: type[PostgresAdapter], field: str, drift_type: str
) -> None:
    adapter, _ = _adapter(cls, {"country": "text"}, rows=[(2, 4, "<NULL>")])
    stale = _contract(field, drift_type)
    [violation] = adapter.validate_field_contracts(
        _BASE, [stale, _contract("country", "required_null_violation")]
    )
    assert (violation.field_name, violation.bad_count, violation.total_count) == ("country", 2, 4)
    assert adapter.take_skipped_field_contracts() == [stale]


_WINDOWED: dict[str, Callable[[PostgresAdapter], object]] = {
    "preview": lambda a: a.get_preview_rows(_BASE, time_column="d", time_from=_FROM, time_to=_TO),
    "breakdown": lambda a: a.get_full_breakdown(_BASE, ["country"], [], None, "d", _FROM, _TO),
    "counts": lambda a: a.get_time_bucketed_counts(_BASE, "d", "1d", [], [], None, _FROM, _TO),
    "aggregate": lambda a: a.get_time_bucketed_multi_aggregate(
        _BASE, "d", "1d", _COUNT, _FROM, _TO
    ),
    "aggregate breakdown": lambda a: a.get_time_bucketed_multi_aggregate_breakdown(
        _BASE, "d", "1d", "country", _COUNT, _FROM, _TO
    ),
    "breakdown counts": lambda a: a.get_time_bucketed_breakdown_counts_multi(
        _BASE, "d", "1d", ["country"], ["country"], [], None, _FROM, _TO
    ),
    "contracts": lambda a: a.validate_field_contracts(
        _BASE,
        [_contract("country", "required_null_violation")],
        time_column="d",
        time_from=_FROM,
        time_to=_TO,
    ),
}


@pytest.mark.parametrize("cls", _FAMILY)
@pytest.mark.parametrize("read", _WINDOWED.values(), ids=_WINDOWED.keys())
def test_a_date_window_is_read_whole_before_anything_described_the_query(
    cls: type[PostgresAdapter], read: Callable[[PostgresAdapter], object]
) -> None:
    adapter, conn = _adapter(cls, {})
    read(adapter)
    described, statement = conn.sql
    assert described == f"SELECT * FROM ({_BASE}) AS _src LIMIT 0"
    # Both UTC days the window touches, not the hours between its bounds.
    assert "\"d\" >= TIMESTAMPTZ '2026-04-01 00:00:00.000000+00:00'" in statement
    assert "\"d\" < TIMESTAMPTZ '2026-04-03 00:00:00.000000+00:00'" in statement


@pytest.mark.parametrize("cls", _FAMILY)
@pytest.mark.parametrize(
    "cell",
    [
        datetime(2026, 4, 1),
        datetime(2026, 4, 1, 2, tzinfo=timezone(timedelta(hours=2))),
        date(2026, 4, 1),
    ],
)
def test_a_bucket_reads_back_as_aware_utc(cls: type[PostgresAdapter], cell: object) -> None:
    adapter, _ = _adapter(cls, {"ts": "timestamptz"}, rows=[(cell, 3)])
    _, [(bucket, count)] = adapter.get_time_bucketed_multi_aggregate(
        _BASE, "ts", "1d", _COUNT, _FROM, _TO
    )
    assert (bucket, count) == (datetime(2026, 4, 1, tzinfo=UTC), 3)
    assert isinstance(bucket, datetime) and bucket.tzinfo is UTC
