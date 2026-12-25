"""Drops of an event-composition metric are held while a scan it reads is late."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import MetricComposition, MetricKind, MetricStatus
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.worker.tasks.metrics import detect

_HOUR = timedelta(hours=1)
_BUCKETS = 200
_END = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
_BASE = _END - _HOUR * _BUCKETS
_SPIKE_AT = _BUCKETS - 10
_DROP_AT = _BUCKETS - 3


@pytest.fixture
def session(tmp_path: Path) -> Iterator[Session]:
    engine = create_engine(f"sqlite:///{tmp_path / 'hold.db'}")
    Base.metadata.create_all(engine)
    try:
        with sessionmaker(engine, expire_on_commit=False)() as opened:
            yield opened
    finally:
        engine.dispose()


def _value(index: int) -> float:
    if index == _SPIKE_AT:
        return 400.0
    return 5.0 if index == _DROP_AT else 100.0 + index * 7 % 5


def _seed(session: Session) -> dict[str, ScanConfig]:
    """A project with two fresh hourly scans, ``running`` and ``other``."""
    project = Project(id=uuid.uuid4(), name="Hold", slug="hold", description="")
    source = DataSource(
        id=uuid.uuid4(),
        name="DS",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    settings = ProjectAnomalySettings(
        project_id=project.id,
        anomaly_detection_enabled=True,
        detect_metrics=True,
        sigma_threshold=3.0,
        min_expected_count=10,
        baseline_window_buckets=14,
        min_history_buckets=24,
    )
    session.add_all([project, source, settings])
    configs = {
        name: ScanConfig(
            id=uuid.uuid4(),
            data_source_id=source.id,
            project_id=project.id,
            name=name,
            base_query="SELECT time, event_name FROM events",
            time_column="time",
            interval="1h",
            last_event_at=_END - _HOUR,
            last_collection_at=datetime.now(UTC),
        )
        for name in ("running", "other")
    }
    session.add_all(configs.values())
    session.flush()
    session.add_all(
        ScanJob(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            status=ScanJobStatus.completed.value,
            created_at=datetime.now(UTC),
            result_summary={"time_from": _BASE.isoformat(), "time_to": _END.isoformat()},
        )
        for config in configs.values()
    )
    session.commit()
    return configs


def _add_metric(
    session: Session, project_id: uuid.UUID, sources: list[ScanConfig], kind: MetricKind
) -> str:
    metric = MetricDefinition(
        id=uuid.uuid4(),
        project_id=project_id,
        name="metric",
        display_name="Metric",
        kind=kind.value,
        composition=MetricComposition.single.value,
        aggregation="count" if kind == MetricKind.fact else None,
        config={},
        interval="1h" if kind == MetricKind.fact else None,
        status=MetricStatus.active.value,
        anomaly_detection_enabled=True,
    )
    session.add(metric)
    session.flush()
    source_ids = [source.id for source in sources] or [None]
    session.add_all(
        MetricValue(
            id=uuid.uuid4(),
            metric_definition_id=metric.id,
            scan_config_id=source_id,
            bucket=_BASE + _HOUR * index,
            value=_value(index) / len(source_ids),
        )
        for source_id in source_ids
        for index in range(_BUCKETS)
    )
    session.commit()
    return str(metric.id)


def _recalculate(session: Session, config: ScanConfig, *, hold: bool) -> int:
    held: list[int] = []
    detect._recalculate_metric_anomalies(
        session,
        config,
        evaluation_start=_END - _HOUR * 30,
        evaluation_end=_END,
        hold_drops=hold,
        held=held,
    )
    session.commit()
    return sum(held)


def _directions(session: Session, ref: str) -> set[str]:
    return {
        str(direction)
        for direction in session.scalars(
            select(MetricAnomaly.direction).where(MetricAnomaly.scope_ref == ref)
        )
    }


@pytest.mark.parametrize("sources", [["running"], ["other"], ["running", "other"], []])
@pytest.mark.parametrize("stalled", [None, "running", "other"])
@pytest.mark.parametrize("stale_fact", ["last_event_at", "last_collection_at"])
def test_drops_are_held_exactly_while_a_source_scan_is_late(
    session: Session, sources: list[str], stalled: str | None, stale_fact: str
) -> None:
    configs = _seed(session)
    running = configs["running"]
    kind = MetricKind.event_composition if sources else MetricKind.fact
    ref = _add_metric(session, running.project_id, [configs[name] for name in sources], kind)
    if stalled is not None:
        setattr(configs[stalled], stale_fact, _END - timedelta(hours=8))
        session.commit()

    held = _recalculate(session, running, hold=stalled == "running")

    if stalled in sources:
        assert _directions(session, ref) == {"spike"}
        assert held >= 1
    else:
        assert _directions(session, ref) == {"spike", "drop"}
        assert held == 0


def test_a_drop_stored_before_the_delay_survives_and_returns_nothing_new(
    session: Session,
) -> None:
    configs = _seed(session)
    running, other = configs["running"], configs["other"]
    ref = _add_metric(session, running.project_id, [other], MetricKind.event_composition)
    _recalculate(session, running, hold=False)
    before = _directions(session, ref)

    other.last_event_at = _END - timedelta(hours=8)
    session.commit()
    _recalculate(session, running, hold=False)

    assert before == {"spike", "drop"}
    assert _directions(session, ref) == before
