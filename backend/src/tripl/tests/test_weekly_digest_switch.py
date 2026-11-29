"""A destination's own switch for the weekly plan digest.

The weekly plan digest goes to every enabled Slack and email destination of a
project. ``weekly_digest_enabled`` lets one destination keep its alerts and stop
receiving the digest. It is on by default, so nothing changes for a destination
nobody touched.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

import tripl.worker.celery_app  # noqa: F401  (registers the tasks first)
from tripl.models import Base
from tripl.models.alert_destination import AlertDestination, AlertDestinationType
from tripl.models.project import Project
from tripl.worker.tasks.alerts import send_weekly_plan_digest

_DIGEST = "tripl.worker.tasks.alerts_digest"


@pytest.fixture
def sync_session_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'weekly_digest_switch.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
        Base.metadata.drop_all(engine)
    finally:
        engine.dispose()


def test_the_weekly_digest_skips_a_destination_whose_switch_is_off(
    sync_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = Project(
        id=uuid.uuid4(),
        name="Checkout",
        slug=f"checkout-{uuid.uuid4().hex[:8]}",
        description="",
        is_demo=False,
    )
    with_digest = AlertDestination(
        id=uuid.uuid4(),
        project_id=project.id,
        type=AlertDestinationType.slack.value,
        name="Team channel",
        enabled=True,
        webhook_url_encrypted="fake-secret",
    )
    alerts_only = AlertDestination(
        id=uuid.uuid4(),
        project_id=project.id,
        type=AlertDestinationType.slack.value,
        name="On-call channel",
        enabled=True,
        weekly_digest_enabled=False,
        webhook_url_encrypted="fake-secret",
    )
    with sync_session_factory() as session:
        session.add_all([project, with_digest, alerts_only])
        session.commit()

    reached: list[str] = []

    def fake_send(*, destination: AlertDestination, **_: object) -> None:
        reached.append(destination.name)

    monkeypatch.setattr(f"{_DIGEST}._get_sync_session", sync_session_factory)
    monkeypatch.setattr(
        f"{_DIGEST}._build_plan_digest_message",
        lambda session, *, project, now: f"Weekly tripl digest for {project.name}",
    )
    monkeypatch.setattr(f"{_DIGEST}._send_digest_to_destination", fake_send)

    result = send_weekly_plan_digest.run()

    assert reached == ["Team channel"]
    assert result == {"destinations_checked": 1, "sent": 1, "failed": 0}


@pytest.mark.asyncio
async def test_the_switch_is_on_by_default_and_can_be_turned_off_and_on(
    client: AsyncClient,
) -> None:
    project = await client.post(
        "/api/v1/projects",
        json={"name": "Digest Switch", "slug": "digest-switch", "description": ""},
    )
    assert project.status_code == 201
    base = "/api/v1/projects/digest-switch/alert-destinations"

    created = await client.post(
        base,
        json={
            "type": "slack",
            "name": "Team channel",
            "webhook_url": "https://hooks.slack.com/services/T000/B000/XXX",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["weekly_digest_enabled"] is True
    destination_id = created.json()["id"]

    off = await client.patch(f"{base}/{destination_id}", json={"weekly_digest_enabled": False})
    assert off.status_code == 200, off.text
    assert off.json()["weekly_digest_enabled"] is False
    # Only the digest switch moved: the destination still sends its alerts.
    assert off.json()["enabled"] is True

    listed = await client.get(base)
    assert [row["weekly_digest_enabled"] for row in listed.json()] == [False]

    on = await client.patch(f"{base}/{destination_id}", json={"weekly_digest_enabled": True})
    assert on.json()["weekly_digest_enabled"] is True

    # The column is NOT NULL: an explicit null is refused, not stored.
    null = await client.patch(f"{base}/{destination_id}", json={"weekly_digest_enabled": None})
    assert null.status_code == 422


@pytest.mark.asyncio
async def test_a_destination_can_be_created_without_the_digest(client: AsyncClient) -> None:
    project = await client.post(
        "/api/v1/projects",
        json={"name": "Digest Off", "slug": "digest-off", "description": ""},
    )
    assert project.status_code == 201

    created = await client.post(
        "/api/v1/projects/digest-off/alert-destinations",
        json={
            "type": "slack",
            "name": "On-call channel",
            "weekly_digest_enabled": False,
            "webhook_url": "https://hooks.slack.com/services/T000/B000/XXX",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["weekly_digest_enabled"] is False
