"""Add PostgreSQL worker queue, schedule, and heartbeat tables.

Replaces Celery + RabbitMQ with ``worker_jobs``, ``worker_schedules``, and
``worker_heartbeats``. On PostgreSQL, also installs the ``LISTEN/NOTIFY``
trigger on ``worker_jobs`` so idle supervisors wake immediately on enqueue.

``worker_jobs.organization_id`` intentionally has NO foreign key so
``purge_organization`` can delete the organization row while running.
``scan_jobs.celery_task_id`` is kept untouched to store the new job UUID string.

Revision ID: d4f8b2c9e1a3
Revises: b4d6f8a0c2e5
Create Date: 2026-12-24 16:40:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d4f8b2c9e1a3"
down_revision: str | None = "b4d6f8a0c2e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON_TYPE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "worker_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("task_name", sa.String(length=200), nullable=False),
        sa.Column("lane", sa.String(length=32), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=True),
        sa.Column("args_json", _JSON_TYPE, nullable=False),
        sa.Column("kwargs_json", _JSON_TYPE, nullable=False),
        sa.Column("trace_context", _JSON_TYPE, nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("schedule_id", sa.String(length=120), nullable=True),
        sa.Column("dedup_key", sa.String(length=200), nullable=True),
        sa.Column("worker_id", sa.String(length=120), nullable=True),
        sa.Column("lease_generation", sa.Integer(), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("max_retries", sa.Integer(), nullable=False),
        sa.Column("lost_lease_count", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_worker_jobs_ready",
        "worker_jobs",
        ["lane", "run_at", "created_at"],
        postgresql_where=sa.text("status = 'queued'"),
        sqlite_where=sa.text("status = 'queued'"),
    )
    op.create_index(
        "ix_worker_jobs_running_lease",
        "worker_jobs",
        ["lease_until"],
        postgresql_where=sa.text("status = 'running'"),
        sqlite_where=sa.text("status = 'running'"),
    )
    op.create_index(
        "ix_worker_jobs_running_org",
        "worker_jobs",
        ["organization_id"],
        postgresql_where=sa.text(
            "status = 'running' AND lane = 'warehouse' AND organization_id IS NOT NULL"
        ),
        sqlite_where=sa.text(
            "status = 'running' AND lane = 'warehouse' AND organization_id IS NOT NULL"
        ),
    )
    op.create_index(
        "uq_worker_jobs_active_dedup",
        "worker_jobs",
        ["dedup_key"],
        unique=True,
        postgresql_where=sa.text("dedup_key IS NOT NULL AND status IN ('queued', 'running')"),
        sqlite_where=sa.text("dedup_key IS NOT NULL AND status IN ('queued', 'running')"),
    )
    op.create_index(
        "ix_worker_jobs_finished_prune",
        "worker_jobs",
        ["finished_at"],
        postgresql_where=sa.text("status IN ('succeeded', 'failed', 'cancelled')"),
        sqlite_where=sa.text("status IN ('succeeded', 'failed', 'cancelled')"),
    )

    op.create_table(
        "worker_schedules",
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("task_name", sa.String(length=200), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("name"),
    )

    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_id", sa.String(length=120), nullable=False),
        sa.Column("hostname", sa.String(length=200), nullable=False),
        sa.Column("pid", sa.Integer(), nullable=False),
        sa.Column("lanes", sa.String(length=64), nullable=False),
        sa.Column("concurrency", sa.Integer(), nullable=False),
        sa.Column("active_jobs", sa.Integer(), nullable=False),
        sa.Column("scheduler_enabled", sa.Boolean(), nullable=False),
        sa.Column("paused", sa.Boolean(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("worker_id"),
    )

    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            """
            CREATE OR REPLACE FUNCTION tripl_notify_worker_jobs()
            RETURNS trigger AS $$
            BEGIN
                PERFORM pg_notify('tripl_worker_jobs', NEW.lane);
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
        op.execute(
            """
            CREATE TRIGGER trg_worker_jobs_notify
            AFTER INSERT OR UPDATE OF status, run_at ON worker_jobs
            FOR EACH ROW
            WHEN (NEW.status = 'queued')
            EXECUTE FUNCTION tripl_notify_worker_jobs();
            """
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_worker_jobs_notify ON worker_jobs;")
        op.execute("DROP FUNCTION IF EXISTS tripl_notify_worker_jobs();")
    op.drop_table("worker_heartbeats")
    op.drop_table("worker_schedules")
    op.drop_index("ix_worker_jobs_finished_prune", table_name="worker_jobs")
    op.drop_index("uq_worker_jobs_active_dedup", table_name="worker_jobs")
    op.drop_index("ix_worker_jobs_running_org", table_name="worker_jobs")
    op.drop_index("ix_worker_jobs_running_lease", table_name="worker_jobs")
    op.drop_index("ix_worker_jobs_ready", table_name="worker_jobs")
    op.drop_table("worker_jobs")
