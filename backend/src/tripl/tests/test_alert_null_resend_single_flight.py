"""One incident must reach its channel once, not once per collection.

``last_notified_at`` is stamped only on a SENT delivery, and an active state
with a NULL stamp re-sends on the next collection — the recovery path for a
delivery that never landed. Two things turned that into duplicates:

* a delivery still queued behind a worker backlog got a sibling on the next
  collection, and both were sent;
* a transiently failed delivery got a sibling AND was auto-retried by the
  reaper, so every copy went out once the network came back.

The fix: dispatch does not re-send while a delivery for the same incident is
still pending, and the reaper does not auto-retry a failed delivery whose every
incident a newer delivery to the same destination already carries.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_rule_state import AlertRuleState
from tripl.tests.test_alert_cadence_switch import _collect, _fire_anomaly, _seed

_TRANSIENT = "urlopen error [Errno 101] Network is unreachable"


@pytest.fixture
def sync_session_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'single_flight.db'}")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


def _fail(factory: sessionmaker[Session], delivery_id: uuid.UUID, *, minutes_ago: int = 0) -> None:
    """What the send task's failure handler leaves after a transient error.

    ``minutes_ago`` back-dates the row to the collection that minted it; SQLite's
    ``now()`` has one-second resolution, so two collections inside a test would
    otherwise share a ``created_at``.
    """
    with factory() as session:
        delivery = session.get(AlertDelivery, delivery_id)
        assert delivery is not None
        delivery.created_at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
        delivery.status = "failed"
        delivery.error_message = _TRANSIENT
        delivery.updated_at = datetime.now(UTC)
        delivery.claimed_at = None
        session.commit()


def _run_reaper(monkeypatch: pytest.MonkeyPatch, factory: sessionmaker[Session]) -> list[str]:
    from tripl.worker.tasks import alerts as alerts_module
    from tripl.worker.tasks import maintenance

    monkeypatch.setattr(maintenance, "_get_sync_session", factory)
    enqueued: list[str] = []
    monkeypatch.setattr(alerts_module.send_alert_delivery, "delay", enqueued.append)
    maintenance.requeue_stranded_alert_deliveries.run()
    return enqueued


def test_a_still_queued_delivery_is_not_duplicated_by_the_next_collection(
    sync_session_factory: sessionmaker[Session],
) -> None:
    factory = sync_session_factory
    with factory() as session:
        _project, config, _destinations, event_type = _seed(session, cron=None)
        _fire_anomaly(session, config, event_type)

    first = _collect(factory, config.id)
    assert len(first) == 1
    # Still pending behind a backlog when the next collection runs.
    with factory() as session:
        assert session.execute(select(AlertRuleState)).scalars().one().last_notified_at is None

    assert _collect(factory, config.id) == []


def test_a_failed_delivery_that_was_resent_is_not_also_auto_retried(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = sync_session_factory
    with factory() as session:
        _project, config, _destinations, event_type = _seed(session, cron=None)
        _fire_anomaly(session, config, event_type)

    first = _collect(factory, config.id)
    _fail(factory, first[0], minutes_ago=15)
    # The NULL stamp still recovers a failed delivery on the next collection...
    second = _collect(factory, config.id)
    assert len(second) == 1 and second != first
    _fail(factory, second[0])

    with factory() as session:
        groups = {
            item.delivery_id: item.correlation_group_id
            for item in session.execute(select(AlertDeliveryItem)).scalars()
        }
    assert groups[first[0]] == groups[second[0]]

    # ...but once the network is back only the newest copy goes out.
    assert _run_reaper(monkeypatch, factory) == [str(second[0])]


def test_a_failed_delivery_with_no_newer_copy_is_still_auto_retried(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = sync_session_factory
    with factory() as session:
        _project, config, _destinations, event_type = _seed(session, cron=None)
        _fire_anomaly(session, config, event_type)

    first = _collect(factory, config.id)
    _fail(factory, first[0])
    assert _run_reaper(monkeypatch, factory) == [str(first[0])]
