"""A project whose signals fall before and after a counter reset."""

import uuid
from datetime import UTC, datetime

from httpx import AsyncClient

from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.tests.conftest import TestSessionLocal

# Half-open reset window: rows strictly before ``_RESET_BEFORE`` are cleared.
_IN_PERIOD = datetime(2026, 1, 15, 12, tzinfo=UTC)
_RESET_BEFORE = "2026-03-01T00:00:00Z"


async def _setup_reset_project(client: AsyncClient, slug: str) -> dict[str, str]:
    """Create project + data source + scan config + event type + metric def."""
    project_resp = await client.post(
        "/api/v1/projects", json={"name": f"Reset {slug}", "slug": slug}
    )
    assert project_resp.status_code == 201, project_resp.text
    project_id = project_resp.json()["id"]

    ds_resp = await client.post(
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
    assert ds_resp.status_code == 201, ds_resp.text
    data_source_id = ds_resp.json()["id"]

    scan_resp = await client.post(
        f"/api/v1/projects/{slug}/scans",
        json={
            "data_source_id": data_source_id,
            "name": "Production scan",
            "base_query": "SELECT 1",
        },
    )
    assert scan_resp.status_code == 201, scan_resp.text
    scan_config_id = scan_resp.json()["id"]

    et_resp = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "page_view", "display_name": "Page View"},
    )
    assert et_resp.status_code == 201, et_resp.text
    event_type_id = et_resp.json()["id"]

    metric_definition_id = str(uuid.uuid4())
    async with TestSessionLocal() as session:
        session.add(
            MetricDefinition(
                id=uuid.UUID(metric_definition_id),
                project_id=uuid.UUID(project_id),
                name="conversion_rate",
                display_name="Conversion Rate",
                kind="sql",
                config={},
                data_source_id=uuid.UUID(data_source_id),
                interval="1h",
                status="active",
                unit="%",
            )
        )
        await session.commit()

    return {
        "project_id": project_id,
        "slug": slug,
        "scan_config_id": scan_config_id,
        "event_type_id": event_type_id,
        "metric_definition_id": metric_definition_id,
    }


def _anomaly(
    scan_config_id: str | None,
    scope_type: str,
    scope_ref: str,
    bucket: datetime,
    *,
    event_type_id: str | None = None,
) -> MetricAnomaly:
    return MetricAnomaly(
        id=uuid.uuid4(),
        scan_config_id=uuid.UUID(scan_config_id) if scan_config_id else None,
        scope_type=scope_type,
        scope_ref=scope_ref,
        event_id=None,
        event_type_id=uuid.UUID(event_type_id) if event_type_id else None,
        bucket=bucket,
        actual_count=42,
        expected_count=21,
        stddev=3,
        z_score=7,
        direction="spike",
    )
