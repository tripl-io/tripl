"""Detection reads one scope type's series in batches, not one query per series."""

import contextlib
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy import event as sa_event
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.analyzers.anomaly_detector import (
    SCOPE_EVENT,
    SCOPE_EVENT_TYPE,
    SCOPE_PROJECT_TOTAL,
)
from tripl.core.bucketing import to_utc
from tripl.models import Base
from tripl.models.data_source import DataSource
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_breakdown_anomaly import MetricBreakdownAnomaly
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.worker.tasks.metrics import detect

_HOUR = timedelta(hours=1)
_BUCKETS = 60
_WINDOW = 10
_BASE = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - _HOUR * _BUCKETS
_EVAL_START = _BASE + _HOUR * (_BUCKETS - _WINDOW)
_EVAL_END = _BASE + _HOUR * _BUCKETS
_PLATFORMS = ("android", "ios")


@pytest.fixture
def session(tmp_path: Path) -> Iterator[Session]:
    engine = create_engine(f"sqlite:///{tmp_path / 'series.db'}")
    Base.metadata.create_all(engine)
    try:
        with sessionmaker(engine, expire_on_commit=False)() as opened:
            yield opened
    finally:
        engine.dispose()


def _spike_offset(index: int) -> int:
    return _BUCKETS - _WINDOW + index % 8


def _seed(session: Session, events: int) -> tuple[ScanConfig, list[uuid.UUID]]:
    """``events`` events, each its own event type, with one spike at its own bucket."""
    project = Project(id=uuid.uuid4(), name="P", slug=f"p-{uuid.uuid4().hex[:8]}", description="")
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
    config = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=source.id,
        project_id=project.id,
        name="Scan",
        base_query="SELECT time, event_name FROM events",
        time_column="time",
        platform_column="platform",
        interval="1h",
    )
    session.add_all(
        [
            project,
            source,
            config,
            ProjectAnomalySettings(
                project_id=project.id,
                anomaly_detection_enabled=True,
                detect_project_total=True,
                detect_event_types=True,
                detect_events=True,
                detect_metrics=False,
                detect_platform_breakdowns=True,
                sigma_threshold=3.0,
                min_expected_count=10,
                baseline_window_buckets=14,
                min_history_buckets=14,
            ),
        ]
    )
    session.flush()
    event_ids: list[uuid.UUID] = []
    for index in range(events):
        event_type = EventType(
            id=uuid.uuid4(),
            project_id=project.id,
            name=f"type{index}",
            display_name=f"Type {index}",
            description="",
        )
        session.add(event_type)
        session.flush()
        event = Event(
            id=uuid.uuid4(),
            project_id=project.id,
            event_type_id=event_type.id,
            name=f"event{index}",
            description="",
            status="implemented",
        )
        session.add(event)
        session.flush()
        event_ids.append(event.id)
        for offset in range(_BUCKETS):
            per_platform = 1000 if offset == _spike_offset(index) else 100 + offset % 3
            for owner in ({"event_id": event.id}, {"event_type_id": event_type.id}):
                bucket = _BASE + _HOUR * offset
                session.add(
                    EventMetric(
                        id=uuid.uuid4(),
                        scan_config_id=config.id,
                        bucket=bucket,
                        count=per_platform * len(_PLATFORMS),
                        **owner,
                    )
                )
                session.add_all(
                    EventMetricBreakdown(
                        id=uuid.uuid4(),
                        scan_config_id=config.id,
                        bucket=bucket,
                        breakdown_column="platform",
                        breakdown_value=platform,
                        is_other=False,
                        count=per_platform,
                        **owner,
                    )
                    for platform in _PLATFORMS
                )
    session.commit()
    return config, event_ids


@contextlib.contextmanager
def _series_reads(session: Session) -> Iterator[list[str]]:
    """The SELECTs over the stored series tables issued inside the block."""
    seen: list[str] = []

    def record(_c: object, _cur: object, sql: str, *_: object) -> None:
        if sql.startswith("SELECT") and "FROM event_metric" in sql:
            seen.append(sql)

    engine = session.get_bind()
    sa_event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        sa_event.remove(engine, "before_cursor_execute", record)


