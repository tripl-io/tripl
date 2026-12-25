"""A DATE time column reads every UTC day a scan window touches."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from tripl.core.adapters.athena import AthenaAdapter
from tripl.core.adapters.base import BaseAdapter
from tripl.core.adapters.bigquery import BigQueryAdapter
from tripl.core.adapters.clickhouse import ClickHouseAdapter
from tripl.core.adapters.databricks import DatabricksAdapter
from tripl.core.adapters.greenplum import GreenplumAdapter
from tripl.core.adapters.postgres import PostgresAdapter
from tripl.core.adapters.redshift import RedshiftAdapter
from tripl.core.adapters.snowflake import SnowflakeAdapter
from tripl.core.adapters.trino import TrinoAdapter

_DAY_TYPES: list[tuple[type[BaseAdapter], str]] = [
    (BigQueryAdapter, "DATE"),
    (TrinoAdapter, "date"),
    (AthenaAdapter, "date"),
    (SnowflakeAdapter, "DATE"),
    (DatabricksAdapter, "date"),
    (PostgresAdapter, "date"),
    (GreenplumAdapter, "date"),
    (RedshiftAdapter, "date"),
    (ClickHouseAdapter, "Date"),
    (ClickHouseAdapter, "Nullable(Date32)"),
]

# (from, to) -> first day read, first day not read
_WINDOWS = [
    # a short lookback inside one day
    ((25, 8), (25, 14), "2026-12-25", "2026-12-26"),
    # a 24h lookback, unaligned
    ((24, 14), (25, 14), "2026-12-24", "2026-12-26"),
    # an aligned end with a sub-day lookback (scheduled catalog sync)
    ((24, 18), (25, 0), "2026-12-24", "2026-12-25"),
    # day-aligned metric windows are unchanged
    ((24, 0), (25, 0), "2026-12-24", "2026-12-25"),
]


def _condition(adapter: BaseAdapter, time_from: datetime, time_to: datetime) -> str:
    if isinstance(adapter, PostgresAdapter):
        return adapter._time_window_condition("d", time_from, time_to)
    return adapter._time_condition("d", time_from, time_to)  # type: ignore[attr-defined]


@pytest.mark.parametrize(("adapter_class", "type_name"), _DAY_TYPES)
@pytest.mark.parametrize(("start", "end", "first", "after"), _WINDOWS)
def test_a_date_column_reads_every_day_the_window_touches(
    adapter_class: type[BaseAdapter],
    type_name: str,
    start: tuple[int, int],
    end: tuple[int, int],
    first: str,
    after: str,
) -> None:
    adapter = adapter_class.primed({"d": type_name})
    adapter._allowed_columns = {"d"}

    condition = _condition(
        adapter,
        datetime(2026, 12, *start, tzinfo=UTC),
        datetime(2026, 12, *end, tzinfo=UTC),
    )

    lower, upper = condition.split(" AND ")
    assert ">=" in lower and first in lower
    assert "<" in upper and after in upper
    for bound in (lower, upper):
        assert " 08:" not in bound and " 14:" not in bound and " 18:" not in bound
