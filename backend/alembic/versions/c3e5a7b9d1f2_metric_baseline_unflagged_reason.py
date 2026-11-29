"""metric_baselines.unflagged_reason: why a bucket outside its band was not flagged

The detector now recognises a sparse, bursty count series from its own history
and does not flag the empty buckets and bursts that history calls ordinary.
Such a bucket sits outside its band without an anomaly row, so its baseline
row says why: ``sparse_low`` or ``usual_burst``. NULL on every other bucket,
including every row written before this revision.

Downgrade drops the column.

Revision ID: c3e5a7b9d1f2
Revises: b2d4f6a8c0e5
Create Date: 2026-11-28 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c3e5a7b9d1f2"
down_revision: str | None = "b2d4f6a8c0e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "metric_baselines",
        sa.Column("unflagged_reason", sa.String(32), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("metric_baselines", "unflagged_reason")
