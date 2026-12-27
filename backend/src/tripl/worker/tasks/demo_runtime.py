"""Daily retention pruning for demo projects' observed history.

Demo collections read the shared demo warehouse and run through ordinary
scheduled collection. :func:`prune_demo_history` deletes observed rows older
than ``demo_warehouse_retention_days`` so tripl's database stays bounded by
demos times retention and matches ``metrics.demo_window.clamp_demo_window_start``.

Prunes series, anomalies, drifts, deliveries, release markers, previews,
notifications, and orphaned inbox/triage rows while keeping the authored plan,
user-drawn markers, and active mutes or inbox decisions. Also bounds frozen
legacy synthetic-source demos.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.orm import Session

from tripl.config import settings
from tripl.core.bucketing import to_utc
from tripl.jobs.catalog import PRUNE_DEMO_HISTORY
from tripl.jobs.db import _get_sync_session
from tripl.models.alert_correlation_state import AlertCorrelationState
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_delivery_item import AlertDeliveryItem
from tripl.models.alert_owner_notification import AlertOwnerNotification
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.anomaly_settings_dry_run_job import AnomalySettingsDryRunJob
from tripl.models.chart_annotation import ChartAnnotation
from tripl.models.coverage_metric import CoverageMetric
from tripl.models.distribution_drift import DistributionDrift
from tripl.models.domain_enums import (
    AlertInboxStatus,
    ChartAnnotationSource,
    MetricScopeType,
    ProjectGenerationStatus,
    SignalTriageAction,
)
from tripl.models.event_metric import EventMetric
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.incident_summary import IncidentSummary
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_anomaly_attribution import MetricAnomalyAttribution
from tripl.models.metric_baseline import MetricBaseline
from tripl.models.metric_breakdown_anomaly import MetricBreakdownAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.metric_value_breakdown import MetricValueBreakdown
from tripl.models.notification import Notification
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_dry_run_job import ScanDryRunJob
from tripl.models.scan_job import ScanJob
from tripl.models.scan_preview_job import ScanPreviewJob
from tripl.models.schema_drift import SchemaDrift
from tripl.models.signal_triage import SignalTriage
from tripl.services.signals.anomaly_lock import lock_project_anomalies
from tripl.worker.registry import worker_task
from tripl.worker.utils.advisory_lock import release_advisory_lock, try_acquire_advisory_lock

logger = logging.getLogger(__name__)

# Stable log event name so a per-demo prune failure is greppable in aggregated
# logs even though the sweep swallows it to keep pruning the other demos.
DEMO_PRUNE_FAILED_EVENT = "demo.runtime.prune_failed"

# One sweep at a time. Distinct from the metrics dispatchers (…017 / …018), the
# digest flusher (…019) and the overdue-source sweep (…020).
_PRUNE_DEMOS_ADVISORY_LOCK_KEY = 4_021_968_021


def demo_retention_cutoff(now: datetime) -> datetime:
    """The oldest instant a demo keeps: the warehouse's retention, on the hour."""
    hour = to_utc(now).replace(minute=0, second=0, microsecond=0)
    return hour - timedelta(days=settings.demo_warehouse_retention_days)


@worker_task(PRUNE_DEMO_HISTORY)
def prune_demo_history(now: datetime | None = None) -> dict[str, object]:
    """Delete observed rows older than demo retention for every ready demo project.

    Includes paused demos (skipping seeding or failed shells). Accepts ``now``
    for test clocks.
    """
    tick_now = to_utc(now) if now is not None else datetime.now(UTC)
    cutoff = demo_retention_cutoff(tick_now)
    session = _get_sync_session()
    lock_conn, acquired = try_acquire_advisory_lock(session, _PRUNE_DEMOS_ADVISORY_LOCK_KEY)
    if not acquired:
        logger.info("prune_demo_history: another sweep holds the lock; skipping")
        session.close()
        return {"running": True, "pruned": 0, "failed": 0}
    pruned = 0
    failed = 0
    try:
        candidates = session.execute(
            select(Project.id, Project.slug).where(
                Project.is_demo.is_(True),
                Project.generation_status == ProjectGenerationStatus.ready.value,
            )
        ).all()
        # End the read transaction: each demo is pruned in a transaction of its own.
        session.rollback()
        for project_id, slug in candidates:
            try:
                _prune_retention(session, project_id, cutoff)
                session.commit()
                pruned += 1
            except Exception:
                logger.exception("%s slug=%s", DEMO_PRUNE_FAILED_EVENT, slug)
                session.rollback()
                failed += 1
        logger.info(
            "prune_demo_history: %d demos pruned before %s, %d failed",
            pruned,
            cutoff.isoformat(),
            failed,
        )
        return {"pruned": pruned, "failed": failed, "cutoff": cutoff.isoformat()}
    finally:
        release_advisory_lock(lock_conn, _PRUNE_DEMOS_ADVISORY_LOCK_KEY, name="prune_demo_history")
        session.close()


