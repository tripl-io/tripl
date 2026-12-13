"""anomaly settings dry run jobs

``anomaly_settings_dry_run_jobs`` holds one "what would these detector settings
change?" pass: the draft and saved settings it compared, its progress, and the
differing signals. Rows are short-lived; the scan preview retention prunes them.

Downgrade drops the table; a preview in flight is lost, nothing else.

Revision ID: c7f9a1b3d5e8
Revises: d8a0c2e4f6b9
Create Date: 2026-12-13 15:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7f9a1b3d5e8"
down_revision: str | None = "d8a0c2e4f6b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "anomaly_settings_dry_run_jobs",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        sa.Column("ignore_overrides", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("weeks", sa.Integer(), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("saved_settings", sa.JSON(), nullable=False),
        sa.Column("draft_settings", sa.JSON(), nullable=False),
        sa.Column("overrides_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("scopes_total", sa.Integer(), server_default="0", nullable=False),
        sa.Column("scopes_done", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result_summary", sa.JSON(), nullable=True),
        sa.Column("signals", sa.JSON(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_anomaly_dry_run_job_project", "anomaly_settings_dry_run_jobs", ["project_id"]
    )
    op.create_index(
        "ix_anomaly_dry_run_job_status_created",
        "anomaly_settings_dry_run_jobs",
        ["status", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("anomaly_settings_dry_run_jobs")
