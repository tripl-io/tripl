"""Metrics scored by more than one scan."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from tripl.models.data_source import DataSource
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
)
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig

# Hourly UTC buckets, anchored inside the freshness horizon.
_HOUR = timedelta(hours=1)
_BASE = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=12)


def _seed_project(
    session: Session,
    *,
    interval: str = "1h",
    with_settings: bool = True,
) -> ScanConfig:
    project = Project(
        id=uuid.uuid4(),
        name="Batch3 A1",
        slug=f"batch3-a1-{uuid.uuid4().hex[:8]}",
        description="",
    )
    data_source = DataSource(
        id=uuid.uuid4(),
        name=f"DS {uuid.uuid4().hex[:8]}",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    config = _make_config(project.id, data_source.id, interval=interval)
    session.add_all([project, data_source, config])
    if with_settings:
        session.add(
            ProjectAnomalySettings(
                project_id=project.id,
                anomaly_detection_enabled=True,
                detect_metrics=True,
                # Pinned so the small crafted series (baseline ~10) stay
                # eligible; these tests exercise which coverage set reaches a
                # metric, not the product defaults.
                sigma_threshold=3.0,
                min_expected_count=10,
            )
        )
    session.commit()
    return config


def _make_config(
    project_id: uuid.UUID,
    data_source_id: uuid.UUID,
    *,
    interval: str = "1h",
) -> ScanConfig:
    return ScanConfig(
        id=uuid.uuid4(),
        data_source_id=data_source_id,
        project_id=project_id,
        name=f"Scan {uuid.uuid4().hex[:6]}",
        base_query="SELECT time, event_name FROM events",
        time_column="time",
        cardinality_threshold=100,
        interval=interval,
    )


def _add_sibling_config(
    session: Session, config: ScanConfig, *, interval: str = "1h"
) -> ScanConfig:
    """A second scan config in the SAME project, on the same data source."""
    sibling = _make_config(config.project_id, config.data_source_id, interval=interval)
    session.add(sibling)
    session.commit()
    return sibling


def _add_metric(
    session: Session,
    config: ScanConfig,
    *,
    kind: MetricKind,
    name: str,
    aggregation: MetricAggregation | None = None,
    composition: MetricComposition | None = None,
    interval: str | None = "1h",
) -> MetricDefinition:
    metric = MetricDefinition(
        id=uuid.uuid4(),
        project_id=config.project_id,
        name=name,
        display_name=name.upper(),
        kind=kind.value,
        aggregation=aggregation.value if aggregation else None,
        composition=composition.value if composition else None,
        config={},
        data_source_id=config.data_source_id,
        interval=interval,
        status=MetricStatus.active.value,
        anomaly_detection_enabled=True,
    )
    session.add(metric)
    session.commit()
    return metric


def _seed_values(
    session: Session,
    metric: MetricDefinition,
    values: dict[int, float],
    *,
    scan_config_id: uuid.UUID | None = None,
) -> None:
    for hour, value in values.items():
        session.add(
            MetricValue(
                id=uuid.uuid4(),
                metric_definition_id=metric.id,
                scan_config_id=scan_config_id,
                bucket=_BASE + _HOUR * hour,
                value=value,
            )
        )
    session.commit()
