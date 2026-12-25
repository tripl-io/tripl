"""A warehouse a fact batch cannot open is tried once, and its client is closed."""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest
from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import MetricAggregation
from tripl.models.metric_definition import MetricDefinition
from tripl.tests.test_fact_metric_batched_collector import (
    B10,
    _BatchAdapter,
    _make_single_metric,
    _patch,
    _seed_fact_table,
    _seed_project_and_ds,
)
from tripl.worker.tasks.metrics import metric_collect


@pytest.fixture
def session_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'unreachable.db'}")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


class _UnreachableAdapter(_BatchAdapter):
    closed = 0

    def test_connection(self) -> bool:
        raise ConnectionRefusedError("connection refused")

    def close(self) -> None:
        self.closed += 1


@pytest.mark.parametrize("failing_step", ["build", "probe"])
def test_an_unreachable_source_is_opened_once_for_all_its_metrics(
    session_factory: sessionmaker[Session], monkeypatch: MonkeyPatch, failing_step: str
) -> None:
    with session_factory() as session:
        dead_project, dead_source = _seed_project_and_ds(session)
        # Two fact tables: the source is what is down, not one table of it.
        dead_ids = [
            _make_single_metric(
                session, dead_project, table, aggregation=MetricAggregation.count, config={}
            ).id
            for table in (
                _seed_fact_table(session, dead_project, dead_source),
                _seed_fact_table(session, dead_project, dead_source),
            )
            for _ in range(2)
        ]
        live_project, live_source = _seed_project_and_ds(session)
        live_table = _seed_fact_table(session, live_project, live_source)
        live_id = _make_single_metric(
            session, live_project, live_table, aggregation=MetricAggregation.count, config={}
        ).id
        dead_source_id, live_sql = dead_source.id, live_table.sql

    live = _BatchAdapter(spec_values={(live_sql, MetricAggregation.count, None, None): {B10: 3.0}})
    dead = _UnreachableAdapter(spec_values={})
    _patch(monkeypatch, session_factory, live)
    opened: Counter[uuid.UUID] = Counter()

    def _build(data_source: DataSource) -> _BatchAdapter:
        opened[data_source.id] += 1
        if data_source.id != dead_source_id:
            return live
        if failing_step == "build":
            raise ConnectionRefusedError("connection refused")
        return dead

    monkeypatch.setattr(metric_collect, "_build_adapter", _build)

    result = metric_collect.collect_fact_metrics_batch.run(
        [str(metric_id) for metric_id in [*dead_ids, live_id]]
    )

    assert opened[dead_source_id] == 1
    assert dead.closed == (1 if failing_step == "probe" else 0)
    assert (result["collected"], result["errors"]) == (1, 4)
    with session_factory() as session:
        for metric_id in dead_ids:
            definition = session.get(MetricDefinition, metric_id)
            assert definition is not None
            assert "could not connect" in (definition.last_collection_error or "")
