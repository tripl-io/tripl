"""Event owners, their mail and the alerts routed to them."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.orm import Session, sessionmaker

from tripl.config import SMTP_SECURITY_STARTTLS
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_owner_notification import AlertOwnerNotification
from tripl.models.alert_rule import AlertRule
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
)
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.event_type_owner import EventTypeOwner
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.organization import DEFAULT_ORG_ID, OrganizationMember
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.scan_config import ScanConfig
from tripl.models.user import User
from tripl.services import app_settings_service
from tripl.tests._alert_digests import slack_post
from tripl.tests._members import persisted_member_user
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.tasks import alert_owner_notify, alerts

BUCKET = datetime(2026, 9, 27, 9, tzinfo=UTC)


def _email_config(host: str = "relay.example.com") -> app_settings_service.EmailConfig:
    return app_settings_service.EmailConfig(
        smtp_host=host,
        smtp_port=587,
        smtp_username="",
        smtp_password="",
        smtp_security=SMTP_SECURITY_STARTTLS,
        smtp_from_address="alerts@example.com",
    )


@dataclass(frozen=True)
class World:
    project_id: uuid.UUID
    scan_config_id: uuid.UUID
    destination_id: uuid.UUID
    rule_id: uuid.UUID
    event_type_id: uuid.UUID
    unowned_type_id: uuid.UUID
    event_id: uuid.UUID
    metric_id: uuid.UUID
    anna: uuid.UUID
    oleg: uuid.UUID
    stranger: uuid.UUID
    nomail: uuid.UUID


def _user(session: Session, email: str, name: str | None) -> uuid.UUID:
    user = User(id=uuid.uuid4(), email=email, name=name, password_hash="x")
    session.add(user)
    session.flush()
    return user.id


def _build_world(
    session: Session, *, notify_owners: bool = True, email_domain: str = "example.com"
) -> World:
    # ``email_domain`` lets a test build a second world in the same database:
    # ``users.email`` is unique, so the default addresses can exist only once.
    project = Project(id=uuid.uuid4(), name="Shop", slug=f"shop-{uuid.uuid4().hex[:8]}")
    data_source = DataSource(
        id=uuid.uuid4(),
        name=f"DS {uuid.uuid4().hex[:8]}",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    session.add_all([project, data_source])
    session.flush()
    config = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=data_source.id,
        project_id=project.id,
        name="Scan",
        base_query="SELECT time, event_name FROM events",
        time_column="time",
        cardinality_threshold=100,
        interval="1h",
    )
    owned_type = EventType(id=uuid.uuid4(), project_id=project.id, name="page", display_name="Page")
    unowned_type = EventType(
        id=uuid.uuid4(), project_id=project.id, name="misc", display_name="Misc"
    )
    session.add_all([config, owned_type, unowned_type])
    session.flush()
    event = Event(id=uuid.uuid4(), project_id=project.id, event_type_id=owned_type.id, name="view")
    session.add(event)

    anna = _user(session, f"anna@{email_domain}", "Anna")
    oleg = _user(session, f"oleg@{email_domain}", "Oleg")
    stranger = _user(session, f"stranger@{email_domain}", "Stranger")
    nomail = _user(session, f"no-address-{uuid.uuid4().hex[:8]}", "Nomail")
    for member in (anna, oleg, nomail):
        # A row counts only for a member of the project's organization.
        session.add(
            OrganizationMember(organization_id=DEFAULT_ORG_ID, user_id=member, role="member")
        )
        session.add(ProjectMember(project_id=project.id, user_id=member, role="editor"))
    # ``stranger`` owns the type but is not (or no longer) a member.
    for owner in (anna, stranger, nomail):
        session.add(EventTypeOwner(event_type_id=owned_type.id, user_id=owner))
    metric = MetricDefinition(
        id=uuid.uuid4(),
        project_id=project.id,
        name="conv",
        display_name="Conversions",
        kind=MetricKind.fact.value,
        aggregation=MetricAggregation.count.value,
        composition=MetricComposition.single.value,
        config={},
        interval="1h",
        status=MetricStatus.active.value,
        owner_id=oleg,
    )
    destination = AlertDestination(
        id=uuid.uuid4(),
        project_id=project.id,
        type="slack",
        name="Main Slack",
        enabled=True,
        webhook_url_encrypted="secret",
    )
    session.add_all([metric, destination])
    session.flush()
    rule = AlertRule(
        id=uuid.uuid4(),
        destination_id=destination.id,
        name="Everything",
        enabled=True,
        include_metrics=True,
        notify_owners=notify_owners,
        min_percent_delta=0,
    )
    session.add(rule)
    session.commit()
    return World(
        project_id=project.id,
        scan_config_id=config.id,
        destination_id=destination.id,
        rule_id=rule.id,
        event_type_id=owned_type.id,
        unowned_type_id=unowned_type.id,
        event_id=event.id,
        metric_id=metric.id,
        anna=anna,
        oleg=oleg,
        stranger=stranger,
        nomail=nomail,
    )


def _item(
    delivery_id: uuid.UUID, scope_type: str, scope_ref: str, **extra: object
) -> AlertDeliveryItem:
    return AlertDeliveryItem(
        id=uuid.uuid4(),
        delivery_id=delivery_id,
        scope_type=scope_type,
        scope_ref=scope_ref,
        scope_name=f"{scope_type}:{scope_ref[:8]}",
        bucket=BUCKET,
        direction="drop",
        actual_count=10,
        expected_count=40,
        absolute_delta=30,
        percent_delta=75,
        correlation_group_id=uuid.uuid4(),
        **extra,
    )


def _delivery(
    session: Session,
    world: World,
    items: list[tuple[str, str, dict[str, object]]],
    *,
    rule_id: uuid.UUID | None = None,
    digest: bool = False,
) -> str:
    delivery = AlertDelivery(
        id=uuid.uuid4(),
        project_id=world.project_id,
        scan_config_id=world.scan_config_id,
        destination_id=world.destination_id,
        rule_id=rule_id or world.rule_id,
        channel="slack",
        status="pending",
        matched_count=len(items),
        payload_snapshot={"digest": True} if digest else {},
    )
    session.add(delivery)
    session.flush()
    for scope_type, scope_ref, extra in items:
        session.add(_item(delivery.id, scope_type, scope_ref, **extra))
    session.commit()
    return str(delivery.id)


@dataclass
class Harness:
    slack: list[str]
    emails: list[dict[str, object]]
    enqueued: list[str]


@pytest.fixture
def harness(
    monkeypatch: pytest.MonkeyPatch, sync_session_factory: sessionmaker[Session]
) -> Harness:
    recorded = Harness(slack=[], emails=[], enqueued=[])
    monkeypatch.setattr(
        alerts, "_resolve_slack_webhook", lambda destination: "https://hooks.slack.com/x"
    )
    monkeypatch.setattr(
        "tripl.outbound.http.post_json",
        lambda _url, body: recorded.slack.append(slack_post(body)[0]),
    )
    monkeypatch.setattr("tripl.outbound.smtp.send", lambda **kwargs: recorded.emails.append(kwargs))
    monkeypatch.setattr(
        app_settings_service, "get_email_config_sync", lambda *_a, **_k: _email_config()
    )
    monkeypatch.setattr(alert_owner_notify, "enqueue_owner_notifications", recorded.enqueued.append)
    return recorded


@dataclass(frozen=True)
class ApiWorld:
    slug: str
    project_id: uuid.UUID
    group_id: uuid.UUID
    delivery_id: uuid.UUID
    metric_id: uuid.UUID
    owner_id: uuid.UUID


async def _api_world(client: AsyncClient, slug: str) -> ApiWorld:
    created = await client.post(
        "/api/v1/projects", json={"name": slug, "slug": slug, "description": ""}
    )
    assert created.status_code == 201, created.text
    project_id = uuid.UUID(created.json()["id"])
    event_type = await client.post(
        f"/api/v1/projects/{slug}/event-types", json={"name": "track", "display_name": "Track"}
    )
    assert event_type.status_code == 201, event_type.text
    event_type_id = uuid.UUID(event_type.json()["id"])
    owner = await persisted_member_user(
        project_id, role="editor", email=f"owner-{slug}@example.com"
    )
    group_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        stranger = User(
            id=uuid.uuid4(), email=f"stranger-{slug}@example.com", name="S", password_hash="x"
        )
        data_source = DataSource(
            id=uuid.uuid4(),
            name=f"DS {slug}",
            db_type="clickhouse",
            host="localhost",
            port=8123,
            database_name="default",
            username="default",
            password_encrypted="",
        )
        session.add_all([stranger, data_source])
        await session.flush()
        scan_config = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=data_source.id,
            project_id=project_id,
            name="Scan",
            base_query="SELECT * FROM events",
            time_column="created_at",
            cardinality_threshold=100,
            interval="1h",
        )
        destination = AlertDestination(
            id=uuid.uuid4(),
            project_id=project_id,
            type="slack",
            name="Slack",
            enabled=True,
            webhook_url_encrypted="secret",
        )
        metric = MetricDefinition(
            id=uuid.uuid4(),
            project_id=project_id,
            name="conv",
            display_name="Conversions",
            kind=MetricKind.fact.value,
            aggregation=MetricAggregation.count.value,
            composition=MetricComposition.single.value,
            config={},
            interval="1h",
            status=MetricStatus.active.value,
            owner_id=owner.id,
        )
        session.add_all(
            [
                scan_config,
                destination,
                metric,
                EventTypeOwner(event_type_id=event_type_id, user_id=owner.id),
                EventTypeOwner(event_type_id=event_type_id, user_id=stranger.id),
            ]
        )
        await session.flush()
        rule = AlertRule(id=uuid.uuid4(), destination_id=destination.id, name="Rule", enabled=True)
        session.add(rule)
        await session.flush()
        delivery = AlertDelivery(
            id=uuid.uuid4(),
            project_id=project_id,
            scan_config_id=scan_config.id,
            destination_id=destination.id,
            rule_id=rule.id,
            channel="slack",
            status="sent",
            matched_count=1,
            payload_snapshot={},
            sent_at=BUCKET,
        )
        session.add(delivery)
        await session.flush()
        session.add(
            AlertDeliveryItem(
                id=uuid.uuid4(),
                delivery_id=delivery.id,
                scope_type="event_type",
                scope_ref=str(event_type_id),
                scope_name="Track",
                event_type_id=event_type_id,
                bucket=BUCKET,
                direction="drop",
                actual_count=10,
                expected_count=40,
                absolute_delta=30,
                percent_delta=75,
                correlation_group_id=group_id,
            )
        )
        session.add(
            MetricAnomaly(
                id=uuid.uuid4(),
                scan_config_id=None,
                scope_type="metric",
                scope_ref=str(metric.id),
                bucket=BUCKET,
                actual_count=3,
                expected_count=12,
                stddev=1,
                z_score=-9,
                direction="drop",
            )
        )
        session.add(
            AlertOwnerNotification(
                project_id=project_id,
                delivery_id=delivery.id,
                user_id=owner.id,
                email=owner.email,
                status="sent",
                sent_at=BUCKET,
            )
        )
        await session.commit()
    return ApiWorld(
        slug=slug,
        project_id=project_id,
        group_id=group_id,
        delivery_id=delivery.id,
        metric_id=metric.id,
        owner_id=owner.id,
    )


@pytest.fixture
def mail_org_ids() -> list[uuid.UUID | None]:
    """The ``org_id`` each email-config lookup asked for, in call order."""
    return []


@pytest.fixture
def api_mail(
    monkeypatch: pytest.MonkeyPatch, mail_org_ids: list[uuid.UUID | None]
) -> list[dict[str, object]]:
    sent: list[dict[str, object]] = []

    async def config(
        _session: object, *, org_id: uuid.UUID | None
    ) -> app_settings_service.EmailConfig:
        mail_org_ids.append(org_id)
        return _email_config()

    monkeypatch.setattr(app_settings_service, "get_email_config", config)
    monkeypatch.setattr("tripl.outbound.smtp.send", lambda **kwargs: sent.append(kwargs))
    return sent
