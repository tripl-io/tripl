"""Fold any operator ``key='ai'`` settings row into ``key='service'`` and delete it.

All runtime settings overrides live in the single ``service`` document per
scope. When an operator ``key='ai'`` row exists, its entries are copied into the
operator ``key='service'`` row with keys already present in ``service`` winning,
and the ``ai`` row is removed.

Revision ID: e9b2d4f6a8c1
Revises: d6a1e8c3f5b2
Create Date: 2026-12-29 19:30:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e9b2d4f6a8c1"
down_revision: str | None = "d6a1e8c3f5b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_app_settings = sa.table(
    "app_settings",
    sa.column("id", sa.Uuid()),
    sa.column("key", sa.String()),
    sa.column("value", sa.JSON()),
    sa.column("organization_id", sa.Uuid()),
)


def upgrade() -> None:
    bind = op.get_bind()
    legacy_row = bind.execute(
        sa.select(_app_settings.c.id, _app_settings.c.value).where(
            _app_settings.c.key == "ai",
            _app_settings.c.organization_id.is_(None),
        )
    ).one_or_none()
    if legacy_row is None:
        return

    legacy_values = dict(legacy_row.value) if isinstance(legacy_row.value, dict) else {}
    service_row = bind.execute(
        sa.select(_app_settings.c.id, _app_settings.c.value).where(
            _app_settings.c.key == "service",
            _app_settings.c.organization_id.is_(None),
        )
    ).one_or_none()

    if service_row is not None:
        service_values = dict(service_row.value) if isinstance(service_row.value, dict) else {}
        merged = {**legacy_values, **service_values}
        if merged != service_values or not isinstance(service_row.value, dict):
            bind.execute(
                sa.update(_app_settings)
                .where(_app_settings.c.id == service_row.id)
                .values(value=merged)
            )
        bind.execute(sa.delete(_app_settings).where(_app_settings.c.id == legacy_row.id))
        return

    if legacy_values:
        bind.execute(
            sa.update(_app_settings)
            .where(_app_settings.c.id == legacy_row.id)
            .values(key="service", value=legacy_values)
        )
        return

    bind.execute(sa.delete(_app_settings).where(_app_settings.c.id == legacy_row.id))


def downgrade() -> None:
    # Keys merged into 'service' cannot be told apart from overrides saved directly there.
    pass
