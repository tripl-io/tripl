"""A fact or SQL metric is scored right after its own collection, scan or no scan."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.core.bucketing import floor_to_bucket, to_utc
from tripl.core.intervals import get_interval
from tripl.models import Base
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
from tripl.worker.tasks.metrics.detect import (
    ANOMALY_TRAILING_REEVAL_BUCKETS,
    recalculate_collected_metric_anomalies,
)

_NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
_SETTLING = timedelta(minutes=120)
_HISTORY = 60

_Shape = tuple[MetricKind, MetricAggregation | None, MetricComposition | None, float]
_COUNT: _Shape = (MetricKind.fact, MetricAggregation.count, MetricComposition.single, 20.0)
_SHAPES: dict[str, _Shape] = {
    "count": _COUNT,
    "average": (MetricKind.fact, MetricAggregation.avg, MetricComposition.single, 20.0),
    "ratio": (MetricKind.fact, MetricAggregation.count, MetricComposition.ratio, 0.2),
    "sql": (MetricKind.sql, None, None, 20.0),
}


@pytest.fixture
def session(tmp_path: Path) -> Iterator[Session]:
    engine = create_engine(f"sqlite:///{tmp_path / 'collected_metric.db'}")
    Base.metadata.create_all(engine)
    with sessionmaker(engine, expire_on_commit=False)() as opened:
        yield opened
    engine.dispose()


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


def _stored(session: Session, metric: MetricDefinition) -> list[tuple[datetime, str]]:
    session.expire_all()
    rows = session.scalars(
        select(MetricAnomaly)
        .where(MetricAnomaly.scope_type == "metric", MetricAnomaly.scope_ref == str(metric.id))
        .order_by(MetricAnomaly.bucket)
    )
    return [(to_utc(row.bucket), str(row.direction)) for row in rows]


@pytest.mark.parametrize("interval", ["15m", "1h", "6h", "1d"])
@pytest.mark.parametrize("shape", _SHAPES.values(), ids=_SHAPES.keys())
def test_a_metric_in_a_project_without_a_scan_is_scored_on_its_own_grid(
    session: Session, shape: _Shape, interval: str
) -> None:
    spike_at = _settled_end(interval) - get_interval(interval).delta
    metric = _seed(session, shape, interval=interval, spike_at=spike_at)

    assert recalculate_collected_metric_anomalies(session, metric.id, now=_NOW) == 1
    assert recalculate_collected_metric_anomalies(session, metric.id, now=_NOW) == 1

    assert _stored(session, metric) == [(spike_at, "spike")]


def test_an_unsettled_bucket_is_neither_scored_nor_cleared(session: Session) -> None:
    unsettled = _settled_end("1h")
    metric = _seed(session, spike_at=unsettled)
    assert recalculate_collected_metric_anomalies(session, metric.id, now=_NOW) == 0
    assert _stored(session, metric) == []

    _store(session, metric, unsettled)
    recalculate_collected_metric_anomalies(session, metric.id, now=_NOW)
    assert _stored(session, metric) == [(unsettled, "drop")]


def test_buckets_past_the_collected_window_do_not_read_as_zero(session: Session) -> None:
    """A count metric collected only up to yesterday has no data after it, not a drop."""
    metric = _seed(session, window_to=_settled_end("1h") - timedelta(hours=10))

    assert recalculate_collected_metric_anomalies(session, metric.id, now=_NOW) == 0
    assert _stored(session, metric) == []


@pytest.mark.parametrize("switch", ["project", "metrics_box", "metric"])
def test_each_switch_clears_what_the_scan_pass_would_clear(session: Session, switch: str) -> None:
    end = _settled_end("1h")
    inside = end - timedelta(hours=2)
    older = end - timedelta(hours=ANOMALY_TRAILING_REEVAL_BUCKETS + 1)
    metric = _seed(
        session,
        spike_at=end - timedelta(hours=1),
        enabled=switch != "project",
        detect_metrics=switch != "metrics_box",
        monitored=switch != "metric",
    )
    _store(session, metric, older, inside)

    assert recalculate_collected_metric_anomalies(session, metric.id, now=_NOW) == 0

    kept = {"project": [], "metrics_box": [older], "metric": [older, inside]}[switch]
    assert _stored(session, metric) == [(bucket, "drop") for bucket in kept]


def test_an_event_composition_metric_is_left_to_its_scan(session: Session) -> None:
    composition: _Shape = (MetricKind.event_composition, None, MetricComposition.single, 20.0)
    end = _settled_end("1h")
    metric = _seed(session, composition, spike_at=end - timedelta(hours=1))
    _store(session, metric, end - timedelta(hours=3))

    assert recalculate_collected_metric_anomalies(session, metric.id, now=_NOW) == 0
    assert _stored(session, metric) == [(end - timedelta(hours=3), "drop")]
