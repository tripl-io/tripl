"""PostgreSQL-backed worker supervisor, child-process pool, and DB-leased scheduler.

Design guarantees:
- **Process isolation & enforceable deadlines.** Each long-lived forked child
  executes at most one job at a time. The supervisor owns ``SIGUSR1`` (soft
  time limit -> ``SoftTimeLimitExceeded``) and ``SIGKILL`` (hard time limit),
  plus ``SIGKILL`` when a lease is lost or fenced.
- **Fenced leases.** Claiming increments ``lease_generation``. Every heartbeat
  renewal, completion, retry, deferral, and graceful release checks
  ``status = 'running' AND lease_generation = :gen``.
- **Dedicated control pool & LISTEN connection.** Heartbeats never share the
  task SQLAlchemy pool, so a busy warehouse task cannot expire its own lease.
  ``LISTEN tripl_worker_jobs`` wakes the supervisor immediately with a bounded
  polling fallback if notifications drop.
- **Lane reservation & per-org fairness.** ``fast`` jobs are always claimed
  first and retain reserved slots under ``--lanes all``. On PostgreSQL,
  ``warehouse`` claims serialize per organization via ``pg_try_advisory_xact_lock``
  so multiple worker replicas cannot exceed ``max_warehouse_per_org``.
- **DB-leased scheduler.** Any number of supervisors may run with scheduling
  enabled; ``FOR UPDATE SKIP LOCKED`` on ``worker_schedules`` ensures each tick
  fires once, and ``dedup_key`` prevents piling up duplicate active ticks.
"""

from __future__ import annotations

import contextlib
import logging
import multiprocessing
import os
import random
import select as io_select
import signal
import socket
import time
import traceback
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from typing import Any, Literal

from sqlalchemy import Engine, create_engine, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from tripl.config import settings
from tripl.db_config import POOL_PRE_PING, POOL_RECYCLE_SECONDS, postgres_connect_args
from tripl.models.plan_change_delivery import PlanChangeDelivery
from tripl.models.worker_queue import (
    JOB_STATUS_CANCELLED,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    LANE_FAST,
    LANE_WAREHOUSE,
    WorkerHeartbeat,
    WorkerJob,
    WorkerScheduleRow,
)
from tripl.observability.metrics import record_worker_task, worker_lost_leases_total
from tripl.worker.app import check_secret_cipher, configure_worker_runtime, load_worker_registry
from tripl.worker.db import dispose_engine
from tripl.worker.exceptions import DeferTask, RetryTask, SoftTimeLimitExceeded
from tripl.worker.queue import enqueue_in_tx_sync
from tripl.worker.registry import TASKS, TaskContext, TaskHandle
from tripl.worker.schedules import ScheduleEntry

logger = logging.getLogger(__name__)

LanesMode = Literal["all", "fast", "warehouse"]

NOTIFY_CHANNEL = "tripl_worker_jobs"
POLL_FALLBACK_SECONDS = 2.0
SCHEDULE_TICK_SECONDS = 5.0
REAP_INTERVAL_SECONDS = 30.0
PRUNE_INTERVAL_SECONDS = 15 * 60.0
RECONCILE_INTERVAL_SECONDS = 5 * 60.0
HEARTBEAT_PRUNE_AFTER = timedelta(minutes=5)
SUCCEEDED_RETENTION = timedelta(hours=24)
FAILED_RETENTION = timedelta(days=14)
PRUNE_BATCH_SIZE = 5000
MAX_ERROR_CHARS = 4000
PLAN_CHANGE_RECONCILE_AGE = timedelta(minutes=2)


@dataclass(frozen=True)
class SupervisorConfig:
    lanes: LanesMode = "all"
    concurrency: int = 4
    fast_reserved: int = 1
    max_warehouse_per_org: int = 2
    scheduler_enabled: bool = True
    max_tasks_per_child: int = 200
    lease_seconds: int = 90
    heartbeat_seconds: float = 20.0
    max_lost_leases: int = 3
    shutdown_grace_seconds: float = 10.0
    paused: bool = False
    once: bool = False
    poll_seconds: float = POLL_FALLBACK_SECONDS
    worker_id: str | None = None


@dataclass
class _ChildSlot:
    index: int
    proc: BaseProcess
    conn: Connection
    tasks_completed: int = 0
    job_id: uuid.UUID | None = None
    task_name: str | None = None
    lane: str | None = None
    lease_generation: int = 0
    retry_count: int = 0
    max_retries: int = 0
    started_mono: float = 0.0
    soft_time_limit: int = 0
    time_limit: int = 0
    soft_signal_sent: bool = False

    @property
    def busy(self) -> bool:
        return self.job_id is not None

    def clear_job(self) -> None:
        self.job_id = None
        self.task_name = None
        self.lane = None
        self.lease_generation = 0
        self.retry_count = 0
        self.max_retries = 0
        self.started_mono = 0.0
        self.soft_time_limit = 0
        self.time_limit = 0
        self.soft_signal_sent = False


@dataclass
class _PendingOutcome:
    status: Literal["succeeded", "failed", "retry", "defer"]
    error: str | None = None
    run_at: datetime | None = None
    duration_seconds: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)


def _compute_backoff_seconds(handle: TaskHandle, retry_count: int) -> float:
    spec = handle.spec
    if not spec.retry_backoff:
        return float(spec.default_retry_delay)
    base = 1.0 if spec.retry_backoff is True else float(spec.retry_backoff)
    delay = float(min(base * (2**retry_count), float(spec.retry_backoff_max)))
    if spec.retry_jitter:
        delay *= random.uniform(0.5, 1.0)  # noqa: S311 - retry jitter only
    return max(0.0, delay)


