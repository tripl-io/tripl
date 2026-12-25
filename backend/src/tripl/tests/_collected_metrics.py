"""A collected metric with stored values and their settled end."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from tripl.core.bucketing import floor_to_bucket
from tripl.core.intervals import get_interval
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
)
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings

_NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
_SETTLING = timedelta(minutes=120)
_HISTORY = 60

_Shape = tuple[MetricKind, MetricAggregation | None, MetricComposition | None, float]
_COUNT: _Shape = (MetricKind.fact, MetricAggregation.count, MetricComposition.single, 20.0)


def _settled_end(interval: str) -> datetime:
    return floor_to_bucket(_NOW - _SETTLING, interval)


def _seed(
    session: Session,
    shape: _Shape = _COUNT,
    *,
    interval: str = "1h",
    spike_at: datetime | None = None,
    window_to: datetime | None = None,
    enabled: bool = True,
    detect_metrics: bool = True,
    monitored: bool = True,
) -> MetricDefinition:
    """A metric in a project with NO scan config: flat history and one spike."""
    kind, aggregation, composition, level = shape
    project = Project(
        id=uuid.uuid4(), name="No scan", slug=f"no-scan-{uuid.uuid4().hex[:8]}", description=""
    )
    delta = get_interval(interval).delta
    collected_to = window_to or floor_to_bucket(_NOW, interval)
    metric = MetricDefinition(
        id=uuid.uuid4(),
        project_id=project.id,
        name="signups",
        display_name="Signups",
        kind=kind.value,
        aggregation=aggregation.value if aggregation else None,
        composition=composition.value if composition else None,
        config={},
        interval=interval,
        status=MetricStatus.active.value,
        anomaly_detection_enabled=monitored,
        last_collection_window_to=collected_to,
    )
    session.add(project)
    session.flush()
    session.add(metric)
    session.flush()
    session.add_all(
        [
            ProjectAnomalySettings(
                project_id=project.id,
                anomaly_detection_enabled=enabled,
                detect_metrics=detect_metrics,
                sigma_threshold=3.0,
                min_expected_count=10,
                anomaly_ingestion_settling_minutes=int(_SETTLING.total_seconds() // 60),
            ),
        ]
    )
    for age in range(1, _HISTORY + 1):
        bucket = collected_to - delta * age
        session.add(
            MetricValue(
                id=uuid.uuid4(),
                metric_definition_id=metric.id,
                scan_config_id=None,
                bucket=bucket,
                value=level * 10 if bucket == spike_at else level,
            )
        )
    session.commit()
    return metric


def _store(session: Session, metric: MetricDefinition, *buckets: datetime) -> None:
    session.add_all(
        MetricAnomaly(
            id=uuid.uuid4(),
            scan_config_id=None,
            scope_type="metric",
            scope_ref=str(metric.id),
            bucket=bucket,
            actual_count=1.0,
            expected_count=20.0,
            stddev=1.0,
            z_score=-19.0,
            direction="drop",
        )
        for bucket in buckets
    )
    session.commit()
