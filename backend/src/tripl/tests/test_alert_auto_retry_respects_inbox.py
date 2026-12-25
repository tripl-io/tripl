"""The reaper's auto-retry must honour an Inbox decision made after the failure.

The Inbox lists an incident whose delivery failed, so the operator can resolve,
acknowledge, mark false positive or mute it while the failed row still
qualifies for auto-retry. Dispatch reads those statuses only when it mints a
delivery, so the retry used to send the alert anyway.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.alert_correlation_state import AlertCorrelationState
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.tests._alert_world import _seed_telegram_length_case
from tripl.worker.db import set_worker_session_factory
from tripl.worker.tasks import alerts, maintenance
from tripl.worker.tasks.alert_digest_send import send_alert_digest


def _failed_delivery(
    factory: sessionmaker[Session], *, statuses: list[tuple[str | None, datetime | None]]
) -> str:
    """A transiently failed delivery with one item per entry of ``statuses``.

    Each item gets its own incident; a non-None status writes that incident's
    Inbox decision.
    """
    delivery_id, _ = _seed_telegram_length_case(
        factory,
        item_count=len(statuses),
        message_template="[tripl] ${matched_count}\n${items_text}",
    )
    with factory() as session:
        delivery = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert delivery is not None
        item_ids = [item.id for item in delivery.items]
        for item_id, (status, muted_until) in zip(item_ids, statuses, strict=True):
            group = uuid.uuid4()
            session.execute(
                update(AlertDeliveryItem)
                .where(AlertDeliveryItem.id == item_id)
                .values(correlation_group_id=group)
            )
            if status is not None:
                session.add(
                    AlertCorrelationState(
                        project_id=delivery.project_id,
                        correlation_group_id=group,
                        status=status,
                        muted_until=muted_until,
                    )
                )
        delivery.status = "failed"
        delivery.error_message = "HTTPSConnectionPool: Read timed out"
        delivery.updated_at = datetime.now(UTC) - timedelta(minutes=10)
        session.commit()
    return delivery_id


def _reaper(monkeypatch: pytest.MonkeyPatch, factory: sessionmaker[Session]) -> list[str]:
    enqueued: list[str] = []
    set_worker_session_factory(factory)
    monkeypatch.setattr(alerts.send_alert_delivery, "delay", enqueued.append)
    monkeypatch.setattr(send_alert_digest, "delay", lambda ids: enqueued.extend(ids))
    maintenance.requeue_stranded_alert_deliveries.run()
    return enqueued


_IN_A_WEEK = datetime.now(UTC) + timedelta(days=7)


@pytest.mark.parametrize(
    ("status", "muted_until"),
    [
        ("muted", _IN_A_WEEK),
        ("muted", None),
        ("acknowledged", None),
        ("resolved", None),
        ("false_positive", None),
    ],
)
def test_an_incident_silenced_in_the_inbox_is_not_auto_retried(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    muted_until: datetime | None,
) -> None:
    _failed_delivery(sync_session_factory, statuses=[(status, muted_until), (status, muted_until)])
    assert _reaper(monkeypatch, sync_session_factory) == []


def test_an_open_or_lapsed_incident_is_still_auto_retried(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery_id = _failed_delivery(
        sync_session_factory,
        statuses=[("open", None), ("muted", datetime.now(UTC) - timedelta(minutes=1))],
    )
    assert _reaper(monkeypatch, sync_session_factory) == [delivery_id]


def test_a_delivery_with_one_undecided_incident_is_still_auto_retried(
    sync_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery_id = _failed_delivery(
        sync_session_factory, statuses=[("resolved", None), (None, None)]
    )
    assert _reaper(monkeypatch, sync_session_factory) == [delivery_id]
