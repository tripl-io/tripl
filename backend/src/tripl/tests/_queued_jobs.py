"""The argument lists of the ``worker_jobs`` rows a test's code queued."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.jobs import queue
from tripl.jobs.spec import TaskSpec
from tripl.models.worker_queue import WorkerJob
from tripl.tests.conftest import TestSessionLocal


async def api_queued(task: TaskSpec) -> list[tuple[Any, ...]]:
    """Every ``task`` a request queued: committed rows of the test database only."""
    async with TestSessionLocal() as session:
        rows = await session.scalars(
            select(WorkerJob.args_json)
            .where(WorkerJob.task_name == task.name)
            .order_by(WorkerJob.created_at)
        )
        return [tuple(args) for args in rows]


def worker_queue_session() -> Session:
    """The isolated queue conftest gives ``enqueue_sync``."""
    assert queue._sync_session_factory is not None
    return queue._sync_session_factory()


def take_worker_queued(
    task: TaskSpec, factory: Callable[[], Session] = worker_queue_session
) -> list[tuple[Any, ...]]:
    """Every ``task`` queued since the last call, removed from the queue.

    The default queue holds what went through ``TaskHandle``. A job queued in a
    transaction of the code under test is in the database of its ``factory``.
    """
    with factory() as session:
        jobs = session.scalars(
            select(WorkerJob).where(WorkerJob.task_name == task.name).order_by(WorkerJob.created_at)
        ).all()
        for job in jobs:
            session.delete(job)
        session.commit()
        return [tuple(job.args_json) for job in jobs]
