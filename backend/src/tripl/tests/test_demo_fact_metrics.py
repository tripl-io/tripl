"""Demo provisioning collects fact metrics as the scheduler does, in one batch.

The batch records a failed metric and goes on, so the demo has to turn a recorded
failure into a failed build.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.adapters.registry import set_adapter_factory
from tripl.models.domain_enums import MetricAggregation, MetricComposition, MetricKind
from tripl.models.metric_definition import MetricDefinition
from tripl.services.demo.pipeline import _collect_metrics
from tripl.tests._fact_metrics import (
    WINDOW_FROM,
    WINDOW_TO,
    _make_single_metric,
    _seed_fact_table,
    _seed_project_and_ds,
    _values_for,
)
from tripl.tests._fake_warehouse import FakeWarehouse
from tripl.worker.tasks.metrics import metric_collect

WINDOW = (WINDOW_FROM, WINDOW_TO)


@pytest.fixture
def warehouse() -> FakeWarehouse:
    # One cell per distinct aggregate, in planning order: sum(amount), then count().
    adapter = FakeWarehouse(
        columns={"ts": "DateTime", "amount": "Float64"},
        multi_aggregate_rows=[(WINDOW_FROM, 12.0, 4.0)],
    )
    set_adapter_factory(lambda ds: adapter)
    return adapter


def _seed(session: Session, broken: frozenset[str] = frozenset()) -> dict[str, uuid.UUID]:
    """A single metric and a ratio; a ``broken`` one reads a column that is gone."""
    project, data_source = _seed_project_and_ds(session)
    table = _seed_fact_table(session, project, data_source)
    single, ratio = ("gone" if kind in broken else "amount" for kind in ("single", "ratio"))
    table_id = str(table.id)
    metrics = {
        "single": _make_single_metric(
            session,
            project,
            table,
            aggregation=MetricAggregation.sum,
            config={"measure_column": single},
        ),
        "ratio": _make_single_metric(
            session,
            project,
            table,
            aggregation=MetricAggregation.sum,
            config={
                "numerator": {
                    "fact_table_id": table_id,
                    "aggregation": "sum",
                    "measure_column": ratio,
                },
                "denominator": {"fact_table_id": table_id, "aggregation": "count"},
            },
        ),
    }
    metrics["ratio"].composition = MetricComposition.ratio
    session.commit()
    return {kind: metric.id for kind, metric in metrics.items()}


def test_the_demo_reads_its_fact_metrics_in_one_shared_scan(
    sync_session_factory: sessionmaker[Session], warehouse: FakeWarehouse
) -> None:
    with sync_session_factory() as session:
        ids = _seed(session)
        _collect_metrics(session, list(ids.values()), kinds=None, window=WINDOW)

        assert _values_for(session, ids["single"]) == {(WINDOW_FROM, 12.0)}
        assert _values_for(session, ids["ratio"]) == {(WINDOW_FROM, 3.0)}
    assert len(warehouse.calls_to("get_time_bucketed_multi_aggregate")) == 1


@pytest.mark.parametrize("broken", [{"single"}, {"ratio"}, {"single", "ratio"}])
def test_a_failed_fact_metric_fails_the_demo_build(
    sync_session_factory: sessionmaker[Session], warehouse: FakeWarehouse, broken: set[str]
) -> None:
    with sync_session_factory() as session:
        ids = _seed(session, frozenset(broken))
        names = {
            kind: metric.name
            for kind, metric_id in ids.items()
            if (metric := session.get(MetricDefinition, metric_id)) is not None
        }

        with pytest.raises(RuntimeError, match="gone") as raised:
            _collect_metrics(session, list(ids.values()), kinds=None, window=WINDOW)

    assert {kind for kind, name in names.items() if name in str(raised.value)} == broken


def test_only_the_asked_kinds_are_collected(
    sync_session_factory: sessionmaker[Session], warehouse: FakeWarehouse
) -> None:
    with sync_session_factory() as session:
        ids = _seed(session)
        _collect_metrics(
            session, list(ids.values()), kinds={MetricKind.event_composition}, window=WINDOW
        )
    assert warehouse.calls == []


def test_the_single_metric_task_has_no_fact_collector(
    sync_session_factory: sessionmaker[Session], warehouse: FakeWarehouse
) -> None:
    """Fact metrics have one collection path; the other task must refuse them."""
    with sync_session_factory() as session:
        ids = _seed(session)
    for metric_id in ids.values():
        with pytest.raises(NotImplementedError, match="fact"):
            metric_collect.collect_metric_definitions.run(str(metric_id))
    assert warehouse.calls == []
