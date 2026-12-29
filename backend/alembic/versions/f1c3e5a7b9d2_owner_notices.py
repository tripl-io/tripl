"""Owner notices through the notification centre and metric-owner subscriptions.

Adds ``alert_delivery_items.told_user_ids`` (JSON array of user id strings),
widens ``ck_notification_kind`` with ``owner_alert``, drops the superseded
``alert_owner_notifications`` table, and subscribes current catalog-metric
owners who are project members and have no subscription row for that metric.
Membership here is the stored roles only: an owner whose access comes from an
Enterprise group grant is not subscribed and can press Watch.

Revision ID: f1c3e5a7b9d2
Revises: e9b2d4f6a8c1
Create Date: 2026-12-29 20:00:00.000000

"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f1c3e5a7b9d2"
down_revision: str | None = "e9b2d4f6a8c1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KINDS_BEFORE = (
    "comment",
    "reply",
    "mention",
    "open_question",
    "signal",
    "branch_review_requested",
    "branch_approved",
    "branch_merged",
    "lifecycle",
    "property_drift",
    "project_member_added",
)
_KINDS_AFTER = (*_KINDS_BEFORE, "owner_alert")

_metric_definitions = sa.table(
    "metric_definitions",
    sa.column("id", sa.Uuid()),
    sa.column("project_id", sa.Uuid()),
    sa.column("owner_id", sa.Uuid()),
)
_projects = sa.table(
    "projects",
    sa.column("id", sa.Uuid()),
    sa.column("organization_id", sa.Uuid()),
)
_organizations = sa.table(
    "organizations",
    sa.column("id", sa.Uuid()),
    sa.column("default_project_role", sa.String()),
)
_org_members = sa.table(
    "organization_members",
    sa.column("organization_id", sa.Uuid()),
    sa.column("user_id", sa.Uuid()),
    sa.column("role", sa.String()),
)
_project_members = sa.table(
    "project_members",
    sa.column("project_id", sa.Uuid()),
    sa.column("user_id", sa.Uuid()),
    sa.column("role", sa.String()),
)
_subscriptions = sa.table(
    "subscriptions",
    sa.column("id", sa.Uuid()),
    sa.column("user_id", sa.Uuid()),
    sa.column("project_id", sa.Uuid()),
    sa.column("entity_type", sa.String()),
    sa.column("entity_id", sa.Uuid()),
    sa.column("reasons", sa.JSON()),
    sa.column("muted", sa.Boolean()),
)


def _in(column: str, values: Sequence[str]) -> str:
    return "{} IN ({})".format(column, ", ".join(f"'{value}'" for value in values))


def _replace_kind_check(values: Sequence[str]) -> None:
    op.drop_constraint("ck_notification_kind", "notifications", type_="check")
    op.create_check_constraint("ck_notification_kind", "notifications", _in("kind", values))


def _subscribe_metric_owners() -> None:
    bind = op.get_bind()
    is_project_member = sa.exists(
        sa.select(sa.literal(1))
        .select_from(
            _projects.join(_organizations, _organizations.c.id == _projects.c.organization_id)
            .join(
                _org_members,
                sa.and_(
                    _org_members.c.organization_id == _organizations.c.id,
                    _org_members.c.user_id == _metric_definitions.c.owner_id,
                ),
            )
            .outerjoin(
                _project_members,
                sa.and_(
                    _project_members.c.project_id == _projects.c.id,
                    _project_members.c.user_id == _metric_definitions.c.owner_id,
                ),
            )
        )
        .where(
            _projects.c.id == _metric_definitions.c.project_id,
            sa.or_(
                # The roles are PostgreSQL enums, which do not compare with text.
                sa.cast(_org_members.c.role, sa.String()).in_(("admin", "owner")),
                sa.cast(
                    sa.func.coalesce(
                        _project_members.c.role, _organizations.c.default_project_role
                    ),
                    sa.String(),
                )
                != "none",
            ),
        )
    )
    has_subscription = sa.exists(
        sa.select(sa.literal(1)).where(
            _subscriptions.c.user_id == _metric_definitions.c.owner_id,
            _subscriptions.c.entity_type == "metric",
            _subscriptions.c.entity_id == _metric_definitions.c.id,
        )
    )
    rows = bind.execute(
        sa.select(
            _metric_definitions.c.id,
            _metric_definitions.c.project_id,
            _metric_definitions.c.owner_id,
        ).where(
            _metric_definitions.c.owner_id.is_not(None),
            is_project_member,
            ~has_subscription,
        )
    ).all()
    if not rows:
        return
    bind.execute(
        sa.insert(_subscriptions),
        [
            {
                "id": uuid.uuid4(),
                "user_id": owner_id,
                "project_id": project_id,
                "entity_type": "metric",
                "entity_id": metric_id,
                "reasons": ["owner"],
                "muted": False,
            }
            for metric_id, project_id, owner_id in rows
        ],
    )


def upgrade() -> None:
    op.add_column(
        "alert_delivery_items",
        sa.Column("told_user_ids", sa.JSON(), nullable=False, server_default="[]"),
    )
    _replace_kind_check(_KINDS_AFTER)
    op.drop_table("alert_owner_notifications")
    # No worker registers this task any more, so a job left in the queue would stay for good.
    op.execute(
        "DELETE FROM worker_jobs "
        "WHERE task_name = 'tripl.worker.tasks.alert_owner_notify.notify_owners'"
    )
    _subscribe_metric_owners()


def downgrade() -> None:
    op.execute("DELETE FROM notifications WHERE kind = 'owner_alert'")
    _replace_kind_check(_KINDS_BEFORE)
    op.create_table(
        "alert_owner_notifications",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "delivery_id",
            sa.Uuid(),
            sa.ForeignKey("alert_deliveries.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("correlation_group_id", sa.Uuid(), nullable=True),
        sa.Column("target_key", sa.String(512), nullable=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("source", sa.String(16), nullable=False, server_default="rule"),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "triggered_by",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "delivery_id", "user_id", name="uq_alert_owner_notification_delivery_user"
        ),
        sa.CheckConstraint(
            "source IN ('rule', 'manual')", name="ck_alert_owner_notification_source"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'sent', 'failed', 'skipped')",
            name="ck_alert_owner_notification_status",
        ),
    )
    op.create_index(
        "ix_alert_owner_notification_group",
        "alert_owner_notifications",
        ["correlation_group_id"],
    )
    op.create_index(
        "ix_alert_owner_notification_project_created",
        "alert_owner_notifications",
        ["project_id", "created_at"],
    )
    op.create_index(
        "ix_alert_owner_notification_target_user",
        "alert_owner_notifications",
        ["project_id", "target_key", "user_id"],
    )
    op.drop_column("alert_delivery_items", "told_user_ids")