def _extract_trace_context(carrier: dict[str, str] | None) -> Any:
    if not carrier:
        return None
    try:
        from opentelemetry import propagate
    except ImportError:
        return None
    return propagate.extract(carrier)


def _run_in_span(task_name: str, trace_context: dict[str, str] | None, fn: Any) -> Any:
    if not settings.otel_exporter_otlp_endpoint:
        return fn()
    try:
        from opentelemetry import trace
        from opentelemetry.trace import SpanKind
    except ImportError:
        return fn()
    tracer = trace.get_tracer("tripl.worker")
    parent = _extract_trace_context(trace_context)
    with tracer.start_as_current_span(task_name, context=parent, kind=SpanKind.CONSUMER) as span:
        span.set_attribute("worker.task", task_name)
        return fn()


def _execute_task(message: dict[str, Any]) -> dict[str, Any]:
    task_name: str = message["task_name"]
    job_id_str: str = message["job_id"]
    args: list[Any] = message["args"]
    kwargs: dict[str, Any] = message["kwargs"]
    retry_count: int = message["retry_count"]
    trace_context: dict[str, str] | None = message.get("trace_context")

    handle = TASKS.get(task_name)
    if handle is None:
        return {
            "status": "failed",
            "error": f"Unregistered task: {task_name}",
            "duration_seconds": 0.0,
        }

    ctx = TaskContext(task_id=job_id_str, retries=retry_count)
    started = time.perf_counter()
    now = datetime.now(UTC)

    def _call() -> Any:
        return handle.invoke(ctx, *args, **kwargs)

    try:
        _run_in_span(task_name, trace_context, _call)
        duration = time.perf_counter() - started
        if settings.prometheus_metrics_enabled:
            record_worker_task(task_name, duration, "success")
        return {"status": "succeeded", "duration_seconds": duration}
    except DeferTask as exc:
        duration = time.perf_counter() - started
        if settings.prometheus_metrics_enabled:
            record_worker_task(task_name, duration, "deferred")
        return {
            "status": "defer",
            "run_at": exc.run_at.astimezone(UTC).isoformat(),
            "error": exc.reason[:MAX_ERROR_CHARS] if exc.reason else None,
            "duration_seconds": duration,
        }
    except RetryTask as exc:
        duration = time.perf_counter() - started
        max_retries = exc.max_retries if exc.max_retries is not None else handle.max_retries
        if retry_count >= max_retries:
            if settings.prometheus_metrics_enabled:
                record_worker_task(task_name, duration, "failure")
            err_text = repr(exc.exc) if exc.exc is not None else str(exc)
            return {
                "status": "failed",
                "error": f"Max retries exceeded: {err_text}"[:MAX_ERROR_CHARS],
                "duration_seconds": duration,
            }
        if exc.run_at is not None:
            next_run = exc.run_at.astimezone(UTC)
        elif exc.countdown is not None:
            next_run = now + timedelta(seconds=max(0.0, exc.countdown))
        else:
            next_run = now + timedelta(seconds=_compute_backoff_seconds(handle, retry_count))
        if settings.prometheus_metrics_enabled:
            record_worker_task(task_name, duration, "retry")
        return {
            "status": "retry",
            "run_at": next_run.isoformat(),
            "error": (repr(exc.exc) if exc.exc is not None else str(exc))[:MAX_ERROR_CHARS],
            "duration_seconds": duration,
        }
    except SoftTimeLimitExceeded:
        duration = time.perf_counter() - started
        if settings.prometheus_metrics_enabled:
            record_worker_task(task_name, duration, "failure")
        return {
            "status": "failed",
            "error": "Soft time limit exceeded",
            "duration_seconds": duration,
        }
    except Exception as exc:  # noqa: BLE001 — task failure must be recorded, not kill child loop
        duration = time.perf_counter() - started
        autoretry = handle.spec.autoretry_for
        if autoretry and isinstance(exc, autoretry) and retry_count < handle.max_retries:
            delay = _compute_backoff_seconds(handle, retry_count)
            next_run = now + timedelta(seconds=delay)
            logger.warning(
                "worker.task.autoretry task=%s job_id=%s retry=%d/%d delay=%.1fs err=%s",
                task_name,
                job_id_str,
                retry_count + 1,
                handle.max_retries,
                delay,
                exc,
            )
            if settings.prometheus_metrics_enabled:
                record_worker_task(task_name, duration, "retry")
            return {
                "status": "retry",
                "run_at": next_run.isoformat(),
                "error": f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS],
                "duration_seconds": duration,
            }
        logger.exception("worker.task.failed task=%s job_id=%s", task_name, job_id_str)
        if settings.prometheus_metrics_enabled:
            record_worker_task(task_name, duration, "failure")
        tb = traceback.format_exc()
        return {
            "status": "failed",
            "error": tb[-MAX_ERROR_CHARS:],
            "duration_seconds": duration,
        }


