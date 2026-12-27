"""Per-owner alert email log for rule follow-ups and manual "Notify owners".

Idempotency uses ``(delivery_id, user_id)``: the worker claims ``pending``
before sending, and only ``sent`` or fresh ``pending`` rows (within
``OWNER_NOTIFICATION_PENDING_LEASE``) block retries. Failed, skipped, and
stale pending rows are re-claimed via conditional UPDATE.

Manual rows leave ``delivery_id`` NULL (distinct under SQL uniqueness) and key
their cooldown on ``target_key``. ``status`` uses a string CHECK instead of a
Postgres enum to avoid autocommit enum migrations.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime, timedelta

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin


class AlertOwnerNotificationStatus(enum.StrEnum):
    # Claimed by a worker, not yet handed to SMTP. A worker killed mid-send
    # leaves the row here; once older than the lease a later run re-claims it
    # (see the module docstring).
    pending = "pending"
    sent = "sent"
    failed = "failed"
    skipped = "skipped"


class AlertOwnerNotificationSource(enum.StrEnum):
    # The follow-up to a rule's delivery (``AlertRule.notify_owners``).
    rule = "rule"
    # An editor's "Notify owners" on an incident card or a signal card.
    manual = "manual"


OWNER_NOTIFICATION_EMAIL_MAX_LEN = 320
OWNER_NOTIFICATION_TARGET_KEY_MAX_LEN = 512

# How long a ``pending`` row holds its claim. Past it the worker that took the
# claim is presumed dead and the next run may re-claim the row and send.
OWNER_NOTIFICATION_PENDING_LEASE = timedelta(minutes=15)


class AlertOwnerNotification(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "alert_owner_notifications"
    __table_args__ = (
        UniqueConstraint(
            "delivery_id", "user_id", name="uq_alert_owner_notification_delivery_user"
        ),
        Index("ix_alert_owner_notification_project_created", "project_id", "created_at"),
        Index("ix_alert_owner_notification_group", "correlation_group_id"),
        Index(
            "ix_alert_owner_notification_target_user",
            "project_id",
            "target_key",
            "user_id",
        ),
        CheckConstraint(
            "status IN ('pending', 'sent', 'failed', 'skipped')",
            name="ck_alert_owner_notification_status",
        ),
        CheckConstraint(
            "source IN ('rule', 'manual')",
            name="ck_alert_owner_notification_source",
        ),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    # NULL on a manual notification; see the module docstring.
    delivery_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("alert_deliveries.id", ondelete="CASCADE"),
        nullable=True,
    )
    # The incident a manual notify was about, when it was about one.
    correlation_group_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # What a manual notify was about (``incident:<group>`` or ``signal:...``),
    # the key of its cooldown; NULL on a rule-driven row.
    target_key: Mapped[str | None] = mapped_column(
        String(OWNER_NOTIFICATION_TARGET_KEY_MAX_LEN), nullable=True
    )
    # SET NULL: the row, and the address it went to, outlive the user.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    email: Mapped[str] = mapped_column(String(OWNER_NOTIFICATION_EMAIL_MAX_LEN))
    source: Mapped[str] = mapped_column(
        String(16),
        default=AlertOwnerNotificationSource.rule.value,
        server_default=AlertOwnerNotificationSource.rule.value,
    )
    status: Mapped[str] = mapped_column(
        String(16),
        default=AlertOwnerNotificationStatus.pending.value,
        server_default=AlertOwnerNotificationStatus.pending.value,
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Who clicked "Notify owners"; NULL for the rule-driven follow-up.
    triggered_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    sent_at: Mapped[datetime | None] = mapped_column(nullable=True)
