"""The in-memory SQL engine answers in the return shapes of the real adapters.

The engine evaluates the adapter contract over rows held as dicts; each answer is
compared with the same grouping computed directly from those rows.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tripl.core.adapters.base import AggregateSpec
from tripl.core.adapters.demo_memory import DemoMemoryAdapter
from tripl.core.adapters.errors import WarehouseCapabilityError
from tripl.core.demo_warehouse import schema
from tripl.models.domain_enums import MetricAggregation as MA
from tripl.tests._memory_rows import RowsAdapter

ANCHOR = datetime(2026, 6, 1, tzinfo=UTC)
HISTORY_DAYS = 30

# A window comfortably wider than the whole dataset.
FULL_FROM = ANCHOR - timedelta(days=HISTORY_DAYS + 5)
FULL_TO = ANCHOR + timedelta(days=2)


def _adapter() -> RowsAdapter:
    return RowsAdapter.month_before(ANCHOR)


def _day(dt: datetime) -> datetime:
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


# --------------------------------------------------------------------------- #
# schema / columns / preview
# --------------------------------------------------------------------------- #


def test_get_columns_selects_table_from_query() -> None:
    adapter = _adapter()
    orders_cols = [c.name for c in adapter.get_columns("SELECT * FROM orders")]
    assert orders_cols == ["created_at", "amount", "currency", "user_id", "country", "status"]

    event_cols = [c.name for c in adapter.get_columns("SELECT * FROM events")]
    assert "session_id" in event_cols and "platform" in event_cols

    # Validation is keyed on the QUERY's table: a column of ``events`` is refused
    # for an ``orders`` query on the same instance.
    with pytest.raises(ValueError, match="not found in orders query result"):
        adapter.get_preview_rows("SELECT * FROM orders", limit=1, time_column="session_id")


def test_preview_rows_returns_scan_rows_within_window() -> None:
    adapter = _adapter()
    cols, rows = adapter.get_preview_rows(
        "SELECT * FROM events",
        limit=5,
        time_column="event_time",
        time_from=ANCHOR - timedelta(days=3),
        time_to=ANCHOR,
    )
    assert cols[0] == "event_time"
    assert len(rows) == 5  # honours the limit
    time_idx = cols.index("event_time")
    for row in rows:
        assert ANCHOR - timedelta(days=3) <= row[time_idx] < ANCHOR


def test_preview_time_window_is_a_strict_subset() -> None:
    adapter = _adapter()
    _, wide = adapter.get_preview_rows(
        "SELECT * FROM events",
        limit=100000,
        time_column="event_time",
        time_from=FULL_FROM,
        time_to=FULL_TO,
    )
    _, narrow = adapter.get_preview_rows(
        "SELECT * FROM events",
        limit=100000,
        time_column="event_time",
        time_from=ANCHOR - timedelta(days=2),
        time_to=ANCHOR,
    )
    assert 0 < len(narrow) < len(wide)


# --------------------------------------------------------------------------- #
# sql metrics + capability errors
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count(*) AS value, ts FROM events GROUP BY ts",
        "SELECT a.id FROM events a JOIN orders b ON a.user_id = b.user_id",
        "SELECT sum(amount) AS value, day AS ts FROM orders GROUP BY day",
        "SELECT DISTINCT platform FROM events",
    ],
)
def test_unsupported_sql_raises_capability_error(sql: str) -> None:
    # Unsupported SQL must raise — never fabricate a fallback result.
    with pytest.raises(WarehouseCapabilityError):
        _adapter().get_preview_rows(sql, time_column="ts")


@pytest.mark.parametrize(
    "sql",
    [
        schema.ACTIVE_SESSIONS_SQL.replace("GROUP BY", "WHERE platform = 'ios' GROUP BY"),
        schema.ACTIVE_SESSIONS_SQL.replace("session_id)", "session_id) / 2"),
        schema.ACTIVE_SESSIONS_SQL.replace("FROM events", "FROM events_archive"),
    ],
)
def test_an_edited_active_sessions_statement_is_refused(sql: str) -> None:
    """The seeded statement is matched whole: an edit asks a different question."""
    assert sql != schema.ACTIVE_SESSIONS_SQL
    with pytest.raises(WarehouseCapabilityError):
        DemoMemoryAdapter(now=ANCHOR).get_preview_rows(sql, time_column="ts")


def test_the_active_sessions_statement_survives_punctuation_and_whitespace() -> None:
    noisy = "  " + schema.ACTIVE_SESSIONS_SQL.replace(" FROM", "\n  from") + " ;  "
    assert DemoMemoryAdapter(now=ANCHOR)._is_active_sessions_query(noisy)


# --------------------------------------------------------------------------- #
# time-bucketed counts + breakdowns
# --------------------------------------------------------------------------- #


def test_time_bucketed_counts_sum_to_windowed_rows() -> None:
    adapter = _adapter()
    tf, tt = ANCHOR - timedelta(days=3), ANCHOR
    col_names, json_names, rows = adapter.get_time_bucketed_counts(
        "SELECT * FROM events", "event_time", "1d", ["event_type"], [], None, tf, tt
    )
    assert col_names == ["event_type"]
    assert json_names == []
    # Row layout: (_bucket, event_type, count). Counts sum to the events in window.
    expected = sum(1 for r in adapter._events if tf <= r["event_time"] < tt)
    assert sum(row[-1] for row in rows) == expected
    for bucket, _et, count in rows:
        assert bucket == _day(bucket) and count > 0


def test_bucketed_breakdown_counts_topn_folds_other() -> None:
    adapter = _adapter()
    tf, tt = ANCHOR - timedelta(days=5), ANCHOR
    _cols, _json, rows = adapter.get_time_bucketed_breakdown_counts_multi(
        "SELECT * FROM events",
        "event_time",
        "1d",
        ["platform"],
        [],
        [],
        None,
        tf,
        tt,
        values_limit=2,
    )
    # Row layout: (_bucket, breakdown_column, breakdown_value, is_other, count).
    non_other = {r[2] for r in rows if r[3] == 0}
    assert len(non_other) <= 1  # top (values_limit - 1) kept
    assert all(r[3] in (0, 1) for r in rows)
    assert any(r[3] == 1 for r in rows)  # platform has 3 values -> some fold to Other
    assert all(r[2] == "Other" for r in rows if r[3] == 1)


def test_bucketed_breakdown_counts_multi_covers_each_column() -> None:
    adapter = _adapter()
    tf, tt = ANCHOR - timedelta(days=3), ANCHOR
    _cols, _json, rows = adapter.get_time_bucketed_breakdown_counts_multi(
        "SELECT * FROM events",
        "event_time",
        "1d",
        ["platform", "event_type"],
        [],
        [],
        None,
        tf,
        tt,
    )
    # Row layout: (_bucket, breakdown_column, breakdown_value, is_other, count).
    assert {r[1] for r in rows} == {"platform", "event_type"}
    # Each breakdown column's counts independently sum to the windowed row total.
    expected = sum(1 for r in adapter._events if tf <= r["event_time"] < tt)
    for column in ("platform", "event_type"):
        assert sum(r[-1] for r in rows if r[1] == column) == expected


# --------------------------------------------------------------------------- #
# time-bucketed aggregates
# --------------------------------------------------------------------------- #


def _orders_in(adapter: RowsAdapter, tf: datetime, tt: datetime) -> list[dict]:
    return [r for r in adapter._orders if tf <= r["created_at"] < tt]


def test_bucketed_aggregate_sum_matches_manual() -> None:
    adapter = _adapter()
    tf, tt = ANCHOR - timedelta(days=6), ANCHOR
    _cols, rows = adapter.get_time_bucketed_multi_aggregate(
        "SELECT * FROM orders",
        "created_at",
        "1d",
        [AggregateSpec("_value", MA.sum, "amount")],
        tf,
        tt,
    )
    got = {bucket: value for bucket, value in rows}
    manual: dict[datetime, float] = {}
    for r in _orders_in(adapter, tf, tt):
        manual[_day(r["created_at"])] = manual.get(_day(r["created_at"]), 0.0) + r["amount"]
    assert set(got) == set(manual)
    for bucket, total in manual.items():
        assert got[bucket] == pytest.approx(total)


def test_bucketed_aggregate_count_avg_and_count_distinct() -> None:
    adapter = _adapter()
    tf, tt = ANCHOR - timedelta(days=4), ANCHOR
    orders = _orders_in(adapter, tf, tt)

    _c, count_rows = adapter.get_time_bucketed_multi_aggregate(
        "SELECT * FROM orders", "created_at", "1d", [AggregateSpec("_value", MA.count)], tf, tt
    )
    assert sum(r[-1] for r in count_rows) == len(orders)

    _c, avg_rows = adapter.get_time_bucketed_multi_aggregate(
        "SELECT * FROM orders",
        "created_at",
        "1d",
        [AggregateSpec("_value", MA.avg, "amount")],
        tf,
        tt,
    )
    for bucket, value in avg_rows:
        day_orders = [r["amount"] for r in orders if _day(r["created_at"]) == bucket]
        assert value == pytest.approx(sum(day_orders) / len(day_orders))

    _c, distinct_rows = adapter.get_time_bucketed_multi_aggregate(
        "SELECT * FROM orders",
        "created_at",
        "1d",
        [AggregateSpec("_value", MA.count_distinct, "user_id")],
        tf,
        tt,
    )
    for bucket, value in distinct_rows:
        day_users = {r["user_id"] for r in orders if _day(r["created_at"]) == bucket}
        assert value == len(day_users)


def test_aggregate_breakdown_folds_other_and_sums() -> None:
    adapter = _adapter()
    tf, tt = ANCHOR - timedelta(days=8), ANCHOR
    _c, rows = adapter.get_time_bucketed_multi_aggregate_breakdown(
        "SELECT * FROM orders",
        "created_at",
        "1d",
        "country",
        [AggregateSpec("_value", MA.sum, "amount")],
        tf,
        tt,
        values_limit=3,
    )
    # Row layout: (_bucket, breakdown_value, is_other, aggregate_value).
    assert all(r[2] in (0, 1) for r in rows)
    non_other = {r[1] for r in rows if r[2] == 0}
    assert len(non_other) <= 2  # values_limit - 1
    # Each bucket's per-breakdown sums reconstruct the bucket's total order amount.
    per_bucket_total: dict[datetime, float] = {}
    for r in _orders_in(adapter, tf, tt):
        per_bucket_total[_day(r["created_at"])] = (
            per_bucket_total.get(_day(r["created_at"]), 0.0) + r["amount"]
        )
    summed: dict[datetime, float] = {}
    for bucket, _value, _is_other, agg in rows:
        summed[bucket] = summed.get(bucket, 0.0) + agg
    for bucket, total in per_bucket_total.items():
        assert summed[bucket] == pytest.approx(total)


def test_multi_aggregate_one_scan_many_specs() -> None:
    adapter = _adapter()
    tf, tt = ANCHOR - timedelta(days=5), ANCHOR
    specs = [
        AggregateSpec(key="rev", aggregation=MA.sum, column="amount"),
        AggregateSpec(key="cnt", aggregation=MA.count),
    ]
    col_names, rows = adapter.get_time_bucketed_multi_aggregate(
        "SELECT * FROM orders", "created_at", "1d", specs, tf, tt
    )
    assert col_names == ["bucket", "rev", "cnt"]
    for bucket, rev, cnt in rows:
        day_orders = [r for r in _orders_in(adapter, tf, tt) if _day(r["created_at"]) == bucket]
        assert cnt == len(day_orders)
        assert rev == pytest.approx(sum(r["amount"] for r in day_orders))


def test_multi_aggregate_breakdown_with_filter_and_null_sentinel() -> None:
    adapter = _adapter()
    tf, tt = ANCHOR - timedelta(days=10), ANCHOR
    specs = [
        AggregateSpec(
            key="rev", aggregation=MA.sum, column="amount", filter_sql="status = 'completed'"
        ),
        AggregateSpec(key="cnt", aggregation=MA.count),
    ]
    col_names, rows = adapter.get_time_bucketed_multi_aggregate_breakdown(
        "SELECT * FROM orders", "created_at", "1d", "country", specs, tf, tt, values_limit=4
    )
    assert col_names == ["bucket", "breakdown_value", "is_other", "rev", "cnt"]
    # 'Other' folds the countries outside the top (values_limit - 1) by row count.
    windowed = _orders_in(adapter, tf, tt)
    top = adapter._top_values(windowed, "country", 4)
    assert top is not None and len(top) <= 3
    for bucket, value, is_other, rev, cnt in rows:
        group = [
            r
            for r in windowed
            if _day(r["created_at"]) == bucket
            and (r["country"] not in top if is_other else r["country"] == value)
        ]
        assert cnt == len(group)
        completed = [r["amount"] for r in group if r["status"] == "completed"]
        if completed:
            assert rev == pytest.approx(sum(completed))
        else:
            # No matching rows -> NULL sentinel, matching the ClickHouse path.
            assert rev is None


def test_unsupported_filter_sql_raises_capability_error() -> None:
    adapter = _adapter()
    tf, tt = ANCHOR - timedelta(days=5), ANCHOR
    specs = [
        AggregateSpec(
            key="x",
            aggregation=MA.count,
            filter_sql="user_id IN (SELECT user_id FROM orders)",
        )
    ]
    with pytest.raises(WarehouseCapabilityError):
        adapter.get_time_bucketed_multi_aggregate(
            "SELECT * FROM orders", "created_at", "1d", specs, tf, tt
        )


# --------------------------------------------------------------------------- #
# limits
# --------------------------------------------------------------------------- #


def test_row_limit_and_time_window_are_honoured() -> None:
    adapter = _adapter()
    _cols, rows = adapter.get_preview_rows(
        "SELECT * FROM orders",
        limit=3,
        time_column="created_at",
        time_from=FULL_FROM,
        time_to=FULL_TO,
    )
    assert len(rows) == 3

    # A window before any data yields nothing (no fabrication).
    _cols, empty = adapter.get_preview_rows(
        "SELECT * FROM events",
        limit=100,
        time_column="event_time",
        time_from=ANCHOR - timedelta(days=400),
        time_to=ANCHOR - timedelta(days=390),
    )
    assert empty == []


def test_unknown_column_is_rejected() -> None:
    adapter = _adapter()
    tf, tt = ANCHOR - timedelta(days=2), ANCHOR
    with pytest.raises(ValueError, match="not found"):
        adapter.get_time_bucketed_counts(
            "SELECT * FROM events", "event_time", "1d", ["nope"], [], None, tf, tt
        )
