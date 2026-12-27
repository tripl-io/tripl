"""Signal-state and active-anomaly helpers for ``collect_metrics`` and dispatch.

Signal classification itself lives in ``tripl.services.signals.monitoring_utils``
so the Anomalies UI and worker stay in sync. This module keeps the session- and
model-bound input loaders (``_scan_config_freshness_inputs``, ``_emission_lag``)
and candidate queries.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, ColumnExpressionArgument, Select, and_, or_, select
from sqlalchemy import func as sa_func
from sqlalchemy.orm import Session

from tripl.alert_confirmation import notification_bucket
from tripl.alert_templates import trim_alert_text
from tripl.alerting_matching import (
    SCOPE_SOURCE_FRESHNESS,
    DriftAlertCandidate,
)
from tripl.core.analyzers.anomaly_detector import (
    SCOPE_EVENT,
    SCOPE_EVENT_TYPE,
    SCOPE_METRIC,
    SCOPE_PROJECT_TOTAL,
    settling_buckets_for,
)
from tripl.core.bucketing import floor_to_bucket, to_utc
from tripl.metric_grid import metric_grid_stmt, metric_grids
from tripl.metric_monitoring import monitored_metric_criteria
from tripl.models.distribution_drift import DistributionDrift
from tripl.models.domain_enums import AlertDriftType
from tripl.models.event import Event
from tripl.models.event_metric import EventMetric
from tripl.models.event_type import EventType
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.project import Project
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.scan_config import ScanConfig
from tripl.services.alerting.candidates import LiveRows
from tripl.services.scans.source_freshness import (
    HOLDING_STATUSES,
    STATUS_LATE,
    STATUS_OVERDUE,
    compute_freshness,
    format_duration,
    interval_delta,
    late_threshold,
    load_settling_delay,
    overdue_threshold,
)
from tripl.services.signals.monitoring_utils import (
    RECENT_SIGNAL_WINDOW,
    classify_signal_state,
    recent_signal_window_from_hours,
    scan_interval_to_timedelta,
)


def _scan_config_freshness_inputs(
    session: Session,
    scan_config_id: uuid.UUID,
) -> tuple[timedelta | None, timedelta | None]:
    """Return ``(interval, recent_window)`` for a scan config in one query.

    Both are needed because the horizon is ``max(window, 3 * interval)``; ``None``
    leaves ``classify_signal_state`` on its default. Display path only: non-demo
    alert candidates use the fixed 24h window.
    """
    row = session.execute(
        select(ScanConfig.interval, ProjectAnomalySettings.recent_signal_window_hours)
        .outerjoin(
            ProjectAnomalySettings,
            ProjectAnomalySettings.project_id == ScanConfig.project_id,
        )
        .where(ScanConfig.id == scan_config_id)
    ).first()
    if row is None:
        return None, None
    interval, hours = row
    return (
        scan_interval_to_timedelta(interval),
        recent_signal_window_from_hours(hours),
    )


def _alert_recent_window(session: Session, project_id: uuid.UUID) -> timedelta | None:
    """Return the alert open-signal window; widens past 24h for demo projects only.

    Real projects stay on ``RECENT_SIGNAL_WINDOW`` (24h) so display overrides
    cannot alter alert state. Demo projects may widen past 24h (never narrow).
    """
    row = session.execute(
        select(Project.is_demo, ProjectAnomalySettings.recent_signal_window_hours)
        .outerjoin(
            ProjectAnomalySettings,
            ProjectAnomalySettings.project_id == Project.id,
        )
        .where(Project.id == project_id)
    ).first()
    if row is None or not row[0]:
        return None
    configured = recent_signal_window_from_hours(row[1])
    if configured is None or configured <= RECENT_SIGNAL_WINDOW:
        return None
    return configured


def _emission_lag(interval: timedelta | None, settling_delay: timedelta) -> timedelta:
    """Return how far behind the metric head the newest emittable anomaly sits.

    Mirrors ``anomaly_detector._emission_end`` (``settling_buckets * interval``)
    for zero-filled count series so active scopes are not judged against withheld
    head buckets. Acts as a lower bound for sparse ``fill_gaps=False`` series.
    """
    if interval is None:
        return timedelta(0)
    return settling_buckets_for(interval, settling_delay) * interval


def _scored_emission_lag(
    head: datetime | None, interval_code: str | None, *, scored_at: datetime, settling: timedelta
) -> timedelta:
    """How far ``head`` sits ahead of the newest bucket scored at ``scored_at``.

    ``_emission_lag`` is the most a head can be ahead. A collection that runs once
    the head has settled scores it, and that worst case would then keep the
    previous bucket's anomaly firing after the metric recovered.
    """
    interval = scan_interval_to_timedelta(interval_code)
    if head is None or interval_code is None or interval is None:
        return timedelta(0)
    scored_end = floor_to_bucket(to_utc(scored_at) - settling, interval_code)
    return max(timedelta(0), to_utc(head) + interval - scored_end)


def _latest_anomaly_per_scope(
    *criteria: ColumnElement[bool],
    join_event: bool = False,
) -> Select[MetricAnomaly]:
    """Select the newest ``MetricAnomaly`` per ``(scope_type, scope_ref)`` in SQL.

    Uses ``ROW_NUMBER()`` to avoid loading full history into Python, and excludes
    planned-event rows (``planned_event_id`` set) so expected spikes never alert
    or hold rule state open. ``join_event`` outer-joins ``Event`` for filtering.
    """
    ranked = select(
        MetricAnomaly.id.label("anomaly_id"),
        sa_func.row_number()
        .over(
            partition_by=(MetricAnomaly.scope_type, MetricAnomaly.scope_ref),
            order_by=(MetricAnomaly.bucket.desc(), MetricAnomaly.id),
        )
        .label("row_num"),
    )
    if join_event:
        ranked = ranked.outerjoin(Event, MetricAnomaly.event_id == Event.id)
    latest = ranked.where(MetricAnomaly.planned_event_id.is_(None), *criteria).subquery()
    return (
        select(MetricAnomaly)
        .join(latest, MetricAnomaly.id == latest.c.anomaly_id)
        .where(latest.c.row_num == 1)
    )


def _get_latest_metric_buckets(
    session: Session,
    scan_config_id: uuid.UUID,
    scopes: Collection[tuple[str, str]],
) -> dict[tuple[str, str], datetime]:
    """Return the newest stored bucket per ``(scope_type, scope_ref)`` for one scan.

    Uses per-scope index descents with no time floor so months-silent scopes keep
    their head and running outages stay open. Scopes with no bucket are omitted.
    """
    latest_metrics: dict[tuple[str, str], datetime] = {}
    if (SCOPE_PROJECT_TOTAL, str(scan_config_id)) in scopes:
        latest_total = session.execute(
            select(EventMetric.bucket)
            .where(
                EventMetric.scan_config_id == scan_config_id,
                EventMetric.event_id.is_(None),
                EventMetric.event_type_id.is_not(None),
            )
            .order_by(EventMetric.bucket.desc())
            .limit(1)
        ).scalar()
        if latest_total is not None:
            latest_metrics[(SCOPE_PROJECT_TOTAL, str(scan_config_id))] = latest_total

    owned = select(sa_func.max(EventMetric.bucket)).where(
        EventMetric.scan_config_id == scan_config_id
    )
    type_head = owned.where(
        EventMetric.event_id.is_(None), EventMetric.event_type_id == EventType.id
    ).scalar_subquery()
    event_head = owned.where(EventMetric.event_id == Event.id).scalar_subquery()

    def ids(scope_type: str) -> list[uuid.UUID]:
        return [uuid.UUID(ref) for kind, ref in scopes if kind == scope_type]

    for scope_type, query in (
        (
            SCOPE_EVENT_TYPE,
            select(EventType.id, type_head).where(EventType.id.in_(ids(SCOPE_EVENT_TYPE))),
        ),
        (
            SCOPE_EVENT,
            select(Event.id, event_head).where(
                Event.id.in_(ids(SCOPE_EVENT)), Event.status != "archived"
            ),
        ),
    ):
        for scope_id, bucket in session.execute(query).all():
            if bucket is not None:
                latest_metrics[(scope_type, str(scope_id))] = bucket

    return latest_metrics


def _scan_latest_bucket(session: Session, scan_config_id: uuid.UUID) -> datetime | None:
    """Newest bucket the scan stored for any type or non-archived event."""
    return session.execute(
        select(EventMetric.bucket)
        .outerjoin(Event, EventMetric.event_id == Event.id)
        .where(
            EventMetric.scan_config_id == scan_config_id,
            or_(
                and_(EventMetric.event_id.is_(None), EventMetric.event_type_id.is_not(None)),
                Event.status != "archived",
            ),
        )
        .order_by(EventMetric.bucket.desc())
        .limit(1)
    ).scalar()


def _get_visible_signal_scope_keys(
    session: Session,
    scan_config_id: uuid.UUID,
) -> set[tuple[str, str]]:
    """Return open signal keys for one scan config, used for run summary deltas.

    Excludes project-global ``metric`` signals (NULL ``scan_config_id``): every
    scan's run would report them again. Omits the outage re-check on purpose, unlike
    ``_get_latest_active_anomalies`` and the UI: a long outage leaves this set at the
    freshness horizon, so ``signals_removed`` may count a scope the Anomalies page
    still lists.
    """
    latest_anomalies: dict[tuple[str, str], MetricAnomaly] = {}
    for anomaly in session.execute(
        _latest_anomaly_per_scope(
            MetricAnomaly.scan_config_id == scan_config_id,
            (MetricAnomaly.event_id.is_(None)) | (Event.status != "archived"),
            join_event=True,
        )
    ).scalars():
        key = (anomaly.scope_type, anomaly.scope_ref)
        latest_anomalies.setdefault(key, anomaly)
    latest_metrics = _get_latest_metric_buckets(session, scan_config_id, latest_anomalies.keys())

    interval, recent_window = _scan_config_freshness_inputs(session, scan_config_id)
    # No emission lag here on purpose: this is the DISPLAY set, it keeps either
    # state, and the API renders the same signals through
    # ``services.signals.monitoring_utils.classify_signal_state``, which has no notion of
    # the allowance. Feeding one side a settled head would only move signals
    # between "latest_scan" and "recent" and split the two counts apart.
    return {
        key
        for key, anomaly in latest_anomalies.items()
        if classify_signal_state(
            anomaly_bucket=anomaly.bucket,
            latest_metric_bucket=latest_metrics.get(key),
            interval=interval,
            recent_window=recent_window,
        )
        is not None
    }


def _latest_for_delivery(
    anomaly: MetricAnomaly,
    confirmation_only: set[uuid.UUID] | None,
    *,
    latest_metric_bucket: datetime | None,
    interval: timedelta | None,
    emission_lag: timedelta,
    recent_window: timedelta | None = None,
    anomaly_actual_count: float | None = None,
    anomaly_expected_count: float | None = None,
    scan_latest_bucket: datetime | None = None,
) -> bool:
    """Share one scan across rules without extending freshness for immediate rules."""

    def latest(bucket: datetime) -> bool:
        return (
            classify_signal_state(
                anomaly_bucket=bucket,
                latest_metric_bucket=latest_metric_bucket,
                interval=interval,
                recent_window=recent_window,
                emission_lag=emission_lag,
                anomaly_actual_count=anomaly_actual_count,
                anomaly_expected_count=anomaly_expected_count,
                scan_latest_bucket=scan_latest_bucket,
            )
            == "latest_scan"
        )

    if latest(anomaly.bucket):
        return True
    if confirmation_only is not None:
        confirmed = notification_bucket(anomaly)
        if confirmed != anomaly.bucket and latest(confirmed):
            confirmation_only.add(anomaly.id)
            return True
    return False


def _get_latest_active_anomalies(
    session: Session,
    config: ScanConfig,
    *,
    confirmation_only: set[uuid.UUID] | None = None,
) -> dict[tuple[str, str], MetricAnomaly]:
    latest_anomalies: dict[tuple[str, str], MetricAnomaly] = {}
    for anomaly in session.execute(
        _latest_anomaly_per_scope(
            MetricAnomaly.scan_config_id == config.id,
            (MetricAnomaly.event_id.is_(None)) | (Event.status != "archived"),
            join_event=True,
        )
    ).scalars():
        key = (anomaly.scope_type, anomaly.scope_ref)
        latest_anomalies.setdefault(key, anomaly)
    latest_metrics = _get_latest_metric_buckets(session, config.id, latest_anomalies.keys())

    interval = scan_interval_to_timedelta(config.interval)
    emission_lag = _emission_lag(interval, load_settling_delay(session, config.project_id))
    recent_window = _alert_recent_window(session, config.project_id)
    # The scan's liveness probe, for the outage re-check below. The newest bucket
    # ANY scope of this config has stored — the same quantity
    # ``monitoring_utils.latest_bucket_by_scan`` computes for the display path.
    scan_latest_bucket = _scan_latest_bucket(session, config.id)
    # Non-demo projects stay on the fixed 24h window; demos may widen via
    # ``_alert_recent_window``. Pass actual/expected counts and
    # ``scan_latest_bucket`` so the outage re-check keeps ongoing count-scope
    # outages open past ``max(24h, 3 * interval)`` (matching the UI and
    # preserving inbox acknowledgements). Closes automatically if the scan stops
    # collecting or if ``expected_count == 0``.
    return {
        key: anomaly
        for key, anomaly in latest_anomalies.items()
        if _latest_for_delivery(
            anomaly,
            confirmation_only,
            latest_metric_bucket=latest_metrics.get(key),
            interval=interval,
            emission_lag=emission_lag,
            recent_window=recent_window,
            anomaly_actual_count=anomaly.actual_count,
            anomaly_expected_count=anomaly.expected_count,
            scan_latest_bucket=scan_latest_bucket,
        )
    }


def _get_active_metric_anomaly_candidates(
    session: Session,
    project_id: uuid.UUID,
    *criteria: ColumnExpressionArgument[bool],
    confirmation_only: set[uuid.UUID] | None = None,
    scored_at: datetime | None = None,
) -> dict[tuple[str, str], MetricAnomaly]:
    """Return the latest active ``metric``-scope anomaly per monitored catalog metric.

    Filters via ``monitored_metric_criteria`` (excluding archived metrics) plus any
    extra ``MetricDefinition`` ``criteria``, classifying each project-global metric on
    its own ``metric_grids`` interval and settled head. ``scored_at`` is when the
    caller's own collection scored these metrics; without it the head counts as
    withheld for the whole settling allowance.
    """
    metric_grids_by_ref = {
        str(metric_id): grid
        for metric_id, grid in metric_grids(
            session.execute(
                metric_grid_stmt(
                    MetricDefinition.project_id == project_id,
                    *monitored_metric_criteria(),
                    *criteria,
                )
            ).all()
        ).items()
    }
    scope_refs = list(metric_grids_by_ref)
    if not scope_refs:
        return {}

    metric_ids = [uuid.UUID(ref) for ref in scope_refs]
    latest_value_buckets: dict[str, datetime] = {
        str(metric_definition_id): bucket
        for metric_definition_id, bucket in session.execute(
            select(MetricValue.metric_definition_id, sa_func.max(MetricValue.bucket))
            .where(MetricValue.metric_definition_id.in_(metric_ids))
            .group_by(MetricValue.metric_definition_id)
        ).all()
    }

    latest_anomalies: dict[str, MetricAnomaly] = {}
    for anomaly in session.execute(
        _latest_anomaly_per_scope(
            MetricAnomaly.scope_type == SCOPE_METRIC,
            MetricAnomaly.scope_ref.in_(scope_refs),
        )
    ).scalars():
        latest_anomalies.setdefault(anomaly.scope_ref, anomaly)

    settling_delay = load_settling_delay(session, project_id)
    recent_window = _alert_recent_window(session, project_id)
    intervals = {
        scope_ref: scan_interval_to_timedelta(grid.interval)
        for scope_ref, grid in metric_grids_by_ref.items()
    }

    def emission_lag(scope_ref: str) -> timedelta:
        if scored_at is None:
            return _emission_lag(intervals[scope_ref], settling_delay)
        return _scored_emission_lag(
            latest_value_buckets.get(scope_ref),
            metric_grids_by_ref[scope_ref].interval,
            scored_at=scored_at,
            settling=settling_delay,
        )

    # Non-demo candidates stay on fixed 24h; demos may widen via
    # ``_alert_recent_window``. Omit the outage re-check: catalog metrics lack a
    # scan liveness probe, and 0.0 on fractional metrics is a value, not silence.
    return {
        (SCOPE_METRIC, scope_ref): anomaly
        for scope_ref, anomaly in latest_anomalies.items()
        if _latest_for_delivery(
            anomaly,
            confirmation_only,
            latest_metric_bucket=latest_value_buckets.get(scope_ref),
            interval=intervals.get(scope_ref),
            emission_lag=emission_lag(scope_ref),
            recent_window=recent_window,
        )
    }


def live_candidate_rows(session: Session, config: ScanConfig) -> LiveRows:
    """Return live drift and regression row bounds for ``config``'s dispatch.

    Distribution drift checks only the newest settled bucket (held back by
    ``_emission_lag`` like volume detection) so partial head buckets do not alert
    and older buckets do not re-enter dispatch.
    """
    newest = select(sa_func.max(DistributionDrift.bucket)).where(
        DistributionDrift.scan_config_id == config.id
    )
    settled = newest_collected = session.scalar(newest)
    if newest_collected is not None:
        settled_until = newest_collected - _emission_lag(
            scan_interval_to_timedelta(config.interval),
            load_settling_delay(session, config.project_id),
        )
        settled = session.scalar(newest.where(DistributionDrift.bucket <= settled_until))
    return LiveRows(
        project_id=config.project_id,
        scan_config_id=config.id,
        now=datetime.now(UTC),
        settled_drift_bucket=settled,
    )


def _hours(delta: timedelta) -> float:
    return round(delta.total_seconds() / 3600, 1)


# Map freshness statuses to prefixed ``AlertDriftType`` enum members. Writing
# bare status strings violates the Postgres enum on delivery inserts.
FRESHNESS_DRIFT_TYPES: dict[str, str] = {
    STATUS_LATE: AlertDriftType.source_late.value,
    STATUS_OVERDUE: AlertDriftType.source_overdue.value,
}


def _get_source_freshness_candidates(
    session: Session,
    config: ScanConfig,
    now: datetime | None = None,
    *,
    statuses: frozenset[str] = HOLDING_STATUSES,
) -> dict[tuple[str, str], DriftAlertCandidate]:
    """Build at most one ``source_freshness`` candidate when ``config`` is late or overdue.

    Per-run dispatch accepts both statuses, ``freshness_sweep`` only ``overdue``;
    both use the key ``(source_freshness, <config id>)`` and so share one rule state.
    ``bucket`` is the stale timestamp, not ``now``: the send gate re-sends when the
    bucket advances. ``simulate_rule`` skips this scope: past freshness is not stored.
    """
    reference = to_utc(now) if now is not None else datetime.now(UTC)
    settling = load_settling_delay(session, config.project_id)
    freshness = compute_freshness(config, reference, settling=settling)
    # Same set the detector holds volume drops under, so "drops held" and
    # "data is late" can never disagree about a scan.
    if freshness.status not in HOLDING_STATUSES or freshness.status not in statuses:
        return {}
    interval = interval_delta(config.interval)
    if interval is None:
        # ``compute_freshness`` answers "unknown" without an interval; this is
        # the belt to that brace, since every threshold below needs it.
        return {}

    # ``compute_freshness`` already stamped both aware UTC.
    last_event_at = freshness.last_event_at
    last_collection_at = freshness.last_collection_at

    if freshness.status == STATUS_OVERDUE and last_collection_at is not None:
        allowed = overdue_threshold(interval)
        lag = reference - last_collection_at
        bucket = last_collection_at
        detail = (
            f"last collection {format_duration(lag)} ago "
            f"(expected every {format_duration(interval)})"
        )
    elif last_event_at is not None:
        allowed = late_threshold(interval, settling)
        lag = reference - last_event_at
        bucket = last_event_at
        detail = (
            f"newest event {format_duration(lag)} ago (expected within {format_duration(allowed)})"
        )
    else:
        return {}

    candidate = DriftAlertCandidate(
        id=config.id,
        scan_config_id=config.id,
        scope_type=SCOPE_SOURCE_FRESHNESS,
        scope_ref=str(config.id),
        event_id=None,
        event_type_id=None,
        bucket=bucket,
        direction="drop",
        actual_count=_hours(lag),
        expected_count=_hours(allowed),
        drift_field=trim_alert_text(config.name, max_length=255),
        drift_type=FRESHNESS_DRIFT_TYPES[freshness.status],
        sample_value=trim_alert_text(detail),
    )
    return {(candidate.scope_type, candidate.scope_ref): candidate}
