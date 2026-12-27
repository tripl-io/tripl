from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy import ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, UUIDMixin
from tripl.models.organization import DEFAULT_ORG_ID, default_org_server_default


class AuditLog(UUIDMixin, Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        # Avoids full-table scans on ``ON DELETE SET NULL`` when deleting branches.
        Index("ix_audit_log_branch", "branch_id"),
        # Paging indexes for ``ORDER BY created_at DESC, id DESC`` (ascending
        # btrees scan cleanly in reverse; ``id`` breaks ``now()`` timestamp ties).
        # Leading ``project_id`` also serves ``ON DELETE SET NULL`` on project
        # deletes; do not add a redundant standalone ``project_id`` index.
        Index("ix_audit_log_project_created", "project_id", "created_at", "id"),
        # Fallback lookup by slug after a project is deleted (``project_id`` is NULL).
        Index("ix_audit_log_project_slug_created", "project_slug", "created_at", "id"),
        # Global feed ordered by recency.
        Index("ix_audit_log_created", "created_at", "id"),
        # Organization-scoped feed and ``ON DELETE SET NULL`` on organization deletes.
        Index("ix_audit_log_organization_created", "organization_id", "created_at", "id"),
    )

    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    user_email: Mapped[str] = mapped_column(String(320), default="", server_default="")
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    project_slug: Mapped[str] = mapped_column(String(255), default="", server_default="")
    # Owning organization, or ``None`` for platform-level actions. Uses
    # SET NULL so audit rows survive organization deletion; ``audit_service.record``
    # populates this from the project or bound organization.
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="SET NULL"),
        nullable=True,
        default=DEFAULT_ORG_ID,
        server_default=default_org_server_default(),
    )
    # The plan branch the write was scoped to. NULL/"" means the write was not
    # made through a branch-scoped request — main, or an action with no
    # plan-branch dimension at all (alerting, scans, users). It does NOT assert
    # "main".
    branch_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("plan_branches.id", ondelete="SET NULL"), nullable=True
    )
    # Denormalized for the same reason as ``user_email`` and ``project_slug``
    # above: deleting a branch hard-deletes its row and the FK sets the id to
    # NULL, which would erase the branch context from exactly the rows that
    # recorded that branch's work. The name survives, so the trail stays
    # readable — and the audit row renders without a second request.
    branch_name: Mapped[str] = mapped_column(String(255), default="", server_default="")
    action: Mapped[str] = mapped_column(String(64))
    target_type: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    target_name: Mapped[str] = mapped_column(String(255), default="", server_default="")
    payload: Mapped[dict[str, Any]] = mapped_column(sa.JSON, default=dict)
