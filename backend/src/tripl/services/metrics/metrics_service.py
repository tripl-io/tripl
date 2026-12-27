"""Service for querying event metrics and anomaly signals from PostgreSQL."""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import TypedDict

from fastapi import HTTPException
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from tripl.core.analyzers.anomaly_detector import (
    SCOPE_EVENT,
    SCOPE_EVENT_TYPE,
    SCOPE_PROJECT_TOTAL,
    SeriesPoint,
    expand_series,
    forecast_next_buckets,
)
from tripl.core.analyzers.version_activation import (
    DEFAULT_ACTIVE_SHARE_MIN,
    compile_prerelease_pattern,
    resolve_share_min,
)
from tripl.core.collection_schedule import (
    load_collection_progress,
    scan_config_collection_schedule,
)
from tripl.core.intervals import get_interval
from tripl.models.anomaly_scope_override import AnomalyScopeOverride
from tripl.models.domain_enums import MetricBreakdownAnomalyKind
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.event_tag import EventTag
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_baseline import MetricBaseline
from tripl.models.metric_breakdown_anomaly import MetricBreakdownAnomaly
from tripl.models.plan_branch import BranchKind, PlanBranch
from tripl.models.project_anomaly_settings import (
    DEFAULT_SIGMA_THRESHOLD,
    ProjectAnomalySettings,
)
from tripl.models.release_regression import ReleaseComparability, ReleaseRegression
from tripl.models.scan_config import ScanConfig
from tripl.schemas.event_metric import (
    AppVersionAdoptionResponse,
    AppVersionInfo,
    AppVersionMetricSeries,
    AppVersionSeriesResponse,
    BreakdownTimelinePoint,
    EventMetricBreakdownSeries,
    EventMetricBreakdownsResponse,
    EventMetricPoint,
    EventMetricsResponse,
    EventWindowMetricsResponse,
    ForecastPoint,
    MetricSignalResponse,
    OverviewKpiSeriesResponse,
    PlatformParityAnomaly,
    PlatformPresenceResponse,
    PlatformPresenceRow,
    ReleaseComparabilityItem,
    ReleaseRegressionItem,
    ReleaseRegressionsResponse,
    TopEventResponse,
    UnflaggedReason,
)
from tripl.semver import order_versions
from tripl.services.metrics.version_rollup import rollup_versions
from tripl.services.plan.branch_counterparts import main_counterparts, metrics_row_for
from tripl.services.plan.plan_branch_lookup import ensure_main_branch_id, resolve_branch_id
from tripl.services.projects.project_lookup import resolve_project
from tripl.services.signals import anomaly_attribution_service, signal_verdict_service
from tripl.services.signals.monitoring_utils import (
    classify_signal_state,
    latest_bucket_by_scan,
    recent_signal_window_from_hours,
    scan_interval_to_timedelta,
    scan_liveness_cutoff,
)


async def _resolve_event(
    session: AsyncSession,
    project_id: uuid.UUID,
    event_id: uuid.UUID,
) -> Event:
    event = await session.get(Event, event_id)
    if event is None or event.project_id != project_id:
        raise HTTPException(404, "Event not found")
    # A branch copy has no metrics of its own; its main twin has them all.
    return await metrics_row_for(session, project_id=project_id, event=event)


async def _resolve_event_type(
    session: AsyncSession,
    project_id: uuid.UUID,
    event_type_id: uuid.UUID,
) -> EventType:
    event_type = await session.get(EventType, event_type_id)
    if event_type is None or event_type.project_id != project_id:
        raise HTTPException(404, "Event type not found")
    return event_type


async def _resolve_scan_config(
    session: AsyncSession,
    project_id: uuid.UUID,
    scan_config_id: uuid.UUID,
) -> ScanConfig:
    config = await session.get(ScanConfig, scan_config_id)
    if config is None or config.project_id != project_id:
        raise HTTPException(404, "Scan config not found")
    return config


async def _get_scan_config_interval(
    session: AsyncSession,
    scan_config_id: uuid.UUID | None,
) -> str | None:
    if scan_config_id is None:
        return None
    result = await session.execute(
        select(ScanConfig.interval).where(ScanConfig.id == scan_config_id)
    )
    return result.scalar_one_or_none()


async def _get_project_sigma_threshold(
    session: AsyncSession,
    project_id: uuid.UUID,
) -> float:
    """Return the project's anomaly sigma threshold, or the system default when unset.

    The detector scores with the same ``ProjectAnomalySettings`` column
    (``worker.tasks.metrics.detect._build_anomaly_settings``), so chart bands match detection. Do
    not read ``ScanConfig.sigma_threshold``: no API writes it and the detector ignores it.
    """
    result = await session.execute(
        select(ProjectAnomalySettings.sigma_threshold).where(
            ProjectAnomalySettings.project_id == project_id
        )
    )
    return result.scalar_one_or_none() or DEFAULT_SIGMA_THRESHOLD


async def _apply_scope_sigma_override(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    scan_config_id: uuid.UUID | None,
    scope_type: str,
    scope_ref: str,
    fallback: float,
) -> float:
    """Return the sigma multiplier for one scope, honoring its override or ``fallback``.

    Matches ``worker.tasks.metrics.detect`` (scope override, then project
    setting) so tightened scopes draw bands matching their flag rule.
    """
    override = await session.scalar(
        select(AnomalyScopeOverride.sigma_threshold).where(
            AnomalyScopeOverride.project_id == project_id,
            AnomalyScopeOverride.scan_config_id.is_(None)
            if scan_config_id is None
            else AnomalyScopeOverride.scan_config_id == scan_config_id,
            AnomalyScopeOverride.scope_type == scope_type,
            AnomalyScopeOverride.scope_ref == scope_ref,
        )
    )
    return float(override) if override is not None else fallback


async def _get_project_recent_signal_window(
    session: AsyncSession,
    project_id: uuid.UUID,
) -> timedelta | None:
    """Return the project's configured open-signal window, or ``None`` for default 24h.

    Callers should load this once per request and pass it down, not per signal.
    """
    hours = (
        await session.execute(
            select(ProjectAnomalySettings.recent_signal_window_hours).where(
                ProjectAnomalySettings.project_id == project_id
            )
        )
    ).scalar_one_or_none()
    return recent_signal_window_from_hours(hours)


async def _get_project_recent_signal_windows(
    session: AsyncSession,
    project_ids: list[uuid.UUID],
) -> dict[uuid.UUID, timedelta]:
    """Batched sibling of :func:`_get_project_recent_signal_window` for N projects.

    Projects without a settings row are simply absent from the mapping, so a
    ``.get(project_id)`` lookup yields ``None`` and the default window.
    """
    if not project_ids:
        return {}
    rows = (
        await session.execute(
            select(
                ProjectAnomalySettings.project_id,
                ProjectAnomalySettings.recent_signal_window_hours,
            ).where(ProjectAnomalySettings.project_id.in_(project_ids))
        )
    ).all()
    windows: dict[uuid.UUID, timedelta] = {}
    for project_id, hours in rows:
        window = recent_signal_window_from_hours(hours)
        if window is not None:
            windows[project_id] = window
    return windows


