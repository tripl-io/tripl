"""Collecting a fact or SQL metric scores it, in a project that has no scan."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.domain_enums import MetricAggregation, MetricKind, MetricStatus, ScanInterval
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.tests.test_fact_metric_batched_collector import (
    B10,
    B10_UTC,
    B11,
    B11_UTC,
    _BatchAdapter,
    _make_single_metric,
    _patch,
    _seed_fact_table,
    _seed_project_and_ds,
    _values_for,
)
from tripl.tests.test_metric_collection import _SqlAdapter
from tripl.worker.exceptions import SoftTimeLimitExceeded
from tripl.worker.tasks.metrics import metric_collect

_KINDS = ["fact batch", "sql"]


@pytest.fixture
def factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'collection_scores.db'}")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


def _seed(factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, kind: str) -> uuid.UUID:
    """A metric with a flat history whose next collection brings a spike at 11:00."""
    with factory() as session:
        project, source = _seed_project_and_ds(session)
        adapter: _BatchAdapter | _SqlAdapter
        if kind == "sql":
            metric = MetricDefinition(
                id=uuid.uuid4(),
                project_id=project.id,
                name="sql-metric",
                display_name="Sessions",
                kind=MetricKind.sql,
                config={"metric_sql": "SELECT bucket_ts, value FROM t", "time_column": "bucket_ts"},
                data_source_id=source.id,
                interval=ScanInterval.h1,
                status=MetricStatus.active,
            )
            session.add(metric)
            adapter = _SqlAdapter(["bucket_ts", "value"], [(B10, 20), (B11, 400)])
        else:
            table = _seed_fact_table(session, project, source)
            metric = _make_single_metric(
                session, project, table, aggregation=MetricAggregation.count, config={}
            )
            adapter = _BatchAdapter(
                spec_values={
                    (table.sql, MetricAggregation.count, None, None): {B10: 20.0, B11: 400.0}
                }
            )
        session.add(
            ProjectAnomalySettings(
                project_id=project.id,
                anomaly_detection_enabled=True,
                sigma_threshold=3.0,
                min_expected_count=10,
            )
        )
        session.flush()
        session.add_all(
            MetricValue(
                id=uuid.uuid4(),
                metric_definition_id=metric.id,
                scan_config_id=None,
                bucket=B10_UTC - timedelta(hours=age),
                value=20.0,
            )
            for age in range(1, 60)
        )
        session.commit()
        _patch(monkeypatch, factory, adapter)  # type: ignore[arg-type]
        return metric.id


def _collect(kind: str, metric_id: uuid.UUID) -> None:
    if kind == "sql":
        metric_collect.collect_metric_definitions.run(str(metric_id))
    else:
        metric_collect.collect_fact_metrics_batch.run([str(metric_id)])


def _assert_collected(session: Session, metric_id: uuid.UUID) -> None:
    metric = session.get(MetricDefinition, metric_id)
    assert metric is not None
    assert (metric.last_collection_status, metric.last_collection_error) == ("success", None)
    assert {(B10_UTC, 20.0), (B11_UTC, 400.0)} <= _values_for(session, metric_id)


@pytest.mark.parametrize("kind", _KINDS)
def test_a_spike_is_an_anomaly_as_soon_as_it_is_collected(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    metric_id = _seed(factory, monkeypatch, kind)

    _collect(kind, metric_id)

    with factory() as session:
        _assert_collected(session, metric_id)
        [anomaly] = session.scalars(select(MetricAnomaly)).all()
        assert (anomaly.scope_type, anomaly.scope_ref) == ("metric", str(metric_id))
        assert (anomaly.bucket, anomaly.direction) == (B11_UTC, "spike")


@pytest.mark.parametrize("error", [RuntimeError("scorer"), SoftTimeLimitExceeded()])
@pytest.mark.parametrize("kind", _KINDS)
def test_a_failed_scoring_never_fails_the_collection(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, kind: str, error: Exception
) -> None:
    metric_id = _seed(factory, monkeypatch, kind)

    def _fail(*_args: object) -> int:
        raise error

    monkeypatch.setattr(metric_collect, "recalculate_collected_metric_anomalies", _fail)

    if isinstance(error, SoftTimeLimitExceeded):
        # The worker's time limit still ends the task.
        with pytest.raises(SoftTimeLimitExceeded):
            _collect(kind, metric_id)
    else:
        _collect(kind, metric_id)

    with factory() as session:
        _assert_collected(session, metric_id)
        assert session.scalars(select(MetricAnomaly)).all() == []
