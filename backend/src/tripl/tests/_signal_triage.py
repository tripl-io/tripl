"""An open signal to triage."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.event_metric import EventMetric
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.project import Project
from tripl.tests.conftest import TestSessionLocal

# Recent and hour-aligned, so both seeded scopes classify as open signals.
_BUCKET = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)


class _Seeded:
    def __init__(self, slug: str, scan_config_id: str, event_type_id: str) -> None:
        self.slug = slug
        self.scan_config_id = scan_config_id
        self.event_type_id = event_type_id

    @property
    def base(self) -> str:
        return f"/api/v1/projects/{self.slug}/anomalies/signals"

    @property
    def verdict_url(self) -> str:
        return f"/api/v1/projects/{self.slug}/signals/verdict"

    def event_type_scope(self, **extra: Any) -> dict[str, Any]:
        return {
            "scan_config_id": self.scan_config_id,
            "scope_type": "event_type",
            "scope_ref": self.event_type_id,
            "bucket": _BUCKET.isoformat(),
            **extra,
        }

    def project_total_scope(self, **extra: Any) -> dict[str, Any]:
        return {
            "scan_config_id": self.scan_config_id,
            "scope_type": "project_total",
            "scope_ref": self.scan_config_id,
            "bucket": _BUCKET.isoformat(),
            **extra,
        }


async def _seed(client: AsyncClient, slug: str = "triage") -> _Seeded:
    """One scan with two open, significant signals: project_total and event_type."""
    assert (
        await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    ).status_code == 201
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
    assert data_source.status_code == 201
    event_type = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "checkout", "display_name": "Checkout"},
    )
    assert event_type.status_code == 201
    scan = await client.post(
        f"/api/v1/projects/{slug}/scans",
        json={
            "data_source_id": data_source.json()["id"],
            "name": "Scan",
            "base_query": "SELECT 1",
        },
    )
    assert scan.status_code == 201
    scan_config_id = scan.json()["id"]
    event_type_id = event_type.json()["id"]

    async with TestSessionLocal() as session:
        session.add(
            EventMetric(
                scan_config_id=uuid.UUID(scan_config_id),
                event_id=None,
                event_type_id=uuid.UUID(event_type_id),
                bucket=_BUCKET,
                count=42,
            )
        )
        for scope_type, scope_ref, et_id in (
            ("project_total", scan_config_id, None),
            ("event_type", event_type_id, uuid.UUID(event_type_id)),
        ):
            session.add(
                MetricAnomaly(
                    scan_config_id=uuid.UUID(scan_config_id),
                    scope_type=scope_type,
                    scope_ref=scope_ref,
                    event_id=None,
                    event_type_id=et_id,
                    bucket=_BUCKET,
                    actual_count=99,
                    expected_count=40,
                    stddev=5,
                    z_score=8,
                    direction="spike",
                )
            )
        await session.commit()
    return _Seeded(slug, scan_config_id, event_type_id)


async def _project_id(slug: str) -> uuid.UUID:
    async with TestSessionLocal() as session:
        return (await session.execute(select(Project.id).where(Project.slug == slug))).scalar_one()
