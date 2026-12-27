"""Sync a project's public holidays into UTC-day ``PlannedEvent`` rows.

When ``ProjectAnomalySettings.holiday_country`` is set, public holidays from the
``holidays`` package become project-wide ``source = 'holiday'`` planned events
spanning UTC calendar days (matching UTC warehouse buckets), so holiday dips and
surges are drawn but not alerted on. :func:`sync_project_holidays` keeps last,
current, and next year in sync idempotently and retags anomalies on change.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from functools import cache

import holidays
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from tripl.models.planned_event import PLANNED_EVENT_SOURCE_HOLIDAY, PlannedEvent
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.services.signals.anomaly_lock import lock_project_anomalies
from tripl.services.signals.planned_event_service import retag_planned_anomalies


@cache
def supported_countries() -> tuple[str, ...]:
    """Every ISO 3166-1 alpha-2 code the ``holidays`` package has a calendar for."""
    return tuple(sorted(code for code in holidays.list_supported_countries() if len(code) == 2))


def is_supported_country(code: str) -> bool:
    return code in supported_countries()


def holidays_for(country: str, years: range) -> dict[date, str]:
    """Return ``{day: name}`` for ``country``'s public holidays in ``years``.

    Forces ``language="en_US"`` so holiday names do not depend on host locale.
    The ``holidays`` package combines multiple holidays on one date into a
    single entry.
    """
    calendar = holidays.country_holidays(country, years=list(years), language="en_US")
    return dict(sorted(calendar.items()))


def _years_around(today: date) -> range:
    return range(today.year - 1, today.year + 2)


def _day_start(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=UTC)


def _description(country: str | None) -> str:
    return f"Public holiday ({country}), from the project's holiday calendar."


def sync_project_holidays(
    session: Session, project_id: uuid.UUID, *, today: date | None = None
) -> bool:
    """Bring the project's holiday rows in line with its country; True when they changed.

    Flushes, does not commit. Retags the project's anomalies when anything
    changed, since a holiday window added or removed moves what is expected.
    """
    lock_project_anomalies(session, project_id)
    country = session.scalar(
        select(ProjectAnomalySettings.holiday_country).where(
            ProjectAnomalySettings.project_id == project_id
        )
    )
    wanted: dict[datetime, str] = {}
    if country and is_supported_country(country):
        years = _years_around(today or datetime.now(UTC).date())
        for day, name in holidays_for(country, years).items():
            wanted[_day_start(day)] = name[:200]

    existing = list(
        session.scalars(
            select(PlannedEvent).where(
                PlannedEvent.project_id == project_id,
                PlannedEvent.source == PLANNED_EVENT_SOURCE_HOLIDAY,
            )
        )
    )
    description = _description(country)
    stale = [
        row.id
        for row in existing
        if wanted.get(row.starts_at) != row.label or row.description != description
    ]
    kept = {row.starts_at for row in existing if row.id not in stale}
    missing = {start: name for start, name in wanted.items() if start not in kept}
    if not stale and not missing:
        return False

    if stale:
        session.execute(
            delete(PlannedEvent)
            .where(PlannedEvent.id.in_(stale))
            .execution_options(synchronize_session=False)
        )
    for start, name in sorted(missing.items()):
        session.add(
            PlannedEvent(
                project_id=project_id,
                label=name,
                description=description,
                starts_at=start,
                ends_at=start + timedelta(days=1),
                direction=None,
                scope_type=None,
                scope_ref=None,
                source=PLANNED_EVENT_SOURCE_HOLIDAY,
            )
        )
    session.flush()
    retag_planned_anomalies(session, project_id)
    return True


def projects_with_a_calendar(session: Session) -> list[uuid.UUID]:
    """Projects the nightly run refreshes: a country set, or holiday rows left over."""
    with_country = select(ProjectAnomalySettings.project_id).where(
        ProjectAnomalySettings.holiday_country.is_not(None)
    )
    with_rows = select(PlannedEvent.project_id).where(
        PlannedEvent.source == PLANNED_EVENT_SOURCE_HOLIDAY
    )
    return sorted(set(session.scalars(with_country)) | set(session.scalars(with_rows)))
