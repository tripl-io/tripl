"""Every owner email writes its times in the project's zone, and names the zone."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.project import Project
from tripl.tests._alert_owners import BUCKET, Harness, _api_world, _build_world, _delivery
from tripl.tests._alert_owners import api_mail as api_mail
from tripl.tests._alert_owners import harness as harness
from tripl.tests._alert_owners import mail_org_ids as mail_org_ids
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.tasks import alert_owner_notify, alerts

__all__ = ["api_mail", "harness", "mail_org_ids"]

ZONE = "Europe/Moscow"


def _assert_zoned(body: str) -> None:
    assert f"Times are in {ZONE}.\n" in body
    # The 09:00 UTC bucket, with its one-hour interval, on the Moscow clock.
    assert "12:00" in body
    assert "13:00" in body
    assert "09:00" not in body


@pytest.mark.parametrize("scope", ["event_type", "event", "metric", "project_total"])
def test_an_immediate_owner_email_is_timed_like_the_channel(
    sync_session_factory: sessionmaker[Session], harness: Harness, scope: str
) -> None:
    with sync_session_factory() as session:
        world = _build_world(session)
        project = session.get(Project, world.project_id)
        assert project is not None
        project.timezone = ZONE
        session.commit()
        items: dict[str, tuple[str, dict[str, object]]] = {
            "event_type": (str(world.event_type_id), {"event_type_id": world.event_type_id}),
            "event": (str(world.event_id), {"event_id": world.event_id}),
            "metric": (str(world.metric_id), {}),
            # Nobody owns the project total, so an owned item rides with it.
            "project_total": (str(world.scan_config_id), {}),
        }
        chosen = [(scope, *items[scope])]
        if scope == "project_total":
            chosen.append(("metric", *items["metric"]))
        delivery_id = _delivery(session, world, chosen)

    alerts.send_alert_delivery.run(delivery_id)
    assert alert_owner_notify.notify_owners.run(delivery_id)["sent"] == 1

    _assert_zoned(str(harness.emails[0]["body"]))


@pytest.mark.parametrize("path", ["incident", "signal"])
async def test_a_manual_owner_email_is_timed_in_the_project_zone(
    client: AsyncClient,
    api_mail: list[dict[str, object]],
    path: str,
) -> None:
    world = await _api_world(client, f"owner-times-{path}")
    async with TestSessionLocal() as session:
        project = await session.get(Project, world.project_id)
        assert project is not None
        project.timezone = ZONE
        await session.commit()
    base = f"/api/v1/projects/{world.slug}"

    if path == "incident":
        resp = await client.post(f"{base}/alert-inbox/{world.group_id}/notify-owners")
    else:
        resp = await client.post(
            f"{base}/signals/notify-owners",
            json={
                "scope_type": "metric",
                "scope_ref": str(world.metric_id),
                "scan_config_id": None,
                "bucket": BUCKET.isoformat(),
            },
        )
    assert resp.status_code == 200, resp.text
    assert uuid.UUID(resp.json()["owners"][0]["user_id"]) == world.owner_id

    _assert_zoned(str(api_mail[0]["body"]))
