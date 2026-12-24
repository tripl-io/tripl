"""Guards on how the API and worker enqueue jobs into PostgreSQL."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.worker_queue import WorkerJob
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.app import load_worker_registry
from tripl.worker.queue import enqueue_in_tx, enqueue_now
from tripl.worker.registry import TASKS, worker_task


@worker_task(name="tripl.tests.dummy_enqueue_probe", lane="fast")
def _dummy_probe(value: str) -> str:
    return value


@pytest.mark.asyncio
async def test_enqueue_in_tx_is_atomic_with_caller_transaction() -> None:
    async with TestSessionLocal() as session:
        job = await enqueue_in_tx(session, _dummy_probe, "rolled-back")
        await session.rollback()
    async with TestSessionLocal() as session:
        assert await session.get(WorkerJob, job.job_id) is None

    async with TestSessionLocal() as session:
        job2 = await enqueue_in_tx(session, _dummy_probe, "committed")
        await session.commit()
    async with TestSessionLocal() as session:
        stored = await session.get(WorkerJob, job2.job_id)
        assert stored is not None
        assert stored.task_name == "tripl.tests.dummy_enqueue_probe"
        assert stored.args_json == ["committed"]
        assert stored.status == "queued"


@pytest.mark.asyncio
async def test_enqueue_now_commits_in_its_own_session() -> None:
    job = await enqueue_now(_dummy_probe, "standalone")
    async with TestSessionLocal() as session:
        row = await session.scalar(select(WorkerJob).where(WorkerJob.id == job.job_id))
        assert row is not None
        assert row.args_json == ["standalone"]


@pytest.mark.asyncio
async def test_enqueue_in_tx_dedup_key_returns_existing_active_job() -> None:
    async with TestSessionLocal() as session:
        first = await enqueue_in_tx(session, _dummy_probe, "a", dedup_key="test:dedup")
        second = await enqueue_in_tx(session, _dummy_probe, "b", dedup_key="test:dedup")
        await session.commit()
    assert not first.deduplicated
    assert second.deduplicated
    assert second.job_id == first.job_id


def test_every_schedule_entry_names_a_registered_task() -> None:
    tasks, schedules = load_worker_registry()
    assert schedules, "COMMUNITY_SCHEDULES is empty"
    missing = sorted(entry.task for entry in schedules.values() if entry.task not in tasks)
    assert not missing, f"schedules reference unregistered tasks: {missing}"
    assert "tripl.worker.tasks.metrics.collect_metrics" in TASKS
    assert TASKS["tripl.worker.tasks.metrics.collect_metrics"].lane == "warehouse"
    assert TASKS["tripl.worker.tasks.alerts.send_alert_delivery"].lane == "fast"
    # Unused import guard check
    assert AsyncSession is not None
