from __future__ import annotations

import logging
import uuid
from datetime import datetime

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.orm import Session

from tripl.core.id_chunks import chunked
from tripl.jobs.catalog import COMMENT_SEEN_IN_DATA
from tripl.jobs.queue import enqueue_in_tx_sync
from tripl.models.event import Event, EventStatus
from tripl.models.event_change import EVENT_CHANGE_SOURCE_SCAN, create_event_change
from tripl.models.event_field_value import EventFieldValue
from tripl.models.field_definition import FieldDefinition
from tripl.models.implementation_ticket import ImplementationTicket
from tripl.models.plan_branch import BranchKind, PlanBranch

logger = logging.getLogger(__name__)

# The statuses first data promotes to ``live``, by lifecycle rank. Keep ``draft`` and
# ``in_review`` out: ``in_review`` is the scan's review queue, and a draft seen in
# data must be shown to a person, not skipped past review.
AUTO_LIVE_FROM: tuple[EventStatus, ...] = (EventStatus.ready_for_dev, EventStatus.implemented)

# Stay below PostgreSQL/psycopg's 65535 bind parameters per statement. The sighting
# UPDATE spends 5 per event (two CASE key/value pairs plus the IN entry). Repeated
# CASE rendering shares the same named binds. ``core.bulk_rows.MAX_BIND_PARAMS`` is
# lower because it also respects SQLite's 32766 limit.
_MAX_BIND_PARAMS = 60000
_MAX_EVENTS_PER_BUMP = _MAX_BIND_PARAMS // 5


def _bump_event_last_seen(
    session: Session,
    *,
    event_agg: dict[tuple[uuid.UUID, uuid.UUID, datetime], int],
) -> None:
    """Update ``Event.last_seen_at`` / ``first_seen_at`` and run auto-live promotion.

    ``last_seen_at`` only moves forward and ``first_seen_at`` only back, so replays
    are safe. Main-branch events in ``AUTO_LIVE_FROM`` with a non-blank value for every
    required field become ``live``. Runs once per replay chunk, so keep all SQL batched.
    """
    if not event_agg:
        return

    latest_by_event: dict[uuid.UUID, datetime] = {}
    earliest_by_event: dict[uuid.UUID, datetime] = {}
    for (_scan_config_id, event_id, bucket), count in event_agg.items():
        if count <= 0:
            continue
        current = latest_by_event.get(event_id)
        if current is None or bucket > current:
            latest_by_event[event_id] = bucket
        first = earliest_by_event.get(event_id)
        if first is None or bucket < first:
            earliest_by_event[event_id] = bucket

    for batch in chunked(list(latest_by_event.items()), _MAX_EVENTS_PER_BUMP):
        # The IN list is required: without it, rows outside the batch get NULL
        # CASE results and match IS NULL. Update both sighting columns in one
        # statement, each guarded independently. synchronize_session=False skips
        # identity-map sync because Event is not re-read in this session.
        batch_ids = [event_id for event_id, _bucket in batch]
        latest_case = case(dict(batch), value=Event.id)
        earliest_case = case(
            {event_id: earliest_by_event[event_id] for event_id in batch_ids}, value=Event.id
        )
        moves_last = (Event.last_seen_at.is_(None)) | (Event.last_seen_at < latest_case)
        moves_first = (Event.first_seen_at.is_(None)) | (Event.first_seen_at > earliest_case)
        session.execute(
            update(Event)
            .where(Event.id.in_(batch_ids), moves_last | moves_first)
            # Pin updated_at to itself so TimestampMixin.onupdate does not make
            # the activity rail re-announce every live event on each tick.
            .values(
                last_seen_at=case((moves_last, latest_case), else_=Event.last_seen_at),
                first_seen_at=case((moves_first, earliest_case), else_=Event.first_seen_at),
                updated_at=Event.updated_at,
            )
            .execution_options(synchronize_session=False)
        )

    _promote_seen_events(session, latest_by_event, earliest_by_event)


