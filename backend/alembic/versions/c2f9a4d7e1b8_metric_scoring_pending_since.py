"""Track metrics whose collected values still await scoring and alert dispatch.

``metric_definitions.scoring_pending_since`` is stamped in the same transaction
that commits newly collected fact/SQL metric values and cleared in the
transaction that scores the metric and queues its alert deliveries. A worker
crash or time limit between storing and scoring leaves the timestamp set, and the
metric's next collection or the periodic sweep finishes that pass.

Additive only: ``NULL`` means nothing is pending, so no backfill is needed.
Downgrade drops the column; any unscored metrics wait for their next collection.

Revision ID: c2f9a4d7e1b8
Revises: b5e7c9a1d3f6
Create Date: 2026-12-29 10:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c2f9a4d7e1b8"
down_revision: str | None = "b5e7c9a1d3f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "metric_definitions",
        sa.Column("scoring_pending_since", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("metric_definitions", "scoring_pending_since")
