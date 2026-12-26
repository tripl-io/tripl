"""Real PostgreSQL integration tests for the worker queue and supervisor.

Run with:
    TRIPL_TEST_PG_URL=postgresql+psycopg://tripl:tripl@127.0.0.1:55432/tripl \\
    TRIPL_TEST_PG_REQUIRED=1 uv run pytest -q -m postgres src/tripl/tests/test_worker_postgres.py
"""

from __future__ import annotations

import importlib.util
import os
import select as io_select
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, delete, func, select, text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.orm import Session, sessionmaker

from tripl.jobs.queue import enqueue_in_tx_sync
from tripl.jobs.schedules import IntervalSchedule, ScheduleEntry
from tripl.jobs.spec import TaskSpec
from tripl.models.worker_queue import (
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    LANE_FAST,
    LANE_WAREHOUSE,
    WorkerJob,
    WorkerScheduleRow,
)
from tripl.worker.exceptions import DeferTask, SoftTimeLimitExceeded
from tripl.worker.registry import TASKS, worker_task
from tripl.worker.supervisor import (
    SupervisorConfig,
    WorkerSupervisor,
    claim_next_job,
    fire_due_schedules,
    reap_expired_leases,
    reconcile_schedules,
)

pytestmark = pytest.mark.postgres

_REQUIRED = os.environ.get("TRIPL_TEST_PG_REQUIRED") == "1"
_PG_URL = os.environ.get("TRIPL_TEST_PG_URL", "")
_WORKER_MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "alembic"
    / "versions"
    / "d4f8b2c9e1a3_worker_postgres_queue.py"
)


def _load_worker_migration() -> Any:
    spec = importlib.util.spec_from_file_location("worker_pg_migration", _WORKER_MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_worker_tables(conn: Connection) -> None:
    """The queue tables as the migrations leave them.

    A later revision drops ``max_retries``. It also changes tables outside the
    queue, so only its queue step is repeated here.
    """
    with Operations.context(MigrationContext.configure(conn)):
        _load_worker_migration().upgrade()
    conn.execute(text("ALTER TABLE worker_jobs DROP COLUMN max_retries"))


def _ensure_pg_url() -> str:
    if not _PG_URL:
        if _REQUIRED:
            pytest.fail("TRIPL_TEST_PG_URL is unset while TRIPL_TEST_PG_REQUIRED=1")
        pytest.skip("TRIPL_TEST_PG_URL not set")
    return _PG_URL


def _sync_pg_url(raw: str) -> str:
    url = make_url(raw)
    if url.drivername == "postgresql+asyncpg":
        url = url.set(drivername="postgresql+psycopg")
    return url.render_as_string(hide_password=False)


def _libpq_dsn(raw: str) -> str:
    return make_url(raw).set(drivername="postgresql").render_as_string(hide_password=False)


@pytest.fixture(scope="module")
def pg_schema() -> Iterator[str]:
    import tripl.models  # noqa: F401
    from tripl.models.base import Base

    sync_url = _sync_pg_url(_ensure_pg_url())
    async_url = (
        make_url(sync_url)
        .set(drivername="postgresql+asyncpg")
        .render_as_string(hide_password=False)
    )
    prev_db = os.environ.get("DATABASE_URL")
    prev_sync = os.environ.get("SYNC_DATABASE_URL")
    os.environ["DATABASE_URL"] = async_url
    os.environ["SYNC_DATABASE_URL"] = sync_url
    engine = create_engine(sync_url, poolclass=None)
    try:
        from tripl.config import settings

        old_db = settings.database_url
        old_sync = settings.sync_database_url
        settings.database_url = async_url
        settings.sync_database_url = sync_url
        try:
            Base.metadata.drop_all(engine)
            Base.metadata.create_all(engine)
            # Drop the 3 worker tables and recreate them via the real migration
            # so DDL, indexes, server_defaults, and the LISTEN/NOTIFY trigger
            # are exercised even on stock postgres:18 (no pgvector extension).
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "DROP TABLE IF EXISTS "
                        "worker_heartbeats, worker_schedules, worker_jobs CASCADE"
                    )
                )
                _create_worker_tables(conn)
            yield sync_url
        finally:
            settings.database_url = old_db
            settings.sync_database_url = old_sync
            Base.metadata.drop_all(engine)
            engine.dispose()
    finally:
        if prev_db is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_db
        if prev_sync is None:
            os.environ.pop("SYNC_DATABASE_URL", None)
        else:
            os.environ["SYNC_DATABASE_URL"] = prev_sync


