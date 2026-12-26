from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.alert_delivery import AlertDeliveryStatus
from tripl.models.base import Base, TimestampMixin, UUIDMixin

#: The lease on a claimed row, as long as an alert delivery's.
CLAIM_LEASE_MINUTES = 15


class PlanChangeDelivery(UUIDMixin, TimestampMixin, Base):
    """One plan change feed message for one destination and one merge revision.

    The unique ``(revision_id, destination_id)`` pair is the idempotency key: a
    re-run of the enqueue step inserts nothing the second time, so a merge's
    message reaches a destination at most once from this table's point of view.
    Deliberately separate from ``alert_deliveries``, which belongs to alert
    rules.
    """

    __tablename__ = "plan_change_deliveries"
    __table_args__ = (
        UniqueConstraint("revision_id", "destination_id", name="uq_plan_change_delivery_key"),
        Index("ix_plan_change_delivery_project", "project_id"),
        Index("ix_plan_change_delivery_destination", "destination_id"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    revision_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("plan_revisions.id", ondelete="CASCADE")
    )
    destination_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("alert_destinations.id", ondelete="CASCADE")
    )
    # The same values as ``AlertDeliveryStatus`` (pending, sent, failed), in a
    # plain string column: a table created after the baseline schema takes no
    # native enum type (``test_alembic_revisions`` pins that).
    status: Mapped[str] = mapped_column(
        String(16),
        default=AlertDeliveryStatus.pending.value,
        server_default=AlertDeliveryStatus.pending.value,
    )
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    # Single-flight lease, same pattern as ``alert_deliveries.claimed_at``.
    claimed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # What the message is built from: the changelog items plus the branch name,
    # author, link and counts, frozen when the merge happened.
    changelog: Mapped[dict[str, Any]] = mapped_column(JSON)
