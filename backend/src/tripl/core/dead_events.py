"""Canonical SQLAlchemy predicate for dead events (implemented or live, no recent data).

Shared by ``reconciliation_service.list_dead_events`` (async) and
``worker.tasks.alerts_messages`` (sync) so the Reconciliation page and weekly plan
digest always agree. Callers add project and branch scope.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final

from sqlalchemy import and_, or_
from sqlalchemy.sql.elements import ColumnElement

from tripl.models.event import Event, EventStatus

#: Days without data before an implemented or live event counts as dead.
DEAD_EVENT_DAYS: Final = 30

_DEAD_CANDIDATE_STATUSES: Final = (EventStatus.implemented.value, EventStatus.live.value)


def dead_event_clause(cutoff: datetime) -> ColumnElement[bool]:
    """Implemented or live events with no data since ``cutoff``.

    Events seen before ``cutoff`` are dead regardless of ``created_at``. The
    ``created_at < cutoff`` grace applies only when ``last_seen_at`` is NULL so
    freshly authored events do not trigger immediately.
    """
    return and_(
        Event.status.in_(_DEAD_CANDIDATE_STATUSES),
        or_(
            and_(Event.last_seen_at.is_(None), Event.created_at < cutoff),
            Event.last_seen_at < cutoff,
        ),
    )
