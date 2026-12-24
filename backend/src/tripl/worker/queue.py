"""Explicit enqueue and cancellation APIs for the PostgreSQL worker queue.

Three transaction modes — chosen deliberately at every call site:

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
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import event, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl.models.worker_queue import (
    JOB_STATUS_CANCELLED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    WorkerJob,
)
from tripl.worker.registry import (
    DEFAULT_MAX_RETRIES,
    TASKS,
    EnqueuedJob,
    LaneName,
    TaskHandle,
)

logger = logging.getLogger(__name__)

_ACTIVE_DEDUP_WHERE = text("dedup_key IS NOT NULL AND status IN ('queued', 'running')")

_async_session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None
_sync_session_factory: Callable[[], Session] | None = None
_enqueue_observer: Callable[[str, tuple[Any, ...], dict[str, Any]], None] | None = None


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


def set_enqueue_observer(
    observer: Callable[[str, tuple[Any, ...], dict[str, Any]], None] | None,
) -> None:
    """Optional test hook notified whenever a job row is prepared or enqueued."""
    global _enqueue_observer
    _enqueue_observer = observer


def _capture_trace_context() -> dict[str, str] | None:
    try:
        from opentelemetry import propagate
    except ImportError:
        return None
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier or None


def _resolve_task_meta(
    task: TaskHandle | str,
    *,
    lane: LaneName | None = None,
    max_retries: int | None = None,
) -> tuple[str, LaneName, int]:
    if isinstance(task, TaskHandle):
        return (
            task.name,
            lane or task.lane,
            max_retries if max_retries is not None else task.max_retries,
        )
    handle = TASKS.get(task)
    if handle is not None:
        return (
            handle.name,
            lane or handle.lane,
            max_retries if max_retries is not None else handle.max_retries,
        )
    return (
        task,
        lane if lane is not None else "fast",
        max_retries if max_retries is not None else DEFAULT_MAX_RETRIES,
    )


def _compute_run_and_expiry(
    *,
    countdown: float | None,
    run_at: datetime | None,
    expires_seconds: int | None,
) -> tuple[datetime, datetime, datetime | None]:
    now = datetime.now(UTC)
    if run_at is not None:
        scheduled = run_at.astimezone(UTC)
    elif countdown is not None:
        scheduled = now + timedelta(seconds=max(0.0, countdown))
    else:
        scheduled = now
    expires_at = (
        scheduled + timedelta(seconds=expires_seconds) if expires_seconds is not None else None
    )
    return now, scheduled, expires_at


def _build_values(
    task_name: str,
    lane: LaneName,
    max_retries: int,
    args: tuple[Any, ...],
    kwargs: dict[str, Any] | None,
    *,
    countdown: float | None,
    run_at: datetime | None,
    organization_id: uuid.UUID | None,
    schedule_id: str | None,
    dedup_key: str | None,
    expires_seconds: int | None,
) -> dict[str, Any]:
    now, scheduled, expires_at = _compute_run_and_expiry(
        countdown=countdown,
        run_at=run_at,
        expires_seconds=expires_seconds,
    )
    return {
        "id": uuid.uuid4(),
        "task_name": task_name,
        "lane": lane,
        "organization_id": organization_id,
        "args_json": list(args),
        "kwargs_json": dict(kwargs) if kwargs else {},
        "trace_context": _capture_trace_context(),
        "status": JOB_STATUS_QUEUED,
        "run_at": scheduled,
        "expires_at": expires_at,
        "schedule_id": schedule_id,
        "dedup_key": dedup_key,
        "worker_id": None,
        "lease_generation": 0,
        "lease_until": None,
        "heartbeat_at": None,
        "retry_count": 0,
        "max_retries": max_retries,
        "lost_lease_count": 0,
        "last_error": None,
        "created_at": now,
        "started_at": None,
        "finished_at": None,
    }


def _track_uncommitted_job(sync_session: Session, job_id: uuid.UUID, task_name: str) -> None:
    pending: list[tuple[uuid.UUID, str]] = sync_session.info.setdefault(
        "_uncommitted_worker_jobs", []
    )
    pending.append((job_id, task_name))
    if not sync_session.info.get("_worker_job_tx_hooked"):
        sync_session.info["_worker_job_tx_hooked"] = True

        def _clear(sess: Session) -> None:
            sess.info.pop("_uncommitted_worker_jobs", None)

        event.listen(sync_session, "after_commit", _clear)
        event.listen(sync_session, "after_rollback", _clear)


def _insert_stmt(dialect_name: str, values: dict[str, Any], *, dedup_key: str | None) -> Any:
    if dialect_name == "postgresql":
        pg_stmt = pg_insert(WorkerJob).values(**values)
        if dedup_key is not None:
            return pg_stmt.on_conflict_do_nothing(
                index_elements=["dedup_key"],
                index_where=_ACTIVE_DEDUP_WHERE,
            ).returning(WorkerJob.id)
        return pg_stmt.returning(WorkerJob.id)
    sq_stmt = sqlite_insert(WorkerJob).values(**values)
    if dedup_key is not None:
        return sq_stmt.on_conflict_do_nothing(
            index_elements=["dedup_key"],
            index_where=_ACTIVE_DEDUP_WHERE,
        ).returning(WorkerJob.id)
    return sq_stmt.returning(WorkerJob.id)


def _wrap_spy_result(result: object) -> EnqueuedJob:
    if isinstance(result, EnqueuedJob):
        return result
    raw_id = str(result.id) if hasattr(result, "id") and result.id is not None else None
    return EnqueuedJob(job_id=uuid.uuid4(), raw_id=raw_id)


def _try_patched_spy(
    task: object,
    args: tuple[Any, ...],
    kwargs: dict[str, Any] | None,
    *,
    countdown: float | None = None,
    run_at: datetime | None = None,
    expires_seconds: int | None = None,
) -> EnqueuedJob | None:
    """Honor test monkeypatches on ``task.delay`` / ``task.apply_async`` (or test doubles)."""
    handle: TaskHandle | None = None
    if isinstance(task, TaskHandle):
        handle = task
    elif isinstance(task, str):
        handle = TASKS.get(task)
    elif hasattr(task, "delay"):
        result = task.delay(*args, **(kwargs or {}))
        return _wrap_spy_result(result)

    if handle is None:
        return None

    if "delay" in handle.__dict__:
        result = handle.__dict__["delay"](*args, **(kwargs or {}))
        return _wrap_spy_result(result)

    if "apply_async" in handle.__dict__:
        call_kw: dict[str, Any] = {"args": list(args), "kwargs": dict(kwargs or {})}
        if countdown is not None:
            call_kw["countdown"] = countdown
        if run_at is not None:
            call_kw["eta"] = run_at
        if expires_seconds is not None:
            call_kw["expires"] = expires_seconds
        result = handle.__dict__["apply_async"](**call_kw)
        return _wrap_spy_result(result)

    return None


def enqueue_in_tx_sync(
    session: Session,
    task: TaskHandle | str,
    *args: Any,
    kwargs: dict[str, Any] | None = None,
    countdown: float | None = None,
    run_at: datetime | None = None,
    organization_id: uuid.UUID | None = None,
    lane: LaneName | None = None,
    max_retries: int | None = None,
    schedule_id: str | None = None,
    dedup_key: str | None = None,
    expires_seconds: int | None = None,
) -> EnqueuedJob:
    """Insert a job into an open sync SQLAlchemy transaction without committing."""
    spy_result = _try_patched_spy(
        task,
        args,
        kwargs,
        countdown=countdown,
        run_at=run_at,
        expires_seconds=expires_seconds,
    )
    if spy_result is not None:
        return spy_result

    task_name, resolved_lane, resolved_max_retries = _resolve_task_meta(
        task, lane=lane, max_retries=max_retries
    )
    if _enqueue_observer is not None:
        _enqueue_observer(task_name, args, kwargs or {})
    values = _build_values(
        task_name,
        resolved_lane,
        resolved_max_retries,
        args,
        kwargs,
        countdown=countdown,
        run_at=run_at,
        organization_id=organization_id,
        schedule_id=schedule_id,
        dedup_key=dedup_key,
        expires_seconds=expires_seconds,
    )
    dialect_name = session.get_bind().dialect.name
    inserted_id = session.execute(
        _insert_stmt(dialect_name, values, dedup_key=dedup_key)
    ).scalar_one_or_none()
    if inserted_id is None and dedup_key is not None:
        existing_id = session.scalar(
            select(WorkerJob.id).where(
                WorkerJob.dedup_key == dedup_key,
                WorkerJob.status.in_((JOB_STATUS_QUEUED, JOB_STATUS_RUNNING)),
            )
        )
        return EnqueuedJob(
            job_id=existing_id if existing_id is not None else values["id"],
            deduplicated=True,
        )
    job_id = inserted_id if inserted_id is not None else values["id"]
    _track_uncommitted_job(session, job_id, task_name)
    return EnqueuedJob(job_id=job_id, deduplicated=False)


async def enqueue_in_tx(
    session: AsyncSession,
    task: TaskHandle | str,
    *args: Any,
    kwargs: dict[str, Any] | None = None,
    countdown: float | None = None,
    run_at: datetime | None = None,
    organization_id: uuid.UUID | None = None,
    lane: LaneName | None = None,
    max_retries: int | None = None,
    schedule_id: str | None = None,
    dedup_key: str | None = None,
    expires_seconds: int | None = None,
) -> EnqueuedJob:
    """Insert a job into an open async SQLAlchemy transaction without committing."""
    spy_result = _try_patched_spy(
        task,
        args,
        kwargs,
        countdown=countdown,
        run_at=run_at,
        expires_seconds=expires_seconds,
    )
    if spy_result is not None:
        return spy_result

    task_name, resolved_lane, resolved_max_retries = _resolve_task_meta(
        task, lane=lane, max_retries=max_retries
    )
    if _enqueue_observer is not None:
        _enqueue_observer(task_name, args, kwargs or {})
    values = _build_values(
        task_name,
        resolved_lane,
        resolved_max_retries,
        args,
        kwargs,
        countdown=countdown,
        run_at=run_at,
        organization_id=organization_id,
        schedule_id=schedule_id,
        dedup_key=dedup_key,
        expires_seconds=expires_seconds,
    )
    bind = session.get_bind()
    dialect_name = bind.dialect.name
    inserted_id = (
        await session.execute(_insert_stmt(dialect_name, values, dedup_key=dedup_key))
    ).scalar_one_or_none()
    if inserted_id is None and dedup_key is not None:
        existing_id = await session.scalar(
            select(WorkerJob.id).where(
                WorkerJob.dedup_key == dedup_key,
                WorkerJob.status.in_((JOB_STATUS_QUEUED, JOB_STATUS_RUNNING)),
            )
        )
        return EnqueuedJob(
            job_id=existing_id if existing_id is not None else values["id"],
            deduplicated=True,
        )
    job_id = inserted_id if inserted_id is not None else values["id"]
    _track_uncommitted_job(session.sync_session, job_id, task_name)
    return EnqueuedJob(job_id=job_id, deduplicated=False)


async def enqueue_now(
    task: TaskHandle | str,
    *args: Any,
    kwargs: dict[str, Any] | None = None,
    countdown: float | None = None,
    run_at: datetime | None = None,
    organization_id: uuid.UUID | None = None,
    lane: LaneName | None = None,
    max_retries: int | None = None,
    schedule_id: str | None = None,
    dedup_key: str | None = None,
    expires_seconds: int | None = None,
) -> EnqueuedJob:
    """Enqueue a job in its own short async transaction and commit immediately."""
    spy_result = _try_patched_spy(
        task,
        args,
        kwargs,
        countdown=countdown,
        run_at=run_at,
        expires_seconds=expires_seconds,
    )
    if spy_result is not None:
        return spy_result

    factory = _async_session_factory
    if factory is None:
        from tripl.database import async_session

        factory = async_session
    async with factory() as session:
        enqueued = await enqueue_in_tx(
            session,
            task,
            *args,
            kwargs=kwargs,
            countdown=countdown,
            run_at=run_at,
            organization_id=organization_id,
            lane=lane,
            max_retries=max_retries,
            schedule_id=schedule_id,
            dedup_key=dedup_key,
            expires_seconds=expires_seconds,
        )
        await session.commit()
        return enqueued


def enqueue_sync(
    task: TaskHandle | str,
    *args: Any,
    kwargs: dict[str, Any] | None = None,
    countdown: float | None = None,
    run_at: datetime | None = None,
    organization_id: uuid.UUID | None = None,
    lane: LaneName | None = None,
    max_retries: int | None = None,
    schedule_id: str | None = None,
    dedup_key: str | None = None,
    expires_seconds: int | None = None,
) -> EnqueuedJob:
    """Enqueue a job in its own short sync transaction and commit immediately."""
    spy_result = _try_patched_spy(
        task,
        args,
        kwargs,
        countdown=countdown,
        run_at=run_at,
        expires_seconds=expires_seconds,
    )
    if spy_result is not None:
        return spy_result

    factory = _sync_session_factory
    if factory is None:
        from tripl.worker.db import _get_sync_session

        factory = _get_sync_session
    session = factory()
    try:
        enqueued = enqueue_in_tx_sync(
            session,
            task,
            *args,
            kwargs=kwargs,
            countdown=countdown,
            run_at=run_at,
            organization_id=organization_id,
            lane=lane,
            max_retries=max_retries,
            schedule_id=schedule_id,
            dedup_key=dedup_key,
            expires_seconds=expires_seconds,
        )
        session.commit()
        return enqueued
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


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
