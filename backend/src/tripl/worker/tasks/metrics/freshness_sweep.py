"""Periodic sweep alerting on scheduled scans that stopped collecting.

Routes ``source_freshness`` candidates through ``dispatch.dispatch_candidates_for_rule``
when no collection run executes per-run dispatch.

* Emits ``overdue`` only; ``late`` stays with per-run dispatch. Both use the state
  key ``(source_freshness, <config id>)``, so they share one incident and cooldown.
  A late scan that becomes overdue may alert again after the cooldown.
* Opens and advances rule states but never closes them: closing belongs to
  per-run dispatch on the next successful collection to avoid racing and flapping.
* ``bucket`` is ``last_collection_at`` (constant while stopped), so each outage
  alerts once.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from functools import partial

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from tripl.alerting_matching import AlertMatchCandidate, rule_matches_anomaly
from tripl.core.bucketing import to_utc
from tripl.jobs.catalog import SWEEP_OVERDUE_SOURCES
from tripl.jobs.db import _get_sync_session
from tripl.models.alert_destination import AlertDestination
from tripl.models.alert_rule import AlertRule
from tripl.models.alert_rule_state import AlertRuleState
from tripl.models.data_source import DataSource, DBType
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.services.alerting.candidates import build_alert_scope_names
from tripl.services.alerting.send_queue import queue_delivery
from tripl.services.orgs.active_org_scope import project_in_active_org
from tripl.services.scans.source_freshness import STATUS_OVERDUE
from tripl.worker.registry import worker_task
from tripl.worker.tasks._demo_pause import is_demo_paused
from tripl.worker.tasks.metrics.alert_payload import _load_enabled_alert_destinations
from tripl.worker.tasks.metrics.dispatch import (
    _suppressed_correlation_group_ids,
    dispatch_candidates_for_rule,
)
from tripl.worker.tasks.metrics.signals import _get_source_freshness_candidates
from tripl.worker.tasks.metrics.urls import _get_project_slug
from tripl.worker.utils.advisory_lock import release_advisory_lock, try_acquire_advisory_lock

logger = logging.getLogger(__name__)

# Distinct from the metrics dispatchers (…017 / …018) and the digest flusher
# (…019) so none of them can starve another.
_FRESHNESS_SWEEP_ADVISORY_LOCK_KEY = 4_021_968_020

_OVERDUE_ONLY: frozenset[str] = frozenset({STATUS_OVERDUE})


def _sweep_candidate_configs(session: Session, *, now: datetime) -> list[ScanConfig]:
    """Return scheduled scan configs in projects with an active freshness alert rule.

    Requires ``interval`` and ``time_column`` (matching ``check_metrics_due``)
    and an enabled ``include_source_freshness`` rule on an enabled destination;
    skips paused demos and legacy ``synthetic`` demos.
    """
    has_freshness_rule = exists(
        select(AlertRule.id)
        .join(AlertDestination, AlertDestination.id == AlertRule.destination_id)
        .where(
            AlertDestination.project_id == ScanConfig.project_id,
            AlertDestination.enabled.is_(True),
            AlertRule.enabled.is_(True),
            AlertRule.include_source_freshness.is_(True),
        )
    )
    rows = session.execute(
        select(
            ScanConfig,
            Project.is_demo,
            Project.demo_seeded_at,
            Project.demo_last_accessed_at,
        )
        .join(Project, Project.id == ScanConfig.project_id)
        .join(DataSource, DataSource.id == ScanConfig.data_source_id)
        .where(
            ScanConfig.interval.isnot(None),
            ScanConfig.time_column.isnot(None),
            has_freshness_rule,
            ~(Project.is_demo.is_(True) & (DataSource.db_type == DBType.synthetic)),
            project_in_active_org(),
        )
        .order_by(ScanConfig.id)
    ).all()
    return [
        config
        for config, is_demo, seeded_at, last_accessed in rows
        if not (is_demo and is_demo_paused(seeded_at, last_accessed, now))
    ]


def _load_rule_state(
    session: Session, rule_id: uuid.UUID, config_id: uuid.UUID, key: tuple[str, str]
) -> AlertRuleState | None:
    """One config-partitioned scope's state; a freshness scope is never project-global."""
    scope_type, scope_ref = key
    return session.execute(
        select(AlertRuleState).where(
            AlertRuleState.rule_id == rule_id,
            AlertRuleState.scan_config_id == config_id,
            AlertRuleState.scope_type == scope_type,
            AlertRuleState.scope_ref == scope_ref,
        )
    ).scalar_one_or_none()


