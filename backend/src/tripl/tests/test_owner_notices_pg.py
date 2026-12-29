"""PostgreSQL advisory-lock concurrency tests for owner notices vs notification producers.

On SQLite, ``already_told.lock_project_notices`` is a no-op. These tests run
against a real PostgreSQL database (skipped when unreachable unless
``TRIPL_TEST_PG_REQUIRED=1``) and prove that concurrent writers serialize under
the per-project advisory lock in both orders so the owner gets at most one
notification.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.event_type_owner import EventTypeOwner
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.notification import Notification
from tripl.models.organization import DEFAULT_ORG_ID, Organization, OrganizationMember
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.scan_config import ScanConfig
from tripl.models.user import User
from tripl.services.alerting import owner_notices
from tripl.services.notifications import already_told, subscription_service
from tripl.tests._pg_url import _engine_or_skip
from tripl.worker.tasks import notification_producers

pytestmark = pytest.mark.pg_concurrency


@pytest.fixture
def pg_session_factory() -> Iterator[sessionmaker[Session]]:
    engine = _engine_or_skip()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def _seed(
    session: Session,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, datetime]:
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    org = Organization(id=DEFAULT_ORG_ID, slug="default", name="Default")
    project = Project(
        id=uuid.uuid4(),
        organization_id=DEFAULT_ORG_ID,
        name="PG Notices",
        slug=f"pg-notices-{uuid.uuid4().hex[:8]}",
        description="",
        timezone="UTC",
    )
    ds = DataSource(
        id=uuid.uuid4(),
        organization_id=DEFAULT_ORG_ID,
        name="DS",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    owner = User(id=uuid.uuid4(), email="owner@example.com", name="Owner", password_hash="x")
    session.add_all([org, owner])
    session.flush()
    session.add_all([project, ds])
    session.flush()
    session.add(OrganizationMember(organization_id=DEFAULT_ORG_ID, user_id=owner.id, role="member"))
    session.add(ProjectMember(project_id=project.id, user_id=owner.id, role="editor"))
    scan = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=ds.id,
        project_id=project.id,
        name="Scan",
        base_query="SELECT 1",
        time_column="ts",
        cardinality_threshold=100,
        interval="1h",
    )
    etype = EventType(id=uuid.uuid4(), project_id=project.id, name="page", display_name="Page")
    dest = AlertDestination(
        id=uuid.uuid4(),
        project_id=project.id,
        type="slack",
        name="Slack",
        enabled=True,
        webhook_url_encrypted="secret",
    )
    session.add_all([scan, etype, dest])
    session.flush()
    event = Event(id=uuid.uuid4(), project_id=project.id, event_type_id=etype.id, name="view")
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=dest.id,
        name="Rule",
        enabled=True,
        notify_owners=True,
    )
    session.add_all([event, rule, EventTypeOwner(event_type_id=etype.id, user_id=owner.id)])
    session.flush()
    subscription_service.subscribe_sync(
        session,
        user_id=owner.id,
        project_id=project.id,
        entity_type="event_type",
        entity_id=etype.id,
        reason="owner",
    )
    delivery = AlertDelivery(
        id=uuid.uuid4(),
        project_id=project.id,
        scan_config_id=scan.id,
        destination_id=dest.id,
        rule_id=rule.id,
        channel="slack",
        status="sent",
        matched_count=1,
        payload_snapshot={},
        sent_at=now,
        created_at=now,
    )
    session.add(delivery)
    session.flush()
    item = AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=delivery.id,
        scope_type="event",
        scope_ref=str(event.id),
        scope_name="view",
        event_id=event.id,
        event_type_id=etype.id,
        bucket=now,
        direction="drop",
        actual_count=10,
        expected_count=50,
        absolute_delta=40,
        percent_delta=80,
        correlation_group_id=uuid.uuid4(),
    )
    anomaly = MetricAnomaly(
        id=uuid.uuid4(),
        scan_config_id=scan.id,
        scope_type="event",
        scope_ref=str(event.id),
        event_id=event.id,
        event_type_id=etype.id,
        bucket=now,
        actual_count=10,
        expected_count=50,
        stddev=5,
        z_score=-8,
        direction="drop",
    )
    session.add_all([item, anomaly])
    session.commit()
    return project.id, delivery.id, anomaly.id, owner.id, item.id, now


def test_rule_first_blocks_signal_producer_and_prevents_duplicate(
    pg_session_factory: sessionmaker[Session],
) -> None:
    with pg_session_factory() as session:
        project_id, delivery_id, anomaly_id, owner_id, _item_id, now = _seed(session)

    finished = threading.Event()
    outcome: dict[str, object] = {}

    def run_producer() -> None:
        try:
            with pg_session_factory() as s2:
                anomaly = s2.get(MetricAnomaly, anomaly_id)
                assert anomaly is not None
                drafts = notification_producers._drafts_for_signals(
                    s2, project_id=project_id, open_signals=[anomaly], now=now
                )
                written = sum(notification_producers._write(s2, d, "signals") for d in drafts)
                s2.commit()
                outcome["written"] = written
        except Exception as exc:  # noqa: BLE001
            outcome["error"] = exc
        finally:
            finished.set()

    with pg_session_factory() as s1:
        owner_notices._tell_owners(s1, delivery_id)
        worker = threading.Thread(target=run_producer, daemon=True)
        worker.start()
        assert not finished.wait(timeout=2.0), "producer did not block on advisory lock"
        s1.commit()

    assert finished.wait(timeout=30.0)
    assert "error" not in outcome, outcome.get("error")
    assert outcome["written"] == 0
    with pg_session_factory() as session:
        rows = session.scalars(
            select(Notification).where(
                Notification.project_id == project_id, Notification.user_id == owner_id
            )
        ).all()
        assert [row.kind for row in rows] == ["owner_alert"]


def test_centre_first_blocks_owner_notices_and_prevents_duplicate(
    pg_session_factory: sessionmaker[Session],
) -> None:
    with pg_session_factory() as session:
        project_id, delivery_id, anomaly_id, owner_id, item_id, now = _seed(session)

    finished = threading.Event()
    outcome: dict[str, object] = {}

    def run_owner_notices() -> None:
        try:
            with pg_session_factory() as s2:
                owner_notices.tell_owners(s2, delivery_id)
        except Exception as exc:  # noqa: BLE001
            outcome["error"] = exc
        finally:
            finished.set()

    with pg_session_factory() as s1:
        anomaly = s1.get(MetricAnomaly, anomaly_id)
        assert anomaly is not None
        drafts = notification_producers._drafts_for_signals(
            s1, project_id=project_id, open_signals=[anomaly], now=now
        )
        written = sum(notification_producers._write(s1, d, "signals") for d in drafts)
        assert written == 1
        worker = threading.Thread(target=run_owner_notices, daemon=True)
        worker.start()
        assert not finished.wait(timeout=2.0), "tell_owners did not block on advisory lock"
        s1.commit()

    assert finished.wait(timeout=30.0)
    assert "error" not in outcome, outcome.get("error")
    with pg_session_factory() as session:
        rows = session.scalars(
            select(Notification).where(
                Notification.project_id == project_id, Notification.user_id == owner_id
            )
        ).all()
        assert [row.kind for row in rows] == ["signal"]
        item = session.get(AlertDeliveryItem, item_id)
        assert item is not None and item.told_user_ids == [str(owner_id)]
        assert already_told.told_by_deliveries(
            session,
            project_id,
            item.scope_type,
            item.scope_ref,
            first=now,
            last=now,
            now=now,
        ) == {owner_id}
