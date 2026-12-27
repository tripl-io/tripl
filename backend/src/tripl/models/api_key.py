from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, ForeignKeyConstraint, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.domain_enums import ApiKeyScope
from tripl.models.enum_types import db_enum


class ApiKey(UUIDMixin, TimestampMixin, Base):
    """Long-lived bearer token for non-browser clients (``read``, ``write``, ``check_upload``).

    ``project_id`` binds a key to one project (required for ``check_upload``);
    ``None`` grants cross-project access within the organization. Only the
    SHA-256 ``key_hash`` and non-secret ``key_prefix`` are persisted.
    """

    __tablename__ = "api_keys"
    __table_args__ = (
        # Keeps project-bound keys in the project's organization (MATCH SIMPLE
        # skips NULL ``project_id``). Because two FKs target ``projects``,
        # joins must pass an explicit ON clause (``ApiKey.project_id == Project.id``).
        ForeignKeyConstraint(
            ["project_id", "organization_id"],
            ["projects.id", "projects.organization_id"],
            name="fk_api_keys_project_organization",
            ondelete="CASCADE",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=True
    )
    # Owning organization (must match project's org when project-bound). No default.
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(100))
    key_prefix: Mapped[str] = mapped_column(String(20), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    scope: Mapped[str] = mapped_column(db_enum(ApiKeyScope, "api_key_scope"))
    expires_at: Mapped[datetime | None] = mapped_column(nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # Organization whose SSO session minted the key, or ``None``. Required by
    # SSO-enforced organizations for non-owner keys.
    created_with_sso_org_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    credential_epoch: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
