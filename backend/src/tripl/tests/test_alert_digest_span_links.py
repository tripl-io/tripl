"""A digest line's incident still owns the newest signal of its span.

A digest item's ``bucket`` is its incident's PEAK and ``span_from`` /
``span_to`` its latest run (``alert_flush._rehydrate``). Everything that joins
an item to the signals list used to match on ``bucket`` alone, and the signals
list shows each scope's NEWEST anomaly — the span's end. A spike at 14:00,
15:00 (peak) and 16:00 therefore left the 16:00 signal with no incident: muting
or resolving it in the Inbox no longer hid the signal, its verdict did not read
off the incident, an inbox move did not prune the signal's stale verdict, the
Inbox card's ``latest_bucket`` was the peak and the incident summary dated the
incident from the peak.

Event names are invented.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient

from tripl.alert_timeline import item_covers_bucket
from tripl.core.bucketing import to_utc
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.services.signals import incident_summary_facts
from tripl.tests._signal_verdicts import (
    _BUCKET,
    _badge,
    _expanded,
    _incident_status,
    _seed,
    _Seeded,
    _verdict_rows,
)
from tripl.tests.conftest import TestSessionLocal

pytestmark = pytest.mark.asyncio

# The run 3h-ago .. 1h-ago peaked in its middle; the signal shows its end.
_SPAN_FROM = _BUCKET - timedelta(hours=2)
_PEAK = _BUCKET - timedelta(hours=1)
_SPAN_TO = _BUCKET


async def _route_digest_line(client: AsyncClient, seeded: _Seeded) -> uuid.UUID:
    """Deliver the project_total signal as a 3-hour digest line peaking mid-run."""
    destination = await client.post(
        f"/api/v1/projects/{seeded.slug}/alert-destinations",
        json={
            "type": "slack",
            "name": "Slack",
            "enabled": True,
            "webhook_url": f"https://hooks.slack.com/services/T1/B1/{uuid.uuid4().hex[:8]}",
        },
    )
    assert destination.status_code == 201, destination.text
    rule = await client.post(
        f"/api/v1/projects/{seeded.slug}/alert-destinations/{destination.json()['id']}/rules",
        json={"name": "Slack rule", "enabled": True, "filters": []},
    )
    assert rule.status_code == 201, rule.text
    group_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        delivery = AlertDelivery(
            id=uuid.uuid4(),
            project_id=uuid.UUID(seeded.ids["project_id"]),
            scan_config_id=uuid.UUID(seeded.ids["scan_config_id"]),
            destination_id=uuid.UUID(destination.json()["id"]),
            rule_id=uuid.UUID(rule.json()["id"]),
            status="sent",
            channel="slack",
            matched_count=1,
            created_at=_BUCKET,
        )
        session.add(delivery)
        await session.flush()
        session.add(
            AlertDeliveryItem(
                delivery_id=delivery.id,
                scope_type="project_total",
                scope_ref=seeded.ids["scan_config_id"],
                scope_name="Project total",
                event_type_id=None,
                event_id=None,
                bucket=_PEAK,
                direction="drop",
                actual_count=10,
                expected_count=120,
                absolute_delta=110,
                percent_delta=91.7,
                correlation_group_id=group_id,
                span_from=_SPAN_FROM,
                span_to=_SPAN_TO,
                anomalous_buckets=3,
                episodes=1,
            )
        )
        await session.commit()
    return group_id


async def test_the_span_s_newest_signal_is_linked_to_the_incident(client: AsyncClient) -> None:
    seeded = await _seed(client, "span-link")
    group_id = await _route_digest_line(client, seeded)

    total = (await _expanded(client, seeded.slug))["project_total"]
    assert total["incident"] == {"id": str(group_id), "status": "open"}


async def test_resolving_the_incident_hides_the_span_s_newest_signal(
    client: AsyncClient,
) -> None:
    seeded = await _seed(client, "span-resolve")
    group_id = await _route_digest_line(client, seeded)
    assert await _badge(client, seeded.slug) == 2

    resolved = await client.post(
        f"/api/v1/projects/{seeded.slug}/alert-inbox/{group_id}/actions",
        json={"action": "resolve", "note": "campaign ended"},
    )
    assert resolved.status_code == 200, resolved.text
    total = (await _expanded(client, seeded.slug))["project_total"]
    assert total["verdict"]["verdict"] == "expected"
    assert total["verdict"]["source"] == "incident"
    assert await _badge(client, seeded.slug) == 1


async def test_a_verdict_on_the_span_s_newest_signal_moves_and_is_pruned_with_it(
    client: AsyncClient,
) -> None:
    seeded = await _seed(client, "span-prune")
    group_id = await _route_digest_line(client, seeded)
    verdict = {
        "scan_config_id": seeded.ids["scan_config_id"],
        "scope_type": "project_total",
        "scope_ref": seeded.ids["scan_config_id"],
        "bucket": _SPAN_TO.isoformat(),
        "verdict": "tracking_bug",
    }
    resp = await client.post(seeded.verdict_url, json=verdict)
    assert resp.status_code == 200, resp.text
    assert resp.json()["incident"] == {"id": str(group_id), "status": "acknowledged"}
    assert await _incident_status(group_id) == "acknowledged"
    assert [str(row.action) for row in await _verdict_rows()] == ["tracking_bug"]

    reopened = await client.post(
        f"/api/v1/projects/{seeded.slug}/alert-inbox/{group_id}/actions",
        json={"action": "reopen"},
    )
    assert reopened.status_code == 200, reopened.text
    assert await _verdict_rows() == []


async def test_the_inbox_card_was_last_seen_at_the_span_s_end(client: AsyncClient) -> None:
    seeded = await _seed(client, "span-card")
    group_id = await _route_digest_line(client, seeded)

    resp = await client.get(f"/api/v1/projects/{seeded.slug}/alert-inbox/{group_id}")
    assert resp.status_code == 200, resp.text
    assert to_utc(datetime.fromisoformat(resp.json()["latest_bucket"])) == _SPAN_TO


async def test_the_incident_summary_dates_the_incident_from_its_run_start(
    client: AsyncClient,
) -> None:
    seeded = await _seed(client, "span-summary")
    group_id = await _route_digest_line(client, seeded)

    async with TestSessionLocal() as session:
        scopes, first_bucket = await incident_summary_facts._load_scopes(
            session, uuid.UUID(seeded.ids["project_id"]), group_id
        )
    assert first_bucket is not None and to_utc(first_bucket) == _SPAN_FROM
    # The scope still quotes the peak and its reading, as the line did.
    (scope,) = scopes
    assert to_utc(scope.bucket) == _PEAK
    assert scope.actual_count == 10


@pytest.mark.parametrize(
    ("wanted", "covered"),
    [
        (_PEAK, True),
        (_SPAN_FROM, True),
        (_SPAN_TO, True),
        (_SPAN_FROM - timedelta(hours=1), False),
        (_SPAN_TO + timedelta(hours=1), False),
    ],
)
async def test_a_line_covers_its_peak_and_its_span_only(wanted: datetime, covered: bool) -> None:
    assert item_covers_bucket(_PEAK, _SPAN_FROM, _SPAN_TO, wanted) is covered


async def test_a_line_without_a_span_covers_its_bucket_only() -> None:
    assert item_covers_bucket(_PEAK, None, None, _PEAK)
    assert not item_covers_bucket(_PEAK, None, None, _SPAN_TO)
