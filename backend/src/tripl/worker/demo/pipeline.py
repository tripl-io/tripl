"""Observed half of demo provisioning: scan, replay, and signals over the demo warehouse.

Runs synchronously in stages after authored builders (:mod:`.scenario`):
catalog scan (``tasks.scan.execute_scan``), initial replay over
``FIRST_BUILD_HISTORY`` ending at :func:`scoring_window` so an incident sits at
the series head for alerting, and signals (catalog metrics, lifecycle, expected
verdicts, planned promo, incident note, search reindex).

:mod:`tripl.worker.demo.provision` owns the stage order, cancel checks, and failure
cleanup. :func:`fill_history` replays older days newest-first after the demo
opens, then runs one full-history scoring pass and the deferred live window.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import uuid
from collections.abc import Awaitable, Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl.config import settings
from tripl.core.adapters import registry as adapter_registry
from tripl.core.bucketing import to_utc
from tripl.core.demo_warehouse import status as demo_warehouse_status
from tripl.core.demo_warehouse import writer as demo_warehouse_writer
from tripl.core.demo_warehouse.calendar import (
    PROMO_EVENT,
    PROMO_TITLE,
    incidents_between,
    promo_windows,
)
from tripl.core.demo_warehouse.engine import connection_message
from tripl.models.alert_correlation_state import AlertCorrelationState
from tripl.models.data_source import DataSource, TestStatus
from tripl.models.domain_enums import (
    AnomalyDirection,
    ChartAnnotationScopeType,
    MetricKind,
    MetricScopeType,
    SignalExpectedReason,
    SignalTriageAction,
)
from tripl.models.metric_anomaly import MetricAnomaly
from tripl.models.metric_definition import MetricDefinition
from tripl.models.metric_value import MetricValue
from tripl.models.planned_event import PlannedEvent
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.models.signal_triage import SignalTriage
from tripl.services.alerting.send_queue import queue_delivery_async
from tripl.services.demo import demo_status
from tripl.services.search.search_service import reindex_project_branch
from tripl.services.signals.anomaly_lock import lock_project_anomalies
from tripl.services.signals.planned_event_service import retag_planned_anomalies
from tripl.worker.demo.constants import REVENUE_METRIC_NAME
from tripl.worker.demo.context import DemoContext
from tripl.worker.tasks import lifecycle as lifecycle_tasks
from tripl.worker.tasks import scan as scan_tasks
from tripl.worker.tasks.metrics import contract_check, demo_window, metric_collect
from tripl.worker.tasks.metrics import tasks as metrics_tasks

logger = logging.getLogger(__name__)

_HOUR = timedelta(hours=1)
_DAY = timedelta(days=1)

#: Planned promo over the revenue metric, anchored on the best recent day.
DEMO_PLANNED_EVENT_LABEL = "Spring promo (planned)"
_PLANNED_EVENT_LOOKBACK_DAYS = 7
_PLANNED_EVENT_LEAD = timedelta(days=1)
_PLANNED_EVENT_SPAN = timedelta(days=2)

#: The note on each weekly promo send's *expected* verdict; the suggestion it
#: leads to on the Annotations page quotes it.
DEMO_WEEKLY_PROMO_NOTE = PROMO_TITLE

#: The note someone left on the newest incident in the inbox.
DEMO_INCIDENT_NOTE = (
    "Looking into it: lines up with the 13:00 UTC change window. Checking the "
    "deploy log before paging anyone."
)


class DemoPipelineError(RuntimeError):
    """A pipeline job finished without completing (its error is in the message)."""


# -- scan -------------------------------------------------------------------------


#: Wait limit for an in-progress cold-warehouse writer backfill.
WAREHOUSE_CATCH_UP_WAIT_SECONDS = 240


def bring_warehouse_current(now: datetime) -> None:
    """Catch up the PostgreSQL demo warehouse to the wall clock before a build reads it.

    Otherwise hours not written yet are scored as silence. The wait limit covers
    only a writer run already in progress, not the inline write. On a writer failure
    ``auto`` builds on the in-memory engine and ``postgres`` re-raises.
    """
    if settings.demo_warehouse_mode == "memory":
        return
    try:
        demo_warehouse_writer.write(None, wait_seconds=WAREHOUSE_CATCH_UP_WAIT_SECONDS)
    except Exception as exc:
        if settings.demo_warehouse_mode == "postgres":
            raise
        logger.warning(
            "demo build at %s: the warehouse writer failed (%s); building on the in-memory engine",
            now.isoformat(),
            type(exc).__name__,
            exc_info=True,
        )
        demo_warehouse_status.warehouse_status(refresh=True)
        demo_warehouse_status.mark_unreachable(
            f"the warehouse writer failed ({type(exc).__name__})"
        )
        return
    demo_warehouse_status.warehouse_status(refresh=True)


async def run_scan_stage(session: AsyncSession, ctx: DemoContext) -> None:
    """The real catalog scan, then the source's connection-status line."""
    await asyncio.to_thread(bring_warehouse_current, ctx.now)
    config_id = _require(ctx.scan_config_id, "scan config")
    job_id = await _new_job(session, config_id)
    await session.run_sync(scan_tasks.execute_scan, str(config_id), str(job_id))
    await _require_completed(session, job_id, "catalog scan")
    await session.run_sync(_stamp_connection, _require(ctx.data_source_id, "data source"), ctx.now)
    await session.commit()


