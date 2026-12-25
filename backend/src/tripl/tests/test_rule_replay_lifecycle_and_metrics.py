"""Rule replay: lifecycle findings are listed, unmonitored catalog metrics are not."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient

from tripl.models.data_source import DataSource
from tripl.models.domain_enums import MetricStatus
from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.lifecycle_finding import LifecycleFinding, LifecycleFindingKind
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.scan_config import ScanConfig
from tripl.tests.conftest import TestSessionLocal


async def _seed_project(client: AsyncClient, slug: str) -> tuple[uuid.UUID, uuid.UUID]:
    resp = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert resp.status_code == 201, resp.text
    project_id = uuid.UUID(resp.json()["id"])
    async with TestSessionLocal() as session, session.begin():
        source = DataSource(
            id=uuid.uuid4(),
            name=f"ds-{slug}",
            db_type="clickhouse",
            host="h",
            port=8123,
            database_name="d",
            username="u",
            password_encrypted="",
        )
        session.add(source)
        await session.flush()
        session.add(
            ScanConfig(
                id=uuid.uuid4(),
                data_source_id=source.id,
                project_id=project_id,
                name="sc",
                base_query="SELECT 1",
                cardinality_threshold=100,
                interval="1h",
            )
        )
    return project_id, source.id


async def _replay(client: AsyncClient, slug: str, **toggles: bool) -> dict[str, Any]:
    base = f"/api/v1/projects/{slug}/alert-destinations"
    destination = await client.post(
        base,
        json={
            "type": "slack",
            "name": "s",
            "enabled": True,
            "webhook_url": "https://hooks.slack.com/services/T1/B1/replay",
        },
    )
    assert destination.status_code == 201, destination.text
    rules = f"{base}/{destination.json()['id']}/rules"
    rule = await client.post(
        rules,
        json={
            "name": "r",
            "enabled": True,
            "include_project_total": False,
            "include_event_types": False,
            "include_events": False,
            "include_metrics": False,
            "include_lifecycle": False,
            "notify_on_spike": True,
            "notify_on_drop": True,
            "min_percent_delta": 0,
            "min_absolute_delta": 0,
            "min_expected_count": 0,
            **toggles,
        },
    )
    assert rule.status_code == 201, rule.text
    resp = await client.post(f"{rules}/{rule.json()['id']}/simulate?days=7")
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    return body


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(LifecycleFindingKind))
@pytest.mark.parametrize(
    ("age_days", "resolved", "listed"),
    [(1, False, True), (30, False, False), (1, True, False)],
)
async def test_replay_lists_open_findings_first_seen_in_the_window(
    client: AsyncClient,
    kind: LifecycleFindingKind,
    age_days: int,
    resolved: bool,
    listed: bool,
) -> None:
    slug = "replay-lifecycle"
    project_id, _ = await _seed_project(client, slug)
    now = datetime.now(UTC)
    async with TestSessionLocal() as session, session.begin():
        event_type = EventType(
            id=uuid.uuid4(), project_id=project_id, name="t", display_name="T", description=""
        )
        session.add(event_type)
        await session.flush()
        event = Event(
            id=uuid.uuid4(),
            project_id=project_id,
            event_type_id=event_type.id,
            name="signup",
            description="",
        )
        session.add(event)
        await session.flush()
        session.add(
            LifecycleFinding(
                project_id=project_id,
                event_id=event.id,
                kind=kind.value,
                first_seen_at=now - timedelta(days=age_days),
                last_seen_at=now,
                resolved_at=now if resolved else None,
                volume_24h=1240,
            )
        )

    body = await _replay(client, slug, include_lifecycle=True)

    assert body["anomalies_considered"] == int(listed)
    assert [f["scope_name"] for f in body["firings"]] == (["signup"] if listed else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("status", list(MetricStatus))
@pytest.mark.parametrize("detection", [True, False])
async def test_replay_counts_only_monitored_catalog_metrics(
    client: AsyncClient, status: MetricStatus, detection: bool
) -> None:
    slug = "replay-metric"
    project_id, source_id = await _seed_project(client, slug)
    metric_id = uuid.uuid4()
    async with TestSessionLocal() as session, session.begin():
        session.add(
            MetricDefinition(
                id=metric_id,
                project_id=project_id,
                name="signups",
                display_name="Signups",
                kind="sql",
                config={},
                data_source_id=source_id,
                interval="1h",
                status=status.value,
                anomaly_detection_enabled=detection,
            )
        )
        session.add(
            MetricAnomaly(
                id=uuid.uuid4(),
                scan_config_id=None,
                scope_type="metric",
                scope_ref=str(metric_id),
                bucket=datetime.now(UTC) - timedelta(days=1),
                actual_count=200.0,
                expected_count=20.0,
                stddev=1.0,
                z_score=10.0,
                direction="spike",
            )
        )

    body = await _replay(client, slug, include_metrics=True)

    monitored = status == MetricStatus.active and detection
    assert body["anomalies_considered"] == int(monitored)
    assert len(body["firings"]) == int(monitored)
