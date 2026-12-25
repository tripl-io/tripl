"""Celery task for the detector settings dry run (tripl-1m41, v1).

"What would the Anomalies page show for the last N weeks under these settings?"
Each scope is scored once, as of now, under the saved settings and again under
the draft, through the same scoring functions the live detection path calls
(:func:`detect.score_volume_scope`, :func:`detect.score_catalog_metric`), and the
signals that differ are kept on the job row. This is a final-state pass, not a
replay of past scans: it does not say what would have alerted at the time.

What it never does:

* write to a detection table. The scoring session opens ``READ ONLY`` on
  PostgreSQL and refuses any flush; only the job row is written, on a second
  session;
* send anything. No alert, notification or alert task is reached from here;
* compare with stored ``MetricAnomaly`` rows. Both sides are scored fresh. The
  stored count is a reference figure in the summary.

One run at a time per instance: the claim below refuses while another job has a
fresh heartbeat, and a finishing job hands the queue to the oldest pending one.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, event, func, or_, select, text, update
from sqlalchemy.orm import Session

from tripl.config import settings
from tripl.core.analyzers.anomaly_detector import (
    SCOPE_EVENT,
    SCOPE_EVENT_TYPE,
    SCOPE_METRIC,
    SCOPE_PROJECT_TOTAL,
    AnomalyDetectionSettings,
    settling_buckets_for,
)
from tripl.core.bucketing import floor_to_bucket, to_utc
from tripl.core.intervals import get_interval
from tripl.metric_grid import MetricGrid, metric_grid_stmt, metric_grids
from tripl.metric_monitoring import monitored_metric_criteria
from tripl.models.anomaly_settings_dry_run_job import AnomalySettingsDryRunJob as Job
from tripl.models.domain_enums import AnomalyDryRunStatus
from tripl.models.event_metric import EventMetric
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.planned_event import PlannedEvent
from tripl.models.scan_config import ScanConfig
from tripl.models.signal_triage import SignalTriage
from tripl.services import signal_triage_service
from tripl.services._signal_verdict_read import VERDICT_ACTIONS
from tripl.services.planned_event_service import planned_event_for
from tripl.worker.db import _get_sync_session
from tripl.worker.exceptions import SoftTimeLimitExceeded
from tripl.worker.registry import worker_task
from tripl.worker.tasks._errors import user_facing_error
from tripl.worker.tasks.metrics.coverage import covered_buckets_from_scan_jobs
from tripl.worker.tasks.metrics.detect import (
    COVERAGE_HORIZON_SLACK,
    CoverageMemo,
    ScopeOverrides,
    _collect_scope_ids,
    _load_scope_overrides,
    _scope_max_counts,
    score_catalog_metric,
    score_volume_scope,
    volume_history_from,
)
from tripl.worker.tasks.metrics.dry_run_scopes import (
    CHANGE_APPEARED,
    CHANGE_DISAPPEARED,
    MAX_STORED_SIGNALS,
    DryRunSignal,
    SummaryBuilder,
    diff_scope,
    knob_settings,
    scope_enabled,
    scope_sort_key,
    signal_row,
    signals_of,
    sort_rows,
)
from tripl.worker.tasks.metrics.signals import _ingestion_settling_delay
from tripl.worker.utils.advisory_lock import release_advisory_lock, try_acquire_advisory_lock

logger = logging.getLogger(__name__)

# Distinct from the other advisory lock keys (4_021_968_017 .. _021).
_CLAIM_ADVISORY_LOCK_KEY = 4_021_968_022
_REQUEUE_ADVISORY_LOCK_KEY = 4_021_968_023

# A running job whose heartbeat is older than this has lost its worker: a
# redelivery of its task may take it over. Past ``STRANDED_AFTER`` with nobody
# having done so, the beat entry fails it.
HEARTBEAT_STALE = timedelta(minutes=5)
STRANDED_AFTER = timedelta(minutes=10)
STRANDED_MESSAGE = "The worker stopped; run it again."

PARTIAL_BUDGET = "time_budget"
PARTIAL_CANCELLED = "cancelled"

# Claim outcomes.
CLAIMED = "claimed"
BUSY = "busy"
NOT_FIRST = "not_first"

_TERMINAL = (
    AnomalyDryRunStatus.completed.value,
    AnomalyDryRunStatus.partial.value,
    AnomalyDryRunStatus.cancelled.value,
    AnomalyDryRunStatus.failed.value,
)


# ── claim and hand-off ───────────────────────────────────────────────────────


def _fresh_running(session: Session, *, now: datetime, exclude: uuid.UUID | None = None) -> int:
    stmt = (
        select(func.count())
        .select_from(Job)
        .where(
            Job.status == AnomalyDryRunStatus.running.value,
            Job.heartbeat_at > now - HEARTBEAT_STALE,
        )
    )
    if exclude is not None:
        stmt = stmt.where(Job.id != exclude)
    return int(session.scalar(stmt) or 0)


def claim_job(session: Session, job_id: uuid.UUID, *, now: datetime | None = None) -> str:
    """Take the job for this worker unless another run holds the instance.

    The advisory lock covers only this check-and-claim, so two workers cannot both
    see "nothing running". A pending job is claimed; so is a running one whose
    heartbeat went stale (a redelivery after the worker died). Anything else
    leaves the row alone: ``BUSY`` when a run is in flight or the job is not
    claimable, ``NOT_FIRST`` when an older job is still waiting its turn.
    """
    now = to_utc(now or datetime.now(UTC))
    lock_conn, acquired = try_acquire_advisory_lock(session, _CLAIM_ADVISORY_LOCK_KEY)
    if not acquired:
        return BUSY
    try:
        job = session.get(Job, job_id, populate_existing=True)
        if job is None or job.status in _TERMINAL:
            session.rollback()
            return BUSY
        if _fresh_running(session, now=now, exclude=job_id):
            session.rollback()
            return BUSY
        if job.status == AnomalyDryRunStatus.pending.value:
            older = session.scalar(
                select(func.count())
                .select_from(Job)
                .where(
                    Job.status == AnomalyDryRunStatus.pending.value,
                    Job.id != job_id,
                    or_(
                        Job.created_at < job.created_at,
                        and_(Job.created_at == job.created_at, Job.id < job_id),
                    ),
                )
            )
            if older:
                session.rollback()
                return NOT_FIRST
        cutoff = now - HEARTBEAT_STALE
        result = session.execute(
            update(Job)
            .where(
                Job.id == job_id,
                or_(
                    Job.status == AnomalyDryRunStatus.pending.value,
                    and_(
                        Job.status == AnomalyDryRunStatus.running.value,
                        or_(Job.heartbeat_at.is_(None), Job.heartbeat_at < cutoff),
                    ),
                ),
            )
            .values(
                status=AnomalyDryRunStatus.running.value,
                started_at=now,
                heartbeat_at=now,
                scopes_done=0,
                scopes_total=0,
                completed_at=None,
                result_summary=None,
                signals=None,
                error_message=None,
            )
        )
        claimed = int(getattr(result, "rowcount", 0) or 0) == 1
        session.commit()
        return CLAIMED if claimed else BUSY
    finally:
        release_advisory_lock(lock_conn, _CLAIM_ADVISORY_LOCK_KEY, name="run_anomaly_dry_run")


def dispatch_next_pending(session: Session, *, now: datetime | None = None) -> uuid.UUID | None:
    """Queue the task of the oldest pending job when nothing is running."""
    now = to_utc(now or datetime.now(UTC))
    if _fresh_running(session, now=now):
        return None
    next_id = session.scalar(
        select(Job.id)
        .where(Job.status == AnomalyDryRunStatus.pending.value)
        .order_by(Job.created_at, Job.id)
        .limit(1)
    )
    if next_id is None:
        return None
    try:
        run_anomaly_settings_dry_run.delay(str(next_id))
    except Exception:
        logger.exception("Could not dispatch the next anomaly dry run %s", next_id)
        return None
    return next_id


# ── scope enumeration ────────────────────────────────────────────────────────


@dataclass
class _Side:
    """One side of the comparison: its knobs and the settings they make."""

    name: str
    knobs: Mapping[str, Any]
    settings: AnomalyDetectionSettings


@dataclass
class _ConfigContext:
    """Everything one scan config's scopes are scored from."""

    config: ScanConfig
    delta: timedelta
    window_start: datetime
    window_end: datetime
    # Oldest bucket this config's volume scopes load, by side name.
    history_from: Mapping[str, datetime]
    covered: set[datetime] | None
    overrides: ScopeOverrides
    settling_buckets: int


