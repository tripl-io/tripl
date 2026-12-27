from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import batched
from typing import Any

from sqlalchemy import ColumnElement, ColumnExpressionArgument, Select, delete, select
from sqlalchemy import and_ as sa_and
from sqlalchemy import func as sa_func
from sqlalchemy import not_ as sa_not
from sqlalchemy import or_ as sa_or
from sqlalchemy import tuple_ as sa_tuple
from sqlalchemy.orm import InstrumentedAttribute, Session

from tripl.alert_confirmation import IMMEDIATE, notification_timings
from tripl.core.analyzers.anomaly_detector import (
    SCOPE_EVENT,
    SCOPE_EVENT_TYPE,
    SCOPE_METRIC,
    SCOPE_PROJECT_TOTAL,
    AnomalyDetectionSettings,
    BaselinePoint,
    DetectedAnomaly,
    DetectionResult,
    SeriesPoint,
    SuppressedRange,
    detect_anomalies,
    is_provably_silent,
    required_history_buckets,
    settling_buckets_for,
)
from tripl.core.bucketing import floor_to_bucket, to_utc
from tripl.core.bulk_rows import delete_window, upsert
from tripl.core.intervals import get_interval
from tripl.core.metrics.value_kind import is_count_shaped
from tripl.event_monitoring import events_are_scored
from tripl.metric_grid import MetricGrid, grid_population_filter, metric_grid_stmt, metric_grids
from tripl.metric_monitoring import is_metric_monitored, monitored_metric_criteria
from tripl.models.anomaly_scope_override import AnomalyScopeOverride
from tripl.models.domain_enums import MetricBreakdownAnomalyKind, MetricKind
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.metric_anomaly import ANOMALY_RETENTION_DAYS, MetricAnomaly
from tripl.models.metric_baseline import MetricBaseline
from tripl.models.metric_breakdown_anomaly import MetricBreakdownAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.observability.metrics import anomalies_detected_total
from tripl.services.scans.source_freshness import (
    compute_freshness,
    is_holding,
    load_settling_delay,
)
from tripl.services.signals.anomaly_attribution_service import has_breakdown_columns
from tripl.services.signals.anomaly_lock import lock_project_anomalies
from tripl.services.signals.planned_event_service import retag_planned_anomalies
from tripl.worker.tasks.metrics.coverage import covered_buckets_from_scan_jobs

# Tiny positive floor on ``|expected|`` (``anomaly_detector._clears_volume_gate``)
# for fractional (ratio/average/sql) catalog metrics: drops the count-shaped
# volume gate so sub-unit and signed levels score normally while keeping
# flatlined-at-zero series gated.
_FRACTIONAL_MIN_EXPECTED_COUNT = 1e-6
# Minimum trailing buckets re-evaluated per run so re-collected buckets refresh
# their flags (wider explicit replay windows stay wider). Measured in buckets of
# the series being scored: each catalog metric uses its own interval grid.
ANOMALY_TRAILING_REEVAL_BUCKETS = 30
# Default ingestion-settling allowance for the recalculation entrypoints: none.
# The scan orchestrator owns the policy and passes its own allowance (see
# ``source_freshness.load_settling_delay``); callers that hand in an explicit,
# already-settled window (replays, tests, conformance harnesses) get every
# bucket they asked for scored.
NO_INGESTION_SETTLING = timedelta(0)
# Every caller of ``covered_buckets_from_scan_jobs`` must subtract this slack from
# the ``history_from`` it passes: that function filters on ``ScanJob.created_at``,
# and a queued job can be created earlier than the window it records. Without the
# slack such a job is dropped and its zero buckets leave the baseline.
COVERAGE_HORIZON_SLACK = timedelta(days=1)
# Series read by one history query. It bounds what is held in memory at once: a
# series can carry several hundred buckets.
_SERIES_BATCH = 50


# Bucket convention: every bucket compared, hashed, or set-tested here is
# tz-aware UTC (matching ``core.bucketing`` and PostgreSQL ``timestamptz``).
# Naive datetimes from SQLite columns or callers must be normalized via
# ``to_utc`` at boundaries (loaders, entrypoints, ``covered_buckets_from_scan_jobs``):
# ``expand_series`` checks ``bucket not in covered_buckets``, where naive/aware
# mismatches silently under-report coverage and drop zero buckets from baselines.
def _canonical_window(
    evaluation_start: datetime, evaluation_end: datetime
) -> tuple[datetime, datetime]:
    """An evaluation window as the detection passes compare it: aware UTC."""
    return to_utc(evaluation_start), to_utc(evaluation_end)


def _canonical_covered(covered_buckets: set[datetime] | None) -> set[datetime] | None:
    """A caller-supplied coverage set re-keyed onto the comparison convention.

    ``None`` (no coverage gating) is preserved; it is not the same as an empty
    set, which excludes every bucket.
    """
    if covered_buckets is None:
        return None
    return {to_utc(bucket) for bucket in covered_buckets}


def _build_anomaly_settings(
    settings: ProjectAnomalySettings,
) -> AnomalyDetectionSettings:
    return AnomalyDetectionSettings(
        baseline_window_buckets=settings.baseline_window_buckets,
        min_history_buckets=settings.min_history_buckets,
        sigma_threshold=settings.sigma_threshold,
        min_expected_count=settings.min_expected_count,
    )


def _get_project_anomaly_settings(
    session: Session,
    project_id: uuid.UUID,
) -> ProjectAnomalySettings | None:
    return session.execute(
        select(ProjectAnomalySettings).where(ProjectAnomalySettings.project_id == project_id)
    ).scalar_one_or_none()


# Per-scope sensitivity written by the false-positive ratchet, keyed the way an
# anomaly keys itself. Loaded once per recalculation. Every volume and catalog
# metric scoring pass must apply it: the operator is told the scope was tuned.
ScopeOverrides = dict[tuple[str, str], tuple[float, int]]


def _load_scope_overrides(
    session: Session,
    *,
    project_id: uuid.UUID,
    scan_config_id: uuid.UUID | None,
) -> ScopeOverrides:
    """Load per-scope overrides for ``scan_config_id`` plus project-global NULL rows.

    ``None`` reads project-global (``metric``) rows only; the two sets cannot
    collide because only ``metric`` scopes store a NULL config.
    """
    rows = session.execute(
        select(AnomalyScopeOverride).where(
            AnomalyScopeOverride.project_id == project_id,
            sa_or(
                AnomalyScopeOverride.scan_config_id == scan_config_id,
                AnomalyScopeOverride.scan_config_id.is_(None),
            ),
        )
    ).scalars()
    return {
        (str(row.scope_type), row.scope_ref): (
            float(row.sigma_threshold),
            int(row.min_expected_count),
        )
        for row in rows
    }


def _scope_settings(
    settings: AnomalyDetectionSettings,
    overrides: ScopeOverrides,
    scope_type: str,
    scope_ref: str,
) -> AnomalyDetectionSettings:
    override = overrides.get((scope_type, scope_ref))
    if override is None:
        return settings
    sigma_threshold, min_expected_count = override
    return replace(
        settings,
        sigma_threshold=sigma_threshold,
        min_expected_count=min_expected_count,
    )


def _project_has_event_breakdown_columns(session: Session, project_id: uuid.UUID) -> bool:
    """Whether any event of the project sets its own breakdown columns.

    Asked of the project's events, not of the scan's ``event_metrics`` rows: that
    table is unbounded, and a column only another scan collects has no series here.
    """
    return (
        session.execute(
            select(Event.id).where(Event.project_id == project_id, has_breakdown_columns()).limit(1)
        ).first()
        is not None
    )


def _load_scope_points(
    session: Session,
    *,
    scan_config_id: uuid.UUID,
    scope_type: str,
    scope_refs: Sequence[str],
    history_from: datetime,
    time_to: datetime,
) -> dict[str, list[SeriesPoint]]:
    """The stored series of several scopes of ONE type, in one query.

    A scope with no stored row in the window has no entry.
    """
    in_window = (
        EventMetric.scan_config_id == scan_config_id,
        EventMetric.bucket >= history_from,
        EventMetric.bucket < time_to,
    )
    if scope_type == SCOPE_PROJECT_TOTAL:
        totals = session.execute(
            select(EventMetric.bucket, sa_func.sum(EventMetric.count))
            .where(
                *in_window,
                EventMetric.event_id.is_(None),
                EventMetric.event_type_id.is_not(None),
            )
            .group_by(EventMetric.bucket)
            .order_by(EventMetric.bucket)
        ).all()
        points = [SeriesPoint(bucket=to_utc(bucket), count=int(count)) for bucket, count in totals]
        return {ref: points for ref in scope_refs}

    owner = EventMetric.event_type_id if scope_type == SCOPE_EVENT_TYPE else EventMetric.event_id
    query = (
        select(owner, EventMetric.bucket, EventMetric.count)
        .where(*in_window, owner.in_([uuid.UUID(ref) for ref in scope_refs]))
        .order_by(EventMetric.bucket)
    )
    if scope_type == SCOPE_EVENT_TYPE:
        query = query.where(EventMetric.event_id.is_(None))
    series: dict[str, list[SeriesPoint]] = defaultdict(list)
    for owner_id, bucket, count in session.execute(query).all():
        series[str(owner_id)].append(SeriesPoint(bucket=to_utc(bucket), count=count))
    return dict(series)


@dataclass(frozen=True)
class ScopeScore:
    """One scope's detection result before persistence.

    ``settings`` include overrides and the fractional floor; ``result`` precedes the drop
    hold. Catalog metrics widen ``evaluation_start`` on their own grid: the write step must
    rewrite from it, not from the caller's start, or stale flags stay.
    """

    settings: AnomalyDetectionSettings
    history_from: datetime
    evaluation_start: datetime
    result: DetectionResult
    timings: dict[datetime, str] = field(default_factory=dict)


