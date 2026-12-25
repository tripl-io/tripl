"""Scans and event metrics, for tests of the metrics endpoints."""

import uuid
from datetime import datetime

from httpx import AsyncClient

from tripl.models.data_source import DataSource
from tripl.models.event_metric import EventMetric
from tripl.models.scan_config import ScanConfig
from tripl.tests.conftest import TestSessionLocal


async def _setup_metrics_project(
    client: AsyncClient,
    slug: str = "metrics-api",
) -> dict[str, str]:
    project_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Metrics API", "slug": slug},
    )
    project_id = project_resp.json()["id"]

    event_types: list[tuple[str, str]] = []
    for name, display_name in [("page", "Page"), ("track", "Track")]:
        et_resp = await client.post(
            f"/api/v1/projects/{slug}/event-types",
            json={"name": name, "display_name": display_name},
        )
        et_id = et_resp.json()["id"]
        field_resp = await client.post(
            f"/api/v1/projects/{slug}/event-types/{et_id}/fields",
            json={
                "name": "screen",
                "display_name": "Screen",
                "field_type": "string",
                "is_required": True,
            },
        )
        event_types.append((et_id, field_resp.json()["id"]))

    return {
        "project_id": project_id,
        "page_type_id": event_types[0][0],
        "page_field_id": event_types[0][1],
        "track_type_id": event_types[1][0],
        "track_field_id": event_types[1][1],
    }


async def _seed_event_metrics_at(
    project_id: str,
    event_id: str,
    *,
    name: str,
    points: list[tuple[datetime, int]],
) -> uuid.UUID:
    """Seed one scan config plus explicit (bucket, count) rows for one event."""
    async with TestSessionLocal() as session:
        data_source = DataSource(
            id=uuid.uuid4(),
            name=f"Window DS {uuid.uuid4().hex[:8]}",
            db_type="clickhouse",
            host="localhost",
            port=8123,
            database_name="default",
            username="default",
            password_encrypted="",
        )
        scan_config = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=data_source.id,
            project_id=uuid.UUID(project_id),
            event_type_id=None,
            name=name,
            base_query="SELECT time, event_name FROM events",
            event_type_column="event_name",
            time_column="time",
            cardinality_threshold=100,
            interval="1h",
        )
        session.add_all([data_source, scan_config])
        await session.flush()
        for bucket, count in points:
            session.add(
                EventMetric(
                    id=uuid.uuid4(),
                    scan_config_id=scan_config.id,
                    event_id=uuid.UUID(event_id),
                    event_type_id=None,
                    bucket=bucket,
                    count=count,
                )
            )
        await session.commit()
        return scan_config.id


async def _seed_platform_scan(
    client: AsyncClient, slug: str, *, platform_column: str | None
) -> tuple[str, dict[str, str]]:
    """Project + 2 events + a scan config (optionally platform-aware). Returns
    (scan_config_id, {event_name: event_id})."""
    proj = await client.post("/api/v1/projects", json={"name": "Platform", "slug": slug})
    project_id = proj.json()["id"]
    et = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "track", "display_name": "Track"},
    )
    et_id = et.json()["id"]
    events: dict[str, str] = {}
    for name in ("checkout", "signup"):
        ev = await client.post(
            f"/api/v1/projects/{slug}/events",
            json={"event_type_id": et_id, "name": name},
        )
        events[name] = ev.json()["id"]

    async with TestSessionLocal() as session:
        data_source = DataSource(
            id=uuid.uuid4(),
            name=f"Platform DS {uuid.uuid4().hex[:8]}",
            db_type="clickhouse",
            host="localhost",
            port=8123,
            database_name="default",
            username="default",
            password_encrypted="",
        )
        scan_config = ScanConfig(
            id=uuid.uuid4(),
            data_source_id=data_source.id,
            project_id=uuid.UUID(project_id),
            event_type_id=None,
            name="Platform Config",
            base_query="SELECT time, event_name FROM events",
            event_type_column="event_name",
            time_column="time",
            cardinality_threshold=100,
            interval="1h",
            platform_column=platform_column,
        )
        session.add_all([data_source, scan_config])
        # Flush parents first: SQLite enforces FK per-statement and the unit of
        # work has no ORM relationship linking scan_config to its metric/anomaly
        # rows, so without this the children can be inserted before scan_configs.
        await session.flush()
        scan_config_id = str(scan_config.id)
        await session.commit()
    return scan_config_id, events
