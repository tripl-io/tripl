from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, UUIDMixin


class ImplementationTicket(UUIDMixin, Base):
    """Jira or Linear ticket opened for a merged plan branch, at most one per branch.

    The row is inserted after the tracker call, so the unique constraint cannot stop a
    second issue: the worker first searches the tracker for the branch marker. A sync
    moves ``event_ids`` (main-branch ids) up to ``implemented`` on ticket completion.
    """

    __tablename__ = "implementation_tickets"
    __table_args__ = (UniqueConstraint("branch_id", name="uq_implementation_ticket_branch"),)

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    branch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plan_branches.id", ondelete="CASCADE"))
    tracker_type: Mapped[str] = mapped_column(String, default="jira", server_default="jira")
    external_id: Mapped[str | None] = mapped_column(String, nullable=True)
    external_key: Mapped[str | None] = mapped_column(String, nullable=True)
    external_url: Mapped[str] = mapped_column(String, default="", server_default="")
    status: Mapped[str] = mapped_column(String, default="open", server_default="open")
    summary: Mapped[str] = mapped_column(String, default="", server_default="")
    event_ids: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(),
        onupdate=func.now(),
    )
    closed_at: Mapped[datetime | None] = mapped_column(nullable=True)
