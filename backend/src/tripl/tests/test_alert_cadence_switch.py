"""Switching a destination back to "Immediately".

a held scope is delivered by exactly ONE of the two paths.

A destination on a cadence holds its matched signals in ``alert_pending_items``
instead of delivering them. Turning the cadence off used to leave that buffer
in place, and TWO independent things then shipped it:

* the IMMEDIATE path, because a held scope has never been sent, so its
  ``AlertRuleState.last_notified_at`` is still NULL and
  ``dispatch._prepare_alert_deliveries`` fires on a NULL regardless of the
  rule's cooldown; and
* the flusher's DRAIN arm, which mints a digest from any buffer sitting under a
  destination with no cadence, within a minute of the switch.

Both fire off the same rows, so an operator who asked for immediate alerts got
every held scope twice. The fix puts the handoff where the transition happens —
``_alerting_destinations.update_destination`` SPLITS the buffer in the same
transaction that clears the column — and the split is on the one column
dispatch's re-send gate actually reads:

* ``AlertRuleState.last_notified_at`` NULL — nobody was ever told about this
  scope, the gate fires on the NULL regardless of cooldown, so the row is
  DISCARDED and the immediate path delivers it. It re-reads the scope, so what
  arrives is the current number rather than a reading up to a cadence period
  old;
* STAMPED — a digest this destination already sent reported this scope, because
  ``alerts._stamp_rule_state`` runs for a digest send exactly as it does for an
  immediate one. The gate then needs a strictly newer bucket AND an elapsed
  cooldown, and neither holds at the switch, so the row is KEPT and the drain
  arm ships it.

Discarding the whole buffer instead — on the premise that a held scope "has
never been sent, so its ``last_notified_at`` is still NULL" — is only safe for a
destination that has never shipped a digest. ``AlertRuleState`` carries no
direction while a buffered row does, so a held DROP sits on the state row an
unrelated SPIKE stamped, with its own ``correlation_group_id`` and its own Inbox
card; discarding it destroys an incident nothing re-offers and leaves the scope
silent for up to ``cooldown_minutes``. That is the same trap
``dispatch._buffer_pending_items`` argues against, and the same one the drain
arm refuses to filter on ``last_notified_at`` to avoid: the predicate would
destroy a buffered DROP whenever an unrelated SPIKE on the same scope was sent.

The drain arm keeps its other job too — rows that COMMIT after the switch, from
an in-flight ``collect_metrics`` that read the cadence before it was cleared.

Sync sqlite fixtures mirror ``test_alert_digest_delivery.py``. The service is
async and the worker is sync, so both run against one sqlite FILE rather than
the suite's shared in-memory engine — that is the only way one test can drive
the operator's PATCH and then the two delivery paths it decides between.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_pending_item import AlertPendingItem
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_state import AlertRuleState
from tripl.schemas.alerting import AlertDestinationResponse, AlertDestinationUpdate
from tripl.services._alerting_destinations import update_destination
from tripl.tests._alert_cadence import _BUCKET, _DAILY, _collect, _fire_anomaly, _seed
from tripl.tests._sqlite import enable_sqlite_foreign_keys
from tripl.worker.db import set_worker_session_factory
from tripl.worker.tasks import alert_flush

_HOURLY = "0 * * * *"


async def _patch_cadence(
    sync_db_path: Path,
    slug: str,
    destination_id: uuid.UUID,
    *,
    cron: str | None,
) -> AlertDestinationResponse:
    """Drive the REAL service call an operator's PATCH would.

    Through ``update_destination`` rather than a hand-written UPDATE, because the
    whole fix is what that function does around the column write — a test that
    cleared the cadence itself would pass with the fix reverted.

    The async engine is disposed before returning so no aiosqlite connection is
    still holding the file when the sync worker paths run next.
    """
    engine = create_async_engine(f"sqlite+aiosqlite:///{sync_db_path}")
    enable_sqlite_foreign_keys(engine.sync_engine)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            return await update_destination(
                session,
                slug,
                destination_id,
                AlertDestinationUpdate(delivery_schedule_cron=cron),
            )
    finally:
        await engine.dispose()


def _run_flush(
    monkeypatch: pytest.MonkeyPatch,
    factory: sessionmaker[Session],
) -> tuple[dict[str, int], list[str]]:
    """One flush tick, capturing both dispatch routes."""
    enqueued: list[str] = []
    digests: list[str] = []
    from tripl.worker.tasks import alert_digest_send as digest_module
    from tripl.worker.tasks import alerts as alerts_module

    set_worker_session_factory(factory)
    monkeypatch.setattr(
        alerts_module.send_alert_delivery,
        "delay",
        lambda delivery_id: enqueued.append(delivery_id),
    )
    monkeypatch.setattr(
        digest_module.send_alert_digest,
        "delay",
        lambda delivery_ids: digests.extend(list(delivery_ids)),
    )
    result = alert_flush.flush_due_alert_digests.run()
    return result, enqueued + digests


# ── the transition ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_clearing_the_cadence_discards_a_held_scope_nobody_was_told_about(
    sync_db_path: Path,
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The NULL half of the split: the immediate path can re-deliver, so it owns it.

    Reverting the fix leaves the row in place and the card still reading
    ``1 held`` for a destination that has no window left to hold it for — and
    the scope then arrives twice, once from each path.

    This destination has never shipped a digest, which is the ONLY condition
    under which discarding a held row is free. The stamped case is the sibling
    test below.
    """
    with sync_session_factory() as session:
        project, config, destinations, event_type = _seed(session, cron=_DAILY)
        _fire_anomaly(session, config, event_type)
    _collect(sync_session_factory, config.id)

    with sync_session_factory() as session:
        assert len(session.execute(select(AlertPendingItem)).scalars().all()) == 1
        state = session.execute(select(AlertRuleState)).scalars().one()
        # The precondition that makes the double send possible at all, and the
        # precondition for discarding the row: nothing has SENT this scope, so
        # nothing stamped this column and dispatch's gate fires on the NULL.
        assert state.last_notified_at is None

    response = await _patch_cadence(sync_db_path, project.slug, destinations[0].id, cron=None)

    assert response.delivery_schedule_cron is None
    assert response.next_digest_at is None
    assert response.last_digest_at is None
    # The `12 held` badge is backed by this count, and it must not go on
    # promising a digest that will never be assembled.
    assert response.held_count == 0

    with sync_session_factory() as session:
        assert session.execute(select(AlertPendingItem)).scalars().all() == []
        # Rule states SURVIVE, unlike the disable path. Off a cadence,
        # `last_notified_at` is the rate limiter, so dropping these rows would
        # re-announce every scope the last digest already reported.
        surviving = session.execute(select(AlertRuleState)).scalars().one()
        assert surviving.last_notified_at is None
        assert surviving.is_active is True


