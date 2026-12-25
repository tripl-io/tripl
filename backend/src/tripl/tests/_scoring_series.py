"""A series that both detector paths score."""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from tripl.core.analyzers.anomaly_detector import (
    SCOPE_EVENT,
)
from tripl.models.anomaly_scope_override import AnomalyScopeOverride
from tripl.models.data_source import DataSource
from tripl.models.domain_enums import (
    MetricAggregation,
    MetricComposition,
    MetricKind,
    MetricStatus,
)
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_baseline import MetricBaseline
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig

_HOUR = timedelta(hours=1)
# Three weeks of history (the phase baseline's 3 x 168 buckets) plus the
# 30-bucket evaluation window a scheduled scan re-scores.
_HISTORY_BUCKETS = 21 * 24
_WINDOW_BUCKETS = 30
_TOTAL_BUCKETS = _HISTORY_BUCKETS + _WINDOW_BUCKETS


def _week_aligned_base() -> datetime:
    """Monday 00:00 UTC, five weeks back: recent, but always on the same phase."""
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    monday = (now - timedelta(days=now.weekday())).replace(hour=0)
    return monday - timedelta(weeks=5)


_BASE = _week_aligned_base()
_EVAL_START = _BASE + _HOUR * _HISTORY_BUCKETS
_EVAL_END = _BASE + _HOUR * _TOTAL_BUCKETS

# Window offsets (in buckets from ``_EVAL_START``) of the injected movements.
_SPIKE_AT = 10
_DROP_AT = 20
_RATIO_SPIKE_AT = 12
_METRIC_DROP_AT = 18


def _bucket(index: int) -> datetime:
    return _BASE + _HOUR * index


def _jitter(seed: int) -> Iterator[float]:
    """A fixed sequence in [-1, 1): a tiny LCG, the same on every platform."""
    state = seed
    while True:
        state = (1103515245 * state + 12345) % (2**31)
        yield state / 2**30 - 1.0


def _daily_shape(index: int) -> float:
    return math.sin(2 * math.pi * (index % 24) / 24)


def _busy_counts(seed: int, *, spike: bool = True, drop: bool = True) -> list[int]:
    noise = _jitter(seed)
    counts: list[int] = []
    for index in range(_TOTAL_BUCKETS):
        value = 100 + 40 * _daily_shape(index) + 3 * next(noise)
        offset = index - _HISTORY_BUCKETS
        if spike and offset == _SPIKE_AT:
            value *= 3
        if drop and offset == _DROP_AT:
            value *= 0.2
        counts.append(round(value))
    return counts


def _silent_counts(seed: int) -> list[int]:
    noise = _jitter(seed)
    return [1 + round(next(noise)) for _ in range(_TOTAL_BUCKETS)]


def _short_counts(seed: int) -> list[int]:
    """Only the newest 40 buckets carry data; a spike sits in the window."""
    counts = _busy_counts(seed, drop=False)
    return [0 if index < _TOTAL_BUCKETS - 40 else count for index, count in enumerate(counts)]


def _ratio_values(seed: int) -> list[float]:
    noise = _jitter(seed)
    values: list[float] = []
    for index in range(_TOTAL_BUCKETS):
        value = 0.4 + 0.05 * _daily_shape(index) + 0.005 * next(noise)
        if index - _HISTORY_BUCKETS == _RATIO_SPIKE_AT:
            value = 0.9
        values.append(value)
    return values


def _metric_counts(seed: int) -> list[float]:
    counts = _busy_counts(seed, spike=False, drop=False)
    return [
        float(count) * (0.1 if index - _HISTORY_BUCKETS == _METRIC_DROP_AT else 1.0)
        for index, count in enumerate(counts)
    ]


@dataclass
class _Fixture:
    config: ScanConfig
    labels: dict[str, str]


