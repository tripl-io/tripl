from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy import ForeignKey, Index, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tripl.models.alert_destination import AlertDestinationType
from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.enum_types import db_enum

if TYPE_CHECKING:
    from tripl.models.alert_delivery_item import AlertDeliveryItem
    from tripl.models.alert_destination import AlertDestination


class AlertDeliveryStatus(enum.StrEnum):
    pending = "pending"
    sent = "sent"
    failed = "failed"


class AlertDelivery(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "alert_deliveries"
    __table_args__ = (
        Index("ix_alert_delivery_project_created", "project_id", "created_at"),
        Index("ix_alert_delivery_destination_created", "destination_id", "created_at"),
        Index("ix_alert_delivery_rule_created", "rule_id", "created_at"),
        Index("ix_alert_delivery_scan_created", "scan_config_id", "created_at"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
    )
    scan_config_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("scan_configs.id", ondelete="CASCADE"),
        nullable=True,
    )
    scan_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("scan_jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    destination_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("alert_destinations.id", ondelete="CASCADE"),
    )
    rule_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("alert_rules.id", ondelete="CASCADE"),
    )
    status: Mapped[str] = mapped_column(
        db_enum(AlertDeliveryStatus, "alert_delivery_status"),
        default=AlertDeliveryStatus.pending.value,
        server_default=AlertDeliveryStatus.pending.value,
    )
    channel: Mapped[str] = mapped_column(db_enum(AlertDestinationType, "alert_destination_type"))
    matched_count: Mapped[int] = mapped_column(default=0, server_default="0")
    # Automatic attempts after the first: the send job's own retries and the
    # reaper's redispatches both count, up to ``send_queue.MAX_DISPATCH_ATTEMPTS``.
    dispatch_attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    # Single-flight send lease set by ``alerts._claim_delivery`` and cleared
    # when the attempt finishes. Kept as a timestamp instead of a fourth status
    # to preserve the ``pending``/``sent``/``failed`` enum contract. A stale
    # lease expires after ``send_queue.STRANDED_DELIVERY_MINUTES``.
    claimed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    payload_snapshot: Mapped[dict[str, object] | None] = mapped_column(sa.JSON, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(nullable=True)

    destination: Mapped[AlertDestination] = relationship(back_populates="deliveries")
    items: Mapped[list[AlertDeliveryItem]] = relationship(
        back_populates="delivery",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
