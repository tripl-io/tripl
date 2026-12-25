"""The alert sparkline draws every interval of its window, empty ones as zero."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

import tripl.worker.app  # noqa: F401
from tripl.anomaly_context import SPARKLINE_WIDTH, load_recent_metric_points
from tripl.core.intervals import INTERVALS
from tripl.models.base import Base
from tripl.models.data_source import DataSource
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig

_UNTIL = datetime(2026, 8, 3, tzinfo=UTC)
_SCOPES = ("project_total", "event_type", "event")


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(engine, expire_on_commit=False)()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def _points(
    session: Session, scope_type: str, interval: str | None, counts_by_steps_back: dict[int, int]
) -> list[int]:
    project = Project(id=uuid.uuid4(), name="P", slug="spark", description="")
    source = DataSource(
        id=uuid.uuid4(),
        name="wh",
        db_type="clickhouse",
        host="h",
        port=9000,
        database_name="d",
        username="u",
        password_encrypted="x",
    )
    session.add_all([project, source])
    session.flush()
    config = ScanConfig(
        id=uuid.uuid4(),
        project_id=project.id,
        data_source_id=source.id,
        name="scan",
        base_query="SELECT 1",
        interval=interval,
    )
    event_type = EventType(
        id=uuid.uuid4(), project_id=project.id, name="pv", display_name="PV", description=""
    )
    session.add_all([config, event_type])
    session.flush()
    event = Event(
        id=uuid.uuid4(),
        project_id=project.id,
        event_type_id=event_type.id,
        name="e",
        description="",
    )
    session.add(event)
    session.flush()

    delta = INTERVALS[interval or "1h"].delta
    for steps_back, count in counts_by_steps_back.items():
        session.add(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_id=event.id if scope_type == "event" else None,
                event_type_id=event_type.id,
                bucket=_UNTIL - steps_back * delta,
                count=count,
            )
        )
    session.flush()
    ref = {"project_total": config.id, "event_type": event_type.id, "event": event.id}
    return load_recent_metric_points(
        session,
        scan_config_id=config.id,
        scope_type=scope_type,
        scope_ref=str(ref[scope_type]),
        until=_UNTIL,
    )


@pytest.mark.parametrize("scope_type", _SCOPES)
@pytest.mark.parametrize("interval", sorted(INTERVALS))
def test_empty_intervals_are_zero(session: Session, scope_type: str, interval: str) -> None:
    # Rows 30, 5 and 3 intervals back; nothing since, and nothing 4 back.
    points = _points(session, scope_type, interval, {30: 9, 5: 7, 3: 6})

    expected = [0] * SPARKLINE_WIDTH
    expected[-6] = 7
    expected[-4] = 6
    assert points == expected


@pytest.mark.parametrize("scope_type", _SCOPES)
def test_a_series_quiet_for_the_whole_window_is_all_zeros(
    session: Session, scope_type: str
) -> None:
    assert _points(session, scope_type, "1h", {40: 9}) == [0] * SPARKLINE_WIDTH


@pytest.mark.parametrize("scope_type", _SCOPES)
def test_nothing_is_drawn_before_the_first_stored_bucket(session: Session, scope_type: str) -> None:
    assert _points(session, scope_type, "1h", {2: 4}) == [4, 0, 0]


@pytest.mark.parametrize("scope_type", _SCOPES)
def test_a_scope_without_rows_has_no_series(session: Session, scope_type: str) -> None:
    assert _points(session, scope_type, "1h", {}) == []


@pytest.mark.parametrize("scope_type", _SCOPES)
def test_a_scan_without_an_interval_keeps_the_stored_counts(
    session: Session, scope_type: str
) -> None:
    assert _points(session, scope_type, None, {30: 9, 3: 6}) == [9, 6]
