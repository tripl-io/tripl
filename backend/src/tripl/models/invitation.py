from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.domain_enums import OrganizationRole
from tripl.models.enum_types import db_enum


class Invitation(UUIDMixin, TimestampMixin, Base):
    """Single-use, time-limited invitation binding one normalized email to an org.

    Stores only the keyed HMAC-SHA256 digest (``auth_utils.hash_session_token``).
    ``used_at`` enforces single use, and ``invited_by_user_id`` uses SET NULL so
    pending invitations survive the inviter leaving.
    """

    __tablename__ = "invitations"
    __table_args__ = (
        CheckConstraint(
            "project_role IS NULL OR project_role IN ('viewer', 'editor')",
            name="ck_invitation_project_role",
        ),
    )

    email: Mapped[str] = mapped_column(String(320), index=True)
    # The organization role the invitee joins with.
    org_role: Mapped[str] = mapped_column(
        db_enum(OrganizationRole, "organization_member_role"),
        nullable=False,
        default=OrganizationRole.member.value,
    )
    # Owning organization the invitee joins. No ORM or server default.
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    invited_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    expires_at: Mapped[datetime] = mapped_column(index=True)
    used_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # The project the invitee starts in, with ``project_role`` there, both chosen
    # by someone who manages that project's members. ``None`` for an
    # organization-only invitation. ``SET NULL`` when the project is deleted: the
    # invitation still admits the person to the organization.
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    project_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # A short note from the inviter, shown on the invite page and in the email as
    # plain text. Never rendered as markup anywhere.
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
