"""Scheduling task for metrics collection.

``check_metrics_due`` scans all configured scan configs and dispatches
``collect_metrics`` for every config with a newly completed interval bucket.
The task name is kept identical via the explicit ``name=`` string.

Tests monkey-patch the helper globals of THIS module.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func as sa_func
from sqlalchemy import select
from sqlalchemy import update as sa_update
from sqlalchemy.orm import Session

from tripl import cache
from tripl.config import settings
from tripl.core.bucketing import floor_to_bucket, to_utc
from tripl.core.collection_progress import collection_progress_to
from tripl.core.collection_schedule import (
    METRIC_DEFINITION_DISPATCH_ADVISORY_LOCK_KEY,
    METRICS_COLLECTION_MODE,
    RECENT_JOB_SCAN_LIMIT,
    failure_backoff_delay,
    is_dispatcher_collection_job,
    metric_collection_in_progress,
    metric_definition_error_backoff,
    scan_config_collection_schedule,
)
from tripl.core.intervals import get_interval
from tripl.jobs.catalog import CHECK_METRIC_DEFINITIONS_DUE, CHECK_METRICS_DUE
from tripl.models.data_source import DataSource, DBType
from tripl.models.domain_enums import (
    DemoHistoryStatus,
    MetricKind,
    MetricStatus,
    ProjectGenerationStatus,
)
from tripl.models.event_metric import EventMetric
from tripl.models.metric_definition import COLLECTION_STATUS_RUNNING, MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.services.demo import demo_status
from tripl.services.orgs.active_org_scope import in_active_org, project_in_active_org
from tripl.worker.registry import worker_task
from tripl.worker.tasks._demo_pause import is_demo_paused
from tripl.worker.tasks.metrics._helpers import (
    _fail_stale_active_scan_job,
    _get_active_scan_jobs,
    _get_sync_session,
)
from tripl.worker.tasks.metrics.metric_collect import (
    collect_fact_metrics_batch,
    collect_metric_definitions,
    event_composition_binding_error,
    mark_collection_error,
)
from tripl.worker.tasks.metrics.tasks import (
    _last_collected_window_to,
    collect_metrics,
)
from tripl.worker.utils.advisory_lock import release_advisory_lock, try_acquire_advisory_lock

logger = logging.getLogger(__name__)

# How rarely a DEMO project's scheduled collection may run.
#
# A demo's collection is a real one against the shared demo warehouse, and most
# of its cost is per-scope MSTL(24,168) detection (~1 s a scope; a demo carries
# dozens of event scopes plus their breakdown and parity scopes). Every live demo
# on a deployment paying that every hour is the bill a public demo cannot carry,
# and nothing a visitor looks at needs hourly freshness: the warehouse's daily
# incident is detected on the next run within a few hours, and "Run now" /
# "Replay" collect on demand. So a demo collects at most four times a day.
#
# The cooldown runs from the newest scheduled collection OR from the demo's
# seeding, whichever is later: provisioning ends with a full replay up to the
# current hour, so a dispatch straight after it would re-collect the same hours.
#
# Deliberately NOT implemented by lengthening ``ScanConfig.interval``: that is
# the BUCKET size, and the demo's whole seasonality story (periods 24 and 168 in
# hourly buckets, 23 days of history) is built on it being 1h.
DEMO_COLLECTION_COOLDOWN_HOURS = 6


def _hours_since_last_scheduled_collection(
    session: Session, scan_config_id: uuid.UUID, *, now: datetime
) -> float | None:
    """Age of the newest job THIS dispatcher created for metrics collection.

    ``None`` when the recent history holds none. Manual catalog scans, metrics
    replays and event-group applies all share ``scan_config_id`` with a
    scheduled collection and must not restart the cooldown — only the ``mode``
    stamp, written at job creation, identifies one. Identified by that stamp
    rather than by excluding the other kinds: exclusion counted every foreign
    job, so exercising Run scan or Replay on a demo deferred the scheduled
    collection — the only producer of breakdown anomalies and
    distribution drift — for up to six hours.

    Status is deliberately not filtered: a dispatcher job that failed still
    consumed the slot this cooldown rations, and repeated failure is the failure
    backoff's job, not this one's.

    ``RECENT_JOB_SCAN_LIMIT`` bounds ROWS, and the stricter filter skips more of
    them, so a demo with a long run of manual scans can bury its dispatcher job
    and read as "no recent collection". That errs toward collecting, which is the
    safe direction and the same one the CLI's ``scan_history_window_full``
    finding reports.
    """
    rows = session.execute(
        select(ScanJob.created_at, ScanJob.result_summary)
        .where(ScanJob.scan_config_id == scan_config_id)
        .order_by(ScanJob.created_at.desc())
        .limit(RECENT_JOB_SCAN_LIMIT)
    ).all()
    for created_at, result_summary in rows:
        if not is_dispatcher_collection_job(result_summary):
            continue
        created = to_utc(created_at)
        if created is None:
            continue
        return (now - created).total_seconds() / 3600.0
    return None


# Not the streak length that saturates the delay: the LIMIT counts ROWS, and manual
# scans and replays sit between dispatcher jobs.
_FAILURE_STREAK_SCAN_LIMIT = RECENT_JOB_SCAN_LIMIT


def _consecutive_failure_streak(
    session: Session, scan_config_id: uuid.UUID
) -> tuple[int, datetime | None]:
    """Length of the run of failed jobs at the head of a config's history.

    Returns ``(streak, last_failure_at)``, or ``(0, None)`` when the newest job
    did not fail — the healthy case, and the only one that matters for cost since
    this is only ever called for a config that is already about to dispatch.

    Only this dispatcher's own collection jobs are considered. A manual scan or a
    replay on the same config is neither counted as a failure nor
    treated as the success that ends a streak, so a user pressing "Run now" can
    neither trigger the backoff nor clear it. Pending/running rows cannot appear
    here — the caller has already ``continue``d on a live job and reaped the
    stale ones into ``failed`` — so any non-failed head row is a genuine success.
    """
    rows = session.execute(
        select(ScanJob.status, ScanJob.completed_at, ScanJob.created_at, ScanJob.result_summary)
        .where(ScanJob.scan_config_id == scan_config_id)
        .order_by(ScanJob.created_at.desc())
        .limit(_FAILURE_STREAK_SCAN_LIMIT)
    ).all()

    streak = 0
    last_failure_at: datetime | None = None
    for status, completed_at, created_at, result_summary in rows:
        if not is_dispatcher_collection_job(result_summary):
            continue
        if status != ScanJobStatus.failed.value:
            break
        streak += 1
        if last_failure_at is None:
            # ``created_at`` fallback: a NULL ``completed_at`` must not read as failed
            # infinitely long ago.
            stamped = completed_at if completed_at is not None else created_at
            last_failure_at = to_utc(stamped)
    return streak, last_failure_at


def _scan_config_collection_due(
    session: Session,
    scan_config_id: uuid.UUID,
    *,
    last_bucket: datetime | None,
    delta: timedelta,
    now: datetime,
) -> bool:
    """Whether a config has a complete interval bucket nobody has collected yet.

    Answers it through ``collection_progress_to``, the one definition the
    catalog-metric scheduler, the collection worker and the API's
    ``next_collection_at`` already share: progress is the LATER of the newest
    stored bucket's exclusive end and the last completed collection's window end,
    never the stored buckets alone.
    """

    def _due(watermark: datetime | None) -> bool:
        _next_at, due = scan_config_collection_schedule(
            last_bucket=last_bucket, watermark=watermark, delta=delta, now=now
        )
        return due

    # Short-circuited on purpose: the job watermark can only ever push progress
    # FORWARD, so a config that is already not due by its stored buckets cannot
    # become due by reading jobs — and skipping that read keeps a healthy config
    # at one job query per interval instead of one per 300 s scheduler tick.
    return _due(None) and _due(_last_collected_window_to(session, scan_config_id))


# A single Postgres session-level advisory lock serialises the whole dispatcher
# across worker processes. With concurrency=N, a backlog of queued
# ``check_metrics_due`` messages (e.g. accumulated while the worker was busy or
# after a restart) used to be drained in parallel; the per-config "one active
# job" guard is not atomic, so overlapping runs each created a job for the same
# config in the same instant — duplicate pending/running rows plus duplicate-key
# crashes downstream in anomaly writes. Holding this lock for the duration of a
# run makes any overlapping run a no-op instead. No-op on non-Postgres backends
# (e.g. SQLite in tests).
_DISPATCH_ADVISORY_LOCK_KEY = 4_021_968_017


@worker_task(CHECK_METRICS_DUE)
def check_metrics_due() -> dict[str, int]:
    """Check which scan configs are due for metrics collection and dispatch tasks."""
    session = _get_sync_session()
    lock_conn = None
    try:
        lock_conn, acquired = try_acquire_advisory_lock(session, _DISPATCH_ADVISORY_LOCK_KEY)
        if not acquired:
            logger.info(
                "check_metrics_due: another dispatch run holds the advisory "
                "lock; skipping this tick"
            )
            return {"checked": 0, "dispatched": 0}

        config_rows = session.execute(
            select(ScanConfig, Project.is_demo, Project.demo_seeded_at)
            .join(Project, Project.id == ScanConfig.project_id)
            .where(
                ScanConfig.interval.isnot(None),
                ScanConfig.time_column.isnot(None),
                # A suspended or deleting organization gets no new work (F20 PR14).
                project_in_active_org(),
            )
        ).all()
        configs = [row[0] for row in config_rows]
        # Presence is ``is_demo``; the value is what the demo cooldown reads.
        demo_seeded_at = {row[0].id: row[2] for row in config_rows if row[1]}
        held_demos = _demo_projects_held(
            session, {config.project_id for config in configs}, now=datetime.now(UTC)
        )

        # One grouped aggregate instead of one max() per config per scheduler tick.
        # Safe to snapshot before the loop: collection is dispatched asynchronously
        # and each config's buckets are independent, so no config's watermark can
        # be advanced by an earlier iteration of this same loop.
        last_bucket_by_config: dict[uuid.UUID, datetime] = {}
        if configs:
            last_bucket_by_config = {
                config_id: bucket
                for config_id, bucket in session.execute(
                    select(EventMetric.scan_config_id, sa_func.max(EventMetric.bucket))
                    .where(EventMetric.scan_config_id.in_([config.id for config in configs]))
                    .group_by(EventMetric.scan_config_id)
                ).all()
            }

        dispatched = 0
        for config in configs:
            now = datetime.now(UTC)
            # Examine EVERY active job, not just the newest: reap all stale ones
            # so a stuck old job can't be permanently shadowed by a fresher
            # pending row, and skip dispatch only when a genuinely live
            # (non-stale) job remains.
            has_live_job = False
            for active_job in _get_active_scan_jobs(session, config.id):
                if not _fail_stale_active_scan_job(
                    session,
                    active_job,
                    now=now,
                    scan_name=config.name,
                ):
                    has_live_job = True
            # After the reaping: a held demo's stuck job would otherwise read as
            # live once the hold ends.
            if config.project_id in held_demos:
                continue
            if has_live_job:
                logger.info(
                    f"Skipping collect_metrics for {config.name!r}: "
                    "an active job is still in progress"
                )
                continue

            assert config.interval is not None
            interval_spec = get_interval(config.interval)
            delta = interval_spec.delta

            # Last metric bucket for this config, from the grouped read above.
            last_bucket = last_bucket_by_config.get(config.id)

            should_run = _scan_config_collection_due(
                session,
                config.id,
                last_bucket=last_bucket,
                delta=delta,
                now=now,
            )

            if should_run:
                # Only measured once the bucket check says "due", so a healthy
                # config pays this read once per interval instead of once per
                # 300 s scheduler tick — and, its newest job being a success, gets
                # streak 0 and dispatches unchanged.
                streak, last_failure_at = _consecutive_failure_streak(session, config.id)
                backoff = failure_backoff_delay(streak, delta)
                if backoff is not None and last_failure_at is not None:
                    waited = now - last_failure_at
                    if waited < backoff:
                        logger.info(
                            f"Skipping collect_metrics for {config.name!r}: "
                            f"{streak} consecutive failures, backing off "
                            f"{backoff} (last failure {waited} ago)"
                        )
                        should_run = False

            if should_run and config.id in demo_seeded_at:
                age_hours = _hours_since_last_scheduled_collection(session, config.id, now=now)
                seeded_at = demo_seeded_at[config.id]
                if seeded_at is not None:
                    # Provisioning ended with a replay up to the current hour.
                    seeded_age = (now - to_utc(seeded_at)).total_seconds() / 3600.0
                    if age_hours is None or seeded_age < age_hours:
                        age_hours = seeded_age
                if age_hours is not None and age_hours < DEMO_COLLECTION_COOLDOWN_HOURS:
                    logger.info(
                        f"Skipping collect_metrics for demo {config.name!r}: "
                        f"last scheduled collection was {age_hours:.1f}h ago "
                        f"(cooldown {DEMO_COLLECTION_COOLDOWN_HOURS}h)"
                    )
                    should_run = False

            if should_run:
                # The manual trigger takes the same row lock before its own
                # live-job check, so one of the two sees the other's job.
                session.execute(
                    select(ScanConfig.id)
                    .where(ScanConfig.id == config.id)
                    .with_for_update(key_share=True)
                )
                if _get_active_scan_jobs(session, config.id):
                    session.commit()
                    continue
                job = ScanJob(
                    id=uuid.uuid4(),
                    scan_config_id=config.id,
                    status=ScanJobStatus.pending.value,
                    # Stamp the mode at CREATION, not on completion: a run that
                    # dies before writing its summary leaves result_summary
                    # empty, and an unlabelled failed row is indistinguishable
                    # from a failed manual scan on the same scan_config_id. The
                    # failure streak below would then both count other people's
                    # failures and let one successful manual scan reset it.
                    result_summary={"mode": METRICS_COLLECTION_MODE},
                )
                session.add(job)
                session.commit()

                org_id = session.scalar(
                    select(Project.organization_id).where(Project.id == config.project_id)
                )
                logger.info(
                    f"Dispatching collect_metrics for {config.name!r} (interval={config.interval})"
                )
                try:
                    collect_metrics.apply_async(
                        args=(str(config.id), str(job.id)),
                        organization_id=org_id,
                    )
                except Exception as exc:
                    job.status = ScanJobStatus.failed.value
                    job.completed_at = datetime.now(UTC)
                    job.error_message = f"Failed to dispatch collect_metrics: {exc}"
                    session.commit()
                    raise
                dispatched += 1

        try:
            _sweep_stalled_history_fills(session, now=datetime.now(UTC))
        except Exception:
            # The dispatch above is committed; a sweep that failed tries again
            # on the next tick.
            session.rollback()
            logger.exception("check_metrics_due: the history-fill stall sweep failed")
        logger.info(f"check_metrics_due: {len(configs)} configs checked, {dispatched} dispatched")
        return {"checked": len(configs), "dispatched": dispatched}

    except Exception:
        logger.exception("check_metrics_due failed")
        raise
    finally:
        release_advisory_lock(lock_conn, _DISPATCH_ADVISORY_LOCK_KEY, name="check_metrics_due")
        session.close()


def _sweep_stalled_history_fills(session: Session, *, now: datetime) -> None:
    """Re-queue a demo's history fill that stopped without ending; fail it after a few.

    A fill marks itself ``failed`` on any error, but a worker that dies (killed,
    out of memory, a deploy) leaves it ``filling``, and the demo would wait for
    it forever: its scheduled collections and catalog metrics are held while it
    fills. ``demo_status.stalled_fill_action`` decides from the fill's
    last sign of life; a re-queued task that finds the fill alive after all
    leaves it to its holder (the fill lock).
    """
    # Package-init cycle: demo_provision -> demo.pipeline -> metrics/__init__.py
    # imports this module.
    from tripl.worker.tasks.demo_provision import fill_demo_history

    filling = session.execute(
        select(Project.id, Project.demo_seeded_at, Project.demo_history_attempts).where(
            Project.is_demo.is_(True),
            Project.generation_status == ProjectGenerationStatus.ready.value,
            Project.demo_history_status == DemoHistoryStatus.filling.value,
            project_in_active_org(),
        )
    ).all()
    for project_id, seeded_at, attempts in filling:
        newest_job = session.scalar(
            select(sa_func.max(ScanJob.updated_at))
            .join(ScanConfig, ScanConfig.id == ScanJob.scan_config_id)
            .where(ScanConfig.project_id == project_id)
        )
        markers = [to_utc(m) for m in (newest_job, seeded_at) if m is not None]
        if not markers:
            continue
        action = demo_status.stalled_fill_action(max(markers), attempts, now)
        if action == "wait":
            continue
        claim = (
            sa_update(Project)
            .where(
                Project.id == project_id,
                Project.demo_history_status == DemoHistoryStatus.filling.value,
                Project.demo_history_attempts == attempts,
            )
            .execution_options(synchronize_session=False)
        )
        if action == "fail":
            claim = claim.values(demo_history_status=DemoHistoryStatus.failed.value)
        else:
            claim = claim.values(demo_history_attempts=attempts + 1)
        if not getattr(session.execute(claim), "rowcount", 0):
            session.rollback()
            continue
        session.commit()
        cache.sync_delete_prefix(cache.prefix_projects())
        if action == "fail":
            logger.warning(
                "%s project_id=%s error=stalled attempts=%s",
                demo_status.DEMO_HISTORY_FILL_FAILED_EVENT,
                project_id,
                attempts,
            )
            continue
        logger.warning(
            "demo.history_fill.requeued project_id=%s attempt=%s", project_id, attempts + 1
        )
        try:
            fill_demo_history.delay(str(project_id), None)
        except Exception:
            # The next tick, one stall period on, tries again.
            logger.warning(
                "demo.history_fill.requeue_failed project_id=%s error=enqueue_failed",
                project_id,
                exc_info=True,
            )


def _max_event_metric_bucket(
    session: Session,
    *,
    event_id: uuid.UUID | None,
    event_type_id: uuid.UUID | None,
) -> datetime | None:
    if event_id is not None:
        condition = EventMetric.event_id == event_id
    elif event_type_id is not None:
        condition = EventMetric.event_type_id == event_type_id
    else:
        return None
    return session.execute(select(sa_func.max(EventMetric.bucket)).where(condition)).scalar()


def _event_composition_due(session: Session, definition: MetricDefinition) -> bool:
    """An event_composition metric is due when its source has newer buckets.

    It has no interval of its own; it re-derives from already-collected
    event_metrics, so "due" means the newest numerator event-metric bucket is
    ahead of the newest value we have composed.
    """
    # A structurally unconfigured metric is ALWAYS due, so the collector gets to
    # say so. Without this the guard would be inert: both refs NULL means no
    # source bucket, ``source_max`` is None, and this returns False forever —
    # which is exactly the half of the flatline bug that made the flatline permanent.
    # The hourly post-error backoff keeps it from becoming a storm.
    if event_composition_binding_error(definition) is not None:
        return True

    source_max = _max_event_metric_bucket(
        session,
        event_id=definition.numerator_event_id,
        event_type_id=definition.numerator_event_type_id,
    )
    if source_max is None:
        return False
    composed_max = session.execute(
        select(sa_func.max(MetricValue.bucket)).where(
            MetricValue.metric_definition_id == definition.id
        )
    ).scalar()
    return composed_max is None or composed_max < source_max


def _metric_definition_due(
    session: Session, definition: MetricDefinition, *, now: datetime
) -> bool:
    """Whether a metric has a newly complete bucket (or source data) to collect."""
    kind = (
        definition.kind if isinstance(definition.kind, MetricKind) else MetricKind(definition.kind)
    )
    if kind is MetricKind.event_composition:
        return _event_composition_due(session, definition)
    # ``sql`` carries its own ``data_source_id``; ``fact`` takes its data source
    # from the referenced FactTable (so ``data_source_id`` is NULL). Both gate on
    # the metric's own collection ``interval``.
    if definition.interval is None:
        return False
    delta = get_interval(definition.interval).delta
    last_bucket = session.execute(
        select(sa_func.max(MetricValue.bucket)).where(
            MetricValue.metric_definition_id == definition.id,
            MetricValue.scan_config_id.is_(None),
        )
    ).scalar()
    current_boundary = floor_to_bucket(now, str(definition.interval))
    progress_to = collection_progress_to(
        last_bucket=last_bucket,
        watermark=definition.last_collection_window_to,
        delta=delta,
    )
    return progress_to is None or progress_to < current_boundary


def _demo_projects_held(
    session: Session, project_ids: set[uuid.UUID], *, now: datetime
) -> set[uuid.UUID]:
    """Demo projects collected by neither dispatcher on this tick.

    Every demo while ``DEMO_RUNTIME_ENABLED`` is off (demos keep what
    provisioning built), one still seeding or filling its history (the build
    collects it itself), a paused one (nobody is looking, and the shared
    warehouse keeps the gap for the first collection after an access), and a
    legacy demo, frozen until someone resets it (nothing serves its
    ``synthetic`` source).
    """
    if not project_ids:
        return set()
    rows = session.execute(
        select(
            Project.id,
            Project.generation_status,
            Project.demo_history_status,
            Project.demo_seeded_at,
            Project.demo_last_accessed_at,
        ).where(Project.id.in_(project_ids), Project.is_demo.is_(True))
    ).all()
    if not rows:
        return set()
    if not settings.demo_runtime_enabled:
        return {row[0] for row in rows}
    legacy = set(
        session.scalars(
            select(DataSource.project_id).where(
                DataSource.project_id.in_([row[0] for row in rows]),
                DataSource.db_type == DBType.synthetic,
            )
        )
    )
    return {
        project_id
        for project_id, status, history, seeded_at, last_accessed in rows
        if status != ProjectGenerationStatus.ready.value
        or history == DemoHistoryStatus.filling.value
        or project_id in legacy
        or is_demo_paused(seeded_at, last_accessed, now)
    }


@worker_task(CHECK_METRIC_DEFINITIONS_DUE)
def check_metric_definitions_due() -> dict[str, int]:
    """Dispatch ``collect_metric_definitions`` for every active metric that is due.

    Mirrors ``check_metrics_due``: a single advisory lock (distinct key)
    serialises the dispatcher across workers, and the per-metric
    ``last_collection_status`` marker prevents double-dispatching a metric whose
    collection is already running (stale ``running`` markers are reclaimed).
    """
    session = _get_sync_session()
    lock_conn = None
    try:
        lock_conn, acquired = try_acquire_advisory_lock(
            session, METRIC_DEFINITION_DISPATCH_ADVISORY_LOCK_KEY
        )
        if not acquired:
            logger.info(
                "check_metric_definitions_due: another dispatch run holds the "
                "advisory lock; skipping this tick"
            )
            return {"checked": 0, "dispatched": 0}

        definitions = (
            session.execute(
                select(MetricDefinition).where(
                    MetricDefinition.status == MetricStatus.active,
                    in_active_org(MetricDefinition.project_id),
                )
            )
            .scalars()
            .all()
        )

        project_ids = {d.project_id for d in definitions}
        org_by_project: dict[uuid.UUID, uuid.UUID] = {}
        if project_ids:
            org_by_project = {
                pid: oid
                for pid, oid in session.execute(
                    select(Project.id, Project.organization_id).where(Project.id.in_(project_ids))
                ).all()
            }

        now = datetime.now(UTC)
        held = _demo_projects_held(session, project_ids, now=now)
        dispatched = 0
        # Fact metrics are collected in shared warehouse scans, so they are
        # grouped by (organization_id, interval): one bucket grid per group AND
        # one owning organization per job so warehouse per-org caps apply cleanly.
        fact_groups: dict[tuple[uuid.UUID | None, str], list[MetricDefinition]] = {}
        for definition in definitions:
            if definition.project_id in held:
                continue
            if metric_collection_in_progress(definition, now=now):
                logger.info(
                    "Skipping collect_metric_definitions for %r: collection already running",
                    definition.name,
                )
                continue
            if not _metric_definition_due(session, definition, now=now):
                continue
            # Measured only once the due check has passed, mirroring the
            # scan-config backoff: a healthy metric never reaches this branch on
            # the ticks between its own boundaries.
            error_backoff = metric_definition_error_backoff(definition, now=now)
            if error_backoff is not None:
                waited, delay = error_backoff
                logger.info(
                    "Skipping collect_metric_definitions for %r: last collection "
                    "errored %s ago, backing off %s",
                    definition.name,
                    waited,
                    delay,
                )
                continue

            kind = (
                definition.kind
                if isinstance(definition.kind, MetricKind)
                else MetricKind(definition.kind)
            )
            if kind is MetricKind.fact and definition.interval is not None:
                org_id = org_by_project.get(definition.project_id)
                fact_groups.setdefault((org_id, str(definition.interval)), []).append(definition)
                continue

            # Mark running before dispatch (the one-active guard, analogous to
            # check_metrics_due creating a pending ScanJob first).
            definition.last_collection_status = COLLECTION_STATUS_RUNNING
            session.commit()

            logger.info(
                "Dispatching collect_metric_definitions for %r (kind=%s)",
                definition.name,
                definition.kind,
            )
            try:
                collect_metric_definitions.apply_async(
                    args=(str(definition.id),),
                    organization_id=org_by_project.get(definition.project_id),
                )
            except Exception as exc:
                mark_collection_error(
                    definition, f"Failed to dispatch collect_metric_definitions: {exc}"
                )
                session.commit()
                raise
            dispatched += 1

        for (org_id, interval_code), group in fact_groups.items():
            # Mark ALL members running before dispatch so the one-active guard
            # holds for the whole batch (mirrors the per-metric path above).
            for definition in group:
                definition.last_collection_status = COLLECTION_STATUS_RUNNING
            session.commit()

            metric_ids = [str(definition.id) for definition in group]
            logger.info(
                "Dispatching collect_fact_metrics_batch for %s fact metrics (interval=%s org=%s)",
                len(group),
                interval_code,
                org_id,
            )
            try:
                collect_fact_metrics_batch.apply_async(
                    args=(metric_ids,),
                    organization_id=org_id,
                )
            except Exception as exc:
                for definition in group:
                    mark_collection_error(
                        definition, f"Failed to dispatch collect_fact_metrics_batch: {exc}"
                    )
                session.commit()
                raise
            dispatched += len(group)

        logger.info(
            "check_metric_definitions_due: %s metrics checked, %s dispatched",
            len(definitions),
            dispatched,
        )
        return {"checked": len(definitions), "dispatched": dispatched}

    except Exception:
        logger.exception("check_metric_definitions_due failed")
        raise
    finally:
        release_advisory_lock(
            lock_conn,
            METRIC_DEFINITION_DISPATCH_ADVISORY_LOCK_KEY,
            name="check_metric_definitions_due",
        )
        session.close()