def _detect(session: Session, config: ScanConfig) -> None:
    for recalculate in (
        detect._recalculate_metric_anomalies,
        detect._recalculate_metric_breakdown_anomalies,
    ):
        recalculate(session, config, evaluation_start=_EVAL_START, evaluation_end=_EVAL_END)
    session.commit()


def test_the_number_of_history_queries_does_not_grow_with_the_series(session: Session) -> None:
    counts = []
    for events in (1, 6):
        config, _ = _seed(session, events)
        with _series_reads(session) as reads:
            _detect(session, config)
        counts.append(len(reads))

    assert counts[0] == counts[1]


def _stored(session: Session, config: ScanConfig) -> list[tuple[object, ...]]:
    volume = session.scalars(
        select(MetricAnomaly).where(MetricAnomaly.scan_config_id == config.id)
    ).all()
    breakdown = session.scalars(
        select(MetricBreakdownAnomaly).where(MetricBreakdownAnomaly.scan_config_id == config.id)
    ).all()
    return sorted(
        [
            (r.scope_type, r.scope_ref, "", "", to_utc(r.bucket), r.direction, r.z_score)
            for r in volume
        ]
        + [
            (
                r.scope_type,
                r.scope_ref,
                r.breakdown_value,
                str(r.kind),
                to_utc(r.bucket),
                r.direction,
                r.z_score,
            )
            for r in breakdown
        ]
    )


def test_every_series_keeps_its_own_points_at_any_batch_size(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, event_ids = _seed(session, 5)
    results = []
    for size in (1, 2, 50):
        monkeypatch.setattr(detect, "_SERIES_BATCH", size)
        _detect(session, config)
        results.append(_stored(session, config))

    assert results[0] == results[1] == results[2]
    spikes = {
        (row[1], row[2], row[4])
        for row in results[0]
        if row[0] == SCOPE_EVENT and row[5] == "spike"
    }
    for index, event_id in enumerate(event_ids):
        bucket = _BASE + _HOUR * _spike_offset(index)
        for value in ("", *_PLATFORMS):
            assert (str(event_id), value, bucket) in spikes


@pytest.mark.parametrize("scope_type", [SCOPE_PROJECT_TOTAL, SCOPE_EVENT_TYPE, SCOPE_EVENT])
def test_a_breakdown_value_named_like_the_other_bucket_stays_its_own_series(
    session: Session, scope_type: str
) -> None:
    config, event_ids = _seed(session, 1)
    event = session.get(Event, event_ids[0])
    assert event is not None
    owner = {"event_id": event.id} if scope_type == SCOPE_EVENT else {}
    owner = owner or {"event_type_id": event.event_type_id}
    session.add_all(
        EventMetricBreakdown(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            bucket=_BASE,
            breakdown_column="country",
            breakdown_value="Other",
            is_other=is_other,
            count=count,
            **owner,
        )
        for is_other, count in ((False, 3), (True, 40))
    )
    session.commit()
    ref = {
        SCOPE_PROJECT_TOTAL: str(config.id),
        SCOPE_EVENT_TYPE: str(event.event_type_id),
        SCOPE_EVENT: str(event.id),
    }[scope_type]
    keys = [(ref, "country", "Other", False), (ref, "country", "Other", True)]

    series = detect._load_breakdown_scope_points(
        session,
        scan_config_id=config.id,
        scope_type=scope_type,
        keys=keys,
        history_from=_BASE,
        time_to=_EVAL_END,
    )

    assert {key: [p.count for p in points] for key, points in series.items()} == {
        keys[0]: [3],
        keys[1]: [40],
    }


@pytest.mark.parametrize(("columns", "expected"), [([], False), (["country"], True)])
def test_the_event_breakdown_gate_reads_no_stored_series(
    session: Session, columns: list[str], expected: bool
) -> None:
    config, event_ids = _seed(session, 1)
    foreign, foreign_ids = _seed(session, 1)
    for event_id, value in ((event_ids[0], columns), (foreign_ids[0], ["country"])):
        event = session.get(Event, event_id)
        assert event is not None
        event.metric_breakdown_columns = value
    config.platform_column = None
    session.commit()

    with _series_reads(session) as reads:
        found = detect._project_has_event_breakdown_columns(session, config.project_id)

    assert found is expected
    assert reads == []