@dataclass(frozen=True)
class _Scope:
    context: _ConfigContext
    scope_type: str
    scope_ref: str
    weight: float = 0.0
    max_count: float | None = None
    metric: MetricDefinition | None = None
    grid: MetricGrid | None = None
    scan_covered: set[datetime] | None = None


def _settling(session: Session, project_id: uuid.UUID) -> timedelta:
    return _ingestion_settling_delay(session, project_id)


def _build_context(
    session: Session,
    job: Job,
    config: ScanConfig,
    sides: Sequence[_Side],
) -> _ConfigContext:
    assert config.interval is not None
    delta = get_interval(config.interval).delta
    window_end = floor_to_bucket(job.window_end, config.interval)
    window_start = floor_to_bucket(job.window_start, config.interval)
    history_from = {
        side.name: volume_history_from(
            config, side.settings, interval=delta, evaluation_start=window_start
        )
        for side in sides
    }
    covered = covered_buckets_from_scan_jobs(
        session,
        scan_config_id=config.id,
        delta=delta,
        # The earlier of the two history starts, so one set serves both sides; a
        # wider set is harmless (it only vouches for more buckets).
        history_from=min(history_from.values()) - COVERAGE_HORIZON_SLACK,
        presence_before=window_end,
    )
    overrides: ScopeOverrides = (
        {}
        if job.ignore_overrides
        else _load_scope_overrides(session, project_id=job.project_id, scan_config_id=config.id)
    )
    return _ConfigContext(
        config=config,
        delta=delta,
        window_start=window_start,
        window_end=window_end,
        history_from=history_from,
        covered=covered,
        overrides=overrides,
        settling_buckets=settling_buckets_for(delta, _settling(session, job.project_id)),
    )


