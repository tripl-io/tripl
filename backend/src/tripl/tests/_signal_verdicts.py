"""An incident with a verdict on its signal."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.alert_correlation_state import AlertCorrelationState
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.event_metric import EventMetric
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.signal_triage import SignalTriage
from tripl.tests.conftest import TestSessionLocal

# Recent and hour-aligned, so every seeded scope classifies as an open signal.
_BUCKET = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)


class _Seeded:
    def __init__(self, ids: dict[str, str], slug: str) -> None:
        self.ids = ids
        self.slug = slug

    @property
    def verdict_url(self) -> str:
        return f"/api/v1/projects/{self.slug}/signals/verdict"

    def event_scope(self, **extra: Any) -> dict[str, Any]:
        return {
            "scan_config_id": self.ids["scan_config_id"],
            "scope_type": "event",
            "scope_ref": self.ids["event_id"],
            "bucket": _BUCKET.isoformat(),
            **extra,
        }

    def total_scope(self, **extra: Any) -> dict[str, Any]:
        return {
            "scan_config_id": self.ids["scan_config_id"],
            "scope_type": "project_total",
            "scope_ref": self.ids["scan_config_id"],
            "bucket": _BUCKET.isoformat(),
            **extra,
        }

    def params(self, scope: dict[str, Any]) -> dict[str, Any]:
        return {key: scope[key] for key in ("scan_config_id", "scope_type", "scope_ref", "bucket")}


async def _seed(client: AsyncClient, slug: str) -> _Seeded:
    """Project + event + scan with two open, significant signals: event and project_total."""
    created = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert created.status_code == 201, created.text
    event_type = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "page_view", "display_name": "Page View"},
    )
    assert event_type.status_code == 201, event_type.text
    event = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={
            "event_type_id": event_type.json()["id"],
            "name": "Landing Viewed",
            "status": "implemented",
        },
    )
    assert event.status_code == 201, event.text
    data_source = await client.post(
        "/api/v1/data-sources",
        json={
            "name": f"Warehouse {slug}",
            "db_type": "clickhouse",
            "host": "localhost",
            "port": 8123,
            "database_name": "analytics",
            "username": "default",
            "password": "",
        },
    )
    assert data_source.status_code == 201, data_source.text
    scan = await client.post(
        f"/api/v1/projects/{slug}/scans",
        json={
            "data_source_id": data_source.json()["id"],
            "name": "Scan",
            "base_query": "SELECT 1",
        },
    )
    assert scan.status_code == 201, scan.text
    project = await client.get(f"/api/v1/projects/{slug}")
    ids = {
        "project_id": project.json()["id"],
        "event_type_id": event_type.json()["id"],
        "event_id": event.json()["id"],
        "scan_config_id": scan.json()["id"],
    }
    scan_id = uuid.UUID(ids["scan_config_id"])
    async with TestSessionLocal() as session:
        session.add(
            EventMetric(
                scan_config_id=scan_id,
                event_id=None,
                event_type_id=uuid.UUID(ids["event_type_id"]),
                bucket=_BUCKET,
                count=480,
            )
        )
        session.add(
            EventMetric(
                scan_config_id=scan_id,
                event_id=uuid.UUID(ids["event_id"]),
                event_type_id=None,
                bucket=_BUCKET,
                count=480,
            )
        )
        # Opposite directions, so the event signal is not folded under the total.
        for scope_type, scope_ref, event_id, direction in (
            ("project_total", ids["scan_config_id"], None, "drop"),
            ("event", ids["event_id"], uuid.UUID(ids["event_id"]), "spike"),
        ):
            session.add(
                MetricAnomaly(
                    scan_config_id=scan_id,
                    scope_type=scope_type,
                    scope_ref=scope_ref,
                    event_id=event_id,
                    event_type_id=None,
                    bucket=_BUCKET,
                    actual_count=480 if direction == "spike" else 30,
                    expected_count=120,
                    stddev=10,
                    z_score=9 if direction == "spike" else -9,
                    direction=direction,
                    created_at=_BUCKET,
                )
            )
        await session.commit()
    return _Seeded(ids, slug)


async def _route_total_to_incident(
    client: AsyncClient, seeded: _Seeded, *, delivered_at: datetime = _BUCKET
) -> uuid.UUID:
    """Deliver the project_total signal into an inbox incident; return its group id."""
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
            created_at=delivered_at,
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
                bucket=_BUCKET,
                direction="drop",
                actual_count=30,
                expected_count=120,
                absolute_delta=90,
                percent_delta=75.0,
                correlation_group_id=group_id,
            )
        )
        await session.commit()
    return group_id


async def _badge(client: AsyncClient, slug: str) -> int:
    resp = await client.get(f"/api/v1/projects/{slug}")
    assert resp.status_code == 200, resp.text
    return resp.json()["summary"]["monitoring_signal_count"]


async def _expanded(client: AsyncClient, slug: str, **params: Any) -> dict[str, dict[str, Any]]:
    resp = await client.get(
        f"/api/v1/projects/{slug}/anomalies/signals", params={"expanded": "true", **params}
    )
    assert resp.status_code == 200, resp.text
    return {signal["scope_type"]: signal for signal in resp.json()}


async def _incident_status(group_id: uuid.UUID) -> str | None:
    async with TestSessionLocal() as session:
        state = await session.scalar(
            select(AlertCorrelationState).where(
                AlertCorrelationState.correlation_group_id == group_id
            )
        )
        return None if state is None else str(state.status)


async def _verdict_rows() -> list[SignalTriage]:
    async with TestSessionLocal() as session:
        return list((await session.execute(select(SignalTriage))).scalars())
