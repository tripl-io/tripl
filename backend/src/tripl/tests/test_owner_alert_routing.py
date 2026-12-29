"""Route alerts to owners through the notification centre.

Covers owner resolution across scopes (event type, event -> its type, catalog
metric, project total -> nobody), membership filtering, rule deliveries
(single and digest), ``owners_told`` on delivery detail, ``owners`` on inbox
cards, and the two manual "Notify owners" endpoints.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.api.deps import get_current_user
from tripl.main import app
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_rule import AlertRule
from tripl.models.audit_log import AuditLog
from tripl.models.event_type_owner import EventTypeOwner
from tripl.models.notification import Notification
from tripl.models.project_member import ProjectMember
from tripl.models.user import User
from tripl.services.alerting import alert_owner_routing, owner_notices
from tripl.tests._alert_owners import (
    BUCKET,
    Harness,
    World,
    _api_world,
    _build_world,
    _delivery,
)
from tripl.tests._alert_owners import harness as harness
from tripl.tests._members import persisted_member_user
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.tasks import alert_digest_send, alerts

# --- worker world ---------------------------------------------------------------


def _full_delivery(session: Session, world: World) -> str:
    return _delivery(
        session,
        world,
        [
            ("event_type", str(world.event_type_id), {"event_type_id": world.event_type_id}),
            # No event_type_id on the item: the event row names its type.
            ("event", str(world.event_id), {"event_id": world.event_id}),
            ("metric", str(world.metric_id), {}),
            ("project_total", str(world.scan_config_id), {}),
            ("event_type", str(world.unowned_type_id), {"event_type_id": world.unowned_type_id}),
        ],
    )


def _notices(factory: sessionmaker[Session], project_id: uuid.UUID) -> list[Notification]:
    with factory() as session:
        return list(
            session.scalars(
                select(Notification)
                .where(
                    Notification.project_id == project_id,
                    Notification.kind == "owner_alert",
                )
                .order_by(Notification.user_id)
            ).all()
        )


def test_owners_are_resolved_per_scope_and_notified_once_each(
    sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    with sync_session_factory() as session:
        world = _build_world(session)
        delivery_id = _full_delivery(session, world)

    assert alerts.send_alert_delivery.run(delivery_id)["status"] == "sent"
    assert harness.slack, "the rule's own destination still gets its message"

    rows = _notices(sync_session_factory, world.project_id)
    by_user = {row.user_id: row for row in rows}
    # anna and nomail own the type (2 items); oleg owns the metric; stranger is not a member.
    assert set(by_user) == {world.anna, world.nomail, world.oleg}
    assert by_user[world.anna].title == "2 alerts on what you own"
    assert f"/alerting/{delivery_id}" in by_user[world.anna].url
    assert by_user[world.oleg].title.startswith("Alert: ")


def test_a_repeat_run_or_a_retried_delivery_never_re_notifies(
    sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    with sync_session_factory() as session:
        world = _build_world(session)
        delivery_id = _full_delivery(session, world)

    alerts.send_alert_delivery.run(delivery_id)
    assert len(_notices(sync_session_factory, world.project_id)) == 3

    with sync_session_factory() as session:
        owner_notices.tell_owners(session, uuid.UUID(delivery_id))
    assert alerts.send_alert_delivery.run(delivery_id)["status"] == "already_sent"
    assert len(_notices(sync_session_factory, world.project_id)) == 3


def test_unowned_scopes_and_rules_without_the_switch_behave_as_before(
    sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    with sync_session_factory() as session:
        world = _build_world(session)
        unowned = _delivery(
            session,
            world,
            [
                ("project_total", str(world.scan_config_id), {}),
                (
                    "event_type",
                    str(world.unowned_type_id),
                    {"event_type_id": world.unowned_type_id},
                ),
            ],
        )
    assert alerts.send_alert_delivery.run(unowned)["status"] == "sent"
    assert _notices(sync_session_factory, world.project_id) == []

    with sync_session_factory() as session:
        quiet_world = _build_world(
            session, notify_owners=False, email_domain=f"quiet-{uuid.uuid4().hex[:8]}.example.com"
        )
        quiet = _full_delivery(session, quiet_world)
    assert alerts.send_alert_delivery.run(quiet)["status"] == "sent"
    assert _notices(sync_session_factory, quiet_world.project_id) == []


def test_the_digest_path_notifies_the_owners_of_its_items(
    sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    with sync_session_factory() as session:
        world = _build_world(session)
        other_rule = AlertRule(
            id=uuid.uuid4(),
            destination_id=world.destination_id,
            name="Quiet",
            enabled=True,
            notify_owners=False,
        )
        session.add(other_rule)
        session.commit()
        owned = _delivery(
            session,
            world,
            [("event_type", str(world.event_type_id), {"event_type_id": world.event_type_id})],
            digest=True,
        )
        quiet = _delivery(
            session,
            world,
            [("event_type", str(world.event_type_id), {"event_type_id": world.event_type_id})],
            rule_id=other_rule.id,
            digest=True,
        )

    result = alert_digest_send.send_alert_digest.run([owned, quiet])
    assert result["sent"] == 2
    assert len(harness.slack) == 1, "two rules on one destination still make one message"

    rows = _notices(sync_session_factory, world.project_id)
    assert {row.user_id for row in rows} == {world.anna, world.nomail}
    assert all(f"/alerting/{owned}" in row.url for row in rows)


def test_an_already_sent_redelivery_writes_missing_owner_notices(
    sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    with sync_session_factory() as session:
        world = _build_world(session)
        delivery_id = _full_delivery(session, world)
        digest_id = _delivery(
            session,
            world,
            [("metric", str(world.metric_id), {})],
            digest=True,
        )
        for did in (delivery_id, digest_id):
            row = session.get(AlertDelivery, uuid.UUID(did))
            assert row is not None
            row.status = "sent"
            row.sent_at = BUCKET
        session.commit()

    assert alerts.send_alert_delivery.run(delivery_id)["status"] == "already_sent"
    assert len(_notices(sync_session_factory, world.project_id)) == 3

    assert alert_digest_send.send_alert_digest.run([digest_id])["status"] == "already_sent"
    assert len(_notices(sync_session_factory, world.project_id)) == 3


def test_resolution_drops_owners_who_lost_membership(
    sync_session_factory: sessionmaker[Session],
) -> None:
    with sync_session_factory() as session:
        world = _build_world(session)
        scopes = [
            alert_owner_routing.OwnedScope("event_type", str(world.event_type_id)),
            alert_owner_routing.OwnedScope("event", str(world.event_id)),
            alert_owner_routing.OwnedScope("metric", str(world.metric_id)),
            alert_owner_routing.OwnedScope("project_total", str(world.scan_config_id)),
        ]
        before = alert_owner_routing.resolve_owners_sync(session, world.project_id, scopes)
        assert [{owner.user_id for owner in owners} for owners in before] == [
            {world.anna, world.nomail},
            {world.anna, world.nomail},
            {world.oleg},
            set(),
        ]
        membership = session.execute(
            select(ProjectMember).where(ProjectMember.user_id == world.anna)
        ).scalar_one()
        session.delete(membership)
        session.commit()
        after = alert_owner_routing.resolve_owners_sync(session, world.project_id, scopes)
        assert [{owner.user_id for owner in owners} for owners in after] == [
            {world.nomail},
            {world.nomail},
            {world.oleg},
            set(),
        ]


# --- API -------------------------------------------------------------------------


async def test_rule_payloads_carry_notify_owners(client: AsyncClient) -> None:
    slug = "owner-rule"
    await client.post("/api/v1/projects", json={"name": slug, "slug": slug, "description": ""})
    destination = await client.post(
        f"/api/v1/projects/{slug}/alert-destinations",
        json={
            "type": "webhook",
            "name": "Hook",
            "target_url": "https://example.com/hook",
        },
    )
    assert destination.status_code == 201, destination.text
    rules_url = f"/api/v1/projects/{slug}/alert-destinations/{destination.json()['id']}/rules"
    created = await client.post(rules_url, json={"name": "Owners", "notify_owners": True})
    assert created.status_code == 201, created.text
    assert created.json()["notify_owners"] is True

    patched = await client.patch(
        f"{rules_url}/{created.json()['id']}", json={"notify_owners": False}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["notify_owners"] is False
    refused = await client.patch(
        f"{rules_url}/{created.json()['id']}", json={"notify_owners": None}
    )
    assert refused.status_code == 422

    default = await client.post(rules_url, json={"name": "Plain"})
    assert default.json()["notify_owners"] is False


async def test_inbox_cards_and_delivery_detail_show_owners(client: AsyncClient) -> None:
    world = await _api_world(client, "owner-inbox")

    inbox = await client.get(f"/api/v1/projects/{world.slug}/alert-inbox")
    assert inbox.status_code == 200, inbox.text
    (card,) = inbox.json()["items"]
    assert card["owners"] == [{"user_id": str(world.owner_id), "name": "Member"}]

    one = await client.get(f"/api/v1/projects/{world.slug}/alert-inbox/{world.group_id}")
    assert one.json()["owners"] == card["owners"]

    detail = await client.get(f"/api/v1/projects/{world.slug}/alert-deliveries/{world.delivery_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["owners_told"] == [{"user_id": str(world.owner_id), "name": "Member"}]


async def test_manual_incident_notify_notifies_owners_and_is_audited(
    client: AsyncClient,
) -> None:
    world = await _api_world(client, "owner-notify")

    resp = await client.post(
        f"/api/v1/projects/{world.slug}/alert-inbox/{world.group_id}/notify-owners"
    )
    assert resp.status_code == 200, resp.text
    (owner,) = resp.json()["owners"]
    assert owner == {"user_id": str(world.owner_id), "name": "Member", "told": True, "reason": None}

    async with TestSessionLocal() as session:
        note = (
            await session.execute(
                select(Notification).where(
                    Notification.project_id == world.project_id,
                    Notification.kind == "mention",
                )
            )
        ).scalar_one()
        assert note.user_id == world.owner_id
        assert "Track" in note.title
        assert f"/alerting?incident={world.group_id}" in note.url
        audit = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == "alert_inbox.notify_owners")
            )
        ).scalar_one()
        assert audit.target_id == world.group_id
        assert audit.payload == {
            "owners": [{"user_id": str(world.owner_id), "told": True}],
        }

    missing = await client.post(
        f"/api/v1/projects/{world.slug}/alert-inbox/{uuid.uuid4()}/notify-owners"
    )
    assert missing.status_code == 404


async def test_signal_notify_reaches_the_metric_owner(client: AsyncClient) -> None:
    world = await _api_world(client, "owner-signal")
    url = f"/api/v1/projects/{world.slug}/signals/notify-owners"
    body = {
        "scope_type": "metric",
        "scope_ref": str(world.metric_id),
        "scan_config_id": None,
        "bucket": BUCKET.isoformat(),
    }

    resp = await client.post(url, json=body)
    assert resp.status_code == 200, resp.text
    assert resp.json()["owners"] == [
        {"user_id": str(world.owner_id), "name": "Member", "told": True, "reason": None}
    ]

    async with TestSessionLocal() as session:
        note = (
            await session.execute(
                select(Notification).where(
                    Notification.project_id == world.project_id,
                    Notification.kind == "mention",
                )
            )
        ).scalar_one()
        assert "Conversions" in note.title
        assert f"/monitoring/metric/{world.metric_id}?signal=" in note.url

    unknown = await client.post(url, json={**body, "bucket": "2020-01-01T00:00:00Z"})
    assert unknown.status_code == 404


async def test_manual_notify_needs_an_editor_member(client: AsyncClient) -> None:
    world = await _api_world(client, "owner-gates")
    viewer = await persisted_member_user(
        world.project_id, role="viewer", email="viewer-owner@example.com"
    )
    async with TestSessionLocal() as session:
        outsider = User(
            id=uuid.uuid4(), email="outsider-owner@example.com", name="O", password_hash="x"
        )
        session.add(outsider)
        await session.commit()

    url = f"/api/v1/projects/{world.slug}/alert-inbox/{world.group_id}/notify-owners"

    def _as(user: User) -> Callable[[], Awaitable[User]]:
        async def _as_user() -> User:
            return user

        return _as_user

    for user, expected in ((viewer, 403), (outsider, 404)):
        app.dependency_overrides[get_current_user] = _as(user)
        try:
            resp = await client.post(url)
        finally:
            app.dependency_overrides.pop(get_current_user, None)
        assert resp.status_code == expected, resp.text

    async with TestSessionLocal() as session:
        rows = (
            await session.scalars(
                select(Notification).where(Notification.project_id == world.project_id)
            )
        ).all()
        assert rows == []


async def test_manual_notify_has_a_per_owner_cooldown(client: AsyncClient) -> None:
    world = await _api_world(client, "owner-cooldown")
    url = f"/api/v1/projects/{world.slug}/alert-inbox/{world.group_id}/notify-owners"

    first = await client.post(url)
    assert first.json()["owners"][0]["told"] is True
    second = await client.post(url)
    assert second.status_code == 200, second.text
    (owner,) = second.json()["owners"]
    assert owner["told"] is False
    assert owner["reason"] == "asked less than 10 minutes ago"

    async with TestSessionLocal() as session:
        notes = list(
            (
                await session.scalars(
                    select(Notification).where(
                        Notification.project_id == world.project_id,
                        Notification.kind == "mention",
                    )
                )
            ).all()
        )
        assert len(notes) == 1
        notes[0].created_at = datetime.now(UTC) - timedelta(minutes=11)
        await session.commit()

    third = await client.post(url)
    assert third.json()["owners"][0]["told"] is True


async def test_inbox_card_owners_match_headline_item_on_digest_and_tie(
    client: AsyncClient,
) -> None:
    world = await _api_world(client, "owner-headline")
    other_type = await client.post(
        f"/api/v1/projects/{world.slug}/event-types",
        json={"name": "checkout", "display_name": "Checkout"},
    )
    assert other_type.status_code == 201, other_type.text
    other_type_id = uuid.UUID(other_type.json()["id"])
    other_owner = await persisted_member_user(
        world.project_id,
        role="editor",
        email="owner-checkout@example.com",
    )

    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    digest_group = uuid.uuid4()
    tie_group = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(EventTypeOwner(event_type_id=other_type_id, user_id=other_owner.id))
        base_delivery = await session.get(AlertDelivery, world.delivery_id)
        assert base_delivery is not None
        base_item = await session.scalar(
            select(AlertDeliveryItem).where(AlertDeliveryItem.delivery_id == world.delivery_id)
        )
        assert base_item is not None
        track_type_id = base_item.event_type_id
        assert track_type_id is not None

        d1 = AlertDelivery(
            id=uuid.uuid4(),
            project_id=world.project_id,
            scan_config_id=base_delivery.scan_config_id,
            destination_id=base_delivery.destination_id,
            rule_id=base_delivery.rule_id,
            channel="slack",
            status="sent",
            matched_count=2,
            payload_snapshot={},
            sent_at=now,
        )
        d2 = AlertDelivery(
            id=uuid.uuid4(),
            project_id=world.project_id,
            scan_config_id=base_delivery.scan_config_id,
            destination_id=base_delivery.destination_id,
            rule_id=base_delivery.rule_id,
            channel="slack",
            status="sent",
            matched_count=2,
            payload_snapshot={},
            sent_at=now,
        )
        session.add_all([d1, d2])
        await session.flush()
        session.add_all(
            [
                AlertDeliveryItem(
                    id=uuid.uuid4(),
                    delivery_id=d1.id,
                    scope_type="event_type",
                    scope_ref=str(track_type_id),
                    scope_name="Track",
                    event_type_id=track_type_id,
                    bucket=now - timedelta(hours=3),
                    span_from=now - timedelta(hours=3),
                    span_to=now - timedelta(hours=1),
                    direction="drop",
                    actual_count=10,
                    expected_count=40,
                    absolute_delta=30,
                    percent_delta=75,
                    correlation_group_id=digest_group,
                ),
                AlertDeliveryItem(
                    id=uuid.uuid4(),
                    delivery_id=d1.id,
                    scope_type="event_type",
                    scope_ref=str(other_type_id),
                    scope_name="Checkout",
                    event_type_id=other_type_id,
                    bucket=now - timedelta(hours=2),
                    direction="drop",
                    actual_count=20,
                    expected_count=40,
                    absolute_delta=20,
                    percent_delta=50,
                    correlation_group_id=digest_group,
                ),
                AlertDeliveryItem(
                    id=uuid.UUID(int=2**128 - 1),
                    delivery_id=d2.id,
                    scope_type="event_type",
                    scope_ref=str(track_type_id),
                    scope_name="Track",
                    event_type_id=track_type_id,
                    bucket=now - timedelta(hours=1),
                    direction="drop",
                    actual_count=30,
                    expected_count=40,
                    absolute_delta=10,
                    percent_delta=25,
                    correlation_group_id=tie_group,
                ),
                AlertDeliveryItem(
                    id=uuid.UUID(int=1),
                    delivery_id=d2.id,
                    scope_type="event_type",
                    scope_ref=str(other_type_id),
                    scope_name="Checkout",
                    event_type_id=other_type_id,
                    bucket=now - timedelta(hours=1),
                    direction="drop",
                    actual_count=2,
                    expected_count=40,
                    absolute_delta=38,
                    percent_delta=95,
                    correlation_group_id=tie_group,
                ),
            ]
        )
        await session.commit()

    inbox = await client.get(f"/api/v1/projects/{world.slug}/alert-inbox")
    assert inbox.status_code == 200, inbox.text
    by_id = {item["correlation_group_id"]: item for item in inbox.json()["items"]}

    digest_card = by_id[str(digest_group)]
    assert digest_card["scope_ref"] == str(track_type_id)
    assert digest_card["owners"] == [{"user_id": str(world.owner_id), "name": "Member"}]

    tie_card = by_id[str(tie_group)]
    assert tie_card["scope_ref"] == str(other_type_id)
    assert tie_card["owners"] == [{"user_id": str(other_owner.id), "name": other_owner.name}]

    for group_id, scope_name, expected in (
        (digest_group, "Track", digest_card["owners"]),
        (tie_group, "Checkout", tie_card["owners"]),
    ):
        notified = await client.post(
            f"/api/v1/projects/{world.slug}/alert-inbox/{group_id}/notify-owners"
        )
        assert notified.status_code == 200, notified.text
        assert [owner["user_id"] for owner in notified.json()["owners"]] == [
            owner["user_id"] for owner in expected
        ]
        async with TestSessionLocal() as session:
            notes = (
                await session.scalars(
                    select(Notification).where(
                        Notification.project_id == world.project_id,
                        Notification.kind == "mention",
                        Notification.url.contains(str(group_id)),
                    )
                )
            ).all()
            assert len(notes) == 1
            assert scope_name in notes[0].title