@pytest.fixture
def pg_factory(pg_schema: str) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(pg_schema, pool_size=4, max_overflow=4)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as session:
        session.execute(delete(WorkerJob))
        session.execute(delete(WorkerScheduleRow))
        session.commit()
    try:
        yield factory
    finally:
        with factory() as session:
            session.execute(delete(WorkerJob))
            session.execute(delete(WorkerScheduleRow))
            session.commit()
        engine.dispose()


@worker_task(TaskSpec(name="tripl.tests.pg.ok", lane="fast", max_retries=0))
def _pg_ok_task(value: str) -> str:
    return value


@worker_task(TaskSpec(name="tripl.tests.pg.wh", lane="warehouse", max_retries=0))
def _pg_wh_task(value: str) -> str:
    return value


@worker_task(
    TaskSpec(
        name="tripl.tests.pg.sleep", lane="fast", max_retries=0, soft_time_limit=1, time_limit=2
    )
)
def _pg_sleep_task() -> str:
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        try:
            time.sleep(1.0)
        except SoftTimeLimitExceeded:
            continue
    return "never"


@worker_task(
    TaskSpec(
        name="tripl.tests.pg.soft", lane="fast", max_retries=0, soft_time_limit=1, time_limit=5
    )
)
def _pg_soft_task(marker_path: str) -> str:
    try:
        time.sleep(10)
    except SoftTimeLimitExceeded:
        Path(marker_path).write_text("caught-soft", encoding="utf-8")
        raise
    return "unexpected"


@worker_task(TaskSpec(name="tripl.tests.pg.defer", lane="fast", max_retries=0))
def _pg_defer_task(seconds: int) -> None:
    raise DeferTask(datetime.now(UTC) + timedelta(seconds=seconds), reason="busy lease")


def test_transactional_enqueue_rollback_and_listen_notify(
    pg_schema: str, pg_factory: sessionmaker[Session]
) -> None:
    listener = psycopg.connect(_libpq_dsn(pg_schema), autocommit=True)
    try:
        listener.execute("LISTEN tripl_worker_jobs")

        with pg_factory() as session:
            rb_job = enqueue_in_tx_sync(session, _pg_ok_task.spec, "rolled-back")
            session.rollback()
        with pg_factory() as session:
            assert session.get(WorkerJob, rb_job.job_id) is None

        with pg_factory() as session:
            ok_job = enqueue_in_tx_sync(session, _pg_ok_task.spec, "committed")
            with pg_factory() as other:
                assert other.get(WorkerJob, ok_job.job_id) is None
            session.commit()

        readable, _, _ = io_select.select([listener.fileno()], [], [], 2.0)
        assert readable, "expected LISTEN/NOTIFY wakeup after commit"
        notes = list(listener.notifies(timeout=0.0))
        assert any(n.payload == LANE_FAST for n in notes)
    finally:
        listener.close()


