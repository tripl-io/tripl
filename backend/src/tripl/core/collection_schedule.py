"""Pure collection schedule arithmetic, backoff constants, and recent-job progress read.

Shared by the request path (scan/metric detail schedules, manual collect lock,
active-job staleness) and the worker dispatchers so both apply the exact same rules.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.bucketing import to_utc
from tripl.core.collection_progress import collection_progress_to
from tripl.core.intervals import get_interval
from tripl.core.metrics.windows import floor_to_interval, parse_task_datetime
from tripl.models.metric_definition import (
    COLLECTION_STATUS_ERROR,
    COLLECTION_STATUS_RUNNING,
    MetricDefinition,
)
from tripl.models.scan_job import ScanJob, ScanJobStatus

# Must exceed the default task hard time_limit (60 min) so live jobs are not
# reaped prematurely while crashed runs are cleared after this window.
STALE_ACTIVE_SCAN_JOB_TIMEOUT = timedelta(minutes=75)

# ``ScanJob.result_summary["mode"]`` stamped at job creation by the dispatcher.
METRICS_COLLECTION_MODE = "metrics_collection"

# Counts ROWS, not dispatcher jobs: manual scans, replays and event-group applies
# share ``scan_jobs``, so a tight limit hides the jobs being looked for.
RECENT_JOB_SCAN_LIMIT = 40

# Consecutive-failure backoff, mirrored by ``tripl doctor``. A failing config is
# never retried more often than a healthy one would run: the delay is floored at one
# interval and capped by both ``MAX_INTERVALS`` and ``CEILING``.
FAILURE_BACKOFF_AFTER = 3
FAILURE_BACKOFF_MAX_INTERVALS = 8
FAILURE_BACKOFF_CEILING = timedelta(hours=24)

# Retry floor for catalog metrics without an interval of their own
# (event_composition). Deferring loses no bucket: each run re-derives its series.
NO_INTERVAL_ERROR_BACKOFF = timedelta(hours=1)

# Shared by the API's manual collect, definition edits and
# ``check_metric_definitions_due``. Must differ from
# ``worker/tasks/metrics/schedule.py::_DISPATCH_ADVISORY_LOCK_KEY`` and the other
# 4_021_968_0xx keys, so catalog and event collection never block each other.
METRIC_DEFINITION_DISPATCH_ADVISORY_LOCK_KEY = 4_021_968_018


def is_dispatcher_collection_job(result_summary: object) -> bool:
    """Whether a ScanJob is one the dispatcher created for metrics collection.

    Positive identification, never exclusion: ``scan_jobs`` is shared with other job
    kinds, and the dispatcher stamps ``mode`` at creation so a run that died before
    writing its summary still carries it.
    """
    return isinstance(result_summary, dict) and result_summary.get("mode") == (
        METRICS_COLLECTION_MODE
    )


def failure_backoff_delay(streak: int, interval_delta: timedelta) -> timedelta | None:
    """How long to wait after ``streak`` consecutive failures, or None for no wait."""
    if streak < FAILURE_BACKOFF_AFTER:
        return None
    ceiling = max(
        interval_delta,
        min(interval_delta * FAILURE_BACKOFF_MAX_INTERVALS, FAILURE_BACKOFF_CEILING),
    )
    # Cap BEFORE multiplying: ``interval * 2**37`` raises OverflowError and aborts the
    # due check for every config.
    multiplier: int = min(2 ** (streak - FAILURE_BACKOFF_AFTER), FAILURE_BACKOFF_MAX_INTERVALS)
    return min(interval_delta * multiplier, ceiling)


def scan_config_collection_schedule(
    *,
    last_bucket: datetime | None,
    watermark: datetime | None,
    delta: timedelta,
    now: datetime,
) -> tuple[datetime, bool]:
    """``(next_collection_at, due)`` for a scan config — the bucket half of the due check.

    Only that half: the dispatcher can still hold a due config back (a live job, the
    failure backoff, a demo's pause or cooldown).
    """
    current_boundary = floor_to_interval(now, delta)
    progress_to = collection_progress_to(last_bucket=last_bucket, watermark=watermark, delta=delta)
    if progress_to is None or progress_to < current_boundary:
        return now, True
    return current_boundary + delta, False


def scan_config_collection_progress(
    jobs: Iterable[tuple[object, datetime | None]],
) -> tuple[datetime | None, datetime | None]:
    """``(last_collected_at, watermark)`` from completed jobs, newest first."""
    last_collected_at: datetime | None = None
    watermark: datetime | None = None
    for summary, completed_at in jobs:
        if not isinstance(summary, dict) or not is_dispatcher_collection_job(summary):
            continue
        if last_collected_at is None and completed_at is not None:
            last_collected_at = to_utc(completed_at)
        raw_to = summary.get("time_to")
        if watermark is None and isinstance(raw_to, str):
            with contextlib.suppress(ValueError):
                watermark = parse_task_datetime(raw_to)
        if last_collected_at is not None and watermark is not None:
            break
    return last_collected_at, watermark


async def load_collection_progress(
    session: AsyncSession, scan_config_id: uuid.UUID
) -> tuple[datetime | None, datetime | None]:
    """Read recent completed ScanJobs and return ``(last_collected_at, watermark)``."""
    rows = await session.execute(
        select(ScanJob.result_summary, ScanJob.completed_at)
        .where(
            ScanJob.scan_config_id == scan_config_id,
            ScanJob.status == ScanJobStatus.completed.value,
        )
        .order_by(ScanJob.created_at.desc())
        .limit(RECENT_JOB_SCAN_LIMIT)
    )
    return scan_config_collection_progress(rows.tuples().all())


def metric_collection_in_progress(definition: MetricDefinition, *, now: datetime) -> bool:
    """Whether a non-stale collection is already running for this catalog metric.

    A ``running`` marker older than the staleness window counts as dead, so a crashed
    run can be dispatched again instead of wedging the metric.
    """
    if definition.last_collection_status != COLLECTION_STATUS_RUNNING:
        return False
    activity_at = to_utc(definition.updated_at)
    return now - activity_at < STALE_ACTIVE_SCAN_JOB_TIMEOUT


def metric_definition_error_backoff(
    definition: MetricDefinition, *, now: datetime
) -> tuple[timedelta, timedelta] | None:
    """``(waited, delay)`` while a metric sits out its post-error cooldown, else None.

    Catalog metrics have no job table to count a failure streak in, so only the first
    step of :func:`failure_backoff_delay` applies.
    """
    if definition.last_collection_status != COLLECTION_STATUS_ERROR:
        return None
    delta = (
        get_interval(str(definition.interval)).delta
        if definition.interval is not None
        else NO_INTERVAL_ERROR_BACKOFF
    )
    delay = failure_backoff_delay(FAILURE_BACKOFF_AFTER, delta)
    if delay is None:  # pragma: no cover - curve is None only below threshold
        return None
    # ``updated_at`` is only for rows that failed before ``last_collection_failed_at``
    # existed; treating NULL as never failed would release them all at once.
    failed_at = definition.last_collection_failed_at or definition.updated_at
    waited = now - to_utc(failed_at)
    if waited >= delay:
        return None
    return waited, delay


def metric_definition_cooldown_until(
    definition: MetricDefinition, *, now: datetime
) -> datetime | None:
    """When a metric sitting out a post-error cooldown becomes dispatchable, else None."""
    backoff = metric_definition_error_backoff(definition, now=now)
    if backoff is None:
        return None
    waited, delay = backoff
    return now + (delay - waited)
