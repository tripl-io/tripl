"""Delete value drifts that only a mixed column sample raised.

Column- and config-wide samples used to be compared with one event's own list, so an
event got a drift for a value another event sends. No scan raises such a row any
more, and none deletes it either: a scan deletes a row only when the event's own
list allows its values.

``variable_values`` tells the rows apart: it holds what such a sample showed, and
values read for one event alone are not stored there. Triaged and noted rows stay.

Revision ID: b5e7c9a1d3f6
Revises: f4c8b2e6a1d9
Create Date: 2026-12-27 12:00:00.000000

"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b5e7c9a1d3f6"
down_revision: str | None = "f4c8b2e6a1d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_drifts = sa.table(
    "variable_value_drifts",
    sa.column("id", sa.Uuid()),
    sa.column("variable_id", sa.Uuid()),
    sa.column("event_id", sa.Uuid()),
    sa.column("observed_values", sa.JSON()),
    sa.column("status", sa.String()),
    sa.column("resolution_note", sa.Text()),
)
_variables = sa.table(
    "variables", sa.column("id", sa.Uuid()), sa.column("allowed_values", sa.JSON())
)
_overrides = sa.table(
    "variable_event_value_overrides",
    sa.column("variable_id", sa.Uuid()),
    sa.column("values", sa.JSON()),
)
_samples = sa.table(
    "variable_values",
    sa.column("variable_id", sa.Uuid()),
    sa.column("event_id", sa.Uuid()),
    sa.column("values", sa.JSON()),
)


def upgrade() -> None:
    bind = op.get_bind()
    has_override = sa.exists().where(
        _overrides.c.variable_id == _drifts.c.variable_id,
        # A JSON null is a property entry without a list of its own.
        sa.cast(_overrides.c["values"], sa.Text()) != "null",
    )
    rows = bind.execute(
        sa.select(
            _drifts.c.id,
            _drifts.c.variable_id,
            _drifts.c.event_id,
            _drifts.c.observed_values,
            _variables.c.allowed_values,
        )
        .join_from(_drifts, _variables, _variables.c.id == _drifts.c.variable_id)
        .where(
            sa.cast(_drifts.c.status, sa.String()) == "open",
            _drifts.c.resolution_note.is_(None),
            has_override,
        )
    ).all()

    documented: dict[uuid.UUID, set[str]] = defaultdict(set)
    sampled: dict[tuple[uuid.UUID, uuid.UUID], set[str]] = defaultdict(set)
    for variable_id in {row.variable_id for row in rows}:
        for (values,) in bind.execute(
            sa.select(_overrides.c["values"]).where(_overrides.c.variable_id == variable_id)
        ):
            documented[variable_id].update(values or [])
        for event_id, values in bind.execute(
            sa.select(_samples.c.event_id, _samples.c["values"]).where(
                _samples.c.variable_id == variable_id
            )
        ):
            sampled[(variable_id, event_id)].update(values or [])

    for row in rows:
        observed = set(row.observed_values or [])
        from_sample = observed <= sampled[(row.variable_id, row.event_id)]
        # Without a global list a mixed sample has nothing to be compared with.
        explained = not row.allowed_values or observed <= (
            set(row.allowed_values) | documented[row.variable_id]
        )
        if from_sample and explained:
            bind.execute(sa.delete(_drifts).where(_drifts.c.id == row.id))


def downgrade() -> None:
    # The deleted rows are not restored: the previous release finds them again.
    pass
