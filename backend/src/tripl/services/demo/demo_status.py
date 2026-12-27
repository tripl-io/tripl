"""Request-path status, progress and history-window definitions for demo projects.

Holds the stage constants, recipe version, history-window calculations, replay
progress readers and fill stall policy that the API request path
(``project_service``, ``scan_service``), search embeddings and the scheduler
need without importing the worker-side demo builder (:mod:`tripl.worker.demo`).
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.config import settings
from tripl.core.bucketing import to_utc
from tripl.models.domain_enums import DemoHistoryStatus, ProjectGenerationStatus
from tripl.models.project import Project
from tripl.models.scan_config import ScanConfig
from tripl.models.scan_job import ScanJob, ScanJobStatus

# Current demo recipe version. Demos stamped with an older version show the
# reset banner. ``search_embeddings._parse_fixture`` requires an exact match, so
# regenerate the fixture via ``scripts/generate_demo_search_embeddings.py`` when
# changing this; otherwise demos fall back to lexical search.
DEMO_RECIPE_VERSION = "5"

STAGE_PLAN = "plan"
STAGE_SCAN = "scan"
STAGE_HISTORY = "history"
STAGE_SIGNALS = "signals"

#: How much warehouse history a new demo replays by default: three full weekly
#: cycles (the hour-of-week baseline needs 21 days) plus two days to score,
#: then back to midnight (:func:`history_start`).
#: ``settings.demo_history_days`` (``DEMO_HISTORY_DAYS``) is what is read.
DEMO_HISTORY_DAYS = 23

#: A history longer than this many days (any history the first build does not
#: replay whole) starts at midnight UTC.
WHOLE_DAYS_AFTER = 2

#: The history the first build replays before the demo opens; the rest is
#: filled afterwards (:func:`tripl.worker.demo.pipeline.fill_history`). Two days
#: hold the incident the build alerts on (:func:`tripl.worker.demo.pipeline._alert_split`
#: looks back that far) and enough hours for every scope's baseline to clear
#: ``min_history_buckets``.
FIRST_BUILD_HISTORY = timedelta(days=2)

DEMO_HISTORY_FILL_FAILED_EVENT = "demo.history_fill.failed"

#: How long a ``filling`` demo refuses a manual run or replay without a sign of
#: life from the fill. A fill whose worker died must not lock the scan's Run
#: button forever; a live one commits a replay job at least every few minutes.
HISTORY_FILL_STALL = timedelta(hours=1)

#: How many times the stall sweep re-queues a fill before it marks it ``failed``.
HISTORY_FILL_MAX_REQUEUES = 3


def history_days() -> int:
    """Days of history a demo provisioned now replays (``DEMO_HISTORY_DAYS``)."""
    return settings.demo_history_days


def history_start(now: datetime) -> datetime:
    """Return the first UTC hour covered by the provisioning replay.

    For histories past :data:`WHOLE_DAYS_AFTER` days, snaps back to midnight UTC
    so the first 7 unscored ``min_history_buckets`` hours fall overnight rather
    than skipping a weekly promo. Clamped to ``demo_warehouse_retention_days``.
    """
    hour = now.replace(minute=0, second=0, microsecond=0)
    days = history_days()
    start = hour - timedelta(days=days)
    if days <= WHOLE_DAYS_AFTER:
        return start
    horizon = hour - timedelta(days=settings.demo_warehouse_retention_days)
    return max(start.replace(hour=0), horizon)


def first_build_start(now: datetime) -> datetime:
    """The first hour the first build replays: :data:`FIRST_BUILD_HISTORY` back."""
    end = now.replace(minute=0, second=0, microsecond=0)
    return max(history_start(now), end - FIRST_BUILD_HISTORY)


def first_build_span() -> timedelta:
    """How much history the first build replays (its progress bar's 100 %)."""
    return min(FIRST_BUILD_HISTORY, timedelta(days=history_days()))


def history_progress(
    summaries: Sequence[Mapping[str, object]],
    *,
    span: timedelta | None = None,
    until: datetime | None = None,
) -> int:
    """Compute 0-99 replay progress from replay job summaries.

    Uses ``span`` (default :func:`history_days`) as 100% and excludes jobs ending
    after ``until``. Jobs with the same ``(time_from, time_to)`` count once, at the
    furthest progress; partly overlapping windows would be counted twice.
    Capped at 99 until provisioning marks completion.
    """
    total = (span or timedelta(days=history_days())).total_seconds()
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


def fill_history_progress(summaries: Sequence[Mapping[str, object]], now: datetime) -> int:
    """0-100 through ``fill_history``, for a demo built at ``now``."""
    end = first_build_start(now)
    return history_progress(summaries, span=end - history_start(now), until=end)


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


def is_filling(project: Project | None) -> bool:
    return (
        project is not None
        and project.is_demo
        and project.generation_status == ProjectGenerationStatus.ready.value
        and project.demo_history_status == DemoHistoryStatus.filling.value
    )


async def fill_progress(session: AsyncSession, project: Project) -> int | None:
    """0-100 through a ``filling`` demo's history fill; None otherwise."""
    if not is_filling(project) or project.demo_seeded_at is None:
        return None
    config_id = await demo_scan_config_id(session, project.id)
    if config_id is None:
        return 0
    summaries = await replay_summaries(
        session, config_id, statuses=(ScanJobStatus.completed, ScanJobStatus.running)
    )
    return fill_history_progress(summaries, to_utc(project.demo_seeded_at))


async def fill_in_progress(session: AsyncSession, project_id: uuid.UUID) -> bool:
    """Whether a live history fill owns the project's scan (a manual run must wait).

    ``filling`` alone is not enough: a fill whose worker died leaves the status
    behind, so a fill counts as live only while its newest replay job, or the
    build itself, is younger than :data:`HISTORY_FILL_STALL`.
    """
    project = await session.get(Project, project_id)
    if not is_filling(project):
        return False
    assert project is not None
    newest = await session.scalar(
        select(ScanJob.updated_at)
        .join(ScanConfig, ScanConfig.id == ScanJob.scan_config_id)
        .where(ScanConfig.project_id == project_id)
        .order_by(ScanJob.updated_at.desc())
        .limit(1)
    )
    markers = [m for m in (newest, project.demo_seeded_at) if m is not None]
    if not markers:
        return False
    return datetime.now(UTC) - max(to_utc(m) for m in markers) < HISTORY_FILL_STALL


def stalled_fill_action(
    last_activity: datetime, attempts: int, now: datetime
) -> Literal["wait", "requeue", "fail"]:
    """Decide whether a ``filling`` demo should wait, requeue, or fail.

    Backoff grows by one :data:`HISTORY_FILL_STALL` per prior attempt so queued
    fills are not double-enqueued, and marks ``fail`` once ``attempts`` reaches
    :data:`HISTORY_FILL_MAX_REQUEUES`.
    """
    if now - to_utc(last_activity) < HISTORY_FILL_STALL * (attempts + 1):
        return "wait"
    return "requeue" if attempts < HISTORY_FILL_MAX_REQUEUES else "fail"