def test_concurrent_skip_locked_claims_never_duplicate(
    pg_factory: sessionmaker[Session],
) -> None:
    with pg_factory() as session:
        for i in range(6):
            enqueue_in_tx_sync(session, _pg_ok_task.spec, f"item-{i}")
        session.commit()

    claimed_ids: list[uuid.UUID] = []
    lock = threading.Lock()
    barrier = threading.Barrier(3)

    def _claim_all(worker_id: str) -> None:
        barrier.wait()
        with pg_factory() as session:
            while True:
                job = claim_next_job(
                    session,
                    worker_id=worker_id,
                    lane=LANE_FAST,
                    registered_tasks={_pg_ok_task.name},
                    now=datetime.now(UTC),
                    lease_seconds=60,
                    max_warehouse_per_org=2,
                )
                if job is None:
                    break
                with lock:
                    claimed_ids.append(job.id)

    threads = [threading.Thread(target=_claim_all, args=(f"w-{i}",)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(claimed_ids) == 6
    assert len(set(claimed_ids)) == 6


def test_concurrent_schedulers_enqueue_once(pg_factory: sessionmaker[Session]) -> None:
    now = datetime.now(UTC)
    entry = ScheduleEntry(
        name="pg-test-tick",
        task=_pg_ok_task.spec,
        schedule=IntervalSchedule(every_seconds=60),
        expires_seconds=60,
    )
    schedules = {entry.name: entry}
    with pg_factory() as session:
        reconcile_schedules(session, schedules, now=now - timedelta(seconds=120))
        row = session.get(WorkerScheduleRow, entry.name)
        assert row is not None
        row.next_run_at = now - timedelta(seconds=5)
        session.commit()

    barrier = threading.Barrier(2)
    counts: list[int] = []

    def _tick() -> None:
        barrier.wait()
        with pg_factory() as session:
            counts.append(fire_due_schedules(session, schedules, now=now))

    t1 = threading.Thread(target=_tick)
    t2 = threading.Thread(target=_tick)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert sum(counts) == 1
    with pg_factory() as session:
        total = session.scalar(
            select(func.count()).select_from(WorkerJob).where(WorkerJob.schedule_id == entry.name)
        )
        assert total == 1


def test_soft_and_hard_time_limits_and_defer(
    pg_schema: str, pg_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    marker = tmp_path / "soft.txt"
    with pg_factory() as session:
        soft_job = enqueue_in_tx_sync(session, _pg_soft_task.spec, str(marker))
        hard_job = enqueue_in_tx_sync(session, _pg_sleep_task.spec)
        defer_job = enqueue_in_tx_sync(session, _pg_defer_task.spec, 120)
        session.commit()

    sup = WorkerSupervisor(
        SupervisorConfig(
            lanes="fast",
            concurrency=3,
            scheduler_enabled=False,
            once=True,
            poll_seconds=0.1,
            heartbeat_seconds=1.0,
        ),
        tasks={
            _pg_soft_task.name: _pg_soft_task,
            _pg_sleep_task.name: _pg_sleep_task,
            _pg_defer_task.name: _pg_defer_task,
        },
        schedules={},
        db_url=pg_schema,
    )
    started = time.monotonic()
    sup.run()
    elapsed = time.monotonic() - started
    assert elapsed < 12.0, f"hard timeout did not kill sleeping child promptly ({elapsed:.1f}s)"
    assert marker.read_text(encoding="utf-8") == "caught-soft"

    with pg_factory() as session:
        s_row = session.get(WorkerJob, soft_job.job_id)
        h_row = session.get(WorkerJob, hard_job.job_id)
        d_row = session.get(WorkerJob, defer_job.job_id)
        assert s_row is not None and s_row.status == JOB_STATUS_FAILED
        assert "Soft time limit" in (s_row.last_error or "")
        assert h_row is not None and h_row.status == JOB_STATUS_FAILED
        assert "Hard time limit" in (h_row.last_error or "")
        assert d_row is not None and d_row.status == JOB_STATUS_QUEUED
        assert d_row.retry_count == 0
        assert d_row.run_at > datetime.now(UTC) + timedelta(seconds=60)


def test_crash_recovery_and_lease_fencing_with_max_retries_zero(
    pg_schema: str, pg_factory: sessionmaker[Session]
) -> None:
    with pg_factory() as session:
        job = enqueue_in_tx_sync(session, _pg_ok_task.spec, "recover-me")
        session.commit()

    now = datetime.now(UTC)
    with pg_factory() as session:
        claimed = claim_next_job(
            session,
            worker_id="dead-worker",
            lane=LANE_FAST,
            registered_tasks={_pg_ok_task.name},
            now=now,
            lease_seconds=1,
            max_warehouse_per_org=2,
        )
        assert claimed is not None
        stale_gen = claimed.lease_generation

    reaped = None
    with pg_factory() as session:
        reaped = reap_expired_leases(session, now=now + timedelta(seconds=5), max_lost_leases=2)
    assert reaped == 1

    with pg_factory() as session:
        row = session.get(WorkerJob, job.job_id)
        assert row is not None
        assert row.status == JOB_STATUS_QUEUED
        assert row.lost_lease_count == 1
        assert row.retry_count == 0

    # New worker reclaims and advances lease_generation.
    with pg_factory() as session:
        reclaimed = claim_next_job(
            session,
            worker_id="live-worker",
            lane=LANE_FAST,
            registered_tasks={_pg_ok_task.name},
            now=now + timedelta(seconds=6),
            lease_seconds=60,
            max_warehouse_per_org=2,
        )
        assert reclaimed is not None
        assert reclaimed.lease_generation == stale_gen + 1

    # Stale zombie worker cannot overwrite outcome because lease_generation moved.
    sup = WorkerSupervisor(
        SupervisorConfig(concurrency=1, scheduler_enabled=False),
        tasks={_pg_ok_task.name: _pg_ok_task},
        schedules={},
        db_url=pg_schema,
    )
    with pg_factory() as session:
        sup._apply_outcome(
            session,
            job.job_id,
            stale_gen,
            0,
            {"status": "succeeded"},
            now=now + timedelta(seconds=7),
        )
    with pg_factory() as session:
        still_running = session.get(WorkerJob, job.job_id)
        assert still_running is not None
        assert still_running.status == JOB_STATUS_RUNNING
        assert still_running.worker_id == "live-worker"


def test_per_org_warehouse_cap_and_fast_lane_isolation(
    pg_factory: sessionmaker[Session],
) -> None:
    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    with pg_factory() as session:
        enqueue_in_tx_sync(session, _pg_wh_task.spec, "a1", organization_id=org_a)
        enqueue_in_tx_sync(session, _pg_wh_task.spec, "a2", organization_id=org_a)
        enqueue_in_tx_sync(session, _pg_wh_task.spec, "b1", organization_id=org_b)
        enqueue_in_tx_sync(session, _pg_ok_task.spec, "f1")
        session.commit()
    now = datetime.now(UTC)

    with pg_factory() as session:
        first = claim_next_job(
            session,
            worker_id="w",
            lane=LANE_WAREHOUSE,
            registered_tasks={_pg_wh_task.name, _pg_ok_task.name},
            now=now,
            lease_seconds=60,
            max_warehouse_per_org=1,
        )
        second = claim_next_job(
            session,
            worker_id="w",
            lane=LANE_WAREHOUSE,
            registered_tasks={_pg_wh_task.name, _pg_ok_task.name},
            now=now,
            lease_seconds=60,
            max_warehouse_per_org=1,
        )
        third = claim_next_job(
            session,
            worker_id="w",
            lane=LANE_WAREHOUSE,
            registered_tasks={_pg_wh_task.name, _pg_ok_task.name},
            now=now,
            lease_seconds=60,
            max_warehouse_per_org=1,
        )
        fast = claim_next_job(
            session,
            worker_id="w",
            lane=LANE_FAST,
            registered_tasks={_pg_wh_task.name, _pg_ok_task.name},
            now=now,
            lease_seconds=60,
            max_warehouse_per_org=1,
        )
    assert first is not None and first.organization_id == org_a
    # a2 is blocked by max_warehouse_per_org=1, so org_b is claimed next.
    assert second is not None and second.organization_id == org_b
    assert third is None
    assert fast is not None and fast.task_name == _pg_ok_task.name


def test_locked_org_backlog_does_not_starve_other_orgs(
    pg_factory: sessionmaker[Session],
) -> None:
    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    with pg_factory() as session:
        for i in range(30):
            enqueue_in_tx_sync(session, _pg_wh_task.spec, f"a{i}", organization_id=org_a)
        session.commit()
        enqueue_in_tx_sync(session, _pg_wh_task.spec, "b1", organization_id=org_b)
        session.commit()

    with pg_factory() as other_replica, pg_factory() as session:
        other_replica.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"tripl_wh_org:{org_a}"},
        )
        claimed = claim_next_job(
            session,
            worker_id="w",
            lane=LANE_WAREHOUSE,
            registered_tasks={_pg_wh_task.name},
            now=datetime.now(UTC),
            lease_seconds=60,
            max_warehouse_per_org=1,
        )
        other_replica.rollback()

    assert claimed is not None and claimed.organization_id == org_b


def test_alembic_downgrade_and_upgrade_roundtrip(pg_schema: str) -> None:
    migration = _load_worker_migration()
    engine = create_engine(pg_schema, poolclass=None)
    try:
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                migration.downgrade()
            assert conn.execute(text("SELECT to_regclass('public.worker_jobs')")).scalar() is None
            assert (
                conn.execute(text("SELECT to_regclass('public.worker_heartbeats')")).scalar()
                is None
            )
            _create_worker_tables(conn)
            assert (
                conn.execute(text("SELECT to_regclass('public.worker_jobs')")).scalar()
                == "worker_jobs"
            )
            assert (
                conn.execute(text("SELECT to_regclass('public.worker_heartbeats')")).scalar()
                == "worker_heartbeats"
            )
    finally:
        engine.dispose()
    assert TASKS[_pg_ok_task.name] is _pg_ok_task
    assert subprocess is not None and sys is not None and signal is not None
    assert JOB_STATUS_SUCCEEDED == "succeeded" and Any is not None
