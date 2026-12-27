"""Platform admin read-only step-in sessions for an organization.

While active (``ended_at`` is NULL and ``expires_at`` is in the future), the
admin reads the organization as a ``member`` with ``viewer`` access on every
project (``services.orgs.org_resolution``, ``services.projects.project_access``).
The roles are not what makes it read-only: ``api.deps.refuse_step_in_writes``
refuses writes by HTTP method, so a route without a write gate is closed too.
Browser sessions only, never an API key.

Rows are retained after ending or expiring as an audit trail and cascade on
user or organization delete.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import ForeignKey, Index, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, UUIDMixin


class PlatformStepIn(UUIDMixin, Base):
    __tablename__ = "platform_step_ins"
    __table_args__ = (
        Index("ix_platform_step_ins_user_org", "user_id", "organization_id"),
        Index("ix_platform_step_ins_organization_id", "organization_id"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE")
    )
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC), server_default=func.now()
    )
    expires_at: Mapped[datetime]
    ended_at: Mapped[datetime | None] = mapped_column(nullable=True)
