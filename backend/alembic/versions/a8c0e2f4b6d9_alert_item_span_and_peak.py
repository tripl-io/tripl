"""A digest line keeps its incident's span and peak, not only its latest bucket

The digest buffer is one row per scope and direction, and each collection
overwrote that row's bucket and numbers with the newest ones. A 14:00–16:00
spike therefore shipped as "16:00" with the 16:00 reading, and two separate
spikes of one scope in one window shipped as the later one alone.

* ``alert_pending_items`` gains the incident's shape inside the window:
  ``run_started_at`` (first bucket of the latest unbroken run), ``peak_bucket``
  / ``peak_actual_count`` / ``peak_expected_count`` / ``peak_score`` (the
  bucket that moved most in the row's direction, and its ranking key), and
  ``anomalous_bucket_count`` / ``episode_count`` (NOT NULL, default 1).
* ``alert_delivery_items`` gains the snapshot a digest line is rendered and
  served from: ``span_from``, ``span_to``, ``anomalous_buckets``, ``episodes``.
  All nullable: an immediate delivery carries one bucket and leaves them NULL,
  and so does every row written before this revision.

Rows already buffered are backfilled as one-bucket incidents — their latest
reading is the only one they kept — so the next collection extends them rather
than starting from nothing. ``peak_score`` is the relative move ``|actual -
expected| / |expected|``, or ``-1 / (1 + |actual - expected|)`` without a
baseline (``dispatch._peak_score``); a drift row gets a score too, which is
harmless because the buffer replaces a drift's peak on every reading anyway.

Downgrade drops the columns. A row buffered across the downgrade keeps its
latest bucket and numbers, which is exactly what the older code reads.

Revision ID: a8c0e2f4b6d9
Revises: e7a9c1d3f5b8
Create Date: 2026-12-09 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a8c0e2f4b6d9"
down_revision: str | None = "e7a9c1d3f5b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "alert_pending_items",
        sa.Column("run_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "alert_pending_items",
        sa.Column("peak_bucket", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "alert_pending_items",
        sa.Column("peak_actual_count", sa.Float(), nullable=True),
    )
    op.add_column(
        "alert_pending_items",
        sa.Column("peak_expected_count", sa.Float(), nullable=True),
    )
    op.add_column(
        "alert_pending_items",
        sa.Column("peak_score", sa.Float(), nullable=True),
    )
    op.add_column(
        "alert_pending_items",
        sa.Column("anomalous_bucket_count", sa.Integer(), server_default="1", nullable=False),
    )
    op.add_column(
        "alert_pending_items",
        sa.Column("episode_count", sa.Integer(), server_default="1", nullable=False),
    )
    op.execute(
        """
        UPDATE alert_pending_items
        SET run_started_at = bucket,
            peak_bucket = bucket,
            peak_actual_count = actual_count,
            peak_expected_count = expected_count,
            peak_score = CASE
                WHEN expected_count <> 0
                    THEN abs(actual_count - expected_count) / abs(expected_count)
                ELSE -1.0 / (1.0 + abs(actual_count - expected_count))
            END
        """
    )

    op.add_column(
        "alert_delivery_items",
        sa.Column("span_from", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "alert_delivery_items",
        sa.Column("span_to", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "alert_delivery_items",
        sa.Column("anomalous_buckets", sa.Integer(), nullable=True),
    )
    op.add_column(
        "alert_delivery_items",
        sa.Column("episodes", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("alert_delivery_items", "episodes")
    op.drop_column("alert_delivery_items", "anomalous_buckets")
    op.drop_column("alert_delivery_items", "span_to")
    op.drop_column("alert_delivery_items", "span_from")
    op.drop_column("alert_pending_items", "episode_count")
    op.drop_column("alert_pending_items", "anomalous_bucket_count")
    op.drop_column("alert_pending_items", "peak_score")
    op.drop_column("alert_pending_items", "peak_expected_count")
    op.drop_column("alert_pending_items", "peak_actual_count")
    op.drop_column("alert_pending_items", "peak_bucket")
    op.drop_column("alert_pending_items", "run_started_at")