def _stamp_connection(session: Session, data_source_id: uuid.UUID, now: datetime) -> None:
    """Which engine served the scan, as a test of the source would say it."""
    data_source = session.get(DataSource, data_source_id)
    if data_source is None:
        return
    adapter = adapter_registry.build_adapter(data_source)
    try:
        adapter.test_connection()
        data_source.last_test_status = TestStatus.success
        data_source.last_test_message = connection_message(adapter)
    finally:
        adapter.close()
    data_source.last_test_at = now


# -- history ----------------------------------------------------------------------


#: The longest window one replay job covers. A replay samples its JSON
#: properties over its whole window in one query, and the in-memory engine reads
#: at most eight days of events per query.
REPLAY_JOB_SPAN = timedelta(days=7)

#: The window one history fill job covers. Keep it equal to the demo scan's
#: ``replay_chunk_interval``: a job walks its chunks oldest first, so a longer
#: job would leave a gap next to the newer history while the demo is open.
FILL_JOB_SPAN = timedelta(days=1)


def history_windows(
    now: datetime, start: datetime | None = None
) -> list[tuple[datetime, datetime]]:
    """Return replay windows ``[start, end)`` oldest first, split at :func:`_alert_split`.

    Aligns one window boundary right after the earliest complete alertable
    incident bucket so that job ends with an incident at the head of its series;
    remaining spans are chunked by :data:`REPLAY_JOB_SPAN`.
    """
    start = demo_status.history_start(now) if start is None else start
    end = now.replace(minute=0, second=0, microsecond=0)
    split = _alert_split(end)
    cuts = [start]
    # Every cut is a whole job span from the start until the split, so the
    # split's own job is the only short one (and the scoring job, below).
    while cuts[-1] + REPLAY_JOB_SPAN < (split if split is not None and split > start else end):
        cuts.append(cuts[-1] + REPLAY_JOB_SPAN)
    if split is not None and cuts[-1] < split < end:
        cuts.append(split)
    elif split == end and cuts[-1] < end - _HOUR:
        # The hour to alert on is the last one before the build hour, so the
        # scoring window is the live collection, which resumes where a replay
        # stopped. Cut one hour before the end so a replay always runs first:
        # without one, the live collection stores next to nothing.
        cuts.append(end - _HOUR)
    cuts.append(end)
    return list(zip(cuts, cuts[1:], strict=False))


def scoring_window(now: datetime, start: datetime | None = None) -> tuple[datetime, datetime]:
    """Return the ``[start, end)`` range scored by the build's detection pass.

    Ends at :func:`_alert_split` so the incident is the newest bucket seen by
    dispatch. Starts at ``start`` (default full history) so all three weekly
    promo sends in the first 21 days are scored for expected-verdict suggestions.
    """
    end = now.replace(minute=0, second=0, microsecond=0)
    split = _alert_split(end)
    scored_to = split if split is not None else end
    return (demo_status.history_start(now) if start is None else start), scored_to


