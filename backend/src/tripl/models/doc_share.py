"""Note and folder sharing models for the docs catalog.

:class:`DocShare` grants ``view`` or ``edit`` on a ``restricted`` note to one
user or organization group. :class:`DocFolderSetting` and
:class:`DocFolderShare` store inheritable folder-prefix visibility and shares.

Each share targets exactly one user or group (``ck_*_one_principal``) with
cascading FKs. Sharing never bypasses project or organization membership;
access evaluation lives in ``services.docs.docs_access``.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin

_PROJECT_SCOPE = text("project_id IS NOT NULL")
_ORGANIZATION_SCOPE = text("organization_id IS NOT NULL")


class DocShare(UUIDMixin, Base):
    """One principal a note is shared with."""

    __tablename__ = "doc_shares"
    __table_args__ = (
        CheckConstraint(
            "(user_id IS NULL) <> (group_id IS NULL)", name="ck_doc_shares_one_principal"
        ),
        CheckConstraint("permission IN ('view', 'edit')", name="ck_doc_shares_permission"),
        UniqueConstraint("doc_file_id", "user_id", name="uq_doc_shares_user"),
        UniqueConstraint("doc_file_id", "group_id", name="uq_doc_shares_group"),
        Index("ix_doc_shares_user_id", "user_id"),
        Index("ix_doc_shares_group_id", "group_id"),
    )

    doc_file_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("doc_files.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True, default=None
    )
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organization_groups.id", ondelete="CASCADE"), nullable=True, default=None
    )
    permission: Mapped[str] = mapped_column(String(8), default="view")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class DocFolderSetting(UUIDMixin, TimestampMixin, Base):
    """The visibility of a folder, inherited by the notes under it."""

    __tablename__ = "doc_folder_settings"
    __table_args__ = (
        CheckConstraint(
            "(project_id IS NULL) <> (organization_id IS NULL)",
            name="ck_doc_folder_settings_one_scope",
        ),
        CheckConstraint(
            "visibility IN ('private', 'restricted', 'level')",
            name="ck_doc_folder_settings_visibility",
        ),
        Index(
            "uq_doc_folder_settings_project_path",
            "project_id",
            "path_key",
            unique=True,
            postgresql_where=_PROJECT_SCOPE,
            sqlite_where=_PROJECT_SCOPE,
        ),
        Index(
            "uq_doc_folder_settings_org_path",
            "organization_id",
            "path_key",
            unique=True,
            postgresql_where=_ORGANIZATION_SCOPE,
            sqlite_where=_ORGANIZATION_SCOPE,
        ),
        Index("ix_doc_folder_settings_org", "organization_id"),
    )

    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, default=None
    )
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, default=None
    )
    path: Mapped[str] = mapped_column(String(512))
    path_key: Mapped[str] = mapped_column(String(512))
    visibility: Mapped[str] = mapped_column(String(16), default="level")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, default=None
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, default=None
    )


class DocFolderShare(UUIDMixin, Base):
    """One principal a folder is shared with."""

    __tablename__ = "doc_folder_shares"
    __table_args__ = (
        CheckConstraint(
            "(user_id IS NULL) <> (group_id IS NULL)",
            name="ck_doc_folder_shares_one_principal",
        ),
        CheckConstraint("permission IN ('view', 'edit')", name="ck_doc_folder_shares_permission"),
        UniqueConstraint("folder_id", "user_id", name="uq_doc_folder_shares_user"),
        UniqueConstraint("folder_id", "group_id", name="uq_doc_folder_shares_group"),
        Index("ix_doc_folder_shares_user_id", "user_id"),
        Index("ix_doc_folder_shares_group_id", "group_id"),
    )

    folder_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("doc_folder_settings.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True, default=None
    )
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organization_groups.id", ondelete="CASCADE"), nullable=True, default=None
    )
    permission: Mapped[str] = mapped_column(String(8), default="view")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
