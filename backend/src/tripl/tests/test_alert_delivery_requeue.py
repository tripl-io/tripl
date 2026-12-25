"""The reaper: stranded deliveries and transient failures are requeued within a bound."""

import uuid
from datetime import UTC, datetime, timedelta

from tripl.models.alert_delivery import AlertDelivery, AlertDeliveryStatus
from tripl.tests._factories import make_alert_world, make_delivery


def _seed_alert_delivery(
    session,
    *,
    status: str,
    created_at: datetime,
    dispatch_attempts: int = 0,
    error_message: str | None = None,
    updated_at: datetime | None = None,
    channel: str = "webhook",
    destination_enabled: bool = True,
    claimed_at: datetime | None = None,
    payload_snapshot: dict[str, object] | None = None,
) -> uuid.UUID:
    """Create the minimal Project/ScanConfig/Destination/Rule graph plus one
    AlertDelivery, returning the delivery id. Used by the reaper tests.

    ``error_message`` and ``updated_at`` are what the reaper's failed arm
    selects on; when ``updated_at`` is omitted the column keeps its server
    default rather than being inserted as an explicit NULL.

    ``claimed_at`` is the send task's single-flight LEASE
    (``alerts._claim_delivery``), seeded the same optional way for the same
    reason. A row holding one is a row no send task can pick up until the lease
    ages out ``STRANDED_DELIVERY_MINUTES``, so which rows the reaper clears it
    on — and which it leaves alone — decides whether the delivery it just
    enqueued actually goes anywhere."""
    optional_columns = {
        name: value
        for name, value in (
            ("error_message", error_message),
            ("updated_at", updated_at),
            ("claimed_at", claimed_at),
        )
        if value is not None
    }
    world = make_alert_world(session, channel=channel, destination={"enabled": destination_enabled})
    delivery = make_delivery(
        session,
        world,
        items=[],
        status=status,
        matched_count=1,
        dispatch_attempts=dispatch_attempts,
        created_at=created_at,
        payload_snapshot=payload_snapshot,
        **optional_columns,
    )
    session.commit()
    return delivery.id


def test_reaper_keeps_combinable_digest_members_on_the_digest_sender(
    sync_session_factory, monkeypatch
) -> None:
    from tripl.worker.tasks import maintenance
    from tripl.worker.tasks.alert_digest_send import send_alert_digest
    from tripl.worker.tasks.alerts import send_alert_delivery

    stale = datetime.now(UTC) - timedelta(minutes=maintenance.STRANDED_DELIVERY_MINUTES + 5)
    with sync_session_factory() as session:
        slack_id = _seed_alert_delivery(
            session,
            status="pending",
            created_at=stale,
            updated_at=stale,
            channel="slack",
            payload_snapshot={"digest": True},
        )
        telegram_id = _seed_alert_delivery(
            session,
            status="pending",
            created_at=stale,
            updated_at=stale,
            channel="telegram",
            payload_snapshot={"digest": True},
        )

    grouped: list[list[str]] = []
    single: list[str] = []
    monkeypatch.setattr(send_alert_digest, "delay", lambda ids: grouped.append(ids))
    monkeypatch.setattr(
        send_alert_delivery, "delay", lambda delivery_id: single.append(delivery_id)
    )

    result = maintenance.requeue_stranded_alert_deliveries.run()

    assert result["requeued"] == 2
    assert grouped == [[str(slack_id)]]
    assert single == [str(telegram_id)]


def test_requeue_stranded_alert_deliveries_redispatches_and_bounds_attempts(
    sync_session_factory,
    monkeypatch,
) -> None:
    from tripl.worker.tasks import maintenance

    now = datetime.now(UTC)
    stale = timedelta(minutes=maintenance.STRANDED_DELIVERY_MINUTES + 5)
    with sync_session_factory() as session:
        # Stranded: pending, old and untouched, attempts left → re-enqueued.
        # ``updated_at`` is seeded old too: a genuinely stranded row has not
        # been touched since creation, and the arm now checks both so it never
        # races a row a retry path just flipped back to pending.
        stranded_id = _seed_alert_delivery(
            session,
            status="pending",
            created_at=now - stale,
            dispatch_attempts=1,
            updated_at=now - stale,
        )
        # Fresh pending (within horizon) → likely still in flight, skip.
        _seed_alert_delivery(session, status="pending", created_at=now)
        # Old row RECENTLY flipped back to pending (a manual Retry or the
        # failed arm's auto-retry) → its send is queued or in flight, skip.
        _seed_alert_delivery(session, status="pending", created_at=now - stale)
        # Already sent → ignore.
        _seed_alert_delivery(session, status="sent", created_at=now - stale)
        # Exhausted: pending, old, attempts maxed → mark failed, do not requeue.
        exhausted_id = _seed_alert_delivery(
            session,
            status="pending",
            created_at=now - stale,
            dispatch_attempts=maintenance.MAX_DISPATCH_ATTEMPTS,
            updated_at=now - stale,
        )

    enqueued: list[str] = []
    from tripl.worker.tasks import alerts as alerts_module

    monkeypatch.setattr(
        alerts_module.send_alert_delivery,
        "delay",
        lambda delivery_id: enqueued.append(delivery_id),
    )

    result = maintenance.requeue_stranded_alert_deliveries.run()

    assert result["requeued"] == 1
    assert result["exhausted"] == 1
    assert enqueued == [str(stranded_id)]

    with sync_session_factory() as session:
        stranded = session.get(AlertDelivery, stranded_id)
        assert stranded is not None
        assert stranded.status == AlertDeliveryStatus.pending.value
        assert stranded.dispatch_attempts == 2

        exhausted = session.get(AlertDelivery, exhausted_id)
        assert exhausted is not None
        assert exhausted.status == AlertDeliveryStatus.failed.value
        assert exhausted.error_message is not None
        assert "exhausted" in exhausted.error_message


