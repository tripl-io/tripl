"""Catalog metrics with stored values, for tests of the series endpoints."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient

from tripl.models.data_source import DataSource
from tripl.models.domain_enums import MetricComposition, MetricKind, MetricStatus
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.metric_value_breakdown import MetricValueBreakdown
from tripl.models.scan_config import ScanConfig
from tripl.tests.conftest import TestSessionLocal

# Three 1h-aligned buckets; b1 is intentionally left without a stored value so
# the densify-to-grid step has to fill it with 0.0. Anchored to recent wall-clock
# hours so the latest anomaly (on B2) stays inside the signal freshness horizon and
# surfaces as an open "latest_scan" signal; the 1h spacing is preserved.
_SERIES_BASE = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=4)
B0 = _SERIES_BASE
B1 = _SERIES_BASE + timedelta(hours=1)
B2 = _SERIES_BASE + timedelta(hours=2)


@pytest.fixture
async def project(client: AsyncClient) -> dict:
    resp = await client.post(
        "/api/v1/projects",
        json={"name": "Series Test", "slug": "series-test", "description": ""},
    )
    assert resp.status_code == 201
    return resp.json()


@pytest.fixture
async def data_source(client: AsyncClient, project: dict) -> dict:
    resp = await client.post(
        "/api/v1/data-sources",
        json={
            "name": "Series CH",
            "db_type": "clickhouse",
            "host": "localhost",
            "port": 8123,
            "database_name": "test_db",
        },
    )
    assert resp.status_code == 201
    created = resp.json()
    # A data source belongs to a project through a ScanConfig; the sql-metric save
    # path refuses an unbound id, because that id selects the warehouse credential
    # the metric's free-text SELECT will run under on the catalog beat.
    async with TestSessionLocal() as session:
        session.add(
            ScanConfig(
                project_id=uuid.UUID(project["id"]),
                data_source_id=uuid.UUID(created["id"]),
                name="series-ds-binding",
                base_query="SELECT 1",
            )
        )
        await session.commit()
    return created


def _metrics_url(slug: str) -> str:
    return f"/api/v1/projects/{slug}/metrics"


async def _create_sql_metric(
    client: AsyncClient,
    slug: str,
    data_source_id: str,
    name: str,
    **extra: object,
) -> dict:
    payload: dict = {
        "kind": "sql",
        "name": name,
        "display_name": name.upper(),
        "data_source_id": data_source_id,
        "interval": "1h",
        "config": {"metric_sql": "SELECT 1 AS value, now() AS t", "time_column": "t"},
        # ACTIVE, because these tests seed values and anomalies and then assert a
        # SIGNAL. ``MetricDefinitionCreate.status`` defaults to ``draft``, and a
        # draft metric is neither collected (``check_metric_definitions_due``
        # dispatches only ``active``) nor scored, so a draft metric holding a
        # fresh anomaly is a state the pipeline cannot produce — and one that is
        # deliberately signal-less on every surface.
        "status": "active",
        **extra,
    }
    resp = await client.post(_metrics_url(slug), json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _seed_scan_config(
    project_id: str,
    *,
    interval: str = "1h",
    data_source_id: str | None = None,
    app_version_column: str | None = None,
) -> uuid.UUID:
    """A bare scan config to satisfy MetricAnomaly.scan_config_id (non-nullable)."""
    scan_config_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        data_source = None
        resolved_data_source_id = uuid.UUID(data_source_id) if data_source_id is not None else None
        if resolved_data_source_id is None:
            data_source = DataSource(
                id=uuid.uuid4(),
                name=f"Series DS {uuid.uuid4().hex[:8]}",
                db_type="clickhouse",
                host="localhost",
                port=8123,
                database_name="default",
                username="default",
                password_encrypted="",
            )
            resolved_data_source_id = data_source.id
        scan_config = ScanConfig(
            id=scan_config_id,
            data_source_id=resolved_data_source_id,
            project_id=uuid.UUID(project_id),
            name=f"Series Config {uuid.uuid4().hex[:8]}",
            base_query="SELECT time, v FROM t",
            interval=interval,
            app_version_column=app_version_column,
        )
        session.add(scan_config)
        if data_source is not None:
            session.add(data_source)
        await session.commit()
    return scan_config_id


async def _seed_event_composition_metric(
    project_id: str,
    name: str,
    *,
    app_version_column: str | None = None,
) -> str:
    """Seed an ``event_composition`` metric (interval NULL) straight to the DB.

    Composition metrics are normally created via the API with real event refs;
    here the interval-resolution seam only needs a row whose ``interval`` is NULL
    so the grid is derived from the values' ``scan_config_id``.
    """
    metric_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(
            MetricDefinition(
                id=metric_id,
                project_id=uuid.UUID(project_id),
                name=name,
                display_name=name.upper(),
                kind=MetricKind.event_composition,
                composition=MetricComposition.single,
                config={},
                interval=None,
                app_version_column=app_version_column,
                # Same reason as _create_sql_metric: the column default is
                # ``draft``, which is not a monitored metric.
                status=MetricStatus.active.value,
            )
        )
        await session.commit()
    return str(metric_id)


async def _seed_metric_values(
    metric_id: str,
    rows: list[tuple[datetime, float]],
    *,
    scan_config_id: uuid.UUID | None = None,
) -> None:
    async with TestSessionLocal() as session:
        for bucket, value in rows:
            session.add(
                MetricValue(
                    id=uuid.uuid4(),
                    metric_definition_id=uuid.UUID(metric_id),
                    scan_config_id=scan_config_id,
                    bucket=bucket,
                    value=value,
                )
            )
        await session.commit()


async def _seed_breakdowns(
    metric_id: str,
    rows: list[tuple[str, str, datetime, float]],
    *,
    scan_config_id: uuid.UUID | None = None,
) -> None:
    async with TestSessionLocal() as session:
        for column, value, bucket, amount in rows:
            session.add(
                MetricValueBreakdown(
                    id=uuid.uuid4(),
                    metric_definition_id=uuid.UUID(metric_id),
                    scan_config_id=scan_config_id,
                    bucket=bucket,
                    breakdown_column=column,
                    breakdown_value=value,
                    is_other=False,
                    value=amount,
                )
            )
        await session.commit()
