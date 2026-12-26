"""The observed half of a demo: tripl's own pipeline over the demo warehouse.

After the authored builders (:mod:`.scenario`) have written the plan, the
seed task runs, synchronously and on its own session, exactly what a team's
first week with tripl would:

* **scan** — the real catalog scan (``tasks.scan.execute_scan``) over the
  demo source: it matches the authored events by name, records field observed
  values and variable contexts, and finds the open value drift the warehouse
  carries;
* **history** — a real metrics replay (``tasks.metrics.execute_collect_metrics``)
  over the last :data:`FIRST_BUILD_HISTORY` in one-day chunks, so the demo
  opens in seconds rather than minutes. One job ends just after the newest
  incident's first complete hour; that job alone also runs detection,
  attribution and dispatch, once, over what the build holds
  (:func:`scoring_window`). The window after it is the scheduler's first live
  collection, up to the seed hour: it runs the field-contract check a replay
  skips (the warehouse breaks the ``currency`` enum with GBP and the
  ``amount`` minimum with 0.00 rows), files the unplanned names in the
  reconciliation inbox and starts the source's freshness watermarks. When
  there is older history to fill, the fill runs it, after its own scoring pass:
  the dispatcher alerts on an incident only at the head of its series.
  Everything these jobs observe — anomalies, attributions, distribution drift, schema drift, release
  regressions and markers, shadow candidates, coverage — is the pipeline's;
* **signals** — the catalog metrics through the worker's collectors, the
  lifecycle pass, then the human reactions to what was observed (the stated
  exceptions to "observations are scanned"): the weekly promo's anomalies
  marked expected, the planned promo over a catalog metric, a note on the
  newest incident. The search index is rebuilt last.

Each stage commits as the worker does. ``demo_service`` owns the stages, the
cancel checks between them and the cleanup on failure.

The rest of the history (back to :func:`~.noise.history_days`) is filled once
the demo is open, by a task of its own (:func:`fill_history`): one-day replay
jobs that only store, newest first — a visitor looks at the last days first,
so the history grows back from the first build a day at a time — then one
detection, attribution and dispatch pass over the whole history, then the
steps that read the whole history — the composition metrics derived from it,
the weekly promo verdicts, the planned-window tags, the lifecycle pass, the
note on the newest incident.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import uuid
from collections.abc import Awaitable, Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl.config import settings
from tripl.core.bucketing import to_utc
from tripl.core.demo_warehouse import incidents_between, promo_windows
from tripl.core.demo_warehouse.calendar import PROMO_EVENT, PROMO_TITLE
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
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus
from tripl.models.signal_triage import SignalTriage
from tripl.services.demo import noise
from tripl.services.demo.builders.catalog import REVENUE_METRIC_NAME
from tripl.services.demo.scenario import DemoContext
from tripl.services.planned_event_service import retag_planned_anomalies
from tripl.services.search_service import reindex_project_branch

logger = logging.getLogger(__name__)

STAGE_PLAN = "plan"
STAGE_SCAN = "scan"
STAGE_HISTORY = "history"
STAGE_SIGNALS = "signals"

_HOUR = timedelta(hours=1)
_DAY = timedelta(days=1)

#: The planned promo over the revenue metric (F18): a promotion the team ran,
#: drawn around the best recent revenue day, so its lift is expected.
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


#: How long a build waits for a writer run already in progress (a cold
#: warehouse's first backfill writes ~30 days; measured well under a minute).
WAREHOUSE_CATCH_UP_WAIT_SECONDS = 240


def bring_warehouse_current(now: datetime) -> None:
    """Make the PostgreSQL warehouse hold every row up to ``now`` before a build reads it.

    The writer task runs every five minutes, so a build that starts between two runs
    — or on a fresh install whose first backfill is still running — would replay
    days the warehouse does not hold yet and score them as silence. This runs
    the writer inline (waiting for a run in progress), then refreshes the status
    cache so the engine choice that follows sees the result. A no-op on the
    in-memory engine, and where the warehouse is not reachable.

    The writer writes through the current slice of the WALL clock, which covers
    ``now`` (the build's hour-floored clock) and stamps a true ``last_run_at``.
    In ``auto`` mode a writer failure is logged and the build carries on: the
    refreshed status then reports the warehouse unhealthy and the build runs on
    the in-memory engine, as a demo does wherever the warehouse is not ready.
    ``DEMO_WAREHOUSE_MODE=postgres`` asked for the warehouse, so there the
    failure fails the build.
    """
    from tripl.core.demo_warehouse import writer
    from tripl.core.demo_warehouse.status import mark_unreachable, warehouse_status

    if settings.demo_warehouse_mode == "memory":
        return
    try:
        writer.write(None, wait_seconds=WAREHOUSE_CATCH_UP_WAIT_SECONDS)
    except Exception as exc:
        if settings.demo_warehouse_mode == "postgres":
            raise
        logger.warning(
            "demo build at %s: the warehouse writer failed (%s); building on the in-memory engine",
            now.isoformat(),
            type(exc).__name__,
            exc_info=True,
        )
        warehouse_status(refresh=True)
        mark_unreachable(f"the warehouse writer failed ({type(exc).__name__})")
        return
    warehouse_status(refresh=True)


async def run_scan_stage(session: AsyncSession, ctx: DemoContext) -> None:
    """The real catalog scan, then the source's connection-status line."""
    await asyncio.to_thread(bring_warehouse_current, ctx.now)
    config_id = _require(ctx.scan_config_id, "scan config")
    job_id = await _new_job(session, config_id)

    from tripl.worker.tasks.scan import execute_scan

    await session.run_sync(execute_scan, str(config_id), str(job_id))
    await _require_completed(session, job_id, "catalog scan")
    await session.run_sync(_stamp_connection, _require(ctx.data_source_id, "data source"), ctx.now)
    await session.commit()


def _stamp_connection(session: Session, data_source_id: uuid.UUID, now: datetime) -> None:
    """Which engine served the scan, as a test of the source would say it."""
    from tripl.core.adapters.registry import build_adapter

    data_source = session.get(DataSource, data_source_id)
    if data_source is None:
        return
    adapter = build_adapter(data_source)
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

#: The window one history fill job covers: one replay chunk (the demo scan's
#: ``replay_chunk_interval``). A job walks its chunks oldest first, so a
#: week-long fill job filled each week from its old edge while the weeks went
#: newest first: an open demo showed its last two days, a gap, and a week
#: growing towards them. One chunk per job, the fill reaches back day by day.
FILL_JOB_SPAN = timedelta(days=1)


#: The history the first build replays before the demo opens; the rest is
#: filled afterwards (:func:`fill_history`). Two days hold the incident the
#: build alerts on (:func:`_alert_split` looks back that far) and enough hours
#: for every scope's baseline to clear ``min_history_buckets``.
FIRST_BUILD_HISTORY = timedelta(days=2)


def first_build_start(now: datetime) -> datetime:
    """The first hour the first build replays: :data:`FIRST_BUILD_HISTORY` back."""
    end = now.replace(minute=0, second=0, microsecond=0)
    return max(noise.history_start(now), end - FIRST_BUILD_HISTORY)


def first_build_span() -> timedelta:
    """How much history the first build replays (its progress bar's 100 %)."""
    return min(FIRST_BUILD_HISTORY, timedelta(days=noise.history_days()))


def history_windows(
    now: datetime, start: datetime | None = None
) -> list[tuple[datetime, datetime]]:
    """The replay's walk-forward windows ``[start, end)``, oldest first.

    ``now`` is the seed hour; ``start`` defaults to the whole history's. One
    window ends right after the earliest complete incident bucket that is still
    recent enough to alert on, :func:`_alert_split` (the dispatcher alerts only
    on a scope's newest bucket, and only within a day of the wall clock), so
    that job ends with an
    incident at the head of its series; the rest is cut into
    :data:`REPLAY_JOB_SPAN` jobs.
    """
    start = noise.history_start(now) if start is None else start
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
        # An incident is still running at the build hour: its newest complete
        # hour is the one before it, so the scoring window is the last one,
        # the live collection. That collection resumes where a replay stopped,
        # so a replay must stop somewhere: it gets the incident's head hour
        # alone. Without this cut the first build's only window was live, and
        # resumed from no replay: it stored next to nothing.
        cuts.append(end - _HOUR)
    cuts.append(end)
    return list(zip(cuts, cuts[1:], strict=False))


def scoring_window(now: datetime, start: datetime | None = None) -> tuple[datetime, datetime]:
    """The ``[start, end)`` a build's one detection pass scores.

    It ends where the alerting job ends (:func:`history_windows`), so the
    incident there is the newest bucket the pass sees and the dispatcher files
    its alert; the hours after it are stored, and the scheduler's next
    collection scores them. It starts at ``start`` (default: the whole
    history's): the fit behind each scope reads the whole stored history either
    way, so scoring all of it costs next to nothing.

    All of it, because the weekly promo's verdicts need it. A send is flagged
    only before the hour-of-week baseline has three weeks of sends to expect it
    from, that is in the history's first 21 days, and the planned-window
    suggestion needs three verdicts: every send of those 21 days (exactly three,
    :func:`.noise.history_start`), the first one included.
    """
    end = now.replace(minute=0, second=0, microsecond=0)
    split = _alert_split(end)
    scored_to = split if split is not None else end
    return (noise.history_start(now) if start is None else start), scored_to


def _alert_split(end: datetime) -> datetime | None:
    # A bucket at or after ``end - 23h`` is within 24h of any instant inside
    # the seed hour, and ``bucket + 1h <= end`` keeps it complete. Freshness is
    # judged on the wall clock when the alert is dispatched (demos widen dispatch
    # too, to noise.DEMO_RECENT_SIGNAL_WINDOW_HOURS), which
    # can be past the seed hour (a build that runs into the next hour), and a
    # 23-hour-old head closes as that hour ends. So the earliest
    # bucket at most 22 hours old, and a 23-hour-old one only when there is
    # none: on the hour a two-hour incident's successor starts (six hours in a
    # rotation). The EARLIEST, not the newest: the scoring pass ends there,
    # and so does the history the release-regression check is anchored on;
    # ending later hands it more of the next release's beta, enough for the
    # beta's own regression to fire the quiet release rule.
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
    """Collect the first build's history; collect the alert deliveries it files.

    The last :data:`FIRST_BUILD_HISTORY` only (:func:`fill_history` replays the
    rest once the demo is open, and then runs the live window this leaves out
    when there is a rest to fill; of that window this runs only the
    field-contract check). Every job stores its window, and one of them —
    the job ending at the alerting split — also scores :func:`scoring_window`:
    a single detection, attribution and dispatch pass, where a job each would
    re-fit every scope's seasonal model once per job.

    ``between_jobs`` is awaited after each committed job (the caller's cancel
    check); the deliveries are enqueued by the caller once the demo is ready.
    """
    config_id = _require(ctx.scan_config_id, "scan config")

    from tripl.worker.tasks.metrics.tasks import execute_collect_metrics

    start = first_build_start(ctx.now)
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
        scores = time_to == scored_to
        job_id = await _new_job(session, config_id)
        with _collector_paused():
            await session.run_sync(
                execute_collect_metrics,
                str(config_id),
                str(job_id),
                None if live else time_from.isoformat(),
                None if live else time_to.isoformat(),
                enqueue_delivery=deliveries.append,
                skip_detection=not scores,
                evaluation_from=scored_from if scores else None,
            )
        await _require_completed(session, job_id, "metrics collection" if live else "replay")
        if between_jobs is not None:
            await between_jobs()
    if contracts_only is not None:
        from tripl.worker.tasks.metrics.contract_check import check_field_contracts

        await session.run_sync(
            check_field_contracts,
            config_id,
            time_from=contracts_only[0],
            time_to=contracts_only[1],
        )


@contextmanager
def _collector_paused() -> Iterator[None]:
    """The cyclic garbage collector off for one collection job, then one full pass.

    A job allocates millions of short-lived rows and keys beside long-lived
    ones (the warehouse model's cached hours, the session's identity map), and
    the collector's repeated passes over the long-lived ones were about 40 % of
    a replay's time. Paused for the job, its garbage is reclaimed in one pass at
    the end; a job holds what it allocates for its own duration anyway. The
    seed runs alone in its worker process (or inline in a test), so the pause
    meets no other work.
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


def history_progress(
    summaries: Sequence[Mapping[str, object]],
    *,
    span: timedelta | None = None,
    until: datetime | None = None,
) -> int:
    """0-100 through a replay, from the replay jobs' own progress summaries.

    Each replay job records its window and completed chunks as it goes
    (``tasks.metrics._heartbeat_replay_progress``); the share of ``span``
    (default: the whole history, :func:`.noise.history_days`) they cover is the
    progress. ``until`` counts only the jobs that end by it — the history fill's
    jobs, not the first build's. A window two jobs covered (one left behind by
    a worker that died, and the one that resumed it) counts once, at the
    furthest either got. 99 at most: a replay is done only when the
    provisioning says so.
    """
    total = (span or timedelta(days=noise.history_days())).total_seconds()
    if total <= 0:
        return 0
    shares: dict[tuple[datetime, datetime], float] = {}
    for summary in summaries:
        try:
            time_from = to_utc(datetime.fromisoformat(str(summary["time_from"])))
            time_to = to_utc(datetime.fromisoformat(str(summary["time_to"])))
            done = int(str(summary.get("replay_chunks_completed") or 0))
            chunks = int(str(summary.get("replay_chunks_total") or 0))
        except KeyError, ValueError, TypeError:
            continue
        if chunks <= 0 or (until is not None and time_to > until):
            continue
        window = (time_from, time_to)
        shares[window] = max(shares.get(window, 0.0), min(done, chunks) / chunks)
    covered = sum((end - start).total_seconds() * share for (start, end), share in shares.items())
    return max(0, min(99, int(100 * covered / total)))


# -- history fill -----------------------------------------------------------------


def fill_windows(now: datetime) -> list[tuple[datetime, datetime]]:
    """The history the first build left out, in :data:`FILL_JOB_SPAN` jobs, oldest first.

    Cut BACKWARDS from :func:`first_build_start`: :func:`fill_history` runs the
    windows newest first, so each one is a whole day ending where the newer
    history begins, and the short remainder — the history starts at midnight,
    the first build at the build hour — is the oldest window, the last one
    replayed. Listed oldest first all the same, so the list reads as the
    history's tiling.
    """
    start, end = noise.history_start(now), first_build_start(now)
    cuts = [end]
    while cuts[-1] > start:
        cuts.append(max(cuts[-1] - FILL_JOB_SPAN, start))
    cuts.reverse()
    return list(zip(cuts, cuts[1:], strict=False))


def fill_progress(summaries: Sequence[Mapping[str, object]], now: datetime) -> int:
    """0-100 through :func:`fill_history`, for a demo built at ``now``."""
    end = first_build_start(now)
    return history_progress(summaries, span=end - noise.history_start(now), until=end)


async def fill_history(
    session: AsyncSession,
    ctx: DemoContext,
    *,
    deliveries: list[str],
    between_jobs: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Replay the history the first build left out, then score it all once.

    Runs after the demo is open, on the build's clock (``ctx.now``). The
    :func:`fill_windows` jobs only store, newest first: the demo is open while
    they run, and a visitor reads the last days before the weeks behind them,
    so the history grows back from the first build one day per job (an
    oldest-first walk left the last week empty until the end). A window a
    completed replay already covers (a re-claimed
    job) is not replayed again, and one the warehouse has dropped by then is
    skipped. Then one short replay
    ending where the first build's scoring ended re-scores
    :func:`scoring_window` over the whole history and dispatches what it
    finds: two days are too short a baseline for the volume incidents, so
    their alerts are filed here, while the dispatcher's per-scope state keeps
    the ones the first build filed from repeating. Then the live collection
    the first build left out (it would have put hours after the incident at
    the head of its series), and last the steps that read the whole history.
    The deliveries are enqueued by the caller.
    """
    config_id = _require(ctx.scan_config_id, "scan config")

    from tripl.worker.tasks.metrics import demo_window
    from tripl.worker.tasks.metrics.tasks import execute_collect_metrics

    # Keyed on the window's END only: a job whose start the warehouse horizon
    # clamped (``demo_window.clamp_demo_window_start``) records a later
    # ``time_from`` than the window it ran, and would never match it again.
    # Ends cannot collide: the fill windows' ends are distinct and all at or
    # before ``first_build_start``, while every first-build job ends after it.
    done = {
        str(summary.get("time_to"))
        for summary in await replay_summaries(
            session, config_id, statuses=(ScanJobStatus.completed,)
        )
    }
    for time_from, time_to in reversed(fill_windows(ctx.now)):
        if time_to.isoformat() in done:
            continue
        # Newest first, the oldest window runs last, by when the warehouse may
        # have dropped it (the writer's size-cap backstop drops the oldest day
        # partition after UTC midnight). A window wholly past the horizon would
        # fail its job — the clamp raises when nothing of it is left — and with
        # it the whole fill; skipped, its hours stay uncovered, which the
        # detector reads as missing data. The horizon reads the warehouse's
        # status over a sync connection, so it runs off the event loop.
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
        job_id = await _new_job(session, config_id)
        with _collector_paused():
            await session.run_sync(
                execute_collect_metrics,
                str(config_id),
                str(job_id),
                time_from.isoformat(),
                time_to.isoformat(),
                skip_detection=True,
            )
        await _require_completed(session, job_id, "history replay")
        if between_jobs is not None:
            await between_jobs()

    # Then the first build's tail, in the order a one-phase build runs it: the
    # scoring pass ending at the alerting split (the incident at the head of
    # its series), then the live collection up to the build hour, which the
    # first build left for last.
    scored_from, scored_to = scoring_window(ctx.now)
    live_scores = scored_to == _hour(ctx.now)
    if not live_scores:
        job_id = await _new_job(session, config_id)
        with _collector_paused():
            await session.run_sync(
                execute_collect_metrics,
                str(config_id),
                str(job_id),
                (scored_to - _HOUR).isoformat(),
                scored_to.isoformat(),
                enqueue_delivery=deliveries.append,
                evaluation_from=scored_from,
            )
        await _require_completed(session, job_id, "history scoring")
    job_id = await _new_job(session, config_id)
    with _collector_paused():
        await session.run_sync(
            execute_collect_metrics,
            str(config_id),
            str(job_id),
            None,
            None,
            enqueue_delivery=deliveries.append,
            skip_detection=not live_scores,
            evaluation_from=scored_from if live_scores else None,
        )
    await _require_completed(session, job_id, "metrics collection")
    await collect_catalog_metrics(session, ctx, kinds={MetricKind.event_composition})
    await mark_weekly_promo_expected(session, ctx)
    await session.run_sync(retag_planned_anomalies, ctx.project_id)
    await session.commit()
    # Again, now that the live collection has stored the hours up to the build
    # hour: the first build left them to this fill, and its lifecycle pass read
    # "volume in the last 24 hours" off the one or two stored hours after the
    # alerting split. A deprecated event at about one row an hour (Promo
    # Applied) had none there some days, and the sunset finding was missing.
    from tripl.worker.tasks.lifecycle import compute_lifecycle_findings

    await session.run_sync(
        compute_lifecycle_findings, now=datetime.now(UTC), project_id=ctx.project_id
    )
    await session.commit()
    await note_newest_incident(session, ctx)


