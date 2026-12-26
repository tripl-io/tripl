"""One signal on each surface that counts signals."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient

from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
)
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.scan_config import ScanConfig
from tripl.services.metrics.metrics_insights_service import get_active_signals
from tripl.tests.conftest import TestSessionLocal

# Recent, hour-aligned bucket so classify_signal_state keeps each scope's latest
# anomaly open (a latest_scan signal stays fresh only while its bucket is newer
# than now - 24h).
_BUCKET = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)


async def _create_data_source(client: AsyncClient, name: str) -> str:
    resp = await client.post(
        "/api/v1/data-sources",
        json={
            "name": name,
            "db_type": "clickhouse",
            "host": "localhost",
            "port": 8123,
            "database_name": "analytics",
            "username": "default",
            "password": "",
        },
    )
    assert resp.status_code == 201
    return resp.json()["id"]


async def _create_event_type(client: AsyncClient, slug: str, name: str) -> str:
    resp = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": name, "display_name": name.replace("_", " ").title()},
    )
    assert resp.status_code == 201
    return resp.json()["id"]


async def _create_scan(client: AsyncClient, slug: str, data_source_id: str, name: str) -> str:
    resp = await client.post(
        f"/api/v1/projects/{slug}/scans",
        json={"data_source_id": data_source_id, "name": name, "base_query": "SELECT 1"},
    )
    assert resp.status_code == 201
    return resp.json()["id"]


# 30 hours back: outside a bare 24h freshness window, inside the daily grid's own
# max(24h, 3 * 1d) = 72h horizon. Every surface that judges a daily catalog metric
# on the right grid keeps this signal open; every surface that falls back to 24h
# closes it. Metric-scope scope_refs are built with ``str(uuid)`` on BOTH the page
# and the badge path (no SQL cast is involved), so unlike the event scopes above a
# single seeded project can be read by every surface at once. Counted from the
# current hour, not from midnight: a day older must stay inside 72h at any time of day.
_DAILY_BUCKET = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=30)


def _metric_anomaly(metric_id: str, *, bucket: datetime = _DAILY_BUCKET) -> MetricAnomaly:
    """A metric-scope anomaly: project-global, NULL scan_config_id, keyed by metric id."""
    return MetricAnomaly(
        id=uuid.uuid4(),
        scan_config_id=None,
        scope_type="metric",
        scope_ref=str(uuid.UUID(metric_id)),
        event_id=None,
        event_type_id=None,
        bucket=bucket,
        actual_count=99,
        expected_count=40,
        stddev=5,
        z_score=8,
        direction="spike",
    )


async def _seed_daily_catalog_metric(
    client: AsyncClient,
    slug: str,
    *,
    inherits_scan_grid: bool,
) -> str:
    """Seed one anomalous catalog metric whose grid is DAILY, and return its id.

    ``inherits_scan_grid=False`` is a ``fact`` metric carrying ``interval='1d'``
    itself. ``inherits_scan_grid=True`` is an ``event_composition`` metric, which
    leaves ``interval`` NULL and rides the grid of the scan its stored values are
    stamped with — here a daily scan. Both are the same daily series; only where
    the grid is recorded differs, and no surface may care which.
    """
    project_resp = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert project_resp.status_code == 201
    project_id = uuid.UUID(project_resp.json()["id"])

    data_source_id = await _create_data_source(client, f"Warehouse {slug}")
    scan_id = await _create_scan(client, slug, data_source_id, "Daily Scan")

    metric_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        if inherits_scan_grid:
            # The source scan collects daily; the metric has no grid of its own.
            scan = await session.get(ScanConfig, uuid.UUID(scan_id))
            assert scan is not None
            scan.interval = "1d"
        session.add(
            MetricDefinition(
                id=metric_id,
                project_id=project_id,
                name=f"metric_{metric_id.hex[:8]}",
                display_name="Daily Metric",
                kind=(
                    MetricKind.event_composition.value
                    if inherits_scan_grid
                    else MetricKind.fact.value
                ),
                aggregation=None if inherits_scan_grid else MetricAggregation.count.value,
                composition=MetricComposition.single.value,
                config={},
                data_source_id=None if inherits_scan_grid else uuid.UUID(data_source_id),
                interval=None if inherits_scan_grid else "1d",
                status=MetricStatus.active.value,
                anomaly_detection_enabled=True,
            )
        )
        session.add(
            MetricValue(
                id=uuid.uuid4(),
                metric_definition_id=metric_id,
                # Only an ``event_composition`` metric stamps its values with the
                # source scan; that stamp IS where its grid is recorded.
                scan_config_id=uuid.UUID(scan_id) if inherits_scan_grid else None,
                bucket=_DAILY_BUCKET,
                value=99.0,
            )
        )
        session.add(_metric_anomaly(str(metric_id)))
        await session.commit()
    return str(metric_id)


async def _metric_signal_surfaces(
    client: AsyncClient,
    slug: str,
    metric_id: str,
    *,
    series_time_from: datetime | None = None,
) -> dict[str, object]:
    """Read the same catalog-metric signal from every surface that reports it.

    ``series_time_from`` is the drilldown's range picker: the other three
    surfaces are project-wide and have no range to pick, so it is the only knob
    that can make them disagree by construction.
    """
    async with TestSessionLocal() as session:
        page_signals = [
            signal
            for signal in await get_active_signals(session, slug, expanded=True)
            if signal.scope_type == "metric"
        ]

    summary = await client.get(f"/api/v1/projects/{slug}")
    assert summary.status_code == 200

    listing = await client.get(f"/api/v1/projects/{slug}/metrics")
    assert listing.status_code == 200
    listed = next(item for item in listing.json()["items"] if item["id"] == metric_id)

    series = await client.get(
        f"/api/v1/projects/{slug}/metrics/{metric_id}/series",
        # The range picker's query alias is ``from``, exactly as the frontend
        # sends it; ``params`` so the offset's ``+`` survives URL encoding.
        params={} if series_time_from is None else {"from": series_time_from.isoformat()},
    )
    assert series.status_code == 200

    return {
        "page": len(page_signals),
        "page_state": page_signals[0].state if page_signals else None,
        "badge": summary.json()["summary"]["monitoring_signal_count"],
        "list": listed["latest_signal"] is not None,
        "drilldown": series.json()["latest_signal"] is not None,
    }
