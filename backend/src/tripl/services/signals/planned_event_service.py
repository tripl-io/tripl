"""Planned events: windows where expected metric moves are tagged and suppressed.

A planned event names a window, optional direction, and optional series;
matching ``MetricAnomaly`` rows are tagged via ``planned_event_id`` so they
draw muted on charts but are excluded from alerts, notifications, open signals,
and badges. :func:`retag_planned_anomalies` recomputes tags idempotently for
the whole project after detection or planned-event writes.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl.core.bucketing import to_utc
from tripl.models.domain_enums import MetricScopeType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.planned_event import PLANNED_EVENT_SOURCE_HOLIDAY, PlannedEvent
from tripl.models.scan_config import ScanConfig
from tripl.services.projects.project_lookup import resolve_project_id
from tripl.services.signals.anomaly_lock import lock_project_anomalies_for_request

NOT_FOUND_DETAIL = "Planned event not found"


def retag_planned_anomalies(session: Session, project_id: uuid.UUID) -> int:
    """Recompute ``planned_event_id`` for the project's anomalies and return how many are tagged.

    Does not commit. The first event by ``(starts_at, created_at, id)`` wins an overlap.
    The window is ``[starts_at, ends_at)``. A NULL direction or a NULL scope matches any.
    Metric anomalies have no scan and are matched by ``scope_ref``. Their ids are read
    into Python because UUID text differs between PostgreSQL and SQLite.
    """
    project_events = select(PlannedEvent.id).where(PlannedEvent.project_id == project_id)
    session.execute(
        update(MetricAnomaly)
        .where(MetricAnomaly.planned_event_id.in_(project_events))
        .values(planned_event_id=None)
        .execution_options(synchronize_session=False)
    )
    events = list(
        session.scalars(
            select(PlannedEvent)
            .where(PlannedEvent.project_id == project_id)
            .order_by(PlannedEvent.starts_at, PlannedEvent.created_at, PlannedEvent.id)
        )
    )
    if not events:
        return 0

    metric_refs = [
        str(metric_id)
        for metric_id in session.scalars(
            select(MetricDefinition.id).where(MetricDefinition.project_id == project_id)
        )
    ]
    in_project = or_(
        MetricAnomaly.scan_config_id.in_(
            select(ScanConfig.id).where(ScanConfig.project_id == project_id)
        ),
        and_(
            MetricAnomaly.scan_config_id.is_(None),
            MetricAnomaly.scope_type == MetricScopeType.metric.value,
            MetricAnomaly.scope_ref.in_(metric_refs),
        ),
    )
    tagged = 0
    for event in events:
        conditions = [
            MetricAnomaly.planned_event_id.is_(None),
            MetricAnomaly.bucket >= event.starts_at,
            MetricAnomaly.bucket < event.ends_at,
            in_project,
        ]
        if event.direction is not None:
            conditions.append(MetricAnomaly.direction == event.direction)
        if event.scope_type is not None:
            conditions.append(MetricAnomaly.scope_type == event.scope_type)
            conditions.append(MetricAnomaly.scope_ref == event.scope_ref)
        result = session.execute(
            update(MetricAnomaly)
            .where(*conditions)
            .values(planned_event_id=event.id)
            .execution_options(synchronize_session=False)
        )
        tagged += result.rowcount or 0  # type: ignore[attr-defined]
    return tagged


def planned_event_for(
    events: Sequence[PlannedEvent],
    *,
    scope_type: str,
    scope_ref: str,
    bucket: datetime,
    direction: str,
) -> PlannedEvent | None:
    """Pure in-memory twin of :func:`retag_planned_anomalies` for detector dry runs.

    Matches ``[starts_at, ends_at)``, optional direction, and optional scope,
    breaking overlaps by ``(starts_at, created_at, id)``. Caller must pass only
    events belonging to the signal's project.
    """
    moment = to_utc(bucket)
    matching = [
        event
        for event in events
        if to_utc(event.starts_at) <= moment < to_utc(event.ends_at)
        and (event.direction is None or event.direction == direction)
        and (
            event.scope_type is None
            or (str(event.scope_type) == str(scope_type) and event.scope_ref == scope_ref)
        )
    ]
    if not matching:
        return None
    return min(matching, key=lambda event: (to_utc(event.starts_at), event.created_at, event.id))


async def _retag(session: AsyncSession, project_id: uuid.UUID) -> None:
    await session.run_sync(retag_planned_anomalies, project_id)


async def list_planned_events(
    session: AsyncSession,
    slug: str,
    *,
    scope_type: str | None = None,
    scope_ref: str | None = None,
    time_from: datetime | None = None,
    time_to: datetime | None = None,
) -> list[PlannedEvent]:
    """Planned events whose window touches ``[time_from, time_to]``, oldest first.

    Project-wide events (scope NULL) are always included; scoped ones only for
    the given (scope_type, scope_ref) pair when it is passed.
    """
    project_id = await resolve_project_id(session, slug)
    conditions = [PlannedEvent.project_id == project_id]
    if scope_type is not None and scope_ref is not None:
        conditions.append(
            or_(
                PlannedEvent.scope_type.is_(None),
                and_(PlannedEvent.scope_type == scope_type, PlannedEvent.scope_ref == scope_ref),
            )
        )
    if time_from is not None:
        conditions.append(PlannedEvent.ends_at > time_from)
    if time_to is not None:
        conditions.append(PlannedEvent.starts_at <= time_to)
    rows = await session.execute(
        select(PlannedEvent).where(*conditions).order_by(PlannedEvent.starts_at.asc())
    )
    return list(rows.scalars().all())


async def create_planned_event(
    session: AsyncSession,
    slug: str,
    *,
    label: str,
    description: str | None,
    starts_at: datetime,
    ends_at: datetime,
    direction: str | None,
    scope_type: str | None,
    scope_ref: str | None,
    user_id: uuid.UUID | None,
) -> PlannedEvent:
    project_id = await resolve_project_id(session, slug)
    await lock_project_anomalies_for_request(session, project_id)
    event = PlannedEvent(
        project_id=project_id,
        label=label.strip(),
        description=description.strip() or None if description else None,
        starts_at=starts_at,
        ends_at=ends_at,
        direction=direction,
        scope_type=scope_type,
        scope_ref=scope_ref,
        created_by_user_id=user_id,
    )
    session.add(event)
    await session.flush()
    await _retag(session, project_id)
    await session.commit()
    await session.refresh(event)
    return event


HOLIDAY_READ_ONLY_DETAIL = (
    "This planned event comes from the project's holiday calendar; change the calendar "
    "in the anomaly detection settings instead."
)


async def lock_planned_event(session: AsyncSession, slug: str, event_id: uuid.UUID) -> PlannedEvent:
    """Load an event for an edit or delete, holding the project's anomaly lock.

    The lock comes before the read, so the caller validates and changes the row
    that earlier writers left. Refuses a row the holiday calendar owns.
    """
    project_id = await resolve_project_id(session, slug)
    await lock_project_anomalies_for_request(session, project_id)
    event = await session.get(PlannedEvent, event_id, populate_existing=True)
    if event is None or event.project_id != project_id:
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)
    if event.source == PLANNED_EVENT_SOURCE_HOLIDAY:
        raise HTTPException(status_code=409, detail=HOLIDAY_READ_ONLY_DETAIL)
    return event


async def update_planned_event(
    session: AsyncSession, event: PlannedEvent, changes: Mapping[str, object]
) -> PlannedEvent:
    """Apply validated ``changes`` to an event from :func:`lock_planned_event` and retag."""
    for field, value in changes.items():
        if field == "label" and isinstance(value, str):
            value = value.strip()
        elif field == "description" and isinstance(value, str):
            value = value.strip() or None
        setattr(event, field, value)
    await session.flush()
    await _retag(session, event.project_id)
    await session.commit()
    await session.refresh(event)
    return event


async def delete_planned_event(session: AsyncSession, event: PlannedEvent) -> None:
    """Delete an event from :func:`lock_planned_event` and retag its project."""
    project_id = event.project_id
    await session.delete(event)
    await session.flush()
    # ``ON DELETE SET NULL`` already untagged its anomalies; the retag lets an
    # overlapping event pick them up.
    await _retag(session, project_id)
    await session.commit()
