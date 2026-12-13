"""users remember when their address was proven

``users.email_verified_at`` is set at creation for every self-hosted account,
whether or not anybody showed they read the address, so it cannot tell a
provider-verified sign-in whether an existing account belongs to whoever owns
the address. ``users.email_proven_at`` records when the address was actually
proven: a provider sign-in, a confirmed verification link, or a confirmed
password reset that reached the address. An account never proven is taken over
clean by the first provider-verified sign-in for its address.

Backfill: every account verified at upgrade time counts as proven, so an
upgrade does not take over the accounts people already use. An account someone
registered with another person's address before the upgrade is not covered.

Downgrade drops the column; the proof is forgotten and only ``email_verified_at``
is left, as before.

Revision ID: e2a4c6f8b0d1
Revises: c7f9a1b3d5e8
Create Date: 2026-12-13 18:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e2a4c6f8b0d1"
down_revision: str | None = "c7f9a1b3d5e8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("email_proven_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        "UPDATE users SET email_proven_at = email_verified_at WHERE email_verified_at IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_column("users", "email_proven_at")
