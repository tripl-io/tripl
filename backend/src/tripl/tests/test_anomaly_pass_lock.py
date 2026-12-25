"""Anomaly passes of one project run one at a time.

Each pass ends by retagging the whole project's rows, so one that already holds
rows of its own must never meet another in the same state.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import create_engine, event, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.data_source import DataSource
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.scan_config import ScanConfig
from tripl.tests.test_alert_digest_concurrency_pg import _engine_or_skip
from tripl.tests.test_collected_metric_scoring import _NOW, _seed, _settled_end, _store
from tripl.worker.tasks.metrics import detect

_END = _settled_end("1h")


def _collected(session: Session, metric: MetricDefinition) -> None:
    detect.recalculate_collected_metric_anomalies(session, metric.id, now=_NOW)


def _scan(session: Session, metric: MetricDefinition) -> None:
    config = session.scalars(
        select(ScanConfig).where(ScanConfig.project_id == metric.project_id)
    ).one()
    detect._recalculate_metric_anomalies(
        session, config, evaluation_start=_END - timedelta(hours=30), evaluation_end=_END
    )


_PASSES = {"collected metric": _collected, "scan": _scan}


def _seed_project(session: Session, *, enabled: bool = True) -> MetricDefinition:
    metric = _seed(session, spike_at=_END - timedelta(hours=1), enabled=enabled)
    source = DataSource(
        id=uuid.uuid4(),
        name=f"DS {uuid.uuid4().hex[:8]}",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    session.add(source)
    session.flush()
    session.add(
        ScanConfig(
            id=uuid.uuid4(),
            project_id=metric.project_id,
            data_source_id=source.id,
            name="Hourly",
            base_query="SELECT * FROM events",
            time_column="time",
            interval="1h",
        )
    )
    session.commit()
    _store(session, metric, _END - timedelta(hours=3))
    return metric


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("run", _PASSES.values(), ids=_PASSES.keys())
def test_the_lock_comes_before_the_first_anomaly_write(
    monkeypatch: pytest.MonkeyPatch,
    run: Callable[[Session, MetricDefinition], None],
    enabled: bool,
) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    steps: list[object] = []
    with Session(engine, expire_on_commit=False) as session:
        metric = _seed_project(session, enabled=enabled)

        def _lock(_session: Session, project_id: uuid.UUID) -> None:
            steps.append(project_id)

        @event.listens_for(engine, "before_cursor_execute")
        def _record(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
            if not statement.lstrip().upper().startswith("SELECT"):
                steps.append(statement)

        monkeypatch.setattr(detect, "lock_project_anomalies", _lock)
        run(session, metric)
    engine.dispose()

    assert steps[0] == metric.project_id
    assert steps.count(metric.project_id) == 1
    assert any("metric_anomalies" in str(step) for step in steps[1:])


@pytest.mark.postgres
@pytest.mark.parametrize("run", _PASSES.values(), ids=_PASSES.keys())
def test_a_waiting_pass_holds_no_anomaly_row(
    run: Callable[[Session, MetricDefinition], None],
) -> None:
    engine = _engine_or_skip()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    try:
        with sessions() as seeding:
            metric = _seed_project(seeding)
        with sessions() as holder, sessions() as waiter:
            detect.lock_project_anomalies(holder, metric.project_id)
            # Another project's pass is not held up.
            waiter.execute(text("SET LOCAL lock_timeout = '200ms'"))
            detect.lock_project_anomalies(waiter, uuid.uuid4())
            # The holder has every row too, so a waiter that wrote before asking
            # for the lock would fail on its own DELETE instead.
            holder.execute(update(MetricAnomaly).values(planned_event_id=None))
            with pytest.raises(OperationalError) as refused:
                run(waiter, metric)
            assert getattr(refused.value.orig, "sqlstate", None) == "55P03"
            assert "pg_advisory_xact_lock" in str(refused.value.statement)
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
