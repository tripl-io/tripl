"""Golden run of the breakdown anomaly recalculation over a fixed set of series."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from tripl.models.event import Event
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.event_type import EventType
from tripl.models.metric_breakdown_anomaly import MetricBreakdownAnomaly
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.tests._factories import make_project, make_scan, make_source
from tripl.tests._golden import check_golden, frozen_clock, snapshot, written
from tripl.worker.tasks.metrics import detect

_FIRST = datetime(2026, 1, 14, tzinfo=UTC)
_HOURS = 12
_EVALUATED_FROM = _FIRST + timedelta(hours=10)
_END = _FIRST + timedelta(hours=_HOURS)

# Counts at 10:00 and 11:00 by (event, country); every earlier hour holds 100.
# ``Search`` never moves, so an anomaly in the event type or the total is Login's.
_LAST_HOURS = {
    ("Login", "DE"): (100, 400),
    ("Login", "FR"): (0, 0),
    ("Login", "US"): (100, 100),
    ("Search", "DE"): (100, 100),
    ("Search", "FR"): (100, 100),
    ("Search", "US"): (100, 100),
}


@pytest.fixture(autouse=True)
def _clock() -> Iterator[None]:
    with frozen_clock(_END + timedelta(minutes=30)):
        yield


def _seed(session: Session) -> ScanConfig:
    project = make_project(session, name="Shop", slug="shop")
    config = make_scan(
        session,
        project,
        make_source(session, name="Warehouse"),
        metric_breakdown_columns=["country"],
    )
    session.add(ProjectAnomalySettings(project_id=project.id, anomaly_detection_enabled=True))
    event_type = EventType(
        id=uuid.uuid4(), project_id=project.id, name="app", display_name="App", description=""
    )
    session.add(event_type)
    session.flush()
    events = {
        name: Event(
            id=uuid.uuid4(),
            project_id=project.id,
            event_type_id=event_type.id,
            name=name,
            description="",
        )
        for name in ("Login", "Search")
    }
    session.add_all(events.values())
    session.flush()

    def add(hour: int, country: str, count: int, **owner: uuid.UUID) -> None:
        session.add(
            EventMetricBreakdown(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                bucket=_FIRST + timedelta(hours=hour),
                breakdown_column="country",
                breakdown_value=country,
                count=count,
                **owner,
            )
        )

    for hour in range(_HOURS):
        by_country: dict[str, int] = {}
        for (name, country), last in _LAST_HOURS.items():
            count = last[hour - 10] if hour >= 10 else 100
            by_country[country] = by_country.get(country, 0) + count
            # A collection stores no row for an hour without traffic.
            if count:
                add(hour, country, count, event_id=events[name].id)
        for country, count in by_country.items():
            add(hour, country, count, event_type_id=event_type.id)
    # What an earlier run found: one the recalculated window replaces, one before it.
    session.add_all(
        MetricBreakdownAnomaly(
            id=uuid.uuid4(),
            scan_config_id=config.id,
            scope_type="event",
            scope_ref=str(events["Search"].id),
            event_id=events["Search"].id,
            bucket=_FIRST + timedelta(hours=hour),
            breakdown_column="country",
            breakdown_value="DE",
            actual_count=1,
            expected_count=100,
            stddev=1,
            z_score=-99,
            direction="drop",
        )
        for hour in (9, 10)
    )
    session.commit()
    return config


def _written_anomalies(session: Session, *, hold_drops: bool) -> tuple[int, int, dict[str, object]]:
    """``(detected, held, changes)`` of one recalculation."""
    config = _seed(session)
    before = snapshot(session)
    held: list[int] = []
    detected = detect._recalculate_metric_breakdown_anomalies(
        session,
        config,
        evaluation_start=_EVALUATED_FROM,
        evaluation_end=_END,
        covered_buckets={_FIRST + timedelta(hours=hour) for hour in range(_HOURS)},
        hold_drops=hold_drops,
        held=held,
    )
    session.commit()
    return detected, sum(held), dict(written(before, snapshot(session)))


@pytest.mark.parametrize("hold_drops", [False, True])
def test_breakdown_recalculation(sync_session: Session, hold_drops: bool) -> None:
    detected, held, changes = _written_anomalies(sync_session, hold_drops=hold_drops)

    check_golden(
        f"breakdown_anomalies_{'drops_held' if hold_drops else 'all'}",
        {"detected": detected, "held": held, "changes": changes},
    )