def score_volume_scope(
    session: Session,
    *,
    scan_config_id: uuid.UUID,
    scope_type: str,
    scope_ref: str,
    settings: AnomalyDetectionSettings,
    overrides: ScopeOverrides,
    interval: timedelta,
    history_from: datetime,
    evaluation_start: datetime,
    evaluation_end: datetime,
    covered_buckets: set[datetime] | None,
    settling_buckets: int,
    max_count: float | None = None,
    points: list[SeriesPoint] | None = None,
) -> ScopeScore:
    """Score one volume scope (project total, event type, or event) without writing.

    Applies ``overrides``, skips loading when ``max_count`` satisfies
    ``is_provably_silent`` (returning an empty result so the write step still
    clears the window), and reuses pre-batched ``points`` when supplied.
    """
    scope_settings = _scope_settings(settings, overrides, scope_type, scope_ref)
    if max_count is not None and is_provably_silent(max_count, scope_settings.min_expected_count):
        return ScopeScore(
            settings=scope_settings,
            history_from=history_from,
            evaluation_start=evaluation_start,
            result=DetectionResult(anomalies=[]),
        )
    if points is None:
        points = _load_scope_points(
            session,
            scan_config_id=scan_config_id,
            scope_type=scope_type,
            scope_refs=[scope_ref],
            history_from=history_from,
            time_to=evaluation_end,
        ).get(scope_ref, [])
    result = detect_anomalies(
        points,
        interval=interval,
        evaluation_start=evaluation_start,
        evaluation_end=evaluation_end,
        settings=scope_settings,
        covered_buckets=covered_buckets,
        settling_buckets=settling_buckets,
    )
    return ScopeScore(
        settings=scope_settings,
        history_from=history_from,
        evaluation_start=evaluation_start,
        result=result,
        timings=notification_timings(points, result, interval, scope_settings),
    )


# Direction of the anomalies a late source withholds.
_HELD_DIRECTION = "drop"


def _apply_drop_hold(
    anomalies: list[DetectedAnomaly],
    direction_column: InstrumentedAttribute[str],
    *,
    hold_drops: bool,
    held: list[int] | None,
) -> tuple[list[DetectedAnomaly], ColumnElement[bool] | None]:
    """Withhold ``drop`` anomalies while the scan's source is late or overdue.

    Counts withheld drops into ``held``, omits them from inserts, and returns an
    extra delete filter sparing existing drop rows (spikes stay unaffected).
    Delayed buckets are re-collected on recovery via ``tasks._widen_for_held_buckets``.
    """
    if not hold_drops:
        return anomalies, None
    kept = [anomaly for anomaly in anomalies if anomaly.direction != _HELD_DIRECTION]
    if held is not None:
        held.append(len(anomalies) - len(kept))
    return kept, direction_column != _HELD_DIRECTION


def _replace_scope_anomalies(
    session: Session,
    *,
    scan_config_id: uuid.UUID | None,
    scope_type: str,
    scope_ref: str,
    evaluation_start: datetime,
    evaluation_end: datetime,
    event_id: uuid.UUID | None,
    event_type_id: uuid.UUID | None,
    anomalies: list[DetectedAnomaly],
    timings: dict[datetime, str] | None = None,
    suppressed_ranges: Sequence[SuppressedRange] = (),
    baselines: Sequence[BaselinePoint] | None = None,
    hold_drops: bool = False,
    held: list[int] | None = None,
) -> int:
    # The chart band of every scored bucket. ``None`` leaves the
    # stored baselines alone; a sequence, even an empty one, replaces the window.
    # Scan scopes only — see ``MetricBaseline``.
    if baselines is not None and scan_config_id is not None:
        _replace_scope_baselines(
            session,
            scan_config_id=scan_config_id,
            scope_type=scope_type,
            scope_ref=scope_ref,
            evaluation_start=evaluation_start,
            evaluation_end=evaluation_end,
            baselines=baselines,
        )

    # ``metric``-scope rows carry a NULL scan_config_id and are keyed purely by
    # (scope_type, scope_ref); event scopes additionally partition by config.
    delete_filters = [
        MetricAnomaly.scope_type == scope_type,
        MetricAnomaly.scope_ref == scope_ref,
    ]
    # Preserve existing rows inside ``suppressed_ranges``: an outage is emitted
    # once at onset and later passes decline to re-score it, so deleting those
    # buckets would erase its only row and close its alert state.
    for suppressed in suppressed_ranges:
        delete_filters.append(
            sa_not(
                sa_and(
                    MetricAnomaly.bucket >= suppressed.start,
                    MetricAnomaly.bucket < suppressed.end,
                )
            )
        )
    if scan_config_id is None:
        delete_filters.append(MetricAnomaly.scan_config_id.is_(None))
    else:
        delete_filters.append(MetricAnomaly.scan_config_id == scan_config_id)
    anomalies, hold_filter = _apply_drop_hold(
        anomalies, MetricAnomaly.direction, hold_drops=hold_drops, held=held
    )
    if hold_filter is not None:
        delete_filters.append(hold_filter)
    delete_window(session, MetricAnomaly, evaluation_start, evaluation_end, *delete_filters)

    rows: list[dict[str, object]] = []
    for anomaly in anomalies:
        rows.append(
            {
                "id": uuid.uuid4(),
                "scan_config_id": scan_config_id,
                "scope_type": scope_type,
                "scope_ref": scope_ref,
                "event_id": event_id,
                "event_type_id": event_type_id,
                "bucket": anomaly.bucket,
                "actual_count": anomaly.actual_count,
                "expected_count": anomaly.expected_count,
                "stddev": anomaly.stddev,
                "z_score": anomaly.z_score,
                "direction": anomaly.direction,
                # Store floored stddev used in z and detector kind so chart
                # bands and provenance match what was flagged.
                "effective_stddev": anomaly.effective_stddev,
                "detector_kind": anomaly.kind,
                "notification_timing": (timings or {}).get(anomaly.bucket, IMMEDIATE),
            }
        )
        anomalies_detected_total.labels(scope=scope_type, direction=anomaly.direction).inc()

    # Upsert for idempotency when concurrent runs overlap on the same window.
    # Branch on ``scan_config_id is None``: SQL treats NULLs as distinct, so
    # ``metric`` scopes bypass ``uq_metric_anomaly_scope_bucket`` and must
    # target partial index ``uq_metric_anomaly_metric_scope`` via ``index_where``.
    null_scope = scan_config_id is None
    upsert(
        session,
        MetricAnomaly,
        rows,
        keys=(
            ["scope_type", "scope_ref", "bucket"]
            if null_scope
            else ["scan_config_id", "scope_type", "scope_ref", "bucket"]
        ),
        index_where=MetricAnomaly.scan_config_id.is_(None) if null_scope else None,
        update=[
            "event_id",
            "event_type_id",
            "actual_count",
            "expected_count",
            "stddev",
            "z_score",
            "direction",
            "effective_stddev",
            "detector_kind",
            "notification_timing",
        ],
    )

    return len(anomalies)


def _replace_scope_baselines(
    session: Session,
    *,
    scan_config_id: uuid.UUID,
    scope_type: str,
    scope_ref: str,
    evaluation_start: datetime,
    evaluation_end: datetime,
    baselines: Sequence[BaselinePoint],
) -> None:
    """Rewrite one scope's per-bucket baselines over ``[evaluation_start, evaluation_end)``.

    No suppressed-range carve-out (the detector returns bands for every scored
    bucket); upserted because overlapping runs can rewrite the same window.
    """
    delete_window(
        session,
        MetricBaseline,
        evaluation_start,
        evaluation_end,
        MetricBaseline.scan_config_id == scan_config_id,
        MetricBaseline.scope_type == scope_type,
        MetricBaseline.scope_ref == scope_ref,
    )
    rows = [
        {
            "id": uuid.uuid4(),
            "scan_config_id": scan_config_id,
            "scope_type": scope_type,
            "scope_ref": scope_ref,
            "bucket": baseline.bucket,
            "expected_count": baseline.expected_count,
            "effective_stddev": baseline.effective_stddev,
            "unflagged_reason": baseline.unflagged_reason,
        }
        for baseline in baselines
        if evaluation_start <= baseline.bucket < evaluation_end
    ]
    upsert(
        session,
        MetricBaseline,
        rows,
        keys=["scan_config_id", "scope_type", "scope_ref", "bucket"],
        update=["expected_count", "effective_stddev", "unflagged_reason"],
    )


# (scope_ref, breakdown column, breakdown value, is_other)
_BreakdownKey = tuple[str, str, str, bool]


