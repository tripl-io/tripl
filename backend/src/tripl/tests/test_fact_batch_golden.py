"""Golden run of ``collect_fact_metrics_batch`` over real SQL.

SQLite computes the shared aggregates, so the values stored for each metric of
the batch are compared with values worked out by hand from ``_ORDERS``.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, override

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.base import AggregateSpec
from tripl.core.adapters.registry import set_adapter_factory
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
    ScanInterval,
)
from tripl.models.fact_table import FactTable
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.metric_value_breakdown import MetricValueBreakdown
from tripl.tests._factories import make_project, make_scan, make_source
from tripl.tests._fake_warehouse import FakeWarehouse, Row
from tripl.tests._golden import check_golden, frozen_clock, snapshot, written
from tripl.worker.tasks.metrics.metric_collect import collect_fact_metrics_batch

_NOW = datetime(2026, 1, 14, 12, 30, tzinfo=UTC)

# (hour, country, user_id, amount)
_ORDERS = [
    (8, "DE", "u1", 10.0),
    (9, "DE", "u1", 10.0),
    (9, "DE", "u2", 20.0),
    (9, "FR", "u3", 30.0),
    (9, "US", "u4", 5.0),
    (10, "DE", "u1", 40.0),
    (10, "US", "u4", 60.0),
    (11, "FR", "u3", 7.5),
]

# By metric name: {hour: value} and {(hour, country): value}.
_EXPECTED_VALUES: dict[str, dict[int, float]] = {
    "revenue": {9: 65, 10: 100, 11: 7.5},
    # Last collected an hour before the others, so its window starts at 08:00.
    "orders": {8: 1, 9: 4, 10: 2, 11: 1},
    # No German order at 11:00: a gap, not a zero.
    "german_revenue": {9: 30, 10: 40},
    "revenue_per_buyer": {9: 65 / 4, 10: 100 / 2, 11: 7.5},
    # The value stored before the run: this metric's own filter does not run.
    "refunds": {10: 1},
}
_EXPECTED_BREAKDOWNS: dict[str, dict[tuple[int, str], float]] = {
    # Two series: the country with the most orders, and the rest together.
    "revenue": {
        (9, "DE"): 30,
        (10, "DE"): 40,
        (9, "Other"): 35,
        (10, "Other"): 60,
        (11, "Other"): 7.5,
    },
    "orders": {
        (8, "DE"): 1,
        (9, "DE"): 2,
        (9, "FR"): 1,
        (9, "US"): 1,
        (10, "DE"): 1,
        (10, "US"): 1,
        (11, "FR"): 1,
    },
    "german_revenue": {},
    "revenue_per_buyer": {
        (9, "DE"): 15,
        (9, "FR"): 30,
        (9, "US"): 5,
        (10, "DE"): 40,
        (10, "US"): 60,
        (11, "FR"): 7.5,
    },
    "refunds": {},
}


class _BadStatement(Exception):
    """A statement the warehouse refused, as a driver reports it."""


class _SqliteWarehouse(FakeWarehouse):
    """Hourly conditional aggregates, computed by SQLite over ``orders``."""

    def __init__(self) -> None:
        super().__init__(
            columns={"ts": "DateTime", "country": "String", "user_id": "String", "amount": "Float"}
        )
        self._db = sqlite3.connect(":memory:")
        self._db.execute("CREATE TABLE orders (ts TEXT, country TEXT, user_id TEXT, amount REAL)")
        self._db.executemany(
            "INSERT INTO orders VALUES (?, ?, ?, ?)",
            [(f"2026-01-14 {hour:02}:15:00", *rest) for hour, *rest in _ORDERS],
        )

    @override
    def get_time_bucketed_multi_aggregate(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        specs: list[AggregateSpec],
        time_from: datetime,
        time_to: datetime,
        *,
        limit: int = 100000,
    ) -> tuple[list[str], list[Row]]:
        self._record("get_time_bucketed_multi_aggregate", locals())
        rows = self._aggregate(base_query, specs, time_from, time_to, groups="")
        return ["bucket", *(spec.key for spec in specs)], rows

    @override
    def get_time_bucketed_multi_aggregate_breakdown(
        self,
        base_query: str,
        time_column: str,
        interval: str,
        breakdown_column: str,
        specs: list[AggregateSpec],
        time_from: datetime,
        time_to: datetime,
        *,
        values_limit: int | None = None,
        limit: int = 100000,
    ) -> tuple[list[str], list[Row]]:
        self._record("get_time_bucketed_multi_aggregate_breakdown", locals())
        kept = "1"
        if values_limit is not None:
            top = self._query(
                f"SELECT {breakdown_column} FROM ({base_query}) WHERE ts >= ? AND ts < ? "
                f"GROUP BY 1 ORDER BY COUNT(*) DESC, 1 LIMIT {values_limit - 1}",
                time_from,
                time_to,
            )
            kept = f"{breakdown_column} IN ({', '.join(repr(value) for (value,) in top)})"
        groups = f", IIF({kept}, {breakdown_column}, 'Other'), NOT ({kept})"
        rows = self._aggregate(base_query, specs, time_from, time_to, groups=groups)
        return ["bucket", "breakdown_value", "is_other", *(spec.key for spec in specs)], rows

    def _aggregate(
        self,
        base_query: str,
        specs: list[AggregateSpec],
        time_from: datetime,
        time_to: datetime,
        *,
        groups: str,
    ) -> list[Row]:
        cells = []
        for spec in specs:
            call = {
                MetricAggregation.count: "COUNT(*)",
                MetricAggregation.sum: f"SUM({spec.column})",
                MetricAggregation.count_distinct: f"COUNT(DISTINCT {spec.column})",
            }[spec.aggregation]
            matching = f"FILTER (WHERE {spec.filter_sql or '1'})"
            cells.append(f"IIF(COUNT(*) {matching} = 0, NULL, {call} {matching})")
        positions = ", ".join(str(n + 1) for n in range(1 + groups.count(", ") // 2))
        rows = self._query(
            f"SELECT strftime('%Y-%m-%dT%H:00:00', ts){groups}, {', '.join(cells)} "
            f"FROM ({base_query}) WHERE ts >= ? AND ts < ? GROUP BY {positions}",
            time_from,
            time_to,
        )
        return [(datetime.fromisoformat(str(bucket)), *rest) for bucket, *rest in rows]

    def _query(self, sql: str, time_from: datetime, time_to: datetime) -> list[Row]:
        bounds = [moment.strftime("%Y-%m-%d %H:%M:%S") for moment in (time_from, time_to)]
        try:
            return self._db.execute(sql, bounds).fetchall()
        except sqlite3.Error as exc:
            raise _BadStatement(str(exc)) from exc


@pytest.fixture(autouse=True)
def _clock() -> Iterator[None]:
    with frozen_clock(_NOW):
        yield


def _seed(session: Session) -> dict[str, uuid.UUID]:
    """The five metrics, last collected to 11:00 (``orders``: 10:00), by name."""
    project = make_project(session, name="Shop", slug="shop")
    source = make_source(session, name="Warehouse")
    make_scan(session, project, source)
    fact_table = FactTable(
        id=uuid.uuid4(),
        project_id=project.id,
        name="orders",
        display_name="Orders",
        data_source_id=source.id,
        sql="SELECT ts, country, user_id, amount FROM orders",
        timestamp_column="ts",
        columns=[
            {"name": "ts", "type": "timestamp"},
            {"name": "country", "type": "string"},
            {"name": "user_id", "type": "string"},
            {"name": "amount", "type": "number"},
        ],
    )
    session.add(fact_table)
    session.flush()
    table = {"fact_table_id": str(fact_table.id)}
    revenue: dict[str, Any] = {
        "aggregation": MetricAggregation.sum,
        "config": {"measure_column": "amount"},
    }
    metrics: dict[str, dict[str, Any]] = {
        "revenue": {**revenue, "breakdown_columns": ["country"], "breakdown_values_limit": 2},
        "orders": {
            "aggregation": MetricAggregation.count,
            "breakdown_columns": ["country"],
            "last_collection_window_to": datetime(2026, 1, 14, 10, tzinfo=UTC),
        },
        "german_revenue": {
            "aggregation": MetricAggregation.sum,
            "config": {"measure_column": "amount", "filter_sql": "country = 'DE'"},
        },
        "revenue_per_buyer": {
            "composition": MetricComposition.ratio,
            "config": {
                "numerator": {**table, "aggregation": "sum", "measure_column": "amount"},
                "denominator": {
                    **table,
                    "aggregation": "count_distinct",
                    "distinct_column": "user_id",
                },
            },
            "breakdown_columns": ["country"],
        },
        "refunds": {
            "aggregation": MetricAggregation.count,
            "config": {"filter_sql": "is_refund = 1"},
        },
    }
    ids = {}
    for name, columns in metrics.items():
        definition = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name=name,
            display_name=name,
            **{
                "kind": MetricKind.fact,
                "composition": MetricComposition.single,
                "fact_table_id": fact_table.id,
                "interval": ScanInterval.h1,
                "status": MetricStatus.active,
                "last_collection_window_to": datetime(2026, 1, 14, 11, tzinfo=UTC),
                **columns,
            },
        )
        session.add(definition)
        session.flush()
        ids[name] = definition.id
    session.add_all(
        MetricValue(
            id=uuid.uuid4(),
            metric_definition_id=ids[name],
            bucket=datetime(2026, 1, 14, 10, tzinfo=UTC),
            value=1,
        )
        for name in ("revenue", "refunds")
    )
    session.commit()
    return ids


def test_fact_batch(sync_session_factory: sessionmaker[Session]) -> None:
    with sync_session_factory() as session:
        ids = _seed(session)
        before = snapshot(session)
    warehouse = _SqliteWarehouse()
    set_adapter_factory(lambda _source: warehouse)

    totals = collect_fact_metrics_batch.run([str(metric_id) for metric_id in ids.values()])

    assert totals == {
        "metrics": 5,
        "collected": 4,
        "errors": 1,
        "values": 3 + 4 + 2 + 3,
        "breakdown_values": 5 + 7 + 6,
    }
    names = {metric_id: name for name, metric_id in ids.items()}
    values: dict[str, dict[int, float]] = {name: {} for name in ids}
    breakdowns: dict[str, dict[tuple[int, str], float]] = {name: {} for name in ids}
    with sync_session_factory() as session:
        for value in session.scalars(select(MetricValue)):
            values[names[value.metric_definition_id]][value.bucket.hour] = value.value
        for part in session.scalars(select(MetricValueBreakdown)):
            assert part.is_other == (part.breakdown_value == "Other")
            series = breakdowns[names[part.metric_definition_id]]
            series[part.bucket.hour, part.breakdown_value] = part.value
        after = snapshot(session)
    assert values == _EXPECTED_VALUES
    assert breakdowns == _EXPECTED_BREAKDOWNS
    check_golden("fact_batch", written(before, after))