def _events_missing_required_values(session: Session, event_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """Return ``event_ids`` lacking a non-blank value for any required field.

    Both missing ``EventFieldValue`` rows and whitespace-only values count as
    absent. Runs one SELECT per batch.
    """
    missing: set[uuid.UUID] = set()
    for batch_ids in chunked(event_ids, _MAX_EVENTS_PER_BUMP):
        rows = session.execute(
            select(Event.id)
            .join(
                FieldDefinition,
                and_(
                    FieldDefinition.event_type_id == Event.event_type_id,
                    FieldDefinition.is_required.is_(True),
                ),
            )
            .outerjoin(
                EventFieldValue,
                and_(
                    EventFieldValue.event_id == Event.id,
                    EventFieldValue.field_definition_id == FieldDefinition.id,
                ),
            )
            .where(
                Event.id.in_(batch_ids),
                or_(
                    EventFieldValue.id.is_(None),
                    func.coalesce(func.trim(EventFieldValue.value), "") == "",
                ),
            )
            .distinct()
        ).scalars()
        missing.update(rows)
    return missing


def _promote_seen_events(
    session: Session,
    latest_by_event: dict[uuid.UUID, datetime],
    earliest_by_event: dict[uuid.UUID, datetime],
) -> None:
    """AUTO-LIVE: promote the waiting main-branch events that data just reached."""
    # Collected per previous status so the promotion costs one UPDATE per
    # status present rather than one per event.
    waiting: list[tuple[uuid.UUID, uuid.UUID, EventStatus]] = []
    for batch_ids in chunked(list(latest_by_event.keys()), _MAX_EVENTS_PER_BUMP):
        rows = session.execute(
            select(Event.id, Event.project_id, Event.status)
            # Main only: the transition is a data fact about the live plan. A
            # working branch's copy follows when the branch is updated from main.
            # ``PlanBranch.project_id`` is part of the join for the reason
            # ``activity_service._event_items`` gives.
            .join(
                PlanBranch,
                (PlanBranch.id == Event.branch_id) & (PlanBranch.project_id == Event.project_id),
            )
            .where(
                Event.id.in_(batch_ids),
                Event.status.in_(AUTO_LIVE_FROM),
                PlanBranch.kind == BranchKind.main.value,
            )
        ).all()
        waiting.extend((eid, project_id, EventStatus(status)) for eid, project_id, status in rows)
    if not waiting:
        return

    incomplete = _events_missing_required_values(session, [eid for eid, _p, _s in waiting])
    by_previous: dict[EventStatus, list[uuid.UUID]] = {}
    promoted: dict[uuid.UUID, uuid.UUID] = {}
    for eid, project_id, previous in waiting:
        if eid in incomplete:
            continue
        by_previous.setdefault(previous, []).append(eid)
        promoted[eid] = project_id
        session.add(
            create_event_change(
                event_id=eid,
                user_id=None,
                field="status",
                old_value=previous,
                new_value=EventStatus.live,
                source=EVENT_CHANGE_SOURCE_SCAN,
            )
        )

    for previous, promoted_ids in by_previous.items():
        # Update per previous status so ``Event.status == previous`` prevents
        # promoting a row whose status changed concurrently under a stale
        # ``old_value``. Pin ``updated_at`` so the activity rail shows the scan
        # EventChange row rather than an anonymous row update.
        for batch_ids in chunked(promoted_ids, _MAX_EVENTS_PER_BUMP):
            session.execute(
                update(Event)
                .where(Event.id.in_(batch_ids), Event.status == previous)
                .values(status=EventStatus.live, updated_at=Event.updated_at)
                .execution_options(synchronize_session=False)
            )

    if promoted:
        _queue_seen_in_data_comments(session, promoted, earliest_by_event, latest_by_event)


def _queue_seen_in_data_comments(
    session: Session,
    promoted: dict[uuid.UUID, uuid.UUID],
    earliest_by_event: dict[uuid.UUID, datetime],
    latest_by_event: dict[uuid.UUID, datetime],
) -> None:
    """Queue one "seen in data" comment per implementation ticket covering a promotion.

    Matches only tickets with ``external_key`` set (matched in Python because
    ``ImplementationTicket.event_ids`` is JSON). Enqueues in this transaction so
    a rolled-back promotion never posts to an external tracker.
    """
    tickets = session.execute(
        select(ImplementationTicket.id, ImplementationTicket.event_ids).where(
            ImplementationTicket.project_id.in_(set(promoted.values())),
            ImplementationTicket.external_key.is_not(None),
        )
    ).all()
    promoted_keys = {str(eid): eid for eid in promoted}
    pending: list[tuple[str, list[str], str]] = []
    for ticket_id, event_ids in tickets:
        covered = [key for key in (event_ids or []) if key in promoted_keys]
        if not covered:
            continue
        seen_at = min(
            earliest_by_event.get(promoted_keys[key], latest_by_event[promoted_keys[key]])
            for key in covered
        )
        pending.append((str(ticket_id), covered, seen_at.isoformat()))
    if not pending:
        return

    for tid_str, covered_keys, seen_iso in pending:
        try:
            with session.begin_nested():
                enqueue_in_tx_sync(session, COMMENT_SEEN_IN_DATA, tid_str, covered_keys, seen_iso)
        except Exception:
            logger.exception("Failed to queue seen-in-data comment for ticket %s", tid_str)