def _load_breakdown_scope_points(
    session: Session,
    *,
    scan_config_id: uuid.UUID,
    scope_type: str,
    keys: Sequence[_BreakdownKey],
    history_from: datetime,
    time_to: datetime,
) -> dict[_BreakdownKey, list[SeriesPoint]]:
    """The stored series of several breakdown scopes of ONE type, in one query.

    The project total is keyed by its scan config, which is also its scope ref. A
    series with no stored row in the window has no entry.
    """
    owner: Any
    rollup: list[ColumnElement[bool]] = []
    if scope_type == SCOPE_PROJECT_TOTAL:
        owner = EventMetricBreakdown.scan_config_id
        rollup = [
            EventMetricBreakdown.event_id.is_(None),
            EventMetricBreakdown.event_type_id.is_not(None),
        ]
    elif scope_type == SCOPE_EVENT_TYPE:
        owner = EventMetricBreakdown.event_type_id
        rollup = [EventMetricBreakdown.event_id.is_(None)]
    else:
        owner = EventMetricBreakdown.event_id
    identity = (
        owner,
        EventMetricBreakdown.breakdown_column,
        EventMetricBreakdown.breakdown_value,
    )
    group = (*identity, EventMetricBreakdown.is_other, EventMetricBreakdown.bucket)
    query: Select[*tuple[Any, ...]] = (
        select(*group, sa_func.sum(EventMetricBreakdown.count))
        .where(
            EventMetricBreakdown.scan_config_id == scan_config_id,
            *rollup,
            sa_tuple(*identity).in_(
                sorted({(uuid.UUID(ref), column, value) for ref, column, value, _ in keys})
            ),
            EventMetricBreakdown.bucket >= history_from,
            EventMetricBreakdown.bucket < time_to,
        )
        .group_by(*group)
        .order_by(EventMetricBreakdown.bucket)
    )
    series: dict[_BreakdownKey, list[SeriesPoint]] = defaultdict(list)
    for owner_id, column, value, is_other, bucket, count in session.execute(query).all():
        series[(str(owner_id), column, value, bool(is_other))].append(
            SeriesPoint(bucket=to_utc(bucket), count=int(count))
        )
    return dict(series)


def _platform_ratio_points(
    breakdown_points: Sequence[SeriesPoint],
    total_points: Sequence[SeriesPoint],
    covered_buckets: set[datetime] | None,
) -> list[SeriesPoint]:
    """One platform's share of its scope's total, per bucket with volume."""
    breakdown_by_bucket = {point.bucket: point.count for point in breakdown_points}
    return [
        SeriesPoint(
            bucket=point.bucket,
            count=breakdown_by_bucket.get(point.bucket, 0) / point.count,
        )
        for point in total_points
        if point.count > 0 and (covered_buckets is None or point.bucket in covered_buckets)
    ]


def _replace_scope_breakdown_anomalies(
    session: Session,
    *,
    scan_config_id: uuid.UUID,
    scope_type: str,
    scope_ref: str,
    breakdown_column: str,
    breakdown_value: str,
    is_other: bool,
    evaluation_start: datetime,
    evaluation_end: datetime,
    event_id: uuid.UUID | None,
    event_type_id: uuid.UUID | None,
    anomalies: list[DetectedAnomaly],
    kind: MetricBreakdownAnomalyKind = MetricBreakdownAnomalyKind.volume,
    suppressed_ranges: Sequence[SuppressedRange] = (),
    hold_drops: bool = False,
    held: list[int] | None = None,
) -> int:
    delete_filters = [
        MetricBreakdownAnomaly.scan_config_id == scan_config_id,
        MetricBreakdownAnomaly.scope_type == scope_type,
        MetricBreakdownAnomaly.scope_ref == scope_ref,
        MetricBreakdownAnomaly.breakdown_column == breakdown_column,
        MetricBreakdownAnomaly.breakdown_value == breakdown_value,
        MetricBreakdownAnomaly.is_other.is_(is_other),
        MetricBreakdownAnomaly.kind == kind,
    ]
    # Same exclusion, same reason as ``_replace_scope_anomalies``:
    # a count-shaped breakdown series goes through the identical outage collapse,
    # so a ``platform=ios`` slice that dies announces ONCE, downstream of its
    # anchor, and every later pass declines to re-announce it while the announced
    # row still sits inside this window. Clearing it here destroys the slice's
    # only marker with nothing to replace it.
    for suppressed in suppressed_ranges:
        delete_filters.append(
            sa_not(
                sa_and(
                    MetricBreakdownAnomaly.bucket >= suppressed.start,
                    MetricBreakdownAnomaly.bucket < suppressed.end,
                )
            )
        )
    anomalies, hold_filter = _apply_drop_hold(
        anomalies, MetricBreakdownAnomaly.direction, hold_drops=hold_drops, held=held
    )
    if hold_filter is not None:
        delete_filters.append(hold_filter)
    delete_window(
        session, MetricBreakdownAnomaly, evaluation_start, evaluation_end, *delete_filters
    )

    rows: list[dict[str, object]] = []
    for anomaly in anomalies:
        anomalies_detected_total.labels(
            scope=f"{scope_type}_breakdown", direction=anomaly.direction
        ).inc()
        rows.append(
            {
                "id": uuid.uuid4(),
                "scan_config_id": scan_config_id,
                "scope_type": scope_type,
                "scope_ref": scope_ref,
                "event_id": event_id,
                "event_type_id": event_type_id,
                "bucket": anomaly.bucket,
                "breakdown_column": breakdown_column,
                "breakdown_value": breakdown_value,
                "is_other": is_other,
                "kind": kind,
                "actual_count": anomaly.actual_count,
                "expected_count": anomaly.expected_count,
                "stddev": anomaly.stddev,
                "z_score": anomaly.z_score,
                "direction": anomaly.direction,
                # Floored stddev and detector kind from DetectedAnomaly; see
                # ``_replace_scope_anomalies``.
                "effective_stddev": anomaly.effective_stddev,
                "detector_kind": anomaly.kind,
            }
        )

    # Idempotent insert — see _replace_scope_anomalies: concurrent runs over the
    # same window must not crash on uq_metric_breakdown_anomaly_scope_bucket_value.
    upsert(
        session,
        MetricBreakdownAnomaly,
        rows,
        keys=[
            "scan_config_id",
            "scope_type",
            "scope_ref",
            "breakdown_column",
            "breakdown_value",
            "is_other",
            "bucket",
            "kind",
        ],
        update=[
            "event_id",
            "event_type_id",
            "actual_count",
            "expected_count",
            "stddev",
            "z_score",
            "direction",
            "effective_stddev",
            "detector_kind",
        ],
    )

    return len(anomalies)


def _scope_max_counts(
    session: Session,
    *,
    scan_config_id: uuid.UUID,
    scope_type: str,
    history_from: datetime,
    time_to: datetime,
) -> dict[uuid.UUID, float]:
    """Return ``MAX(count)`` per scope over ``[history_from, time_to)`` in one query.

    Mirrors ``_load_scope_points`` filters to prefilter ``is_provably_silent``
    scopes without loading full histories; zero-fill only adds zeros.
    """
    metric_column = (
        EventMetric.event_type_id if scope_type == SCOPE_EVENT_TYPE else EventMetric.event_id
    )
    filters = [
        EventMetric.scan_config_id == scan_config_id,
        metric_column.is_not(None),
        EventMetric.bucket >= history_from,
        EventMetric.bucket < time_to,
    ]
    if scope_type == SCOPE_EVENT_TYPE:
        filters.append(EventMetric.event_id.is_(None))
    rows = session.execute(
        select(metric_column, sa_func.max(EventMetric.count))
        .where(*filters)
        .group_by(metric_column)
    ).all()
    # ``metric_column.is_not(None)`` above already drops NULL scope ids; the
    # guard only tells the type checker so.
    return {scope_id: float(max_count) for scope_id, max_count in rows if scope_id is not None}


def _breakdown_scope_max_counts(
    session: Session,
    *,
    scan_config_id: uuid.UUID,
    scope_type: str,
    history_from: datetime,
    time_to: datetime,
) -> dict[_BreakdownKey, float]:
    """Return ``MAX(count)`` per event or event-type breakdown series in one query.

    Exact prefilter for ``is_provably_silent`` (one row per bucket per unique
    constraint, so stored MAX matches zero-filled max). Excludes ``project_total``,
    which sums across event types and has no per-row MAX bound.
    """
    id_column = (
        EventMetricBreakdown.event_type_id
        if scope_type == SCOPE_EVENT_TYPE
        else EventMetricBreakdown.event_id
    )
    filters = [
        EventMetricBreakdown.scan_config_id == scan_config_id,
        id_column.is_not(None),
        EventMetricBreakdown.bucket >= history_from,
        EventMetricBreakdown.bucket < time_to,
    ]
    if scope_type == SCOPE_EVENT_TYPE:
        filters.append(EventMetricBreakdown.event_id.is_(None))
    rows = session.execute(
        select(
            id_column,
            EventMetricBreakdown.breakdown_column,
            EventMetricBreakdown.breakdown_value,
            EventMetricBreakdown.is_other,
            sa_func.max(EventMetricBreakdown.count),
        )
        .where(*filters)
        .group_by(
            id_column,
            EventMetricBreakdown.breakdown_column,
            EventMetricBreakdown.breakdown_value,
            EventMetricBreakdown.is_other,
        )
    ).all()
    # ``id_column.is_not(None)`` above already drops NULL scope ids; the guard
    # only tells the type checker so.
    return {
        (str(scope_id), column, value, bool(is_other)): float(max_count)
        for scope_id, column, value, is_other, max_count in rows
        if scope_id is not None
    }


