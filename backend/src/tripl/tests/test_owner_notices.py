"""Owner notices through the notification centre and metric-owner subscriptions.

Covers:
1. Multi-item deliveries with two owners (one row per owner with only their items;
   percent metrics formatted with ``%``; detail lists both).
2. Retry/idempotency: re-run, ``already_sent``, unmute between runs, and crash
   recovery before notice creation.
3. Mutes on event, event type, and metric.
4. Centre-first deduplication (same bucket and digest span covering it).
5. Rule-first deduplication (owner excluded, other watcher still notified, owner
   of A who watches B still gets B).
6. Signal 6h throttle across centre -> rule (1h quiet, 7h notified).
7. Property drift and lifecycle deduplication in both orders, and drift notice
   not silencing a volume signal on the same event.
8. Two rules on one bucket vs same rule on a later bucket.
9. ``tell_owners`` failure (including ``SoftTimeLimitExceeded``) leaving single
   and digest deliveries ``sent``.
10. Former member exclusion and cross-project isolation.
11. Manual ask: self, muted (type or event), comment mentions left out of the
    cooldown, and a cooldown that survives a new headline. The rest of the ask is
    in ``test_owner_alert_routing``.
12. Metric-owner auto-subscriptions on create, update, bulk update, and migration.
"""

from __future__ import annotations

import importlib.util
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.api.deps import get_current_user
from tripl.main import app
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_rule import AlertRule
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
)
from tripl.models.event import Event
from tripl.models.event_type_owner import EventTypeOwner
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.notification import Notification
from tripl.models.organization import DEFAULT_ORG_ID, OrganizationMember
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.property_drift import PropertyDrift, PropertyDriftKind, PropertyDriftScan
from tripl.models.scan_config import ScanConfig
from tripl.models.subscription import Subscription
from tripl.models.user import User
from tripl.models.variable import Variable
from tripl.services.alerting import owner_notices
from tripl.services.alerting.candidates import lifecycle_scope_ref
from tripl.services.notifications import already_told, notification_service, subscription_service
from tripl.tests._alert_digests import slack_post
from tripl.tests._alert_owners import BUCKET, World, _api_world, _build_world, _user
from tripl.tests._members import persisted_member_user
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.exceptions import SoftTimeLimitExceeded
from tripl.worker.tasks import alert_digest_send, alerts, notification_producers

_MIGRATION = (
    Path(__file__).resolve().parents[3] / "alembic" / "versions" / "f1c3e5a7b9d2_owner_notices.py"
)


@dataclass(frozen=True)
class _Env(World):
    """The shared world with Anna as the type's only owner, a second event and a watcher."""

    project_slug: str
    event_b_id: uuid.UUID
    watcher: uuid.UUID


def _seed(session: Session) -> _Env:
    domain = f"{uuid.uuid4().hex[:8]}.example.com"
    world = _build_world(session, email_domain=domain)
    session.execute(
        delete(EventTypeOwner).where(
            EventTypeOwner.event_type_id == world.event_type_id,
            EventTypeOwner.user_id != world.anna,
        )
    )
    project = session.get_one(Project, world.project_id)
    session.get_one(MetricDefinition, world.metric_id).unit = "%"
    event_b = Event(
        id=uuid.uuid4(),
        project_id=project.id,
        event_type_id=world.unowned_type_id,
        name="signup_done",
    )
    watcher = _user(session, f"watcher@{domain}", "Watcher")
    session.add_all(
        [
            event_b,
            OrganizationMember(organization_id=DEFAULT_ORG_ID, user_id=watcher, role="member"),
            ProjectMember(project_id=project.id, user_id=watcher, role="editor"),
        ]
    )
    session.commit()
    return _Env(**vars(world), project_slug=project.slug, event_b_id=event_b.id, watcher=watcher)


def _sent_delivery(
    session: Session,
    env: _Env,
    items: list[AlertDeliveryItem],
    *,
    rule_id: uuid.UUID | None = None,
    sent_at: datetime | None = None,
    status: str = "sent",
) -> uuid.UUID:
    moment = sent_at or datetime.now(UTC)
    delivery = AlertDelivery(
        id=uuid.uuid4(),
        project_id=env.project_id,
        scan_config_id=env.scan_config_id,
        destination_id=env.destination_id,
        rule_id=rule_id or env.rule_id,
        channel="slack",
        status=status,
        matched_count=len(items),
        payload_snapshot={},
        sent_at=moment if status == "sent" else None,
        created_at=moment,
    )
    session.add(delivery)
    session.flush()
    for item in items:
        item.delivery_id = delivery.id
        session.add(item)
    session.commit()
    return delivery.id


