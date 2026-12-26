"""The catalog list reduces a metric's values as its drilldown does.

SUM per bucket over the grid population, then the newest buckets; and one
anomaly row loaded per metric.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import event

from tripl.models.data_source import DataSource
from tripl.models.domain_enums import AnomalyDirection, MetricKind, MetricScopeType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.scan_config import ScanConfig
from tripl.services.metrics import metric_definition_service, metric_series_service
from tripl.services.signals.open_signals import latest_metric_anomalies
from tripl.tests.conftest import TestSessionLocal

_SLUG = "grid-latest"
_T0 = datetime(2026, 1, 5, tzinfo=UTC)


@pytest.fixture
async def project_id(client: AsyncClient) -> uuid.UUID:
    resp = await client.post(
        "/api/v1/projects", json={"name": "Grid Latest", "slug": _SLUG, "description": ""}
    )
    assert resp.status_code == 201, resp.text
    return uuid.UUID(resp.json()["id"])


def _metric(project_id: uuid.UUID, name: str, kind: MetricKind) -> MetricDefinition:
    return MetricDefinition(
        project_id=project_id,
        kind=kind,
        name=name,
        display_name=name,
        status="active",
        interval="1h" if kind == MetricKind.sql else None,
    )


@pytest.mark.parametrize(
    ("intervals", "expected"),
    [
        (("1h",), [1.0, 1.0, 1.0]),
        # Two sources on one grid are addends of one series.
        (("1h", "1h"), [11.0, 11.0, 11.0]),
        (("1h", "1h", "1h"), [111.0, 111.0, 111.0]),
        # Another interval is another grid and never enters the series.
        (("1h", "1d"), [1.0, 1.0, 1.0]),
        (("1h", "1h", "1d"), [11.0, 11.0, 11.0]),
    ],
)
async def test_list_values_match_the_series(
    project_id: uuid.UUID, intervals: tuple[str, ...], expected: Sequence[float]
) -> None:
    async with TestSessionLocal() as session:
        source = DataSource(name="grid-ds", db_type="clickhouse", host="h", database_name="d")
        session.add(source)
        composed = _metric(project_id, "composed", MetricKind.event_composition)
        sql = _metric(project_id, "own_rows", MetricKind.sql)
        session.add_all([composed, sql])
        await session.flush()
        for index, interval in enumerate(intervals):
            config = ScanConfig(
                project_id=project_id,
                data_source_id=source.id,
                name=f"scan-{index}",
                base_query="SELECT 1",
                interval=interval,
            )
            session.add(config)
            await session.flush()
            # The hourly rows reach furthest, so the hourly grid is the current one.
            buckets = 3 if interval == "1h" else 1
            session.add_all(
                MetricValue(
                    metric_definition_id=composed.id,
                    scan_config_id=config.id,
                    bucket=_T0 + timedelta(hours=hour),
                    value=float(10**index),
                )
                for hour in range(buckets)
            )
        session.add_all(
            MetricValue(metric_definition_id=sql.id, bucket=_T0 + timedelta(hours=hour), value=7.0)
            for hour in range(2)
        )
        await session.commit()

    async with TestSessionLocal() as session:
        items, _total = await metric_definition_service.list_metric_definitions_enriched(
            session, _SLUG
        )
        series = await metric_series_service.get_metric_series(session, _SLUG, composed.id)

    by_name = {item.name: item for item in items}
    assert by_name["composed"].spark == list(expected)
    assert by_name["composed"].latest_value == expected[-1]
    assert by_name["composed"].latest_bucket == _T0 + timedelta(hours=2)
    assert [point.value for point in series.data if point.value is not None] == list(expected)
    assert by_name["own_rows"].spark == [7.0, 7.0]


async def test_one_anomaly_row_is_loaded_per_metric(project_id: uuid.UUID) -> None:
    async with TestSessionLocal() as session:
        metrics = [_metric(project_id, f"m{index}", MetricKind.sql) for index in range(3)]
        session.add_all(metrics)
        await session.flush()
        metric_ids = [metric.id for metric in metrics]
        session.add_all(
            MetricAnomaly(
                scope_type=MetricScopeType.metric.value,
                scope_ref=str(metric_id),
                bucket=_T0 + timedelta(hours=hour),
                actual_count=10,
                expected_count=2.0,
                stddev=1.0,
                z_score=8.0,
                direction=AnomalyDirection.spike.value,
            )
            # The last metric has no history at all.
            for metric_id in metric_ids[:2]
            for hour in range(5)
        )
        await session.commit()

    loaded: list[MetricAnomaly] = []

    def _on_load(target: MetricAnomaly, _context: object) -> None:
        loaded.append(target)

    event.listen(MetricAnomaly, "load", _on_load)
    try:
        async with TestSessionLocal() as session:
            latest = await latest_metric_anomalies(session, metric_ids)
    finally:
        event.remove(MetricAnomaly, "load", _on_load)

    assert len(loaded) == 2
    assert set(latest) == set(metric_ids[:2])
    assert {row.bucket for row in latest.values()} == {_T0 + timedelta(hours=4)}
