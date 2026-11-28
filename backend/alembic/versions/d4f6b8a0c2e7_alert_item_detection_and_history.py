"""Alert delivery items keep their detection time and incident history

* ``alert_delivery_items.detected_at``: when the collection that produced the
  delivered numbers scored them. Anomaly rows are rewritten on every
  collection, so this is the only record of when a delivered verdict was
  reached once a re-score has changed it.
* ``alert_delivery_items.group_prior_deliveries`` /
  ``group_first_delivered_at``: how many earlier sent deliveries carried the
  item's incident, and when the first went out, as of the moment the item was
  minted. The digest marks a recurring incident from them.

All three are nullable and left NULL on existing rows: nothing can recover a
detection time that was never recorded, and a NULL history renders no mark.
Downgrade drops the columns.

Revision ID: d4f6b8a0c2e7
Revises: b2d4f6a8c0e5
Create Date: 2026-11-28 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4f6b8a0c2e7"
down_revision: str | None = "b2d4f6a8c0e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "alert_delivery_items",
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "alert_delivery_items",
        sa.Column("group_prior_deliveries", sa.Integer(), nullable=True),
    )
    op.add_column(
        "alert_delivery_items",
        sa.Column("group_first_delivered_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("alert_delivery_items", "group_first_delivered_at")
    op.drop_column("alert_delivery_items", "group_prior_deliveries")
    op.drop_column("alert_delivery_items", "detected_at")
