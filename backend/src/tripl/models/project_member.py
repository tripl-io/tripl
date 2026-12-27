from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import ForeignKey, UniqueConstraint, delete, event, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.domain_enums import ProjectMemberRole
from tripl.models.enum_types import db_enum
from tripl.models.organization import OrganizationMember
from tripl.models.project import Project


class ProjectMember(UUIDMixin, TimestampMixin, Base):
    """Explicit role of one user on one project (``editor``, ``viewer`` or ``none``).

    Without a row, an organization member gets ``Organization.default_project_role``.
    A row overrides that default, and ``none`` denies access (404). Organization
    owners and admins need no row. Creators are added as ``editor``.
    ``added_by_user_id`` is provenance only.
    """

    __tablename__ = "project_members"
    __table_args__ = (UniqueConstraint("project_id", "user_id", name="uq_project_member"),)

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(
        db_enum(ProjectMemberRole, "project_member_role"),
        default=ProjectMemberRole.viewer.value,
    )
    added_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


@event.listens_for(Session, "before_flush")
def _drop_rows_left_from_an_earlier_membership(
    session: Session, _flush_context: Any, _instances: Any
) -> None:
    """Delete stale ``ProjectMember`` rows when a user joins an organization.

    Prevents leftover rows from an earlier membership from overriding the org's
    default role on rejoin. Runs in ``before_flush`` so newly staged
    ``ProjectMember`` rows (such as an invite granting a project) stay intact.
    """
    for member in session.new:
        if not isinstance(member, OrganizationMember):
            continue
        # A user or organization created in this same flush has no rows yet.
        if member.user_id is None or member.organization_id is None:
            continue
        session.execute(
            delete(ProjectMember)
            .where(
                ProjectMember.user_id == member.user_id,
                ProjectMember.project_id.in_(
                    select(Project.id).where(Project.organization_id == member.organization_id)
                ),
            )
            .execution_options(synchronize_session="fetch")
        )