def _make_item(
    scope_type: str,
    scope_ref: str,
    scope_name: str,
    *,
    bucket: datetime | None = None,
    event_id: uuid.UUID | None = None,
    event_type_id: uuid.UUID | None = None,
    actual: float = 10.0,
    expected: float = 50.0,
    span_from: datetime | None = None,
    span_to: datetime | None = None,
) -> AlertDeliveryItem:
    return AlertDeliveryItem(
        id=uuid.uuid4(),
        scope_type=scope_type,
        scope_ref=scope_ref,
        scope_name=scope_name,
        event_id=event_id,
        event_type_id=event_type_id,
        bucket=bucket or BUCKET,
        span_from=span_from,
        span_to=span_to,
        direction="drop",
        actual_count=actual,
        expected_count=expected,
        absolute_delta=abs(actual - expected),
        percent_delta=abs(actual - expected) / expected * 100 if expected else 0.0,
        correlation_group_id=uuid.uuid4(),
    )


def _all_notices(
    factory: sessionmaker[Session], project_id: uuid.UUID, *, kind: str | None = None
) -> list[Notification]:
    with factory() as session:
        stmt = select(Notification).where(Notification.project_id == project_id)
        if kind is not None:
            stmt = stmt.where(Notification.kind == kind)
        return list(session.scalars(stmt.order_by(Notification.created_at, Notification.id)).all())