def _enumerate_scopes(
    session: Session,
    job: Job,
    contexts: Sequence[_ConfigContext],
    sides: Sequence[_Side],
    beat: Callable[[], None] = lambda: None,
) -> list[_Scope]:
    """Every scope either side would score, busiest first.

    ``beat`` is called between the slow per-config queries so a long setup keeps
    the job's heartbeat fresh.
    """
    scopes: list[_Scope] = []

    def either(scope_type: str) -> bool:
        return any(scope_enabled(side.knobs, scope_type) for side in sides)

    for ctx in contexts:
        history_from = min(ctx.history_from.values())
        if either(SCOPE_PROJECT_TOTAL):
            scopes.append(_Scope(ctx, SCOPE_PROJECT_TOTAL, str(ctx.config.id), weight=float("inf")))
        for scope_type in (SCOPE_EVENT_TYPE, SCOPE_EVENT):
            if not either(scope_type):
                continue
            beat()
            maxima = _scope_max_counts(
                session,
                scan_config_id=ctx.config.id,
                scope_type=scope_type,
                history_from=history_from,
                time_to=ctx.window_end,
            )
            for scope_id in _collect_scope_ids(
                session,
                scan_config_id=ctx.config.id,
                history_from=history_from,
                evaluation_start=ctx.window_start,
                evaluation_end=ctx.window_end,
                scope_type=scope_type,
            ):
                scopes.append(
                    _Scope(
                        ctx,
                        scope_type,
                        str(scope_id),
                        weight=maxima.get(scope_id, 0.0),
                        max_count=maxima.get(scope_id, 0.0),
                    )
                )

    if either(SCOPE_METRIC) and contexts:
        beat()
        by_config = {ctx.config.id: ctx for ctx in contexts}
        metrics = list(
            session.scalars(
                select(MetricDefinition).where(
                    MetricDefinition.project_id == job.project_id, *monitored_metric_criteria()
                )
            )
        )
        grids = metric_grids(
            session.execute(
                metric_grid_stmt(
                    MetricDefinition.project_id == job.project_id, *monitored_metric_criteria()
                )
            ).all()
        )
        for metric in metrics:
            grid = grids.get(metric.id)
            if grid is None or grid.interval is None:
                continue
            own = by_config.get(grid.scan_config_id) if grid.scan_config_id else None
            ctx = own or contexts[0]
            scopes.append(
                _Scope(
                    ctx,
                    SCOPE_METRIC,
                    str(metric.id),
                    weight=float("inf"),
                    metric=metric,
                    grid=grid,
                    # A fact or sql metric has no scan behind it: no coverage.
                    scan_covered=ctx.covered if own is not None else None,
                )
            )
    scopes.sort(key=lambda s: scope_sort_key(s.scope_type, s.weight, s.scope_ref))
    return scopes


