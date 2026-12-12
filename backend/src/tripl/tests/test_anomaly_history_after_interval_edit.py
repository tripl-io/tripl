"""After a scan's interval is edited, the old grid's buckets are not history.

Editing the interval purges no stored ``EventMetric`` row, and the rows carry no
interval. The detector loaded them anyway: after 1h -> 1d its baseline was built
from one-hour counts and flat traffic scored a full-day spike on most runs for
about four weeks.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.models import Base
from tripl.models.domain_enums import MetricComposition, MetricKind, MetricStatus
from tripl.models.event_metric import EventMetric
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_metrics_tasks import _create_scan_config
from tripl.worker.tasks.metrics.detect import _recalculate_metric_anomalies

_HOUR = timedelta(hours=1)
_DAY = timedelta(days=1)


@pytest.fixture
def factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'interval_edit.db'}")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


def _total_row(config: ScanConfig, bucket: datetime, count: int) -> EventMetric:
    assert config.event_type_id is not None
    return EventMetric(
        id=uuid.uuid4(),
        scan_config_id=config.id,
        event_id=None,
        event_type_id=config.event_type_id,
        bucket=bucket,
        count=count,
    )


def test_hourly_rows_left_by_a_1h_to_1d_edit_do_not_make_flat_traffic_spike(
    factory: sessionmaker[Session],
) -> None:
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    edit_day = today - 9 * _DAY
    # The first daily window resumed two buckets back and rewrote them daily.
    first_daily = edit_day - _DAY
    with factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        config.interval = "1d"
        config.interval_changed_at = edit_day + 14 * _HOUR
        session.add(
            ProjectAnomalySettings(
                project_id=config.project_id,
                anomaly_detection_enabled=True,
                detect_project_total=False,
                detect_event_types=True,
                detect_events=False,
                baseline_window_buckets=14,
                min_history_buckets=7,
                sigma_threshold=4.0,
                min_expected_count=50,
                anomaly_ingestion_settling_minutes=0,
            )
        )
        # 3000 events a day throughout: 125 an hour on the old grid.
        bucket = first_daily - 40 * _DAY
        while bucket < first_daily:
            session.add(_total_row(config, bucket, 125))
            bucket += _HOUR
        while bucket < today:
            session.add(_total_row(config, bucket, 3000))
            bucket += _DAY
        session.commit()

        found: list[tuple[datetime, str]] = []
        for run in range(4, 10):
            evaluation_end = edit_day + run * _DAY
            covered = {
                row
                for row in session.execute(
                    select(EventMetric.bucket).where(EventMetric.bucket < evaluation_end)
                ).scalars()
            }
            _recalculate_metric_anomalies(
                session,
                config,
                evaluation_start=evaluation_end - 3 * _DAY,
                evaluation_end=evaluation_end,
                covered_buckets=covered,
                catalog_metrics=False,
            )
            session.commit()
            found.extend(
                (row.bucket, row.direction)
                for row in session.execute(select(MetricAnomaly)).scalars()
            )

        assert found == []


def test_a_composition_metric_on_the_edited_scan_also_starts_its_history_over(
    factory: sessionmaker[Session],
) -> None:
    """The catalog-metric pass cuts history at the edit too.

    An ``event_composition`` metric inherits its source scan's CURRENT interval
    and stores its values under that scan's id, so the hourly values the scan
    wrote before a 1h -> 1d edit stayed in the summed series and flat traffic
    scored a full-day spike, the same pattern as the scan's own volume.
    """
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    edit_day = today - 9 * _DAY
    first_daily = edit_day - _DAY
    with factory() as session:
        config = _create_scan_config(session, with_event_type=True)
        config.interval = "1d"
        config.interval_changed_at = edit_day + 14 * _HOUR
        session.add(
            ProjectAnomalySettings(
                project_id=config.project_id,
                anomaly_detection_enabled=True,
                detect_project_total=False,
                detect_event_types=False,
                detect_events=False,
                detect_metrics=True,
                baseline_window_buckets=14,
                min_history_buckets=7,
                sigma_threshold=4.0,
                min_expected_count=50,
                anomaly_ingestion_settling_minutes=0,
            )
        )
        metric = MetricDefinition(
            id=uuid.uuid4(),
            project_id=config.project_id,
            name="checkouts",
            display_name="Checkouts",
            kind=MetricKind.event_composition.value,
            composition=MetricComposition.single.value,
            config={},
            data_source_id=config.data_source_id,
            interval=None,
            status=MetricStatus.active.value,
            anomaly_detection_enabled=True,
        )
        session.add(metric)

        def _store(bucket: datetime, count: int) -> None:
            # The scan's own row is the metric's coverage; the value is its series.
            session.add(_total_row(config, bucket, count))
            session.add(
                MetricValue(
                    id=uuid.uuid4(),
                    metric_definition_id=metric.id,
                    scan_config_id=config.id,
                    bucket=bucket,
                    value=float(count),
                )
            )

        # 3000 a day throughout: 125 an hour on the old grid.
        bucket = first_daily - 40 * _DAY
        while bucket < first_daily:
            _store(bucket, 125)
            bucket += _HOUR
        while bucket < today:
            _store(bucket, 3000)
            bucket += _DAY
        session.commit()

        found: list[tuple[datetime, str]] = []
        for run in range(4, 10):
            evaluation_end = edit_day + run * _DAY
            covered = {
                row
                for row in session.execute(
                    select(EventMetric.bucket).where(EventMetric.bucket < evaluation_end)
                ).scalars()
            }
            _recalculate_metric_anomalies(
                session,
                config,
                evaluation_start=evaluation_end - 3 * _DAY,
                evaluation_end=evaluation_end,
                covered_buckets=covered,
            )
            session.commit()
            found.extend(
                (row.bucket, row.direction)
                for row in session.execute(
                    select(MetricAnomaly).where(MetricAnomaly.scope_type == "metric")
                ).scalars()
            )

        assert found == []


async def test_editing_the_interval_records_when(client: AsyncClient) -> None:
    project = await client.post(
        "/api/v1/projects",
        json={"name": "Interval Edit", "slug": "interval-edit", "description": ""},
    )
    assert project.status_code == 201, project.text
    data_source = await client.post(
        "/api/v1/data-sources",
        json={
            "name": "Interval CH",
            "db_type": "clickhouse",
            "host": "localhost",
            "port": 8123,
            "database_name": "test_db",
        },
    )
    assert data_source.status_code == 201, data_source.text
    created = await client.post(
        "/api/v1/projects/interval-edit/scans",
        json={
            "data_source_id": data_source.json()["id"],
            "name": "Hourly",
            "base_query": "SELECT * FROM events",
            "interval": "1h",
        },
    )
    assert created.status_code == 201, created.text
    scan_id = uuid.UUID(created.json()["id"])
    url = f"/api/v1/projects/interval-edit/scans/{scan_id}"

    async def _changed_at() -> datetime | None:
        async with TestSessionLocal() as session:
            config = await session.get(ScanConfig, scan_id)
            assert config is not None
            return config.interval_changed_at

    assert await _changed_at() is None
    # Another field, and the same interval resent: not a grid change.
    response = await client.patch(url, json={"name": "Renamed", "interval": "1h"})
    assert response.status_code == 200, response.text
    assert await _changed_at() is None

    response = await client.patch(url, json={"interval": "1d"})
    assert response.status_code == 200, response.text
    stamped = await _changed_at()
    assert stamped is not None
