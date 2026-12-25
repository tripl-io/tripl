"""A limited fact breakdown keeps the top values of the rows the metric reads.

The values that stay explicit are ranked over the metric's own row filter (for a
ratio, over the rows either operand reads), in the batched collector and in the
per-metric one alike, so a segment's main values never disappear into ``Other``
because another segment of the fact table is larger.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.synthetic import SyntheticAdapter
from tripl.models import Base
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
    ScanInterval,
)
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value_breakdown import MetricValueBreakdown
from tripl.tests.test_fact_metric_batched_collector import _seed_fact_table, _seed_project_and_ds
from tripl.worker.tasks.metrics import metric_collect
from tripl.worker.tasks.metrics._fact_conditions import _breakdown_population_filter

BUCKET = datetime(2026, 1, 1, 10, tzinfo=UTC)
WINDOW = (BUCKET, datetime(2026, 1, 1, 11, tzinfo=UTC))
COMPLETED = "status = 'completed'"
REFUNDED = "status = 'refunded'"

# Orders per (status, country). "US" leads the whole table and no segment of it.
ORDERS = {
    ("pending", "US"): 9,
    ("pending", "DE"): 4,
    ("completed", "JP"): 3,
    ("completed", "FR"): 1,
    ("completed", "US"): 1,
    ("refunded", "FR"): 1,
    ("refunded", "JP"): 1,
}


class _OrdersWarehouse(SyntheticAdapter):
    """The synthetic engine over ``ORDERS``; counts its breakdown scans."""

    def __init__(self) -> None:
        super().__init__(anchor=BUCKET, history_days=1)
        self.breakdown_scans = 0

    def _rows_for_table(self, *args: Any, **kwargs: Any) -> list[dict[str, object]]:
        return [
            {
                "created_at": BUCKET,
                "amount": 1.0,
                "currency": "USD",
                "user_id": "u1",
                "country": country,
                "status": status,
            }
            for (status, country), count in ORDERS.items()
            for _ in range(count)
        ]

    def get_time_bucketed_multi_aggregate_breakdown(self, *args: Any, **kwargs: Any) -> Any:
        self.breakdown_scans += 1
        return super().get_time_bucketed_multi_aggregate_breakdown(*args, **kwargs)


@pytest.fixture
def session_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'population.db'}")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


@pytest.fixture
def warehouse(session_factory: sessionmaker[Session], monkeypatch: MonkeyPatch) -> _OrdersWarehouse:
    adapter = _OrdersWarehouse()
    monkeypatch.setattr(metric_collect, "_get_sync_session", session_factory)
    monkeypatch.setattr(metric_collect, "_build_adapter", lambda ds: adapter)
    monkeypatch.setattr(metric_collect, "_resolve_value_window", lambda *a, **k: WINDOW)
    return adapter


def _seed_metrics(
    session_factory: sessionmaker[Session],
    operands: list[tuple[str | None, ...]],
    *,
    values_limit: int | None,
) -> list[str]:
    """One count metric per entry: a single filter, or a (numerator, denominator) pair."""
    with session_factory() as session:
        project, data_source = _seed_project_and_ds(session)
        fact_table = _seed_fact_table(session, project, data_source, sql="SELECT * FROM orders")
        fact_table.timestamp_column = "created_at"
        ids = []
        for filters in operands:
            configs: list[dict[str, object]] = [
                {} if row_filter is None else {"filter_sql": row_filter} for row_filter in filters
            ]
            ratio = len(filters) == 2
            definition = MetricDefinition(
                id=uuid.uuid4(),
                project_id=project.id,
                name=f"orders-{uuid.uuid4().hex[:6]}",
                display_name="Orders",
                kind=MetricKind.fact,
                composition=MetricComposition.ratio if ratio else MetricComposition.single,
                aggregation=MetricAggregation.count,
                fact_table_id=fact_table.id,
                config=(
                    {
                        name: {
                            "fact_table_id": str(fact_table.id),
                            "aggregation": "count",
                            **config,
                        }
                        for name, config in zip(("numerator", "denominator"), configs, strict=True)
                    }
                    if ratio
                    else configs[0]
                ),
                interval=ScanInterval.h1,
                status=MetricStatus.active,
                breakdown_columns=["country"],
                breakdown_values_limit=values_limit,
            )
            session.add(definition)
            ids.append(str(definition.id))
        session.commit()
    return ids


@pytest.mark.parametrize("collector", ["batched", "per-metric"])
@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        pytest.param((COMPLETED,), {("JP", False): 3.0, ("Other", True): 2.0}, id="single"),
        pytest.param((None,), {("US", False): 10.0, ("Other", True): 10.0}, id="single-unfiltered"),
        pytest.param(
            # Ranked over completed + refunded: JP 4, FR 2, US 1.
            (COMPLETED, REFUNDED),
            {("JP", False): 3.0, ("Other", True): 2.0},
            id="ratio-two-filters",
        ),
        pytest.param(
            (COMPLETED, COMPLETED),
            {("JP", False): 1.0, ("Other", True): 1.0},
            id="ratio-same-filter",
        ),
        pytest.param(
            # An operand without a filter reads the whole table, where US leads.
            (COMPLETED, None),
            {("US", False): 0.1, ("Other", True): 0.4},
            id="ratio-unfiltered-denominator",
        ),
    ],
)
def test_the_top_values_are_ranked_over_the_rows_the_metric_reads(
    session_factory: sessionmaker[Session],
    warehouse: _OrdersWarehouse,
    collector: str,
    filters: tuple[str | None, ...],
    expected: dict[tuple[str, bool], float],
) -> None:
    [metric_id] = _seed_metrics(session_factory, [filters], values_limit=2)

    if collector == "batched":
        metric_collect.collect_fact_metrics_batch.run([metric_id])
    else:
        metric_collect.collect_metric_definitions.run(metric_id)

    with session_factory() as session:
        rows = session.scalars(select(MetricValueBreakdown)).all()
        assert {(row.breakdown_value, row.is_other): row.value for row in rows} == expected


@pytest.mark.parametrize(
    ("operands", "values_limit", "scans"),
    [
        ([(COMPLETED,), (REFUNDED,), (None,)], None, 1),
        ([(COMPLETED,), (COMPLETED,), (COMPLETED, COMPLETED)], 2, 1),
        ([(COMPLETED,), (REFUNDED,), (None,)], 2, 3),
    ],
    ids=["unlimited", "limited-same-rows", "limited-different-rows"],
)
def test_a_breakdown_scan_is_shared_only_by_metrics_that_rank_the_same_rows(
    session_factory: sessionmaker[Session],
    warehouse: _OrdersWarehouse,
    operands: list[tuple[str | None, ...]],
    values_limit: int | None,
    scans: int,
) -> None:
    metric_ids = _seed_metrics(session_factory, operands, values_limit=values_limit)

    result = metric_collect.collect_fact_metrics_batch.run(metric_ids)

    assert (result["collected"], result["errors"]) == (3, 0)
    assert warehouse.breakdown_scans == scans


@pytest.mark.parametrize(
    ("filters", "values_limit", "expected"),
    [
        (("a",), 5, "a"),
        (("a", "a"), 5, "a"),
        (("a", "b"), 5, "(a) OR (b)"),
        (("a", None), 5, None),
        ((None, "b"), 5, None),
        ((None,), 5, None),
        (("a", "b"), None, None),
    ],
)
def test_population_filter(
    filters: tuple[str | None, ...], values_limit: int | None, expected: str | None
) -> None:
    assert _breakdown_population_filter(filters, values_limit=values_limit) == expected