def _collect_scope_ids(
    session: Session,
    *,
    scan_config_id: uuid.UUID,
    history_from: datetime,
    evaluation_start: datetime,
    evaluation_end: datetime,
    scope_type: str,
) -> set[uuid.UUID]:
    metric_column = (
        EventMetric.event_type_id if scope_type == SCOPE_EVENT_TYPE else EventMetric.event_id
    )
    anomaly_column = (
        MetricAnomaly.event_type_id if scope_type == SCOPE_EVENT_TYPE else MetricAnomaly.event_id
    )

    if scope_type == SCOPE_EVENT:
        ids = {
            value
            for value in session.execute(
                select(EventMetric.event_id)
                .join(Event, EventMetric.event_id == Event.id)
                .where(
                    EventMetric.scan_config_id == scan_config_id,
                    EventMetric.event_id.is_not(None),
                    EventMetric.bucket >= history_from,
                    EventMetric.bucket < evaluation_end,
                    Event.status != "archived",
                )
                .distinct()
            ).scalars()
            if value is not None
        }
        ids.update(
            value
            for value in session.execute(
                select(MetricAnomaly.event_id)
                .join(Event, MetricAnomaly.event_id == Event.id)
                .where(
                    MetricAnomaly.scan_config_id == scan_config_id,
                    MetricAnomaly.scope_type == scope_type,
                    MetricAnomaly.event_id.is_not(None),
                    MetricAnomaly.bucket >= evaluation_start,
                    MetricAnomaly.bucket < evaluation_end,
                    Event.status != "archived",
                )
                .distinct()
            ).scalars()
            if value is not None
        )
    else:
        ids = {
            value
            for value in session.execute(
                select(metric_column)
                .where(
                    EventMetric.scan_config_id == scan_config_id,
                    metric_column.is_not(None),
                    EventMetric.bucket >= history_from,
                    EventMetric.bucket < evaluation_end,
                )
                .distinct()
            ).scalars()
            if value is not None
        }
        ids.update(
            value
            for value in session.execute(
                select(anomaly_column)
                .where(
                    MetricAnomaly.scan_config_id == scan_config_id,
                    MetricAnomaly.scope_type == scope_type,
                    anomaly_column.is_not(None),
                    MetricAnomaly.bucket >= evaluation_start,
                    MetricAnomaly.bucket < evaluation_end,
                )
                .distinct()
            ).scalars()
            if value is not None
        )
    return ids


def _collect_breakdown_scope_keys(
    session: Session,
    *,
    scan_config_id: uuid.UUID,
    history_from: datetime,
    evaluation_start: datetime,
    evaluation_end: datetime,
    scope_type: str,
    app_version_column: str | None = None,
    kind: MetricBreakdownAnomalyKind = MetricBreakdownAnomalyKind.volume,
    breakdown_column: str | None = None,
    unscored_column: str | None = None,
) -> set[tuple[uuid.UUID | None, uuid.UUID | None, str, str, bool]]:
    """Return distinct breakdown scope keys with history or anomalies in the window.

    Applies ``DISTINCT`` and column filters (``breakdown_column``,
    ``app_version_column``, ``unscored_column``) in SQL to avoid loading buckets.
    """
    metric_id_column = (
        EventMetricBreakdown.event_type_id
        if scope_type == SCOPE_EVENT_TYPE
        else EventMetricBreakdown.event_id
    )
    anomaly_id_column = (
        MetricBreakdownAnomaly.event_type_id
        if scope_type == SCOPE_EVENT_TYPE
        else MetricBreakdownAnomaly.event_id
    )

    metric_query = select(
        EventMetricBreakdown.event_id,
        EventMetricBreakdown.event_type_id,
        EventMetricBreakdown.breakdown_column,
        EventMetricBreakdown.breakdown_value,
        EventMetricBreakdown.is_other,
    ).where(
        EventMetricBreakdown.scan_config_id == scan_config_id,
        EventMetricBreakdown.bucket >= history_from,
        EventMetricBreakdown.bucket < evaluation_end,
    )
    anomaly_query = select(
        MetricBreakdownAnomaly.event_id,
        MetricBreakdownAnomaly.event_type_id,
        MetricBreakdownAnomaly.breakdown_column,
        MetricBreakdownAnomaly.breakdown_value,
        MetricBreakdownAnomaly.is_other,
    ).where(
        MetricBreakdownAnomaly.scan_config_id == scan_config_id,
        MetricBreakdownAnomaly.scope_type == scope_type,
        MetricBreakdownAnomaly.kind == kind,
        MetricBreakdownAnomaly.bucket >= evaluation_start,
        MetricBreakdownAnomaly.bucket < evaluation_end,
    )

    if breakdown_column is not None:
        metric_query = metric_query.where(EventMetricBreakdown.breakdown_column == breakdown_column)
        anomaly_query = anomaly_query.where(
            MetricBreakdownAnomaly.breakdown_column == breakdown_column
        )
    if app_version_column:
        # App-version series describe rollout adoption rather than a stable
        # cohort: each release naturally ramps up and then declines as the next
        # one ships, and running the generic per-breakdown detector on those
        # lifecycle curves creates noise. Dedicated release-regression detection
        # handles version correctness; every other breakdown column stays
        # monitored here.
        metric_query = metric_query.where(
            EventMetricBreakdown.breakdown_column != app_version_column
        )
        anomaly_query = anomaly_query.where(
            MetricBreakdownAnomaly.breakdown_column != app_version_column
        )
    if unscored_column:
        metric_query = metric_query.where(EventMetricBreakdown.breakdown_column != unscored_column)
        anomaly_query = anomaly_query.where(
            MetricBreakdownAnomaly.breakdown_column != unscored_column
        )

    if scope_type == SCOPE_PROJECT_TOTAL:
        metric_query = metric_query.where(
            EventMetricBreakdown.event_id.is_(None),
            EventMetricBreakdown.event_type_id.is_not(None),
        )
    elif scope_type == SCOPE_EVENT:
        metric_query = metric_query.join(Event, EventMetricBreakdown.event_id == Event.id).where(
            EventMetricBreakdown.event_id.is_not(None),
            Event.status != "archived",
        )
        anomaly_query = anomaly_query.join(
            Event,
            MetricBreakdownAnomaly.event_id == Event.id,
        ).where(
            MetricBreakdownAnomaly.event_id.is_not(None),
            Event.status != "archived",
        )
    else:
        metric_query = metric_query.where(metric_id_column.is_not(None))
        anomaly_query = anomaly_query.where(anomaly_id_column.is_not(None))

    keys: set[tuple[uuid.UUID | None, uuid.UUID | None, str, str, bool]] = set()
    for query in (metric_query.distinct(), anomaly_query.distinct()):
        for event_id, event_type_id, column, value, is_other in session.execute(query).all():
            if scope_type == SCOPE_PROJECT_TOTAL:
                keys.add((None, None, column, value, bool(is_other)))
            else:
                keys.add((event_id, event_type_id, column, value, bool(is_other)))
    return keys


def _breakdown_keys(
    session: Session,
    config: ScanConfig,
    scope_type: str,
    *,
    history_from: datetime,
    evaluation_start: datetime,
    evaluation_end: datetime,
    app_version_column: str | None = None,
    kind: MetricBreakdownAnomalyKind = MetricBreakdownAnomalyKind.volume,
    breakdown_column: str | None = None,
    unscored_column: str | None = None,
) -> list[_BreakdownKey]:
    """:func:`_collect_breakdown_scope_keys` by scope ref, in a stable order."""
    keys: list[_BreakdownKey] = []
    for event_id, event_type_id, column, value, is_other in _collect_breakdown_scope_keys(
        session,
        scan_config_id=config.id,
        history_from=history_from,
        evaluation_start=evaluation_start,
        evaluation_end=evaluation_end,
        scope_type=scope_type,
        app_version_column=app_version_column,
        kind=kind,
        breakdown_column=breakdown_column,
        unscored_column=unscored_column,
    ):
        owner_id = {
            SCOPE_PROJECT_TOTAL: config.id,
            SCOPE_EVENT_TYPE: event_type_id,
            SCOPE_EVENT: event_id,
        }[scope_type]
        if owner_id is not None:
            keys.append((str(owner_id), column, value, is_other))
    return sorted(keys)


def _stored_scope_ids(scope_type: str, scope_ref: str) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """The ``(event_id, event_type_id)`` a volume or breakdown anomaly row carries."""
    if scope_type == SCOPE_PROJECT_TOTAL:
        return None, None
    owner_id = uuid.UUID(scope_ref)
    return (owner_id, None) if scope_type == SCOPE_EVENT else (None, owner_id)


def _metric_grid_population(grid: MetricGrid | None) -> ColumnExpressionArgument[bool]:
    """Return the SQL predicate selecting ``MetricValue`` rows in this metric's series.

    Delegates to :func:`tripl.metric_grid.grid_population_filter` (shared with
    series reads); a ``None`` grid matches nothing.
    """
    return grid_population_filter(
        MetricValue.scan_config_id,
        interval=None if grid is None else grid.interval,
        scan_config_id=None if grid is None else grid.scan_config_id,
    )


def _load_metric_value_points(
    session: Session,
    *,
    metric_definition_id: uuid.UUID,
    history_from: datetime,
    time_to: datetime,
    grid: MetricGrid | None = None,
) -> list[SeriesPoint]:
    """Load a catalog metric's value series summed per bucket as float ``SeriesPoint``s.

    Sums over :func:`_metric_grid_population` and keeps floats so sub-unit ratios
    survive. Resolves ``grid`` when omitted so callers match series reads.
    """
    if grid is None:
        grid = _metric_grid_by_id(session, metric_definition_id)
    rows = session.execute(
        select(MetricValue.bucket, sa_func.sum(MetricValue.value))
        .where(
            MetricValue.metric_definition_id == metric_definition_id,
            _metric_grid_population(grid),
            MetricValue.bucket >= history_from,
            MetricValue.bucket < time_to,
        )
        .group_by(MetricValue.bucket)
        .order_by(MetricValue.bucket)
    ).all()
    return [SeriesPoint(bucket=to_utc(bucket), count=float(value)) for bucket, value in rows]


def _metric_grid_by_id(session: Session, metric_definition_id: uuid.UUID) -> MetricGrid | None:
    """:func:`_resolve_metric_grid` for callers holding only the id."""
    return metric_grids(
        session.execute(metric_grid_stmt(MetricDefinition.id == metric_definition_id)).all()
    ).get(metric_definition_id)


