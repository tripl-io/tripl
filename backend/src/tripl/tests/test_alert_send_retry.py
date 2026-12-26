"""A send job retries its own transient failures, and checks what changed before each retry.

The delivery stays ``pending`` between attempts, so dispatch mints no sibling for
the same reading and the Inbox Retry button stays off it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from tripl.jobs.catalog import SEND_ALERT_DELIVERY, SEND_ALERT_DIGEST
from tripl.models.alert_correlation_state import AlertCorrelationState
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.organization import Organization
from tripl.models.project import Project
from tripl.services.alerting.send_queue import MAX_DISPATCH_ATTEMPTS, STRANDED_DELIVERY_MINUTES
from tripl.tests._factories import AlertWorld, make_alert_world, make_delivery, seed_delivery
from tripl.tests._queued_jobs import take_worker_queued
from tripl.worker.exceptions import RetryTask
from tripl.worker.tasks import alerts, maintenance
from tripl.worker.tasks.alert_digest_send import send_alert_digest

TRANSIENT = "urlopen error [Errno 101] Network is unreachable"

type Factory = sessionmaker[Session]


class _Outbound:
    """Every outbound call of the send tasks: recorded, then failed with ``error``."""

    def __init__(self) -> None:
        self.calls = 0
        self.error: str | None = TRANSIENT

    def __call__(self, *_args: object, **_kwargs: object) -> tuple[None, None]:
        self.calls += 1
        if self.error is not None:
            raise RuntimeError(self.error)
        return None, None


@pytest.fixture
def outbound(monkeypatch: pytest.MonkeyPatch) -> _Outbound:
    fake = _Outbound()
    for target in (
        "channels.send_slack_message",
        "channels.send_telegram_message",
        "channels.send_webhook_message",
        "smtp.send",
        "trackers.send_jira_issue",
        "trackers.send_linear_issue",
    ):
        monkeypatch.setattr(f"tripl.outbound.{target}", fake)
    monkeypatch.setattr("tripl.config.settings.smtp_host", "smtp.example.com")
    monkeypatch.setattr("tripl.config.settings.smtp_from_address", "alerts@example.com")
    return fake


def _read(factory: Factory, delivery_id: str) -> AlertDelivery:
    with factory() as session:
        delivery = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert delivery is not None
        return delivery


def _send(delivery_id: str, *, digest: bool = False) -> dict[str, Any]:
    if digest:
        return send_alert_digest.run([delivery_id])
    return alerts.send_alert_delivery.run(delivery_id)


@pytest.mark.parametrize(
    ("channel", "digest"),
    [
        ("slack", False),
        ("slack", True),
        ("email", False),
        ("email", True),
        ("telegram", False),
        ("webhook", False),
    ],
)
def test_a_transient_failure_retries_the_job_up_to_the_budget(
    sync_session_factory: Factory, outbound: _Outbound, channel: str, digest: bool
) -> None:
    delivery_id = seed_delivery(sync_session_factory, channel=channel)

    countdowns: list[float] = []
    for attempt in range(1, MAX_DISPATCH_ATTEMPTS + 1):
        with pytest.raises(RetryTask) as retry:
            _send(delivery_id, digest=digest)
        assert retry.value.countdown is not None
        # The supervisor fails a job whose count of retries reached this.
        assert retry.value.max_retries is not None and retry.value.max_retries >= attempt
        countdowns.append(retry.value.countdown)
        waiting = _read(sync_session_factory, delivery_id)
        assert (waiting.status, waiting.dispatch_attempts) == ("pending", attempt)
        assert waiting.error_message == TRANSIENT
        assert waiting.claimed_at is None, "the next attempt could not claim the row"
    assert countdowns == sorted(countdowns)
    # Or the reaper would take a waiting row for a stranded one.
    assert max(countdowns) < STRANDED_DELIVERY_MINUTES * 60

    _send(delivery_id, digest=digest)
    failed = _read(sync_session_factory, delivery_id)
    assert (failed.status, failed.error_message) == ("failed", TRANSIENT)
    assert outbound.calls == MAX_DISPATCH_ATTEMPTS + 1


@pytest.mark.parametrize("digest", [False, True])
def test_a_retry_that_gets_through_is_sent(
    sync_session_factory: Factory, outbound: _Outbound, digest: bool
) -> None:
    delivery_id = seed_delivery(sync_session_factory, channel="slack")
    with pytest.raises(RetryTask):
        _send(delivery_id, digest=digest)
    outbound.error = None

    assert _send(delivery_id, digest=digest)["status"] == "sent"
    sent = _read(sync_session_factory, delivery_id)
    assert (sent.status, sent.error_message) == ("sent", None)


@pytest.mark.parametrize(
    ("channel", "error"),
    [("jira", TRANSIENT), ("linear", TRANSIENT), ("slack", "chat not found")],
)
def test_a_ticket_or_a_permanent_failure_is_never_retried(
    sync_session_factory: Factory, outbound: _Outbound, channel: str, error: str
) -> None:
    outbound.error = error
    delivery_id = seed_delivery(sync_session_factory, channel=channel)

    assert _send(delivery_id)["status"] == "failed"
    failed = _read(sync_session_factory, delivery_id)
    assert (failed.status, failed.dispatch_attempts) == ("failed", 0)
    assert outbound.calls == 1


def _seed_retry(
    session: Session, groups: list[uuid.UUID | None], *, attempts: int = 1
) -> tuple[AlertWorld, AlertDelivery]:
    """A Slack delivery waiting for a retry, one item per incident of ``groups``."""
    world = make_alert_world(session, channel="slack")
    delivery = make_delivery(
        session,
        world,
        items=[
            {"scope_ref": f"event-{index}", "correlation_group_id": group}
            for index, group in enumerate(groups)
        ],
        dispatch_attempts=attempts,
        error_message=TRANSIENT if attempts else None,
        created_at=datetime.now(UTC) - timedelta(minutes=10),
    )
    return world, delivery


def _decide(
    session: Session, world: AlertWorld, group: uuid.UUID, status: str, muted_until: datetime | None
) -> None:
    session.add(
        AlertCorrelationState(
            project_id=world.project.id,
            correlation_group_id=group,
            status=status,
            muted_until=muted_until,
        )
    )


_LATER = datetime.now(UTC) + timedelta(days=7)
_EARLIER = datetime.now(UTC) - timedelta(minutes=1)


@pytest.mark.parametrize("digest", [False, True])
@pytest.mark.parametrize(
    ("status", "muted_until", "withheld"),
    [
        ("muted", _LATER, True),
        ("muted", None, True),
        ("acknowledged", None, True),
        ("resolved", None, True),
        ("false_positive", None, True),
        ("muted", _EARLIER, False),
        ("open", None, False),
    ],
)
def test_an_incident_silenced_in_the_inbox_stops_its_retry(
    sync_session_factory: Factory,
    outbound: _Outbound,
    status: str,
    muted_until: datetime | None,
    withheld: bool,
    digest: bool,
) -> None:
    outbound.error = None
    group = uuid.uuid4()
    with sync_session_factory() as session:
        world, delivery = _seed_retry(session, [group])
        _decide(session, world, group, status, muted_until)
        session.commit()
        delivery_id = str(delivery.id)

    _send(delivery_id, digest=digest)

    assert outbound.calls == (0 if withheld else 1)
    row = _read(sync_session_factory, delivery_id)
    # Failed for good, although the message quotes a transient error.
    assert row.status == ("failed" if withheld else "sent")
    if withheld:
        assert "silenced in the Inbox" in (row.error_message or "")
        assert TRANSIENT in (row.error_message or "")


@pytest.mark.parametrize("digest", [False, True])
def test_only_the_newest_copy_of_an_incident_is_retried(
    sync_session_factory: Factory, outbound: _Outbound, digest: bool
) -> None:
    outbound.error = None
    group = uuid.uuid4()
    with sync_session_factory() as session:
        world, older = _seed_retry(session, [group])
        newer = make_delivery(
            session,
            world,
            items=[{"correlation_group_id": group}],
            dispatch_attempts=1,
            error_message=TRANSIENT,
        )
        session.commit()
        ids = [str(older.id), str(newer.id)]

    for delivery_id in ids:
        _send(delivery_id, digest=digest)

    assert [_read(sync_session_factory, delivery_id).status for delivery_id in ids] == [
        "failed",
        "sent",
    ]
    assert outbound.calls == 1


@pytest.mark.parametrize("uncovered", ["another incident", "no incident handle"])
def test_a_retry_with_one_undecided_item_still_goes_out(
    sync_session_factory: Factory, outbound: _Outbound, uncovered: str
) -> None:
    outbound.error = None
    group = uuid.uuid4()
    with sync_session_factory() as session:
        world, delivery = _seed_retry(
            session, [group, uuid.uuid4() if uncovered == "another incident" else None]
        )
        _decide(session, world, group, "resolved", None)
        make_delivery(session, world, items=[{"correlation_group_id": group}])
        session.commit()
        delivery_id = str(delivery.id)

    assert _send(delivery_id)["status"] == "sent"


def test_a_first_send_and_an_inbox_retry_are_not_withheld(
    sync_session_factory: Factory, outbound: _Outbound
) -> None:
    """Both leave ``dispatch_attempts`` at 0: nobody automated asked for them."""
    outbound.error = None
    group = uuid.uuid4()
    with sync_session_factory() as session:
        world, delivery = _seed_retry(session, [group], attempts=0)
        _decide(session, world, group, "acknowledged", None)
        make_delivery(session, world, items=[{"correlation_group_id": group}])
        session.commit()
        delivery_id = str(delivery.id)

    assert _send(delivery_id)["status"] == "sent"


@pytest.mark.parametrize("digest", [False, True])
@pytest.mark.parametrize("attempts", [1, 2, MAX_DISPATCH_ATTEMPTS])
def test_a_suspended_organizations_retry_waits_without_spending_an_attempt(
    sync_session_factory: Factory, outbound: _Outbound, attempts: int, digest: bool
) -> None:
    """Two suspensions, each ended by the reaper's requeue, leave the whole budget."""
    outbound.error = None
    with sync_session_factory() as session:
        world, delivery = _seed_retry(session, [None], attempts=attempts)
        delivery.payload_snapshot = {"digest": digest}
        org_id = session.get_one(Project, world.project.id).organization_id
        session.commit()
        delivery_id = str(delivery.id)

    def set_org(status: str) -> None:
        with sync_session_factory() as session:
            session.execute(
                update(Organization).where(Organization.id == org_id).values(status=status)
            )
            session.commit()

    for _suspension in range(2):
        set_org("suspended")
        assert _send(delivery_id, digest=digest)["status"] == "held"
        held = _read(sync_session_factory, delivery_id)
        assert (held.status, held.claimed_at) == ("pending", None)
        assert outbound.calls == 0

        set_org("active")
        long_ago = datetime.now(UTC) - timedelta(minutes=STRANDED_DELIVERY_MINUTES + 5)
        with sync_session_factory() as session:
            session.execute(
                update(AlertDelivery)
                .where(AlertDelivery.id == delivery.id)
                .values(created_at=long_ago, updated_at=long_ago)
            )
            session.commit()
        result = maintenance.requeue_stranded_alert_deliveries.run()
        assert (result["requeued"], result["exhausted"]) == (1, 0)
        assert _read(sync_session_factory, delivery_id).dispatch_attempts == attempts
        queued = take_worker_queued(
            SEND_ALERT_DIGEST if digest else SEND_ALERT_DELIVERY, sync_session_factory
        )
        assert queued == [([delivery_id],) if digest else (delivery_id,)]

    assert _send(delivery_id, digest=digest)["status"] == "sent"
    assert outbound.calls == 1


def test_a_digest_retry_sends_only_the_members_that_wait(
    sync_session_factory: Factory, outbound: _Outbound, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One destination is down, the other is not: the retry must not repeat the good one."""
    sent_to: list[str] = []
    down = {"https://hooks.slack.com/services/T/B/down"}

    def send(webhook_url: str, _text: str, **_kwargs: object) -> None:
        if webhook_url in down:
            raise RuntimeError(TRANSIENT)
        sent_to.append(webhook_url)

    monkeypatch.setattr("tripl.outbound.channels.send_slack_message", send)
    ids = [
        seed_delivery(
            sync_session_factory, channel="slack", destination={"webhook_url_encrypted": url}
        )
        for url in ("https://hooks.slack.com/services/T/B/up", *down)
    ]

    with pytest.raises(RetryTask):
        send_alert_digest.run(ids)
    down.clear()
    assert send_alert_digest.run(ids)["sent"] == 1

    assert sorted(sent_to) == [
        "https://hooks.slack.com/services/T/B/down",
        "https://hooks.slack.com/services/T/B/up",
    ]
    assert {_read(sync_session_factory, delivery_id).status for delivery_id in ids} == {"sent"}
