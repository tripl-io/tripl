"""A password reset token remembers who handed it over

An owner's or admin's reset link (``password_reset_links.issue_for_member``)
was checked only when minted, so it outlived its minter's removal or demotion
and the account's promotion: a removed admin could get back in, or an admin
could end up holding an owner's account. ``password_reset_tokens.issued_by_id``
records the minter, and the confirm re-applies the rules to it. NULL for an
emailed link or one printed by ``tripl-admin``, which have no minter to
re-check. Deleting the minter's account deletes the link with it.

Downgrade drops the column; hand-made links are then checked only when minted
again.

Revision ID: c5e7a9b1d3f6
Revises: b3d5f7a9c1e4
Create Date: 2026-12-10 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c5e7a9b1d3f6"
down_revision: str | None = "b3d5f7a9c1e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("password_reset_tokens", sa.Column("issued_by_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "password_reset_tokens_issued_by_id_fkey",
        "password_reset_tokens",
        "users",
        ["issued_by_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "ix_password_reset_tokens_issued_by_id", "password_reset_tokens", ["issued_by_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_password_reset_tokens_issued_by_id", table_name="password_reset_tokens")
    op.drop_constraint(
        "password_reset_tokens_issued_by_id_fkey", "password_reset_tokens", type_="foreignkey"
    )
    op.drop_column("password_reset_tokens", "issued_by_id")
