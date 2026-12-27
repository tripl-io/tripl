"""Add ``scan_jobs.replay_cursor``: what an interrupted replay continues from.

One nullable column without a default: the catalog changes, no row is rewritten,
under a brief ACCESS EXCLUSIVE lock. A replay interrupted by the deploy has no
cursor and starts again from its first chunk. The previous release ignores the
column, so it can keep running over the new schema.

Revision ID: a6d2f8b4c1e3
Revises: d8a3f1e5b2c7
Create Date: 2026-12-27 09:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a6d2f8b4c1e3"
down_revision: str | None = "d8a3f1e5b2c7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("scan_jobs", sa.Column("replay_cursor", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("scan_jobs", "replay_cursor")
