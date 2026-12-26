"""tripl's own refusal to send is final, whatever words the operator's names contain."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session, object_session, sessionmaker

from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.project import Project
from tripl.tests._factories import seed_delivery
from tripl.worker.tasks import alerts, alerts_messages
from tripl.worker.tasks._errors import is_transient_send_error
from tripl.worker.tasks.alert_digest_send import send_alert_digest

# Every refusal quotes one of the two names, and both read as a network failure.
RULE_NAME = "Checkout timeout"
DESTINATION_NAME = "Connection refused alerts"

type Change = tuple[type[AlertRule] | type[AlertDestination] | type[Project], dict[str, Any]]

_CHANGES: dict[str, Change] = {
    "rule disabled": (AlertRule, {"enabled": False}),
    "rule muted": (AlertRule, {"muted_until": datetime.now(UTC) + timedelta(days=7)}),
    "destination disabled": (AlertDestination, {"enabled": False}),
    "demo project": (Project, {"is_demo": True}),
}


def _apply(session: Session, change: Change) -> None:
    model, values = change
    session.execute(update(model).values(**values).execution_options(synchronize_session=False))


@pytest.mark.parametrize("digest", [False, True])
@pytest.mark.parametrize(
    ("change", "moment"),
    [
        *((change, "before the job") for change in _CHANGES),
        # The demo flag never moves, so it is not read again after the render.
        *((change, "during the render") for change in _CHANGES if change != "demo project"),
    ],
)
def test_a_refused_delivery_fails_at_once(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    moment: str,
    digest: bool,
) -> None:
    posted: list[object] = []
    monkeypatch.setattr(
        "tripl.outbound.channels.send_slack_message", lambda *args, **_kwargs: posted.append(args)
    )
    delivery_id = seed_delivery(
        sync_session_factory,
        channel="slack",
        destination={"name": DESTINATION_NAME},
        rule={"name": RULE_NAME},
    )
    if moment == "before the job":
        with sync_session_factory() as session:
            _apply(session, _CHANGES[change])
            session.commit()
    else:
        render = alerts_messages._render_delivery_message

        def render_and_change(request: alerts_messages.RenderRequest, *args: Any, **kw: Any) -> str:
            session = object_session(request.delivery)
            assert session is not None
            _apply(session, _CHANGES[change])
            return render(request, *args, **kw)

        # The single sender binds the name at import, the digest at call time.
        monkeypatch.setattr(alerts, "_render_delivery_message", render_and_change)
        monkeypatch.setattr(alerts_messages, "_render_delivery_message", render_and_change)

    if digest:
        assert send_alert_digest.run([delivery_id])["failed"] == 1
    else:
        assert alerts.send_alert_delivery.run(delivery_id)["status"] == "failed"

    assert posted == []
    with sync_session_factory() as session:
        row = session.get_one(AlertDelivery, uuid.UUID(delivery_id))
        assert (row.status, row.dispatch_attempts, row.claimed_at) == ("failed", 0, None)
        assert is_transient_send_error(row.error_message), "the text no longer proves anything"