# The exact error text of the production failure this arm exists for
# (2026-08-31: one egress blip lost the only alert of the run).
_TRANSIENT_SEND_ERROR = "urlopen error [Errno 101] Network is unreachable"


def test_requeue_auto_retries_recent_transient_failed_delivery(
    sync_session_factory,
    monkeypatch,
) -> None:
    from tripl.worker.tasks import maintenance

    now = datetime.now(UTC)
    with sync_session_factory() as session:
        failed_id = _seed_alert_delivery(
            session,
            status="failed",
            created_at=now - timedelta(hours=1),
            dispatch_attempts=0,
            error_message=_TRANSIENT_SEND_ERROR,
            updated_at=now,
            # A lease still inside its horizon, i.e. one no send task would be
            # able to take. The send task's own failure handler normally hands
            # the lease back with the attempt, so this is the state that
            # handler did NOT produce: a worker killed between its claim and
            # its terminal write, a release whose commit raised, a row written
            # before that release existed. The reaper clears it unconditionally
            # rather than trusting the release to have run, and this is the
            # only row in the suite that can tell whether it still does.
            claimed_at=now - timedelta(minutes=1),
        )

    enqueued: list[str] = []
    from tripl.worker.tasks import alerts as alerts_module

    monkeypatch.setattr(
        alerts_module.send_alert_delivery,
        "delay",
        lambda delivery_id: enqueued.append(delivery_id),
    )

    result = maintenance.requeue_stranded_alert_deliveries.run()

    assert result["auto_retried"] == 1
    assert enqueued == [str(failed_id)]

    with sync_session_factory() as session:
        delivery = session.get(AlertDelivery, failed_id)
        assert delivery is not None
        # The attempt is recorded and the row is handed to the pending arm
        # (single-flight: this arm's WHERE no longer matches it, and the
        # manual Retry endpoint 409s on a non-failed row while the attempt is
        # queued). The error text is KEPT until the queued send resolves.
        assert delivery.dispatch_attempts == 1
        assert delivery.status == AlertDeliveryStatus.pending.value
        assert delivery.error_message == _TRANSIENT_SEND_ERROR
        # ...and the row can actually be SENT when the task it was just handed
        # to picks it up. ``_claim_delivery`` is a compare-and-set that refuses
        # a row whose ``claimed_at`` is newer than the stranded horizon, so a
        # lease left on this row would make the ``.delay()`` above a silent
        # no-op for fifteen minutes — the flip to `pending` and the enqueue
        # would both be visible and nothing would go out. Delete
        # ``delivery.claimed_at = None`` from the ``recent_failed`` loop in
        # worker/tasks/maintenance.py and this is the assertion that reddens.
        assert delivery.claimed_at is None, (
            "the auto-retried row kept a live lease, so the send it was just "
            "enqueued for cannot claim it"
        )