# -- signals ----------------------------------------------------------------------


async def run_signals_stage(session: AsyncSession, ctx: DemoContext) -> None:
    await collect_catalog_metrics(session, ctx)
    from tripl.worker.tasks.lifecycle import compute_lifecycle_findings

    await session.run_sync(
        compute_lifecycle_findings, now=datetime.now(UTC), project_id=ctx.project_id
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
    """The catalog metrics (of ``kinds``, default all) through the worker's collectors.

    Daily metrics, so the window is the history's whole days. The fact and sql
    metrics read the warehouse, which holds the whole history before the first
    build replays any of it; an ``event_composition`` metric derives from the
    stored event series, so the history fill collects it again.
    """
    day_end = ctx.now.replace(hour=0, minute=0, second=0, microsecond=0)
    window = (day_end - noise.history_days() * _DAY, day_end)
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
    from tripl.worker.tasks.metrics.metric_collect import (
        _run_fact_metrics_batch,
        execute_collect_metric_definition,
    )

    definitions = list(
        session.scalars(select(MetricDefinition).where(MetricDefinition.id.in_(metric_ids)))
    )
    if kinds is not None:
        definitions = [metric for metric in definitions if metric.kind in kinds]
    facts = [metric for metric in definitions if metric.kind == MetricKind.fact]
    for metric in definitions:
        if metric not in facts:
            execute_collect_metric_definition(session, str(metric.id), window=window)
    totals = _run_fact_metrics_batch(session, definitions=facts, window_override=window)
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
    """Mark each replay-detected weekly promo spike on the promo event as expected.

    One verdict per send — the first spike bucket inside each promo window —
    which is what the planned-window suggestions look for (#271). A send that
    already holds its verdict (the first build's, before the history fill
    re-ran this) keeps it and gets no second one, unless the spike it answered
    is gone: the first build scores two days, and over the whole history the
    hour-of-week baseline can expect that send (it has three weeks of sends
    behind it), so the fill's re-scoring leaves no anomaly there. A verdict on
    no signal would also cost the suggestion its direction, so it goes.
    """
    event_id = ctx.event_ids.get(PROMO_EVENT)
    if event_id is None or ctx.scan_config_id is None:
        return 0
    start = noise.history_start(ctx.now)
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


async def replay_summaries(
    session: AsyncSession,
    scan_config_id: uuid.UUID,
    *,
    statuses: Collection[ScanJobStatus] | None = None,
) -> list[Mapping[str, object]]:
    """The progress summaries of the config's replay jobs (for the UI's percentage).

    ``statuses`` keeps only the jobs in one of them: the completed ones are
    what a resumed fill skips, and those plus the running one are its progress
    (a failed job's chunks are replayed again).
    """
    query = select(ScanJob.result_summary).where(
        ScanJob.scan_config_id == scan_config_id,
        ScanJob.result_summary.is_not(None),
    )
    if statuses is not None:
        query = query.where(ScanJob.status.in_([status.value for status in statuses]))
    rows = (await session.execute(query)).scalars()
    return [
        summary
        for summary in rows
        if isinstance(summary, dict) and summary.get("replay_chunks_total") is not None
    ]


async def demo_scan_config_id(session: AsyncSession, project_id: uuid.UUID) -> uuid.UUID | None:
    return (
        await session.execute(
            select(ScanConfig.id)
            .where(ScanConfig.project_id == project_id)
            .order_by(ScanConfig.created_at)
            .limit(1)
        )
    ).scalar_one_or_none()
