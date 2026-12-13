"""Plan change feed: destination opt-in and a record of what was delivered

``alert_destinations.plan_changes_enabled`` is the opt-in for the plan change
feed (a changelog posted when a branch merges). It defaults to false, so every
existing destination starts opted out.

``plan_change_deliveries`` holds one row per (merge revision, destination); its
unique constraint is the idempotency key that keeps a merge's message from
being sent twice to the same destination.

Downgrade drops the table, then the column; any undelivered feed message is
lost.

Revision ID: c6e8a0b2d4f7
Revises: c5e7a9b1d3f6
Create Date: 2026-12-13 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c6e8a0b2d4f7"
down_revision: str | None = "c5e7a9b1d3f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "alert_destinations",
        sa.Column("plan_changes_enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_table(
        "plan_change_deliveries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("revision_id", sa.Uuid(), nullable=False),
        sa.Column("destination_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("changelog", sa.JSON(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["revision_id"], ["plan_revisions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["destination_id"], ["alert_destinations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("revision_id", "destination_id", name="uq_plan_change_delivery_key"),
    )
    op.create_index("ix_plan_change_delivery_project", "plan_change_deliveries", ["project_id"])
    op.create_index(
        "ix_plan_change_delivery_destination", "plan_change_deliveries", ["destination_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_plan_change_delivery_destination", table_name="plan_change_deliveries")
    op.drop_index("ix_plan_change_delivery_project", table_name="plan_change_deliveries")
    op.drop_table("plan_change_deliveries")
    with op.batch_alter_table("alert_destinations") as batch:
        batch.drop_column("plan_changes_enabled")
