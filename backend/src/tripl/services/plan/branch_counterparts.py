"""Pair branch events with their main-branch twins for read-through warehouse data.

Scans only write ``event_metrics``, ``last_seen_at`` and anomalies to main rows,
while a working branch holds deep copies with new ids. Pairing reads through to
the main row without writing back.

A branch copy pairs with its ``origin_id`` on main when that row still exists.
A branch-created event, or a copy whose origin was deleted on main, falls back
to matching by event type name and scan identity (``source_name`` or ``name``).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.orm.attributes import set_committed_value

from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.services.plan.plan_branch_lookup import ensure_main_branch_id


def has_live_origin(main_branch_id: uuid.UUID) -> ColumnElement[bool]:
    """Correlated EXISTS: the main row this ``Event`` was copied from is still there.

    Such a row is paired by ``origin_id`` alone; only one without it is paired by
    event type name and scan identity, the rule ``main_counterparts`` applies.
    """
    origin = aliased(Event)
    return (
        select(origin.id)
        .where(origin.id == Event.origin_id, origin.branch_id == main_branch_id)
        .correlate(Event)
        .exists()
    )


def _identity(event: Event) -> str:
    return event.source_name or event.name


async def main_counterparts(
    session: AsyncSession, *, project_id: uuid.UUID, events: Sequence[Event]
) -> dict[uuid.UUID, Event]:
    """Map each branch event id to its main-branch twin, omitting events without one.

    Events already on main are omitted. Runs at most five queries regardless of
    batch size, and one query when every event is already on main.
    """
    main_branch_id = await ensure_main_branch_id(session, project_id)
    branch_events = [ev for ev in events if ev.branch_id != main_branch_id]
    if not branch_events:
        return {}
    # Pair by origin_id first so duplicate (type, identity) rows on main stay distinct.
    out: dict[uuid.UUID, Event] = {}
    origin_ids = {ev.origin_id for ev in branch_events if ev.origin_id is not None}
    if origin_ids:
        origins = {
            row.id: row
            for row in (
                await session.execute(
                    select(Event).where(
                        Event.id.in_(origin_ids),
                        Event.branch_id == main_branch_id,
                    )
                )
            )
            .scalars()
            .all()
        }
        for ev in branch_events:
            origin = origins.get(ev.origin_id) if ev.origin_id is not None else None
            if origin is not None:
                out[ev.id] = origin
    branch_events = [ev for ev in branch_events if ev.id not in out]
    if not branch_events:
        return out
    type_names: dict[uuid.UUID, str] = {
        type_id: name
        for type_id, name in (
            await session.execute(
                select(EventType.id, EventType.name).where(
                    EventType.id.in_({ev.event_type_id for ev in branch_events})
                )
            )
        ).all()
    }
    main_type_by_name: dict[str, uuid.UUID] = {
        name: type_id
        for name, type_id in (
            await session.execute(
                select(EventType.name, EventType.id).where(
                    EventType.project_id == project_id,
                    EventType.branch_id == main_branch_id,
                    EventType.name.in_(set(type_names.values())),
                )
            )
        ).all()
    }
    if not main_type_by_name:
        return out
    identities = {_identity(ev) for ev in branch_events}
    main_rows = (
        (
            await session.execute(
                select(Event)
                .where(
                    Event.branch_id == main_branch_id,
                    Event.event_type_id.in_(set(main_type_by_name.values())),
                    or_(Event.source_name.in_(identities), Event.name.in_(identities)),
                )
                # Lowest id wins duplicate (type, identity) keys on main. Must stay in
                # sync with ``event_service._twin_reads_for_branch_rows`` so filters,
                # sorting and rendered ``last_seen_at`` all read the same main row.
                .order_by(Event.id.asc())
            )
        )
        .scalars()
        .all()
    )
    main_type_name = {type_id: name for name, type_id in main_type_by_name.items()}
    # Keep the first (lowest-id) row per key; a dict comprehension keeps the last.
    main_by_key: dict[tuple[str, str], Event] = {}
    for row in main_rows:
        main_by_key.setdefault((main_type_name[row.event_type_id], _identity(row)), row)
    for ev in branch_events:
        twin = main_by_key.get((type_names.get(ev.event_type_id, ""), _identity(ev)))
        if twin is not None:
            out[ev.id] = twin
    return out


async def attach_main_last_seen(
    session: AsyncSession, *, project_id: uuid.UUID, events: Sequence[Event]
) -> None:
    """Populate ``last_seen_at`` on branch copies from their main twins.

    Uses ``set_committed_value`` because callers like ``update_event`` load rows
    through the same read paths. Plain attribute assignment would mark the branch
    row dirty and flush the twin's timestamp on the next commit.
    """
    twins = await main_counterparts(session, project_id=project_id, events=events)
    for ev in events:
        twin = twins.get(ev.id)
        if twin is None or twin.last_seen_at is None:
            continue
        if ev.last_seen_at is None or twin.last_seen_at > ev.last_seen_at:
            set_committed_value(ev, "last_seen_at", twin.last_seen_at)


async def metrics_row_for(session: AsyncSession, *, project_id: uuid.UUID, event: Event) -> Event:
    """The row metrics are keyed on: the main twin for a branch copy, else itself."""
    twins = await main_counterparts(session, project_id=project_id, events=[event])
    return twins.get(event.id, event)
