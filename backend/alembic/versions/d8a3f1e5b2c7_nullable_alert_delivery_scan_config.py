"""Allow NULL ``scan_config_id`` on ``alert_deliveries`` for project-wide alerts.

``DROP NOT NULL`` changes only the catalog, with no table rewrite or backfill,
but requires a brief ACCESS EXCLUSIVE lock. Deploy order: stop the API and
workers, run this migration, then start the new processes.

Downgrading deletes every ``alert_deliveries`` row with ``scan_config_id IS NULL``
(and its cascaded items) before restoring ``NOT NULL`` — take a backup first.

Revision ID: d8a3f1e5b2c7
Revises: c4e8a2f6d1b9
Create Date: 2026-12-27 04:45:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d8a3f1e5b2c7"
down_revision: str | None = "c4e8a2f6d1b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "alert_deliveries",
        "scan_config_id",
        existing_type=sa.Uuid(),
        nullable=True,
    )


def downgrade() -> None:
    # The previous release cannot hold a delivery without a scan.
    op.execute("DELETE FROM alert_deliveries WHERE scan_config_id IS NULL")
    op.alter_column(
        "alert_deliveries",
        "scan_config_id",
        existing_type=sa.Uuid(),
        nullable=False,
    )
