"""A page is resolved because its dedup key was recorded, whatever the delivery's status."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.tests.test_pagerduty_teams_destinations import (
    _capture_enqueue,
    _capture_pagerduty,
    _route_worker_to,
    _seed_delivery,
    sync_session_factory,
)
from tripl.worker.tasks import alerts, alerts_pagerduty

__all__ = ["sync_session_factory"]


@pytest.mark.parametrize("status", [status.value for status in AlertDeliveryStatus])
def test_a_recorded_key_is_queued_and_resolved_in_every_status(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    paged, unsent = uuid.uuid4(), uuid.uuid4()
    with sync_session_factory() as session:
        delivery = _seed_delivery(session, destination_type="pagerduty", group_ids=[paged, unsent])
        delivery.status = status
        delivery.payload_snapshot = {alerts_pagerduty.DEDUP_KEYS_SNAPSHOT_KEY: [f"tripl-{paged}"]}
        session.commit()
        project_id = delivery.project_id

    queued = _capture_enqueue(monkeypatch)
    with sync_session_factory() as session:
        alerts_pagerduty.queue_pagerduty_resolves(session, project_id, [paged, unsent])
        session.commit()
    assert len(queued) == 1

    monkeypatch.setitem(
        alerts.resolve_pagerduty_incidents.run.__globals__,
        "_get_sync_session",
        sync_session_factory,
    )
    posted = _capture_pagerduty(monkeypatch)
    alerts.resolve_pagerduty_incidents.run(str(project_id), [str(paged), str(unsent)])

    assert [body["dedup_key"] for _, body in posted] == [f"tripl-{paged}"]


@pytest.mark.parametrize("second_event", ["accepted", "refused"])
def test_a_resolve_recorded_during_the_send_survives_it(
    sync_session_factory: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    second_event: str,
) -> None:
    with sync_session_factory() as session:
        delivery_id = _seed_delivery(
            session, destination_type="pagerduty", group_ids=[uuid.uuid4(), uuid.uuid4()]
        ).id
    _route_worker_to(monkeypatch, sync_session_factory)
    triggered: list[str] = []

    def post(url: str, body: dict[str, Any], headers: Any = None) -> Any:
        triggered.append(body["dedup_key"])
        if len(triggered) == 2:
            with sync_session_factory() as other:
                row = other.get(AlertDelivery, delivery_id)
                assert row is not None
                row.payload_snapshot = {
                    **row.payload_snapshot,
                    alerts_pagerduty.RESOLVED_KEYS_SNAPSHOT_KEY: [triggered[0]],
                }
                other.commit()
            if second_event == "refused":
                raise ValueError("HTTP 500")
        return 202, None

    monkeypatch.setattr(alerts, "_post_json_with_status", post)
    alerts.send_alert_delivery.run(str(delivery_id))

    with sync_session_factory() as session:
        row = session.get(AlertDelivery, delivery_id)
        assert row is not None
        assert row.payload_snapshot[alerts_pagerduty.RESOLVED_KEYS_SNAPSHOT_KEY] == [triggered[0]]
