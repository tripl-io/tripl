"""Explicit enqueue and cancellation APIs for the PostgreSQL worker queue.

Three transaction modes, chosen deliberately at every call site:

* ``enqueue_in_tx(session, ...)`` / ``enqueue_in_tx_sync(session, ...)``:
  insert ``WorkerJob`` into the caller's open transaction WITHOUT committing.
  The job becomes visible atomically with the domain row and disappears on
  rollback. Never call this after the caller's final ``commit()``.
* ``enqueue_now(...)``:
  open a short standalone async session, insert ``WorkerJob``, and commit.
  For post-commit triggers and sessionless callers.
* ``enqueue_sync(...)``:
  open a short standalone sync session, insert ``WorkerJob``, and commit.
  Backs ``TaskHandle.delay(...)`` and ``TaskHandle.apply_async(...)``.

A task is named by its ``TaskSpec`` (``tripl.jobs.catalog``), never by a string
or a task function: the caller needs no worker module, and the job cannot land
in a lane the task does not declare.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, TypedDict, Unpack

from sqlalchemy import Select, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl.database import async_session
from tripl.jobs.db import _get_sync_session
from tripl.jobs.spec import TaskSpec
from tripl.models.worker_queue import (
    JOB_STATUS_CANCELLED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    WorkerJob,
)

_ACTIVE_DEDUP_WHERE = text("dedup_key IS NOT NULL AND status IN ('queued', 'running')")

_async_session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None
_sync_session_factory: Callable[[], Session] | None = None


@dataclass(frozen=True)
class EnqueuedJob:
    """Handle returned when a job is enqueued into ``worker_jobs``."""

    job_id: uuid.UUID
    deduplicated: bool = False

    @property
    def id(self) -> str:
        return str(self.job_id)


class EnqueueOptions(TypedDict, total=False):
    """The keyword arguments every ``enqueue_*`` function takes."""

    kwargs: dict[str, Any] | None
    countdown: float | None
    organization_id: uuid.UUID | None
    schedule_id: str | None
    dedup_key: str | None
    expires_seconds: int | None


def set_async_enqueue_session_factory(
    factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None,
) -> None:
    """Override the async session factory used by ``enqueue_now`` (tests)."""
    global _async_session_factory
    _async_session_factory = factory


def set_sync_enqueue_session_factory(factory: Callable[[], Session] | None) -> None:
    """Override the sync session factory used by ``enqueue_sync`` (tests)."""
    global _sync_session_factory
    _sync_session_factory = factory


def _capture_trace_context() -> dict[str, str] | None:
    try:
        from opentelemetry import propagate
    except ImportError:
        return None
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier or None


def _prepare(
    dialect_name: str, task: TaskSpec, args: tuple[Any, ...], options: EnqueueOptions
) -> tuple[uuid.UUID, Any]:
    """The new job's id and its insert, which returns no row when the job is a duplicate."""
    now = datetime.now(UTC)
    run_at = now + timedelta(seconds=max(0.0, options.get("countdown") or 0.0))
    expires_seconds = options.get("expires_seconds")
    dedup_key = options.get("dedup_key")
    job_id = uuid.uuid4()
    insert = pg_insert if dialect_name == "postgresql" else sqlite_insert
    statement = insert(WorkerJob).values(
        id=job_id,
        task_name=task.name,
        lane=task.lane,
        organization_id=options.get("organization_id"),
        args_json=list(args),
        kwargs_json=dict(options.get("kwargs") or {}),
        trace_context=_capture_trace_context(),
        run_at=run_at,
        expires_at=(
            None if expires_seconds is None else run_at + timedelta(seconds=expires_seconds)
        ),
        schedule_id=options.get("schedule_id"),
        dedup_key=dedup_key,
        created_at=now,
    )
    if dedup_key is not None:
        statement = statement.on_conflict_do_nothing(
            index_elements=["dedup_key"],
            index_where=_ACTIVE_DEDUP_WHERE,
        )
    return job_id, statement.returning(WorkerJob.id)


def _active_duplicate(options: EnqueueOptions) -> Select[uuid.UUID]:
    return select(WorkerJob.id).where(
        WorkerJob.dedup_key == options.get("dedup_key"),
        WorkerJob.status.in_((JOB_STATUS_QUEUED, JOB_STATUS_RUNNING)),
    )


def enqueue_in_tx_sync(
    session: Session, task: TaskSpec, *args: Any, **options: Unpack[EnqueueOptions]
) -> EnqueuedJob:
    """Insert a job into an open sync SQLAlchemy transaction without committing."""
    job_id, insert = _prepare(session.get_bind().dialect.name, task, args, options)
    if session.scalar(insert) is not None:
        return EnqueuedJob(job_id)
    existing_id = session.scalar(_active_duplicate(options))
    return EnqueuedJob(existing_id or job_id, deduplicated=True)


async def enqueue_in_tx(
    session: AsyncSession, task: TaskSpec, *args: Any, **options: Unpack[EnqueueOptions]
) -> EnqueuedJob:
    """Insert a job into an open async SQLAlchemy transaction without committing."""
    job_id, insert = _prepare(session.get_bind().dialect.name, task, args, options)
    if await session.scalar(insert) is not None:
        return EnqueuedJob(job_id)
    existing_id = await session.scalar(_active_duplicate(options))
    return EnqueuedJob(existing_id or job_id, deduplicated=True)


async def enqueue_now(task: TaskSpec, *args: Any, **options: Unpack[EnqueueOptions]) -> EnqueuedJob:
    """Enqueue a job in its own short async transaction and commit immediately."""
    async with (_async_session_factory or async_session)() as session:
        enqueued = await enqueue_in_tx(session, task, *args, **options)
        await session.commit()
        return enqueued


def enqueue_sync(task: TaskSpec, *args: Any, **options: Unpack[EnqueueOptions]) -> EnqueuedJob:
    """Enqueue a job in its own short sync transaction and commit immediately."""
    with (_sync_session_factory or _get_sync_session)() as session:
        enqueued = enqueue_in_tx_sync(session, task, *args, **options)
        session.commit()
        return enqueued


async def cancel_queued_job(session: AsyncSession, job_id_str: str | None) -> bool:
    """Mark a queued ``worker_jobs`` row cancelled inside ``session``.

    Running jobs are NOT force-cancelled here: cooperative cancellation runs
    through the domain row (e.g. ``ScanJob.status = 'cancelled'``) so replay
    keeps its committed chunks while catalog scans roll back their generation.
    """
    if not job_id_str:
        return False
    try:
        job_id = uuid.UUID(job_id_str)
    except ValueError:
        return False
    result = await session.execute(
        update(WorkerJob)
        .where(WorkerJob.id == job_id, WorkerJob.status == JOB_STATUS_QUEUED)
        .values(status=JOB_STATUS_CANCELLED, finished_at=datetime.now(UTC))
    )
    return bool(result.rowcount)  # type: ignore[attr-defined]