def _prune_retention(session: Session, project_id: uuid.UUID, cutoff: datetime) -> None:
    """Delete one demo's observed rows older than ``cutoff`` (caps DB growth).

    Children are deleted before their parents explicitly rather than left to
    ``ON DELETE CASCADE``: SQLite (the unit suite) does not enforce foreign
    keys, and an orphaned child is a row a later read joins to nothing.
    """
    # Taken before deleting metric_anomalies and updating alert_rule_states; each
    # demo commits in its own transaction so two project locks are never held together.
    lock_project_anomalies(session, project_id)
    config_ids = list(
        session.execute(select(ScanConfig.id).where(ScanConfig.project_id == project_id))
        .scalars()
        .all()
    )
    if config_ids:
        old_anomalies = select(MetricAnomaly.id).where(
            MetricAnomaly.scan_config_id.in_(config_ids), MetricAnomaly.bucket < cutoff
        )
        session.execute(
            delete(MetricAnomalyAttribution).where(
                MetricAnomalyAttribution.anomaly_id.in_(old_anomalies)
            )
        )
        for model in (
            EventMetric,
            EventMetricBreakdown,
            CoverageMetric,
            MetricAnomaly,
            MetricBreakdownAnomaly,
            # The chart band every scored bucket writes.
            MetricBaseline,
            DistributionDrift,
        ):
            session.execute(
                delete(model).where(
                    model.scan_config_id.in_(config_ids),
                    model.bucket < cutoff,
                )
            )
        # A schema drift the warehouse still shows is re-detected (its
        # ``detected_at`` refreshes) on every catalog run, so only one the
        # warehouse stopped showing ages past the horizon.
        session.execute(
            delete(SchemaDrift).where(
                SchemaDrift.scan_config_id.in_(config_ids), SchemaDrift.detected_at < cutoff
            )
        )
        session.execute(
            delete(ScanJob).where(
                ScanJob.scan_config_id.in_(config_ids), ScanJob.created_at < cutoff
            )
        )

    # The inbox lists an incident from its delivery items, so an incident whose
    # last delivery is pruned can no longer be opened, and a mute that never
    # lapses could not be lifted from the UI. Deliveries that carry such a
    # group stay while the mute is in force (a mute that lapsed before the
    # horizon is pruned with the rest). A muted incident writes no new
    # deliveries, so what stays is bounded by the plan's rules and scopes.
    muted_groups = select(AlertCorrelationState.correlation_group_id).where(
        AlertCorrelationState.project_id == project_id,
        AlertCorrelationState.status == AlertInboxStatus.muted.value,
        or_(
            AlertCorrelationState.muted_until.is_(None),
            AlertCorrelationState.muted_until >= cutoff,
        ),
    )
    muted_deliveries = select(AlertDeliveryItem.delivery_id).where(
        AlertDeliveryItem.correlation_group_id.in_(muted_groups)
    )
    old_deliveries = select(AlertDelivery.id).where(
        AlertDelivery.project_id == project_id,
        AlertDelivery.created_at < cutoff,
        AlertDelivery.id.not_in(muted_deliveries),
    )
    session.execute(
        update(AlertRuleState)
        .where(AlertRuleState.last_notified_delivery_id.in_(old_deliveries))
        .values(last_notified_delivery_id=None)
    )
    session.execute(
        delete(AlertOwnerNotification).where(AlertOwnerNotification.delivery_id.in_(old_deliveries))
    )
    session.execute(
        delete(AlertDeliveryItem).where(AlertDeliveryItem.delivery_id.in_(old_deliveries))
    )
    session.execute(delete(AlertDelivery).where(AlertDelivery.id.in_(old_deliveries)))

    # Catalog metric values for THIS project (both scan-scoped and NULL-scoped).
    metric_ids = select(MetricDefinition.id).where(MetricDefinition.project_id == project_id)
    session.execute(
        delete(MetricValueBreakdown).where(
            MetricValueBreakdown.metric_definition_id.in_(metric_ids),
            MetricValueBreakdown.bucket < cutoff,
        )
    )
    session.execute(
        delete(MetricValue).where(
            MetricValue.metric_definition_id.in_(metric_ids), MetricValue.bucket < cutoff
        )
    )
    _prune_metric_scope_anomalies(session, project_id, cutoff)
    _prune_inbox_leftovers(session, project_id, cutoff)
    _prune_signal_triage(session, project_id, cutoff)
    # A release marker is redrawn only while its activation sits inside the
    # loaded slice (``RELEASE_ANNOTATION_LOOKBACK``, shorter than the horizon),
    # so one older than the horizon is never drawn again and marks a bucket no
    # chart of the demo shows. Markers a person drew (``manual``) or a client
    # posted (``api``) are theirs and stay.
    session.execute(
        delete(ChartAnnotation).where(
            ChartAnnotation.project_id == project_id,
            ChartAnnotation.source == ChartAnnotationSource.release.value,
            ChartAnnotation.bucket < cutoff,
        )
    )
    # A visitor's previews and dry runs: answers read once. The maintenance
    # cleanup takes them after a week instance-wide; this keeps a demo bounded
    # by the horizon even where that retention is set longer.
    for preview_model in (ScanPreviewJob, ScanDryRunJob, AnomalySettingsDryRunJob):
        session.execute(
            delete(preview_model).where(
                preview_model.project_id == project_id,
                func.coalesce(
                    preview_model.completed_at, preview_model.updated_at, preview_model.created_at
                )
                < cutoff,
            )
        )
    # The bell's history. A signal is announced again only within a few days
    # (``notification_producers.ALREADY_TOLD_WINDOW``) and throttled within
    # hours, so nothing reads a notification this old but the bell itself,
    # and what it points at (an anomaly, a delivery) is pruned above.
    session.execute(
        delete(Notification).where(
            Notification.project_id == project_id, Notification.created_at < cutoff
        )
    )


