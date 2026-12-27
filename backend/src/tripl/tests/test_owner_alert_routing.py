"""Route alerts to the owners of the affected event type (F07, #260).

Two halves. The WORKER half drives ``alerts.send_alert_delivery`` (and the
scheduled digest's ``send_alert_digest``) against a file-backed SQLite
database, then runs the ``notify_owners`` follow-up it enqueued, with SMTP
replaced by a recorder: who is an owner per scope (event type, event -> its
type, catalog metric owner, project total -> nobody), who is dropped
(non-members, no usable address), what a missing SMTP relay does (rows
``skipped``, the rule's own delivery still ``sent``), and that nothing is sent
twice for one delivery.

The API half covers the payloads (``owners`` on inbox cards and signals,
``owner_notifications`` on the delivery detail, ``notify_owners`` on rules)
and the two manual "Notify owners" routes with their membership / editor gates.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tripl.api.deps import get_current_user
from tripl.main import app
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_owner_notification import AlertOwnerNotification
from tripl.models.alert_rule import AlertRule
from tripl.models.audit_log import AuditLog
from tripl.models.event_type_owner import EventTypeOwner
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.user import User
from tripl.outbound.smtp import EmailConfig
from tripl.services.alerting import alert_owner_routing
from tripl.services.settings import app_settings_service
from tripl.tests._alert_owners import (
    BUCKET,
    Harness,
    World,
    _api_world,
    _build_world,
    _delivery,
    _email_config,
)
from tripl.tests._alert_owners import api_mail as api_mail
from tripl.tests._alert_owners import harness as harness
from tripl.tests._alert_owners import mail_org_ids as mail_org_ids
from tripl.tests._members import persisted_member_user
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.tasks import alert_digest_send, alert_owner_notify, alerts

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


def _rows(factory: sessionmaker[Session], delivery_id: str) -> list[AlertOwnerNotification]:
    with factory() as session:
        return list(
            session.execute(
                select(AlertOwnerNotification)
                .where(AlertOwnerNotification.delivery_id == uuid.UUID(delivery_id))
                .order_by(AlertOwnerNotification.email)
            ).scalars()
        )


def test_owners_are_resolved_per_scope_and_emailed_once_each(
    sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    with sync_session_factory() as session:
        world = _build_world(session)
        delivery_id = _full_delivery(session, world)

    assert alerts.send_alert_delivery.run(delivery_id)["status"] == "sent"
    assert harness.slack, "the rule's own destination still gets its message"
    assert harness.enqueued == [delivery_id]

    result = alert_owner_notify.notify_owners.run(delivery_id)
    assert result["status"] == "done"
    assert result["sent"] == 2

    by_recipient = {tuple(mail["recipients"])[0]: mail for mail in harness.emails}  # type: ignore[arg-type]
    # anna owns the type: its event_type item AND the event item (event -> type).
    # oleg owns the metric. stranger is no member; "no-address" has no email.
    assert set(by_recipient) == {"anna@example.com", "oleg@example.com"}
    anna_body = str(by_recipient["anna@example.com"]["body"])
    assert "2 signal(s) you own" in anna_body
    assert "Hi Anna" in anna_body
    assert "1 signal(s) you own" in str(by_recipient["oleg@example.com"]["body"])
    assert by_recipient["anna@example.com"]["from_address"] == "alerts@example.com"

    rows = _rows(sync_session_factory, delivery_id)
    assert [(row.email, row.status, row.source) for row in rows] == [
        ("anna@example.com", "sent", "rule"),
        ("oleg@example.com", "sent", "rule"),
    ]
    assert all(row.sent_at is not None for row in rows)


def test_a_repeat_run_or_a_retried_delivery_never_re_sends(
    sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    with sync_session_factory() as session:
        world = _build_world(session)
        delivery_id = _full_delivery(session, world)
    alerts.send_alert_delivery.run(delivery_id)
    alert_owner_notify.notify_owners.run(delivery_id)
    assert len(harness.emails) == 2

    again = alert_owner_notify.notify_owners.run(delivery_id)
    assert again["sent"] == 0
    assert again["already"] == 2
    # The main delivery re-run is "already_sent"; it re-queues the follow-up
    # (in case the sending run died before queueing it), which sends nothing.
    assert alerts.send_alert_delivery.run(delivery_id)["status"] == "already_sent"
    assert harness.enqueued == [delivery_id, delivery_id]
    assert alert_owner_notify.notify_owners.run(delivery_id)["already"] == 2
    assert len(harness.emails) == 2
    assert len(_rows(sync_session_factory, delivery_id)) == 2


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
    assert alert_owner_notify.notify_owners.run(unowned)["status"] == "no_owners"
    assert harness.emails == []
    assert _rows(sync_session_factory, unowned) == []

    with sync_session_factory() as session:
        quiet_world = _build_world(
            session, notify_owners=False, email_domain=f"quiet-{uuid.uuid4().hex[:8]}.example.com"
        )
        quiet = _full_delivery(session, quiet_world)
    assert alerts.send_alert_delivery.run(quiet)["status"] == "sent"
    assert quiet not in harness.enqueued
    # Even if a message arrived anyway, the switch is re-read and nothing goes out.
    assert alert_owner_notify.notify_owners.run(quiet)["status"] == "disabled"
    assert harness.emails == []


def test_missing_smtp_records_skipped_rows_and_keeps_the_delivery_sent(
    monkeypatch: pytest.MonkeyPatch, sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    monkeypatch.setattr(
        app_settings_service, "get_email_config_sync", lambda *_a, **_k: _email_config(host="")
    )
    with sync_session_factory() as session:
        world = _build_world(session)
        delivery_id = _full_delivery(session, world)

    assert alerts.send_alert_delivery.run(delivery_id)["status"] == "sent"
    result = alert_owner_notify.notify_owners.run(delivery_id)
    assert result["skipped"] == 2
    assert harness.emails == []
    rows = _rows(sync_session_factory, delivery_id)
    assert {row.status for row in rows} == {"skipped"}
    assert {row.error for row in rows} == {alert_owner_routing.SMTP_NOT_CONFIGURED}
    with sync_session_factory() as session:
        delivery = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert delivery is not None and delivery.status == "sent"


def test_a_failed_owner_email_is_recorded_and_does_not_touch_the_delivery(
    monkeypatch: pytest.MonkeyPatch, sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    def refuse(**kwargs: object) -> None:
        raise ValueError("SMTP refused 1 of 1 recipients")

    with sync_session_factory() as session:
        world = _build_world(session)
        delivery_id = _full_delivery(session, world)
    alerts.send_alert_delivery.run(delivery_id)
    monkeypatch.setattr("tripl.outbound.smtp.send", refuse)

    assert alert_owner_notify.notify_owners.run(delivery_id)["failed"] == 2
    rows = _rows(sync_session_factory, delivery_id)
    assert {row.status for row in rows} == {"failed"}
    assert all("refused" in (row.error or "") for row in rows)
    with sync_session_factory() as session:
        delivery = session.get(AlertDelivery, uuid.UUID(delivery_id))
        assert delivery is not None and delivery.status == "sent"


def test_a_rule_muted_after_its_delivery_sends_no_owner_email(
    sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    with sync_session_factory() as session:
        world = _build_world(session)
        delivery_id = _full_delivery(session, world)
    alerts.send_alert_delivery.run(delivery_id)
    with sync_session_factory() as session:
        rule = session.get(AlertRule, world.rule_id)
        assert rule is not None
        rule.muted_until = datetime.now(UTC) + timedelta(hours=1)
        session.commit()

    assert alert_owner_notify.notify_owners.run(delivery_id)["status"] == "muted"
    assert harness.emails == []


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
    assert harness.enqueued == [owned]

    assert alert_owner_notify.notify_owners.run(owned)["sent"] == 1
    assert [tuple(mail["recipients"]) for mail in harness.emails] == [("anna@example.com",)]  # type: ignore[arg-type]


def test_a_digest_owner_email_writes_times_in_the_project_zone_like_the_channel(
    sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    """The channel digest says 12:00 Europe/Moscow for a 09:00 UTC bucket. The
    owner's email for the same incident must not say 09:00 with no zone."""
    with sync_session_factory() as session:
        world = _build_world(session)
        project = session.get(Project, world.project_id)
        assert project is not None
        project.timezone = "Europe/Moscow"
        session.commit()
        delivery_id = _delivery(
            session,
            world,
            [("event_type", str(world.event_type_id), {"event_type_id": world.event_type_id})],
            digest=True,
        )

    alert_digest_send.send_alert_digest.run([delivery_id])
    assert "▼ 12:00 " in harness.slack[0]
    assert alert_owner_notify.notify_owners.run(delivery_id)["sent"] == 1

    body = str(harness.emails[0]["body"])
    assert "Times are in Europe/Moscow.\n1 down\n▼ 12:00 " in body
    assert "09:00" not in body


