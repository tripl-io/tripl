"""Pin merge choices to main's value, zone the anomaly settings times, drop duplicate indexes.

* ``plan_branch_merge_resolutions.main_value_hash``: sha256 of main's value the
  choice was made against. Existing rows stay NULL, which never settles a
  merge, so their conflicts are asked again.
* ``project_anomaly_settings.created_at`` / ``updated_at`` become
  ``timestamptz``; the stored values are read as UTC.
* Six indexes go: each repeats a unique constraint or its leading column.

Revision ID: b9d4e6f8a1c3
Revises: a8c3e7f1b2d4
Create Date: 2026-12-25 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b9d4e6f8a1c3"
down_revision: str | None = "a8c3e7f1b2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_REDUNDANT_INDEXES: tuple[tuple[str, str, list[str]], ...] = (
    (
        "ix_project_health_snapshot_project_day",
        "project_health_snapshots",
        ["project_id", "day"],
    ),
    ("ix_plan_branch_project", "plan_branches", ["project_id"]),
    ("ix_duplicate_dismissals_project_id", "duplicate_dismissals", ["project_id"]),
    ("ix_plan_branch_approvals_branch_id", "plan_branch_approvals", ["branch_id"]),
    (
        "ix_plan_branch_merge_resolutions_branch_id",
        "plan_branch_merge_resolutions",
        ["branch_id"],
    ),
    ("ix_plan_branch_reviewers_branch_id", "plan_branch_reviewers", ["branch_id"]),
)


def upgrade() -> None:
    op.add_column(
        "plan_branch_merge_resolutions",
        sa.Column("main_value_hash", sa.String(64), nullable=True),
    )
    for column in ("created_at", "updated_at"):
        op.alter_column(
            "project_anomaly_settings",
            column,
            type_=sa.DateTime(timezone=True),
            existing_type=sa.DateTime(),
            existing_nullable=False,
            existing_server_default=sa.func.now(),
            postgresql_using=f"{column} AT TIME ZONE 'UTC'",
        )
    for name, table, _columns in _REDUNDANT_INDEXES:
        op.drop_index(name, table_name=table)


def downgrade() -> None:
    for name, table, columns in _REDUNDANT_INDEXES:
        op.create_index(name, table, columns)
    for column in ("created_at", "updated_at"):
        op.alter_column(
            "project_anomaly_settings",
            column,
            type_=sa.DateTime(),
            existing_type=sa.DateTime(timezone=True),
            existing_nullable=False,
            existing_server_default=sa.func.now(),
            postgresql_using=f"{column} AT TIME ZONE 'UTC'",
        )
    op.drop_column("plan_branch_merge_resolutions", "main_value_hash")
