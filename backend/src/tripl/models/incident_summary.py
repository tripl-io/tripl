from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, ForeignKey, String, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin


class IncidentSummary(UUIDMixin, TimestampMixin, Base):
    """Cached AI summary for one alerting-inbox incident per project.

    ``correlation_group_id`` is not a FK (incidents are virtual delivery groups).
    ``facts`` preserves citation targets for stale summaries, and ``facts_hash``
    detects staleness against current facts.
    """

    __tablename__ = "incident_summaries"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "correlation_group_id", name="uq_incident_summary_project_group"
        ),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    correlation_group_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    facts_hash: Mapped[str] = mapped_column(String(64))
    facts: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    sentences: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    cause_known: Mapped[bool] = mapped_column(Boolean, default=False)
    model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    generated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    generated_at: Mapped[datetime] = mapped_column(server_default=func.now())
