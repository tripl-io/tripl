"""No collection task leaves a metric marked ``running`` once it has ended.

The dispatcher marks a metric ``running`` before the task starts, and that marker
blocks every later collection until it goes stale. So a task that is cut short, or
that finds the metric no longer active, has to settle the marker itself.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.domain_enums import MetricAggregation, MetricStatus, ScanInterval
from tripl.models.metric_definition import MetricDefinition
from tripl.tests.test_fact_metric_batched_collector import (
    B10,
    _BatchAdapter,
    _make_single_metric,
    _patch,
    _seed_fact_table,
    _seed_project_and_ds,
)
from tripl.worker.exceptions import SoftTimeLimitExceeded
from tripl.worker.tasks.metrics import metric_collect

RUNNING = metric_collect.COLLECTION_STATUS_RUNNING
SUCCESS = metric_collect.COLLECTION_STATUS_SUCCESS
ERROR = metric_collect.COLLECTION_STATUS_ERROR


@pytest.fixture
def session_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'marker.db'}")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


class _InterruptedAdapter(_BatchAdapter):
    """Raises the soft limit ONCE, on the ``at_call``-th call of ``method``.

    Once, because the supervisor sends its signal once: a collector that swallows
    it carries on as if nothing had happened. ``first_error`` fails the calls of
    ``method`` before that one.
    """

    def __init__(
        self, method: str, at_call: int = 1, first_error: Exception | None = None, **kwargs: Any
    ) -> None:
        super().__init__(**kwargs)
        self._target = (method, at_call)
        self._first_error = first_error
        self.calls: Counter[str] = Counter()
        self.interrupted = False
        self.calls_after_interrupt = 0

    def _tick(self, method: str) -> None:
        self.calls_after_interrupt += self.interrupted
        self.calls[method] += 1
        if method != self._target[0]:
            return
        if self.calls[method] == self._target[1]:
            self.interrupted = True
            raise SoftTimeLimitExceeded("soft time limit exceeded")
        if self.calls[method] < self._target[1] and self._first_error is not None:
            raise self._first_error

    def test_connection(self) -> bool:
        self._tick("connect")
        return super().test_connection()

    def get_columns(self, base_query: str) -> Any:
        self._tick("columns")
        return super().get_columns(base_query)

    def get_time_bucketed_multi_aggregate(self, *args: Any, **kwargs: Any) -> Any:
        self._tick("scan")
        return super().get_time_bucketed_multi_aggregate(*args, **kwargs)

    def get_time_bucketed_multi_aggregate_breakdown(self, *args: Any, **kwargs: Any) -> Any:
        self._tick("breakdown")
        return super().get_time_bucketed_multi_aggregate_breakdown(*args, **kwargs)


def _seed_running_batch(
    session_factory: sessionmaker[Session],
) -> tuple[list[uuid.UUID], dict[Any, Any]]:
    """Two 15m metrics sharing one scan, then a 1h metric in the next interval group."""
    aggregations: list[tuple[MetricAggregation, dict[str, object], ScanInterval]] = [
        (MetricAggregation.count, {}, ScanInterval.m15),
        (MetricAggregation.sum, {"measure_column": "amount"}, ScanInterval.m15),
        (MetricAggregation.count, {}, ScanInterval.h1),
    ]
    with session_factory() as session:
        project, data_source = _seed_project_and_ds(session)
        fact_table = _seed_fact_table(session, project, data_source)
        definitions = []
        for aggregation, config, interval in aggregations:
            definition = _make_single_metric(
                session,
                project,
                fact_table,
                aggregation=aggregation,
                config=config,
                breakdown_columns=["country"],
            )
            definition.interval = interval
            definition.last_collection_status = RUNNING
            definitions.append(definition)
        session.commit()
        spec_values = {
            (fact_table.sql, MetricAggregation.count, None, None): {B10: 3.0},
            (fact_table.sql, MetricAggregation.sum, "amount", None): {B10: 12.5},
        }
        return [definition.id for definition in definitions], spec_values


def _statuses(session_factory: sessionmaker[Session], ids: list[uuid.UUID]) -> list[str | None]:
    with session_factory() as session:
        definitions = [session.get(MetricDefinition, metric_id) for metric_id in ids]
        return [d.last_collection_status for d in definitions if d is not None]


@pytest.mark.parametrize(
    ("method", "at_call", "first_error"),
    [
        pytest.param("connect", 1, None, id="planning-connect"),
        pytest.param("columns", 1, None, id="planning-columns"),
        pytest.param("columns", 2, None, id="scan-columns"),
        pytest.param("scan", 1, None, id="scan"),
        pytest.param("scan", 2, ValueError("bad aggregate"), id="rescan-per-aggregate"),
        pytest.param("breakdown", 1, None, id="breakdown-scan"),
    ],
)
def test_the_soft_time_limit_stops_the_batch_and_errors_every_metric(
    session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
    method: str,
    at_call: int,
    first_error: Exception | None,
) -> None:
    ids, spec_values = _seed_running_batch(session_factory)
    adapter = _InterruptedAdapter(method, at_call, first_error, spec_values=spec_values)
    _patch(monkeypatch, session_factory, adapter)

    with pytest.raises(SoftTimeLimitExceeded):
        metric_collect.collect_fact_metrics_batch.run([str(metric_id) for metric_id in ids])

    assert adapter.calls_after_interrupt == 0
    assert _statuses(session_factory, ids) == [ERROR, ERROR, ERROR]


def test_the_soft_time_limit_during_assembly_keeps_the_committed_metric(
    session_factory: sessionmaker[Session], monkeypatch: MonkeyPatch
) -> None:
    ids, spec_values = _seed_running_batch(session_factory)
    _patch(monkeypatch, session_factory, _BatchAdapter(spec_values=spec_values))
    upsert = metric_collect._upsert_metric_values_rows
    calls = 0

    def _interrupted_upsert(*args: Any, **kwargs: Any) -> int:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise SoftTimeLimitExceeded("soft time limit exceeded")
        return upsert(*args, **kwargs)

    monkeypatch.setattr(metric_collect, "_upsert_metric_values_rows", _interrupted_upsert)

    with pytest.raises(SoftTimeLimitExceeded):
        metric_collect.collect_fact_metrics_batch.run([str(metric_id) for metric_id in ids])

    assert calls == 2
    *first_group, next_group = _statuses(session_factory, ids)
    assert sorted(first_group, key=str) == [ERROR, SUCCESS]
    assert next_group == ERROR


def test_any_failure_that_aborts_the_batch_errors_the_unfinished_metrics(
    session_factory: sessionmaker[Session], monkeypatch: MonkeyPatch
) -> None:
    ids, spec_values = _seed_running_batch(session_factory)
    _patch(monkeypatch, session_factory, _BatchAdapter(spec_values=spec_values))

    def _broken_chunks(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no chunks")

    monkeypatch.setattr(metric_collect, "_iter_window_chunks", _broken_chunks)

    with pytest.raises(RuntimeError):
        metric_collect.collect_fact_metrics_batch.run([str(metric_id) for metric_id in ids])

    assert _statuses(session_factory, ids) == [ERROR, ERROR, ERROR]


@pytest.mark.parametrize("task", ["single", "batch"])
@pytest.mark.parametrize("status", [s for s in MetricStatus if s is not MetricStatus.active])
@pytest.mark.parametrize(
    ("marker", "expected"), [(RUNNING, None), (ERROR, ERROR), (SUCCESS, SUCCESS), (None, None)]
)
def test_a_metric_skipped_as_not_active_is_released(
    session_factory: sessionmaker[Session],
    monkeypatch: MonkeyPatch,
    task: str,
    status: MetricStatus,
    marker: str | None,
    expected: str | None,
) -> None:
    ids, spec_values = _seed_running_batch(session_factory)
    skipped, *others = ids
    with session_factory() as session:
        definition = session.get(MetricDefinition, skipped)
        assert definition is not None
        definition.status = status
        definition.last_collection_status = marker
        session.commit()
    _patch(monkeypatch, session_factory, _BatchAdapter(spec_values=spec_values))

    if task == "single":
        metric_collect.collect_metric_definitions.run(str(skipped))
        assert _statuses(session_factory, ids) == [expected, RUNNING, RUNNING]
        return

    metric_collect.collect_fact_metrics_batch.run([str(skipped)])
    assert _statuses(session_factory, [skipped]) == [expected]
    metric_collect.collect_fact_metrics_batch.run([str(metric_id) for metric_id in ids])
    assert _statuses(session_factory, [skipped]) == [expected]
    assert _statuses(session_factory, others) == [SUCCESS, SUCCESS]
