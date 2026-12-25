"""How a rule state and its incident open, close, suppress and reopen."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.bucketing import to_utc
from tripl.models.alert_correlation_state import AlertCorrelationState
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.event import Event
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.tests._metrics_world import (
    _ANOMALY_BASE,
    _seed_alert_rule,
    _seed_anomaly_scan_state,
    _seed_drop_anomaly,
)
from tripl.tests._metrics_world import source_never_late as source_never_late
from tripl.worker.tasks.metrics import dispatch as metrics_dispatch


def test_correlation_group_id_is_the_same_across_buckets() -> None:
    """The group is the INCIDENT, not the hour it was last seen.

    With the bucket in the key, every collection minted a group the user had
    never acted on, so acknowledging/resolving/muting in the inbox silenced
    exactly the delivery already in hand and the next hour alerted again.
    """
    from tripl.worker.tasks.metrics.dispatch import _correlation_group_id

    scan_config_id = uuid.uuid4()
    rule_id = uuid.uuid4()
    scope = {"scope_type": "event", "scope_ref": str(uuid.uuid4())}

    first = _correlation_group_id(
        scan_config_id=scan_config_id, rule_id=rule_id, direction="drop", **scope
    )
    second = _correlation_group_id(
        scan_config_id=scan_config_id, rule_id=rule_id, direction="drop", **scope
    )
    assert first == second

    # Direction still separates incidents: a spike is not the drop you acked.
    spike = _correlation_group_id(
        scan_config_id=scan_config_id, rule_id=rule_id, direction="spike", **scope
    )
    assert spike != first
    # And so does the rule.
    other_rule = _correlation_group_id(
        scan_config_id=scan_config_id, rule_id=uuid.uuid4(), direction="drop", **scope
    )
    assert other_rule != first


def test_correlation_group_id_separates_scopes() -> None:
    """One inbox action must not silence every other scope of the rule.

    Keyed on scan_config:rule:direction alone, ``_SUPPRESSING_INBOX_STATUSES``
    gated all of them together and ``_reopen_closed_incidents`` could not release
    them, because it waited for a scope that suppression was keeping alive. On
    prod one operator note covered 7 unrelated scopes under group bd6c96f5.
    """
    from tripl.worker.tasks.metrics.dispatch import _correlation_group_id

    scan_config_id = uuid.uuid4()
    rule_id = uuid.uuid4()

    def group(scope_type: str, scope_ref: str) -> uuid.UUID:
        return _correlation_group_id(
            scan_config_id=scan_config_id,
            rule_id=rule_id,
            scope_type=scope_type,
            scope_ref=scope_ref,
            direction="drop",
        )

    first_event = str(uuid.uuid4())
    second_event = str(uuid.uuid4())
    assert group("event", first_event) != group("event", second_event)
    # The scope_type is part of it too: an event and an event_type can share a ref.
    assert group("event", first_event) != group("event_type", first_event)


def test_acknowledged_groups_are_suppressed(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Acknowledge must stop re-delivery, like resolve/mute already did.

    It was the one inbox action with no effect on delivery at all, so an
    operator who acked an incident kept being paged for it every hour.
    """
    from tripl.models.alert_correlation_state import AlertCorrelationState
    from tripl.worker.tasks.metrics.dispatch import _suppressed_correlation_group_ids

    with sync_session_factory() as session:
        project = Project(name="Ack", slug="ack-suppression", description="")
        session.add(project)
        session.flush()
        acknowledged = uuid.uuid4()
        still_open = uuid.uuid4()
        session.add_all(
            [
                AlertCorrelationState(
                    project_id=project.id,
                    correlation_group_id=acknowledged,
                    status="acknowledged",
                ),
                AlertCorrelationState(
                    project_id=project.id,
                    correlation_group_id=still_open,
                    status="open",
                ),
            ]
        )
        session.flush()

        suppressed = _suppressed_correlation_group_ids(session, project_id=project.id)

    assert acknowledged in suppressed
    assert still_open not in suppressed


