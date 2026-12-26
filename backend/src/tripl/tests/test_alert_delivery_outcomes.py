"""Every way a delivery finishes is counted and announced to open tabs."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import Session, sessionmaker

from tripl import realtime
from tripl.models.alert_delivery import AlertDelivery
from tripl.observability.metrics import alert_deliveries_total
from tripl.tests._alert_digests import _digest_member, _run_digest, _seed
from tripl.worker.tasks import alert_digest_send, alerts


def _count(status: str) -> float:
    return alert_deliveries_total.labels(status=status)._value.get()


def _refuse(*_args: object) -> None:
    raise ValueError("switched off meanwhile")


@pytest.mark.parametrize("task", ["single", "digest"])
@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("sent", "sent"),
        ("send_refused", "failed"),
        ("rule_off_before_send", "failed"),
        ("destination_off_before_render", "failed"),
    ],
)
def test_each_finish_is_counted_and_published(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    task: str,
    path: str,
    status: str,
) -> None:
    with sync_session_factory() as session:
        config, destination, rule, _event_type = _seed(session, cron=None)
        if path == "destination_off_before_render":
            destination.enabled = False
        delivery = _digest_member(
            session,
            config=config,
            destination=destination,
            rule=rule,
            scope_name="purchase:success",
            created_at=datetime.now(UTC),
        )
        session.commit()
        delivery_id = str(delivery.id)

    published: list[tuple[str, dict[str, object]]] = []

    def publish(
        _project_id: uuid.UUID, _slug: str, event_type: str, payload: dict[str, object]
    ) -> None:
        # Announced only once the outcome is readable by whoever refreshes.
        with sync_session_factory() as session:
            row = session.get(AlertDelivery, uuid.UUID(str(payload["delivery_id"])))
            assert row is not None
            assert row.status == payload["status"]
        published.append((event_type, payload))

    monkeypatch.setattr(realtime, "publish_project_event", publish)
    if path == "rule_off_before_send":
        sender = alert_digest_send if task == "digest" else alerts
        monkeypatch.setattr(sender, "assert_rule_still_active", _refuse)
    error = RuntimeError("webhook revoked") if path == "send_refused" else None
    before = _count(status)

    if task == "digest":
        _run_digest(monkeypatch, sync_session_factory, [delivery_id], fail_with=error)
    else:

        def send(*_args: object, **_kwargs: object) -> None:
            if error is not None:
                raise error

        monkeypatch.setattr("tripl.outbound.http.post_json", send)
        monkeypatch.setattr(alerts, "_resolve_slack_webhook", lambda _destination: "https://x")
        alerts.send_alert_delivery.run(delivery_id)

    assert _count(status) == before + 1
    assert published == [
        (realtime.EVENT_ACTIVITY_CREATED, {"delivery_id": delivery_id, "status": status})
    ]