# ── scoring ──────────────────────────────────────────────────────────────────


def _score_scope(
    session: Session,
    scope: _Scope,
    side: _Side,
    *,
    settling: timedelta,
    memo: CoverageMemo,
) -> dict[datetime, DryRunSignal]:
    """One scope's flagged buckets under one side's settings (none when it is off)."""
    if not scope_enabled(side.knobs, scope.scope_type):
        return {}
    ctx = scope.context
    if scope.scope_type == SCOPE_METRIC:
        assert scope.metric is not None
        score = score_catalog_metric(
            session,
            ctx.config,
            metric=scope.metric,
            grid=scope.grid,
            settings=side.settings,
            overrides=ctx.overrides,
            evaluation_start=ctx.window_start,
            evaluation_end=ctx.window_end,
            scan_covered_buckets=scope.scan_covered,
            settling_delay=settling,
            coverage_memo=memo,
        )
        scan_config_id = None
    else:
        score = score_volume_scope(
            session,
            scan_config_id=ctx.config.id,
            scope_type=scope.scope_type,
            scope_ref=scope.scope_ref,
            settings=side.settings,
            overrides=ctx.overrides,
            interval=ctx.delta,
            history_from=ctx.history_from[side.name],
            evaluation_start=ctx.window_start,
            evaluation_end=ctx.window_end,
            covered_buckets=ctx.covered,
            settling_buckets=ctx.settling_buckets,
            max_count=scope.max_count,
        )
        scan_config_id = ctx.config.id
    if score is None:
        return {}
    return signals_of(
        score.result.anomalies,
        scan_config_id=scan_config_id,
        scope_type=scope.scope_type,
        scope_ref=scope.scope_ref,
        window_start=ctx.window_start,
        window_end=ctx.window_end,
    )


def _verdicts(
    session: Session, job: Job, *, window_start: datetime, window_end: datetime
) -> dict[signal_triage_service.SignalKey, str]:
    """Each signal's stored verdict in the bucket-floored window, keyed like the reports."""
    rows = session.scalars(
        select(SignalTriage)
        .where(
            SignalTriage.project_id == job.project_id,
            SignalTriage.action.in_(sorted(VERDICT_ACTIONS)),
            SignalTriage.bucket >= window_start,
            SignalTriage.bucket < window_end,
        )
        .order_by(SignalTriage.updated_at, SignalTriage.created_at)
    )
    return {
        signal_triage_service.signal_key(
            row.scan_config_id, str(row.scope_type), row.scope_ref, row.bucket
        ): str(row.action)
        for row in rows
        if row.bucket is not None
    }