def test_closing_an_incident_reopens_its_inbox_decision(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Suppression must not outlive the incident, or it would be permanent.

    Acknowledging a drop silences that scope's drops — but only until the scope
    stops firing. The next drop is a new incident and has to alert. A scope that
    is STILL firing keeps its decision: it is the same incident.
    """
    from tripl.models.alert_correlation_state import AlertCorrelationState
    from tripl.worker.tasks.metrics.dispatch import (
        _correlation_group_id,
        _reopen_closed_incidents,
    )

    with sync_session_factory() as session:
        project = Project(name="Reopen", slug="reopen-incident", description="")
        session.add(project)
        session.flush()
        scan_config_id = uuid.uuid4()
        rule_id = uuid.uuid4()
        closed_scope = ("event", str(uuid.uuid4()))
        firing_scope = ("event", str(uuid.uuid4()))
        group_id = _correlation_group_id(
            scan_config_id=scan_config_id,
            rule_id=rule_id,
            scope_type=closed_scope[0],
            scope_ref=closed_scope[1],
            direction="drop",
        )
        still_firing_group_id = _correlation_group_id(
            scan_config_id=scan_config_id,
            rule_id=rule_id,
            scope_type=firing_scope[0],
            scope_ref=firing_scope[1],
            direction="drop",
        )
        unrelated = uuid.uuid4()
        session.add_all(
            [
                AlertCorrelationState(
                    project_id=project.id,
                    correlation_group_id=group_id,
                    status="acknowledged",
                ),
                AlertCorrelationState(
                    project_id=project.id,
                    correlation_group_id=still_firing_group_id,
                    status="acknowledged",
                ),
                AlertCorrelationState(
                    project_id=project.id,
                    correlation_group_id=unrelated,
                    status="acknowledged",
                ),
            ]
        )
        session.flush()

        _reopen_closed_incidents(
            session,
            project_id=project.id,
            scan_config_id=scan_config_id,
            rule_id=rule_id,
            scope_keys=[closed_scope],
        )
        session.flush()

        states = {
            state.correlation_group_id: state.status
            for state in session.execute(select(AlertCorrelationState)).scalars()
        }

    assert states[group_id] == "open"
    # The rule's other scope is still firing; its decision stands.
    assert states[still_firing_group_id] == "acknowledged"
    # Another rule's decision is untouched.
    assert states[unrelated] == "acknowledged"


def test_closing_an_incident_does_not_cancel_a_timed_mute(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """ "Muted until T" outlives the incident; "acknowledged" does not.

    Reopening on quiet killed a seven-day mute the moment the signal paused for
    one collection, and the incident paged the user again hours later.
    A LAPSED mute still reopens — that path lives in
    _suppressed_correlation_group_ids.
    """
    from tripl.models.alert_correlation_state import AlertCorrelationState
    from tripl.worker.tasks.metrics.dispatch import (
        _correlation_group_id,
        _reopen_closed_incidents,
    )

    with sync_session_factory() as session:
        project = Project(name="Mute", slug="mute-survives", description="")
        session.add(project)
        session.flush()
        scan_config_id = uuid.uuid4()
        rule_id = uuid.uuid4()
        scope = ("event", str(uuid.uuid4()))
        group_id = _correlation_group_id(
            scan_config_id=scan_config_id,
            rule_id=rule_id,
            scope_type=scope[0],
            scope_ref=scope[1],
            direction="drop",
        )
        lapsed_id = _correlation_group_id(
            scan_config_id=scan_config_id,
            rule_id=rule_id,
            scope_type=scope[0],
            scope_ref=scope[1],
            direction="spike",
        )
        now = datetime.now(UTC)
        session.add_all(
            [
                AlertCorrelationState(
                    project_id=project.id,
                    correlation_group_id=group_id,
                    status="muted",
                    muted_until=now + timedelta(days=7),
                ),
                AlertCorrelationState(
                    project_id=project.id,
                    correlation_group_id=lapsed_id,
                    status="muted",
                    muted_until=now - timedelta(minutes=1),
                ),
            ]
        )
        session.flush()

        _reopen_closed_incidents(
            session,
            project_id=project.id,
            scan_config_id=scan_config_id,
            rule_id=rule_id,
            scope_keys=[scope],
        )
        session.flush()

        states = {
            state.correlation_group_id: (state.status, state.muted_until)
            for state in session.execute(select(AlertCorrelationState)).scalars()
        }

    assert states[group_id][0] == "muted"
    assert states[group_id][1] is not None
    assert states[lapsed_id] == ("open", None)


def test_closing_an_incident_does_not_cancel_an_indefinite_mute(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A NULL ``muted_until`` is "muted until I unmute", not "expired long ago".

    The timed mute above survives a quiet collection; the INDEFINITE one is the
    case a fall-through hurts most, because its release is a deliberate human
    act and nothing downstream would ever restore the row. The old check read
    ``muted_until is not None and muted_until > now``, which answers False for a
    NULL and silently reopened the strongest mute in the product on the first
    quiet scan.

    The other two rows pin that the fix did not over-correct: a LAPSED mute and
    an ACKNOWLEDGE must still reset, or "do not tell me before T" and "I am on
    this incident" would both become permanent by accident.
    """
    from tripl.models.alert_correlation_state import AlertCorrelationState
    from tripl.worker.tasks.metrics.dispatch import (
        _correlation_group_id,
        _reopen_closed_incidents,
    )

    with sync_session_factory() as session:
        project = Project(name="Forever", slug="mute-forever", description="")
        session.add(project)
        session.flush()
        scan_config_id = uuid.uuid4()
        rule_id = uuid.uuid4()
        scope = ("event", str(uuid.uuid4()))
        other_scope = ("event", str(uuid.uuid4()))

        def group(scope_key: tuple[str, str], direction: str) -> uuid.UUID:
            return _correlation_group_id(
                scan_config_id=scan_config_id,
                rule_id=rule_id,
                scope_type=scope_key[0],
                scope_ref=scope_key[1],
                direction=direction,
            )

        # AnomalyDirection is spike|drop, so one scope carries exactly two
        # groups — enough to sit the indefinite and the lapsed mute side by side
        # under a single set of scope_keys.
        indefinite_id = group(scope, "drop")
        lapsed_id = group(scope, "spike")
        acknowledged_id = group(other_scope, "drop")
        now = datetime.now(UTC)
        session.add_all(
            [
                AlertCorrelationState(
                    project_id=project.id,
                    correlation_group_id=indefinite_id,
                    status="muted",
                    muted_until=None,
                ),
                AlertCorrelationState(
                    project_id=project.id,
                    correlation_group_id=lapsed_id,
                    status="muted",
                    muted_until=now - timedelta(minutes=1),
                ),
                AlertCorrelationState(
                    project_id=project.id,
                    correlation_group_id=acknowledged_id,
                    status="acknowledged",
                ),
            ]
        )
        session.flush()

        _reopen_closed_incidents(
            session,
            project_id=project.id,
            scan_config_id=scan_config_id,
            rule_id=rule_id,
            scope_keys=[scope, other_scope],
        )
        session.flush()

        states = {
            state.correlation_group_id: (state.status, state.muted_until)
            for state in session.execute(select(AlertCorrelationState)).scalars()
        }

    assert states[indefinite_id] == ("muted", None)
    assert states[lapsed_id] == ("open", None)
    assert states[acknowledged_id] == ("open", None)


def test_indefinitely_muted_groups_stay_suppressed_and_are_never_lapsed(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The mute lifecycle lives here, and a NULL expiry must never run out.

    ``_suppressed_correlation_group_ids`` is the one place that expires a mute,
    and it is ALREADY null-correct — so this test passes on the code it was
    written against. It is a regression lock, not a reproduction: the instinct
    when fixing the sibling check in ``_reopen_closed_incidents`` is to make this
    one "symmetric" by writing ``muted_until is None or muted_until <= now``,
    which would expire every indefinite mute on the very next collection while
    every other test still passed and the API still reported the mute as taken.
    Nothing else pins this line's NULL behaviour.

    The lapsed row is asserted alongside it so a fix in the other direction —
    never expiring anything — cannot pass either.
    """
    from tripl.models.alert_correlation_state import AlertCorrelationState
    from tripl.worker.tasks.metrics.dispatch import _suppressed_correlation_group_ids

    with sync_session_factory() as session:
        project = Project(name="Suppress", slug="mute-suppression", description="")
        session.add(project)
        session.flush()
        indefinite = uuid.uuid4()
        lapsed = uuid.uuid4()
        still_open = uuid.uuid4()
        now = datetime.now(UTC)
        session.add_all(
            [
                AlertCorrelationState(
                    project_id=project.id,
                    correlation_group_id=indefinite,
                    status="muted",
                    muted_until=None,
                ),
                AlertCorrelationState(
                    project_id=project.id,
                    correlation_group_id=lapsed,
                    status="muted",
                    muted_until=now - timedelta(minutes=1),
                ),
                AlertCorrelationState(
                    project_id=project.id,
                    correlation_group_id=still_open,
                    status="open",
                ),
            ]
        )
        session.flush()

        suppressed = _suppressed_correlation_group_ids(session, project_id=project.id)
        session.flush()

        states = {
            state.correlation_group_id: (state.status, state.muted_until)
            for state in session.execute(select(AlertCorrelationState)).scalars()
        }

    assert indefinite in suppressed
    assert states[indefinite] == ("muted", None)
    # A mute with an expiry still runs out here, and reopening it is this
    # function's job — not _reopen_closed_incidents'.
    assert lapsed not in suppressed
    assert states[lapsed] == ("open", None)
    assert still_open not in suppressed


def _seed_closed_alert_state(
    session: Session,
    rule: AlertRule,
    config: ScanConfig,
    event: Event,
    *,
    last_notified_at: datetime,
    last_anomaly_bucket: datetime,
) -> AlertRuleState:
    state = AlertRuleState(
        id=uuid.uuid4(),
        rule_id=rule.id,
        scan_config_id=config.id,
        scope_type="event",
        scope_ref=str(event.id),
        is_active=False,
        opened_at=last_notified_at,
        closed_at=last_notified_at,
        last_anomaly_bucket=last_anomaly_bucket,
        last_notified_at=last_notified_at,
    )
    session.add(state)
    return state


def test_reactivation_inside_the_cooldown_reopens_the_state_without_alerting(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Reopening a closed scope is the normal path, so it has to honour the cooldown.

    A volume scope is a candidate for a bounded run of collections per anomaly
    bucket and then closes, so its next anomaly arrives at a CLOSED state — over
    a 24h replay of live data 406 of 436 sends (93%) came in through
    reactivation and none through the cooldown branch. While reactivation
    ignored ``last_notified_at``, cooldown_minutes changed nothing at any value.
    """
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=_ANOMALY_BASE)
        rule = _seed_alert_rule(session, config)
        session.flush()
        head = _ANOMALY_BASE + timedelta(hours=9)
        _seed_drop_anomaly(session, config, event, bucket=head - timedelta(hours=2))
        _seed_closed_alert_state(
            session,
            rule,
            config,
            event,
            # cooldown_minutes is 1440 on the seeded rule.
            last_notified_at=datetime.now(UTC) - timedelta(hours=1),
            last_anomaly_bucket=head - timedelta(hours=6),
        )
        session.commit()

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        state = session.execute(select(AlertRuleState)).scalar_one()

        assert delivery_ids == []
        assert session.execute(select(AlertDeliveryItem)).scalars().all() == []
        # The scope IS firing again — the state has to say so, or the monitor
        # reads as quiet while it is silenced.
        assert state.is_active is True
        assert state.closed_at is None
        assert to_utc(state.last_anomaly_bucket) == head - timedelta(hours=2)


def test_reactivation_after_the_cooldown_alerts_again(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The case the reactivation branch exists for still fires.

    A scope that genuinely closed and reopens long after has to alert; gating on
    elapsed time rather than the ``is_active`` flag is what keeps that working.
    """
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=_ANOMALY_BASE)
        rule = _seed_alert_rule(session, config)
        session.flush()
        head = _ANOMALY_BASE + timedelta(hours=9)
        _seed_drop_anomaly(session, config, event, bucket=head - timedelta(hours=2))
        _seed_closed_alert_state(
            session,
            rule,
            config,
            event,
            last_notified_at=datetime.now(UTC) - timedelta(days=3),
            last_anomaly_bucket=head - timedelta(days=3),
        )
        session.commit()

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        item = session.execute(select(AlertDeliveryItem)).scalar_one()

    assert len(delivery_ids) == 1
    assert item.scope_ref == str(event.id)


def _seed_acknowledged_group(
    session: Session,
    rule: AlertRule,
    config: ScanConfig,
    event: Event,
    *,
    acted_ago: timedelta = timedelta(hours=1),
    status: str = "acknowledged",
    direction: str = "drop",
) -> uuid.UUID:
    """Decide the inbox group a scope's ``direction`` firings belong to, ``acted_ago`` ago."""
    from tripl.models.alert_correlation_state import AlertCorrelationState

    group_id = metrics_dispatch._correlation_group_id(
        scan_config_id=config.id,
        rule_id=rule.id,
        scope_type="event",
        scope_ref=str(event.id),
        direction=direction,
    )
    session.add(
        AlertCorrelationState(
            project_id=config.project_id,
            correlation_group_id=group_id,
            status=status,
            acted_at=datetime.now(UTC) - acted_ago,
        )
    )
    return group_id


def _correlation_state(session: Session, group_id: uuid.UUID) -> AlertCorrelationState:
    session.expire_all()
    return session.execute(
        select(AlertCorrelationState).where(AlertCorrelationState.correlation_group_id == group_id)
    ).scalar_one()


def test_ack_survives_a_closed_scope_that_re_enters_on_the_acknowledged_reading(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The common case: the state is CLOSED while the scope fires in this run.

    A volume scope closes and re-enters on nearly every collection (93% of sends
    come through reactivation). Acknowledging while the state happens to be closed
    must hold: the reading that fires is OLDER than the acknowledgement, so it is
    the incident the person already took, not a new one.
    """
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=_ANOMALY_BASE)
        rule = _seed_alert_rule(session, config)
        session.flush()
        head = _ANOMALY_BASE + timedelta(hours=9)
        _seed_drop_anomaly(session, config, event, bucket=head - timedelta(hours=2))
        # Closed state, cooldown long elapsed: without the acknowledgement this
        # run would alert (test_reactivation_after_the_cooldown_alerts_again).
        _seed_closed_alert_state(
            session,
            rule,
            config,
            event,
            last_notified_at=datetime.now(UTC) - timedelta(days=3),
            last_anomaly_bucket=head - timedelta(days=3),
        )
        group_id = _seed_acknowledged_group(session, rule, config, event)
        session.commit()

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()
        state = _correlation_state(session, group_id)

        assert state.status == "acknowledged"
        assert state.reopened_at is None
        assert delivery_ids == []
        assert session.execute(select(AlertDeliveryItem)).scalars().all() == []


def test_ack_survives_a_scope_that_keeps_firing(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Acknowledging a scope that keeps firing must not un-acknowledge it.

    The state is ACTIVE: the scope never went quiet, so a newer bucket is the
    same incident continuing and the acknowledgement holds. Per-scope groups
    have no other live scope of the rule to veto a reset, so the release has to
    say outright that only a scope opening a NEW incident lets go.
    """
    from tripl.models.alert_correlation_state import AlertCorrelationState

    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=_ANOMALY_BASE)
        rule = _seed_alert_rule(session, config)
        session.flush()
        head = _ANOMALY_BASE + timedelta(hours=9)
        _seed_drop_anomaly(session, config, event, bucket=head - timedelta(hours=2))
        alert_state = _seed_closed_alert_state(
            session,
            rule,
            config,
            event,
            last_notified_at=datetime.now(UTC) - timedelta(days=3),
            last_anomaly_bucket=head - timedelta(days=3),
        )
        alert_state.is_active = True
        group_id = _seed_acknowledged_group(session, rule, config, event)
        session.commit()

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.flush()
        state = session.execute(
            select(AlertCorrelationState).where(
                AlertCorrelationState.correlation_group_id == group_id
            )
        ).scalar_one()

        assert state.status == "acknowledged"
        assert state.reopened_at is None
        assert delivery_ids == []
        assert session.execute(select(AlertDeliveryItem)).scalars().all() == []


def test_ack_is_kept_while_the_scope_is_quiet_and_released_by_its_next_firing(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """A quiet scope changes nothing; the NEW firing releases the decision, recorded.

    Releasing on the quiet collection flipped a resolved incident back to open
    with no new firing and no record. Suppression still must not be permanent:
    the scope's next firing, after the state closed, is a new incident, so it
    alerts and says so on the row.
    """
    from tripl.models.alert_correlation_state import AlertCorrelationState

    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=_ANOMALY_BASE)
        rule = _seed_alert_rule(session, config)
        session.flush()
        head = _ANOMALY_BASE + timedelta(hours=9)
        # No anomaly seeded at all: this scope is quiet on this run.
        _seed_closed_alert_state(
            session,
            rule,
            config,
            event,
            last_notified_at=datetime.now(UTC) - timedelta(days=3),
            last_anomaly_bucket=head - timedelta(days=3),
        )
        group_id = _seed_acknowledged_group(
            session, rule, config, event, acted_ago=timedelta(hours=6)
        )
        session.commit()

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()
        state = session.execute(
            select(AlertCorrelationState).where(
                AlertCorrelationState.correlation_group_id == group_id
            )
        ).scalar_one()
        assert state.status == "acknowledged"
        assert state.reopened_at is None
        assert delivery_ids == []

        # The scope fires again: a new incident, delivered, with the reason on the row.
        _seed_drop_anomaly(session, config, event, bucket=head - timedelta(hours=2))
        session.commit()
        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()
        session.expire_all()
        state = session.execute(
            select(AlertCorrelationState).where(
                AlertCorrelationState.correlation_group_id == group_id
            )
        ).scalar_one()
        assert len(delivery_ids) == 1
        assert state.status == "open"
        assert state.reopen_reason == "new_firing"
        assert state.reopened_at is not None


def test_a_firing_in_the_other_direction_does_not_release_a_resolved_incident(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """The release is per HANDLE (scope and direction), not per scope.

    A resolved ``spike`` incident stays resolved while the same scope opens a new
    ``drop``; otherwise the card says "reopened, it fired again" with no delivery
    on its own handle behind it.
    """
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=_ANOMALY_BASE)
        rule = _seed_alert_rule(session, config)
        session.flush()
        head = _ANOMALY_BASE + timedelta(hours=9)
        _seed_drop_anomaly(session, config, event, bucket=head - timedelta(hours=2))
        _seed_closed_alert_state(
            session,
            rule,
            config,
            event,
            last_notified_at=datetime.now(UTC) - timedelta(days=3),
            last_anomaly_bucket=head - timedelta(days=3),
        )
        spike_group = _seed_acknowledged_group(
            session,
            rule,
            config,
            event,
            acted_ago=timedelta(hours=8),
            status="resolved",
            direction="spike",
        )
        session.commit()

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()

        assert len(delivery_ids) == 1
        spike = _correlation_state(session, spike_group)
        assert spike.status == "resolved"
        assert spike.reopened_at is None and spike.reopen_reason is None


def test_a_muted_rule_does_not_reopen_the_incident_it_does_not_deliver(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Reopen only when the new firing is actually delivered or buffered."""
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=_ANOMALY_BASE)
        rule = _seed_alert_rule(session, config)
        rule.muted_until = datetime.now(UTC) + timedelta(days=1)
        session.flush()
        head = _ANOMALY_BASE + timedelta(hours=9)
        _seed_drop_anomaly(session, config, event, bucket=head - timedelta(hours=2))
        _seed_closed_alert_state(
            session,
            rule,
            config,
            event,
            last_notified_at=datetime.now(UTC) - timedelta(days=3),
            last_anomaly_bucket=head - timedelta(days=3),
        )
        group_id = _seed_acknowledged_group(
            session, rule, config, event, acted_ago=timedelta(hours=8), status="resolved"
        )
        session.commit()

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()

        assert delivery_ids == []
        state = _correlation_state(session, group_id)
        assert state.status == "resolved"
        assert state.reopened_at is None


def test_a_firing_swallowed_by_the_cooldown_still_releases_when_it_later_delivers(
    sync_session_factory: sessionmaker[Session],
) -> None:
    """Reactivated inside the cooldown, then firing past it -> delivered and reopened.

    The reactivation (a new incident) is swallowed by the cooldown, so nothing is
    released then. The later run has an ACTIVE state and no "opened" transition,
    but its incident began after the decision, so the decision must not keep
    silencing a scope that keeps firing.
    """
    with sync_session_factory() as session:
        config, _event_type, event = _seed_anomaly_scan_state(session, base=_ANOMALY_BASE)
        rule = _seed_alert_rule(session, config)
        session.flush()
        head = _ANOMALY_BASE + timedelta(hours=9)
        _seed_drop_anomaly(session, config, event, bucket=head - timedelta(hours=2))
        alert_state = _seed_closed_alert_state(
            session,
            rule,
            config,
            event,
            last_notified_at=datetime.now(UTC) - timedelta(hours=10),
            last_anomaly_bucket=head - timedelta(days=3),
        )
        group_id = _seed_acknowledged_group(
            session, rule, config, event, acted_ago=timedelta(hours=6), status="resolved"
        )
        session.commit()

        assert metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None) == []
        session.commit()
        state = _correlation_state(session, group_id)
        assert state.status == "resolved" and state.reopened_at is None

        # The cooldown has elapsed and the scope, still firing, reads as a newer
        # bucket than the one the state last saw.
        alert_state = session.get(AlertRuleState, alert_state.id)
        assert alert_state is not None and alert_state.is_active is True
        alert_state.last_notified_at = datetime.now(UTC) - timedelta(days=3)
        alert_state.last_anomaly_bucket = head - timedelta(days=3)
        session.commit()

        delivery_ids = metrics_dispatch._prepare_alert_deliveries(session, config, scan_job_id=None)
        session.commit()
        assert len(delivery_ids) == 1
        state = _correlation_state(session, group_id)
        assert state.status == "open"
        assert state.reopen_reason == "new_firing"