def _child_main(conn: Connection) -> None:
    """Long-lived child loop executing one task per message over IPC pipe."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    # The inherited handler only flags the supervisor's copy, so a child that keeps
    # it survives the terminate() that multiprocessing joins on at interpreter exit.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    in_task = {"active": False}

    def _handle_soft_limit(_signum: int, _frame: Any) -> None:
        if in_task["active"]:
            raise SoftTimeLimitExceeded("soft time limit exceeded")

    signal.signal(signal.SIGUSR1, _handle_soft_limit)
    # Never inherit parent's pooled Postgres sockets across fork.
    dispose_engine()

    while True:
        try:
            msg = conn.recv()
        except EOFError, OSError:
            break
        if msg is None or msg.get("cmd") == "stop":
            break
        if msg.get("cmd") == "run":
            in_task["active"] = True
            try:
                outcome = _execute_task(msg)
            finally:
                in_task["active"] = False
            try:
                conn.send(outcome)
            except BrokenPipeError, OSError:
                break
    with contextlib.suppress(Exception):
        conn.close()


def _create_control_engine(db_url: str) -> Engine:
    kwargs: dict[str, Any] = {
        "connect_args": postgres_connect_args(db_url),
        "pool_pre_ping": POOL_PRE_PING,
        "pool_recycle": POOL_RECYCLE_SECONDS,
    }
    if not db_url.startswith("sqlite"):
        kwargs["pool_size"] = 2
        kwargs["max_overflow"] = 1
    return create_engine(db_url, **kwargs)


def _to_libpq_dsn(sqlalchemy_url: str) -> str:
    return sqlalchemy_url.replace("postgresql+psycopg://", "postgresql://", 1)


def reconcile_schedules(
    session: Session,
    schedules: dict[str, ScheduleEntry],
    *,
    now: datetime,
) -> None:
    """Ensure ``worker_schedules`` matches the registered schedule definitions."""
    existing = {row.name: row for row in session.scalars(select(WorkerScheduleRow)).all()}
    for name, entry in schedules.items():
        row = existing.get(name)
        if row is None:
            session.add(
                WorkerScheduleRow(
                    name=name,
                    task_name=entry.task,
                    next_run_at=entry.schedule.next_run_after(now),
                    last_run_at=None,
                    updated_at=now,
                )
            )
        elif row.task_name != entry.task:
            row.task_name = entry.task
            row.updated_at = now
    stale_names = set(existing) - set(schedules)
    if stale_names:
        session.execute(delete(WorkerScheduleRow).where(WorkerScheduleRow.name.in_(stale_names)))
    session.commit()


def fire_due_schedules(
    session: Session,
    schedules: dict[str, ScheduleEntry],
    *,
    now: datetime,
) -> int:
    """Claim due schedule rows via ``SKIP LOCKED`` and enqueue their jobs atomically."""
    dialect = session.get_bind().dialect.name
    stmt = select(WorkerScheduleRow).where(WorkerScheduleRow.next_run_at <= now)
    if dialect == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)
    due_rows = list(session.scalars(stmt).all())
    enqueued = 0
    for row in due_rows:
        entry = schedules.get(row.name)
        if entry is None:
            continue
        scheduled_for = row.next_run_at.astimezone(UTC)
        row.last_run_at = now
        row.next_run_at = entry.schedule.next_run_after(now)
        row.updated_at = now
        # Skip an overdue tick if its expiry window already elapsed.
        if (
            entry.resolved_catchup() == "skip"
            and entry.expires_seconds is not None
            and (now - scheduled_for).total_seconds() >= entry.expires_seconds
        ):
            continue
        job = enqueue_in_tx_sync(
            session,
            entry.task,
            *entry.args,
            kwargs=entry.kwargs or None,
            schedule_id=entry.name,
            dedup_key=f"sched:{entry.name}",
            expires_seconds=entry.expires_seconds,
        )
        if not job.deduplicated:
            enqueued += 1
    if due_rows:
        session.commit()
    return enqueued


def reap_expired_leases(
    session: Session,
    *,
    now: datetime,
    max_lost_leases: int,
) -> int:
    """Recover or fail jobs whose running lease expired (crashed/network-split supervisor)."""
    rows = list(
        session.scalars(
            select(WorkerJob).where(
                WorkerJob.status == JOB_STATUS_RUNNING,
                WorkerJob.lease_until.is_not(None),
                WorkerJob.lease_until < now,
            )
        ).all()
    )
    recovered = 0
    for row in rows:
        if row.lost_lease_count < max_lost_leases:
            result = session.execute(
                update(WorkerJob)
                .where(
                    WorkerJob.id == row.id,
                    WorkerJob.status == JOB_STATUS_RUNNING,
                    WorkerJob.lease_generation == row.lease_generation,
                    WorkerJob.lease_until < now,
                )
                .values(
                    status=JOB_STATUS_QUEUED,
                    run_at=now,
                    worker_id=None,
                    lease_until=None,
                    heartbeat_at=None,
                    lost_lease_count=row.lost_lease_count + 1,
                    last_error="Lease expired; job re-queued for recovery",
                )
            )
        else:
            result = session.execute(
                update(WorkerJob)
                .where(
                    WorkerJob.id == row.id,
                    WorkerJob.status == JOB_STATUS_RUNNING,
                    WorkerJob.lease_generation == row.lease_generation,
                    WorkerJob.lease_until < now,
                )
                .values(
                    status=JOB_STATUS_FAILED,
                    worker_id=None,
                    lease_until=None,
                    finished_at=now,
                    last_error=f"Lease expired {max_lost_leases + 1} times; giving up",
                )
            )
        if result.rowcount:  # type: ignore[attr-defined]
            recovered += 1
            if settings.prometheus_metrics_enabled:
                worker_lost_leases_total.inc()
    if rows:
        session.commit()
    return recovered


def prune_finished_jobs(session: Session, *, now: datetime) -> int:
    """Delete old terminal ``worker_jobs`` rows in bounded batches."""
    ok_cutoff = now - SUCCEEDED_RETENTION
    fail_cutoff = now - FAILED_RETENTION
    ids = list(
        session.scalars(
            select(WorkerJob.id)
            .where(
                (
                    WorkerJob.status.in_((JOB_STATUS_SUCCEEDED, JOB_STATUS_CANCELLED))
                    & (WorkerJob.finished_at < ok_cutoff)
                )
                | ((WorkerJob.status == JOB_STATUS_FAILED) & (WorkerJob.finished_at < fail_cutoff))
            )
            .limit(PRUNE_BATCH_SIZE)
        ).all()
    )
    if not ids:
        return 0
    session.execute(delete(WorkerJob).where(WorkerJob.id.in_(ids)))
    session.commit()
    return len(ids)


def reconcile_plan_change_deliveries(session: Session, *, now: datetime) -> int:
    """Re-enqueue pending ``PlanChangeDelivery`` rows with no live lease."""
    from tripl.worker.tasks.plan_change_feed import CLAIM_LEASE_MINUTES, send_plan_change_delivery

    age_cutoff = now - PLAN_CHANGE_RECONCILE_AGE
    lease_cutoff = now - timedelta(minutes=CLAIM_LEASE_MINUTES)
    delivery_ids = list(
        session.scalars(
            select(PlanChangeDelivery.id)
            .where(
                PlanChangeDelivery.status == "pending",
                PlanChangeDelivery.created_at <= age_cutoff,
                (
                    PlanChangeDelivery.claimed_at.is_(None)
                    | (PlanChangeDelivery.claimed_at < lease_cutoff)
                ),
            )
            .limit(100)
        ).all()
    )
    count = 0
    for delivery_id in delivery_ids:
        job = enqueue_in_tx_sync(
            session,
            send_plan_change_delivery,
            str(delivery_id),
            dedup_key=f"plan_change:{delivery_id}",
        )
        if not job.deduplicated:
            count += 1
    if delivery_ids:
        session.commit()
    return count


def claim_next_job(
    session: Session,
    *,
    worker_id: str,
    lane: str,
    registered_tasks: set[str],
    now: datetime,
    lease_seconds: int,
    max_warehouse_per_org: int,
) -> WorkerJob | None:
    """Atomically claim one ready job for ``lane`` enforcing expiry and per-org cap."""
    if not registered_tasks:
        return None
    dialect = session.get_bind().dialect.name
    lease_until = now + timedelta(seconds=lease_seconds)

    # Every pass claims a job, cancels an expired one, or excludes a blocked org or
    # a lost row, so the loop ends once nothing claimable is left.
    excluded_ids: list[uuid.UUID] = []
    blocked_org_ids: list[uuid.UUID] = []
    while True:
        stmt = (
            select(WorkerJob)
            .where(
                WorkerJob.status == JOB_STATUS_QUEUED,
                WorkerJob.lane == lane,
                WorkerJob.run_at <= now,
                WorkerJob.task_name.in_(registered_tasks),
            )
            .order_by(WorkerJob.run_at.asc(), WorkerJob.created_at.asc())
            .limit(1)
        )
        if excluded_ids:
            stmt = stmt.where(WorkerJob.id.not_in(excluded_ids))
        if blocked_org_ids:
            # NULL NOT IN (...) is NULL, so jobs without an organization need their own arm.
            stmt = stmt.where(
                WorkerJob.organization_id.is_(None)
                | WorkerJob.organization_id.not_in(blocked_org_ids)
            )
        if dialect == "postgresql":
            stmt = stmt.with_for_update(skip_locked=True)

        row = session.scalar(stmt)
        if row is None:
            session.rollback()
            return None

        if row.expires_at is not None and row.expires_at.astimezone(UTC) < now:
            row.status = JOB_STATUS_CANCELLED
            row.finished_at = now
            row.last_error = "Expired before execution"
            session.commit()
            continue

        if lane == LANE_WAREHOUSE and row.organization_id is not None and max_warehouse_per_org > 0:
            if dialect == "postgresql":
                locked = session.scalar(
                    text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"),
                    {"key": f"tripl_wh_org:{row.organization_id}"},
                )
                if not locked:
                    blocked_org_ids.append(row.organization_id)
                    continue
            running_for_org = (
                session.scalar(
                    select(func.count())
                    .select_from(WorkerJob)
                    .where(
                        WorkerJob.status == JOB_STATUS_RUNNING,
                        WorkerJob.lane == LANE_WAREHOUSE,
                        WorkerJob.organization_id == row.organization_id,
                    )
                )
                or 0
            )
            if running_for_org >= max_warehouse_per_org:
                blocked_org_ids.append(row.organization_id)
                continue

        if dialect == "postgresql":
            row.status = JOB_STATUS_RUNNING
            row.worker_id = worker_id
            row.lease_generation += 1
            row.started_at = now
            row.heartbeat_at = now
            row.lease_until = lease_until
            session.commit()
            session.refresh(row)
            session.expunge(row)
            return row

        # SQLite lacks FOR UPDATE SKIP LOCKED: guard with conditional UPDATE.
        new_gen = row.lease_generation + 1
        updated = session.execute(
            update(WorkerJob)
            .where(
                WorkerJob.id == row.id,
                WorkerJob.status == JOB_STATUS_QUEUED,
                WorkerJob.lease_generation == row.lease_generation,
            )
            .values(
                status=JOB_STATUS_RUNNING,
                worker_id=worker_id,
                lease_generation=new_gen,
                started_at=now,
                heartbeat_at=now,
                lease_until=lease_until,
            )
        )
        if not updated.rowcount:  # type: ignore[attr-defined]
            session.rollback()
            excluded_ids.append(row.id)
            continue
        session.commit()
        session.refresh(row)
        session.expunge(row)
        return row


class WorkerSupervisor:
    """Owns the child process pool, heartbeat/fencing loop, LISTEN, and scheduler."""

    def __init__(
        self,
        config: SupervisorConfig,
        *,
        tasks: dict[str, TaskHandle],
        schedules: dict[str, ScheduleEntry],
        db_url: str | None = None,
    ) -> None:
        self.config = config
        self.tasks = tasks
        self.schedules = schedules
        self.db_url = db_url or settings.sync_database_url
        self.hostname = socket.gethostname()
        self.pid = os.getpid()
        self.worker_id = config.worker_id or f"{self.hostname}:{self.pid}:{uuid.uuid4().hex[:8]}"
        self.started_at = datetime.now(UTC)
        self._stop_requested = False
        self._mp_ctx = multiprocessing.get_context("fork")
        self._engine = _create_control_engine(self.db_url)
        self._session_factory = sessionmaker(self._engine, expire_on_commit=False)
        self._listen_conn: Any = None
        self._slots: list[_ChildSlot] = []
        self._registered_names = set(tasks)

    def request_stop(self) -> None:
        self._stop_requested = True

    def _spawn_slot(self, index: int) -> _ChildSlot:
        parent_conn, child_conn = self._mp_ctx.Pipe(duplex=True)
        proc = self._mp_ctx.Process(
            target=_child_main,
            args=(child_conn,),
            name=f"tripl-worker-child-{index}",
            daemon=True,
        )
        proc.start()
        child_conn.close()
        return _ChildSlot(index=index, proc=proc, conn=parent_conn)

    def _kill_and_respawn(self, slot: _ChildSlot, *, respawn: bool = True) -> None:
        if slot.proc.is_alive():
            with contextlib.suppress(ProcessLookupError, OSError):
                assert slot.proc.pid is not None
                os.kill(slot.proc.pid, signal.SIGKILL)
        with contextlib.suppress(Exception):
            slot.proc.join(timeout=2.0)
        with contextlib.suppress(Exception):
            slot.conn.close()
        if respawn and not self._stop_requested:
            fresh = self._spawn_slot(slot.index)
            slot.proc = fresh.proc
            slot.conn = fresh.conn
            slot.tasks_completed = 0
        slot.clear_job()

    def _ensure_listen_connection(self) -> None:
        if self._engine.dialect.name != "postgresql":
            return
        if self._listen_conn is not None and not self._listen_conn.closed:
            return
        try:
            import psycopg

            conn = psycopg.connect(_to_libpq_dsn(self.db_url), autocommit=True)
            conn.execute(f"LISTEN {NOTIFY_CHANNEL}")
            self._listen_conn = conn
        except Exception:
            logger.warning("worker.listen.connect_failed; falling back to polling", exc_info=True)
            self._listen_conn = None

    def _close_listen_connection(self) -> None:
        if self._listen_conn is not None:
            with contextlib.suppress(Exception):
                self._listen_conn.close()
            self._listen_conn = None

    def _wait_for_events(self, timeout: float) -> None:
        fds: list[Any] = [slot.conn.fileno() for slot in self._slots if slot.busy]
        listen_fd: int | None = None
        if self._listen_conn is not None and not self._listen_conn.closed:
            with contextlib.suppress(Exception):
                listen_fd = self._listen_conn.fileno()
                fds.append(listen_fd)
        if not fds:
            time.sleep(min(timeout, 0.25))
            return
        try:
            readable, _, _ = io_select.select(fds, [], [], max(0.05, timeout))
        except OSError, ValueError:
            time.sleep(0.1)
            return
        if listen_fd is not None and listen_fd in readable:
            try:
                # Drain pending notifications so the fd resets cleanly.
                for _ in self._listen_conn.notifies(timeout=0.0):
                    pass
            except Exception:
                logger.warning("worker.listen.dropped; will reconnect", exc_info=True)
                self._close_listen_connection()

    def _upsert_heartbeat(self, session: Session, *, now: datetime) -> None:
        active = sum(1 for slot in self._slots if slot.busy)
        values = {
            "worker_id": self.worker_id,
            "hostname": self.hostname,
            "pid": self.pid,
            "lanes": self.config.lanes,
            "concurrency": self.config.concurrency,
            "active_jobs": active,
            "scheduler_enabled": self.config.scheduler_enabled,
            "paused": self.config.paused,
            "started_at": self.started_at,
            "heartbeat_at": now,
        }
        dialect = session.get_bind().dialect.name
        if dialect == "postgresql":
            pg_stmt = pg_insert(WorkerHeartbeat).values(**values)
            pg_stmt = pg_stmt.on_conflict_do_update(
                index_elements=["worker_id"],
                set_={
                    "active_jobs": values["active_jobs"],
                    "paused": values["paused"],
                    "heartbeat_at": values["heartbeat_at"],
                },
            )
            session.execute(pg_stmt)
        else:
            sq_stmt = sqlite_insert(WorkerHeartbeat).values(**values)
            sq_stmt = sq_stmt.on_conflict_do_update(
                index_elements=["worker_id"],
                set_={
                    "active_jobs": values["active_jobs"],
                    "paused": values["paused"],
                    "heartbeat_at": values["heartbeat_at"],
                },
            )
            session.execute(sq_stmt)
        session.execute(
            delete(WorkerHeartbeat).where(
                WorkerHeartbeat.heartbeat_at < now - HEARTBEAT_PRUNE_AFTER
            )
        )
        session.commit()

    def _delete_heartbeat(self) -> None:
        with self._session_factory() as session:
            session.execute(
                delete(WorkerHeartbeat).where(WorkerHeartbeat.worker_id == self.worker_id)
            )
            session.commit()

    def _renew_child_leases(self, session: Session, *, now: datetime) -> None:
        new_lease = now + timedelta(seconds=self.config.lease_seconds)
        for slot in self._slots:
            if not slot.busy or slot.job_id is None:
                continue
            updated = session.execute(
                update(WorkerJob)
                .where(
                    WorkerJob.id == slot.job_id,
                    WorkerJob.status == JOB_STATUS_RUNNING,
                    WorkerJob.lease_generation == slot.lease_generation,
                )
                .values(lease_until=new_lease, heartbeat_at=now)
                .returning(WorkerJob.id)
            ).scalar_one_or_none()
            if updated is None:
                logger.error(
                    "worker.lease.lost job_id=%s gen=%d — killing fenced child",
                    slot.job_id,
                    slot.lease_generation,
                )
                if settings.prometheus_metrics_enabled:
                    worker_lost_leases_total.inc()
                session.commit()
                self._kill_and_respawn(slot)
                continue
        session.commit()

    def _apply_outcome(
        self,
        session: Session,
        job_id: uuid.UUID,
        lease_generation: int,
        retry_count: int,
        outcome: dict[str, Any],
        *,
        now: datetime,
    ) -> None:
        status = outcome.get("status")
        error = outcome.get("error")
        if status == "succeeded":
            values: dict[str, Any] = {
                "status": JOB_STATUS_SUCCEEDED,
                "finished_at": now,
                "lease_until": None,
                "worker_id": None,
                "last_error": None,
            }
        elif status == "defer":
            raw_run = outcome.get("run_at")
            next_run = datetime.fromisoformat(raw_run) if raw_run else now + timedelta(seconds=30)
            values = {
                "status": JOB_STATUS_QUEUED,
                "run_at": next_run,
                "lease_until": None,
                "worker_id": None,
                "last_error": error,
            }
        elif status == "retry":
            raw_run = outcome.get("run_at")
            next_run = datetime.fromisoformat(raw_run) if raw_run else now + timedelta(seconds=30)
            values = {
                "status": JOB_STATUS_QUEUED,
                "run_at": next_run,
                "retry_count": retry_count + 1,
                "lease_until": None,
                "worker_id": None,
                "last_error": error,
            }
        else:
            values = {
                "status": JOB_STATUS_FAILED,
                "finished_at": now,
                "lease_until": None,
                "worker_id": None,
                "last_error": error,
            }
        session.execute(
            update(WorkerJob)
            .where(
                WorkerJob.id == job_id,
                WorkerJob.status == JOB_STATUS_RUNNING,
                WorkerJob.lease_generation == lease_generation,
            )
            .values(**values)
        )
        session.commit()

    def _release_or_recover_crashed(
        self,
        session: Session,
        job_id: uuid.UUID,
        lease_generation: int,
        *,
        now: datetime,
        graceful: bool,
        reason: str,
        force_fail: bool = False,
    ) -> None:
        if force_fail:
            values: dict[str, Any] = {
                "status": JOB_STATUS_FAILED,
                "finished_at": now,
                "lease_until": None,
                "worker_id": None,
                "last_error": reason[:MAX_ERROR_CHARS],
            }
        elif graceful:
            values = {
                "status": JOB_STATUS_QUEUED,
                "run_at": now,
                "lease_until": None,
                "worker_id": None,
            }
        else:
            row = session.get(WorkerJob, job_id)
            if row is not None and row.lost_lease_count < self.config.max_lost_leases:
                values = {
                    "status": JOB_STATUS_QUEUED,
                    "run_at": now,
                    "lease_until": None,
                    "worker_id": None,
                    "lost_lease_count": row.lost_lease_count + 1,
                    "last_error": reason[:MAX_ERROR_CHARS],
                }
            else:
                values = {
                    "status": JOB_STATUS_FAILED,
                    "finished_at": now,
                    "lease_until": None,
                    "worker_id": None,
                    "last_error": reason[:MAX_ERROR_CHARS],
                }
            if settings.prometheus_metrics_enabled:
                worker_lost_leases_total.inc()
        session.execute(
            update(WorkerJob)
            .where(
                WorkerJob.id == job_id,
                WorkerJob.status == JOB_STATUS_RUNNING,
                WorkerJob.lease_generation == lease_generation,
            )
            .values(**values)
        )
        session.commit()

    def _poll_children(self, session: Session) -> None:
        now = datetime.now(UTC)
        mono = time.monotonic()
        for slot in self._slots:
            if not slot.busy:
                if not slot.proc.is_alive() and not self._stop_requested:
                    self._kill_and_respawn(slot)
                continue
            assert slot.job_id is not None

            # Check pipe for completed outcome first.
            if slot.conn.poll(0):
                try:
                    outcome = slot.conn.recv()
                except EOFError, OSError:
                    outcome = None
                if outcome is None:
                    self._release_or_recover_crashed(
                        session,
                        slot.job_id,
                        slot.lease_generation,
                        now=now,
                        graceful=False,
                        reason="Worker child exited unexpectedly",
                    )
                    self._kill_and_respawn(slot)
                    continue
                self._apply_outcome(
                    session,
                    slot.job_id,
                    slot.lease_generation,
                    slot.retry_count,
                    outcome,
                    now=now,
                )
                slot.tasks_completed += 1
                slot.clear_job()
                if (
                    self.config.max_tasks_per_child > 0
                    and slot.tasks_completed >= self.config.max_tasks_per_child
                ):
                    with contextlib.suppress(Exception):
                        slot.conn.send({"cmd": "stop"})
                    self._kill_and_respawn(slot)
                continue

            # Detect crashed child (OOM / SIGKILL / SIGSEGV).
            if not slot.proc.is_alive():
                exitcode = slot.proc.exitcode
                logger.error(
                    "worker.child.crashed job_id=%s task=%s exitcode=%s",
                    slot.job_id,
                    slot.task_name,
                    exitcode,
                )
                self._release_or_recover_crashed(
                    session,
                    slot.job_id,
                    slot.lease_generation,
                    now=now,
                    graceful=False,
                    reason=f"Worker child died with exit code {exitcode}",
                )
                self._kill_and_respawn(slot)
                continue

            # Enforce soft and hard deadlines from the supervisor clock.
            elapsed = mono - slot.started_mono
            if slot.time_limit > 0 and elapsed >= slot.time_limit:
                logger.error(
                    "worker.task.hard_timeout job_id=%s task=%s elapsed=%.1fs limit=%ds",
                    slot.job_id,
                    slot.task_name,
                    elapsed,
                    slot.time_limit,
                )
                self._release_or_recover_crashed(
                    session,
                    slot.job_id,
                    slot.lease_generation,
                    now=now,
                    graceful=False,
                    force_fail=True,
                    reason=f"Hard time limit exceeded ({slot.time_limit}s)",
                )
                self._kill_and_respawn(slot)
            elif (
                slot.soft_time_limit > 0
                and elapsed >= slot.soft_time_limit
                and not slot.soft_signal_sent
                and slot.proc.pid is not None
            ):
                slot.soft_signal_sent = True
                logger.warning(
                    "worker.task.soft_timeout job_id=%s task=%s elapsed=%.1fs limit=%ds",
                    slot.job_id,
                    slot.task_name,
                    elapsed,
                    slot.soft_time_limit,
                )
                with contextlib.suppress(ProcessLookupError, OSError):
                    os.kill(slot.proc.pid, signal.SIGUSR1)

    def _allowed_lanes(self) -> tuple[str, ...]:
        if self.config.lanes == "fast":
            return (LANE_FAST,)
        if self.config.lanes == "warehouse":
            return (LANE_WAREHOUSE,)
        return (LANE_FAST, LANE_WAREHOUSE)

    def _dispatch_available(self, session: Session) -> int:
        dispatched = 0
        now = datetime.now(UTC)
        lanes = self._allowed_lanes()
        free_slots = [slot for slot in self._slots if not slot.busy]
        if not free_slots:
            return 0

        if lanes == (LANE_FAST, LANE_WAREHOUSE) and self.config.concurrency >= 2:
            reserved = min(max(0, self.config.fast_reserved), self.config.concurrency - 1)
            max_warehouse_slots = self.config.concurrency - reserved
        else:
            max_warehouse_slots = self.config.concurrency

        for slot in free_slots:
            if self._stop_requested:
                break
            claimed: WorkerJob | None = None
            if LANE_FAST in lanes:
                claimed = claim_next_job(
                    session,
                    worker_id=self.worker_id,
                    lane=LANE_FAST,
                    registered_tasks=self._registered_names,
                    now=now,
                    lease_seconds=self.config.lease_seconds,
                    max_warehouse_per_org=self.config.max_warehouse_per_org,
                )
            if claimed is None and LANE_WAREHOUSE in lanes:
                busy_wh = sum(1 for s in self._slots if s.busy and s.lane == LANE_WAREHOUSE)
                if busy_wh < max_warehouse_slots:
                    claimed = claim_next_job(
                        session,
                        worker_id=self.worker_id,
                        lane=LANE_WAREHOUSE,
                        registered_tasks=self._registered_names,
                        now=now,
                        lease_seconds=self.config.lease_seconds,
                        max_warehouse_per_org=self.config.max_warehouse_per_org,
                    )
            if claimed is None:
                break

            handle = self.tasks[claimed.task_name]
            slot.job_id = claimed.id
            slot.task_name = claimed.task_name
            slot.lane = claimed.lane
            slot.lease_generation = claimed.lease_generation
            slot.retry_count = claimed.retry_count
            slot.max_retries = claimed.max_retries
            slot.started_mono = time.monotonic()
            slot.soft_time_limit = handle.soft_time_limit
            slot.time_limit = handle.time_limit
            slot.soft_signal_sent = False
            try:
                slot.conn.send(
                    {
                        "cmd": "run",
                        "job_id": str(claimed.id),
                        "task_name": claimed.task_name,
                        "args": claimed.args_json,
                        "kwargs": claimed.kwargs_json,
                        "retry_count": claimed.retry_count,
                        "trace_context": claimed.trace_context,
                    }
                )
                dispatched += 1
            except (BrokenPipeError, OSError) as exc:
                self._release_or_recover_crashed(
                    session,
                    claimed.id,
                    claimed.lease_generation,
                    now=now,
                    graceful=True,
                    reason=f"Failed to send job to child: {exc}",
                )
                self._kill_and_respawn(slot)
        return dispatched

    def _shutdown(self) -> None:
        """Stop every child, then release their jobs; an unreachable database is tolerated."""
        deadline = time.monotonic() + max(0.0, self.config.shutdown_grace_seconds)
        unfinished: list[tuple[uuid.UUID, int]] = []
        try:
            while any(slot.busy for slot in self._slots) and time.monotonic() < deadline:
                try:
                    with self._session_factory() as session:
                        self._poll_children(session)
                except SQLAlchemyError as exc:
                    logger.warning("worker.shutdown.poll_failed err=%s", exc)
                    time.sleep(0.5)
                if any(slot.busy for slot in self._slots):
                    time.sleep(0.1)
        finally:
            for slot in self._slots:
                if slot.job_id is not None:
                    unfinished.append((slot.job_id, slot.lease_generation))
                else:
                    with contextlib.suppress(Exception):
                        slot.conn.send({"cmd": "stop"})
                    with contextlib.suppress(Exception):
                        slot.proc.join(timeout=1.0)
                self._kill_and_respawn(slot, respawn=False)
        for job_id, lease_generation in unfinished:
            try:
                with self._session_factory() as session:
                    self._release_or_recover_crashed(
                        session,
                        job_id,
                        lease_generation,
                        now=datetime.now(UTC),
                        graceful=True,
                        reason="Graceful worker shutdown",
                    )
            except SQLAlchemyError as exc:
                # The lease reaper requeues the job once its lease expires.
                logger.warning("worker.shutdown.release_failed job_id=%s err=%s", job_id, exc)
        self._close_listen_connection()
        with contextlib.suppress(Exception):
            self._delete_heartbeat()
        self._engine.dispose()

    def run(self) -> None:
        """Main supervisor loop. Blocks until stopped (or drained in ``--once`` mode)."""
        logger.info(
            "worker.starting id=%s lanes=%s concurrency=%d fast_reserved=%d "
            "max_wh_per_org=%d scheduler=%s paused=%s",
            self.worker_id,
            self.config.lanes,
            self.config.concurrency,
            self.config.fast_reserved,
            self.config.max_warehouse_per_org,
            self.config.scheduler_enabled,
            self.config.paused,
        )

        # Dispose the shared sync engine before any fork.
        dispose_engine()

        with self._session_factory() as session:
            if self.config.scheduler_enabled and not self.config.paused:
                reconcile_schedules(session, self.schedules, now=datetime.now(UTC))
            self._upsert_heartbeat(session, now=datetime.now(UTC))

        if self.config.paused:
            logger.warning("worker.paused WORKER_PAUSED=true — heartbeat only, claiming disabled")
            while not self._stop_requested:
                time.sleep(min(15.0, self.config.heartbeat_seconds))
                if not self._stop_requested:
                    with self._session_factory() as session:
                        self._upsert_heartbeat(session, now=datetime.now(UTC))
            self._delete_heartbeat()
            self._engine.dispose()
            return

        self._slots = [self._spawn_slot(i) for i in range(max(1, self.config.concurrency))]
        self._ensure_listen_connection()

        last_heartbeat = 0.0
        last_schedule = 0.0
        last_reap = 0.0
        last_prune = 0.0
        last_reconcile = 0.0

        try:
            while not self._stop_requested:
                now_mono = time.monotonic()
                now_utc = datetime.now(UTC)

                with self._session_factory() as session:
                    self._poll_children(session)

                    if now_mono - last_heartbeat >= self.config.heartbeat_seconds:
                        self._renew_child_leases(session, now=now_utc)
                        self._upsert_heartbeat(session, now=now_utc)
                        last_heartbeat = now_mono

                    if now_mono - last_reap >= REAP_INTERVAL_SECONDS:
                        reap_expired_leases(
                            session,
                            now=now_utc,
                            max_lost_leases=self.config.max_lost_leases,
                        )
                        last_reap = now_mono

                    if self.config.scheduler_enabled and (
                        now_mono - last_schedule >= SCHEDULE_TICK_SECONDS
                    ):
                        fire_due_schedules(session, self.schedules, now=now_utc)
                        last_schedule = now_mono

                    if now_mono - last_reconcile >= RECONCILE_INTERVAL_SECONDS:
                        reconcile_plan_change_deliveries(session, now=now_utc)
                        last_reconcile = now_mono

                    if now_mono - last_prune >= PRUNE_INTERVAL_SECONDS:
                        prune_finished_jobs(session, now=now_utc)
                        last_prune = now_mono

                    self._dispatch_available(session)

                    if self.config.once and not any(slot.busy for slot in self._slots):
                        break

                self._ensure_listen_connection()
                self._wait_for_events(self.config.poll_seconds)
        finally:
            self._shutdown()


def run_worker(config: SupervisorConfig) -> None:
    configure_worker_runtime()
    check_secret_cipher()
    tasks, schedules = load_worker_registry()
    supervisor = WorkerSupervisor(config, tasks=tasks, schedules=schedules)

    def _on_signal(signum: int, _frame: Any) -> None:
        logger.info("worker.signal signum=%d — shutting down", signum)
        supervisor.request_stop()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    supervisor.run()