def _seed(session: Session) -> _Fixture:
    project = Project(
        id=uuid.uuid4(),
        name="Detect Parity",
        slug=f"detect-parity-{uuid.uuid4().hex[:8]}",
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
    config = ScanConfig(
        id=uuid.uuid4(),
        data_source_id=data_source.id,
        project_id=project.id,
        name="Scan",
        base_query="SELECT time, event_name FROM events",
        time_column="time",
        cardinality_threshold=100,
        interval="1h",
    )
    settings = ProjectAnomalySettings(
        project_id=project.id,
        anomaly_detection_enabled=True,
        detect_metrics=True,
        sigma_threshold=3.0,
        min_expected_count=10,
        baseline_window_buckets=14,
        min_history_buckets=72,
    )
    session.add_all([project, data_source, config, settings])
    session.flush()

    page = EventType(
        id=uuid.uuid4(), project_id=project.id, name="page", display_name="Page", description=""
    )
    other = EventType(
        id=uuid.uuid4(), project_id=project.id, name="other", display_name="Other", description=""
    )
    session.add_all([page, other])
    session.flush()

    def event(name: str, event_type: EventType) -> Event:
        return Event(
            id=uuid.uuid4(),
            project_id=project.id,
            event_type_id=event_type.id,
            name=name,
            description="",
            status="implemented",
        )

    busy = event("event_name=busy", page)
    tuned = event("event_name=tuned", page)
    silent = event("event_name=silent", page)
    young = event("event_name=young", other)
    session.add_all([busy, tuned, silent, young])
    session.flush()

    series = {
        busy.id: _busy_counts(11),
        tuned.id: _busy_counts(23),
        silent.id: _silent_counts(37),
        young.id: _short_counts(41),
    }
    rollups = {
        page.id: [
            a + b + c
            for a, b, c in zip(series[busy.id], series[tuned.id], series[silent.id], strict=True)
        ],
        other.id: series[young.id],
    }
    rows: list[EventMetric] = []
    for event_id, counts in series.items():
        rows.extend(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_id=event_id,
                event_type_id=None,
                bucket=_bucket(index),
                count=count,
            )
            for index, count in enumerate(counts)
            if count
        )
    for event_type_id, counts in rollups.items():
        rows.extend(
            EventMetric(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                event_id=None,
                event_type_id=event_type_id,
                bucket=_bucket(index),
                count=count,
            )
            for index, count in enumerate(counts)
            if count
        )
    session.add_all(rows)

    def metric(name: str, *, composition: MetricComposition) -> MetricDefinition:
        return MetricDefinition(
            id=uuid.uuid4(),
            project_id=project.id,
            name=name,
            display_name=name.upper(),
            kind=MetricKind.fact.value,
            aggregation=MetricAggregation.count.value,
            composition=composition.value,
            config={},
            data_source_id=data_source.id,
            interval="1h",
            status=MetricStatus.active.value,
            anomaly_detection_enabled=True,
        )

    ratio = metric("conversion", composition=MetricComposition.ratio)
    signups = metric("signups", composition=MetricComposition.single)
    session.add_all([ratio, signups])
    session.flush()
    for metric_row, values in ((ratio, _ratio_values(53)), (signups, _metric_counts(67))):
        session.add_all(
            MetricValue(
                id=uuid.uuid4(),
                metric_definition_id=metric_row.id,
                scan_config_id=None,
                bucket=_bucket(index),
                value=value,
            )
            for index, value in enumerate(values)
        )

    # The ratchet tuned this event: a sigma no spike in the fixture can clear.
    session.add(
        AnomalyScopeOverride(
            id=uuid.uuid4(),
            project_id=project.id,
            scan_config_id=config.id,
            scope_type=SCOPE_EVENT,
            scope_ref=str(tuned.id),
            sigma_threshold=50.0,
            min_expected_count=10,
        )
    )

    # Stale rows inside the window: the rewrite must clear both, including the
    # silent scope's, which is skipped before its history is even loaded.
    stale_bucket = _bucket(_HISTORY_BUCKETS + 5)
    for event_row in (silent, busy):
        session.add(
            MetricAnomaly(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                scope_type=SCOPE_EVENT,
                scope_ref=str(event_row.id),
                event_id=event_row.id,
                event_type_id=None,
                bucket=stale_bucket,
                direction="spike",
                actual_count=999.0,
                expected_count=1.0,
                stddev=1.0,
                z_score=99.0,
            )
        )
        session.add(
            MetricBaseline(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                scope_type=SCOPE_EVENT,
                scope_ref=str(event_row.id),
                bucket=stale_bucket,
                expected_count=1.0,
                effective_stddev=1.0,
                unflagged_reason=None,
            )
        )
    session.commit()

    labels = {
        str(config.id): "total",
        str(page.id): "type:page",
        str(other.id): "type:other",
        str(busy.id): "event:busy",
        str(tuned.id): "event:tuned",
        str(silent.id): "event:silent",
        str(young.id): "event:young",
        str(ratio.id): "metric:ratio",
        str(signups.id): "metric:signups",
    }
    return _Fixture(config=config, labels=labels)
