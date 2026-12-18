"""Record why and when an incident was reopened

``alert_correlation_states.reopened_at`` / ``reopen_reason`` name the last move
of an incident back to ``open``: a person's Reopen, a new firing after the
incident was closed, a lapsed mute, or an incident verdict being cleared. Before
this the dispatcher flipped a closed incident to open silently when its scope
went quiet, and the inbox could only say "firing again" with nothing behind it.

Both columns are nullable: a row that has never been reopened, and every row
that predates this, carries NULL.

Revision ID: b4d6f8a0c2e5
Revises: a1c73de90bf2
Create Date: 2026-12-18 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b4d6f8a0c2e5"
down_revision: str | None = "a1c73de90bf2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "alert_correlation_states",
        sa.Column("reopened_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "alert_correlation_states",
        sa.Column("reopen_reason", sa.String(length=32), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("alert_correlation_states", "reopen_reason")
    op.drop_column("alert_correlation_states", "reopened_at")
