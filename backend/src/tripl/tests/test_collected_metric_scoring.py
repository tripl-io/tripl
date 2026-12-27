"""A fact or SQL metric is scored right after its own collection, scan or no scan."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.core.bucketing import floor_to_bucket, to_utc
from tripl.core.intervals import get_interval
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
)
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.scan_config import ScanConfig
from tripl.tests._collected_metrics import (
    _COUNT,
    _NOW,
    _SETTLING,
    _seed,
    _settled_end,
    _Shape,
    _store,
)
from tripl.worker.tasks.metrics.detect import (
    ANOMALY_TRAILING_REEVAL_BUCKETS,
    _recalculate_metric_anomalies,
    recalculate_collected_metric_anomalies,
)

_SHAPES: dict[str, _Shape] = {
    "count": _COUNT,
    "average": (MetricKind.fact, MetricAggregation.avg, MetricComposition.single, 20.0),
    "ratio": (MetricKind.fact, MetricAggregation.count, MetricComposition.ratio, 0.2),
    "sql": (MetricKind.sql, None, None, 20.0),
}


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
    sync_session: Session, shape: _Shape, interval: str
) -> None:
    spike_at = _settled_end(interval) - get_interval(interval).delta
    metric = _seed(sync_session, shape, interval=interval, spike_at=spike_at)

    assert recalculate_collected_metric_anomalies(sync_session, metric.id, now=_NOW) == 1
    assert recalculate_collected_metric_anomalies(sync_session, metric.id, now=_NOW) == 1

    assert _stored(sync_session, metric) == [(spike_at, "spike")]


def test_an_unsettled_bucket_is_neither_scored_nor_cleared(sync_session: Session) -> None:
    unsettled = _settled_end("1h")
    metric = _seed(sync_session, spike_at=unsettled)
    assert recalculate_collected_metric_anomalies(sync_session, metric.id, now=_NOW) == 0
    assert _stored(sync_session, metric) == []

    _store(sync_session, metric, unsettled)
    recalculate_collected_metric_anomalies(sync_session, metric.id, now=_NOW)
    assert _stored(sync_session, metric) == [(unsettled, "drop")]


def test_buckets_past_the_collected_window_do_not_read_as_zero(sync_session: Session) -> None:
    """A count metric collected only up to yesterday has no data after it, not a drop."""
    metric = _seed(sync_session, window_to=_settled_end("1h") - timedelta(hours=10))

    assert recalculate_collected_metric_anomalies(sync_session, metric.id, now=_NOW) == 0
    assert _stored(sync_session, metric) == []


@pytest.mark.parametrize("switch", ["project", "metrics_box", "metric"])
def test_each_switch_clears_what_the_scan_pass_would_clear(
    sync_session: Session, switch: str
) -> None:
    end = _settled_end("1h")
    inside = end - timedelta(hours=2)
    older = end - timedelta(hours=ANOMALY_TRAILING_REEVAL_BUCKETS + 1)
    metric = _seed(
        sync_session,
        spike_at=end - timedelta(hours=1),
        enabled=switch != "project",
        detect_metrics=switch != "metrics_box",
        monitored=switch != "metric",
    )
    _store(sync_session, metric, older, inside)

    assert recalculate_collected_metric_anomalies(sync_session, metric.id, now=_NOW) == 0

    kept = {"project": [], "metrics_box": [older], "metric": [older, inside]}[switch]
    assert _stored(sync_session, metric) == [(bucket, "drop") for bucket in kept]


def test_an_event_composition_metric_is_left_to_its_scan(sync_session: Session) -> None:
    composition: _Shape = (MetricKind.event_composition, None, MetricComposition.single, 20.0)
    end = _settled_end("1h")
    metric = _seed(sync_session, composition, spike_at=end - timedelta(hours=1))
    _store(sync_session, metric, end - timedelta(hours=3))

    assert recalculate_collected_metric_anomalies(sync_session, metric.id, now=_NOW) == 0
    assert _stored(sync_session, metric) == [(end - timedelta(hours=3), "drop")]


def _run_hourly_scan(session: Session, metric: MetricDefinition) -> None:
    """Score the project's metrics the way an hourly scan run at ``_NOW`` does."""
    source = DataSource(
        name="Warehouse",
        db_type="clickhouse",
        host="localhost",
        port=8123,
        database_name="default",
        username="default",
        password_encrypted="",
    )
    session.add(source)
    session.flush()
    config = ScanConfig(
        project_id=metric.project_id,
        data_source_id=source.id,
        name="Hourly",
        base_query="SELECT * FROM events",
        time_column="time",
        interval="1h",
    )
    session.add(config)
    session.commit()
    end = floor_to_bucket(_NOW, "1h")
    _recalculate_metric_anomalies(
        session,
        config,
        evaluation_start=end - timedelta(hours=30),
        evaluation_end=end,
        settling_delay=_SETTLING,
    )


@pytest.mark.parametrize("shape", _SHAPES.values(), ids=_SHAPES.keys())
def test_a_scan_run_keeps_the_signal_the_settled_collection_stored(
    sync_session: Session, shape: _Shape
) -> None:
    """A scan run scores a daily metric's newest settled bucket like its own collection does."""
    spike_at = _settled_end("1d") - timedelta(days=1)
    metric = _seed(sync_session, shape, interval="1d", spike_at=spike_at)
    recalculate_collected_metric_anomalies(sync_session, metric.id, now=_NOW)
    assert _stored(sync_session, metric) == [(spike_at, "spike")]

    _run_hourly_scan(sync_session, metric)

    assert _stored(sync_session, metric) == [(spike_at, "spike")]


@pytest.mark.parametrize(("minutes_after_settling", "scored"), [(-5, 0), (5, 1)])
def test_a_scan_run_leaves_a_bucket_that_settled_after_the_last_collection(
    sync_session: Session, minutes_after_settling: int, scored: int
) -> None:
    """The stored value predates the late rows, so only the next collection may score it."""
    end = _settled_end("1d")
    metric = _seed(sync_session, _COUNT, interval="1d", spike_at=end - timedelta(days=1))
    metric.last_collected_at = end + _SETTLING + timedelta(minutes=minutes_after_settling)

    _run_hourly_scan(sync_session, metric)

    assert len(_stored(sync_session, metric)) == scored
