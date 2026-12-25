"""An event_composition run reads only the event-metric buckets it composes.

The source series grows with retention, while a run composes at most two bounded
regions of it, so the row reads carry those regions' bounds and only a grouped
min/max looks at the whole history.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from _pytest.monkeypatch import MonkeyPatch
from sqlalchemy import Engine, create_engine, event, select
from sqlalchemy.orm import sessionmaker

from tripl.models import Base
from tripl.models.domain_enums import MetricComposition
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.tests.test_metric_collector_column_guards import (
    _b,
    _DistinctUserAdapter,
    _make_per_user_metric,
    _seed_numerator_metrics,
    _seed_project_and_ds,
    _seed_scan_config,
)
from tripl.worker.tasks.metrics import metric_collect

REGION_BUCKETS = 3


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    engine = create_engine(f"sqlite:///{tmp_path / 'bounded.db'}")
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.mark.parametrize("composition", list(MetricComposition))
def test_only_the_composed_regions_are_read(
    engine: Engine, monkeypatch: MonkeyPatch, composition: MetricComposition
) -> None:
    session_factory = sessionmaker(engine, expire_on_commit=False)
    numerator_id, denominator_id = uuid.uuid4(), uuid.uuid4()
    with session_factory() as session:
        project, data_source = _seed_project_and_ds(session)
        scan = _seed_scan_config(session, project, data_source)
        _, other_source = _seed_project_and_ds(session)
        denominator_only_scan = _seed_scan_config(session, project, other_source)
        # The denominator starts earlier and ends later than the numerator.
        _seed_numerator_metrics(session, scan, numerator_id, {_b(h): 100 for h in range(2, 11)})
        _seed_numerator_metrics(session, scan, denominator_id, {_b(h): 50 for h in range(12)})
        _seed_numerator_metrics(session, denominator_only_scan, denominator_id, {_b(0): 50})
        overrides: dict[str, Any] = {}
        if composition is MetricComposition.ratio:
            overrides["denominator_event_id"] = denominator_id
        definition = _make_per_user_metric(session, project, numerator_id, **overrides)
        definition.composition = composition
        session.commit()
        metric_id = definition.id

    monkeypatch.setattr(metric_collect, "_get_sync_session", session_factory)
    monkeypatch.setattr(metric_collect, "_build_adapter", lambda ds: _DistinctUserAdapter())
    monkeypatch.setattr(metric_collect, "EVENT_COMPOSITION_BACKFILL_BUCKETS", REGION_BUCKETS)

    row_reads: list[str] = []

    def _record(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        if "event_metrics.count" in statement:
            row_reads.append(statement)

    event.listen(engine, "before_cursor_execute", _record)

    metric_collect.collect_metric_definitions.run(str(metric_id))
    assert row_reads
    assert all("event_metrics.bucket >= ?" in statement for statement in row_reads)
    with session_factory() as session:
        stored = set(session.scalars(select(MetricValue.bucket)).all())
    head = 11 if composition is MetricComposition.ratio else 10
    first = head - REGION_BUCKETS
    assert stored == {_b(hour) for hour in range(first, head + 1)}

    # Later runs walk back to the oldest bucket of both operands together.
    for _ in range(4):
        metric_collect.collect_metric_definitions.run(str(metric_id))
    assert all("event_metrics.bucket >= ?" in statement for statement in row_reads)

    expected = {
        MetricComposition.single: {_b(hour): 100.0 for hour in range(2, 11)},
        MetricComposition.per_distinct_user: {_b(hour): 10.0 for hour in range(2, 11)},
        MetricComposition.ratio: {_b(h): 2.0 if 2 <= h <= 10 else 0.0 for h in range(12)},
    }[composition]
    with session_factory() as session:
        definition = session.get(MetricDefinition, metric_id)
        assert definition is not None
        assert definition.last_collection_status == metric_collect.COLLECTION_STATUS_SUCCESS
        rows = session.scalars(select(MetricValue)).all()
        assert {row.bucket: row.value for row in rows} == expected
        assert {row.scan_config_id for row in rows} == {scan.id}
