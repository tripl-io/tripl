"""invitations.project_id / project_role / note, and the "added to a project" notification

An invitation may now name one project of its organization, the role the
invitee gets in it (``viewer`` or ``editor``) and a short note from the person
who sent it. All three are NULL on every invitation written before this
revision, which keeps them organization-only invitations.

``project_id`` is ``ON DELETE SET NULL``: deleting the project leaves the
invitation working for the organization alone.

The notification checks gain the kind ``project_member_added`` and the entity
type ``project``: someone added to a project hears about it in the bell.

Alert destinations gain ``weekly_digest_enabled`` (NOT NULL, default true):
a per-destination switch for the weekly plan digest. Every existing
destination keeps receiving it.

Downgrade deletes the notifications of the new kind, restores both checks and
drops the new columns.

Revision ID: e7a9c1d3f5b8
Revises: c4e6a8b0d2f7
Create Date: 2026-11-29 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e7a9c1d3f5b8"
down_revision: str | None = "c4e6a8b0d2f7"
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
)
_KINDS_AFTER = (*_KINDS_BEFORE, "project_member_added")
_ENTITY_TYPES_BEFORE = ("event", "event_type", "metric", "branch", "doc")
_ENTITY_TYPES_AFTER = (*_ENTITY_TYPES_BEFORE, "project")


def _in(column: str, values: Sequence[str]) -> str:
    return "{} IN ({})".format(column, ", ".join(f"'{value}'" for value in values))


def _replace_check(name: str, condition: str) -> None:
    op.drop_constraint(name, "notifications", type_="check")
    op.create_check_constraint(name, "notifications", condition)


def upgrade() -> None:
    op.add_column(
        "invitations",
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_invitations_project_id", "invitations", ["project_id"])
    op.add_column("invitations", sa.Column("project_role", sa.String(16), nullable=True))
    op.add_column("invitations", sa.Column("note", sa.String(500), nullable=True))
    op.create_check_constraint(
        "ck_invitation_project_role",
        "invitations",
        "project_role IS NULL OR project_role IN ('viewer', 'editor')",
    )
    _replace_check("ck_notification_kind", _in("kind", _KINDS_AFTER))
    _replace_check("ck_notification_entity_type", _in("entity_type", _ENTITY_TYPES_AFTER))
    op.add_column(
        "alert_destinations",
        sa.Column("weekly_digest_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_column("alert_destinations", "weekly_digest_enabled")
    op.execute(
        "DELETE FROM notifications WHERE kind = 'project_member_added' OR entity_type = 'project'"
    )
    _replace_check("ck_notification_entity_type", _in("entity_type", _ENTITY_TYPES_BEFORE))
    _replace_check("ck_notification_kind", _in("kind", _KINDS_BEFORE))
    op.drop_constraint("ck_invitation_project_role", "invitations", type_="check")
    op.drop_column("invitations", "note")
    op.drop_column("invitations", "project_role")
    op.drop_index("ix_invitations_project_id", table_name="invitations")
    op.drop_column("invitations", "project_id")