def _deliver_freshness_candidates(
    session: Session,
    config: ScanConfig,
    candidates: list[AlertMatchCandidate],
    *,
    now: datetime,
) -> tuple[list[uuid.UUID], int]:
    """Run ``candidates`` through the dispatch's send gate; ``(ids, buffered)``."""
    destinations = _load_enabled_alert_destinations(session, config.project_id)
    if not destinations or not candidates:
        return [], 0

    project_slug = _get_project_slug(session, config.project_id)
    scope_names = build_alert_scope_names(session, candidates)
    suppressed_group_ids = _suppressed_correlation_group_ids(session, project_id=config.project_id)
    delivery_ids: list[uuid.UUID] = []
    buffered_count = 0

    for destination in destinations:
        for rule in (rule for rule in destination.rules if rule.enabled):
            ids, held = dispatch_candidates_for_rule(
                session,
                config,
                destination=destination,
                rule=rule,
                # Freshness candidates never carry an event, so the event-type
                # map the dispatch builds is empty by construction.
                matched=[
                    candidate
                    for candidate in candidates
                    if rule_matches_anomaly(rule, candidate, event_type_by_event_id={})
                ],
                load_state=partial(_load_rule_state, session, rule.id, config.id),
                suppressed_group_ids=suppressed_group_ids,
                project_slug=project_slug,
                scope_names=scope_names,
                scan_job_id=None,
                now=now,
            )
            delivery_ids.extend(ids)
            buffered_count += held
    return delivery_ids, buffered_count


def _sweep_overdue_sources(
    session: Session,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """One sweep pass; commits per config so one failure cannot sink the rest."""
    reference = to_utc(now) if now is not None else datetime.now(UTC)
    summary = {"checked": 0, "overdue": 0, "alerts_queued": 0, "alerts_buffered": 0, "failed": 0}
    for config in _sweep_candidate_configs(session, now=reference):
        summary["checked"] += 1
        config_id = config.id
        try:
            candidates = _get_source_freshness_candidates(
                session, config, reference, statuses=_OVERDUE_ONLY
            )
            if not candidates:
                continue
            summary["overdue"] += 1
            ids, buffered = _deliver_freshness_candidates(
                session, config, list(candidates.values()), now=reference
            )
            for delivery_id in ids:
                queue_delivery(session, delivery_id)
            session.commit()
        except Exception:
            session.rollback()
            summary["failed"] += 1
            logger.exception("sweep_overdue_sources: scan config %s failed", config_id)
            continue
        summary["alerts_queued"] += len(ids)
        summary["alerts_buffered"] += buffered
    return summary


@worker_task(SWEEP_OVERDUE_SOURCES)
def sweep_overdue_sources() -> dict[str, int]:
    """Scheduled entry point: alert on every scheduled scan that stopped collecting."""
    session = _get_sync_session()
    lock_conn = None
    try:
        lock_conn, acquired = try_acquire_advisory_lock(session, _FRESHNESS_SWEEP_ADVISORY_LOCK_KEY)
        if not acquired:
            logger.info("sweep_overdue_sources: another sweep holds the lock; skipping")
            return {"checked": 0, "overdue": 0, "alerts_queued": 0, "alerts_buffered": 0}
        return _sweep_overdue_sources(session)
    finally:
        release_advisory_lock(
            lock_conn, _FRESHNESS_SWEEP_ADVISORY_LOCK_KEY, name="sweep_overdue_sources"
        )
        session.close()