def _stored_reference(session: Session, job: Job) -> int:
    """How many detector rows are stored for the window: a reference, never a baseline."""
    config_ids = list(
        session.scalars(select(ScanConfig.id).where(ScanConfig.project_id == job.project_id))
    )
    metric_refs = [
        str(metric_id)
        for metric_id in session.scalars(
            select(MetricDefinition.id).where(MetricDefinition.project_id == job.project_id)
        )
    ]
    owned = MetricAnomaly.scan_config_id.in_(config_ids) if config_ids else None
    metric_rows = and_(
        MetricAnomaly.scan_config_id.is_(None),
        MetricAnomaly.scope_type == SCOPE_METRIC,
        MetricAnomaly.scope_ref.in_(metric_refs),
    )
    return int(
        session.scalar(
            select(func.count())
            .select_from(MetricAnomaly)
            .where(
                MetricAnomaly.bucket >= job.window_start,
                MetricAnomaly.bucket < job.window_end,
                or_(owned, metric_rows) if owned is not None else metric_rows,
            )
        )
        or 0
    )


def _history_short(
    session: Session, contexts: Sequence[_ConfigContext], sides: Sequence[_Side]
) -> list[dict[str, object]]:
    """The configs whose stored history starts after the minimum the window needs."""
    wanted = max(int(side.knobs["min_history_buckets"]) for side in sides)
    short: list[dict[str, object]] = []
    for ctx in contexts:
        first = session.scalar(
            select(func.min(EventMetric.bucket)).where(EventMetric.scan_config_id == ctx.config.id)
        )
        needed_from = ctx.window_start - ctx.delta * wanted
        if first is None or to_utc(first) > needed_from:
            short.append(
                {
                    "scan_config_id": str(ctx.config.id),
                    "scan_config_name": ctx.config.name,
                    "first_bucket": to_utc(first).isoformat() if first is not None else None,
                    "needed_from": needed_from.isoformat(),
                }
            )
    return short


