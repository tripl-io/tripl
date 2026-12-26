"""Recalculate ``ReleaseRegression`` and ``ReleaseComparability`` rows for a scan.

Loads the ``app_version_column`` breakdown series from ``EventMetricBreakdown``
and replaces the scan's rows; clears stale rows and exits when unconfigured.
Anchors on the newest stored bucket rather than the collection window so
historical replays refresh the current release verdict instead of overwriting it
with an older release. While the newest active release is young, still ramping
and clean, a comparable predecessor comparison that has findings is stored instead,
with ``handed_over`` set and ``latest_active_version`` naming the newest release
(``detect_release_regressions_by_scope`` owns that rule).
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from tripl.core.analyzers.anomaly_detector import SCOPE_EVENT, SCOPE_EVENT_TYPE
from tripl.core.analyzers.release_regression import (
    RegressionSettings,
    ReleaseRegressionReport,
    ReleaseRegressionResult,
    detect_release_regressions_by_scope,
)
from tripl.core.analyzers.version_activation import compile_prerelease_pattern, resolve_share_min
from tripl.models.event_metric_breakdown import EventMetricBreakdown
from tripl.models.project_anomaly_settings import ProjectAnomalySettings
from tripl.models.release_regression import ReleaseComparability, ReleaseRegression
from tripl.models.scan_config import ScanConfig
from tripl.worker.tasks.metrics.release_annotations import (
    fold_version_traffic,
    is_release,
    newest_version_bucket,
)

logger = logging.getLogger(__name__)


def _build_regression_settings(session: Session, config: ScanConfig) -> RegressionSettings:
    """Reuse the project's ``sigma_threshold`` for the regression significance
    test, and honor the scan's ``app_version_active_share_min`` and
    ``app_version_prerelease_pattern`` overrides so the analyzer decides
    eligibility on the same inputs the app-version series does; everything else
    stays at the model defaults."""
    share_min = resolve_share_min(config.app_version_active_share_min)
    prerelease_pattern = compile_prerelease_pattern(config.app_version_prerelease_pattern)
    project_settings = session.execute(
        select(ProjectAnomalySettings).where(ProjectAnomalySettings.project_id == config.project_id)
    ).scalar_one_or_none()
    if project_settings is None:
        return RegressionSettings(active_share_min=share_min, prerelease_pattern=prerelease_pattern)
    return RegressionSettings(
        sigma=project_settings.sigma_threshold,
        active_share_min=share_min,
        prerelease_pattern=prerelease_pattern,
    )


def _recalculate_release_regressions(session: Session, config: ScanConfig) -> int:
    """Recompute release regressions anchored on the scan's newest stored version bucket.

    Takes no window parameter so past-window replays cannot overwrite the live
    verdict read by ``candidates.load_release_regression_candidates``, while
    replays inside the live comparison window still refresh it.
    """
    # Regressions describe the current latest release (or, labelled, the one it
    # is handing over from), so we always recompute from scratch. Clearing first
    # also makes the no-op paths self-healing. The comparability verdicts go with
    # them: a stale "not comparable yet" outliving the pass that produced it is
    # the same lie in the other direction.
    session.execute(delete(ReleaseRegression).where(ReleaseRegression.scan_config_id == config.id))
    session.execute(
        delete(ReleaseComparability).where(ReleaseComparability.scan_config_id == config.id)
    )

    if not config.app_version_column or not config.interval:
        session.flush()
        return 0

    settings = _build_regression_settings(session, config)
    latest_bucket = newest_version_bucket(session, config)
    if latest_bucket is None:
        session.flush()
        return 0
    load_from = latest_bucket - timedelta(days=settings.window_days * 2)

    rows = session.execute(
        select(
            EventMetricBreakdown.event_id,
            EventMetricBreakdown.event_type_id,
            EventMetricBreakdown.breakdown_value,
            EventMetricBreakdown.is_other,
            EventMetricBreakdown.bucket,
            EventMetricBreakdown.count,
        ).where(
            EventMetricBreakdown.scan_config_id == config.id,
            EventMetricBreakdown.breakdown_column == config.app_version_column,
            EventMetricBreakdown.bucket >= load_from,
            # A no-op by construction — ``latest_bucket`` is the max of this very
            # predicate's rows — kept so the loaded slice reads as what it is:
            # ``[anchor - 2 * window_days, anchor]``.
            EventMetricBreakdown.bucket <= latest_bucket,
        )
    ).all()
    if not rows:
        session.flush()
        return 0

    # Event-level rows are the project-wide volume proxy; traffic that names no
    # release is in the maturity denominator but never a regression target. As a
    # "release" the blank version sorts lowest and becomes the baseline, so every
    # event only that traffic sends reads "missing in X vs ''".
    release_total_by_bucket, all_traffic_by_bucket = fold_version_traffic(
        (version, is_other, bucket, int(count))
        for event_id, _, version, is_other, bucket, count in rows
        if event_id is not None
    )
    event_counts: dict[str, dict[str, dict[datetime, int]]] = {}
    type_counts: dict[str, dict[str, dict[datetime, int]]] = {}
    event_id_by_ref: dict[str, uuid.UUID] = {}
    type_id_by_ref: dict[str, uuid.UUID] = {}

    for event_id, event_type_id, version, is_other, bucket, count in rows:
        if not is_release(version, is_other):
            continue
        if event_id is not None:
            ref = str(event_id)
            event_id_by_ref[ref] = event_id
            scope_buckets = event_counts.setdefault(ref, {}).setdefault(version, {})
        elif event_type_id is not None:
            ref = str(event_type_id)
            type_id_by_ref[ref] = event_type_id
            scope_buckets = type_counts.setdefault(ref, {}).setdefault(version, {})
        else:
            continue
        scope_buckets[bucket] = scope_buckets.get(bucket, 0) + int(count)

    def _persist(results: list[ReleaseRegressionResult], *, scope_type: str) -> int:
        for result in results:
            session.add(
                ReleaseRegression(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    scope_type=scope_type,
                    scope_ref=result.scope_ref,
                    event_id=(
                        event_id_by_ref[result.scope_ref] if scope_type == SCOPE_EVENT else None
                    ),
                    event_type_id=(
                        type_id_by_ref[result.scope_ref] if scope_type == SCOPE_EVENT_TYPE else None
                    ),
                    app_version_column=config.app_version_column,
                    version=result.version,
                    previous_version=result.previous_version,
                    kind=result.kind,
                    observed_count=result.observed_count,
                    expected_count=result.expected_count,
                    ratio=result.ratio,
                    share_prev=result.share_prev,
                    share_new=result.share_new,
                    release_share=result.release_share,
                    window_from=result.window_from,
                    window_to=result.window_to,
                )
            )
        return len(results)

    def _persist_verdict(report: ReleaseRegressionReport, *, scope_type: str) -> None:
        """Persist the comparability verdict on every pass, comparable or not.

        Writing affirmative rows distinguishes clean, non-comparable, and never-run.
        Per-scope rows share the release-level verdict and ``emerging_share``;
        hand-overs store the predecessor pair plus ``latest_active_version``.
        """
        session.add(
            ReleaseComparability(
                id=uuid.uuid4(),
                scan_config_id=config.id,
                scope_type=scope_type,
                app_version_column=config.app_version_column,
                version=report.version,
                previous_version=report.previous_version,
                latest_active_version=report.latest_active_version,
                latest_release_share=report.latest_release_share,
                handed_over=report.handed_over,
                comparable=report.comparable,
                reason=report.reason,
                emerging_share=report.emerging_share,
                max_emerging_share=settings.max_emerging_share,
            )
        )

    # Pass both partitions together so they share one comparability verdict:
    # event types coarsen events, so separate calls can let one persist rows
    # the other withholds.
    reports = detect_release_regressions_by_scope(
        release_total_by_bucket=release_total_by_bucket,
        all_traffic_by_bucket=all_traffic_by_bucket,
        scope_counts_by_scope_type={SCOPE_EVENT: event_counts, SCOPE_EVENT_TYPE: type_counts},
        latest_bucket=latest_bucket,
        settings=settings,
    )

    detected = 0
    for scope_type, report in reports.items():
        if not report.comparable:
            # Log withheld comparisons so zero rows are not misread as clean.
            # ``report.results`` still persists silent-event rows, and both
            # scopes log the shared release-level ``emerging_share``.
            logger.info(
                "release regression comparison withheld: scan=%s scope=%s reason=%s %s vs %s "
                "emerging_share=%.3f (bound %.3f); keeping %d missing-event row(s)",
                config.id,
                scope_type,
                report.reason,
                report.version,
                report.previous_version,
                report.emerging_share,
                settings.max_emerging_share,
                len(report.results),
            )
        if report.handed_over:
            logger.info(
                "release regression handed over: scan=%s scope=%s newest %s ramping at %.3f "
                "of traffic, nothing found; reporting %s vs %s with %d row(s)",
                config.id,
                scope_type,
                report.latest_active_version,
                report.latest_release_share or 0.0,
                report.version,
                report.previous_version,
                len(report.results),
            )
        _persist_verdict(report, scope_type=scope_type)
        detected += _persist(report.results, scope_type=scope_type)
    session.flush()
    return detected
