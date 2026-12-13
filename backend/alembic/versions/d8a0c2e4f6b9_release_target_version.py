"""Release scorecard: the version a branch ships in and the events it merged

``plan_branches.target_version`` is the app version a plan branch is expected
to ship in (free text, matched against the scans' app version values with
tripl.semver). ``plan_branches.scope_event_ids`` holds the main-branch ids of
the events the merge added or changed; NULL means the list is unknown.

The backfill copies ``implementation_tickets.event_ids`` onto branches that
have a ticket; every other branch keeps NULL.

Downgrade drops the index, then both columns.

Revision ID: d8a0c2e4f6b9
Revises: c6e8a0b2d4f7
Create Date: 2026-12-13 15:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d8a0c2e4f6b9"
down_revision: str | None = "c6e8a0b2d4f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("plan_branches", sa.Column("target_version", sa.String(500), nullable=True))
    op.add_column("plan_branches", sa.Column("scope_event_ids", sa.JSON(), nullable=True))
    op.create_index(
        "ix_plan_branch_project_target",
        "plan_branches",
        ["project_id", "target_version"],
    )
    op.execute(
        sa.text(
            "UPDATE plan_branches SET scope_event_ids = "
            "(SELECT t.event_ids FROM implementation_tickets t "
            "WHERE t.branch_id = plan_branches.id) "
            "WHERE EXISTS (SELECT 1 FROM implementation_tickets t "
            "WHERE t.branch_id = plan_branches.id)"
        )
    )


def downgrade() -> None:
    op.drop_index("ix_plan_branch_project_target", table_name="plan_branches")
    op.drop_column("plan_branches", "scope_event_ids")
    op.drop_column("plan_branches", "target_version")
