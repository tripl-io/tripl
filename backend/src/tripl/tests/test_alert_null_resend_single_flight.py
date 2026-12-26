"""One incident must reach its channel once, not once per collection.

``last_notified_at`` is stamped only on a SENT delivery, and an active state
with a NULL stamp re-sends on the next collection, which recovers a delivery that
never landed. While a delivery for the same reading is still pending, behind a
worker backlog or waiting for a retry, dispatch must not mint a sibling.
``test_alert_send_retry`` covers the sibling a newer reading does get.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.alert_rule_state import AlertRuleState
from tripl.tests._alert_cadence import _collect, _fire_anomaly, _seed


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
