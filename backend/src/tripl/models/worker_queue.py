"""PostgreSQL-backed worker queue, schedule, and heartbeat models.

Portable across PostgreSQL (production, concurrency tests) and SQLite (unit
test suite) using ``JSONB().with_variant(JSON(), "sqlite")`` and paired
``postgresql_where`` / ``sqlite_where`` partial indexes.

``WorkerJob.organization_id`` intentionally has NO foreign key constraint so
``purge_organization`` can delete the organization row while its own purge job
is running without cascading away or blocking on itself.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base

_JSON_TYPE = JSONB().with_variant(JSON(), "sqlite")

JOB_STATUS_QUEUED = "queued"
JOB_STATUS_RUNNING = "running"
JOB_STATUS_SUCCEEDED = "succeeded"
JOB_STATUS_FAILED = "failed"
JOB_STATUS_CANCELLED = "cancelled"

LANE_FAST = "fast"
LANE_WAREHOUSE = "warehouse"


def _utcnow() -> datetime:
    return datetime.now(UTC)


class WorkerJob(Base):
    """One queued, running, or recently finished background job."""

    __tablename__ = "worker_jobs"
    __table_args__ = (
        Index(
            "ix_worker_jobs_ready",
            "lane",
            "run_at",
            "created_at",
            postgresql_where=text("status = 'queued'"),
            sqlite_where=text("status = 'queued'"),
        ),
        Index(
            "ix_worker_jobs_running_lease",
            "lease_until",
            postgresql_where=text("status = 'running'"),
            sqlite_where=text("status = 'running'"),
        ),
        Index(
            "ix_worker_jobs_running_org",
            "organization_id",
            postgresql_where=text(
                "status = 'running' AND lane = 'warehouse' AND organization_id IS NOT NULL"
            ),
            sqlite_where=text(
                "status = 'running' AND lane = 'warehouse' AND organization_id IS NOT NULL"
            ),
        ),
        Index(
            "uq_worker_jobs_active_dedup",
            "dedup_key",
            unique=True,
            postgresql_where=text("dedup_key IS NOT NULL AND status IN ('queued', 'running')"),
            sqlite_where=text("dedup_key IS NOT NULL AND status IN ('queued', 'running')"),
        ),
        Index(
            "ix_worker_jobs_finished_prune",
            "finished_at",
            postgresql_where=text("status IN ('succeeded', 'failed', 'cancelled')"),
            sqlite_where=text("status IN ('succeeded', 'failed', 'cancelled')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    task_name: Mapped[str] = mapped_column(String(200), nullable=False)
    lane: Mapped[str] = mapped_column(String(32), nullable=False, default=LANE_FAST)
    organization_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    args_json: Mapped[list[Any]] = mapped_column(_JSON_TYPE, nullable=False, default=list)
    kwargs_json: Mapped[dict[str, Any]] = mapped_column(_JSON_TYPE, nullable=False, default=dict)
    trace_context: Mapped[dict[str, str] | None] = mapped_column(_JSON_TYPE, nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default=JOB_STATUS_QUEUED)
    run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    schedule_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    dedup_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    lease_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lost_lease_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkerScheduleRow(Base):
    """Persistent cursor for a periodic schedule entry owned by DB-leased schedulers."""

    __tablename__ = "worker_schedules"

    name: Mapped[str] = mapped_column(String(120), primary_key=True)
    task_name: Mapped[str] = mapped_column(String(200), nullable=False)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class WorkerHeartbeat(Base):
    """Liveness row updated periodically by each running worker supervisor."""

    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    hostname: Mapped[str] = mapped_column(String(200), nullable=False)
    pid: Mapped[int] = mapped_column(Integer, nullable=False)
    lanes: Mapped[str] = mapped_column(String(64), nullable=False)
    concurrency: Mapped[int] = mapped_column(Integer, nullable=False)
    active_jobs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    scheduler_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
