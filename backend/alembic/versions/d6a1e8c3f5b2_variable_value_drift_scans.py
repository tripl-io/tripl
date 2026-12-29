"""Replace ``variable_value_drifts.scan_config_id`` with ``variable_value_drift_scans``.

Two scans observing the same value drift now each record ownership, and the values
they saw, in ``variable_value_drift_scans`` instead of overwriting one column. Value-drift
alert state and digest buffer rows move into the project-global
(``scan_config_id IS NULL``) partition so one drift produces one alert
regardless of how many scans see it.

An incident id hashes that partition, so the ids of value-drift incidents change
with it: Inbox decisions, deliveries, held digest lines and owner notifications
move to the new id. PagerDuty keeps an open page under the key it was sent with,
so such a delivery keeps its old id, its page is resolved by a queued job, and
the drift may page again under the new id. A downgrade does not restore the old
ids: Inbox decisions on value drifts have to be made again.

Only core tables move. An extension that stores incident ids in its own tables has to
move them itself: until then, what it keeps under an old id no longer follows the Inbox
decision made on the new one.

Deploy order: stop the API and workers before running this migration because it
drops ``variable_value_drifts.scan_config_id``, which the previous release reads.

Revision ID: d6a1e8c3f5b2
Revises: c2f9a4d7e1b8
Create Date: 2026-12-29 10:30:00.000000

"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d6a1e8c3f5b2"
down_revision: str | None = "c2f9a4d7e1b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# The incident id as ``rule_state_closing.correlation_group_id`` computes it for a
# project-global scope, frozen here because the ids written must never move again.
_CORRELATION_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "tripl-alert-correlation")

_json = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
_deliveries = sa.table(
    "alert_deliveries",
    sa.column("id", sa.Uuid()),
    sa.column("project_id", sa.Uuid()),
    sa.column("rule_id", sa.Uuid()),
    sa.column("payload_snapshot", sa.JSON()),
)
_items = sa.table(
    "alert_delivery_items",
    sa.column("id", sa.Uuid()),
    sa.column("delivery_id", sa.Uuid()),
    sa.column("scope_type", sa.String()),
    sa.column("scope_ref", sa.String()),
    sa.column("direction", sa.String()),
    sa.column("details_path", sa.String()),
    sa.column("correlation_group_id", sa.Uuid()),
)
_pending = sa.table(
    "alert_pending_items",
    sa.column("id", sa.Uuid()),
    sa.column("rule_id", sa.Uuid()),
    sa.column("scope_type", sa.String()),
    sa.column("scope_ref", sa.String()),
    sa.column("direction", sa.String()),
    sa.column("correlation_group_id", sa.Uuid()),
)
_rule_states = sa.table(
    "alert_rule_states",
    sa.column("rule_id", sa.Uuid()),
    sa.column("scope_type", sa.String()),
    sa.column("scope_ref", sa.String()),
    sa.column("last_notified_at", sa.DateTime(timezone=True)),
)
_decisions = sa.table(
    "alert_correlation_states",
    sa.column("id", sa.Uuid()),
    sa.column("project_id", sa.Uuid()),
    sa.column("correlation_group_id", sa.Uuid()),
    sa.column(
        "status",
        sa.Enum(
            "open",
            "acknowledged",
            "resolved",
            "false_positive",
            "muted",
            name="alert_inbox_status",
        ),
    ),
    sa.column("muted_until", sa.DateTime(timezone=True)),
    sa.column("acted_at", sa.DateTime(timezone=True)),
)
_owner_notifications = sa.table(
    "alert_owner_notifications",
    sa.column("correlation_group_id", sa.Uuid()),
    sa.column("target_key", sa.String()),
)
_summaries = sa.table("incident_summaries", sa.column("correlation_group_id", sa.Uuid()))
_projects = sa.table(
    "projects", sa.column("id", sa.Uuid()), sa.column("organization_id", sa.Uuid())
)
_jobs = sa.table(
    "worker_jobs",
    sa.column("id", sa.Uuid()),
    sa.column("task_name", sa.String()),
    sa.column("lane", sa.String()),
    sa.column("organization_id", sa.Uuid()),
    sa.column("args_json", _json),
    sa.column("kwargs_json", _json),
    sa.column("status", sa.String()),
    sa.column("run_at", sa.DateTime(timezone=True)),
    sa.column("lease_generation", sa.Integer()),
    sa.column("retry_count", sa.Integer()),
    sa.column("lost_lease_count", sa.Integer()),
)


def _project_global_group_id(rule_id: uuid.UUID, scope_ref: str, direction: str) -> uuid.UUID:
    return uuid.uuid5(
        _CORRELATION_NAMESPACE,
        f"project-global:{rule_id}:variable_value_drift:{scope_ref}:{direction}",
    )


def _utc(value: datetime | None, default: datetime) -> datetime:
    if value is None:
        return default
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _has_open_page(snapshot: object, group_id: uuid.UUID) -> bool:
    """Whether the delivery triggered a PagerDuty page for this incident and never closed it."""
    if not isinstance(snapshot, dict):
        return False
    key = f"tripl-{group_id}"
    return key in (snapshot.get("pagerduty_dedup_keys") or []) and key not in (
        snapshot.get("pagerduty_resolved_keys") or []
    )


def _is_value_drift(table: sa.TableClause) -> sa.ColumnElement[bool]:
    # ``scope_type`` is a native enum, which does not compare with a bound string.
    return sa.cast(table.c.scope_type, sa.String()) == "variable_value_drift"


def _move_decisions(
    bind: sa.Connection, new_id_by_old: Mapping[uuid.UUID, uuid.UUID], now: datetime
) -> None:
    """Move Inbox decisions to the new ids; where scans disagreed the strongest one stays."""
    never = datetime.min.replace(tzinfo=UTC)
    forever = datetime.max.replace(tzinfo=UTC)

    def strength(row: Any) -> tuple[bool, bool, datetime, datetime]:
        muted = row.status == "muted"
        until = _utc(row.muted_until, forever) if muted else never
        lapsed = muted and until <= now
        return (row.status != "open" and not lapsed, muted, until, _utc(row.acted_at, never))

    new_ids = set(new_id_by_old.values())
    by_new_id: dict[uuid.UUID, list[Any]] = defaultdict(list)
    for row in bind.execute(sa.select(_decisions)).all():
        group_id = row.correlation_group_id
        # A downgrade leaves decisions under the new id, so a second upgrade meets both.
        new_id = group_id if group_id in new_ids else new_id_by_old.get(group_id)
        if new_id is not None:
            by_new_id[new_id].append(row)
    for new_id, rows in by_new_id.items():
        strongest = max(rows, key=strength)
        for row in rows:
            if row.id != strongest.id:
                bind.execute(sa.delete(_decisions).where(_decisions.c.id == row.id))
        bind.execute(
            sa.update(_decisions)
            .where(_decisions.c.id == strongest.id)
            .values(correlation_group_id=new_id)
        )


def _close_old_pages(
    bind: sa.Connection,
    paged: Mapping[uuid.UUID, tuple[uuid.UUID, uuid.UUID, str]],
    now: datetime,
) -> None:
    """Resolve pages held under an old key and let their drifts page again.

    ``paged`` maps an old incident id to its ``(project, rule, scope_ref)``.
    """
    ids_by_project: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for old_id, (project_id, rule_id, scope_ref) in paged.items():
        ids_by_project[project_id].append(old_id)
        bind.execute(
            sa.insert(_decisions).values(
                id=uuid.uuid4(),
                project_id=project_id,
                correlation_group_id=old_id,
                status="resolved",
                acted_at=now,
            )
        )
        # With a cooldown left running the drift would stay without a page.
        bind.execute(
            sa.update(_rule_states)
            .where(
                _rule_states.c.rule_id == rule_id,
                _rule_states.c.scope_ref == scope_ref,
                _is_value_drift(_rule_states),
            )
            .values(last_notified_at=None)
        )
    for project_id, old_ids in ids_by_project.items():
        bind.execute(
            sa.insert(_jobs).values(
                id=uuid.uuid4(),
                task_name="tripl.worker.tasks.alerts.resolve_pagerduty_incidents",
                lane="fast",
                organization_id=bind.scalar(
                    sa.select(_projects.c.organization_id).where(_projects.c.id == project_id)
                ),
                args_json=[str(project_id), sorted(str(old_id) for old_id in old_ids)],
                kwargs_json={},
                status="queued",
                run_at=now,
                lease_generation=0,
                retry_count=0,
                lost_lease_count=0,
            )
        )


def _rekey_incidents(bind: sa.Connection) -> None:
    """Give every value-drift incident the id the project-global partition hashes to."""
    now = datetime.now(UTC)
    for row in bind.execute(sa.select(_pending).where(_is_value_drift(_pending))).all():
        bind.execute(
            sa.update(_pending)
            .where(_pending.c.id == row.id)
            .values(
                correlation_group_id=_project_global_group_id(
                    row.rule_id, row.scope_ref, row.direction
                )
            )
        )

    new_id_by_old: dict[uuid.UUID, uuid.UUID] = {}
    paged: dict[uuid.UUID, tuple[uuid.UUID, uuid.UUID, str]] = {}
    for item in bind.execute(
        sa.select(
            _items.c.id,
            _items.c.scope_ref,
            _items.c.direction,
            _items.c.details_path,
            _items.c.correlation_group_id,
            _deliveries.c.project_id,
            _deliveries.c.rule_id,
            _deliveries.c.payload_snapshot,
        )
        .join_from(_items, _deliveries, _deliveries.c.id == _items.c.delivery_id)
        .where(_is_value_drift(_items), _items.c.correlation_group_id.is_not(None))
    ).all():
        old_id = item.correlation_group_id
        new_id = _project_global_group_id(item.rule_id, item.scope_ref, item.direction)
        if old_id == new_id:
            continue
        new_id_by_old[old_id] = new_id
        if _has_open_page(item.payload_snapshot, old_id):
            paged[old_id] = (item.project_id, item.rule_id, item.scope_ref)
            continue
        path = item.details_path
        bind.execute(
            sa.update(_items)
            .where(_items.c.id == item.id)
            .values(
                correlation_group_id=new_id,
                details_path=path and path.replace(str(old_id), str(new_id)),
            )
        )

    _move_decisions(bind, new_id_by_old, now)
    _close_old_pages(bind, paged, now)
    for old_id, new_id in new_id_by_old.items():
        if old_id in paged:
            continue
        bind.execute(
            sa.update(_owner_notifications)
            .where(_owner_notifications.c.correlation_group_id == old_id)
            .values(correlation_group_id=new_id)
        )
        bind.execute(
            sa.update(_owner_notifications)
            .where(_owner_notifications.c.target_key == f"incident:{old_id}")
            .values(target_key=f"incident:{new_id}")
        )
        # A cached text whose stored facts link to the old id; it is written again on demand.
        bind.execute(sa.delete(_summaries).where(_summaries.c.correlation_group_id == old_id))


def upgrade() -> None:
    op.create_table(
        "variable_value_drift_scans",
        sa.Column(
            "variable_value_drift_id",
            sa.Uuid(),
            sa.ForeignKey("variable_value_drifts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "scan_config_id",
            sa.Uuid(),
            sa.ForeignKey("scan_configs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("observed_values", sa.JSON(), server_default="[]", nullable=False),
        sa.PrimaryKeyConstraint(
            "variable_value_drift_id",
            "scan_config_id",
            name="variable_value_drift_scans_pkey",
        ),
    )
    op.create_index(
        "ix_variable_value_drift_scans_scan_config_id",
        "variable_value_drift_scans",
        ["scan_config_id"],
    )

    op.execute(
        """
        INSERT INTO variable_value_drift_scans (
            variable_value_drift_id, scan_config_id, last_seen_at, observed_values
        )
        SELECT id, scan_config_id, detected_at, observed_values
        FROM variable_value_drifts
        WHERE scan_config_id IS NOT NULL
        """
    )

    # Collapse per-scan variable_value_drift rule states and pending digest items into
    # the project-global (NULL scan_config_id) partition before dropping the column.
    op.execute(
        """
        DELETE FROM alert_rule_states
        WHERE id IN (
            SELECT id
            FROM (
                SELECT
                    id,
                    ROW_NUMBER() OVER (
                        PARTITION BY rule_id, scope_type, scope_ref
                        ORDER BY
                            CASE WHEN scan_config_id IS NULL THEN 0 ELSE 1 END,
                            CASE WHEN is_active THEN 0 ELSE 1 END,
                            last_notified_at DESC NULLS LAST,
                            updated_at DESC,
                            id
                    ) AS rn
                FROM alert_rule_states
                WHERE scope_type = 'variable_value_drift'
            ) ranked
            WHERE rn > 1
        )
        """
    )
    op.execute(
        """
        UPDATE alert_rule_states
        SET scan_config_id = NULL
        WHERE scope_type = 'variable_value_drift' AND scan_config_id IS NOT NULL
        """
    )
    op.execute(
        """
        DELETE FROM alert_pending_items
        WHERE id IN (
            SELECT id
            FROM (
                SELECT
                    id,
                    ROW_NUMBER() OVER (
                        PARTITION BY destination_id, rule_id, scope_type, scope_ref, direction
                        ORDER BY
                            CASE WHEN scan_config_id IS NULL THEN 0 ELSE 1 END,
                            updated_at DESC,
                            id
                    ) AS rn
                FROM alert_pending_items
                WHERE scope_type = 'variable_value_drift'
            ) ranked
            WHERE rn > 1
        )
        """
    )
    op.execute(
        """
        UPDATE alert_pending_items
        SET scan_config_id = NULL
        WHERE scope_type = 'variable_value_drift' AND scan_config_id IS NOT NULL
        """
    )

    _rekey_incidents(op.get_bind())

    op.drop_column("variable_value_drifts", "scan_config_id")


def downgrade() -> None:
    op.add_column(
        "variable_value_drifts",
        sa.Column(
            "scan_config_id",
            sa.Uuid(),
            sa.ForeignKey(
                "scan_configs.id",
                name="variable_value_drifts_scan_config_id_fkey",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
    )
    op.execute(
        """
        UPDATE variable_value_drifts
        SET scan_config_id = (
            SELECT vvds.scan_config_id
            FROM variable_value_drift_scans vvds
            WHERE vvds.variable_value_drift_id = variable_value_drifts.id
            ORDER BY vvds.last_seen_at DESC, vvds.scan_config_id DESC
            LIMIT 1
        )
        """
    )
    # The previous release expects scan-scoped variable_value_drift alert state and buffer rows.
    op.execute(
        "DELETE FROM alert_rule_states"
        " WHERE scope_type = 'variable_value_drift' AND scan_config_id IS NULL"
    )
    op.execute(
        "DELETE FROM alert_pending_items"
        " WHERE scope_type = 'variable_value_drift' AND scan_config_id IS NULL"
    )
    op.drop_index(
        "ix_variable_value_drift_scans_scan_config_id", table_name="variable_value_drift_scans"
    )
    op.drop_table("variable_value_drift_scans")
