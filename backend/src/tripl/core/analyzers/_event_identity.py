"""Shared scan-identity indexing, adoption, and race-safe insert for ``Event``.

Enforces ``uq_event_scan_identity`` ``(event_type_id, source_name)`` across
``generate_events`` and ``merge_existing_events_for_group_rules``. Note that
lazy adoption UPDATEs flush outside the insert savepoint, so a concurrent
writer claiming a NULL row's name fails that run and resolves on the next run.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from tripl.models.event import Event

logger = logging.getLogger(__name__)


def scan_identity_winner_order() -> tuple[ColumnElement[Any], ...]:
    """Return the ORDER BY under which one NULL-identity row adopts a contested name.

    Prefers most recent ``last_seen_at`` (NULLs last), then earliest
    ``created_at``, then lowest ``id`` so adoption is deterministic.
    """
    return (
        Event.last_seen_at.desc().nullslast(),
        Event.created_at.asc(),
        Event.id.asc(),
    )


def index_events_by_identity(events: Sequence[Event]) -> dict[str, Event]:
    """Map ``source_name`` to ``Event``, adopting ``name`` for unclaimed NULL rows.

    The caller must load ``events`` in ``scan_identity_winner_order``: the first NULL
    row with a name adopts it. Rows that have a ``source_name`` register first, so
    adoption never takes an identity another row holds, which would violate
    ``uq_event_scan_identity``. A NULL row whose name is taken stays NULL and is left
    out of the map.
    """
    by_identity: dict[str, Event] = {}
    for event in events:
        if event.source_name:
            by_identity.setdefault(event.source_name, event)
    for event in events:
        if event.source_name or event.name in by_identity:
            continue
        # Legacy / API-created rows: adopt the current name as the identity
        # once, so subsequent scans match on it instead of re-creating duplicates.
        event.source_name = event.name
        by_identity[event.name] = event
    return by_identity


def insert_event_claiming_identity(session: Session, event: Event) -> tuple[Event, bool]:
    """Insert ``event`` inside a SAVEPOINT; on identity collision return ``(holder, False)``.

    Keep the first flush above the ``try``: ``begin_nested()`` also flushes, and an
    error in the caller's pending rows would be handled as this collision. The key
    fields are copied first because the rollback expunges ``event``. An
    ``IntegrityError`` without a matching holder is re-raised.
    """
    event_type_id = event.event_type_id
    source_name = event.source_name
    session.flush()
    try:
        with session.begin_nested():
            session.add(event)
            session.flush()
    except IntegrityError:
        holder = session.execute(
            select(Event).where(
                Event.event_type_id == event_type_id,
                Event.source_name == source_name,
            )
        ).scalar_one_or_none()
        if holder is None:
            # Not this constraint: nothing holds the identity we lost to.
            raise
        logger.info(
            "Event identity claimed concurrently; routing to the holder",
            extra={
                "event_type_id": str(event_type_id),
                "source_name": source_name,
                "holder_id": str(holder.id),
            },
        )
        return holder, False
    return event, True
