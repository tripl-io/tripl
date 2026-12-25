"""Projects with scans, metric rows and anomalies."""

from __future__ import annotations

import uuid

from httpx import AsyncClient

from tripl.models.event_metric import EventMetric
from tripl.models.metric_anomaly import MetricAnomaly


async def _make_project_with_scan(
    client: AsyncClient, slug: str, *, interval: str | None = None
) -> tuple[str, str, str]:
    """Create a project + event_type + event + scan config; return their ids."""
    await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    event_type_resp = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "page_view", "display_name": "Page View"},
    )
    event_type_id = event_type_resp.json()["id"]
    event_resp = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={"event_type_id": event_type_id, "name": "Landing Viewed", "status": "implemented"},
    )
    event_id = event_resp.json()["id"]
    data_source_resp = await client.post(
        "/api/v1/data-sources",
        json={
            "name": "Warehouse",
            "db_type": "clickhouse",
            "host": "localhost",
            "port": 8123,
            "database_name": "analytics",
            "username": "default",
            "password": "",
        },
    )
    scan_body: dict[str, object] = {
        "data_source_id": data_source_resp.json()["id"],
        "name": "Production scan",
        "base_query": "SELECT 1",
    }
    if interval is not None:
        scan_body["interval"] = interval
    scan_resp = await client.post(f"/api/v1/projects/{slug}/scans", json=scan_body)
    scan_config_id = scan_resp.json()["id"]
    return event_type_id, event_id, scan_config_id


def _metric_rows(scan_config_id: str, event_type_id: str, event_id: str, bucket):
    """Two EventMetric rows so all three scopes classify against a live bucket.

    Row A (event_id NULL, event_type_id set) anchors the project_total and
    event_type metric maxes; Row B (event_id set, event_type_id NULL) anchors
    the event metric max. Kept on distinct (event_type_id / event_id) keys so
    the per-scope unique constraints are not violated on the same bucket.
    """
    return [
        EventMetric(
            id=uuid.uuid4(),
            scan_config_id=uuid.UUID(scan_config_id),
            event_id=None,
            event_type_id=uuid.UUID(event_type_id),
            bucket=bucket,
            count=480,
        ),
        EventMetric(
            id=uuid.uuid4(),
            scan_config_id=uuid.UUID(scan_config_id),
            event_id=uuid.UUID(event_id),
            event_type_id=None,
            bucket=bucket,
            count=480,
        ),
    ]


def _anomaly(scan_config_id, scope_type, scope_ref, bucket, *, event_id=None, event_type_id=None):
    return MetricAnomaly(
        id=uuid.uuid4(),
        scan_config_id=uuid.UUID(scan_config_id),
        scope_type=scope_type,
        scope_ref=scope_ref,
        event_id=uuid.UUID(event_id) if event_id else None,
        event_type_id=uuid.UUID(event_type_id) if event_type_id else None,
        bucket=bucket,
        actual_count=480,
        expected_count=120,
        stddev=40,
        z_score=9,
        direction="spike",
        created_at=bucket,
    )


async def _project_with_scan(
    client: AsyncClient, slug: str, *, interval: str | None = None
) -> dict[str, str]:
    """Project + event type + event + scan config; returns their ids."""
    created = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert created.status_code == 201, created.text
    event_type = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "page_view", "display_name": "Page View"},
    )
    assert event_type.status_code == 201, event_type.text
    event_type_id = event_type.json()["id"]
    event = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={"event_type_id": event_type_id, "name": "Landing Viewed", "status": "implemented"},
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
    scan_body: dict[str, object] = {
        "data_source_id": data_source.json()["id"],
        "name": "Production scan",
        "base_query": "SELECT 1",
    }
    if interval is not None:
        scan_body["interval"] = interval
    scan = await client.post(f"/api/v1/projects/{slug}/scans", json=scan_body)
    assert scan.status_code == 201, scan.text
    project = await client.get(f"/api/v1/projects/{slug}")
    return {
        "project_id": project.json()["id"],
        "event_type_id": event_type_id,
        "event_id": event.json()["id"],
        "scan_config_id": scan.json()["id"],
    }