def _resolve_metric_grid(session: Session, metric: MetricDefinition) -> MetricGrid | None:
    """Resolve a metric's grid via :mod:`tripl.metric_grid`.

    ``sql``/``fact`` own ``interval``; ``event_composition`` inherits from its
    newest value's ``scan_config_id``. Returns the full ``MetricGrid`` so callers
    know both the population interval and whether the running scan's grid matches.
    """
    return _metric_grid_by_id(session, metric.id)


def _metric_source_config_ids(
    session: Session,
    *,
    metric_definition_id: uuid.UUID,
    grid: MetricGrid | None,
    history_from: datetime,
    time_to: datetime,
) -> list[uuid.UUID]:
    """Return sorted ``scan_config_id``s contributing to the metric series in this window.

    Uses the same ``_metric_grid_population(grid)`` predicate as
    :func:`_load_metric_value_points` so coverage and values describe one population.
    """
    rows = session.execute(
        select(MetricValue.scan_config_id)
        .where(
            MetricValue.metric_definition_id == metric_definition_id,
            MetricValue.scan_config_id.is_not(None),
            _metric_grid_population(grid),
            MetricValue.bucket >= history_from,
            MetricValue.bucket < time_to,
        )
        .distinct()
    ).scalars()
    return sorted(row for row in rows if row is not None)


# Map (source config, delta, history_from) to covered buckets; see _metric_covered_buckets.
CoverageMemo = dict[tuple[uuid.UUID, timedelta, datetime], set[datetime]]


def _metric_covered_buckets(
    session: Session,
    config: ScanConfig | None,
    *,
    metric: MetricDefinition,
    grid: MetricGrid,
    delta: timedelta,
    history_from: datetime,
    evaluation_end: datetime,
    scan_covered_buckets: set[datetime] | None,
    memo: CoverageMemo,
) -> set[datetime] | None:
    """Return scan-job coverage for one catalog metric on its own grid.

    ``None`` (zero-fill all): ``fact``/``sql``, no source scan, or no set for the running
    scan. Otherwise the union over every source scan the series sums. The running scan's
    own grid must use ``scan_covered_buckets``: only it has the window this run just wrote.
    """
    if metric.kind != MetricKind.event_composition:
        return None
    source_ids = _metric_source_config_ids(
        session,
        metric_definition_id=metric.id,
        grid=grid,
        history_from=history_from,
        time_to=evaluation_end,
    )
    if not source_ids:
        # An event_composition metric with no stored value in this window: no
        # source scan is known, so there is no coverage to apply.
        return None
    covered: set[datetime] = set()
    for source_id in source_ids:
        if config is not None and source_id == config.id and grid.interval == config.interval:
            if scan_covered_buckets is None:
                return None
            covered |= scan_covered_buckets
            continue
        key = (source_id, delta, history_from)
        cached = memo.get(key)
        if cached is None:
            cached = covered_buckets_from_scan_jobs(
                session,
                scan_config_id=source_id,
                delta=delta,
                # ``ScanJob.created_at`` is only an approximation of the window
                # the job recorded, so the floor needs the same day of slack the
                # running scan's horizon gets (``coverage_history_start``).
                # Without it a job that sat queued across the horizon is dropped
                # from the read and every genuinely-zero bucket it covered leaves
                # the baseline instead of being zero-filled.
                history_from=history_from - COVERAGE_HORIZON_SLACK,
                # This run wrote nothing for that config, so it has no current
                # window to vouch for; the stored-bucket read is bounded by the
                # metric's own evaluation end instead.
                presence_before=evaluation_end,
            )
            memo[key] = cached
        covered |= cached
    return covered


def _project_metric_scope_refs(session: Session, project_id: uuid.UUID) -> list[str]:
    return [
        str(metric_id)
        for metric_id in session.execute(
            select(MetricDefinition.id).where(MetricDefinition.project_id == project_id)
        ).scalars()
    ]


def _purge_project_metric_anomalies(
    session: Session,
    config: ScanConfig,
) -> None:
    """Delete all ``metric``-scope anomalies for ``config.project_id``.

    Scoped to project metric IDs in the shared NULL-config space. Used only when
    master ``anomaly_detection_enabled`` is off; unticking ``detect_metrics``
    calls :func:`_purge_disabled_metric_scope`.
    """
    scope_refs = _project_metric_scope_refs(session, config.project_id)
    if not scope_refs:
        return
    session.execute(
        delete(MetricAnomaly).where(
            MetricAnomaly.scope_type == SCOPE_METRIC,
            MetricAnomaly.scope_ref.in_(scope_refs),
        )
    )


def _purge_disabled_metric_scope(
    session: Session,
    config: ScanConfig,
    *,
    evaluation_start: datetime,
    evaluation_end: datetime,
) -> None:
    """Clear only the window an enabled pass would rewrite when ``detect_metrics`` is off.

    Scopes to ``monitored_metric_criteria()`` (preserving archived and
    per-metric-disabled rows) and groups DELETEs by each metric's own grid start
    ``min(evaluation_start, evaluation_end - delta * ANOMALY_TRAILING_REEVAL_BUCKETS)``.
    """
    grids = metric_grids(
        session.execute(
            metric_grid_stmt(
                MetricDefinition.project_id == config.project_id,
                *monitored_metric_criteria(),
            )
        ).all()
    )
    refs_by_start: dict[datetime, list[str]] = {}
    for metric_id, grid in grids.items():
        if grid.interval is None:
            continue
        delta = get_interval(grid.interval).delta
        start = min(evaluation_start, evaluation_end - delta * ANOMALY_TRAILING_REEVAL_BUCKETS)
        refs_by_start.setdefault(start, []).append(str(metric_id))
    for start, scope_refs in refs_by_start.items():
        session.execute(
            delete(MetricAnomaly).where(
                # The enabled branch's own predicate (``_replace_scope_anomalies``
                # with ``scan_config_id=None``) minus the suppressed-range
                # carve-outs. Metric-scope rows always carry NULL here, so the
                # first clause is a no-op today; it keeps the two sides literally
                # comparable.
                MetricAnomaly.scan_config_id.is_(None),
                MetricAnomaly.scope_type == SCOPE_METRIC,
                MetricAnomaly.scope_ref.in_(scope_refs),
                MetricAnomaly.bucket >= start,
                MetricAnomaly.bucket < evaluation_end,
            )
        )


def score_catalog_metric(
    session: Session,
    config: ScanConfig | None,
    *,
    metric: MetricDefinition,
    grid: MetricGrid | None,
    settings: AnomalyDetectionSettings,
    overrides: ScopeOverrides,
    evaluation_start: datetime,
    evaluation_end: datetime,
    scan_covered_buckets: set[datetime] | None,
    settling_delay: timedelta,
    coverage_memo: CoverageMemo,
) -> ScopeScore | None:
    """Score one catalog metric on its own grid without writing; ``None`` if no grid.

    Applies overrides before swapping fractional metrics to
    ``_FRACTIONAL_MIN_EXPECTED_COUNT``, widens ``evaluation_start`` on the metric's
    grid (``ANOMALY_TRAILING_REEVAL_BUCKETS``), and expects aware-UTC inputs.
    """
    if grid is None or grid.interval is None:
        return None
    interval_spec = get_interval(grid.interval)
    count_shaped = is_count_shaped(metric)
    # Apply the scope override first, then the fractional floor: a ratcheted
    # ``min_expected_count`` would otherwise put a volume gate on a ratio. The
    # override's sigma still applies.
    scoped = _scope_settings(settings, overrides, SCOPE_METRIC, str(metric.id))
    metric_settings = (
        scoped
        if count_shaped
        else replace(scoped, min_expected_count=_FRACTIONAL_MIN_EXPECTED_COUNT)
    )
    metric_evaluation_start = min(
        evaluation_start,
        evaluation_end - interval_spec.delta * ANOMALY_TRAILING_REEVAL_BUCKETS,
    )
    history_from = metric_evaluation_start - interval_spec.delta * required_history_buckets(
        interval_spec.delta, settings
    )
    history_from = _metric_current_grid_history_from(
        session,
        metric_definition_id=metric.id,
        grid=grid,
        history_from=history_from,
        time_to=evaluation_end,
    )
    points = _load_metric_value_points(
        session,
        metric_definition_id=metric.id,
        # The grid this loop already resolved, so the population predicate
        # costs no second query here.
        grid=grid,
        history_from=history_from,
        time_to=evaluation_end,
    )
    result = detect_anomalies(
        points,
        interval=interval_spec.delta,
        evaluation_start=metric_evaluation_start,
        evaluation_end=evaluation_end,
        settings=metric_settings,
        fill_gaps=count_shaped,
        covered_buckets=_metric_covered_buckets(
            session,
            config,
            metric=metric,
            grid=grid,
            delta=interval_spec.delta,
            history_from=history_from,
            evaluation_end=evaluation_end,
            scan_covered_buckets=scan_covered_buckets,
            memo=coverage_memo,
        ),
        # Per-metric grid: a 1d ratio needs a whole bucket withheld for
        # the same allowance that withholds two hourly ones.
        settling_buckets=settling_buckets_for(interval_spec.delta, settling_delay),
    )
    return ScopeScore(
        settings=metric_settings,
        history_from=history_from,
        evaluation_start=metric_evaluation_start,
        result=result,
        timings=notification_timings(points, result, interval_spec.delta, metric_settings)
        if count_shaped
        else {},
    )


def _holding_config_ids(
    session: Session, config: ScanConfig, *, hold_drops: bool
) -> set[uuid.UUID]:
    """The project's scans whose source is late: ``config`` as told, others as stored."""
    now = datetime.now(UTC)
    settling = load_settling_delay(session, config.project_id)
    others = session.execute(
        select(ScanConfig).where(
            ScanConfig.project_id == config.project_id, ScanConfig.id != config.id
        )
    ).scalars()
    holding = {
        other.id for other in others if is_holding(compute_freshness(other, now, settling=settling))
    }
    if hold_drops:
        holding.add(config.id)
    return holding


