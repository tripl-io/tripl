"""Add credential_epoch to users, user_sessions, and api_keys.

Invalidates sessions and API keys minted with a stale epoch after an account
takeover (``oidc.accounts.reclaim``) or password reset, closing the race where
an already-authenticated request creates a new credential after the reset
committed.

Revision ID: a8c3e7f1b2d4
Revises: d4f8b2c9e1a3
Create Date: 2026-12-24 22:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a8c3e7f1b2d4"
down_revision: str | None = "d4f8b2c9e1a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("credential_epoch", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "user_sessions",
        sa.Column("credential_epoch", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "api_keys",
        sa.Column("credential_epoch", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("api_keys", "credential_epoch")
    op.drop_column("user_sessions", "credential_epoch")
    op.drop_column("users", "credential_epoch")