async def _get_default_scan_config(
    session: AsyncSession,
    project_id: uuid.UUID,
) -> ScanConfig | None:
    """Return the project's default scheduled scan config for volume charts.

    Orders by ``created_at DESC, id DESC`` (never ``updated_at``, which changes
    on renames and would shift Overview/Events charts; ``id`` breaks ties).
    """
    result = await session.execute(
        select(ScanConfig)
        .where(
            ScanConfig.project_id == project_id,
            ScanConfig.interval.isnot(None),
            ScanConfig.time_column.isnot(None),
        )
        .order_by(ScanConfig.created_at.desc(), ScanConfig.id.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def _get_default_scan_config_id(
    session: AsyncSession,
    project_id: uuid.UUID,
) -> uuid.UUID | None:
    config = await _get_default_scan_config(session, project_id)
    return config.id if config is not None else None


async def _resolve_scope_scan_config_id(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    event_id: uuid.UUID | None = None,
    event_type_id: uuid.UUID | None = None,
) -> uuid.UUID | None:
    metric_query = (
        select(EventMetric.scan_config_id, EventMetric.bucket)
        .join(ScanConfig, ScanConfig.id == EventMetric.scan_config_id)
        .where(ScanConfig.project_id == project_id)
    )
    anomaly_query = (
        select(MetricAnomaly.scan_config_id, MetricAnomaly.bucket)
        .join(ScanConfig, ScanConfig.id == MetricAnomaly.scan_config_id)
        .where(ScanConfig.project_id == project_id)
    )

    if event_id is not None:
        metric_query = metric_query.where(EventMetric.event_id == event_id)
        anomaly_query = anomaly_query.where(MetricAnomaly.event_id == event_id)
    elif event_type_id is not None:
        metric_query = metric_query.where(
            EventMetric.event_id.is_(None),
            EventMetric.event_type_id == event_type_id,
        )
        anomaly_query = anomaly_query.where(MetricAnomaly.event_type_id == event_type_id)
    else:
        return await _get_default_scan_config_id(session, project_id)

    metric_row = (
        await session.execute(metric_query.order_by(EventMetric.bucket.desc()).limit(1))
    ).first()
    anomaly_row = (
        await session.execute(anomaly_query.order_by(MetricAnomaly.bucket.desc()).limit(1))
    ).first()

    candidates: list[tuple[uuid.UUID, datetime]] = []
    if metric_row is not None:
        candidates.append((metric_row[0], metric_row[1]))
    if anomaly_row is not None:
        # The inner join on ``ScanConfig`` drops anomalies without a scan config.
        assert anomaly_row[0] is not None
        candidates.append((anomaly_row[0], anomaly_row[1]))
    if not candidates:
        return await _get_default_scan_config_id(session, project_id)

    scan_config_id, _bucket = max(candidates, key=lambda row: row[1])
    return scan_config_id


async def _resolve_events_metrics_scan_config(
    session: AsyncSession,
    project_id: uuid.UUID,
    conditions: list[ColumnElement[bool]],
) -> ScanConfig | None:
    """Select one scan config for Events Dynamics so overlapping scans do not double-count.

    Prefers ``_get_default_scan_config`` when it has rows matching ``conditions``;
    otherwise picks the scan with the newest matching bucket (``created_at DESC,
    id DESC`` tiebreak), falling back to default when no scan has matching rows.
    """
    default = await _get_default_scan_config(session, project_id)

    if default is not None:
        default_row = (
            await session.execute(
                select(EventMetric.bucket)
                .join(Event, EventMetric.event_id == Event.id)
                .where(*conditions, EventMetric.scan_config_id == default.id)
                .limit(1)
            )
        ).first()
        if default_row is not None:
            return default

    owners = (
        select(
            EventMetric.scan_config_id.label("scan_config_id"),
            func.max(EventMetric.bucket).label("last_bucket"),
        )
        .join(Event, EventMetric.event_id == Event.id)
        .where(*conditions)
        .group_by(EventMetric.scan_config_id)
        .subquery()
    )
    result = await session.execute(
        select(ScanConfig)
        .join(owners, ScanConfig.id == owners.c.scan_config_id)
        .order_by(
            owners.c.last_bucket.desc(),
            ScanConfig.created_at.desc(),
            ScanConfig.id.desc(),
        )
        .limit(1)
    )
    # Falling back to the default when nothing matched keeps the empty state
    # honest: "this scan has no volume here", not "no scan is configured".
    return result.scalar_one_or_none() or default


def _scope_metric_filters(
    *,
    scope: str,
    scan_config_id: uuid.UUID,
    scope_ref: str,
) -> list[ColumnElement[bool]]:
    """Which ``event_metrics`` rows belong to one drilldown scope.

    Shared by the series pull and the open-anchor probe below, so the probe can
    never decide "the scope has nothing newer than its anchor" off a different
    set of rows than the chart is drawn from.
    """
    if scope == SCOPE_PROJECT_TOTAL:
        return [
            EventMetric.scan_config_id == scan_config_id,
            EventMetric.event_id.is_(None),
            EventMetric.event_type_id.is_not(None),
        ]
    if scope == SCOPE_EVENT_TYPE:
        return [
            EventMetric.scan_config_id == scan_config_id,
            EventMetric.event_id.is_(None),
            EventMetric.event_type_id == uuid.UUID(scope_ref),
        ]
    return [
        EventMetric.scan_config_id == scan_config_id,
        EventMetric.event_id == uuid.UUID(scope_ref),
    ]


async def _get_metric_rows(
    session: AsyncSession,
    *,
    scope: str,
    scan_config_id: uuid.UUID,
    scope_ref: str,
    time_from: datetime | None,
    time_to: datetime | None,
) -> list[tuple[datetime, int]]:
    scope_filters = _scope_metric_filters(
        scope=scope,
        scan_config_id=scan_config_id,
        scope_ref=scope_ref,
    )
    if scope == SCOPE_PROJECT_TOTAL:
        query = (
            select(EventMetric.bucket, func.sum(EventMetric.count))
            .where(*scope_filters)
            .group_by(EventMetric.bucket)
            .order_by(EventMetric.bucket)
        )
    else:
        query = (
            select(EventMetric.bucket, EventMetric.count)
            .where(*scope_filters)
            .order_by(EventMetric.bucket)
        )

    if time_from is not None:
        query = query.where(EventMetric.bucket >= time_from)
    if time_to is not None:
        query = query.where(EventMetric.bucket < time_to)

    result = await session.execute(query)
    return [(bucket, int(count)) for bucket, count in result.all()]


async def _get_anomaly_rows(
    session: AsyncSession,
    *,
    scan_config_id: uuid.UUID,
    scope: str,
    scope_ref: str,
    time_from: datetime | None,
    time_to: datetime | None,
) -> list[MetricAnomaly]:
    query = (
        select(MetricAnomaly)
        .where(
            MetricAnomaly.scan_config_id == scan_config_id,
            MetricAnomaly.scope_type == scope,
            MetricAnomaly.scope_ref == scope_ref,
        )
        .order_by(MetricAnomaly.bucket)
    )
    if time_from is not None:
        query = query.where(MetricAnomaly.bucket >= time_from)
    if time_to is not None:
        query = query.where(MetricAnomaly.bucket < time_to)

    result = await session.execute(query)
    return list(result.scalars().all())


# One scored bucket's band: (expected value, floored effective stddev, why a
# bucket outside it was not flagged or None).
_BucketBaseline = tuple[float, float, str | None]


async def _get_baseline_rows(
    session: AsyncSession,
    *,
    scan_config_id: uuid.UUID,
    scope: str,
    scope_ref: str,
    time_from: datetime | None,
    time_to: datetime | None,
) -> dict[datetime, _BucketBaseline]:
    """The per-bucket baselines the detector stored for one scope.

    Keyed by bucket so ``_build_metric_points`` can attach one to every point.
    Buckets scored before baselines were persisted simply have no entry.
    """
    query = select(
        MetricBaseline.bucket,
        MetricBaseline.expected_count,
        MetricBaseline.effective_stddev,
        MetricBaseline.unflagged_reason,
    ).where(
        MetricBaseline.scan_config_id == scan_config_id,
        MetricBaseline.scope_type == scope,
        MetricBaseline.scope_ref == scope_ref,
    )
    if time_from is not None:
        query = query.where(MetricBaseline.bucket >= time_from)
    if time_to is not None:
        query = query.where(MetricBaseline.bucket < time_to)

    result = await session.execute(query)
    return {bucket: (expected, stddev, reason) for bucket, expected, stddev, reason in result.all()}


async def _get_scope_latest_metric_bucket(
    session: AsyncSession,
    *,
    scope: str,
    scan_config_id: uuid.UUID,
    scope_ref: str,
    since: datetime,
    time_to: datetime | None,
) -> datetime | None:
    """Return the newest stored bucket for ``scope`` at or after ``since``.

    Always bound this read: ``event_metrics`` is the largest table, and tests
    reject an unbounded query on it. The caller passes its anchor bucket as
    ``since`` and only asks whether a newer one exists, so older rows do not matter.
    """
    filters = _scope_metric_filters(
        scope=scope,
        scan_config_id=scan_config_id,
        scope_ref=scope_ref,
    )
    query = select(func.max(EventMetric.bucket)).where(*filters, EventMetric.bucket >= since)
    if time_to is not None:
        query = query.where(EventMetric.bucket < time_to)
    return (await session.execute(query)).scalar_one_or_none()


async def _load_scope_anomalies(
    session: AsyncSession,
    *,
    scope: str,
    scan_config_id: uuid.UUID,
    scope_ref: str,
    time_from: datetime | None,
    time_to: datetime | None,
    interval: str | None,
    recent_window: timedelta | None,
    scan_latest_bucket: datetime | None,
) -> tuple[list[MetricAnomaly], datetime | None]:
    """Load scope anomalies for the range, widening back to an older open anchor.

    Returns ``(anomalies, effective_time_from)`` so metric reads match. When no
    unplanned anomaly is in range, probes the newest earlier anchor and widens
    only if ``classify_signal_state`` (with outage re-checks) still opens it.
    """
    anomalies = await _get_anomaly_rows(
        session,
        scan_config_id=scan_config_id,
        scope=scope,
        scope_ref=scope_ref,
        time_from=time_from,
        time_to=time_to,
    )
    # An unplanned row inside the range is already the scope's newest signal row
    # (the range ends at "now"), so it is the one every other surface classifies:
    # nothing to reach back for, and no extra query is run.
    if _latest_unplanned(anomalies) is not None or time_from is None:
        return anomalies, time_from

    anchor = (
        await session.execute(
            select(MetricAnomaly)
            .where(
                MetricAnomaly.scan_config_id == scan_config_id,
                MetricAnomaly.scope_type == scope,
                MetricAnomaly.scope_ref == scope_ref,
                MetricAnomaly.bucket < time_from,
                MetricAnomaly.planned_event_id.is_(None),
            )
            .order_by(MetricAnomaly.bucket.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if anchor is None:
        return anomalies, time_from

    # Mirrors what ``_build_metric_points`` will produce once the range starts at
    # the anchor: the densified series ends at the newest of the scope's metric
    # buckets and its anomaly buckets, and the anchor is one of the latter.
    stored_latest = await _get_scope_latest_metric_bucket(
        session,
        scope=scope,
        scan_config_id=scan_config_id,
        scope_ref=scope_ref,
        since=anchor.bucket,
        time_to=time_to,
    )
    latest_metric_bucket = (
        max(anchor.bucket, stored_latest) if stored_latest is not None else anchor.bucket
    )
    state = classify_signal_state(
        anomaly_bucket=anchor.bucket,
        latest_metric_bucket=latest_metric_bucket,
        interval=scan_interval_to_timedelta(interval),
        recent_window=recent_window,
        anomaly_actual_count=anchor.actual_count,
        anomaly_expected_count=anchor.expected_count,
        scan_latest_bucket=scan_latest_bucket,
    )
    if state is None:
        return anomalies, time_from

    return (
        await _get_anomaly_rows(
            session,
            scan_config_id=scan_config_id,
            scope=scope,
            scope_ref=scope_ref,
            time_from=anchor.bucket,
            time_to=time_to,
        ),
        anchor.bucket,
    )


def _latest_unplanned(anomalies: list[MetricAnomaly]) -> MetricAnomaly | None:
    """Return the newest unplanned anomaly from ascending-bucket ``anomalies``.

    Planned-event rows render on charts but never open a signal.
    """
    return next(
        (row for row in reversed(anomalies) if _served_planned_event_id(row) is None),
        None,
    )


def _signal_from_anomaly(
    anomaly: MetricAnomaly,
    *,
    state: str,
) -> MetricSignalResponse:
    """Build a ``MetricSignalResponse`` from a stored anomaly.

    Uses ``_served_stddev`` (floored effective stddev) so signal cards match
    chart bands.
    """
    return MetricSignalResponse(
        scan_config_id=anomaly.scan_config_id,
        scope_type=anomaly.scope_type,
        scope_ref=anomaly.scope_ref,
        state=state,
        event_id=anomaly.event_id,
        event_type_id=anomaly.event_type_id,
        bucket=anomaly.bucket,
        actual_count=anomaly.actual_count,
        expected_count=anomaly.expected_count,
        stddev=_served_stddev(anomaly),
        z_score=anomaly.z_score,
        direction=anomaly.direction,
        detected_at=anomaly.created_at,
        anomaly_id=getattr(anomaly, "id", None),
    )


def _served_stddev(anomaly: MetricAnomaly | MetricBreakdownAnomaly) -> float:
    """Return the stddev the chart band is drawn from.

    This is the floored ``effective_stddev`` from the z-score denominator, so
    ``expected ± k * stddev`` matches the detector's flag decision. Falls back to ``stddev`` when
    ``effective_stddev`` is missing or 0, the column default for a row stored without it.
    """
    effective = getattr(anomaly, "effective_stddev", None)
    if effective is None or effective == 0.0:
        return anomaly.stddev
    return float(effective)


def _served_detector_kind(anomaly: MetricAnomaly | MetricBreakdownAnomaly) -> str | None:
    """Return which detector path flagged the bucket.

    ``None`` only for a hand-built object without the attribute: the column is NOT NULL.
    """
    return getattr(anomaly, "detector_kind", None)


def _served_planned_event_id(
    anomaly: MetricAnomaly | MetricBreakdownAnomaly,
) -> uuid.UUID | None:
    """Return the planned event that expected this bucket; breakdown rows carry none."""
    return getattr(anomaly, "planned_event_id", None)


class _BaselineFields(TypedDict):
    baseline_expected: float | None
    baseline_stddev: float | None
    unflagged_reason: UnflaggedReason | None


def _served_unflagged_reason(reason: str | None) -> UnflaggedReason | None:
    """The stored reason when it is one this build knows, else None.

    A value written by a newer build is dropped rather than failing the whole
    series response.
    """
    if reason == "sparse_low":
        return "sparse_low"
    if reason == "usual_burst":
        return "usual_burst"
    return None


def _baseline_fields(baseline: _BucketBaseline | None) -> _BaselineFields:
    """``EventMetricPoint`` baseline fields for one bucket, NULL when unscored."""
    if baseline is None:
        return {"baseline_expected": None, "baseline_stddev": None, "unflagged_reason": None}
    expected, stddev, reason = baseline
    return {
        "baseline_expected": expected,
        "baseline_stddev": stddev,
        "unflagged_reason": _served_unflagged_reason(reason),
    }


def _build_metric_points(
    *,
    interval: str | None,
    metric_rows: list[tuple[datetime, int]],
    anomalies: list[MetricAnomaly] | list[MetricBreakdownAnomaly],
    baselines: dict[datetime, _BucketBaseline] | None = None,
) -> list[EventMetricPoint]:
    counts_by_bucket = {bucket: count for bucket, count in metric_rows}
    anomalies_by_bucket = {anomaly.bucket: anomaly for anomaly in anomalies}
    # Attached to the points the series already has; a baseline never adds a
    # bucket of its own.
    baselines_by_bucket = baselines or {}

    for anomaly in anomalies:
        # Event-scope actuals are whole counts stored in a float column; round
        # keeps the int-typed volume series exact (catalog-metric series render
        # through metric_series_service, not this builder).
        counts_by_bucket.setdefault(anomaly.bucket, round(anomaly.actual_count))

    pairs = sorted(counts_by_bucket.items())
    if interval and pairs:
        delta = get_interval(interval).delta
        expanded = expand_series(
            [SeriesPoint(bucket=bucket, count=count) for bucket, count in pairs],
            interval=delta,
            end_exclusive=pairs[-1][0] + delta,
        )
        pairs = [(point.bucket, int(point.count)) for point in expanded]

    points: list[EventMetricPoint] = []
    for bucket, count in pairs:
        a = anomalies_by_bucket.get(bucket)
        points.append(
            EventMetricPoint(
                bucket=bucket,
                count=count,
                expected_count=a.expected_count if a else None,
                stddev=_served_stddev(a) if a else None,
                detector_kind=_served_detector_kind(a) if a else None,
                is_anomaly=a is not None,
                anomaly_direction=a.direction if a else None,
                z_score=a.z_score if a else None,
                planned_event_id=_served_planned_event_id(a) if a else None,
                **_baseline_fields(baselines_by_bucket.get(bucket)),
            )
        )
    return points


# Longest densified series that a request fits a forecast on. The robust fit is
# cheap at 168 points (7d hourly) but takes over a second of CPU at 720 (MSTL).
# The UI draws the tail only at the scan's own interval. The default granularities
# stay under the cap there, and so does a 6h scan over 90 days (360 points).
# A reader who pins the native granularity of a finer scan (7d at 15m, 30d at 1h)
# gets no tail. Raising the cap needs a cached or precomputed fit.
_FORECAST_MAX_POINTS = 400


def _forecast_from_points(
    *,
    data: list[EventMetricPoint],
    interval: str | None,
) -> list[ForecastPoint]:
    """Compute a one-step forecast from the densified chart series.

    Returns ``[]`` if the series is too short for STL/MSTL or exceeds
    ``_FORECAST_MAX_POINTS``. CPU-bound; async callers must go through
    ``_forecast_off_event_loop``.
    """
    if not data or not interval or len(data) > _FORECAST_MAX_POINTS:
        return []
    delta = get_interval(interval).delta
    series_points = [SeriesPoint(bucket=point.bucket, count=point.count) for point in data]
    forecasted = forecast_next_buckets(series_points, interval=delta, horizon=1)
    return [
        ForecastPoint(
            bucket=point.bucket,
            expected_count=point.expected_count,
            stddev=point.stddev,
        )
        for point in forecasted
    ]


async def _forecast_off_event_loop(
    *,
    data: list[EventMetricPoint],
    interval: str | None,
) -> list[ForecastPoint]:
    """Run ``_forecast_from_points`` in a worker thread to avoid blocking the loop.

    Checks empty/over-cap exits first so trivial cases avoid a thread hop.
    """
    if not data or not interval or len(data) > _FORECAST_MAX_POINTS:
        return []
    return await asyncio.to_thread(_forecast_from_points, data=data, interval=interval)


async def _get_scan_latest_buckets(
    session: AsyncSession,
    scan_config_ids: set[uuid.UUID],
    *,
    since: datetime,
) -> dict[uuid.UUID, datetime]:
    """Return the newest collected bucket per scan across all scopes (liveness probe).

    Reads every scope, because a silent scope stores no rows and cannot prove that its collector is
    alive. ``since`` keeps the query off the full ``event_metrics`` history. The caller must pass
    ``scan_liveness_cutoff``: a later bound would report a live collector as stopped.
    """
    if not scan_config_ids:
        return {}
    rows = await session.execute(
        select(EventMetric.scan_config_id, func.max(EventMetric.bucket))
        .where(
            EventMetric.scan_config_id.in_(scan_config_ids),
            EventMetric.bucket >= since,
        )
        .group_by(EventMetric.scan_config_id)
    )
    return latest_bucket_by_scan((scan_config_id, bucket) for scan_config_id, bucket in rows.all())


async def _get_scan_latest_bucket(
    session: AsyncSession,
    scan_config_id: uuid.UUID | None,
    *,
    interval: str | None,
    recent_window: timedelta | None,
) -> datetime | None:
    if scan_config_id is None:
        return None
    buckets = await _get_scan_latest_buckets(
        session,
        {scan_config_id},
        since=scan_liveness_cutoff(interval=interval, recent_window=recent_window),
    )
    return buckets.get(scan_config_id)


async def _get_collection_timing(
    session: AsyncSession,
    scan_config_id: uuid.UUID,
    *,
    interval: str | None,
    scan_latest_bucket: datetime | None,
) -> tuple[datetime | None, datetime | None]:
    """Return ``(last_collected_at, next_collection_at)`` by the scheduler's own rule.

    ``scan_latest_bucket`` is ``None`` when the newest bucket is older than
    ``scan_liveness_cutoff``. That cutoff is at least three intervals back, and a bucket that old
    never delays the next run. The next run is ``None`` without an interval or a ``time_column``.
    """
    last_collected_at, watermark = await load_collection_progress(session, scan_config_id)
    delta = scan_interval_to_timedelta(interval)
    if delta is None:
        return last_collected_at, None
    # The dispatcher collects only a config with an interval AND a time column,
    # as ``scan_config_service._metrics_schedule`` says on the scan page — so a
    # config without one has no next collection here either.
    time_column = await session.scalar(
        select(ScanConfig.time_column).where(ScanConfig.id == scan_config_id)
    )
    if not time_column:
        return last_collected_at, None
    next_collection_at, _due = scan_config_collection_schedule(
        last_bucket=scan_latest_bucket,
        watermark=watermark,
        delta=delta,
        now=datetime.now(UTC),
    )
    return last_collected_at, next_collection_at


async def _build_metrics_response(
    *,
    scope: str,
    scan_config_id: uuid.UUID | None,
    interval: str | None,
    metric_rows: list[tuple[datetime, int]],
    anomalies: list[MetricAnomaly],
    baselines: dict[datetime, _BucketBaseline] | None = None,
    event_id: uuid.UUID | None = None,
    event_type_id: uuid.UUID | None = None,
    scan_config_name: str | None = None,
    sigma_threshold: float = DEFAULT_SIGMA_THRESHOLD,
    recent_window: timedelta | None = None,
    scan_latest_bucket: datetime | None = None,
    collection_timing: tuple[datetime | None, datetime | None] = (None, None),
) -> EventMetricsResponse:
    """Shape one drilldown response. Async ONLY because of the forecast fit,
    which ``_forecast_off_event_loop`` hands to a worker thread; callers that
    need only the points should call ``_build_metric_points``."""
    data = _build_metric_points(
        interval=interval,
        metric_rows=metric_rows,
        anomalies=anomalies,
        baselines=baselines,
    )
    latest_signal = None
    latest_anomaly = _latest_unplanned(anomalies)
    if latest_anomaly is not None:
        # The series ``data`` draws also reaches to planned anomaly buckets,
        # which the signal lists never count as the scope's head.
        latest_metric_bucket = (
            max([latest_anomaly.bucket, *(bucket for bucket, _count in metric_rows)])
            if data
            else None
        )
        state = classify_signal_state(
            anomaly_bucket=latest_anomaly.bucket,
            latest_metric_bucket=latest_metric_bucket,
            # Without the grid, a coarse series is judged against a bare 24h
            # window narrower than one of its own buckets, and closes.
            interval=scan_interval_to_timedelta(interval),
            recent_window=recent_window,
            # Pass counts and ``scan_latest_bucket`` so ongoing count-shaped
            # outages classify open here just as they do on the Anomalies list.
            anomaly_actual_count=latest_anomaly.actual_count,
            anomaly_expected_count=latest_anomaly.expected_count,
            scan_latest_bucket=scan_latest_bucket,
        )
        if state is not None:
            latest_signal = _signal_from_anomaly(latest_anomaly, state=state)

    forecast = await _forecast_off_event_loop(data=data, interval=interval)

    return EventMetricsResponse(
        scope=scope,
        scan_config_id=scan_config_id,
        scan_config_name=scan_config_name,
        event_id=event_id,
        event_type_id=event_type_id,
        interval=interval,
        latest_signal=latest_signal,
        sigma_threshold=sigma_threshold,
        last_collected_at=collection_timing[0],
        next_collection_at=collection_timing[1],
        data=data,
        forecast=forecast,
    )


async def _scope_drilldown(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    scope: str,
    scope_ref: str,
    config: ScanConfig,
    event_id: uuid.UUID | None = None,
    event_type_id: uuid.UUID | None = None,
    scan_config_name: str | None = None,
    time_from: datetime | None,
    time_to: datetime | None,
) -> EventMetricsResponse:
    """One scope's series on one scan, with its open signal, verdicts and attribution."""
    interval = config.interval
    sigma_threshold = await _apply_scope_sigma_override(
        session,
        project_id=project_id,
        scan_config_id=config.id,
        scope_type=scope,
        scope_ref=scope_ref,
        fallback=await _get_project_sigma_threshold(session, project_id),
    )
    recent_window = await _get_project_recent_signal_window(session, project_id)
    scan_latest_bucket = await _get_scan_latest_bucket(
        session, config.id, interval=interval, recent_window=recent_window
    )
    anomalies, effective_time_from = await _load_scope_anomalies(
        session,
        scope=scope,
        scan_config_id=config.id,
        scope_ref=scope_ref,
        time_from=time_from,
        time_to=time_to,
        interval=interval,
        recent_window=recent_window,
        scan_latest_bucket=scan_latest_bucket,
    )
    metric_rows = await _get_metric_rows(
        session,
        scope=scope,
        scan_config_id=config.id,
        scope_ref=scope_ref,
        time_from=effective_time_from,
        time_to=time_to,
    )
    baselines = await _get_baseline_rows(
        session,
        scan_config_id=config.id,
        scope=scope,
        scope_ref=scope_ref,
        time_from=effective_time_from,
        time_to=time_to,
    )
    response = await _build_metrics_response(
        scope=scope,
        scan_config_id=config.id,
        scan_config_name=scan_config_name,
        interval=interval,
        metric_rows=metric_rows,
        anomalies=anomalies,
        baselines=baselines,
        event_id=event_id,
        event_type_id=event_type_id,
        sigma_threshold=sigma_threshold,
        recent_window=recent_window,
        scan_latest_bucket=scan_latest_bucket,
        collection_timing=await _get_collection_timing(
            session, config.id, interval=interval, scan_latest_bucket=scan_latest_bucket
        ),
    )
    response = await signal_verdict_service.with_chart_verdicts(
        session, project_id, response, scope_type=scope, scope_ref=scope_ref
    )
    return await anomaly_attribution_service.with_latest_signal_attribution(
        session, response, project_id=project_id
    )


async def _entity_scan_config(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    event_id: uuid.UUID | None = None,
    event_type_id: uuid.UUID | None = None,
) -> ScanConfig | None:
    scan_config_id = await _resolve_scope_scan_config_id(
        session, project_id, event_id=event_id, event_type_id=event_type_id
    )
    return None if scan_config_id is None else await session.get(ScanConfig, scan_config_id)


async def get_event_metrics(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    time_from: datetime | None = None,
    time_to: datetime | None = None,
) -> EventMetricsResponse:
    project = await resolve_project(session, slug)
    event = await _resolve_event(session, project.id, event_id)
    config = await _entity_scan_config(session, project.id, event_id=event.id)
    if config is None:
        return EventMetricsResponse(scope=SCOPE_EVENT, event_id=event.id, data=[])
    return await _scope_drilldown(
        session,
        project_id=project.id,
        scope=SCOPE_EVENT,
        scope_ref=str(event.id),
        config=config,
        event_id=event.id,
        time_from=time_from,
        time_to=time_to,
    )


async def get_event_metric_breakdowns(
    session: AsyncSession,
    slug: str,
    event_id: uuid.UUID,
    column: str | None = None,
    time_from: datetime | None = None,
    time_to: datetime | None = None,
) -> EventMetricBreakdownsResponse:
    project = await resolve_project(session, slug)
    event = await _resolve_event(session, project.id, event_id)
    scan_config_id = await _resolve_scope_scan_config_id(
        session,
        project.id,
        event_id=event.id,
    )
    event_columns = list(dict.fromkeys(event.metric_breakdown_columns or []))
    if scan_config_id is None:
        if column is not None and column not in event_columns:
            raise HTTPException(400, "Breakdown column is not configured for this event")
        return EventMetricBreakdownsResponse(
            event_id=event.id,
            columns=event_columns,
            selected_column=column if column in event_columns else None,
            series=[],
        )

    config = await session.get(ScanConfig, scan_config_id)
    if config is None or config.project_id != project.id:
        if column is not None and column not in event_columns:
            raise HTTPException(400, "Breakdown column is not configured for this event")
        return EventMetricBreakdownsResponse(
            event_id=event.id,
            columns=event_columns,
            selected_column=column if column in event_columns else None,
            series=[],
        )

    # Include ``config.platform_column`` (collected scan-wide and disallowed in
    # ``metric_breakdown_columns``) so platform series and parity anomalies are
    # queryable; appended last so configured columns win default selection.
    platform_columns = [config.platform_column] if config.platform_column else []
    columns = list(
        dict.fromkeys([*(config.metric_breakdown_columns or []), *event_columns, *platform_columns])
    )
    if not columns:
        return EventMetricBreakdownsResponse(
            event_id=event.id,
            scan_config_id=scan_config_id,
            interval=config.interval,
            columns=[],
            series=[],
        )

    if column is not None and column not in columns:
        raise HTTPException(400, "Breakdown column is not configured for this event")

    selected_column = column
    if selected_column is None:
        data_column_query = select(EventMetricBreakdown.breakdown_column).where(
            EventMetricBreakdown.scan_config_id == scan_config_id,
            EventMetricBreakdown.event_id == event.id,
        )
        if time_from is not None:
            data_column_query = data_column_query.where(EventMetricBreakdown.bucket >= time_from)
        if time_to is not None:
            data_column_query = data_column_query.where(EventMetricBreakdown.bucket < time_to)
        data_columns = set((await session.execute(data_column_query.distinct())).scalars())
        selected_column = next((item for item in columns if item in data_columns), columns[0])

    metric_query = (
        select(
            EventMetricBreakdown.breakdown_value,
            EventMetricBreakdown.is_other,
            EventMetricBreakdown.bucket,
            func.sum(EventMetricBreakdown.count),
        )
        .where(
            EventMetricBreakdown.scan_config_id == scan_config_id,
            EventMetricBreakdown.event_id == event.id,
            EventMetricBreakdown.breakdown_column == selected_column,
        )
        .group_by(
            EventMetricBreakdown.breakdown_value,
            EventMetricBreakdown.is_other,
            EventMetricBreakdown.bucket,
        )
        .order_by(EventMetricBreakdown.breakdown_value, EventMetricBreakdown.bucket)
    )
    if time_from is not None:
        metric_query = metric_query.where(EventMetricBreakdown.bucket >= time_from)
    if time_to is not None:
        metric_query = metric_query.where(EventMetricBreakdown.bucket < time_to)

    metric_rows_by_series: dict[tuple[str, bool], list[tuple[datetime, int]]] = {}
    for value, is_other, bucket, count in (await session.execute(metric_query)).all():
        key = (value, bool(is_other))
        metric_rows_by_series.setdefault(key, []).append((bucket, int(count)))

    anomaly_query = (
        select(MetricBreakdownAnomaly)
        .where(
            MetricBreakdownAnomaly.scan_config_id == scan_config_id,
            MetricBreakdownAnomaly.scope_type == SCOPE_EVENT,
            MetricBreakdownAnomaly.event_id == event.id,
            MetricBreakdownAnomaly.breakdown_column == selected_column,
        )
        .order_by(MetricBreakdownAnomaly.breakdown_value, MetricBreakdownAnomaly.bucket)
    )
    if time_from is not None:
        anomaly_query = anomaly_query.where(MetricBreakdownAnomaly.bucket >= time_from)
    if time_to is not None:
        anomaly_query = anomaly_query.where(MetricBreakdownAnomaly.bucket < time_to)

    anomalies_by_series: dict[tuple[str, bool], list[MetricBreakdownAnomaly]] = {}
    parity_by_series: dict[tuple[str, bool], list[MetricBreakdownAnomaly]] = {}
    for anomaly in (await session.execute(anomaly_query)).scalars():
        key = (anomaly.breakdown_value, anomaly.is_other)
        target = (
            parity_by_series
            if anomaly.kind == MetricBreakdownAnomalyKind.parity
            else anomalies_by_series
        )
        target.setdefault(key, []).append(anomaly)

    series: list[EventMetricBreakdownSeries] = []
    for key in set(metric_rows_by_series) | set(anomalies_by_series) | set(parity_by_series):
        value, is_other = key
        data = _build_metric_points(
            interval=config.interval,
            metric_rows=metric_rows_by_series.get(key, []),
            anomalies=anomalies_by_series.get(key, []),
        )
        series.append(
            EventMetricBreakdownSeries(
                breakdown_value=value,
                is_other=is_other,
                total_count=sum(point.count for point in data),
                data=data,
                parity_anomalies=[
                    PlatformParityAnomaly(
                        bucket=anomaly.bucket,
                        actual_share=anomaly.actual_count,
                        expected_share=anomaly.expected_count,
                        stddev=anomaly.stddev,
                        z_score=anomaly.z_score,
                        direction=anomaly.direction,
                    )
                    for anomaly in parity_by_series.get(key, [])
                ],
            )
        )

    series.sort(key=lambda item: (item.is_other, -item.total_count, item.breakdown_value))
    return EventMetricBreakdownsResponse(
        event_id=event.id,
        scan_config_id=scan_config_id,
        interval=config.interval,
        columns=columns,
        selected_column=selected_column,
        series=series,
    )


def _validate_app_version_scope_ref(
    *,
    scope_type: str,
    scope_ref: str | None,
    scan_config_id: uuid.UUID,
) -> str:
    if scope_type == SCOPE_PROJECT_TOTAL:
        return str(scan_config_id)
    if scope_type in {SCOPE_EVENT_TYPE, SCOPE_EVENT}:
        if not scope_ref:
            raise HTTPException(400, "scope_ref is required for event and event_type scopes")
        try:
            return str(uuid.UUID(scope_ref))
        except ValueError as exc:
            raise HTTPException(400, "scope_ref must be a UUID") from exc
    raise HTTPException(400, "scope_type must be project_total, event_type, or event")


async def _resolve_app_version_scope(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    scope_type: str,
    scope_ref: str,
) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    if scope_type == SCOPE_EVENT:
        event = await _resolve_event(session, project_id, uuid.UUID(scope_ref))
        return event.id, None
    if scope_type == SCOPE_EVENT_TYPE:
        event_type = await _resolve_event_type(session, project_id, uuid.UUID(scope_ref))
        return None, event_type.id
    return None, None


async def _load_app_version_metric_rows(
    session: AsyncSession,
    *,
    config: ScanConfig,
    scope_type: str,
    event_id: uuid.UUID | None,
    event_type_id: uuid.UUID | None,
    time_from: datetime | None,
    time_to: datetime | None,
) -> dict[tuple[str, bool], list[tuple[datetime, int]]]:
    if config.app_version_column is None:
        return {}

    metric_query = (
        select(
            EventMetricBreakdown.breakdown_value,
            EventMetricBreakdown.is_other,
            EventMetricBreakdown.bucket,
            func.sum(EventMetricBreakdown.count),
        )
        .where(
            EventMetricBreakdown.scan_config_id == config.id,
            EventMetricBreakdown.breakdown_column == config.app_version_column,
        )
        .group_by(
            EventMetricBreakdown.breakdown_value,
            EventMetricBreakdown.is_other,
            EventMetricBreakdown.bucket,
        )
        .order_by(EventMetricBreakdown.bucket)
    )

    if scope_type == SCOPE_PROJECT_TOTAL:
        metric_query = metric_query.where(
            EventMetricBreakdown.event_id.is_(None),
            EventMetricBreakdown.event_type_id.is_not(None),
        )
    elif scope_type == SCOPE_EVENT_TYPE:
        metric_query = metric_query.where(
            EventMetricBreakdown.event_id.is_(None),
            EventMetricBreakdown.event_type_id == event_type_id,
        )
    else:
        metric_query = metric_query.where(EventMetricBreakdown.event_id == event_id)

    if time_from is not None:
        metric_query = metric_query.where(EventMetricBreakdown.bucket >= time_from)
    if time_to is not None:
        metric_query = metric_query.where(EventMetricBreakdown.bucket < time_to)

    metric_rows_by_series: dict[tuple[str, bool], list[tuple[datetime, int]]] = {}
    for version, is_other, bucket, count in (await session.execute(metric_query)).all():
        key = (str(version), bool(is_other))
        metric_rows_by_series.setdefault(key, []).append((bucket, int(count)))
    return metric_rows_by_series


def _build_app_version_series(
    *,
    interval: str | None,
    metric_rows_by_series: dict[tuple[str, bool], list[tuple[datetime, int]]],
    maturity_metric_rows_by_series: (
        dict[tuple[str, bool], list[tuple[datetime, int]]] | None
    ) = None,
    keep_releases: int,
    prerelease_pattern: re.Pattern[str] | None = None,
    share_min: float = DEFAULT_ACTIVE_SHARE_MIN,
) -> tuple[str | None, list[AppVersionInfo], list[AppVersionMetricSeries]]:
    # App-version curves are observational rollout/adoption views. They never
    # consume generic breakdown anomaly rows; release-specific failures are
    # represented by the dedicated ReleaseRegression model instead.
    rollup = rollup_versions(
        metric_rows_by_series,
        maturity_metric_rows_by_series,
        keep=keep_releases,
        pattern=prerelease_pattern,
        share_min=share_min,
        count_shaped=True,
    )
    series: list[AppVersionMetricSeries] = []
    for info in rollup.versions:
        data = _build_metric_points(
            interval=interval,
            metric_rows=[
                (bucket, int(count)) for bucket, count in rollup.rows[info.version, info.is_other]
            ],
            anomalies=[],
        )
        series.append(
            AppVersionMetricSeries(
                version=info.version,
                is_other=info.is_other,
                is_latest=info.is_latest,
                is_active=info.is_active,
                total_count=sum(point.count for point in data),
                data=data,
            )
        )
    return rollup.latest_version, rollup.versions, series


def _build_app_version_totals(
    metric_rows_by_series: dict[tuple[str, bool], list[tuple[datetime, int]]],
) -> list[BreakdownTimelinePoint]:
    counts_by_bucket: dict[datetime, int] = {}
    for rows in metric_rows_by_series.values():
        for bucket, count in rows:
            counts_by_bucket[bucket] = counts_by_bucket.get(bucket, 0) + count
    return [
        BreakdownTimelinePoint(bucket=bucket, count=count)
        for bucket, count in sorted(counts_by_bucket.items())
    ]


async def get_app_version_series(
    session: AsyncSession,
    slug: str,
    *,
    scan_config_id: uuid.UUID,
    scope_type: str = SCOPE_PROJECT_TOTAL,
    scope_ref: str | None = None,
    time_from: datetime | None = None,
    time_to: datetime | None = None,
) -> AppVersionSeriesResponse:
    project = await resolve_project(session, slug)
    config = await _resolve_scan_config(session, project.id, scan_config_id)
    resolved_scope_ref = _validate_app_version_scope_ref(
        scope_type=scope_type,
        scope_ref=scope_ref,
        scan_config_id=config.id,
    )
    if not config.app_version_column:
        return AppVersionSeriesResponse(
            scan_config_id=config.id,
            scope_type=scope_type,
            scope_ref=resolved_scope_ref,
            app_version_column=None,
            interval=config.interval,
            versions=[],
            series=[],
        )

    event_id, event_type_id = await _resolve_app_version_scope(
        session,
        project_id=project.id,
        scope_type=scope_type,
        scope_ref=resolved_scope_ref,
    )
    metric_rows_by_series = await _load_app_version_metric_rows(
        session,
        config=config,
        scope_type=scope_type,
        event_id=event_id,
        event_type_id=event_type_id,
        time_from=time_from,
        time_to=time_to,
    )
    maturity_metric_rows_by_series = (
        metric_rows_by_series
        if scope_type == SCOPE_PROJECT_TOTAL
        else await _load_app_version_metric_rows(
            session,
            config=config,
            scope_type=SCOPE_PROJECT_TOTAL,
            event_id=None,
            event_type_id=None,
            time_from=time_from,
            time_to=time_to,
        )
    )
    latest_version, versions, series = _build_app_version_series(
        interval=config.interval,
        metric_rows_by_series=metric_rows_by_series,
        maturity_metric_rows_by_series=maturity_metric_rows_by_series,
        keep_releases=project.app_version_keep_releases,
        prerelease_pattern=compile_prerelease_pattern(config.app_version_prerelease_pattern),
        share_min=resolve_share_min(config.app_version_active_share_min),
    )
    return AppVersionSeriesResponse(
        scan_config_id=config.id,
        scope_type=scope_type,
        scope_ref=resolved_scope_ref,
        event_id=event_id,
        event_type_id=event_type_id,
        app_version_column=config.app_version_column,
        interval=config.interval,
        latest_version=latest_version,
        # The project setting, not ``config.sigma_threshold``: see
        # ``_get_project_sigma_threshold``. No scope override is applied — these
        # per-version series are not a scored scope, so there is no override row
        # keyed to them.
        sigma_threshold=await _get_project_sigma_threshold(session, project.id),
        versions=versions,
        series=series,
    )


async def get_app_version_adoption(
    session: AsyncSession,
    slug: str,
    *,
    scan_config_id: uuid.UUID,
    time_from: datetime | None = None,
    time_to: datetime | None = None,
) -> AppVersionAdoptionResponse:
    project = await resolve_project(session, slug)
    config = await _resolve_scan_config(session, project.id, scan_config_id)
    scope_ref = str(config.id)
    if not config.app_version_column:
        return AppVersionAdoptionResponse(
            scan_config_id=config.id,
            scope_type=SCOPE_PROJECT_TOTAL,
            scope_ref=scope_ref,
            app_version_column=None,
            interval=config.interval,
            versions=[],
            series=[],
            totals=[],
        )

    metric_rows_by_series = await _load_app_version_metric_rows(
        session,
        config=config,
        scope_type=SCOPE_PROJECT_TOTAL,
        event_id=None,
        event_type_id=None,
        time_from=time_from,
        time_to=time_to,
    )
    latest_version, versions, series = _build_app_version_series(
        interval=config.interval,
        metric_rows_by_series=metric_rows_by_series,
        keep_releases=project.app_version_keep_releases,
        prerelease_pattern=compile_prerelease_pattern(config.app_version_prerelease_pattern),
        share_min=resolve_share_min(config.app_version_active_share_min),
    )
    return AppVersionAdoptionResponse(
        scan_config_id=config.id,
        scope_type=SCOPE_PROJECT_TOTAL,
        scope_ref=scope_ref,
        app_version_column=config.app_version_column,
        interval=config.interval,
        latest_version=latest_version,
        # As in ``get_app_version_series``: the project setting is the sigma the
        # detector actually scored these buckets with.
        sigma_threshold=await _get_project_sigma_threshold(session, project.id),
        versions=versions,
        series=series,
        totals=_build_app_version_totals(metric_rows_by_series),
    )


async def get_release_regressions(
    session: AsyncSession,
    slug: str,
    *,
    scan_config_id: uuid.UUID,
    scope_type: str | None = None,
) -> ReleaseRegressionsResponse:
    """Return the stored release regressions of one scan and the verdicts behind them.

    During a hand-over (``handed_over``) the rows describe the previous release, but
    ``latest_version`` still names the newest active one. Empty ``items`` can mean that nothing
    regressed or that the release cannot be judged yet: ``comparability`` says which.
    """
    project = await resolve_project(session, slug)
    config = await _resolve_scan_config(session, project.id, scan_config_id)
    if not config.app_version_column:
        return ReleaseRegressionsResponse(
            scan_config_id=config.id,
            app_version_column=None,
            latest_version=None,
            comparability=[],
            items=[],
        )

    stmt = select(ReleaseRegression).where(ReleaseRegression.scan_config_id == config.id)
    verdict_stmt = select(ReleaseComparability).where(
        ReleaseComparability.scan_config_id == config.id
    )
    if scope_type is not None:
        stmt = stmt.where(ReleaseRegression.scope_type == scope_type)
        verdict_stmt = verdict_stmt.where(ReleaseComparability.scope_type == scope_type)
    regressions = list((await session.execute(stmt)).scalars())
    verdicts = sorted(
        (await session.execute(verdict_stmt)).scalars(),
        key=lambda v: str(v.scope_type),
    )
    comparability = [
        ReleaseComparabilityItem(
            scope_type=verdict.scope_type,
            comparable=verdict.comparable,
            reason=verdict.reason,
            version=verdict.version,
            previous_version=verdict.previous_version,
            latest_active_version=verdict.latest_active_version,
            latest_release_share=verdict.latest_release_share,
            handed_over=verdict.handed_over,
            emerging_share=verdict.emerging_share,
            max_emerging_share=verdict.max_emerging_share,
        )
        for verdict in verdicts
    ]
    # The verdict knows the release pair even when no row was emitted, which is
    # exactly the case a suppressed comparison has to name. Read
    # ``latest_active_version`` first: during a hand-over ``version`` is the
    # predecessor, and naming it latest would contradict the By-version chart.
    # ``version`` is the fallback when ``latest_active_version`` is NULL.
    judged_versions = {
        latest for v in verdicts if (latest := v.latest_active_version or v.version) is not None
    }
    if not regressions:
        candidates = judged_versions
        return ReleaseRegressionsResponse(
            scan_config_id=config.id,
            app_version_column=config.app_version_column,
            latest_version=order_versions(candidates)[-1] if candidates else None,
            comparability=comparability,
            items=[],
        )

    event_ids = {r.event_id for r in regressions if r.event_id is not None}
    type_ids = {r.event_type_id for r in regressions if r.event_type_id is not None}
    event_names: dict[uuid.UUID, str] = {}
    if event_ids:
        for event_id, name in (
            await session.execute(select(Event.id, Event.name).where(Event.id.in_(event_ids)))
        ).all():
            event_names[event_id] = name
    type_names: dict[uuid.UUID, str] = {}
    if type_ids:
        for type_id, display_name, name in (
            await session.execute(
                select(EventType.id, EventType.display_name, EventType.name).where(
                    EventType.id.in_(type_ids)
                )
            )
        ).all():
            type_names[type_id] = display_name or name

    def _scope_name(regression: ReleaseRegression) -> str:
        if regression.event_id is not None:
            return event_names.get(regression.event_id, regression.scope_ref)
        if regression.event_type_id is not None:
            return type_names.get(regression.event_type_id, regression.scope_ref)
        return regression.scope_ref

    latest_version = order_versions({r.version for r in regressions} | judged_versions)[-1]
    # Missing events first, then by severity (lowest ratio = worst).
    ordered = sorted(regressions, key=lambda r: (0 if r.kind == "missing" else 1, r.ratio))
    items = [
        ReleaseRegressionItem(
            scope_type=regression.scope_type,
            scope_ref=regression.scope_ref,
            scope_name=_scope_name(regression),
            event_id=regression.event_id,
            event_type_id=regression.event_type_id,
            kind=regression.kind,
            version=regression.version,
            previous_version=regression.previous_version,
            observed_count=regression.observed_count,
            expected_count=regression.expected_count,
            ratio=regression.ratio,
            share_prev=regression.share_prev,
            share_new=regression.share_new,
            release_share=regression.release_share,
            window_from=regression.window_from,
            window_to=regression.window_to,
        )
        for regression in ordered
    ]
    return ReleaseRegressionsResponse(
        scan_config_id=config.id,
        app_version_column=config.app_version_column,
        latest_version=latest_version,
        comparability=comparability,
        items=items,
    )


async def get_platform_presence(
    session: AsyncSession,
    slug: str,
    scan_config_id: uuid.UUID,
) -> PlatformPresenceResponse:
    """Build the per-event platform presence matrix for ``config.platform_column``.

    An event is present on a platform when it has any stored non-"Other" row with ``count > 0``.
    Keep the ``DISTINCT``: breakdown rows are stored per bucket, so without it the query returns
    every matching bucket since the scan began. Empty without ``platform_column``.
    """
    project = await resolve_project(session, slug)
    config = await _resolve_scan_config(session, project.id, scan_config_id)
    if not config.platform_column:
        return PlatformPresenceResponse(
            scan_config_id=config.id, platform_column=None, platforms=[], items=[]
        )

    rows = await session.execute(
        select(
            EventMetricBreakdown.event_id,
            EventMetricBreakdown.breakdown_value,
            Event.name,
        )
        .join(Event, Event.id == EventMetricBreakdown.event_id)
        .where(
            EventMetricBreakdown.scan_config_id == config.id,
            EventMetricBreakdown.breakdown_column == config.platform_column,
            EventMetricBreakdown.event_id.is_not(None),
            EventMetricBreakdown.is_other.is_(False),
            EventMetricBreakdown.count > 0,
        )
        .distinct()
    )
    platforms: set[str] = set()
    by_event: dict[uuid.UUID, tuple[str, set[str]]] = {}
    for event_id, platform_value, event_name in rows.all():
        # The query filters ``event_id IS NOT NULL``.
        assert event_id is not None
        platforms.add(platform_value)
        _name, present = by_event.setdefault(event_id, (event_name, set()))
        present.add(platform_value)

    items = [
        PlatformPresenceRow(
            event_id=event_id,
            event_name=name,
            present_platforms=sorted(present),
        )
        for event_id, (name, present) in sorted(by_event.items(), key=lambda kv: kv[1][0])
    ]
    return PlatformPresenceResponse(
        scan_config_id=config.id,
        platform_column=config.platform_column,
        platforms=sorted(platforms),
        items=items,
    )


async def _main_branch_event_type_id(
    session: AsyncSession,
    project_id: uuid.UUID,
    event_type_id: uuid.UUID,
) -> uuid.UUID:
    """Resolve a possibly branch-copied ``EventType`` id to its main counterpart.

    Pairs by name (matching ``main_counterparts``) because ``event_metrics``
    references main rows only. Returns ``event_type_id`` unchanged if already
    main, unknown in ``project_id``, or branch-only.
    """
    # Scope lookup to ``project_id`` so a foreign project's type id cannot
    # resolve to a local namesake; unknown ids fall through unchanged.
    name = await session.scalar(
        select(EventType.name).where(
            EventType.id == event_type_id,
            EventType.project_id == project_id,
        )
    )
    if name is None:
        return event_type_id
    main_branch_ids = select(PlanBranch.id).where(
        PlanBranch.project_id == project_id,
        PlanBranch.kind == BranchKind.main.value,
    )
    twin_id = await session.scalar(
        select(EventType.id).where(
            EventType.project_id == project_id,
            EventType.branch_id.in_(main_branch_ids),
            EventType.name == name,
        )
    )
    return twin_id or event_type_id


async def _branch_filtered_metric_event_ids(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    event_type_id: uuid.UUID | None,
    search: str | None,
    status: list[str] | None,
    tag: str | None,
) -> list[uuid.UUID] | None:
    """Return main-twin ids for working-branch events matching filters, or ``None`` on main.

    Evaluates filters on the working branch's own rows (so branch edits to
    status or tags reflect in the chart) and maps matches to main via
    ``main_counterparts``.
    """
    if branch_id is None:
        return None
    resolved = await resolve_branch_id(session, project_id, branch_id)
    if resolved == await ensure_main_branch_id(session, project_id):
        return None
    criteria = [Event.project_id == project_id, Event.branch_id == resolved]
    if event_type_id:
        criteria.append(Event.event_type_id == event_type_id)
    if search:
        criteria.append(Event.name.icontains(search, autoescape=True))
    if status:
        criteria.append(Event.status.in_(status))
    if tag:
        criteria.append(Event.id.in_(select(EventTag.event_id).where(EventTag.name == tag)))
    branch_events = list((await session.execute(select(Event).where(*criteria))).scalars())
    twins = await main_counterparts(session, project_id=project_id, events=branch_events)
    return sorted({twin.id for twin in twins.values()})


async def get_events_metrics(
    session: AsyncSession,
    slug: str,
    event_type_id: uuid.UUID | None = None,
    search: str | None = None,
    tag: str | None = None,
    status: list[str] | None = None,
    time_from: datetime | None = None,
    time_to: datetime | None = None,
    branch_id: uuid.UUID | None = None,
) -> EventMetricsResponse:
    project = await resolve_project(session, slug)
    # Filled on every return, like every sibling metrics endpoint:
    # the points below carry no band today, but a served field left at the
    # schema default claims a threshold the project may not use.
    sigma_threshold = await _get_project_sigma_threshold(session, project.id)

    # Every filter the series is built from, collected once: the scan resolution
    # below has to see EXACTLY the rows the sum will see, or it can pick a scan
    # that turns out to have nothing for this tab.
    conditions = [
        Event.project_id == project.id,
        EventMetric.event_id.is_not(None),
    ]
    branch_filter_ids = await _branch_filtered_metric_event_ids(
        session,
        project_id=project.id,
        branch_id=branch_id,
        event_type_id=event_type_id,
        search=search,
        status=status,
        tag=tag,
    )
    if branch_filter_ids is not None:
        conditions.append(EventMetric.event_id.in_(branch_filter_ids))
    else:
        if event_type_id:
            # A caller that names no branch may still send a branch copy's type
            # id, which no metric row carries; resolve it to main's twin first.
            metrics_type_id = await _main_branch_event_type_id(session, project.id, event_type_id)
            conditions.append(Event.event_type_id == metrics_type_id)
        if search:
            conditions.append(Event.name.icontains(search, autoescape=True))
        if status:
            conditions.append(Event.status.in_(status))
        if tag:
            tagged_event_ids = select(EventTag.event_id).where(EventTag.name == tag).correlate(None)
            conditions.append(Event.id.in_(tagged_event_ids))
    # The rolling-week totals below read their own window, not the chart's.
    scope_conditions = list(conditions)
    if time_from:
        conditions.append(EventMetric.bucket >= time_from)
    if time_to:
        conditions.append(EventMetric.bucket < time_to)

    config = await _resolve_events_metrics_scan_config(session, project.id, conditions)
    if config is None:
        return EventMetricsResponse(scope="events_total", data=[], sigma_threshold=sigma_threshold)
    scan_config_id = config.id

    query = (
        select(EventMetric.bucket, func.sum(EventMetric.count))
        .join(Event, EventMetric.event_id == Event.id)
        .where(*conditions, EventMetric.scan_config_id == scan_config_id)
    )

    result = await session.execute(query.group_by(EventMetric.bucket).order_by(EventMetric.bucket))
    rows = [(bucket, int(count)) for bucket, count in result.all()]

    interval = await _get_scan_config_interval(session, scan_config_id) if rows else None
    week_total, prior_week_total = await _events_week_totals(
        session,
        scope_conditions=scope_conditions,
        scan_config_id=scan_config_id,
        week_end=time_to or datetime.now(UTC),
    )

    return EventMetricsResponse(
        scope="events_total",
        scan_config_id=scan_config_id,
        scan_config_name=config.name,
        interval=interval,
        sigma_threshold=sigma_threshold,
        week_total=week_total,
        prior_week_total=prior_week_total,
        data=[EventMetricPoint(bucket=bucket, count=count) for bucket, count in rows],
    )


_WEEK = timedelta(days=7)


async def _events_week_totals(
    session: AsyncSession,
    *,
    scope_conditions: list[ColumnElement[bool]],
    scan_config_id: uuid.UUID,
    week_end: datetime,
) -> tuple[int, int]:
    """Return ``(last 7 days, prior 7 days)`` totals ending at ``week_end`` in one query.

    Uses fixed 7-day windows independent of the chart range, matching the same
    scope filters and scan config as the series.
    """
    week_start = week_end - _WEEK
    row = (
        await session.execute(
            select(
                func.coalesce(
                    func.sum(case((EventMetric.bucket >= week_start, EventMetric.count), else_=0)),
                    0,
                ),
                func.coalesce(
                    func.sum(case((EventMetric.bucket < week_start, EventMetric.count), else_=0)),
                    0,
                ),
            )
            .join(Event, EventMetric.event_id == Event.id)
            .where(
                *scope_conditions,
                EventMetric.scan_config_id == scan_config_id,
                EventMetric.bucket >= week_start - _WEEK,
                EventMetric.bucket < week_end,
            )
        )
    ).one()
    return int(row[0]), int(row[1])


async def get_overview_kpi_series(
    session: AsyncSession,
    slug: str,
    *,
    days: int = 14,
) -> OverviewKpiSeriesResponse:
    """Return daily new-event counts on the main branch for the Overview KPI sparkline.

    Filters to ``BranchKind.main`` (mirroring ``project_service._get_project_summaries``)
    so working-branch deep copies do not multiply counts.
    """
    project = await resolve_project(session, slug)
    start_day = (datetime.now(UTC) - timedelta(days=days - 1)).date()
    time_from = datetime(start_day.year, start_day.month, start_day.day, tzinfo=UTC)
    main_branch_ids = select(PlanBranch.id).where(
        PlanBranch.project_id == project.id,
        PlanBranch.kind == BranchKind.main.value,
    )
    created_ats = (
        (
            await session.execute(
                select(Event.created_at).where(
                    Event.project_id == project.id,
                    Event.branch_id.in_(main_branch_ids),
                    Event.created_at >= time_from,
                )
            )
        )
        .scalars()
        .all()
    )
    counts: dict[date, int] = {}
    for created in created_ats:
        day = created.date()
        counts[day] = counts.get(day, 0) + 1
    series = [counts.get(start_day + timedelta(days=i), 0) for i in range(days)]
    return OverviewKpiSeriesResponse(days=days, new_events=series)


async def get_top_events_by_volume(
    session: AsyncSession,
    slug: str,
    *,
    window_hours: int = 48,
    limit: int = 6,
) -> list[TopEventResponse]:
    """Rank the project's top ``limit`` events by volume over the last ``window_hours``.

    Returns per-event totals alongside the type-level project window total so
    matched volume is not double-counted.
    """
    project = await resolve_project(session, slug)
    time_from = datetime.now(UTC) - timedelta(hours=window_hours)
    total = func.coalesce(func.sum(EventMetric.count), 0)
    rows = (
        await session.execute(
            select(Event.id, Event.name, Event.event_type_id, total.label("total"))
            .join(EventMetric, EventMetric.event_id == Event.id)
            .join(ScanConfig, ScanConfig.id == EventMetric.scan_config_id)
            .where(
                ScanConfig.project_id == project.id,
                EventMetric.bucket >= time_from,
            )
            .group_by(Event.id, Event.name, Event.event_type_id)
            .order_by(total.desc())
            .limit(limit)
        )
    ).all()
    if not rows:
        return []
    # The share denominator: type-level rows only, the project-total definition
    # ``_scope_metric_filters`` uses — every collection chunk also writes
    # event-level rows re-counting the same warehouse rows, so a flat sum would
    # count matched volume twice.
    window_total = (
        await session.execute(
            select(func.coalesce(func.sum(EventMetric.count), 0))
            .join(ScanConfig, ScanConfig.id == EventMetric.scan_config_id)
            .where(
                ScanConfig.project_id == project.id,
                EventMetric.bucket >= time_from,
                EventMetric.event_id.is_(None),
                EventMetric.event_type_id.is_not(None),
            )
        )
    ).scalar_one()
    return [
        TopEventResponse(
            event_id=row.id,
            name=row.name,
            event_type_id=row.event_type_id,
            total_count=int(row.total or 0),
            window_total_count=int(window_total or 0),
        )
        for row in rows
    ]


async def get_events_window_metrics(
    session: AsyncSession,
    slug: str,
    *,
    event_ids: list[uuid.UUID],
    time_from: datetime | None = None,
    time_to: datetime | None = None,
) -> list[EventWindowMetricsResponse]:
    if not event_ids:
        return []

    project = await resolve_project(session, slug)

    # Branch copies read through to their main twins: the batch
    # runs on the twin ids and each response is stamped with the id asked for.
    requested_rows = (
        (
            await session.execute(
                select(Event).where(Event.project_id == project.id, Event.id.in_(event_ids))
            )
        )
        .scalars()
        .all()
    )
    twins = await main_counterparts(session, project_id=project.id, events=requested_rows)
    twin_id_for = {event_id: twin.id for event_id, twin in twins.items()}
    requested_ids = list(dict.fromkeys(event_ids))
    event_ids = list(dict.fromkeys(twin_id_for.get(event_id, event_id) for event_id in event_ids))

    # Resolve each event's newest reporting scan via a correlated ORDER BY
    # bucket DESC LIMIT 1 subquery using ``ix_event_metric_event_bucket``,
    # avoiding full-history scans while staying portable across SQLite and Postgres.
    latest_scan_for_event = (
        select(EventMetric.scan_config_id)
        .where(
            EventMetric.event_id == Event.id,
            EventMetric.scan_config_id.in_(
                select(ScanConfig.id).where(ScanConfig.project_id == project.id)
            ),
        )
        .order_by(EventMetric.bucket.desc())
        .limit(1)
        .correlate(Event)
        .scalar_subquery()
    )
    event_rows = (
        await session.execute(
            select(Event.id, latest_scan_for_event).where(
                Event.project_id == project.id,
                Event.id.in_(event_ids),
            )
        )
    ).all()

    valid_event_ids = [event_id for event_id, _scan_config_id in event_rows]
    if not valid_event_ids:
        return []

    latest_scan_by_event: dict[uuid.UUID, uuid.UUID] = {
        event_id: scan_config_id
        for event_id, scan_config_id in event_rows
        if scan_config_id is not None
    }

    interval_by_scan: dict[uuid.UUID, str | None] = {}
    if latest_scan_by_event:
        interval_rows = (
            await session.execute(
                select(ScanConfig.id, ScanConfig.interval).where(
                    ScanConfig.id.in_(set(latest_scan_by_event.values()))
                )
            )
        ).all()
        interval_by_scan = {scan_config_id: interval for scan_config_id, interval in interval_rows}

    metric_rows_by_event: dict[uuid.UUID, list[tuple[datetime, int]]] = {
        event_id: [] for event_id in valid_event_ids
    }
    if latest_scan_by_event:
        metric_query = (
            select(
                EventMetric.event_id,
                EventMetric.scan_config_id,
                EventMetric.bucket,
                EventMetric.count,
            )
            .where(
                EventMetric.event_id.in_(valid_event_ids),
                EventMetric.scan_config_id.in_(set(latest_scan_by_event.values())),
            )
            .order_by(EventMetric.event_id, EventMetric.bucket)
        )
        if time_from is not None:
            metric_query = metric_query.where(EventMetric.bucket >= time_from)
        if time_to is not None:
            metric_query = metric_query.where(EventMetric.bucket < time_to)

        for event_id, metric_scan_id, bucket, count in (await session.execute(metric_query)).all():
            if event_id is None:
                continue
            if latest_scan_by_event.get(event_id) != metric_scan_id:
                continue
            metric_rows_by_event.setdefault(event_id, []).append((bucket, int(count)))

    anomaly_rows_by_event: dict[uuid.UUID, list[MetricAnomaly]] = {
        event_id: [] for event_id in valid_event_ids
    }
    if latest_scan_by_event:
        anomaly_query = (
            select(MetricAnomaly)
            .where(
                MetricAnomaly.scope_type == SCOPE_EVENT,
                MetricAnomaly.event_id.in_(valid_event_ids),
                MetricAnomaly.scan_config_id.in_(set(latest_scan_by_event.values())),
            )
            .order_by(MetricAnomaly.event_id, MetricAnomaly.bucket)
        )
        if time_from is not None:
            anomaly_query = anomaly_query.where(MetricAnomaly.bucket >= time_from)
        if time_to is not None:
            anomaly_query = anomaly_query.where(MetricAnomaly.bucket < time_to)

        for anomaly in (await session.execute(anomaly_query)).scalars():
            if anomaly.event_id is None:
                continue
            if latest_scan_by_event.get(anomaly.event_id) != anomaly.scan_config_id:
                continue
            anomaly_rows_by_event.setdefault(anomaly.event_id, []).append(anomaly)

    valid_event_ids_set = set(valid_event_ids)
    responses: list[EventWindowMetricsResponse] = []
    for requested_id in requested_ids:
        event_id = twin_id_for.get(requested_id, requested_id)
        if event_id not in valid_event_ids_set:
            continue

        scan_config_id = latest_scan_by_event.get(event_id)
        interval = interval_by_scan.get(scan_config_id) if scan_config_id is not None else None
        metric_rows = metric_rows_by_event.get(event_id, [])
        # Deliberately NOT widened to an open anchor the way the per-scope
        # drilldowns are (``_load_scope_anomalies``): this batch draws row
        # sparklines and reports ``total_count`` for the window the caller asked
        # for, so reaching outside it would silently change the number in the
        # column next to the chart.
        responses.append(
            EventWindowMetricsResponse(
                event_id=requested_id,
                scan_config_id=scan_config_id,
                interval=interval,
                total_count=sum(count for _bucket, count in metric_rows),
                data=_build_metric_points(
                    interval=interval,
                    metric_rows=metric_rows,
                    anomalies=anomaly_rows_by_event.get(event_id, []),
                ),
            )
        )

    return responses


async def get_event_type_metrics(
    session: AsyncSession,
    slug: str,
    event_type_id: uuid.UUID,
    time_from: datetime | None = None,
    time_to: datetime | None = None,
) -> EventMetricsResponse:
    project = await resolve_project(session, slug)
    event_type = await _resolve_event_type(session, project.id, event_type_id)
    config = await _entity_scan_config(session, project.id, event_type_id=event_type.id)
    if config is None:
        return EventMetricsResponse(scope=SCOPE_EVENT_TYPE, event_type_id=event_type.id, data=[])
    return await _scope_drilldown(
        session,
        project_id=project.id,
        scope=SCOPE_EVENT_TYPE,
        scope_ref=str(event_type.id),
        config=config,
        event_type_id=event_type.id,
        time_from=time_from,
        time_to=time_to,
    )


async def get_project_total_metrics(
    session: AsyncSession,
    slug: str,
    scan_config_id: uuid.UUID | None = None,
    time_from: datetime | None = None,
    time_to: datetime | None = None,
) -> EventMetricsResponse:
    project = await resolve_project(session, slug)
    config = (
        await _get_default_scan_config(session, project.id)
        if scan_config_id is None
        else await _resolve_scan_config(session, project.id, scan_config_id)
    )
    if config is None:
        return EventMetricsResponse(scope=SCOPE_PROJECT_TOTAL, data=[])
    return await _scope_drilldown(
        session,
        project_id=project.id,
        scope=SCOPE_PROJECT_TOTAL,
        scope_ref=str(config.id),
        config=config,
        scan_config_name=config.name,
        time_from=time_from,
        time_to=time_to,
    )
