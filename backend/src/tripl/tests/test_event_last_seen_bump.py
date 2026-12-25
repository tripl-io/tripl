"""``bump_event_last_seen``: the timestamp only moves forward, and may promote an event."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.event import Event, EventStatus
from tripl.models.event_change import EventChange
from tripl.tests._metrics_world import _seed_anomaly_scan_state
from tripl.worker.tasks.metrics import collect as metrics_collect


def test_bump_event_last_seen_is_monotonic_and_ignores_zero(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session)
        event_id = event.id

        earlier = datetime(2026, 5, 1, 10, tzinfo=UTC)
        later = datetime(2026, 5, 1, 12, tzinfo=UTC)

        def _current_last_seen() -> datetime | None:
            session.expire_all()
            row = session.get(Event, event_id)
            assert row is not None
            value = row.last_seen_at
            # SQLite (test backend) drops tzinfo on read; normalize for compare.
            if value is not None and value.tzinfo is None:
                return value.replace(tzinfo=UTC)
            return value

        # First bump moves NULL → later.
        metrics_collect._bump_event_last_seen(
            session,
            event_agg={(config.id, event_id, later): 5},
        )
        session.commit()
        assert _current_last_seen() == later

        # A second bump with an EARLIER bucket must NOT rewind the column.
        metrics_collect._bump_event_last_seen(
            session,
            event_agg={(config.id, event_id, earlier): 5},
        )
        session.commit()
        assert _current_last_seen() == later

        # Zero-count buckets are ignored even if the bucket is newer.
        even_later = datetime(2026, 5, 2, 0, tzinfo=UTC)
        metrics_collect._bump_event_last_seen(
            session,
            event_agg={(config.id, event_id, even_later): 0},
        )
        session.commit()
        assert _current_last_seen() == later


def test_bump_event_last_seen_promotes_implemented_to_live(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """An 'implemented' event that receives fresh data is promoted to 'live'
    and an EventChange row (user_id=None) is written for the transition."""
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session)
        # _seed_anomaly_scan_state creates the event with status='implemented'
        assert event.status == "implemented"
        event_id = event.id
        bucket = datetime(2026, 5, 1, 12, tzinfo=UTC)

        metrics_collect._bump_event_last_seen(
            session,
            event_agg={(config.id, event_id, bucket): 7},
        )
        session.commit()

        session.expire_all()
        refreshed = session.get(Event, event_id)
        assert refreshed is not None
        assert refreshed.status == EventStatus.live

        changes = (
            session.execute(select(EventChange).where(EventChange.event_id == event_id))
            .scalars()
            .all()
        )
        assert len(changes) == 1
        assert changes[0].user_id is None
        assert changes[0].field == "status"
        assert changes[0].old_value == EventStatus.implemented
        assert changes[0].new_value == EventStatus.live


def test_bump_event_last_seen_does_not_duplicate_live_transition(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Bumping an already-'live' event must not write an extra EventChange row."""
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session)
        event_id = event.id
        bucket1 = datetime(2026, 5, 1, 12, tzinfo=UTC)
        bucket2 = datetime(2026, 5, 1, 13, tzinfo=UTC)

        # First bump: implemented → live + one EventChange row.
        metrics_collect._bump_event_last_seen(
            session,
            event_agg={(config.id, event_id, bucket1): 5},
        )
        session.commit()

        # Second bump on the same already-live event: no extra row.
        metrics_collect._bump_event_last_seen(
            session,
            event_agg={(config.id, event_id, bucket2): 3},
        )
        session.commit()

        changes = (
            session.execute(select(EventChange).where(EventChange.event_id == event_id))
            .scalars()
            .all()
        )
        assert len(changes) == 1  # still exactly one row from the first bump


def test_bump_event_last_seen_promotes_ready_for_dev_to_live_but_not_drafts(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """the handoff goes analyst → developer → data, and nobody
    flips the row to 'implemented' by hand before the first rows land."""
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session)
        event.status = EventStatus.ready_for_dev
        draft = Event(
            id=uuid.uuid4(),
            project_id=config.project_id,
            event_type_id=event.event_type_id,
            name="event_name=Draft",
            description="",
            status=EventStatus.draft,
        )
        session.add(draft)
        session.commit()
        bucket = datetime(2026, 5, 1, 12, tzinfo=UTC)

        metrics_collect._bump_event_last_seen(
            session,
            event_agg={(config.id, event.id, bucket): 7, (config.id, draft.id, bucket): 3},
        )
        session.commit()

        session.expire_all()
        assert session.get(Event, event.id).status == EventStatus.live  # type: ignore[union-attr]
        assert session.get(Event, draft.id).status == EventStatus.draft  # type: ignore[union-attr]
        changes = (
            session.execute(select(EventChange).where(EventChange.event_id == event.id))
            .scalars()
            .all()
        )
        assert [(c.field, c.old_value, c.new_value) for c in changes] == [
            ("status", EventStatus.ready_for_dev, EventStatus.live)
        ]
        assert (
            session.execute(select(EventChange).where(EventChange.event_id == draft.id))
            .scalars()
            .all()
            == []
        )