@pytest.mark.asyncio
async def test_a_held_scope_is_delivered_exactly_once_after_the_switch(
    sync_db_path: Path,
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The defect itself: both paths used to ship the same scope.

    Runs the two of them in the order production does — the flusher beats every
    60s, ``check-metrics-due`` every 300s — and counts what the operator
    actually receives.

    With the discard reverted this fails three ways: the drain arm mints a
    digest (``flushed == 1`` and one enqueued id), the next collection mints an
    immediate delivery off the same NULL ``last_notified_at``, and the totals
    come to two deliveries carrying two items for ONE scope.
    """
    with sync_session_factory() as session:
        project, config, destinations, event_type = _seed(session, cron=_DAILY)
        _fire_anomaly(session, config, event_type)
    assert _collect(sync_session_factory, config.id) == []

    await _patch_cadence(sync_db_path, project.slug, destinations[0].id, cron=None)

    # (1) The flusher's next tick. It has nothing to drain, because the
    # transition already handed these scopes to the immediate path.
    result, enqueued = _run_flush(monkeypatch, sync_session_factory)
    assert result["flushed"] == 0
    assert result["deliveries"] == 0
    assert enqueued == []
    assert result["swept"] == 0

    # (2) The next collection. THIS is the path that delivers the held scope,
    # and it fires on the NULL `last_notified_at` regardless of the 1440-minute
    # cooldown.
    delivery_ids = _collect(sync_session_factory, config.id)
    assert len(delivery_ids) == 1

    with sync_session_factory() as session:
        deliveries = session.execute(select(AlertDelivery)).scalars().all()
        assert len(deliveries) == 1
        items = session.execute(select(AlertDeliveryItem)).scalars().all()
        assert len(items) == 1
        assert items[0].scope_ref == str(event_type.id)
        # Minted by the immediate path, not by a digest: `_create_deliveries`
        # stamps `digest` into the snapshot only when the flush calls it.
        snapshot = deliveries[0].payload_snapshot
        assert isinstance(snapshot, dict)
        assert snapshot.get("digest") is None
        assert session.execute(select(AlertPendingItem)).scalars().all() == []


@pytest.mark.asyncio
async def test_clearing_the_cadence_keeps_an_incident_whose_scope_a_digest_stamped(
    sync_db_path: Path,
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other half of the split — the half "still NULL" got wrong.

    "A held scope has never been sent" holds only until this destination ships
    its FIRST digest: ``alert_digest_send`` calls ``alerts._stamp_rule_state``
    for every member of a sent digest, exactly as the immediate path does, so
    from then on every scope that digest reported carries a non-NULL
    ``last_notified_at``.

    ``AlertRuleState`` has no direction column while the buffer is keyed per
    direction, so the scope's NEXT movement buffers a SECOND, distinct incident
    — its own ``correlation_group_id``, its own Inbox card — on top of that
    stamp. Discard it and nothing re-offers it: dispatch's gate then wants a
    strictly newer bucket (``last_anomaly_bucket`` was already advanced while
    buffering) AND an elapsed cooldown (1440 minutes here). Step (4) runs that
    argument rather than asserting it.

    Revert the ``~already_notified`` predicate on the DELETE in
    ``_alerting_destinations.update_destination`` — discard the whole buffer
    again, as the "still NULL" premise said was safe — and this goes red three
    times: ``held_count``, the surviving row, and the drain arm's delivery.
    """
    with sync_session_factory() as session:
        project, config, destinations, event_type = _seed(session, cron=_HOURLY)
        # Put an hourly window in the past so the digest below actually fires;
        # `_seed` hands out a fresh watermark precisely to stop that happening.
        destinations[0].last_flushed_at = datetime.now(UTC) - timedelta(hours=2)
        session.commit()
        _fire_anomaly(session, config, event_type)
    assert _collect(sync_session_factory, config.id) == []

    # (1) The cadence fires and its digest is SENT. `_run_flush` stubs the send
    # task, so the two lines of its sent block that this test turns on are run
    # here directly — `alert_digest_send` sets `delivery.sent_at` and then calls
    # `_stamp_rule_state(session, delivery)` for every member.
    result, _enqueued = _run_flush(monkeypatch, sync_session_factory)
    assert result["flushed"] == 1
    with sync_session_factory() as session:
        from tripl.worker.tasks.alerts import _stamp_rule_state

        digest = session.execute(select(AlertDelivery)).scalars().one()
        digest_id = digest.id
        digest.sent_at = datetime.now(UTC) - timedelta(minutes=30)
        _stamp_rule_state(session, digest)
        session.commit()
        stamped = session.execute(select(AlertRuleState)).scalars().one()
        # From here the "a held scope's clock is still NULL" premise is false
        # for this scope, on a destination that is still on its cadence.
        assert stamped.last_notified_at is not None
        assert session.execute(select(AlertPendingItem)).scalars().all() == []

    # (2) The scope FLIPS. The drop is a different incident, and it buffers on
    # top of the state row the spike above stamped, because that row carries no
    # direction to tell the two apart.
    with sync_session_factory() as session:
        _fire_anomaly(
            session,
            config,
            event_type,
            actual=2.0,
            direction="drop",
            bucket=_BUCKET + timedelta(hours=1),
        )
    assert _collect(sync_session_factory, config.id) == []
    with sync_session_factory() as session:
        held = session.execute(select(AlertPendingItem)).scalars().one()
        assert held.direction == "drop"

    # (3) The operator switches to Immediately, precisely to stop waiting an
    # hour for this drop.
    response = await _patch_cadence(sync_db_path, project.slug, destinations[0].id, cron=None)

    assert response.delivery_schedule_cron is None
    # KEPT, where the never-notified row of the sibling test above is discarded.
    assert response.held_count == 1
    with sync_session_factory() as session:
        surviving = session.execute(select(AlertPendingItem)).scalars().one()
        assert surviving.direction == "drop"

    # (4) The immediate path CANNOT deliver this one, which is why discarding
    # the row loses the incident outright instead of handing it over: the stamp
    # defeats the NULL short-circuit, the bucket is not newer than the one
    # buffering already recorded, and the cooldown has 1440 minutes to run.
    assert _collect(sync_session_factory, config.id) == []

    # (5) The drain arm delivers it, once, with the numbers it was buffered
    # with.
    result, enqueued = _run_flush(monkeypatch, sync_session_factory)
    assert result["flushed"] == 1
    assert len(enqueued) == 1
    with sync_session_factory() as session:
        deliveries = session.execute(select(AlertDelivery)).scalars().all()
        assert len(deliveries) == 2
        drained = next(delivery for delivery in deliveries if delivery.id != digest_id)
        assert [item.direction for item in drained.items] == ["drop"]
        assert session.execute(select(AlertPendingItem)).scalars().all() == []


@pytest.mark.asyncio
async def test_changing_between_two_cadences_still_keeps_what_is_held(
    sync_db_path: Path,
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The discard is for cadence -> NULL only.

    Daily -> hourly still HAS a next window, and the refreshed watermark starts
    its clock there, so the held alerts are delivered on the new schedule. A
    discard widened to every cadence change would silently drop them, and this
    is what says so.
    """
    with sync_session_factory() as session:
        project, config, destinations, event_type = _seed(session, cron=_DAILY)
        _fire_anomaly(session, config, event_type)
    _collect(sync_session_factory, config.id)

    response = await _patch_cadence(sync_db_path, project.slug, destinations[0].id, cron=_HOURLY)

    assert response.delivery_schedule_cron == _HOURLY
    assert response.held_count == 1
    assert response.last_digest_at is not None
    assert response.next_digest_at is not None
    with sync_session_factory() as session:
        assert len(session.execute(select(AlertPendingItem)).scalars().all()) == 1


@pytest.mark.asyncio
async def test_clearing_one_cadence_leaves_another_destination_holding(
    sync_db_path: Path,
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The discard is scoped to the destination whose column changed.

    Two destinations on one project hold the same scope independently; losing
    the WHERE clause would empty a destination nobody touched, and on a daily
    cadence that is a day of alerts gone with no trace.
    """
    with sync_session_factory() as session:
        project, config, destinations, event_type = _seed(session, cron=_DAILY, destination_count=2)
        _fire_anomaly(session, config, event_type)
    _collect(sync_session_factory, config.id)

    with sync_session_factory() as session:
        assert len(session.execute(select(AlertPendingItem)).scalars().all()) == 2

    switched, untouched = destinations[0], destinations[1]
    await _patch_cadence(sync_db_path, project.slug, switched.id, cron=None)

    with sync_session_factory() as session:
        remaining = session.execute(select(AlertPendingItem)).scalars().all()
        assert len(remaining) == 1
        assert remaining[0].destination_id == untouched.id


# ── the backstop ──────────────────────────────────────────────────────────


def test_the_drain_arm_still_ships_a_buffer_that_outlived_the_switch(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rows that commit AFTER the transition are still the flusher's to deliver.

    ``collect_metrics`` reads the cadence at dispatch time and commits minutes
    later, so a collection already in flight when the operator saves writes its
    buffer rows against a destination that no longer has a cadence. The
    scheduled loop only looks at destinations that HAVE one, so without this arm
    those rows would sit until the 14-day sweep dropped them.

    The cadence is cleared on the row directly here, deliberately: that is
    exactly the state the race leaves behind, and it is the one case the service
    never saw. Deleting the drain arm — the tempting "simplification" once the
    service settles the buffer itself — turns this red.
    """
    with sync_session_factory() as session:
        _project, config, destinations, event_type = _seed(session, cron=_DAILY)
        _fire_anomaly(session, config, event_type)
    _collect(sync_session_factory, config.id)

    with sync_session_factory() as session:
        # NOT through the service: this models the in-flight collection, whose
        # rows land after the column was already cleared.
        raced = session.get(AlertDestination, destinations[0].id)
        assert raced is not None
        raced.delivery_schedule_cron = None
        session.commit()
        assert len(session.execute(select(AlertPendingItem)).scalars().all()) == 1

    result, enqueued = _run_flush(monkeypatch, sync_session_factory)

    assert result["flushed"] == 1
    assert len(enqueued) == 1
    with sync_session_factory() as session:
        assert len(session.execute(select(AlertDelivery)).scalars().all()) == 1
        assert session.execute(select(AlertPendingItem)).scalars().all() == []
        refreshed = session.get(AlertDestination, destinations[0].id)
        assert refreshed is not None
        assert refreshed.last_flushed_at is None


def test_the_drain_arm_does_not_filter_on_the_notification_clock(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rejected alternative, pinned so it is not adopted later.

    "Skip buffered rows whose scope has been notified since they were buffered"
    reads like a cheap guard against the double send. It is not available:
    ``AlertRuleState`` carries no direction while a buffered row does, so a
    buffered DROP shares its state row with the SPIKE that was just delivered
    and the predicate would destroy an incident that was never sent and that
    nothing re-offers — the trap ``dispatch._buffer_pending_items`` argues in
    full.

    Here the scope's state is stamped as freshly notified and the buffered row
    is older than the stamp. It must still ship.
    """
    with sync_session_factory() as session:
        _project, config, destinations, event_type = _seed(session, cron=_DAILY)
        _fire_anomaly(session, config, event_type)
    _collect(sync_session_factory, config.id)

    with sync_session_factory() as session:
        state = session.execute(select(AlertRuleState)).scalars().one()
        state.last_notified_at = datetime.now(UTC) + timedelta(hours=1)
        buffered = session.execute(select(AlertPendingItem)).scalars().one()
        assert buffered.updated_at is not None
        switched = session.get(AlertDestination, destinations[0].id)
        assert switched is not None
        switched.delivery_schedule_cron = None
        session.commit()

    result, enqueued = _run_flush(monkeypatch, sync_session_factory)

    assert result["flushed"] == 1
    assert len(enqueued) == 1
    with sync_session_factory() as session:
        assert len(session.execute(select(AlertDelivery)).scalars().all()) == 1


def test_the_drain_arm_honours_a_rule_mute(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The backstop is a delivery path, so a muted monitor silences it too.

    The drain arm mints its digest through ``_build_digest`` rather than
    shortcutting to ``_create_deliveries``, and that function re-reads
    ``AlertRule.muted_until`` for every group it assembles. Take the check out
    (or let the drain arm skip the function) and muting a monitor, then
    switching its destination back to "Immediately", ships the whole held
    buffer within a minute — the mute DELIVERING the alerts it was pressed to
    suppress, on the one path the operator had no reason to expect.

    A skipped group is still claimed and deleted, so the rows do not sit
    waiting to arrive in the first digest after the mute lapses.
    """
    with sync_session_factory() as session:
        _project, config, destinations, event_type = _seed(session, cron=_DAILY)
        _fire_anomaly(session, config, event_type)
    _collect(sync_session_factory, config.id)

    with sync_session_factory() as session:
        assert len(session.execute(select(AlertPendingItem)).scalars().all()) == 1
        # The race the drain arm exists for, plus a mute pressed during the
        # hold window: the buffer predates both.
        raced = session.get(AlertDestination, destinations[0].id)
        assert raced is not None
        raced.delivery_schedule_cron = None
        rule = session.execute(select(AlertRule)).scalars().one()
        rule.muted_until = datetime.now(UTC) + timedelta(hours=6)
        session.commit()

    result, enqueued = _run_flush(monkeypatch, sync_session_factory)

    assert result["flushed"] == 0
    assert result["deliveries"] == 0
    assert enqueued == []
    # Not the 14-day sweep either: these rows are minutes old, and the mute is
    # what dropped them.
    assert result["swept"] == 0
    with sync_session_factory() as session:
        assert session.execute(select(AlertDelivery)).scalars().all() == []
        assert session.execute(select(AlertPendingItem)).scalars().all() == []


# ── a cadence replaces the rule's cooldown ────────────────────────────────


@pytest.mark.parametrize("quiet_in_between", [False, True], ids=["still-open", "reopened"])
@pytest.mark.parametrize("cron", [None, _DAILY], ids=["immediate", "cadence"])
def test_a_scope_inside_its_cooldown_is_held_for_the_digest_but_not_sent_now(
    sync_session_factory: sessionmaker[Session],
    cron: str | None,
    quiet_in_between: bool,
) -> None:
    """The cooldown limits immediate sends only, on both gates that read it.

    A scope reported moments ago fires again on a newer bucket, either while its
    incident is open or after it closed. An immediate destination stays silent
    for the 1440-minute cooldown; one on a cadence buffers the firing, because
    its schedule is the limiter.
    """
    with sync_session_factory() as session:
        _project, config, _destinations, event_type = _seed(session, cron=cron)
        _fire_anomaly(session, config, event_type)
    _collect(sync_session_factory, config.id)

    with sync_session_factory() as session:
        state = session.execute(select(AlertRuleState)).scalars().one()
        state.last_notified_at = datetime.now(UTC)
        if quiet_in_between:
            state.is_active = False
            state.closed_at = datetime.now(UTC)
        session.execute(delete(AlertPendingItem))
        session.commit()
        _fire_anomaly(session, config, event_type, bucket=_BUCKET + timedelta(hours=1))

    assert _collect(sync_session_factory, config.id) == []

    with sync_session_factory() as session:
        held = session.execute(select(AlertPendingItem)).scalars().all()
        assert len(held) == (0 if cron is None else 1)
        assert session.execute(select(AlertRuleState)).scalars().one().is_active is True
