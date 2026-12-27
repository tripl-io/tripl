"""Docs catalog models for project- and organization-scoped Markdown notes.

Each note belongs to exactly one project or organization
(``ck_doc_files_one_scope``), with implicit folders and case-insensitive
uniqueness on ``path_key`` (``lower(path)``). Notes are not branched; full
history lives in :class:`DocRevision`, and :class:`DocLink` tracks body links.

Visibility (``level``, ``restricted``, ``private``) inherits from the nearest
:class:`~tripl.models.doc_share.DocFolderSetting` while
``visibility_inherited`` is true. Effective access lives in
``services.docs.docs_access``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin

_PROJECT_SCOPE = text("project_id IS NOT NULL")
_ORGANIZATION_SCOPE = text("organization_id IS NOT NULL")


class DocFile(UUIDMixin, TimestampMixin, Base):
    """One Markdown note, stored verbatim (frontmatter included)."""

    __tablename__ = "doc_files"
    __table_args__ = (
        CheckConstraint(
            "(project_id IS NULL) <> (organization_id IS NULL)",
            name="ck_doc_files_one_scope",
        ),
        CheckConstraint(
            "audience IN ('human', 'agent', 'both')",
            name="ck_doc_files_audience",
        ),
        CheckConstraint(
            "visibility IN ('private', 'restricted', 'level')",
            name="ck_doc_files_visibility",
        ),
        Index(
            "uq_doc_files_project_path",
            "project_id",
            "path_key",
            unique=True,
            postgresql_where=_PROJECT_SCOPE,
            sqlite_where=_PROJECT_SCOPE,
        ),
        Index(
            "uq_doc_files_org_path",
            "organization_id",
            "path_key",
            unique=True,
            postgresql_where=_ORGANIZATION_SCOPE,
            sqlite_where=_ORGANIZATION_SCOPE,
        ),
        Index("ix_doc_files_org", "organization_id"),
    )

    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, default=None
    )
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, default=None
    )
    path: Mapped[str] = mapped_column(String(512))
    path_key: Mapped[str] = mapped_column(String(512))
    content: Mapped[str] = mapped_column(Text)
    content_sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    audience: Mapped[str] = mapped_column(String(8), default="both")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, default=None
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, default=None
    )
    visibility: Mapped[str] = mapped_column(String(16), default="level", server_default="level")
    visibility_inherited: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())

    @property
    def scope(self) -> Literal["project", "organization"]:
        return "project" if self.project_id is not None else "organization"

    @property
    def location(self) -> str:
        """Whose notes it is in and its path, as search results and link pickers show it."""
        owner = "Project" if self.scope == "project" else "Organization"
        return f"{owner} notes · {self.path}"


class DocRevision(UUIDMixin, Base):
    """One saved state of a note: the full content at that point, and who wrote it."""

    __tablename__ = "doc_revisions"
    __table_args__ = (
        UniqueConstraint("doc_file_id", "number", name="uq_doc_revisions_file_number"),
        CheckConstraint(
            "action IN ('create', 'update', 'move', 'restore', 'import')",
            name="ck_doc_revisions_action",
        ),
    )

    doc_file_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("doc_files.id", ondelete="CASCADE"), index=True
    )
    number: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(16))
    path: Mapped[str] = mapped_column(String(512))
    content: Mapped[str] = mapped_column(Text)
    content_sha256: Mapped[str] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(String(500), default="")
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    restored_from_number: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)


#: Supported ``DocLink.kind`` values. Must match ``schemas.docs.DocLinkKind``.
DOC_LINK_KINDS: tuple[str, ...] = (
    "event",
    "event_type",
    "field",
    "doc",
    "variable",
    "metric",
    "alert_rule",
    "branch",
    "scan",
    "data_source",
    "user",
)
DOC_LINK_KIND_CHECK = "kind IN ({})".format(", ".join(f"'{kind}'" for kind in DOC_LINK_KINDS))


class DocLink(UUIDMixin, Base):
    """A ``[[kind:target]]`` reference extracted from a note body.

    Plan entities are stored by name and resolved live; ``doc``, ``alert_rule``,
    and ``user`` are stored by canonical UUID. ``qualifier`` holds a field's
    event type or a doc link's heading anchor.
    """

    __tablename__ = "doc_links"
    __table_args__ = (
        CheckConstraint(
            DOC_LINK_KIND_CHECK,
            name="ck_doc_links_kind",
        ),
        Index("ix_doc_links_target", "kind", "target"),
    )

    doc_file_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("doc_files.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    target: Mapped[str] = mapped_column(String(500))
    qualifier: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
