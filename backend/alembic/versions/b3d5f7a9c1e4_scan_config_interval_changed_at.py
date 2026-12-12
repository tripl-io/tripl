"""A scan config remembers when its interval last changed

Editing a scan's interval purges no stored bucket, and ``event_metrics`` has no
interval column, so the old grid's rows stayed in the anomaly detector's
history: after a 1h -> 1d edit the baseline was built from one-hour counts and
every full-day bucket scored as a spike for about four weeks.
``scan_configs.interval_changed_at`` records the edit; the detector starts its
history there. Nullable, NULL meaning "never changed", so existing rows need no
backfill.

Downgrade drops the column; the detector then reads the whole history again.

Revision ID: b3d5f7a9c1e4
Revises: a8c0e2f4b6d9
Create Date: 2026-12-09 18:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b3d5f7a9c1e4"
down_revision: str | None = "a8c0e2f4b6d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "scan_configs",
        sa.Column("interval_changed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("scan_configs", "interval_changed_at")
