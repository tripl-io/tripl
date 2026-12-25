"""The supervisor always stops its children, whatever the database is doing."""

from __future__ import annotations

import os
import signal
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from tripl.models.base import Base
from tripl.models.worker_queue import JOB_STATUS_QUEUED, JOB_STATUS_RUNNING, WorkerJob
from tripl.worker.registry import TASKS
from tripl.worker.supervisor import SupervisorConfig, WorkerSupervisor, _ChildSlot

_UNREACHABLE_DB = "sqlite:////nonexistent-tripl-dir/worker.db"


def _supervisor(db_url: str, *, children: int, grace: float) -> WorkerSupervisor:
    supervisor = WorkerSupervisor(
        SupervisorConfig(concurrency=children, shutdown_grace_seconds=grace),
        tasks={},
        schedules={},
        db_url=db_url,
    )
    supervisor._slots = [supervisor._spawn_slot(i) for i in range(children)]
    return supervisor


def _pid(slot: _ChildSlot) -> int:
    assert slot.proc.pid is not None
    return slot.proc.pid


def _run(slot: _ChildSlot, task_name: str) -> None:
    slot.conn.send(
        {
            "cmd": "run",
            "job_id": str(uuid.uuid4()),
            "task_name": task_name,
            "args": [],
            "kwargs": {},
            "retry_count": 0,
        }
    )


def _stuck(slot: _ChildSlot) -> None:
    # A stopped process ignores the pipe and SIGTERM, like one blocked in a driver call.
    os.kill(_pid(slot), signal.SIGSTOP)


def _reported(slot: _ChildSlot) -> None:
    _run(slot, "tripl.tests.unregistered")
    assert slot.conn.poll(10)


def _crashed(slot: _ChildSlot) -> None:
    os.kill(_pid(slot), signal.SIGKILL)
    slot.proc.join(10)


def _past_hard_limit(slot: _ChildSlot) -> None:
    _stuck(slot)
    slot.time_limit = 1
    slot.started_mono = time.monotonic() - 60


@pytest.fixture
def reap() -> Iterator[list[Any]]:
    procs: list[Any] = []
    yield procs
    for proc in procs:
        if proc.is_alive():
            proc.kill()
            proc.join(5)


@pytest.mark.parametrize("first_child", [_stuck, _reported, _crashed, _past_hard_limit])
def test_shutdown_kills_every_child_while_database_is_down(
    first_child: Callable[[_ChildSlot], None], reap: list[Any]
) -> None:
    supervisor = _supervisor(_UNREACHABLE_DB, children=3, grace=0.2)
    reap.extend(slot.proc for slot in supervisor._slots)
    for slot in supervisor._slots[:2]:
        slot.job_id = uuid.uuid4()
        slot.started_mono = time.monotonic()
    first_child(supervisor._slots[0])
    _stuck(supervisor._slots[1])

    supervisor._shutdown()

    assert [proc.is_alive() for proc in reap] == [False, False, False]


@pytest.mark.parametrize(
    ("failed_sessions", "expected"),
    [
        # The only failure is the grace poll: both releases still happen.
        (1, [JOB_STATUS_QUEUED, JOB_STATUS_QUEUED]),
        # The first release fails too: the second job is released regardless.
        (2, [JOB_STATUS_RUNNING, JOB_STATUS_QUEUED]),
    ],
)
def test_shutdown_releases_each_job_the_database_accepts(
    failed_sessions: int, expected: list[str], tmp_path: Path, reap: list[Any]
) -> None:
    db_url = f"sqlite:///{tmp_path / 'worker.db'}"
    engine = create_engine(db_url)
    Base.metadata.create_all(engine, tables=[Base.metadata.tables["worker_jobs"]])
    job_ids = [uuid.uuid4(), uuid.uuid4()]
    with Session(engine) as session:
        session.add_all(
            WorkerJob(id=job_id, task_name="t", status=JOB_STATUS_RUNNING, lease_generation=1)
            for job_id in job_ids
        )
        session.commit()

    # One failed poll outlasts the grace period, so exactly one session is a poll.
    supervisor = _supervisor(db_url, children=2, grace=0.3)
    reap.extend(slot.proc for slot in supervisor._slots)
    for slot, job_id in zip(supervisor._slots, job_ids, strict=True):
        slot.job_id = job_id
        slot.lease_generation = 1
        _stuck(slot)

    working_factory = supervisor._session_factory
    opened = 0

    def flaky_factory() -> Session:
        nonlocal opened
        opened += 1
        if opened <= failed_sessions:
            raise OperationalError("SELECT 1", {}, Exception("database is down"))
        return working_factory()

    supervisor._session_factory = flaky_factory  # type: ignore[assignment]
    supervisor._shutdown()

    with sessionmaker(engine)() as session:
        jobs = [session.get(WorkerJob, job_id) for job_id in job_ids]
        assert [job.status for job in jobs if job is not None] == expected
    engine.dispose()


@pytest.mark.parametrize("in_task", [False, True], ids=["idle", "in_task"])
def test_child_dies_on_sigterm_despite_supervisor_handler(
    in_task: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reap: list[Any]
) -> None:
    marker = tmp_path / "started"

    def _block(_ctx: Any) -> None:
        marker.touch()
        while True:
            time.sleep(1)

    handle: Any = SimpleNamespace(invoke=_block)
    monkeypatch.setitem(TASKS, "tripl.tests.block", handle)
    previous = signal.signal(signal.SIGTERM, lambda _signum, _frame: None)
    try:
        supervisor = _supervisor(_UNREACHABLE_DB, children=1, grace=0)
        slot = supervisor._slots[0]
        reap.append(slot.proc)
        # An answered message proves the child is past its signal setup.
        _reported(slot)
        if in_task:
            _run(slot, "tripl.tests.block")
            deadline = time.monotonic() + 10
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert marker.exists()

        slot.proc.terminate()
        slot.proc.join(5)

        assert slot.proc.exitcode == -signal.SIGTERM
    finally:
        signal.signal(signal.SIGTERM, previous)