def _prune_metric_scope_anomalies(
    session: Session, project_id: uuid.UUID, cutoff: datetime
) -> None:
    """Delete project-global ``metric`` anomalies and attributions older than ``cutoff``.

    Metric-scope anomalies store ``scan_config_id=NULL`` and ``scope_ref`` as
    metric UUID text, so scan-scoped pruning skips them. Compares Python strings
    rather than SQL CAST because SQLite stores UUIDs without dashes.
    """
    metric_refs = [
        str(metric_id)
        for metric_id in session.execute(
            select(MetricDefinition.id).where(MetricDefinition.project_id == project_id)
        ).scalars()
    ]
    if not metric_refs:
        return
    old_metric_anomalies = (
        MetricAnomaly.scan_config_id.is_(None),
        MetricAnomaly.scope_type == MetricScopeType.metric.value,
        MetricAnomaly.scope_ref.in_(metric_refs),
        MetricAnomaly.bucket < cutoff,
    )
    session.execute(
        delete(MetricAnomalyAttribution).where(
            MetricAnomalyAttribution.anomaly_id.in_(
                select(MetricAnomaly.id).where(*old_metric_anomalies)
            )
        )
    )
    session.execute(delete(MetricAnomaly).where(*old_metric_anomalies))


def _prune_inbox_leftovers(session: Session, project_id: uuid.UUID, cutoff: datetime) -> None:
    """Delete inbox states and cached summaries whose every delivery is pruned.

    Run after delivery pruning. Delete only ``open`` states and mutes lapsed before
    ``cutoff``. An acknowledged, resolved, false-positive or active muted state blocks
    deliveries, so it only looks orphaned. Deleting it pages the visitor again.
    """
    live_groups = (
        select(AlertDeliveryItem.correlation_group_id)
        .join(AlertDelivery, AlertDelivery.id == AlertDeliveryItem.delivery_id)
        .where(
            AlertDelivery.project_id == project_id,
            AlertDeliveryItem.correlation_group_id.is_not(None),
        )
    )
    session.execute(
        delete(AlertCorrelationState).where(
            AlertCorrelationState.project_id == project_id,
            AlertCorrelationState.correlation_group_id.not_in(live_groups),
            AlertCorrelationState.updated_at < cutoff,
            or_(
                AlertCorrelationState.last_seen_at.is_(None),
                AlertCorrelationState.last_seen_at < cutoff,
            ),
            or_(
                AlertCorrelationState.status == AlertInboxStatus.open.value,
                and_(
                    AlertCorrelationState.status == AlertInboxStatus.muted.value,
                    AlertCorrelationState.muted_until.is_not(None),
                    AlertCorrelationState.muted_until < cutoff,
                ),
            ),
        )
    )
    session.execute(
        delete(IncidentSummary).where(
            IncidentSummary.project_id == project_id,
            IncidentSummary.correlation_group_id.not_in(live_groups),
            IncidentSummary.updated_at < cutoff,
        )
    )


def _prune_signal_triage(session: Session, project_id: uuid.UUID, cutoff: datetime) -> None:
    """Delete signal triage for pruned buckets and mutes lapsed before ``cutoff``.

    Preserves indefinite or active mutes and leaves visitor chart markers intact
    (their foreign key sets ``annotation_id`` to NULL).
    """
    session.execute(
        delete(SignalTriage).where(
            SignalTriage.project_id == project_id,
            or_(
                and_(SignalTriage.bucket.is_not(None), SignalTriage.bucket < cutoff),
                and_(
                    SignalTriage.action == SignalTriageAction.muted.value,
                    SignalTriage.muted_until.is_not(None),
                    SignalTriage.muted_until < cutoff,
                ),
            ),
        )
    )
