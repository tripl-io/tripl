"""Drop two unread columns, stale metric alert states and the single row_filter key.

* ``worker_jobs.max_retries`` and ``scan_configs.app_version_keep_releases``:
  no code reads either. Processes on the previous release still name both
  columns, so they must be stopped before this runs.
* ``alert_rule_states`` rows of a metric scope that carry a scan: a metric's
  state has no scan, so nothing would ever close them.
* ``metric_definitions.config`` of a fact metric: the ``row_filter`` name joins
  the ``row_filters`` list, at the top level and inside each ratio operand.

Revision ID: c4e8a2f6d1b9
Revises: b9d4e6f8a1c3
Create Date: 2026-12-25 18:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4e8a2f6d1b9"
down_revision: str | None = "b9d4e6f8a1c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_metric_definitions = sa.table(
    "metric_definitions",
    sa.column("id", sa.Uuid()),
    sa.column("kind", sa.String()),
    sa.column("config", sa.JSON()),
)


def _fold_operand(operand: dict[str, object]) -> dict[str, object]:
    folded = dict(operand)
    if "row_filter" not in folded:
        return folded
    name = folded.pop("row_filter")
    if isinstance(name, str) and name:
        stored = folded.get("row_filters")
        names = list(stored) if isinstance(stored, list) else []
        if name not in names:
            names.append(name)
        folded["row_filters"] = names
    return folded


def _fold_config(config: dict[str, object]) -> dict[str, object]:
    folded = _fold_operand(config)
    for side in ("numerator", "denominator"):
        operand = folded.get(side)
        if isinstance(operand, dict):
            folded[side] = _fold_operand(operand)
    return folded


def upgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(
        sa.select(_metric_definitions.c.id, _metric_definitions.c.config).where(
            sa.cast(_metric_definitions.c.kind, sa.String()) == "fact"
        )
    ).all()
    for row in rows:
        if not isinstance(row.config, dict):
            continue
        folded = _fold_config(row.config)
        if folded != row.config:
            bind.execute(
                _metric_definitions.update()
                .where(_metric_definitions.c.id == row.id)
                .values(config=folded)
            )

    op.execute(
        "DELETE FROM alert_rule_states WHERE scope_type = 'metric' AND scan_config_id IS NOT NULL"
    )
    op.drop_column("worker_jobs", "max_retries")
    op.drop_column("scan_configs", "app_version_keep_releases")


def downgrade() -> None:
    # The deleted states and the folded key are not restored: the previous
    # release reads ``row_filters`` as well.
    op.add_column(
        "scan_configs",
        sa.Column("app_version_keep_releases", sa.Integer(), nullable=True),
    )
    op.add_column(
        "worker_jobs",
        sa.Column("max_retries", sa.Integer(), nullable=False, server_default="0"),
    )
    # The default only fills the existing rows; the column has none of its own.
    op.alter_column("worker_jobs", "max_retries", server_default=None)