def _own_collection_end(
    metric: MetricDefinition, *, now: datetime, settling_delay: timedelta
) -> datetime | None:
    """End of the settled buckets a fact or SQL metric's own collection has stored.

    ``None`` for a metric that has no collection of its own or never completed one.
    """
    if (
        metric.kind == MetricKind.event_composition
        or metric.interval is None
        or metric.last_collection_window_to is None
    ):
        return None
    return min(
        floor_to_bucket(now - settling_delay, metric.interval),
        to_utc(metric.last_collection_window_to),
    )


def _recalculate_project_metric_anomalies(
    session: Session,
    config: ScanConfig,
    *,
    settings: AnomalyDetectionSettings,
    overrides: ScopeOverrides | None = None,
    evaluation_start: datetime,
    evaluation_end: datetime,
    scan_covered_buckets: set[datetime] | None = None,
    settling_delay: timedelta = NO_INGESTION_SETTLING,
    hold_drops: bool = False,
    held: list[int] | None = None,
) -> int:
    """Detect and replace ``metric``-scope anomalies for all monitored project metrics.

    Rows are project-global (``scan_config_id=None``). Every scan's run rescores a metric,
    so its drops are held while any of its source scans is late. ``hold_drops`` is only the
    running scan's verdict; the others are judged here from their stored freshness.
    """
    evaluation_start, evaluation_end = _canonical_window(evaluation_start, evaluation_end)
    scan_covered_buckets = _canonical_covered(scan_covered_buckets)
    metrics = list(
        session.execute(
            select(MetricDefinition).where(
                MetricDefinition.project_id == config.project_id,
                *monitored_metric_criteria(),
            )
        ).scalars()
    )
    detected = 0
    holding = _holding_config_ids(session, config, hold_drops=hold_drops)
    # Coverage recomputed for a source config that is not the running scan,
    # memoized so a project whose metrics share a source pays one pair of
    # queries rather than one per metric.
    source_coverage: CoverageMemo = {}
    # Every monitored metric's grid in ONE window-function query — the batch
    # ``metric_grid_stmt`` exists for — rather than one per metric.
    # Same population as ``metrics`` above, so every metric
    # finds its entry; a metric that vanished between the two reads gets None,
    # exactly what the per-metric lookup answered.
    grids = metric_grids(
        session.execute(
            metric_grid_stmt(
                MetricDefinition.project_id == config.project_id,
                *monitored_metric_criteria(),
            )
        ).all()
    )
    now = datetime.now(UTC)
    for metric in metrics:
        # A metric with its own collection may have had its newest bucket scored as
        # soon as it settled. Withholding that bucket here would delete the signal.
        # A bucket that settled after the last collection still holds the value read
        # before late rows arrived, and scoring it would report a false drop.
        read_at = min(now, to_utc(metric.last_collected_at)) if metric.last_collected_at else now
        own_end = (
            _own_collection_end(metric, now=read_at, settling_delay=settling_delay)
            if settling_delay > NO_INGESTION_SETTLING
            else None
        )
        metric_end = evaluation_end if own_end is None else min(evaluation_end, own_end)
        score = score_catalog_metric(
            session,
            config,
            metric=metric,
            grid=grids.get(metric.id),
            settings=settings,
            overrides=overrides or {},
            evaluation_start=evaluation_start,
            evaluation_end=metric_end,
            scan_covered_buckets=scan_covered_buckets,
            settling_delay=settling_delay if own_end is None else NO_INGESTION_SETTLING,
            coverage_memo=source_coverage,
        )
        if score is None:
            continue
        source_ids = (
            _metric_source_config_ids(
                session,
                metric_definition_id=metric.id,
                grid=grids.get(metric.id),
                history_from=score.history_from,
                time_to=metric_end,
            )
            if holding
            else []
        )
        detected += _replace_scope_anomalies(
            session,
            scan_config_id=None,
            scope_type=SCOPE_METRIC,
            scope_ref=str(metric.id),
            evaluation_start=score.evaluation_start,
            evaluation_end=metric_end,
            event_id=None,
            event_type_id=None,
            anomalies=score.result.anomalies,
            timings=score.timings,
            hold_drops=not holding.isdisjoint(source_ids),
            held=held,
            suppressed_ranges=score.result.suppressed_ranges,
        )
    return detected