def _alert_split(end: datetime) -> datetime | None:
    # Pick the earliest complete incident bucket at most 22h old, so its alert is
    # still fresh when the build runs into the next hour. Fall back to a 23h old
    # bucket when there is no younger one. Do not pick the newest: the release
    # check ends here too, and a later end gives it more of the next release's
    # beta, which can then be reported as a regression.
    earliest = end - timedelta(hours=23)
    candidates = [
        bucket
        for incident in incidents_between(end - 2 * _DAY, end)
        for bucket in _hours(incident.start, incident.end)
        if earliest <= bucket and bucket + _HOUR <= end
    ]
    fresh = [bucket for bucket in candidates if bucket >= end - timedelta(hours=22)]
    pool = fresh or candidates
    return min(pool) + _HOUR if pool else None


def _hours(start: datetime, end: datetime) -> list[datetime]:
    out: list[datetime] = []
    bucket = start
    while bucket < end:
        out.append(bucket)
        bucket += _HOUR
    return out


async def run_history_stage(
    session: AsyncSession,
    ctx: DemoContext,
    *,
    deliveries: list[str],
    between_jobs: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Replay ``FIRST_BUILD_HISTORY`` and append filed alert delivery ids to ``deliveries``.

    Scores once at the alerting split instead of per job; defers the post-split
    live window to :func:`fill_history` when older history remains (running only
    ``check_field_contracts`` now). Awaits ``between_jobs`` after each commit.
    """
    config_id = _require(ctx.scan_config_id, "scan config")
    start = demo_status.first_build_start(ctx.now)
    windows = history_windows(ctx.now, start)
    scored_from, scored_to = scoring_window(ctx.now, start)
    contracts_only: tuple[datetime, datetime] | None = None
    if fill_windows(ctx.now) and windows[-1][1] != scored_to:
        # The live window waits for the history fill, which runs it last: the
        # dispatcher alerts on an incident only at the head of its series, so
        # the fill's scoring pass must come before any hour after the split.
        # Its field-contract check, which stores no hour, runs now (below): the
        # demo opens with the contract violations the warehouse carries.
        contracts_only = windows[-1]
        windows = windows[:-1]
    for time_from, time_to in windows:
        # The last window is the scheduler's first tick rather than a replay: a
        # replay skips the field-contract check (so the contract violations the
        # warehouse carries are never filed) and leaves the freshness watermarks
        # alone. A live collection resumes where the replays stopped, which is
        # this window's start, and runs up to the current hour.
        live = time_to == windows[-1][1] and time_to == _hour(ctx.now)
        await _collect(
            session,
            config_id,
            None if live else (time_from, time_to),
            "metrics collection" if live else "replay",
            deliveries=deliveries,
            score_from=scored_from if time_to == scored_to else None,
        )
        if between_jobs is not None:
            await between_jobs()
    if contracts_only is not None:
        await session.run_sync(
            contract_check.check_field_contracts,
            config_id,
            time_from=contracts_only[0],
            time_to=contracts_only[1],
        )


async def _collect(
    session: AsyncSession,
    config_id: uuid.UUID,
    window: tuple[datetime, datetime] | None,
    what: str,
    *,
    deliveries: list[str],
    score_from: datetime | None = None,
) -> None:
    """Run one real collection job to completion; ``what`` names it in a failure.

    No ``window`` is a live collection: it resumes where the stored history
    stops. The job only stores what it reads unless ``score_from`` is given: it
    then also detects, attributes and dispatches from that instant on.
    """
    time_from, time_to = (stamp.isoformat() for stamp in window) if window else (None, None)
    job_id = await _new_job(session, config_id)
    with _collector_paused():
        await session.run_sync(
            metrics_tasks.execute_collect_metrics,
            str(config_id),
            str(job_id),
            time_from,
            time_to,
            enqueue_delivery=deliveries.append,
            skip_detection=score_from is None,
            evaluation_from=score_from,
        )
    await _require_completed(session, job_id, what)


@contextmanager
def _collector_paused() -> Iterator[None]:
    """Pause cyclic GC for one collection job, then run a single full collection.

    Avoids repeated GC scans over cached warehouse hours and the session identity
    map. The pause is process-wide. It is safe because a worker process runs one
    task at a time.
    """
    if not gc.isenabled():
        yield
        return
    gc.disable()
    try:
        yield
    finally:
        gc.enable()
        gc.collect()


# -- history fill -----------------------------------------------------------------


def fill_windows(now: datetime) -> list[tuple[datetime, datetime]]:
    """Return pre-first-build history in :data:`FILL_JOB_SPAN` windows, oldest first.

    Sliced backwards from ``first_build_start`` so newest-first replay runs whole
    days adjacent to the first build and leaves any short remainder for last.
    """
    start, end = demo_status.history_start(now), demo_status.first_build_start(now)
    cuts = [end]
    while cuts[-1] > start:
        cuts.append(max(cuts[-1] - FILL_JOB_SPAN, start))
    cuts.reverse()
    return list(zip(cuts, cuts[1:], strict=False))


async def fill_history(
    session: AsyncSession,
    ctx: DemoContext,
    *,
    deliveries: list[str],
    between_jobs: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Replay pre-first-build history newest-first, then score and finish tail steps.

    The second scoring pass covers the whole history, because two days are too
    short a baseline to flag volume incidents. The dispatcher's per-scope state
    keeps the first build's alerts from repeating. The caller queues the deliveries.
    """
    config_id = _require(ctx.scan_config_id, "scan config")

    # Key by ``time_to`` only: ``clamp_demo_window_start`` can advance
    # ``time_from``, while fill-window ends are distinct and <= ``first_build_start``.
    done = {
        str(summary.get("time_to"))
        for summary in await demo_status.replay_summaries(
            session, config_id, statuses=(ScanJobStatus.completed,)
        )
    }
    for time_from, time_to in reversed(fill_windows(ctx.now)):
        if time_to.isoformat() in done:
            continue
        # Skip windows already dropped past the warehouse horizon so clamping
        # does not fail the whole fill. Read horizon off the event loop.
        horizon = await asyncio.to_thread(demo_window.demo_warehouse_horizon, datetime.now(UTC))
        if time_to <= horizon:
            # Worth a warning: the oldest window holds the history's first
            # weekly promo send, and the planned-window suggestion needs three
            # verdicts of it, so a dropped window can cost the demo that card.
            logger.warning(
                "demo.history_fill.window_dropped config_id=%s time_from=%s time_to=%s horizon=%s",
                config_id,
                time_from.isoformat(),
                time_to.isoformat(),
                horizon.isoformat(),
            )
            continue
        await _collect(
            session, config_id, (time_from, time_to), "history replay", deliveries=deliveries
        )
        if between_jobs is not None:
            await between_jobs()

    # Then the first build's tail, in the order a one-phase build runs it: the
    # scoring pass ending at the alerting split (the incident at the head of
    # its series), then the live collection up to the build hour, which the
    # first build left for last.
    scored_from, scored_to = scoring_window(ctx.now)
    live_scores = scored_to == _hour(ctx.now)
    if not live_scores:
        await _collect(
            session,
            config_id,
            (scored_to - _HOUR, scored_to),
            "history scoring",
            deliveries=deliveries,
            score_from=scored_from,
        )
    await _collect(
        session,
        config_id,
        None,
        "metrics collection",
        deliveries=deliveries,
        score_from=scored_from if live_scores else None,
    )
    await collect_catalog_metrics(session, ctx, kinds={MetricKind.event_composition})
    await mark_weekly_promo_expected(session, ctx)
    await session.run_sync(lock_project_anomalies, ctx.project_id)
    await session.run_sync(retag_planned_anomalies, ctx.project_id)
    await session.commit()
    # Run the lifecycle pass again now that the hours up to the build hour are
    # stored. The first build's pass sees only the hours before the alerting
    # split, so a low-volume deprecated event can show no traffic in the last 24
    # hours and get no sunset finding.
    await session.run_sync(
        lifecycle_tasks.compute_lifecycle_findings,
        now=datetime.now(UTC),
        project_id=ctx.project_id,
    )
    await session.commit()
    await note_newest_incident(session, ctx)


# -- signals ----------------------------------------------------------------------


async def run_signals_stage(session: AsyncSession, ctx: DemoContext) -> None:
    await collect_catalog_metrics(session, ctx)
    await session.run_sync(
        lifecycle_tasks.compute_lifecycle_findings,
        now=datetime.now(UTC),
        project_id=ctx.project_id,
    )
    await session.commit()
    await mark_weekly_promo_expected(session, ctx)
    await plan_promo_over_revenue(session, ctx)
    await note_newest_incident(session, ctx)
    await reindex_project_branch(
        session,
        project_id=ctx.project_id,
        branch_id=ctx.branch_id,
        slug=ctx.slug,
        schedule_embeddings=False,
        commit=False,
    )
    await session.commit()


async def collect_catalog_metrics(
    session: AsyncSession, ctx: DemoContext, *, kinds: Collection[MetricKind] | None = None
) -> None:
    """Collect demo catalog metrics (filtered by ``kinds`` if given) over whole days.

    Fact and SQL metrics read the warehouse directly. ``event_composition`` metrics
    read stored event counts, so :func:`fill_history` collects them again once the
    older history is stored.
    """
    day_end = ctx.now.replace(hour=0, minute=0, second=0, microsecond=0)
    window = (day_end - demo_status.history_days() * _DAY, day_end)
    await session.run_sync(
        _collect_metrics, list(ctx.metric_ids.values()), kinds=kinds, window=window
    )
    await session.commit()


def _collect_metrics(
    session: Session,
    metric_ids: Sequence[uuid.UUID],
    *,
    kinds: Collection[MetricKind] | None,
    window: tuple[datetime, datetime],
) -> None:
    definitions = list(
        session.scalars(select(MetricDefinition).where(MetricDefinition.id.in_(metric_ids)))
    )
    if kinds is not None:
        definitions = [metric for metric in definitions if metric.kind in kinds]
    facts = [metric for metric in definitions if metric.kind == MetricKind.fact]
    for metric in definitions:
        if metric not in facts:
            metric_collect.execute_collect_metric_definition(
                session, str(metric.id), window=window, dispatch_alerts=False
            )
    totals = metric_collect._run_fact_metrics_batch(
        session, definitions=facts, window_override=window, dispatch_alerts=False
    )
    if totals["errors"]:
        # The batch records a failed metric and goes on; a demo missing one is a
        # failed build.
        failed = [
            f"{metric.name}: {metric.last_collection_error}"
            for metric in facts
            if metric.last_collection_error is not None
        ]
        raise RuntimeError(f"Demo fact metrics failed to collect: {'; '.join(failed)}")


async def mark_weekly_promo_expected(session: AsyncSession, ctx: DemoContext) -> int:
    """Mark the first spike bucket of each weekly promo window as expected.

    Preserves existing verdicts across re-scoring and removes stale demo-note
    verdicts whose anomaly disappeared once the full baseline absorbed it.
    """
    event_id = ctx.event_ids.get(PROMO_EVENT)
    if event_id is None or ctx.scan_config_id is None:
        return 0
    start = demo_status.history_start(ctx.now)
    windows = promo_windows(start, ctx.now)
    anomalies = (
        (
            await session.execute(
                select(MetricAnomaly)
                .where(
                    MetricAnomaly.scan_config_id == ctx.scan_config_id,
                    MetricAnomaly.scope_type == MetricScopeType.event.value,
                    MetricAnomaly.scope_ref == str(event_id),
                    MetricAnomaly.direction == AnomalyDirection.spike.value,
                    MetricAnomaly.bucket >= start,
                )
                .order_by(MetricAnomaly.bucket)
            )
        )
        .scalars()
        .all()
    )
    flagged = {to_utc(anomaly.bucket) for anomaly in anomalies}
    verdicts: list[datetime] = []
    triages = (
        (
            await session.execute(
                select(SignalTriage).where(
                    SignalTriage.project_id == ctx.project_id,
                    SignalTriage.scan_config_id == ctx.scan_config_id,
                    SignalTriage.scope_type == MetricScopeType.event.value,
                    SignalTriage.scope_ref == str(event_id),
                    SignalTriage.action == SignalTriageAction.expected.value,
                )
            )
        )
        .scalars()
        .all()
    )
    for triage in triages:
        if triage.bucket is None:
            continue
        bucket = to_utc(triage.bucket)
        if triage.note == DEMO_WEEKLY_PROMO_NOTE and bucket not in flagged:
            await session.delete(triage)
            continue
        verdicts.append(bucket)
    marked = 0
    for window_start, window_end in windows:
        inside = [
            anomaly for anomaly in anomalies if window_start <= to_utc(anomaly.bucket) < window_end
        ]
        if not inside or any(window_start <= bucket < window_end for bucket in verdicts):
            continue
        session.add(
            SignalTriage(
                project_id=ctx.project_id,
                scan_config_id=ctx.scan_config_id,
                scope_type=MetricScopeType.event.value,
                scope_ref=str(event_id),
                action=SignalTriageAction.expected.value,
                bucket=inside[0].bucket,
                note=DEMO_WEEKLY_PROMO_NOTE,
                expected_reason=SignalExpectedReason.campaign.value,
                created_by_user_id=ctx.created_by,
            )
        )
        marked += 1
    await session.commit()
    return marked


async def plan_promo_over_revenue(session: AsyncSession, ctx: DemoContext) -> None:
    """The planned promo window, around the best revenue day of the last week."""
    metric_id = ctx.metric_ids.get(REVENUE_METRIC_NAME)
    if metric_id is None:
        return
    since = ctx.now - _PLANNED_EVENT_LOOKBACK_DAYS * _DAY
    best = (
        await session.execute(
            select(MetricValue.bucket)
            .where(
                MetricValue.metric_definition_id == metric_id,
                MetricValue.scan_config_id.is_(None),
                MetricValue.bucket >= since,
            )
            .order_by(MetricValue.value.desc(), MetricValue.bucket.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    anchor = to_utc(best) if best is not None else ctx.now - 2 * _DAY
    await session.run_sync(lock_project_anomalies, ctx.project_id)
    session.add(
        PlannedEvent(
            project_id=ctx.project_id,
            label=DEMO_PLANNED_EVENT_LABEL,
            description=(
                "A spring promotion planned to lift revenue. A spike inside the "
                "window is expected: it is drawn, but raises no alert."
            ),
            starts_at=anchor - _PLANNED_EVENT_LEAD,
            ends_at=anchor - _PLANNED_EVENT_LEAD + _PLANNED_EVENT_SPAN,
            direction=AnomalyDirection.spike.value,
            scope_type=ChartAnnotationScopeType.metric.value,
            scope_ref=str(metric_id),
            created_by_user_id=ctx.created_by,
        )
    )
    await session.flush()
    await session.run_sync(retag_planned_anomalies, ctx.project_id)
    await session.commit()


async def note_newest_incident(session: AsyncSession, ctx: DemoContext) -> None:
    """Leave a note on the newest open incident in the inbox (a comment on it).

    One note: the history fill runs this again once its alerts are filed, and
    the note moves to whatever incident is newest then. A note a visitor wrote
    there is never replaced; the demo's own then stays where it was.
    """
    newest = (
        await session.execute(
            select(AlertCorrelationState.id, AlertCorrelationState.note)
            .where(AlertCorrelationState.project_id == ctx.project_id)
            .order_by(
                AlertCorrelationState.last_seen_at.desc().nullslast(),
                AlertCorrelationState.id,
            )
            .limit(1)
        )
    ).first()
    if newest is None or newest.note not in (None, DEMO_INCIDENT_NOTE):
        return
    await session.execute(
        update(AlertCorrelationState)
        .where(
            AlertCorrelationState.project_id == ctx.project_id,
            AlertCorrelationState.note == DEMO_INCIDENT_NOTE,
        )
        .values(note=None)
        .execution_options(synchronize_session=False)
    )
    # Conditional: the demo is open during the fill, so a note can land between
    # the read above and this write.
    await session.execute(
        update(AlertCorrelationState)
        .where(AlertCorrelationState.id == newest.id, AlertCorrelationState.note.is_(None))
        .values(note=DEMO_INCIDENT_NOTE)
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def enqueue_alert_deliveries(session: AsyncSession, delivery_ids: list[str]) -> None:
    """Queue the deliveries the replay filed, with the commit that opens the demo.

    The seam a test suite replaces (looked up on this module at call time).
    """
    for delivery_id in delivery_ids:
        await queue_delivery_async(session, delivery_id)


# -- helpers ----------------------------------------------------------------------


def _hour(now: datetime) -> datetime:
    return now.replace(minute=0, second=0, microsecond=0)


def _require[T](value: T | None, what: str) -> T:
    if value is None:
        msg = f"The demo recipe did not author its {what}"
        raise DemoPipelineError(msg)
    return value


async def _new_job(session: AsyncSession, config_id: uuid.UUID) -> uuid.UUID:
    job = ScanJob(scan_config_id=config_id, status=ScanJobStatus.pending.value)
    session.add(job)
    await session.commit()
    return job.id


async def _require_completed(session: AsyncSession, job_id: uuid.UUID, what: str) -> None:
    status, error = (
        await session.execute(
            select(ScanJob.status, ScanJob.error_message).where(ScanJob.id == job_id)
        )
    ).one()
    if status != ScanJobStatus.completed.value:
        msg = f"The demo {what} ended {status}: {error or 'no error recorded'}"
        raise DemoPipelineError(msg)
