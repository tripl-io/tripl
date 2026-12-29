from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import JSON, Float, ForeignKey, Index, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tripl.models.base import Base, UUIDMixin
from tripl.models.domain_enums import AlertDriftType, AnomalyDirection, MetricScopeType
from tripl.models.enum_types import db_enum

if TYPE_CHECKING:
    from tripl.models.alert_delivery import AlertDelivery


# Width of ``scope_name`` in ``alert_delivery_items``, ``alert_pending_items`` and
# ``anomaly_scope_overrides``. ``Event.name`` (500 characters) and ``{name}.{field}``
# labels can be longer, so every writer must call ``trim_scope_name``. Postgres rejects
# a longer value, and in dispatch that rolls back the whole collection transaction.
# SQLite ignores the length, so tests on SQLite do not catch it. The helper is here
# because ``core/`` must not import ``worker/``.
SCOPE_NAME_MAX_LEN = 255


def trim_scope_name(value: str) -> str:
    """Truncate a scope label to ``SCOPE_NAME_MAX_LEN`` with a ``...`` ellipsis.

    Display-only: nothing keys on ``scope_name``, and an ellipsis distinguishes
    truncated labels from authored ones in messages and the inbox.
    """
    if len(value) <= SCOPE_NAME_MAX_LEN:
        return value
    return value[: SCOPE_NAME_MAX_LEN - 3] + "..."


class AlertDeliveryItem(UUIDMixin, Base):
    __tablename__ = "alert_delivery_items"
    __table_args__ = (
        Index("ix_alert_delivery_item_delivery", "delivery_id"),
        # The alerting inbox and every per-incident view filter on the
        # correlation group; alerting_deliveries.list_deliveries has no other
        # predicate to fall back on. The table has no retention, so an
        # unindexed scan here grows for the life of the deployment.
        Index("ix_alert_delivery_item_correlation_group", "correlation_group_id"),
    )

    delivery_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("alert_deliveries.id", ondelete="CASCADE"),
    )
    scope_type: Mapped[str] = mapped_column(db_enum(MetricScopeType, "metric_scope_type"))
    scope_ref: Mapped[str] = mapped_column(String(64))
    scope_name: Mapped[str] = mapped_column(String(SCOPE_NAME_MAX_LEN))
    event_type_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("event_types.id", ondelete="SET NULL"),
        nullable=True,
    )
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("events.id", ondelete="SET NULL"),
        nullable=True,
    )
    bucket: Mapped[datetime]
    direction: Mapped[str] = mapped_column(db_enum(AnomalyDirection, "anomaly_direction"))
    # Floats: fractional catalog metrics deliver sub-unit actuals/deltas;
    # count scopes keep writing whole numbers.
    actual_count: Mapped[float] = mapped_column(Float)
    expected_count: Mapped[float] = mapped_column(Float)
    absolute_delta: Mapped[float] = mapped_column(Float)
    percent_delta: Mapped[float] = mapped_column()
    details_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    monitoring_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    drift_field: Mapped[str | None] = mapped_column(String(255), nullable=True)
    drift_type: Mapped[str | None] = mapped_column(
        db_enum(AlertDriftType, "alert_drift_type"), nullable=True
    )
    sample_value: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Start of the comparison window (``bucket`` is its end); set only for
    # release regressions. Snapshotted here because ``ReleaseRegression`` rows
    # are rewritten on every scan and would be gone on retry.
    window_from: Mapped[datetime | None] = mapped_column(nullable=True)
    # Incident id derived solely by ``rule_state_closing.correlation_group_id`` (bucket
    # excluded so incidents span buckets). Set on every new item (co-firing is
    # counted per delivery, not by non-nullness). Nullable only for legacy rows
    # served by ``list_deliveries(ungrouped=True)``.
    correlation_group_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)

    # When the collection scored these numbers (or last updated a buffered
    # digest item). Snapshotted because anomaly rows are rewritten each run.
    # ``None`` on older rows.
    detected_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # Prior sent deliveries and first send time for ``correlation_group_id``,
    # snapshotted so retries render identically. ``None`` on older rows;
    # ``0`` and ``None`` on a first delivery.
    group_prior_deliveries: Mapped[int | None] = mapped_column(Integer, nullable=True)
    group_first_delivered_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # Digest window span snapshotted from ``AlertPendingItem``. On digest rows,
    # ``bucket`` and counts hold the peak bucket, ``span_from``/``span_to``
    # bound the latest unbroken run, ``anomalous_buckets`` counts all anomalous
    # buckets, and ``episodes`` counts separate runs. ``None`` on immediate rows.
    span_from: Mapped[datetime | None] = mapped_column(nullable=True)
    span_to: Mapped[datetime | None] = mapped_column(nullable=True)
    anomalous_buckets: Mapped[int | None] = mapped_column(Integer, nullable=True)
    episodes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # User ids (strings) of the owners who know of this item: told by this
    # delivery's notice, or by a notification before it.
    told_user_ids: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")

    delivery: Mapped[AlertDelivery] = relationship(back_populates="items")