# 1. Several items, two owners
def test_several_items_two_owners_each_gets_only_their_items_and_percent_unit(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        env = _seed(session)
        delivery_id = _sent_delivery(
            session,
            env,
            [
                _make_item("event", str(env.event_id), "checkout_done", event_id=env.event_id),
                _make_item(
                    "event_type",
                    str(env.event_type_id),
                    "Checkout",
                    event_type_id=env.event_type_id,
                    bucket=BUCKET + timedelta(hours=1),
                ),
                _make_item(
                    "metric",
                    str(env.metric_id),
                    "Conversion rate",
                    actual=0.12,
                    expected=0.50,
                ),
            ],
        )

    with sync_session_factory() as session:
        owner_notices.tell_owners(session, delivery_id)

    notes = _all_notices(sync_session_factory, env.project_id, kind="owner_alert")
    by_user = {note.user_id: note for note in notes}
    assert set(by_user) == {env.anna, env.oleg}
    assert by_user[env.anna].title == "2 alerts on what you own"
    assert "checkout_done" in by_user[env.anna].body
    assert "Conversion rate" not in by_user[env.anna].body
    assert by_user[env.oleg].title == "Alert: Conversion rate"
    assert "12%" in by_user[env.oleg].body
    assert "checkout_done" not in by_user[env.oleg].body


# 2. Re-run, already_sent, unmute between runs, crash recovery
def test_rerun_unmute_between_runs_and_crash_recovery(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        env = _seed(session)
        # Anna mutes the event so she only hears about its type on the first pass.
        subscription_service.subscribe_sync(
            session,
            user_id=env.anna,
            project_id=env.project_id,
            entity_type="event",
            entity_id=env.event_id,
            reason="manual",
        )
        row = session.scalar(
            select(Subscription).where(
                Subscription.user_id == env.anna, Subscription.entity_id == env.event_id
            )
        )
        assert row is not None
        row.muted = True
        session.commit()
        delivery_id = _sent_delivery(
            session,
            env,
            [
                _make_item("event", str(env.event_id), "checkout_done", event_id=env.event_id),
                _make_item(
                    "event_type",
                    str(env.event_type_id),
                    "Checkout",
                    event_type_id=env.event_type_id,
                ),
            ],
        )

    with sync_session_factory() as session:
        owner_notices.tell_owners(session, delivery_id)
    [note] = _all_notices(sync_session_factory, env.project_id, kind="owner_alert")
    assert note.title == "Alert: Checkout"
    assert "checkout_done" not in note.body
    with sync_session_factory() as session:
        told = {
            item.scope_type: item.told_user_ids
            for item in session.scalars(
                select(AlertDeliveryItem).where(AlertDeliveryItem.delivery_id == delivery_id)
            )
        }
    assert told == {"event": [], "event_type": [str(env.anna)]}

    # Unmute the event and re-run: Anna is already in delivery's ``done`` set, so nothing new.
    with sync_session_factory() as session:
        sub = session.scalar(
            select(Subscription).where(
                Subscription.user_id == env.anna, Subscription.entity_id == env.event_id
            )
        )
        assert sub is not None
        sub.muted = False
        session.commit()
    with sync_session_factory() as session:
        owner_notices.tell_owners(session, delivery_id)
    assert alerts.send_alert_delivery.run(str(delivery_id))["status"] == "already_sent"
    assert len(_all_notices(sync_session_factory, env.project_id, kind="owner_alert")) == 1

    # A second delivery where the worker crashed before tell_owners: already_sent recovers it.
    with sync_session_factory() as session:
        crashed_id = _sent_delivery(
            session,
            env,
            [
                _make_item(
                    "metric",
                    str(env.metric_id),
                    "Conversion rate",
                    bucket=BUCKET + timedelta(hours=3),
                )
            ],
        )
    assert alerts.send_alert_delivery.run(str(crashed_id))["status"] == "already_sent"
    oleg_notes = [
        n
        for n in _all_notices(sync_session_factory, env.project_id, kind="owner_alert")
        if n.user_id == env.oleg
    ]
    assert len(oleg_notes) == 1


# 3. Muted event, type, metric
def test_muted_event_type_or_metric_omits_item_and_skips_when_all_muted(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        env = _seed(session)
        session.add_all(
            [
                Subscription(
                    user_id=env.anna,
                    project_id=env.project_id,
                    entity_type="event_type",
                    entity_id=env.event_type_id,
                    reasons=["owner"],
                    muted=True,
                ),
                Subscription(
                    user_id=env.oleg,
                    project_id=env.project_id,
                    entity_type="metric",
                    entity_id=env.metric_id,
                    reasons=["owner"],
                    muted=True,
                ),
            ]
        )
        session.commit()
        delivery_id = _sent_delivery(
            session,
            env,
            [
                _make_item("event", str(env.event_id), "checkout_done", event_id=env.event_id),
                _make_item("metric", str(env.metric_id), "Conversion rate"),
            ],
        )

    with sync_session_factory() as session:
        owner_notices.tell_owners(session, delivery_id)

    assert _all_notices(sync_session_factory, env.project_id, kind="owner_alert") == []
    with sync_session_factory() as session:
        items = session.scalars(
            select(AlertDeliveryItem).where(AlertDeliveryItem.delivery_id == delivery_id)
        ).all()
        assert all(item.told_user_ids == [] for item in items)


# 4. Centre first (same bucket and digest span covering it)
def test_centre_first_dedups_same_bucket_and_digest_span_and_lists_owner(
    sync_session_factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC)
    bucket_old = now - timedelta(days=2)
    with sync_session_factory() as session:
        env = _seed(session)
        url = already_told.signal_url(
            "default", env.project_slug, "event", env.event_id, bucket_old
        )
        notification_service.notify_sync(
            session,
            project_id=env.project_id,
            kind="signal",
            entity_type="event",
            entity_id=env.event_id,
            title="Signal: drop on checkout_done",
            url=url,
            user_ids=[env.anna],
            now=bucket_old,
        )
        session.commit()
        # Digest span covering bucket_old (even though >6h ago).
        delivery_id = _sent_delivery(
            session,
            env,
            [
                _make_item(
                    "event",
                    str(env.event_id),
                    "checkout_done",
                    event_id=env.event_id,
                    bucket=bucket_old + timedelta(hours=2),
                    span_from=bucket_old - timedelta(hours=1),
                    span_to=bucket_old + timedelta(hours=2),
                )
            ],
            sent_at=now,
        )

    with sync_session_factory() as session:
        owner_notices.tell_owners(session, delivery_id)

    assert _all_notices(sync_session_factory, env.project_id, kind="owner_alert") == []
    with sync_session_factory() as session:
        [item] = session.scalars(
            select(AlertDeliveryItem).where(AlertDeliveryItem.delivery_id == delivery_id)
        ).all()
        assert item.told_user_ids == [str(env.anna)]


# 5. Rule first: owner excluded, other watcher told; owner of A watching B still gets B
def test_rule_first_excludes_owner_while_other_watcher_and_other_event_still_notify(
    sync_session_factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    with sync_session_factory() as session:
        env = _seed(session)
        for uid, etype, eid in (
            (env.anna, "event_type", env.event_type_id),
            (env.anna, "event", env.event_b_id),
            (env.watcher, "event", env.event_id),
        ):
            subscription_service.subscribe_sync(
                session,
                user_id=uid,
                project_id=env.project_id,
                entity_type=etype,
                entity_id=eid,
                reason="manual",
            )
        delivery_id = _sent_delivery(
            session,
            env,
            [
                _make_item(
                    "event",
                    str(env.event_id),
                    "checkout_done",
                    event_id=env.event_id,
                    bucket=now,
                )
            ],
            sent_at=now,
        )
        owner_notices.tell_owners(session, delivery_id)

        a1 = MetricAnomaly(
            id=uuid.uuid4(),
            scan_config_id=env.scan_config_id,
            scope_type="event",
            scope_ref=str(env.event_id),
            event_id=env.event_id,
            event_type_id=env.event_type_id,
            bucket=now,
            actual_count=10,
            expected_count=50,
            stddev=5,
            z_score=-8,
            direction="drop",
        )
        a2 = MetricAnomaly(
            id=uuid.uuid4(),
            scan_config_id=env.scan_config_id,
            scope_type="event",
            scope_ref=str(env.event_b_id),
            event_id=env.event_b_id,
            event_type_id=env.unowned_type_id,
            bucket=now,
            actual_count=10,
            expected_count=50,
            stddev=5,
            z_score=-8,
            direction="drop",
        )
        session.add_all([a1, a2])
        session.commit()
        drafts = notification_producers._drafts_for_signals(
            session, project_id=env.project_id, open_signals=[a1, a2], now=now
        )
        for draft in drafts:
            notification_producers._write(session, draft, "signals")
        session.commit()

    sig_notes = _all_notices(sync_session_factory, env.project_id, kind="signal")
    assert {(n.user_id, n.entity_id) for n in sig_notes} == {
        (env.watcher, env.event_id),
        (env.anna, env.event_b_id),
    }


# 6. Centre told 1h ago -> quiet on next bucket; 7h ago -> told
def test_centre_signal_throttle_applies_at_1h_and_lifts_at_7h(
    sync_session_factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    with sync_session_factory() as session:
        env = _seed(session)
        url = already_told.signal_url(
            "default", env.project_slug, "event", env.event_id, now - timedelta(hours=2)
        )
        notification_service.notify_sync(
            session,
            project_id=env.project_id,
            kind="signal",
            entity_type="event",
            entity_id=env.event_id,
            title="Signal: drop",
            url=url,
            user_ids=[env.anna],
            now=now - timedelta(hours=1),
        )
        session.commit()
        d_recent = _sent_delivery(
            session,
            env,
            [
                _make_item(
                    "event",
                    str(env.event_id),
                    "checkout_done",
                    event_id=env.event_id,
                    bucket=now,
                )
            ],
            sent_at=now,
        )

    with sync_session_factory() as session:
        owner_notices.tell_owners(session, d_recent)
    assert _all_notices(sync_session_factory, env.project_id, kind="owner_alert") == []

    # Age the signal notice to 7h ago and deliver a later bucket -> owner is told.
    with sync_session_factory() as session:
        sig = session.scalar(
            select(Notification).where(
                Notification.project_id == env.project_id, Notification.kind == "signal"
            )
        )
        assert sig is not None
        sig.created_at = now - timedelta(hours=7)
        session.commit()
        d_later = _sent_delivery(
            session,
            env,
            [
                _make_item(
                    "event",
                    str(env.event_id),
                    "checkout_done",
                    event_id=env.event_id,
                    bucket=now + timedelta(hours=1),
                )
            ],
            sent_at=now,
        )

    with sync_session_factory() as session:
        owner_notices.tell_owners(session, d_later)
    assert len(_all_notices(sync_session_factory, env.project_id, kind="owner_alert")) == 1


def _add_drift(session: Session, env: _Env, variable: str, now: datetime) -> uuid.UUID:
    var = Variable(id=uuid.uuid4(), project_id=env.project_id, name=variable, data_type="string")
    session.add(var)
    session.flush()
    drift = PropertyDrift(
        id=uuid.uuid4(),
        project_id=env.project_id,
        variable_id=var.id,
        event_id=env.event_id,
        kind=PropertyDriftKind.new_property.value,
        detail={},
        detected_at=now,
        last_seen_at=now,
    )
    session.add(drift)
    session.flush()
    session.add(
        PropertyDriftScan(
            property_drift_id=drift.id, scan_config_id=env.scan_config_id, last_seen_at=now
        )
    )
    session.commit()
    return drift.id


def _watch_owned_type(session: Session, env: _Env) -> None:
    subscription_service.subscribe_sync(
        session,
        user_id=env.anna,
        project_id=env.project_id,
        entity_type="event_type",
        entity_id=env.event_type_id,
        reason="owner",
    )
    session.commit()


def test_rule_first_quiets_the_next_buckets_signal_for_six_hours(
    sync_session_factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    with sync_session_factory() as session:
        env = _seed(session)
        _watch_owned_type(session, env)
        delivery_id = _sent_delivery(
            session,
            env,
            [
                _make_item(
                    "event", str(env.event_id), "checkout_done", event_id=env.event_id, bucket=now
                )
            ],
            sent_at=now,
        )
        owner_notices.tell_owners(session, delivery_id)
        later = MetricAnomaly(
            id=uuid.uuid4(),
            scan_config_id=env.scan_config_id,
            scope_type="event",
            scope_ref=str(env.event_id),
            event_id=env.event_id,
            event_type_id=env.event_type_id,
            bucket=now + timedelta(hours=1),
            actual_count=10,
            expected_count=50,
            stddev=5,
            z_score=-8,
            direction="drop",
        )
        session.add(later)
        session.commit()
        for hours, quiet in ((1, True), (7, False)):
            [draft] = notification_producers._drafts_for_signals(
                session,
                project_id=env.project_id,
                open_signals=[later],
                now=now + timedelta(hours=hours),
            )
            assert (env.anna in draft.exclude_user_ids) is quiet


def test_rule_first_lifecycle_notice_keeps_the_centre_quiet(
    sync_session_factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC)
    with sync_session_factory() as session:
        env = _seed(session)
        _watch_owned_type(session, env)
        delivery_id = _sent_delivery(
            session,
            env,
            [
                _make_item(
                    "lifecycle",
                    lifecycle_scope_ref("sunset_overdue", env.event_id),
                    "checkout_done",
                    event_id=env.event_id,
                    bucket=now - timedelta(hours=1),
                )
            ],
            sent_at=now,
        )
        owner_notices.tell_owners(session, delivery_id)
        finding = (env.project_id, env.event_id, "sunset_overdue")
        assert notification_producers.produce_notifications(session, "lifecycle", [finding]) == 0
    assert len(_all_notices(sync_session_factory, env.project_id, kind="owner_alert")) == 1


def test_centre_first_property_drift_is_not_repeated_but_another_drift_is_told(
    sync_session_factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC)

    def deliver(session: Session, env: _Env, drift_id: uuid.UUID) -> uuid.UUID:
        delivery_id = _sent_delivery(
            session,
            env,
            [
                _make_item(
                    "property_drift",
                    str(drift_id),
                    "checkout_done.plan",
                    event_id=env.event_id,
                    bucket=now,
                )
            ],
            sent_at=now,
        )
        owner_notices.tell_owners(session, delivery_id)
        return delivery_id

    with sync_session_factory() as session:
        env = _seed(session)
        _watch_owned_type(session, env)
        known = _add_drift(session, env, "plan", now)
        config = session.get_one(ScanConfig, env.scan_config_id)
        assert notification_producers.produce_notifications(session, "property_drifts", config) == 1
        delivery_id = deliver(session, env, known)
        [item] = session.scalars(
            select(AlertDeliveryItem).where(AlertDeliveryItem.delivery_id == delivery_id)
        )
        assert item.told_user_ids == [str(env.anna)]
        assert _all_notices(sync_session_factory, env.project_id, kind="owner_alert") == []

        deliver(session, env, _add_drift(session, env, "coupon", now))
    assert len(_all_notices(sync_session_factory, env.project_id, kind="owner_alert")) == 1


# 7. Property drift and lifecycle both orders; drift notice does not silence volume signal
def test_property_drift_and_lifecycle_dedup_both_orders_and_do_not_silence_volume(
    sync_session_factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    with sync_session_factory() as session:
        env = _seed(session)
        subscription_service.subscribe_sync(
            session,
            user_id=env.anna,
            project_id=env.project_id,
            entity_type="event_type",
            entity_id=env.event_type_id,
            reason="owner",
        )
        drift_id = _add_drift(session, env, "plan", now)

        # Rule first for property drift -> producer skips Anna.
        d_drift = _sent_delivery(
            session,
            env,
            [
                _make_item(
                    "property_drift",
                    str(drift_id),
                    "checkout_done.plan",
                    event_id=env.event_id,
                    bucket=now,
                )
            ],
            sent_at=now,
        )
        owner_notices.tell_owners(session, d_drift)
        config = session.get(ScanConfig, env.scan_config_id)
        assert config is not None
        assert notification_producers.produce_notifications(session, "property_drifts", config) == 0

        # A volume signal on the SAME event is NOT silenced by the drift notice!
        vol = MetricAnomaly(
            id=uuid.uuid4(),
            scan_config_id=env.scan_config_id,
            scope_type="event",
            scope_ref=str(env.event_id),
            event_id=env.event_id,
            event_type_id=env.event_type_id,
            bucket=now,
            actual_count=10,
            expected_count=50,
            stddev=5,
            z_score=-8,
            direction="drop",
        )
        session.add(vol)
        session.commit()
        for draft in notification_producers._drafts_for_signals(
            session, project_id=env.project_id, open_signals=[vol], now=now
        ):
            notification_producers._write(session, draft, "signals")
        session.commit()

        # Centre first for lifecycle -> rule skips Anna and records told_user_ids.
        assert (
            notification_producers.produce_notifications(
                session, "lifecycle", [(env.project_id, env.event_id, "sunset_overdue")]
            )
            == 1
        )
        d_life = _sent_delivery(
            session,
            env,
            [
                _make_item(
                    "lifecycle",
                    lifecycle_scope_ref("sunset_overdue", env.event_id),
                    "checkout_done",
                    event_id=env.event_id,
                    bucket=now,
                )
            ],
            sent_at=now,
        )
        owner_notices.tell_owners(session, d_life)

    assert len(_all_notices(sync_session_factory, env.project_id, kind="signal")) == 1
    assert len(_all_notices(sync_session_factory, env.project_id, kind="owner_alert")) == 1
    with sync_session_factory() as session:
        [life_item] = session.scalars(
            select(AlertDeliveryItem).where(AlertDeliveryItem.delivery_id == d_life)
        ).all()
        assert life_item.told_user_ids == [str(env.anna)]


# 8. Two rules on one bucket vs same rule on a later bucket
def test_two_rules_same_bucket_send_one_notice_and_later_bucket_sends_new_notice(
    sync_session_factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    with sync_session_factory() as session:
        env = _seed(session)
        rule2 = AlertRule(
            id=uuid.uuid4(),
            destination_id=env.destination_id,
            name="Backup rule",
            enabled=True,
            notify_owners=True,
        )
        session.add(rule2)
        session.commit()
        d1 = _sent_delivery(
            session,
            env,
            [
                _make_item(
                    "event",
                    str(env.event_id),
                    "checkout_done",
                    event_id=env.event_id,
                    bucket=now,
                )
            ],
            sent_at=now,
        )
        d2 = _sent_delivery(
            session,
            env,
            [
                _make_item(
                    "event",
                    str(env.event_id),
                    "checkout_done",
                    event_id=env.event_id,
                    bucket=now,
                )
            ],
            rule_id=rule2.id,
            sent_at=now,
        )
        d3 = _sent_delivery(
            session,
            env,
            [
                _make_item(
                    "event",
                    str(env.event_id),
                    "checkout_done",
                    event_id=env.event_id,
                    bucket=now + timedelta(hours=2),
                )
            ],
            sent_at=now + timedelta(hours=2),
        )

    with sync_session_factory() as session:
        owner_notices.tell_owners(session, d1)
        owner_notices.tell_owners(session, d2)
    assert len(_all_notices(sync_session_factory, env.project_id, kind="owner_alert")) == 1
    with sync_session_factory() as session:
        [item2] = session.scalars(
            select(AlertDeliveryItem).where(AlertDeliveryItem.delivery_id == d2)
        ).all()
        assert item2.told_user_ids == [str(env.anna)]

    with sync_session_factory() as session:
        owner_notices.tell_owners(session, d3)
    assert len(_all_notices(sync_session_factory, env.project_id, kind="owner_alert")) == 2


# 9. tell_owners failing (including SoftTimeLimitExceeded) keeps single & digest deliveries sent
@pytest.mark.parametrize("exc_cls", [RuntimeError, SoftTimeLimitExceeded])
def test_tell_owners_failure_keeps_single_and_digest_deliveries_sent(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    exc_cls: type[Exception],
) -> None:
    monkeypatch.setattr(alerts, "_resolve_slack_webhook", lambda _d: "https://hooks.slack.com/x")
    monkeypatch.setattr("tripl.outbound.http.post_json", lambda _u, body: slack_post(body))

    def boom(*_args: object, **_kwargs: object) -> None:
        raise exc_cls("boom")

    monkeypatch.setattr(owner_notices, "_tell_owners", boom)

    with sync_session_factory() as session:
        env = _seed(session)
        single_id = _sent_delivery(
            session,
            env,
            [_make_item("event", str(env.event_id), "checkout_done", event_id=env.event_id)],
            status="pending",
        )
        digest_id = _sent_delivery(
            session,
            env,
            [_make_item("metric", str(env.metric_id), "Conversion rate")],
            status="pending",
        )

    assert alerts.send_alert_delivery.run(str(single_id))["status"] == "sent"
    assert alert_digest_send.send_alert_digest.run([str(digest_id)])["sent"] == 1
    with sync_session_factory() as session:
        d_single = session.get(AlertDelivery, single_id)
        d_digest = session.get(AlertDelivery, digest_id)
        assert d_single is not None and d_single.status == "sent"
        assert d_digest is not None and d_digest.status == "sent"


# 10. Former member not told; nothing from another project in the text
def test_former_member_not_told_and_other_project_isolated(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        env1 = _seed(session)
        env2 = _seed(session)
        pm = session.scalar(
            select(ProjectMember).where(
                ProjectMember.project_id == env1.project_id,
                ProjectMember.user_id == env1.anna,
            )
        )
        assert pm is not None
        session.delete(pm)
        session.commit()
        d1 = _sent_delivery(
            session,
            env1,
            [
                _make_item("event", str(env1.event_id), "checkout_done", event_id=env1.event_id),
                _make_item("metric", str(env1.metric_id), "Conversion rate"),
            ],
        )

    with sync_session_factory() as session:
        owner_notices.tell_owners(session, d1)

    notes = _all_notices(sync_session_factory, env1.project_id, kind="owner_alert")
    assert [n.user_id for n in notes] == [env1.oleg]
    assert env2.project_slug not in notes[0].body
    assert env2.project_slug not in notes[0].url


# 11. Manual ask: self, muted type or event, comment mentions, moving headline
def _as(user: User) -> Callable[[], Awaitable[User]]:
    async def _dep() -> User:
        return user

    return _dep


async def test_ask_skips_the_asker_and_mutes_and_ignores_comment_mentions(
    client: AsyncClient,
) -> None:
    world = await _api_world(client, "ask-reasons")
    actor = await persisted_member_user(world.project_id, role="editor", email="asker@example.com")
    type_muter = await persisted_member_user(world.project_id, email="muted-type@example.com")
    event_muter = await persisted_member_user(world.project_id, email="muted-event@example.com")

    async with TestSessionLocal() as session:
        item = await session.scalar(
            select(AlertDeliveryItem).where(AlertDeliveryItem.delivery_id == world.delivery_id)
        )
        assert item is not None and item.event_type_id is not None
        type_id = item.event_type_id
        event = Event(
            id=uuid.uuid4(), project_id=world.project_id, event_type_id=type_id, name="paid"
        )
        session.add(event)
        await session.flush()
        item.scope_type = "event"
        item.scope_ref = str(event.id)
        item.event_id = event.id
        session.add_all(
            EventTypeOwner(event_type_id=type_id, user_id=user.id)
            for user in (actor, type_muter, event_muter)
        )
        for user, entity_type, entity_id in (
            (type_muter, "event_type", type_id),
            (event_muter, "event", event.id),
        ):
            session.add(
                Subscription(
                    user_id=user.id,
                    project_id=world.project_id,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    reasons=[],
                    muted=True,
                )
            )
        # A comment's mention on the same event is not an ask.
        session.add(
            Notification(
                user_id=world.owner_id,
                project_id=world.project_id,
                kind="mention",
                entity_type="event",
                entity_id=event.id,
                title="Comment mention",
                url=f"/o/default/p/{world.slug}/events/detail/{event.id}",
            )
        )
        await session.commit()

    app.dependency_overrides[get_current_user] = _as(actor)
    try:
        resp = await client.post(
            f"/api/v1/projects/{world.slug}/alert-inbox/{world.group_id}/notify-owners"
        )
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert resp.status_code == 200, resp.text
    assert {row["user_id"]: row["reason"] for row in resp.json()["owners"]} == {
        str(world.owner_id): None,
        str(actor.id): "you are the one asking",
        str(type_muter.id): "muted notifications about this",
        str(event_muter.id): "muted notifications about this",
    }


async def test_ask_cooldown_holds_when_the_incidents_headline_moves(client: AsyncClient) -> None:
    world = await _api_world(client, "ask-headline")
    url = f"/api/v1/projects/{world.slug}/alert-inbox/{world.group_id}/notify-owners"
    assert (await client.post(url)).json()["owners"][0]["told"] is True

    async with TestSessionLocal() as session:
        first = await session.scalar(
            select(AlertDeliveryItem).where(AlertDeliveryItem.delivery_id == world.delivery_id)
        )
        assert first is not None and first.event_type_id is not None
        event = Event(
            id=uuid.uuid4(),
            project_id=world.project_id,
            event_type_id=first.event_type_id,
            name="paid",
        )
        session.add(event)
        await session.flush()
        newer = _make_item(
            "event", str(event.id), "paid", event_id=event.id, bucket=BUCKET + timedelta(hours=1)
        )
        newer.delivery_id = world.delivery_id
        newer.correlation_group_id = world.group_id
        session.add(newer)
        await session.commit()

    [owner] = (await client.post(url)).json()["owners"]
    assert owner["told"] is False
    assert owner["reason"] == "asked less than 10 minutes ago"


# 12. Metric-owner auto-subscriptions (create, update, bulk update, migration)
async def test_metric_owner_subscriptions_on_create_update_and_bulk_update(
    client: AsyncClient,
) -> None:
    slug = "metric-owner-sub"
    created = await client.post(
        "/api/v1/projects", json={"name": slug, "slug": slug, "description": ""}
    )
    assert created.status_code == 201, created.text
    project_id = uuid.UUID(created.json()["id"])
    owner_a = await persisted_member_user(project_id, role="editor", email="metric-a@example.com")
    owner_b = await persisted_member_user(project_id, role="editor", email="metric-b@example.com")

    ds = await client.post(
        "/api/v1/data-sources",
        json={
            "name": "WH sub",
            "db_type": "clickhouse",
            "host": "localhost",
            "port": 8123,
            "database_name": "default",
            "username": "default",
            "password": "",
        },
    )
    assert ds.status_code == 201, ds.text

    async def create_metric(name: str) -> uuid.UUID:
        resp = await client.post(
            f"/api/v1/projects/{slug}/metrics",
            json={
                "name": name,
                "display_name": name,
                "kind": "sql",
                "data_source_id": ds.json()["id"],
                "interval": "1h",
                "config": {"metric_sql": "SELECT 1 AS value, now() AS t", "time_column": "t"},
                "owner_id": str(owner_a.id),
            },
        )
        assert resp.status_code == 201, resp.text
        return uuid.UUID(resp.json()["id"])

    # Create with owner_a -> auto-subscribed with reason="owner".
    metric_id = await create_metric("m_revenue")
    other_id = await create_metric("m_orders")

    async with TestSessionLocal() as session:
        sub_a = await session.scalar(
            select(Subscription).where(
                Subscription.user_id == owner_a.id,
                Subscription.entity_type == "metric",
                Subscription.entity_id == metric_id,
            )
        )
        assert sub_a is not None
        assert sub_a.reasons == ["owner"]
        assert sub_a.muted is False
        # Pre-seed owner_b as muted: assigning ownership must keep muted=True.
        session.add(
            Subscription(
                user_id=owner_b.id,
                project_id=project_id,
                entity_type="metric",
                entity_id=metric_id,
                reasons=["manual"],
                muted=True,
            )
        )
        await session.commit()

    # Reassign owner_a -> owner_b via PATCH.
    upd = await client.patch(
        f"/api/v1/projects/{slug}/metrics/{metric_id}",
        json={"owner_id": str(owner_b.id)},
    )
    assert upd.status_code == 200, upd.text
    async with TestSessionLocal() as session:
        assert (
            await session.scalar(
                select(Subscription).where(
                    Subscription.user_id == owner_a.id,
                    Subscription.entity_type == "metric",
                    Subscription.entity_id == metric_id,
                )
            )
            is None
        )
        sub_b = await session.scalar(
            select(Subscription).where(
                Subscription.user_id == owner_b.id,
                Subscription.entity_type == "metric",
                Subscription.entity_id == metric_id,
            )
        )
        assert sub_b is not None
        assert sub_b.muted is True
        assert set(sub_b.reasons) == {"manual", "owner"}

    async def rows() -> dict[tuple[uuid.UUID, uuid.UUID], tuple[list[str], bool]]:
        async with TestSessionLocal() as session:
            subs = await session.scalars(
                select(Subscription).where(
                    Subscription.project_id == project_id, Subscription.entity_type == "metric"
                )
            )
            return {(sub.entity_id, sub.user_id): (sub.reasons, sub.muted) for sub in subs}

    async def bulk_owner(owner_id: uuid.UUID | None) -> None:
        resp = await client.post(
            f"/api/v1/projects/{slug}/metrics/bulk-update",
            json={
                "metric_ids": [str(metric_id), str(other_id)],
                "owner_id": str(owner_id) if owner_id else None,
            },
        )
        assert resp.status_code == 204, resp.text

    # Bulk to owner_b: owner_a's only reason goes, owner_b's own muted row stays muted.
    await bulk_owner(owner_b.id)
    assert {key: (set(reasons), muted) for key, (reasons, muted) in (await rows()).items()} == {
        (metric_id, owner_b.id): ({"manual", "owner"}, True),
        (other_id, owner_b.id): ({"owner"}, False),
    }

    # Bulk clear: the person's own row survives, the automatic one does not.
    await bulk_owner(None)
    assert await rows() == {(metric_id, owner_b.id): (["manual"], True)}


def test_migration_backfills_metric_owner_subscriptions_for_members_without_rows(
    sync_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _seed(sync_session)
    outsider = env.stranger
    already_muted_owner = env.anna
    m_outsider = MetricDefinition(
        id=uuid.uuid4(),
        project_id=env.project_id,
        name="m_out",
        display_name="Out",
        kind=MetricKind.fact.value,
        aggregation=MetricAggregation.count.value,
        composition=MetricComposition.single.value,
        config={},
        interval="1h",
        status=MetricStatus.active.value,
        owner_id=outsider,
    )
    m_muted = MetricDefinition(
        id=uuid.uuid4(),
        project_id=env.project_id,
        name="m_muted",
        display_name="Muted",
        kind=MetricKind.fact.value,
        aggregation=MetricAggregation.count.value,
        composition=MetricComposition.single.value,
        config={},
        interval="1h",
        status=MetricStatus.active.value,
        owner_id=already_muted_owner,
    )
    sync_session.add_all([m_outsider, m_muted])
    sync_session.flush()
    sync_session.add(
        Subscription(
            user_id=already_muted_owner,
            project_id=env.project_id,
            entity_type="metric",
            entity_id=m_muted.id,
            reasons=[],
            muted=True,
        )
    )
    sync_session.commit()

    spec = importlib.util.spec_from_file_location("_owner_notices_mig", _MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.op, "get_bind", lambda: sync_session.connection())
    module._subscribe_metric_owners()
    sync_session.commit()

    # Oleg (member, no row) was subscribed.
    sub_oleg = sync_session.scalar(
        select(Subscription).where(
            Subscription.user_id == env.oleg,
            Subscription.entity_type == "metric",
            Subscription.entity_id == env.metric_id,
        )
    )
    assert sub_oleg is not None and sub_oleg.reasons == ["owner"] and not sub_oleg.muted
    # Outsider was skipped.
    assert (
        sync_session.scalar(
            select(Subscription).where(
                Subscription.user_id == outsider, Subscription.entity_id == m_outsider.id
            )
        )
        is None
    )
    # Existing muted row stayed unchanged.
    sub_muted = sync_session.scalar(
        select(Subscription).where(
            Subscription.user_id == already_muted_owner, Subscription.entity_id == m_muted.id
        )
    )
    assert sub_muted is not None and sub_muted.muted is True and sub_muted.reasons == []
