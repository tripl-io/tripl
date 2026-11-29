from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UtcDateTime, UUIDMixin
from tripl.models.domain_enums import OrganizationRole
from tripl.models.enum_types import db_enum


class Invitation(UUIDMixin, TimestampMixin, Base):
    """Single-use, time-limited handle letting an owner add one person by name.

    Deliberately modelled on ``PasswordResetToken`` rather than inventing a
    second token shape: the raw token is **never** stored, only its keyed
    HMAC-SHA256 digest (``auth_utils.hash_session_token``, 64-char hex), so a
    leaked ``invitations`` table is useless without ``SECRET_KEY``. ``used_at``
    enforces single use and doubles as an audit marker of when the invitee
    actually joined.

    Why this exists: registration used to be the only way in, which forced the
    instance-wide ``registration_mode`` to ``open`` on any deployment that still
    needed to onboard someone. An invitation is the narrow
    alternative — it admits exactly one address, at a role the owner chose, for
    a bounded window — so the instance-wide door can stay shut.

    ``email`` is stored normalized (``auth_utils.normalize_email``) because it is
    compared against the address presented at redemption; an invite is bound to
    the person it was sent to, not merely to whoever holds the link.

    ``invited_by_user_id`` is nullable ON DELETE SET NULL rather than CASCADE: an
    owner leaving must not silently void invitations they had already sent, and
    the row is still worth keeping as a record of how an account came to exist.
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
    # The organization the invitee joins. No ORM or server default (F20 PR5).
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    invited_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime(), index=True)
    used_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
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