def recalculate_collected_metric_anomalies(
    session: Session,
    metric_definition_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> int:
    """Re-score one ``fact`` or ``sql`` metric after its own collection.

    Leaves ``event_composition`` to its source scan's pass: it is not collected while its
    events are silent, so scoring here would miss the drop. Ends at the newest collected and
    settled bucket, so later scan-stored signals survive. Flushes; the caller commits.
    """
    metric = session.get(MetricDefinition, metric_definition_id)
    if metric is None or metric.kind == MetricKind.event_composition:
        return 0
    lock_project_anomalies(session, metric.project_id)
    project_settings = _get_project_anomaly_settings(session, metric.project_id)
    if project_settings is None or not project_settings.anomaly_detection_enabled:
        session.execute(
            delete(MetricAnomaly).where(
                MetricAnomaly.scan_config_id.is_(None),
                MetricAnomaly.scope_type == SCOPE_METRIC,
                MetricAnomaly.scope_ref == str(metric.id),
            )
        )
        return 0
    evaluation_end = _own_collection_end(
        metric,
        now=now or datetime.now(UTC),
        settling_delay=load_settling_delay(session, metric.project_id),
    )
    if not is_metric_monitored(metric) or metric.interval is None or evaluation_end is None:
        return 0

    interval_spec = get_interval(metric.interval)
    evaluation_start = evaluation_end - interval_spec.delta * ANOMALY_TRAILING_REEVAL_BUCKETS
    score: ScopeScore | None = None
    if project_settings.detect_metrics:
        score = score_catalog_metric(
            session,
            None,
            metric=metric,
            grid=_resolve_metric_grid(session, metric),
            settings=_build_anomaly_settings(project_settings),
            overrides=_load_scope_overrides(
                session, project_id=metric.project_id, scan_config_id=None
            ),
            evaluation_start=evaluation_start,
            evaluation_end=evaluation_end,
            scan_covered_buckets=None,
            # Already applied to ``evaluation_end``.
            settling_delay=NO_INGESTION_SETTLING,
            coverage_memo={},
        )
    detected = _replace_scope_anomalies(
        session,
        scan_config_id=None,
        scope_type=SCOPE_METRIC,
        scope_ref=str(metric.id),
        evaluation_start=evaluation_start,
        evaluation_end=evaluation_end,
        event_id=None,
        event_type_id=None,
        anomalies=score.result.anomalies if score is not None else [],
        timings=score.timings if score is not None else None,
        suppressed_ranges=score.result.suppressed_ranges if score is not None else (),
    )
    session.flush()
    retag_planned_anomalies(session, metric.project_id)
    return detected


def _age_out_config_anomalies(
    session: Session,
    model: type[MetricAnomaly] | type[MetricBreakdownAnomaly] | type[MetricBaseline],
    scan_config_id: uuid.UUID,
) -> None:
    """Trim config-scoped anomaly markers older than the retention horizon.

    Conservative: only touches rows keyed to THIS scan_config (never the shared
    ``metric``-scope NULL-config rows) and only those far past the horizon, so a
    trailing re-eval never resurrects long-dead dots as active markers.
    """
    horizon = datetime.now(UTC) - timedelta(days=ANOMALY_RETENTION_DAYS)
    session.execute(
        delete(model).where(model.scan_config_id == scan_config_id, model.bucket < horizon)
    )


# Column defaults on ``ProjectAnomalySettings`` fire at INSERT, so a transient
# row reads them back as ``None`` and cannot be used to build settings for a
# project that has no row yet. Only the baseline width feeds history depth, so
# mirror that one default here. A project with no settings row detects nothing
# anyway — both recalculation entrypoints return 0 for it — so the horizon it
# produces is never consulted; it only has to be arithmetic, not ``None``.
_FALLBACK_COVERAGE_SETTINGS = AnomalyDetectionSettings(
    baseline_window_buckets=14,
    min_history_buckets=0,
    sigma_threshold=0.0,
    min_expected_count=0.0,
)


def coverage_history_start(
    session: Session,
    config: ScanConfig,
    *,
    evaluation_start: datetime,
    evaluation_end: datetime,
) -> datetime:
    """Return the aware-UTC ``history_from`` floor bounding ``covered_buckets_from_scan_jobs``.

    Derived from trailing re-eval widening, ``required_history_buckets``, and
    ``COVERAGE_HORIZON_SLACK`` on this scan's grid (shallower bounds drop zero
    buckets from baselines). Metrics on other grids resolve their own horizon.
    """
    evaluation_start, evaluation_end = _canonical_window(evaluation_start, evaluation_end)
    if not config.interval:
        return evaluation_start - COVERAGE_HORIZON_SLACK
    try:
        interval_spec = get_interval(config.interval)
    except ValueError:
        return evaluation_start - COVERAGE_HORIZON_SLACK

    project_settings = _get_project_anomaly_settings(session, config.project_id)
    settings = (
        _build_anomaly_settings(project_settings)
        if project_settings is not None
        else _FALLBACK_COVERAGE_SETTINGS
    )
    # Mirrors the two windows the passes compute: the trailing re-eval widening
    # in ``_recalculate_project_metric_anomalies`` and the history depth every
    # pass loads. ``evaluation_start`` already carries the widening for a
    # scheduled run, but a caller handing in its own window may not.
    trailing_start = min(
        evaluation_start,
        evaluation_end - interval_spec.delta * ANOMALY_TRAILING_REEVAL_BUCKETS,
    )
    history_from = trailing_start - interval_spec.delta * required_history_buckets(
        interval_spec.delta, settings
    )
    return history_from - COVERAGE_HORIZON_SLACK


def _current_grid_history_from(config: ScanConfig, history_from: datetime) -> datetime:
    """Clamp volume history start to ``floor(interval_changed_at, interval)``.

    Editing the interval leaves old ``EventMetric`` rows in place without an
    interval tag; clamping prevents pre-edit buckets from corrupting baselines.
    """
    if config.interval_changed_at is None or not config.interval:
        return history_from
    grid_start = floor_to_bucket(to_utc(config.interval_changed_at), config.interval)
    return max(to_utc(history_from), grid_start)


def volume_history_from(
    config: ScanConfig,
    settings: AnomalyDetectionSettings,
    *,
    interval: timedelta,
    evaluation_start: datetime,
) -> datetime:
    """Oldest bucket the volume scopes load for ``evaluation_start``.

    History depth is driven by the baseline/min-history buckets, which no
    override touches, so one value serves every scope scored under ``settings``.
    """
    history_from = evaluation_start - interval * required_history_buckets(interval, settings)
    return _current_grid_history_from(config, history_from)


def _metric_current_grid_history_from(
    session: Session,
    *,
    metric_definition_id: uuid.UUID,
    grid: MetricGrid,
    history_from: datetime,
    time_to: datetime,
) -> datetime:
    """Clamp an ``event_composition`` metric's history to its sources' latest interval change.

    Prevents pre-edit buckets from mixing into summed series picked by current
    interval; leaves ``sql``/``fact`` metrics unchanged.
    """
    if grid.scan_config_id is None or grid.interval is None:
        return history_from
    source_ids = _metric_source_config_ids(
        session,
        metric_definition_id=metric_definition_id,
        grid=grid,
        history_from=history_from,
        time_to=time_to,
    )
    if not source_ids:
        return history_from
    changed = session.execute(
        select(ScanConfig.interval_changed_at).where(
            ScanConfig.id.in_(source_ids),
            ScanConfig.interval_changed_at.is_not(None),
        )
    ).scalars()
    starts = [floor_to_bucket(to_utc(at), grid.interval) for at in changed if at is not None]
    return max([to_utc(history_from), *starts])


def _scope_switches(
    project_settings: ProjectAnomalySettings, *, events: bool
) -> tuple[tuple[str, bool], ...]:
    """Each scan scope type with whether it is scored; ``events`` differs by pass."""
    return (
        (SCOPE_PROJECT_TOTAL, project_settings.detect_project_total),
        (SCOPE_EVENT_TYPE, project_settings.detect_event_types),
        (SCOPE_EVENT, events),
    )


def _recalculate_metric_anomalies(
    session: Session,
    config: ScanConfig,
    *,
    evaluation_start: datetime,
    evaluation_end: datetime,
    covered_buckets: set[datetime] | None = None,
    settling_delay: timedelta = NO_INGESTION_SETTLING,
    hold_drops: bool = False,
    held: list[int] | None = None,
    catalog_metrics: bool = True,
) -> int:
    """Re-score this scan's volume scopes, then the project's catalog metrics.

    ``catalog_metrics=False`` leaves ``metric`` scopes (including off-toggle
    purges) untouched for demo runtime ticks.
    """
    # Entry boundary: a replay, a conformance harness or a test may hand in a
    # naive window and a hand-built naive coverage set. Stamp both once here.
    evaluation_start, evaluation_end = _canonical_window(evaluation_start, evaluation_end)
    covered_buckets = _canonical_covered(covered_buckets)
    lock_project_anomalies(session, config.project_id)
    project_settings = _get_project_anomaly_settings(session, config.project_id)
    if project_settings is None or not project_settings.anomaly_detection_enabled:
        session.execute(delete(MetricAnomaly).where(MetricAnomaly.scan_config_id == config.id))
        session.execute(delete(MetricBaseline).where(MetricBaseline.scan_config_id == config.id))
        if catalog_metrics:
            _purge_project_metric_anomalies(session, config)
        session.flush()
        return 0

    if not config.interval:
        return 0

    _age_out_config_anomalies(session, MetricAnomaly, config.id)
    _age_out_config_anomalies(session, MetricBaseline, config.id)

    interval_spec = get_interval(config.interval)
    settings = _build_anomaly_settings(project_settings)
    overrides = _load_scope_overrides(
        session,
        project_id=config.project_id,
        scan_config_id=config.id,
    )
    # Buckets at the head of the window that the warehouse may still be filling.
    # They stay in the loaded series (so baselines are complete) but no anomaly
    # is emitted for them until a later scan re-evaluates them.
    settling_buckets = settling_buckets_for(interval_spec.delta, settling_delay)
    # History depth is driven by the baseline/min-history buckets, which no
    # override touches, so one window serves every scope.
    history_from = volume_history_from(
        config, settings, interval=interval_spec.delta, evaluation_start=evaluation_start
    )
    anomalies_detected = 0

    for scope_type, enabled in _scope_switches(
        project_settings, events=events_are_scored(project_settings)
    ):
        if not enabled:
            stored: tuple[type[MetricAnomaly] | type[MetricBaseline], ...] = (
                MetricAnomaly,
                MetricBaseline,
            )
            for model in stored:
                delete_window(
                    session,
                    model,
                    evaluation_start,
                    evaluation_end,
                    model.scan_config_id == config.id,
                    model.scope_type == scope_type,
                )
            continue

        # The project total sums across event types, so no per-row MAX bounds it.
        max_counts: dict[str, float] | None = None
        scope_refs = [str(config.id)]
        if scope_type != SCOPE_PROJECT_TOTAL:
            max_counts = {
                str(scope_id): max_count
                for scope_id, max_count in _scope_max_counts(
                    session,
                    scan_config_id=config.id,
                    scope_type=scope_type,
                    history_from=history_from,
                    time_to=evaluation_end,
                ).items()
            }
            scope_refs = sorted(
                str(scope_id)
                for scope_id in _collect_scope_ids(
                    session,
                    scan_config_id=config.id,
                    history_from=history_from,
                    evaluation_start=evaluation_start,
                    evaluation_end=evaluation_end,
                    scope_type=scope_type,
                )
            )
        for batch in batched(scope_refs, _SERIES_BATCH, strict=False):
            # A provably silent scope loads nothing and scores empty; the replace
            # below still runs for it, so its stale window rows age out.
            audible = [
                ref
                for ref in batch
                if max_counts is None
                or not is_provably_silent(
                    max_counts.get(ref, 0.0),
                    _scope_settings(settings, overrides, scope_type, ref).min_expected_count,
                )
            ]
            series = (
                _load_scope_points(
                    session,
                    scan_config_id=config.id,
                    scope_type=scope_type,
                    scope_refs=audible,
                    history_from=history_from,
                    time_to=evaluation_end,
                )
                if audible
                else {}
            )
            for scope_ref in batch:
                score = score_volume_scope(
                    session,
                    scan_config_id=config.id,
                    scope_type=scope_type,
                    scope_ref=scope_ref,
                    settings=settings,
                    overrides=overrides,
                    interval=interval_spec.delta,
                    history_from=history_from,
                    evaluation_start=evaluation_start,
                    evaluation_end=evaluation_end,
                    covered_buckets=covered_buckets,
                    settling_buckets=settling_buckets,
                    max_count=None if max_counts is None else max_counts.get(scope_ref, 0.0),
                    points=series.get(scope_ref, []),
                )
                event_id, event_type_id = _stored_scope_ids(scope_type, scope_ref)
                anomalies_detected += _replace_scope_anomalies(
                    session,
                    scan_config_id=config.id,
                    scope_type=scope_type,
                    scope_ref=scope_ref,
                    evaluation_start=evaluation_start,
                    evaluation_end=evaluation_end,
                    event_id=event_id,
                    event_type_id=event_type_id,
                    anomalies=score.result.anomalies,
                    timings=score.timings,
                    hold_drops=hold_drops,
                    held=held,
                    suppressed_ranges=score.result.suppressed_ranges,
                    baselines=score.result.baselines,
                )

    if catalog_metrics and project_settings.detect_metrics:
        anomalies_detected += _recalculate_project_metric_anomalies(
            session,
            config,
            settings=settings,
            overrides=overrides,
            evaluation_start=evaluation_start,
            evaluation_end=evaluation_end,
            scan_covered_buckets=covered_buckets,
            settling_delay=settling_delay,
            hold_drops=hold_drops,
            held=held,
        )
    elif catalog_metrics:
        _purge_disabled_metric_scope(
            session,
            config,
            evaluation_start=evaluation_start,
            evaluation_end=evaluation_end,
        )

    session.flush()
    # Tag rows inside planned event windows before dispatch reads them so
    # planned spikes never trigger alerts.
    retag_planned_anomalies(session, config.project_id)
    return anomalies_detected


# A platform-parity ratio needs a genuine two-platform history before the
# comparison says anything. Five non-zero buckets is deliberately low: it clears
# platform-exclusive events (whose ratio is zero almost everywhere) without
# muting a real platform that merely has quiet hours.
_PARITY_MIN_NONZERO_BUCKETS = 5


def _recalculate_platform_parity_anomalies(
    session: Session,
    config: ScanConfig,
    *,
    project_settings: ProjectAnomalySettings,
    settings: AnomalyDetectionSettings,
    evaluation_start: datetime,
    evaluation_end: datetime,
    covered_buckets: set[datetime] | None = None,
    settling_delay: timedelta = NO_INGESTION_SETTLING,
) -> int:
    # Entry boundary; see ``_recalculate_metric_anomalies``.
    evaluation_start, evaluation_end = _canonical_window(evaluation_start, evaluation_end)
    covered_buckets = _canonical_covered(covered_buckets)
    platform_column = config.platform_column
    if (
        not platform_column
        or not config.interval
        or not project_settings.detect_platform_breakdowns
    ):
        session.execute(
            delete(MetricBreakdownAnomaly).where(
                MetricBreakdownAnomaly.scan_config_id == config.id,
                MetricBreakdownAnomaly.kind == MetricBreakdownAnomalyKind.parity,
            )
        )
        return 0

    session.execute(
        delete(MetricBreakdownAnomaly).where(
            MetricBreakdownAnomaly.scan_config_id == config.id,
            MetricBreakdownAnomaly.kind == MetricBreakdownAnomalyKind.parity,
            MetricBreakdownAnomaly.breakdown_column != platform_column,
        )
    )

    interval_spec = get_interval(config.interval)
    ratio_settings = replace(settings, min_expected_count=0)
    settling_buckets = settling_buckets_for(interval_spec.delta, settling_delay)
    history_from = evaluation_start - interval_spec.delta * required_history_buckets(
        interval_spec.delta, ratio_settings
    )
    history_from = _current_grid_history_from(config, history_from)
    detected = 0

    for scope_type, enabled in _scope_switches(
        project_settings, events=project_settings.detect_events
    ):
        # The breakdown pass has cleared a disabled scope's window, both kinds.
        if not enabled:
            continue

        keys = _breakdown_keys(
            session,
            config,
            scope_type,
            history_from=history_from,
            evaluation_start=evaluation_start,
            evaluation_end=evaluation_end,
            kind=MetricBreakdownAnomalyKind.parity,
            breakdown_column=platform_column,
        )
        for batch in batched(keys, _SERIES_BATCH, strict=False):
            totals = _load_scope_points(
                session,
                scan_config_id=config.id,
                scope_type=scope_type,
                scope_refs=sorted({key[0] for key in batch}),
                history_from=history_from,
                time_to=evaluation_end,
            )
            series = _load_breakdown_scope_points(
                session,
                scan_config_id=config.id,
                scope_type=scope_type,
                keys=batch,
                history_from=history_from,
                time_to=evaluation_end,
            )
            for key in batch:
                scope_ref, column, value, is_other = key
                event_id, event_type_id = _stored_scope_ids(scope_type, scope_ref)
                points = _platform_ratio_points(
                    series.get(key, []), totals.get(scope_ref, []), covered_buckets
                )
                # Skip platform-exclusive events: parity runs at
                # min_expected_count=0, so occasional emissions on another
                # platform would otherwise flag against a near-zero baseline.
                if sum(1 for point in points if point.count) < _PARITY_MIN_NONZERO_BUCKETS:
                    continue
                detected += _replace_scope_breakdown_anomalies(
                    session,
                    scan_config_id=config.id,
                    scope_type=scope_type,
                    scope_ref=scope_ref,
                    breakdown_column=column,
                    breakdown_value=value,
                    is_other=is_other,
                    evaluation_start=evaluation_start,
                    evaluation_end=evaluation_end,
                    event_id=event_id,
                    event_type_id=event_type_id,
                    # No ``suppressed_ranges`` to thread: a parity ratio is
                    # fractional, so ``fill_gaps=False`` and ``detect_anomalies``
                    # returns before ``_collapse_outage_runs`` ever runs. This lane
                    # can only ever hand back an empty tuple.
                    anomalies=detect_anomalies(
                        points,
                        interval=interval_spec.delta,
                        evaluation_start=evaluation_start,
                        evaluation_end=evaluation_end,
                        settings=ratio_settings,
                        fill_gaps=False,
                        settling_buckets=settling_buckets,
                    ).anomalies,
                    kind=MetricBreakdownAnomalyKind.parity,
                )
    return detected


def _recalculate_metric_breakdown_anomalies(
    session: Session,
    config: ScanConfig,
    *,
    evaluation_start: datetime,
    evaluation_end: datetime,
    covered_buckets: set[datetime] | None = None,
    settling_delay: timedelta = NO_INGESTION_SETTLING,
    hold_drops: bool = False,
    held: list[int] | None = None,
) -> int:
    # Entry boundary; see ``_recalculate_metric_anomalies``.
    evaluation_start, evaluation_end = _canonical_window(evaluation_start, evaluation_end)
    covered_buckets = _canonical_covered(covered_buckets)
    project_settings = _get_project_anomaly_settings(session, config.project_id)
    if project_settings is None or not project_settings.anomaly_detection_enabled:
        session.execute(
            delete(MetricBreakdownAnomaly).where(MetricBreakdownAnomaly.scan_config_id == config.id)
        )
        session.flush()
        return 0

    # The platform column is a breakdown only while its series are scored;
    # otherwise its stored rows (both kinds) are cleared and its keys skipped.
    unscored_platform = (
        None if project_settings.detect_platform_breakdowns else config.platform_column
    )
    if not config.interval or (
        not config.metric_breakdown_columns
        and (not config.platform_column or unscored_platform)
        and not _project_has_event_breakdown_columns(session, config.project_id)
    ):
        session.execute(
            delete(MetricBreakdownAnomaly).where(MetricBreakdownAnomaly.scan_config_id == config.id)
        )
        session.flush()
        return 0

    _age_out_config_anomalies(session, MetricBreakdownAnomaly, config.id)
    if unscored_platform:
        session.execute(
            delete(MetricBreakdownAnomaly).where(
                MetricBreakdownAnomaly.scan_config_id == config.id,
                MetricBreakdownAnomaly.breakdown_column == unscored_platform,
            )
        )

    interval_spec = get_interval(config.interval)
    settings = _build_anomaly_settings(project_settings)
    settling_buckets = settling_buckets_for(interval_spec.delta, settling_delay)
    app_version_column = config.app_version_column
    if app_version_column:
        # App-version series are not scored for volume: clear any volume markers.
        # Keep parity rows (platform-only) and the raw breakdown metrics used by
        # adoption charts and the dedicated release-regression detector.
        session.execute(
            delete(MetricBreakdownAnomaly).where(
                MetricBreakdownAnomaly.scan_config_id == config.id,
                MetricBreakdownAnomaly.breakdown_column == app_version_column,
                MetricBreakdownAnomaly.kind == MetricBreakdownAnomalyKind.volume,
            )
        )
    history_from = evaluation_start - interval_spec.delta * required_history_buckets(
        interval_spec.delta, settings
    )
    history_from = _current_grid_history_from(config, history_from)
    anomalies_detected = 0

    for scope_type, enabled in _scope_switches(
        project_settings, events=project_settings.detect_events
    ):
        if not enabled:
            delete_window(
                session,
                MetricBreakdownAnomaly,
                evaluation_start,
                evaluation_end,
                MetricBreakdownAnomaly.scan_config_id == config.id,
                MetricBreakdownAnomaly.scope_type == scope_type,
            )
            continue

        # The project total sums across event types, so no per-row MAX bounds it.
        max_counts = (
            None
            if scope_type == SCOPE_PROJECT_TOTAL
            else _breakdown_scope_max_counts(
                session,
                scan_config_id=config.id,
                scope_type=scope_type,
                history_from=history_from,
                time_to=evaluation_end,
            )
        )
        keys = _breakdown_keys(
            session,
            config,
            scope_type,
            history_from=history_from,
            evaluation_start=evaluation_start,
            evaluation_end=evaluation_end,
            app_version_column=app_version_column,
            unscored_column=unscored_platform,
        )
        for batch in batched(keys, _SERIES_BATCH, strict=False):
            # A provably silent series loads nothing and is replaced with no
            # anomalies, so its stale window rows age out.
            audible = [
                key
                for key in batch
                if max_counts is None
                or not is_provably_silent(max_counts.get(key, 0.0), settings.min_expected_count)
            ]
            series = (
                _load_breakdown_scope_points(
                    session,
                    scan_config_id=config.id,
                    scope_type=scope_type,
                    keys=audible,
                    history_from=history_from,
                    time_to=evaluation_end,
                )
                if audible
                else {}
            )
            for key in batch:
                scope_ref, column, value, is_other = key
                result = detect_anomalies(
                    series.get(key, []),
                    interval=interval_spec.delta,
                    evaluation_start=evaluation_start,
                    evaluation_end=evaluation_end,
                    settings=settings,
                    covered_buckets=covered_buckets,
                    settling_buckets=settling_buckets,
                )
                event_id, event_type_id = _stored_scope_ids(scope_type, scope_ref)
                anomalies_detected += _replace_scope_breakdown_anomalies(
                    session,
                    scan_config_id=config.id,
                    scope_type=scope_type,
                    scope_ref=scope_ref,
                    breakdown_column=column,
                    breakdown_value=value,
                    is_other=is_other,
                    evaluation_start=evaluation_start,
                    evaluation_end=evaluation_end,
                    event_id=event_id,
                    event_type_id=event_type_id,
                    anomalies=result.anomalies,
                    hold_drops=hold_drops,
                    held=held,
                    suppressed_ranges=result.suppressed_ranges,
                )

    anomalies_detected += _recalculate_platform_parity_anomalies(
        session,
        config,
        project_settings=project_settings,
        settings=settings,
        evaluation_start=evaluation_start,
        evaluation_end=evaluation_end,
        covered_buckets=covered_buckets,
        settling_delay=settling_delay,
    )

    session.flush()
    return anomalies_detected
