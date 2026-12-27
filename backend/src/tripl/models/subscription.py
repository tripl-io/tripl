"""Per-user entity watch subscriptions for the notification center.

``entity_id`` is polymorphic (not a FK) across ``events``, ``event_types``,
``metric_definitions``, and ``plan_branches``. A row can outlive its entity, so
readers must tolerate a missing one. Rows are deleted with the project.
Event subscriptions use the discussion home row (main twin via
``event_comment_service.event_thread``) so branches share one subscription.

Auto-subscribe appends to ``reasons`` without clearing ``muted``. A muted row
stops all notifications for that entity except direct ``@mention``s.
"""

from __future__ import annotations

import enum
import uuid

from sqlalchemy import JSON, Boolean, CheckConstraint, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin


class SubscriptionEntityType(enum.StrEnum):
    event = "event"
    event_type = "event_type"
    metric = "metric"
    branch = "branch"


class SubscriptionReason(enum.StrEnum):
    author = "author"
    owner = "owner"
    commenter = "commenter"
    reviewer = "reviewer"
    manual = "manual"


class Subscription(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("user_id", "entity_type", "entity_id", name="uq_subscription_user_entity"),
        CheckConstraint(
            "entity_type IN ('event', 'event_type', 'metric', 'branch')",
            name="ck_subscription_entity_type",
        ),
        Index("ix_subscription_entity", "entity_type", "entity_id"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    entity_type: Mapped[str] = mapped_column(String(16))
    entity_id: Mapped[uuid.UUID] = mapped_column()
    reasons: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")
    muted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
