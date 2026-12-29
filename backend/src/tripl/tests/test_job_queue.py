"""The four ``enqueue_*`` functions store the same job, and every task has one spec."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tripl.jobs import catalog
from tripl.jobs.queue import enqueue_in_tx, enqueue_in_tx_sync, enqueue_now, enqueue_sync
from tripl.jobs.schedules import IntervalSchedule, ScheduleEntry
from tripl.jobs.spec import TaskSpec
from tripl.models.worker_queue import WorkerJob, WorkerScheduleRow
from tripl.tests._queued_jobs import worker_queue_session
from tripl.tests.conftest import TestSessionLocal, override_get_session
from tripl.worker.app import load_worker_registry
from tripl.worker.registry import TaskHandle
from tripl.worker.supervisor import fire_due_schedules, reconcile_schedules

SPECS = {name: spec for name, spec in vars(catalog).items() if isinstance(spec, TaskSpec)}
PROBE = TaskSpec("tripl.tests.job_queue.probe", lane="warehouse")


async def _through(function: str, session: Session, *args: Any, **options: Any) -> WorkerJob:
    """Enqueue ``PROBE`` with one of the public functions; the row it stored."""
    if function == "enqueue_in_tx_sync":
        job = enqueue_in_tx_sync(session, PROBE, *args, **options)
        return session.get_one(WorkerJob, job.job_id)
    if function == "enqueue_sync":
        job = enqueue_sync(PROBE, *args, **options)
        with worker_queue_session() as queue:
            return queue.get_one(WorkerJob, job.job_id)
    if function == "TaskHandle.apply_async":
        job = TaskHandle(lambda: None, PROBE).apply_async(args, **options)
        with worker_queue_session() as queue:
            return queue.get_one(WorkerJob, job.job_id)
    if function == "enqueue_now":
        job = await enqueue_now(PROBE, *args, **options)
    else:
        async with TestSessionLocal() as caller:
            job = await enqueue_in_tx(caller, PROBE, *args, **options)
            await caller.commit()
    async with TestSessionLocal() as reader:
        return await reader.get_one(WorkerJob, job.job_id)


FUNCTIONS = (
    "enqueue_in_tx",
    "enqueue_in_tx_sync",
    "enqueue_now",
    "enqueue_sync",
    "TaskHandle.apply_async",
)


@pytest.mark.parametrize("function", FUNCTIONS)
async def test_every_option_reaches_the_row(function: str, sync_session: Session) -> None:
    org_id = uuid.uuid4()
    before = datetime.now(UTC)

    row = await _through(
        function,
        sync_session,
        "a",
        [1, 2],
        kwargs={"flag": True},
        countdown=60,
        organization_id=org_id,
        schedule_id="tick",
        dedup_key="once",
        expires_seconds=30,
    )

    assert (row.task_name, row.lane, row.status) == (PROBE.name, "warehouse", "queued")
    assert (row.args_json, row.kwargs_json) == (["a", [1, 2]], {"flag": True})
    assert (row.organization_id, row.schedule_id, row.dedup_key) == (org_id, "tick", "once")
    assert (row.retry_count, row.lost_lease_count, row.lease_generation) == (0, 0, 0)
    delay = row.run_at.replace(tzinfo=UTC) - before
    assert timedelta(seconds=59) < delay < timedelta(seconds=120)
    assert row.expires_at is not None
    assert row.expires_at - row.run_at == timedelta(seconds=30)


@pytest.mark.parametrize("function", FUNCTIONS)
async def test_a_job_without_options_runs_at_once(function: str, sync_session: Session) -> None:
    row = await _through(function, sync_session)

    assert row.run_at <= row.created_at
    assert (row.args_json, row.kwargs_json, row.expires_at, row.dedup_key) == ([], {}, None, None)


@pytest.mark.parametrize("function", FUNCTIONS)
async def test_an_active_dedup_key_answers_the_first_job(
    function: str, sync_session: Session
) -> None:
    first = await _through(function, sync_session, "first", dedup_key="once")
    again = await _through(function, sync_session, "second", dedup_key="once")

    assert (again.id, again.args_json) == (first.id, ["first"])


@pytest.mark.parametrize("name", sorted(SPECS))
def test_every_catalog_spec_is_bound_to_one_registered_task(name: str) -> None:
    tasks, _schedules = load_worker_registry()

    assert tasks[SPECS[name].name].spec is SPECS[name]


def test_every_community_task_and_schedule_uses_a_catalog_spec() -> None:
    tasks, schedules = load_worker_registry()
    specs = set(SPECS.values())

    assert len({spec.name for spec in specs}) == len(SPECS)
    unlisted = {
        n for n, t in tasks.items() if n.startswith("tripl.worker.") and t.spec not in specs
    }
    assert unlisted == set()
    assert {entry.name for entry in schedules.values() if entry.task not in specs} == set()


@pytest.mark.parametrize("committed", [True, False])
async def test_the_request_session_reports_a_job_left_uncommitted(committed: bool) -> None:
    dependency = override_get_session()
    session = await anext(dependency)
    await enqueue_in_tx(session, PROBE, "lost")
    if committed:
        await session.commit()
        with pytest.raises(StopAsyncIteration):
            await anext(dependency)
        return
    with pytest.raises(AssertionError, match=PROBE.name):
        await anext(dependency)


@pytest.mark.parametrize(
    ("expires_seconds", "late_by", "runs"),
    [(60, 59, True), (60, 60, False), (60, 3600, False), (None, 0, True), (None, 86400, True)],
)
def test_an_overdue_tick_is_skipped_only_when_it_expired(
    sync_session: Session, expires_seconds: int | None, late_by: int, runs: bool
) -> None:
    now = datetime.now(UTC)
    entry = ScheduleEntry(
        name="probe",
        task=PROBE,
        schedule=IntervalSchedule(every_seconds=60),
        expires_seconds=expires_seconds,
    )
    reconcile_schedules(sync_session, {"probe": entry}, now=now)
    row = sync_session.get_one(WorkerScheduleRow, "probe")
    assert row.task_name == PROBE.name
    row.next_run_at = now - timedelta(seconds=late_by)
    sync_session.commit()

    assert fire_due_schedules(sync_session, {"probe": entry}, now=now) == int(runs)
    jobs = sync_session.scalars(select(WorkerJob)).all()
    assert [(job.task_name, job.lane) for job in jobs] == [(PROBE.name, "warehouse")] * runs


def test_only_queued_jobs_of_unregistered_schedules_are_dropped(sync_session: Session) -> None:
    now = datetime.now(UTC)
    entry = ScheduleEntry(name="probe", task=PROBE, schedule=IntervalSchedule(every_seconds=60))
    removed = ScheduleEntry(name="removed", task=PROBE, schedule=IntervalSchedule(every_seconds=60))
    reconcile_schedules(sync_session, {"probe": entry, "removed": removed}, now=now)
    for label, schedule_id, status in (
        ("orphan", "removed", "queued"),
        ("running", "removed", "running"),
        ("finished", "removed", "succeeded"),
        ("registered", "probe", "queued"),
        ("unscheduled", None, "queued"),
    ):
        job = enqueue_in_tx_sync(sync_session, PROBE, label, schedule_id=schedule_id)
        sync_session.get_one(WorkerJob, job.job_id).status = status
    sync_session.commit()

    def kept() -> set[str]:
        return {job.args_json[0] for job in sync_session.scalars(select(WorkerJob))}

    reconcile_schedules(sync_session, {"probe": entry}, now=now)

    assert sync_session.scalars(select(WorkerScheduleRow.name)).all() == ["probe"]
    assert kept() == {"running", "finished", "registered", "unscheduled"}

    # A lost lease puts the running job back in the queue after its schedule row is gone.
    for job in sync_session.scalars(select(WorkerJob).where(WorkerJob.status == "running")):
        job.status = "queued"
    sync_session.commit()
    reconcile_schedules(sync_session, {"probe": entry}, now=now)

    assert kept() == {"finished", "registered", "unscheduled"}