def test_a_rule_disabled_after_its_delivery_sends_no_owner_email(
    sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    with sync_session_factory() as session:
        world = _build_world(session)
        delivery_id = _full_delivery(session, world)
    alerts.send_alert_delivery.run(delivery_id)
    with sync_session_factory() as session:
        rule = session.get(AlertRule, world.rule_id)
        assert rule is not None
        rule.enabled = False
        session.commit()

    assert alert_owner_notify.notify_owners.run(delivery_id)["status"] == "muted"
    assert harness.emails == []
    assert _rows(sync_session_factory, delivery_id) == []


def test_a_concurrent_insert_claim_counts_as_already_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch, sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    with sync_session_factory() as session:
        world = _build_world(session)
        delivery_id = _full_delivery(session, world)
    alerts.send_alert_delivery.run(delivery_id)
    assert alert_owner_notify.notify_owners.run(delivery_id)["sent"] == 2

    # A run that read "no rows yet" just before the other run's commit: its
    # INSERT hits the unique key, and the IntegrityError is the lost claim.
    monkeypatch.setattr(alert_owner_notify, "_existing_rows", lambda *_a, **_k: {})
    again = alert_owner_notify.notify_owners.run(delivery_id)
    assert again["already"] == 2
    assert again["sent"] == 0
    assert len(harness.emails) == 2
    assert {row.status for row in _rows(sync_session_factory, delivery_id)} == {"sent"}


def test_one_owner_failing_to_render_does_not_stop_the_others(
    monkeypatch: pytest.MonkeyPatch, sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    real_build = alert_owner_routing.build_owner_email

    def build(**kwargs: str) -> tuple[str, str]:
        if kwargs["owner_name"] == "Anna":
            raise RuntimeError("template exploded")
        return real_build(**kwargs)

    monkeypatch.setattr(alert_owner_routing, "build_owner_email", build)
    with sync_session_factory() as session:
        world = _build_world(session)
        delivery_id = _full_delivery(session, world)
    alerts.send_alert_delivery.run(delivery_id)

    result = alert_owner_notify.notify_owners.run(delivery_id)
    assert (result["sent"], result["failed"]) == (1, 1)
    assert [tuple(mail["recipients"]) for mail in harness.emails] == [("oleg@example.com",)]  # type: ignore[arg-type]
    by_email = {row.email: row for row in _rows(sync_session_factory, delivery_id)}
    assert by_email["anna@example.com"].status == "failed"
    assert "template exploded" in (by_email["anna@example.com"].error or "")
    assert by_email["oleg@example.com"].status == "sent"


def test_skipped_rows_are_sent_once_smtp_is_configured(
    monkeypatch: pytest.MonkeyPatch, sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    monkeypatch.setattr(
        app_settings_service, "get_email_config_sync", lambda *_a, **_k: _email_config(host="")
    )
    with sync_session_factory() as session:
        world = _build_world(session)
        delivery_id = _full_delivery(session, world)
    alerts.send_alert_delivery.run(delivery_id)
    assert alert_owner_notify.notify_owners.run(delivery_id)["skipped"] == 2
    assert harness.emails == []

    monkeypatch.setattr(
        app_settings_service, "get_email_config_sync", lambda *_a, **_k: _email_config()
    )
    result = alert_owner_notify.notify_owners.run(delivery_id)
    assert result["sent"] == 2
    assert len(harness.emails) == 2
    rows = _rows(sync_session_factory, delivery_id)
    assert len(rows) == 2, "re-claimed in place, not duplicated"
    assert {(row.status, row.error) for row in rows} == {("sent", None)}


def test_a_stale_pending_claim_is_reclaimed_and_a_fresh_one_is_respected(
    sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    with sync_session_factory() as session:
        world = _build_world(session)
        delivery_id = _full_delivery(session, world)
    alerts.send_alert_delivery.run(delivery_id)
    now = datetime.now(UTC)
    with sync_session_factory() as session:
        for user_id, email, touched in (
            # A worker died mid-send long ago: its lease is over.
            (world.anna, "anna@example.com", now - timedelta(minutes=20)),
            # A worker is sending right now.
            (world.oleg, "oleg@example.com", now - timedelta(minutes=1)),
        ):
            session.add(
                AlertOwnerNotification(
                    project_id=world.project_id,
                    delivery_id=uuid.UUID(delivery_id),
                    user_id=user_id,
                    email=email,
                    status="pending",
                    created_at=touched,
                    updated_at=touched,
                )
            )
        session.commit()

    result = alert_owner_notify.notify_owners.run(delivery_id)
    assert (result["sent"], result["already"]) == (1, 1)
    assert [tuple(mail["recipients"]) for mail in harness.emails] == [("anna@example.com",)]  # type: ignore[arg-type]
    by_email = {row.email: row.status for row in _rows(sync_session_factory, delivery_id)}
    assert by_email == {"anna@example.com": "sent", "oleg@example.com": "pending"}


def test_an_already_sent_redelivery_still_queues_the_owner_follow_up(
    sync_session_factory: sessionmaker[Session], harness: Harness
) -> None:
    with sync_session_factory() as session:
        world = _build_world(session)
        delivery_id = _full_delivery(session, world)
        digest_id = _delivery(
            session,
            world,
            [("event_type", str(world.event_type_id), {"event_type_id": world.event_type_id})],
            digest=True,
        )
    assert alerts.send_alert_delivery.run(delivery_id)["status"] == "sent"
    # The sending run died before its enqueue reached the broker: nothing queued.
    harness.enqueued.clear()

    assert alerts.send_alert_delivery.run(delivery_id)["status"] == "already_sent"
    assert harness.enqueued == [delivery_id]
    assert alert_owner_notify.notify_owners.run(delivery_id)["sent"] == 2

    assert alert_digest_send.send_alert_digest.run([digest_id])["sent"] == 1
    assert alert_digest_send.send_alert_digest.run([digest_id])["status"] == "already_sent"
    assert harness.enqueued == [delivery_id, digest_id, digest_id]
    assert alert_owner_notify.notify_owners.run(digest_id)["sent"] == 1
    assert alert_owner_notify.notify_owners.run(digest_id)["already"] == 1
    assert len(harness.emails) == 3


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
        assert [[owner.user_id for owner in owners] for owners in before] == [
            [world.anna],
            [world.anna],
            [world.oleg],
            [],
        ]
        membership = session.execute(
            select(ProjectMember).where(ProjectMember.user_id == world.anna)
        ).scalar_one()
        session.delete(membership)
        session.commit()
        after = alert_owner_routing.resolve_owners_sync(session, world.project_id, scopes)
        assert [[owner.user_id for owner in owners] for owners in after] == [
            [],
            [],
            [world.oleg],
            [],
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
    # The stranger owns the type but is no member; names only, no addresses.
    assert card["owners"] == [{"user_id": str(world.owner_id), "name": "Member"}]

    one = await client.get(f"/api/v1/projects/{world.slug}/alert-inbox/{world.group_id}")
    assert one.json()["owners"] == card["owners"]

    detail = await client.get(f"/api/v1/projects/{world.slug}/alert-deliveries/{world.delivery_id}")
    assert detail.status_code == 200, detail.text
    (notification,) = detail.json()["owner_notifications"]
    assert notification["user_id"] == str(world.owner_id)
    assert notification["status"] == "sent"
    assert notification["email"] == f"owner-{world.slug}@example.com"


async def _project_org_id(project_id: uuid.UUID) -> uuid.UUID:
    async with TestSessionLocal() as session:
        project = await session.get(Project, project_id)
        assert project is not None
        return project.organization_id


async def test_manual_incident_notify_emails_owners_and_is_audited(
    client: AsyncClient,
    api_mail: list[dict[str, object]],
    mail_org_ids: list[uuid.UUID | None],
) -> None:
    world = await _api_world(client, "owner-notify")

    resp = await client.post(
        f"/api/v1/projects/{world.slug}/alert-inbox/{world.group_id}/notify-owners"
    )
    assert resp.status_code == 200, resp.text
    # The mail relay is the project's organization's, not the instance default.
    assert mail_org_ids == [await _project_org_id(world.project_id)]
    (owner,) = resp.json()["owners"]
    assert owner["user_id"] == str(world.owner_id)
    assert owner["status"] == "sent"
    assert [mail["recipients"] for mail in api_mail] == [[f"owner-{world.slug}@example.com"]]
    assert "Track" in str(api_mail[0]["body"])

    async with TestSessionLocal() as session:
        manual = (
            await session.execute(
                select(AlertOwnerNotification).where(AlertOwnerNotification.source == "manual")
            )
        ).scalar_one()
        assert manual.delivery_id is None
        assert manual.correlation_group_id == world.group_id
        audit = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == "alert_inbox.notify_owners")
            )
        ).scalar_one()
        assert audit.target_id == world.group_id

    missing = await client.post(
        f"/api/v1/projects/{world.slug}/alert-inbox/{uuid.uuid4()}/notify-owners"
    )
    assert missing.status_code == 404


async def test_manual_notify_without_smtp_records_skipped(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _api_world(client, "owner-nosmtp")

    asked: list[uuid.UUID | None] = []

    async def no_smtp(_session: object, *, org_id: uuid.UUID | None) -> EmailConfig:
        asked.append(org_id)
        return _email_config(host="")

    monkeypatch.setattr(app_settings_service, "get_email_config", no_smtp)
    resp = await client.post(
        f"/api/v1/projects/{world.slug}/alert-inbox/{world.group_id}/notify-owners"
    )
    assert resp.status_code == 200, resp.text
    (owner,) = resp.json()["owners"]
    assert owner["status"] == "skipped"
    assert owner["error"] == alert_owner_routing.SMTP_NOT_CONFIGURED
    assert asked == [await _project_org_id(world.project_id)]


async def test_signal_notify_reaches_the_metric_owner(
    client: AsyncClient, api_mail: list[dict[str, object]]
) -> None:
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
    assert [owner["user_id"] for owner in resp.json()["owners"]] == [str(world.owner_id)]
    assert "Conversions" in str(api_mail[0]["body"])

    unknown = await client.post(url, json={**body, "bucket": "2020-01-01T00:00:00Z"})
    assert unknown.status_code == 404


async def test_manual_notify_needs_an_editor_member(
    client: AsyncClient, api_mail: list[dict[str, object]]
) -> None:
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
        # A parameterless override: FastAPI introspects an override's signature,
        # so a ``user: User = user`` default would be read as a request field.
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
    assert api_mail == []


async def test_manual_notify_has_a_per_owner_cooldown(
    client: AsyncClient, api_mail: list[dict[str, object]]
) -> None:
    world = await _api_world(client, "owner-cooldown")
    url = f"/api/v1/projects/{world.slug}/alert-inbox/{world.group_id}/notify-owners"

    first = await client.post(url)
    assert first.json()["owners"][0]["status"] == "sent"
    second = await client.post(url)
    assert second.status_code == 200, second.text
    (owner,) = second.json()["owners"]
    assert owner["status"] == "skipped"
    assert owner["error"] == "notified 1 minute ago"
    assert len(api_mail) == 1

    async with TestSessionLocal() as session:
        manual = list(
            (
                await session.execute(
                    select(AlertOwnerNotification).where(
                        AlertOwnerNotification.source == "manual",
                        AlertOwnerNotification.project_id == world.project_id,
                    )
                )
            ).scalars()
        )
        # The cooled-down click is reported, not recorded.
        assert len(manual) == 1
        manual[0].sent_at = datetime.now(UTC) - timedelta(minutes=11)
        await session.commit()

    third = await client.post(url)
    assert third.json()["owners"][0]["status"] == "sent"
    assert len(api_mail) == 2


async def test_manual_notify_contacts_at_most_twenty_owners(
    client: AsyncClient,
    api_mail: list[dict[str, object]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = await _api_world(client, "owner-cap")
    async with TestSessionLocal() as session:
        crowd = [
            User(
                id=uuid.uuid4(),
                email=f"crowd-{index}@example.com",
                name=f"Crowd {index}",
                password_hash="x",
            )
            for index in range(25)
        ]
        session.add_all(crowd)
        await session.commit()
    contacts = [
        alert_owner_routing.OwnerContact(user_id=user.id, name=user.name or "", email=user.email)
        for user in crowd
    ]

    async def many_owners(*_args: object, **_kwargs: object) -> list[list[object]]:
        return [contacts]

    monkeypatch.setattr(alert_owner_routing, "resolve_owners", many_owners)
    resp = await client.post(
        f"/api/v1/projects/{world.slug}/alert-inbox/{world.group_id}/notify-owners"
    )
    assert resp.status_code == 200, resp.text
    owners = resp.json()["owners"]
    assert len(owners) == 20
    assert [owner["user_id"] for owner in owners] == [str(c.user_id) for c in contacts[:20]]
    assert len(api_mail) == 20


async def test_inbox_card_owners_match_headline_item_on_digest_and_tie(
    client: AsyncClient, api_mail: list[dict[str, object]]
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

        # Digest incident: Track's span_to is newest (headline), while Checkout
        # has a newer peak bucket.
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
        # Tie incident: same bucket, Checkout is louder (headline) than Track.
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

    for group_id, expected in (
        (digest_group, digest_card["owners"]),
        (tie_group, tie_card["owners"]),
    ):
        one = await client.get(f"/api/v1/projects/{world.slug}/alert-inbox/{group_id}")
        assert one.status_code == 200, one.text
        assert one.json()["owners"] == expected

    # The button on the card mails exactly those people, about that scope. In the tie
    # Track has the highest item id, so breaking the tie by id would mail its owner.
    for group_id, scope_name, expected in (
        (digest_group, "Track", digest_card["owners"]),
        (tie_group, "Checkout", tie_card["owners"]),
    ):
        api_mail.clear()
        notified = await client.post(
            f"/api/v1/projects/{world.slug}/alert-inbox/{group_id}/notify-owners"
        )
        assert notified.status_code == 200, notified.text
        assert [owner["user_id"] for owner in notified.json()["owners"]] == [
            owner["user_id"] for owner in expected
        ]
        [message] = api_mail
        assert scope_name in str(message["subject"])
