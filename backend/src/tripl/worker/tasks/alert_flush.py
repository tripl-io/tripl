"""Deliver buffered alerts on each destination's cron cadence.

Buffered rows in ``alert_pending_items`` are deleted by id in the transaction that
inserts the ``AlertDelivery`` rows, so none is lost or delivered twice. Do not claim
rows by a time window: ``created_at`` is the inserting transaction's start, so a row
that commits late would fall in a window already flushed.
Each cron window is claimed by compare-and-set on ``last_flushed_at``, because the
advisory lock does nothing outside PostgreSQL. ``alerting_destinations.update_destination``
splits the buffer when a cadence is cleared: unnotified scopes are dropped for immediate
dispatch, and scopes already notified drain here. The buffer keeps one row per destination
and incident. A scope that went quiet still ships: a digest lists what fired in the window.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from tripl.alerting_matching import (
    SCOPE_PROPERTY_DRIFT,
    SCOPE_VARIABLE_VALUE_DRIFT,
    AlertMatchCandidate,
    DriftAlertCandidate,
    rule_matches_anomaly,
)
from tripl.core.alert_schedule import previous_fire_at
from tripl.core.bucketing import optional_to_utc
from tripl.core.drift_ownership import (
    PROPERTY_DRIFT_SCANS,
    VALUE_DRIFT_SCANS,
    DriftScanTable,
    current_owner_clause,
    load_drift_owners,
)
from tripl.jobs.catalog import FLUSH_DUE_ALERT_DIGESTS
from tripl.jobs.db import _get_sync_session
from tripl.models.alert_delivery import AlertDelivery
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_pending_item import AlertPendingItem
from tripl.models.alert_rule import AlertRule
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.services.alerting.candidates import build_event_type_by_event_id
from tripl.services.alerting.send_queue import (
    COMBINABLE_CHANNELS,
    queue_delivery,
    queue_digest,
)
from tripl.services.orgs.active_org_scope import in_active_org
from tripl.worker.registry import worker_task
from tripl.worker.tasks.metrics.dispatch import (
    _create_delivery,
    _suppressed_correlation_group_ids,
)
from tripl.worker.tasks.metrics.urls import _get_project_slug
from tripl.worker.utils.advisory_lock import release_advisory_lock, try_acquire_advisory_lock

logger = logging.getLogger(__name__)

_DRIFT_SCANS_BY_SCOPE: dict[str, DriftScanTable[Any, Any]] = {
    SCOPE_PROPERTY_DRIFT: PROPERTY_DRIFT_SCANS,
    SCOPE_VARIABLE_VALUE_DRIFT: VALUE_DRIFT_SCANS,
}

# Distinct from the two metrics dispatchers (4_021_968_017 / _018) so the
# flusher never contends with them and none of the three can starve another.
_ALERT_FLUSH_ADVISORY_LOCK_KEY = 4_021_968_019

# Backstop expiry for buffered rows, whatever the destination's cadence. A reading of
# the same or a later bucket refreshes ``updated_at``. A scope that goes quiet is dropped
# undelivered if no digest claims its row within this time, even on a valid sparse cron.
# ``alerting_destinations.update_destination`` handles disable and cadence clears.
PENDING_ITEM_MAX_AGE = timedelta(days=14)


def _sweep_aged_buffer(session: Session, *, now: datetime) -> int:
    cutoff = now - PENDING_ITEM_MAX_AGE
    result = session.execute(delete(AlertPendingItem).where(AlertPendingItem.updated_at < cutoff))
    removed = int(getattr(result, "rowcount", 0) or 0)
    if removed:
        logger.warning(
            "Dropped %d alert buffer rows older than %s — their destination's "
            "cadence has not fired in that time",
            removed,
            PENDING_ITEM_MAX_AGE,
        )
    return removed


def _rehydrate(row: AlertPendingItem) -> DriftAlertCandidate:
    """Rebuild a ``DriftAlertCandidate`` from a buffered ``AlertPendingItem``.

    Headline and delta use the peak bucket when stored, else the latest reading.
    The span covers only the latest unbroken run, so the peak can lie before
    ``span_from``. ``id`` is provenance only.
    """
    bucket, actual, expected = row.bucket, row.actual_count, row.expected_count
    if (
        row.peak_bucket is not None
        and row.peak_actual_count is not None
        and row.peak_expected_count is not None
    ):
        bucket, actual, expected = row.peak_bucket, row.peak_actual_count, row.peak_expected_count
    return DriftAlertCandidate(
        id=row.source_anomaly_id or row.id,
        scan_config_id=row.scan_config_id,
        scope_type=row.scope_type,
        scope_ref=row.scope_ref,
        event_id=row.event_id,
        event_type_id=row.event_type_id,
        bucket=bucket,
        direction=row.direction,
        actual_count=actual,
        expected_count=expected,
        drift_field=row.drift_field,
        drift_type=row.drift_type,
        sample_value=row.sample_value,
        window_from=row.window_from,
        span_from=row.run_started_at or row.bucket,
        span_to=row.bucket,
        anomalous_buckets=row.anomalous_bucket_count,
        episodes=row.episode_count,
    )


def _build_digest(
    session: Session,
    destination: AlertDestination,
    *,
    now: datetime,
) -> list[uuid.UUID]:
    """Claim this destination's buffer and mint deliveries from it.

    Returns the new delivery ids. Caller commits; this function performs no
    commit of its own, because the claim (the DELETE) and the deliveries have
    to land or roll back together.
    """
    claimed = list(
        session.execute(
            select(AlertPendingItem)
            .where(AlertPendingItem.destination_id == destination.id)
            # Plain FOR UPDATE, not SKIP LOCKED: ``collect_metrics`` may be updating
            # a locked row, and skipping it would leave a firing scope out of this
            # digest. The wait ends when that transaction does.
            .with_for_update()
            # Deterministic input order, so the payload_snapshot JSON, the
            # AlertDeliveryItem rows and the rendered message — all three built
            # from this one list — agree with each other.
            .order_by(AlertPendingItem.bucket, AlertPendingItem.scope_name, AlertPendingItem.id)
        )
        .scalars()
        .all()
    )
    if not claimed:
        return []

    claimed_ids = [row.id for row in claimed]
    suppressed = _suppressed_correlation_group_ids(session, project_id=destination.project_id)
    project_slug = _get_project_slug(session, destination.project_id)

    rules = {
        rule.id: rule
        for rule in session.execute(
            select(AlertRule).where(AlertRule.id.in_({row.rule_id for row in claimed}))
        ).scalars()
    }
    configs = {
        config.id: config
        for config in session.execute(
            select(ScanConfig).where(
                ScanConfig.id.in_(
                    # A project-global scope stores NULL, and NULL is not an id to
                    # resolve — including it would only widen the IN list with a
                    # value that can never match.
                    {row.scan_config_id for row in claimed if row.scan_config_id is not None}
                )
            )
        ).scalars()
    }

    # One delivery per (rule, scan config), matching the immediate path so
    # per-rule templates stay intact. A rule's project-global scopes share the NULL group.
    grouped: dict[tuple[uuid.UUID, uuid.UUID | None], list[AlertPendingItem]] = defaultdict(list)
    for row in claimed:
        grouped[(row.rule_id, row.scan_config_id)].append(row)

    delivery_ids: list[uuid.UUID] = []
    for (rule_id, scan_config_id), rows in grouped.items():
        rule = rules.get(rule_id)
        config = None if scan_config_id is None else configs.get(scan_config_id)
        if rule is None or (scan_config_id is not None and config is None):
            # Either the rule or the scan was deleted while these alerts waited.
            # The rows are still claimed and deleted below, so this cannot loop.
            continue
        # Re-check enabled and mute at flush time; skipping drops these claimed
        # rows at the delete below rather than deferring them past the mute.
        # Mirrors the mute check in ``dispatch.dispatch_candidates_for_rule``.
        if not rule.enabled:
            continue
        muted_until = optional_to_utc(rule.muted_until)
        if muted_until is not None and muted_until > now:
            continue

        # Filter on the stored ``correlation_group_id`` rather than recomputing
        # it so Inbox mutes silence both digest and immediate paths identically.
        live = [row for row in rows if row.correlation_group_id not in suppressed]
        if not live:
            continue

        # Re-match against the rule's current thresholds using each row's latest
        # reading (not peak) so edits made during the hold window take effect;
        # misses are dropped with the claimed rows. ``confirm_hourly_anomalies``
        # is evaluated at buffer time only.
        # Held property and value drifts store no scan, so a scan-bound rule matches on owners.
        owners_by_scope = (
            {}
            if rule.scan_config_id is None
            else {
                scope_type: load_drift_owners(
                    session,
                    table,
                    [
                        row.source_anomaly_id
                        for row in live
                        if row.scope_type == scope_type and row.source_anomaly_id is not None
                    ],
                    current_owner_clause(table, now),
                )
                for scope_type, table in _DRIFT_SCANS_BY_SCOPE.items()
            }
        )
        latest = [
            replace(
                _rehydrate(row),
                bucket=row.bucket,
                actual_count=row.actual_count,
                expected_count=row.expected_count,
                owner_scan_config_ids=(
                    frozenset(owners_by_scope[row.scope_type].get(row.source_anomaly_id, ()))
                    if row.source_anomaly_id is not None and row.scope_type in owners_by_scope
                    else None
                ),
            )
            for row in live
        ]
        event_type_by_event_id = build_event_type_by_event_id(session, latest)
        before = len(live)
        live = [
            row
            for row, candidate in zip(live, latest, strict=True)
            if rule_matches_anomaly(rule, candidate, event_type_by_event_id=event_type_by_event_id)
        ]
        # A silent drop would leave ``alerts_buffered`` and ``alerts_queued``
        # unreconcilable after a rule edit, so say how many went and why.
        if len(live) < before:
            logger.info(
                "flush_due_alert_digests: dropped %d held line(s) for rule %s that no "
                "longer match it as saved",
                before - len(live),
                rule.id,
            )
        if not live:
            continue

        candidates: list[AlertMatchCandidate] = [_rehydrate(row) for row in live]
        delivery_ids.append(
            _create_delivery(
                session,
                config,
                project_slug=project_slug,
                rule=rule,
                destination=destination,
                anomalies=candidates,
                scope_names={(row.scope_type, row.scope_ref): row.scope_name for row in live},
                correlation_by_anomaly={
                    id(candidate): row.correlation_group_id
                    for candidate, row in zip(candidates, live, strict=True)
                },
                # A digest is not the product of any one scan job — its rows
                # come from however many collections happened in the window —
                # so it claims none.
                scan_job_id=None,
                digest=True,
                # The collection that last wrote each line's numbers scored
                # them; the flush only ships them. ``updated_at`` is stamped
                # by hand on every upsert that changes the row, and on insert
                # it defaults to the insert time.
                detected_at_by_anomaly={
                    id(candidate): row.updated_at or row.created_at
                    for candidate, row in zip(candidates, live, strict=True)
                    if (row.updated_at or row.created_at) is not None
                },
            )
        )

    # Delete exactly what was claimed, by id. NEVER by destination_id: a row
    # that committed between the SELECT above and this statement would be
    # destroyed without ever being delivered, and it would be unrecoverable.
    session.execute(delete(AlertPendingItem).where(AlertPendingItem.id.in_(claimed_ids)))
    return delivery_ids


def _queue_digest_sends(
    session: Session, destination: AlertDestination, delivery_ids: list[uuid.UUID]
) -> None:
    """Queue flushed deliveries as one combined digest or separate sends.

    Combines only when more than one distinct rule is present: one rule watching
    multiple scans stays on per-delivery sends to avoid duplicate rule banners.
    """
    minted = session.execute(
        select(AlertDelivery.rule_id, AlertDelivery.created_at).where(
            AlertDelivery.id.in_(delivery_ids)
        )
    ).all()
    if destination.type in COMBINABLE_CHANNELS and len({row.rule_id for row in minted}) > 1:
        queue_digest(
            session,
            delivery_ids,
            destination_id=destination.id,
            created_at=minted[0].created_at,
        )
        return
    for delivery_id in delivery_ids:
        queue_delivery(session, delivery_id)


@worker_task(FLUSH_DUE_ALERT_DIGESTS)
def flush_due_alert_digests() -> dict[str, int]:
    """Send the digest for every destination whose cadence has come round."""
    session = _get_sync_session()
    lock_conn, acquired = try_acquire_advisory_lock(session, _ALERT_FLUSH_ADVISORY_LOCK_KEY)
    if not acquired:
        logger.info("flush_due_alert_digests: another run holds the lock; skipping this tick")
        session.close()
        return {"checked": 0, "flushed": 0, "deliveries": 0, "swept": 0}

    checked = 0
    flushed = 0
    delivered = 0
    swept = 0
    try:
        now = datetime.now(UTC)
        swept = _sweep_aged_buffer(session, now=now)
        session.commit()

        # Drain rows left on destinations whose cadence was cleared.
        # ``alerting_destinations.update_destination`` already dropped unnotified
        # scopes (which the immediate path delivers); remaining rows are stamped
        # scopes blocked by cooldown or late commits from in-flight collections.
        # Do not filter on ``last_notified_at``: state rows lack direction and
        # would drop an unrelated direction on the same scope.
        draining = (
            session.execute(
                select(AlertDestination)
                .join(AlertPendingItem, AlertPendingItem.destination_id == AlertDestination.id)
                .where(
                    AlertDestination.enabled.is_(True),
                    AlertDestination.delivery_schedule_cron.is_(None),
                    in_active_org(AlertDestination.project_id),
                )
                .order_by(AlertDestination.id)
                .distinct()
            )
            .scalars()
            .all()
        )
        for destination in draining:
            try:
                delivery_ids = _build_digest(session, destination, now=now)
                _queue_digest_sends(session, destination, delivery_ids)
            except Exception:
                session.rollback()
                logger.exception("Failed to drain buffer for destination %s", destination.id)
                continue
            destination.last_flushed_at = None
            session.commit()
            if delivery_ids:
                flushed += 1
                delivered += len(delivery_ids)

        rows = session.execute(
            select(AlertDestination, Project.timezone)
            .join(Project, Project.id == AlertDestination.project_id)
            .where(
                AlertDestination.enabled.is_(True),
                AlertDestination.delivery_schedule_cron.isnot(None),
                in_active_org(AlertDestination.project_id),
            )
            .order_by(AlertDestination.id)
        ).all()

        for destination, project_timezone in rows:
            checked += 1
            cron = destination.delivery_schedule_cron
            if cron is None:  # pragma: no cover - filtered in SQL
                continue
            last = optional_to_utc(destination.last_flushed_at)

            if last is None:
                # First tick after a cadence was attached: adopt the clock and
                # send nothing. Anything already buffered waits for the next
                # real fire rather than being dumped now. A compare-and-set so
                # two workers cannot both adopt. (The API stamps this when the
                # schedule is set, so this is defence, not the usual path.)
                session.execute(
                    update(AlertDestination)
                    .where(
                        AlertDestination.id == destination.id,
                        AlertDestination.last_flushed_at.is_(None),
                    )
                    .values(last_flushed_at=now)
                    .execution_options(synchronize_session=False)
                )
                session.commit()
                continue

            try:
                fire_at = previous_fire_at(cron, tz_name=project_timezone, now=now, not_before=last)
            except ValueError:
                # One unusable expression must not stop every other
                # destination's digest. It is already rejected at write time,
                # so reaching here means the row predates that validation.
                logger.exception(
                    "Destination %s has an unusable delivery schedule %r", destination.id, cron
                )
                continue
            if fire_at is None or fire_at <= last:
                continue

            # (A) Claim the window by compare-and-set on ``fire_at`` (not ``now``)
            # so concurrent workers computing the same window cannot both flush.
            # On an autumn DST fold ``_utc_instants`` yields two distinct UTC
            # instants an hour apart; each fires once and claims only new rows.
            claimed_window = int(
                getattr(
                    session.execute(
                        update(AlertDestination)
                        .where(
                            AlertDestination.id == destination.id,
                            AlertDestination.last_flushed_at < fire_at,
                        )
                        .values(last_flushed_at=fire_at)
                        .execution_options(synchronize_session=False)
                    ),
                    "rowcount",
                    0,
                )
                or 0
            )
            if claimed_window != 1:
                session.rollback()
                continue

            # (B) Claim the CONTENT, in the same transaction.
            try:
                delivery_ids = _build_digest(session, destination, now=now)
                _queue_digest_sends(session, destination, delivery_ids)
            except Exception:
                # Roll the watermark back with everything else: advancing it
                # while the rows stayed buffered would mean a full cadence
                # period of silence for alerts that were ready to go.
                session.rollback()
                logger.exception("Failed to build digest for destination %s", destination.id)
                continue

            # (C) One commit for the watermark, the deliveries, their send jobs
            # and the claim.
            session.commit()

            if not delivery_ids:
                # Empty window: no message, and the watermark still advanced —
                # mandatory, or the first alert to arrive would find the window
                # still "due" and flush within a minute, turning a daily
                # destination back into a near-immediate one.
                continue
            flushed += 1
            delivered += len(delivery_ids)

        return {
            "checked": checked,
            "flushed": flushed,
            "deliveries": delivered,
            "swept": swept,
        }
    finally:
        release_advisory_lock(
            lock_conn, _ALERT_FLUSH_ADVISORY_LOCK_KEY, name="flush_due_alert_digests"
        )
        session.close()