def test_requeue_auto_retry_leaves_ticket_channels_and_disabled_destinations_alone(
    sync_session_factory,
    monkeypatch,
) -> None:
    """Two rows the failed arm must never touch, however transient the error.

    A Jira/Linear create is not idempotent — an after-send timeout leaves no
    external id in the snapshot, so an automatic re-run would mint a duplicate
    ticket per attempt; only a human who can check the tracker may retry. And
    a destination the operator disabled mid-incident has to stay silent, or
    the reaper re-sends the very rows they watched fail and switched off.
    """
    from tripl.worker.tasks import maintenance

    now = datetime.now(UTC)
    with sync_session_factory() as session:
        jira_id = _seed_alert_delivery(
            session,
            status="failed",
            created_at=now - timedelta(hours=1),
            dispatch_attempts=0,
            error_message=_TRANSIENT_SEND_ERROR,
            updated_at=now,
            channel="jira",
            claimed_at=now - timedelta(minutes=1),
        )
        disabled_id = _seed_alert_delivery(
            session,
            status="failed",
            created_at=now - timedelta(hours=1),
            dispatch_attempts=0,
            error_message=_TRANSIENT_SEND_ERROR,
            updated_at=now,
            destination_enabled=False,
            claimed_at=now - timedelta(minutes=1),
        )

    enqueued: list[str] = []
    from tripl.worker.tasks import alerts as alerts_module

    monkeypatch.setattr(
        alerts_module.send_alert_delivery,
        "delay",
        lambda delivery_id: enqueued.append(delivery_id),
    )

    result = maintenance.requeue_stranded_alert_deliveries.run()

    assert result["auto_retried"] == 0
    assert enqueued == []

    with sync_session_factory() as session:
        for delivery_id in (jira_id, disabled_id):
            delivery = session.get(AlertDelivery, delivery_id)
            assert delivery is not None
            assert delivery.status == AlertDeliveryStatus.failed.value
            assert delivery.dispatch_attempts == 0
            assert delivery.error_message == _TRANSIENT_SEND_ERROR
            # Untouched means untouched, lease included. This is the scope
            # control for the release the sibling test asserts: the clear
            # belongs to the failed->pending FLIP, on the rows this arm's WHERE
            # actually selected, and not to a blanket sweep over every failed
            # row. A sweep would pass the sibling test and redden this one.
            assert delivery.claimed_at is not None


def test_requeue_auto_retry_skips_non_transient_stale_and_exhausted_failures(
    sync_session_factory,
    monkeypatch,
) -> None:
    from tripl.worker.tasks import maintenance

    now = datetime.now(UTC)
    beyond_horizon = maintenance.AUTO_RETRY_FAILED_HORIZON + timedelta(minutes=5)
    with sync_session_factory() as session:
        # Not a network blip: the destination rejected the message.
        non_transient_id = _seed_alert_delivery(
            session,
            status="failed",
            created_at=now - timedelta(hours=1),
            error_message="chat not found",
            updated_at=now,
        )
        # Transient, but past the horizon: belongs to the human Retry button.
        stale_id = _seed_alert_delivery(
            session,
            status="failed",
            created_at=now - timedelta(days=1),
            error_message=_TRANSIENT_SEND_ERROR,
            updated_at=now - beyond_horizon,
        )
        # Transient and recent, but out of attempts.
        maxed_id = _seed_alert_delivery(
            session,
            status="failed",
            created_at=now - timedelta(hours=1),
            dispatch_attempts=maintenance.MAX_DISPATCH_ATTEMPTS,
            error_message=_TRANSIENT_SEND_ERROR,
            updated_at=now,
        )

    enqueued: list[str] = []
    from tripl.worker.tasks import alerts as alerts_module

    monkeypatch.setattr(
        alerts_module.send_alert_delivery,
        "delay",
        lambda delivery_id: enqueued.append(delivery_id),
    )

    result = maintenance.requeue_stranded_alert_deliveries.run()

    assert result["auto_retried"] == 0
    assert enqueued == []

    with sync_session_factory() as session:
        non_transient = session.get(AlertDelivery, non_transient_id)
        assert non_transient is not None
        assert non_transient.dispatch_attempts == 0
        assert non_transient.error_message == "chat not found"

        stale = session.get(AlertDelivery, stale_id)
        assert stale is not None
        assert stale.dispatch_attempts == 0
        assert stale.error_message == _TRANSIENT_SEND_ERROR

        maxed = session.get(AlertDelivery, maxed_id)
        assert maxed is not None
        assert maxed.dispatch_attempts == maintenance.MAX_DISPATCH_ATTEMPTS
        assert maxed.status == AlertDeliveryStatus.failed.value
        # Its real error is kept — the "exhausted redispatch attempts" relabel
        # belongs to the pending arm and would lie about why this one failed.
        assert maxed.error_message == _TRANSIENT_SEND_ERROR


def test_is_transient_send_error_classifies_persisted_error_text() -> None:
    from tripl.worker.tasks._errors import is_transient_send_error

    assert is_transient_send_error(_TRANSIENT_SEND_ERROR)
    # Case-insensitive: the hint tuples are lowercase, urllib is not.
    assert is_transient_send_error("Connection Refused by peer")
    assert is_transient_send_error("read timed out")
    assert not is_transient_send_error("chat not found")
    assert not is_transient_send_error(None)