def _refuse_flush(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("An anomaly settings dry run must not write to the database")


def _set_read_only(session: Session) -> None:
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SET TRANSACTION READ ONLY"))


def _open_read_only(session: Session) -> None:
    """Make the scoring session unable to write: READ ONLY on PostgreSQL, plus a flush guard."""
    _set_read_only(session)
    event.listen(session, "before_flush", _refuse_flush)


def _close_read_only(session: Session) -> None:
    if event.contains(session, "before_flush", _refuse_flush):
        event.remove(session, "before_flush", _refuse_flush)
    session.rollback()


def _progress(
    job_session: Session, job_id: uuid.UUID, *, only_running: bool = False, **values: object
) -> None:
    """Write job columns; every write is also a heartbeat.

    ``only_running`` leaves a job alone once something else (the stranded-job
    beat) has ended it, so a late write cannot flip it back.
    """
    values.setdefault("heartbeat_at", datetime.now(UTC))
    stmt = update(Job).where(Job.id == job_id)
    if only_running:
        stmt = stmt.where(Job.status == AnomalyDryRunStatus.running.value)
    job_session.execute(stmt.values(**values))
    job_session.commit()


def _cancel_requested(job_session: Session, job_id: uuid.UUID) -> bool:
    return bool(job_session.scalar(select(Job.cancel_requested).where(Job.id == job_id)))


# ── the run ──────────────────────────────────────────────────────────────────


def _run(
    job_session: Session,
    score_session: Session,
    job_id: uuid.UUID,
    *,
    budget_seconds: float,
    clock: Callable[[], float],
) -> str:
    job = job_session.get(Job, job_id, populate_existing=True)
    assert job is not None
    started = clock()
    sides = [
        _Side("saved", job.saved_settings, knob_settings(job.saved_settings)),
        _Side("draft", job.draft_settings, knob_settings(job.draft_settings)),
    ]
    _open_read_only(score_session)
    try:
        configs = list(
            score_session.scalars(
                select(ScanConfig)
                .where(ScanConfig.project_id == job.project_id, ScanConfig.interval.is_not(None))
                .order_by(ScanConfig.name, ScanConfig.id)
            )
        )
        if not configs:
            raise ValueError("The project has no scan with an interval to score")
        contexts = []
        for config in configs:
            contexts.append(_build_context(score_session, job, config, sides))
            _progress(job_session, job_id)
        scopes = _enumerate_scopes(
            score_session, job, contexts, sides, beat=lambda: _progress(job_session, job_id)
        )
        settling = _settling(score_session, job.project_id)
        window_start = min(ctx.window_start for ctx in contexts)
        window_end = max(ctx.window_end for ctx in contexts)
        planned_events = list(
            score_session.scalars(
                select(PlannedEvent).where(
                    PlannedEvent.project_id == job.project_id,
                    PlannedEvent.ends_at > window_start,
                    PlannedEvent.starts_at < window_end,
                )
            )
        )
        verdicts = _verdicts(score_session, job, window_start=window_start, window_end=window_end)
        _progress(job_session, job_id, scopes_total=len(scopes))

        builder = SummaryBuilder(scopes_total=len(scopes))
        rows: list[dict[str, object]] = []
        memo: CoverageMemo = {}
        partial_reason: str | None = None

        def planned_id(signal: DryRunSignal) -> uuid.UUID | None:
            planned = planned_event_for(
                planned_events,
                scope_type=signal.scope_type,
                scope_ref=signal.scope_ref,
                bucket=signal.bucket,
                direction=signal.direction,
            )
            return planned.id if planned is not None else None

        try:
            for index, scope in enumerate(scopes):
                if _cancel_requested(job_session, job_id):
                    partial_reason = PARTIAL_CANCELLED
                    break
                if clock() - started >= budget_seconds:
                    partial_reason = PARTIAL_BUDGET
                    break
                saved = _score_scope(score_session, scope, sides[0], settling=settling, memo=memo)
                _progress(job_session, job_id)
                draft = _score_scope(score_session, scope, sides[1], settling=settling, memo=memo)
                diff = diff_scope(saved, draft)
                builder.add_scope(
                    scope.scope_type,
                    saved_total=diff.saved,
                    draft_total=diff.draft,
                    saved_planned=sum(1 for s in saved.values() if planned_id(s) is not None),
                    draft_planned=sum(1 for s in draft.values() if planned_id(s) is not None),
                )
                for change, signals in (
                    (CHANGE_APPEARED, diff.appeared),
                    (CHANGE_DISAPPEARED, diff.disappeared),
                ):
                    for signal in signals:
                        planned = planned_id(signal)
                        verdict = verdicts.get(
                            signal_triage_service.signal_key(
                                signal.scan_config_id,
                                signal.scope_type,
                                signal.scope_ref,
                                signal.bucket,
                            )
                        )
                        builder.add_change(
                            scope.scope_type, change, planned=planned is not None, verdict=verdict
                        )
                        rows.append(
                            signal_row(
                                signal, change=change, planned_event_id=planned, verdict=verdict
                            )
                        )
                _progress(
                    job_session,
                    job_id,
                    scopes_done=index + 1,
                )
        except SoftTimeLimitExceeded:
            # The interrupted query may have left either session mid-statement:
            # reset both so the summary queries below still run.
            partial_reason = PARTIAL_BUDGET
            job_session.rollback()
            score_session.rollback()
            _set_read_only(score_session)

        ordered = sort_rows(rows)
        stored = ordered[:MAX_STORED_SIGNALS]
        summary = builder.build(
            weeks=job.weeks,
            window_start=job.window_start,
            window_end=job.window_end,
            ignore_overrides=job.ignore_overrides,
            partial_reason=partial_reason,
            signals_truncated=len(ordered) - len(stored),
            stored_signals_reference=_stored_reference(score_session, job),
            history_short=_history_short(score_session, contexts, sides),
        )
    finally:
        _close_read_only(score_session)

    status = {
        None: AnomalyDryRunStatus.completed,
        PARTIAL_BUDGET: AnomalyDryRunStatus.partial,
        PARTIAL_CANCELLED: AnomalyDryRunStatus.cancelled,
    }[partial_reason].value
    _progress(
        job_session,
        job_id,
        status=status,
        only_running=True,
        completed_at=datetime.now(UTC),
        result_summary=summary,
        signals=stored,
    )
    return status


def execute_dry_run(
    job_session: Session,
    score_session: Session,
    job_id: uuid.UUID,
    *,
    budget_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Claim and run one job; returns its final status, or the claim outcome.

    ``budget_seconds`` defaults to ``settings.anomaly_dry_run_budget_seconds``.
    """
    claim = claim_job(job_session, job_id)
    if claim != CLAIMED:
        return claim
    try:
        return _run(
            job_session,
            score_session,
            job_id,
            budget_seconds=(
                settings.anomaly_dry_run_budget_seconds
                if budget_seconds is None
                else budget_seconds
            ),
            clock=clock,
        )
    except Exception as exc:
        logger.exception("Anomaly settings dry run %s failed", job_id)
        job_session.rollback()
        score_session.rollback()
        try:
            _progress(
                job_session,
                job_id,
                status=AnomalyDryRunStatus.failed.value,
                completed_at=datetime.now(UTC),
                error_message=user_facing_error(exc),
            )
        except Exception:
            logger.exception("Could not record the failure of dry run %s", job_id)
        return AnomalyDryRunStatus.failed.value


@worker_task(
    name="tripl.worker.tasks.metrics.dry_run.run_anomaly_settings_dry_run",
    bind=True,
    max_retries=0,
    # A little above the 15-minute budget, which is checked between scopes: the
    # soft limit only catches a scope that hangs.
    soft_time_limit=17 * 60,
    time_limit=20 * 60,
    lane="warehouse",
)
def run_anomaly_settings_dry_run(self: object, job_id: str) -> dict[str, object]:
    """Score a detector settings dry run off the request path."""
    job_session = _get_sync_session()
    score_session = _get_sync_session()
    try:
        outcome = execute_dry_run(job_session, score_session, uuid.UUID(job_id))
        # Whatever ended this run (or kept it from starting in turn), the oldest
        # waiting job gets its chance; a run still in flight makes this a no-op.
        if outcome != BUSY:
            dispatch_next_pending(job_session)
        return {"job_id": job_id, "outcome": outcome}
    finally:
        score_session.close()
        job_session.close()


@worker_task(
    name="tripl.worker.tasks.metrics.dry_run.requeue_stranded_anomaly_dry_runs",
    lane="fast",
)
def requeue_stranded_anomaly_dry_runs() -> dict[str, int]:
    """Fail dry runs whose worker is gone and start the next waiting one.

    A redelivered task takes over a stale job by itself (:func:`claim_job`); this
    covers the rest: a job nobody picked up in ``STRANDED_AFTER`` is failed, and
    pending jobs are dispatched when nothing is running (a lost broker message
    would otherwise leave them waiting for ever).
    """
    session = _get_sync_session()
    lock_conn = None
    try:
        lock_conn, acquired = try_acquire_advisory_lock(session, _REQUEUE_ADVISORY_LOCK_KEY)
        if not acquired:
            return {"failed": 0, "dispatched": 0}
        now = datetime.now(UTC)
        result = session.execute(
            update(Job)
            .where(
                Job.status == AnomalyDryRunStatus.running.value,
                or_(Job.heartbeat_at.is_(None), Job.heartbeat_at < now - STRANDED_AFTER),
            )
            .values(
                status=AnomalyDryRunStatus.failed.value,
                completed_at=now,
                error_message=STRANDED_MESSAGE,
            )
        )
        failed = int(getattr(result, "rowcount", 0) or 0)
        session.commit()
        dispatched = 1 if dispatch_next_pending(session, now=now) is not None else 0
        return {"failed": failed, "dispatched": dispatched}
    finally:
        release_advisory_lock(
            lock_conn, _REQUEUE_ADVISORY_LOCK_KEY, name="requeue_stranded_anomaly_dry_runs"
        )
        session.close()
