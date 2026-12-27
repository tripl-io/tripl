from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Float,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, UUIDMixin
from tripl.models.domain_enums import AnomalyDirection, MetricScopeType
from tripl.models.enum_types import db_enum

# Retention horizon for config-scoped rows of ``MetricAnomaly``, ``MetricBaseline`` and
# ``MetricBreakdownAnomaly``. Project-global ``metric`` rows (NULL ``scan_config_id``) are
# never aged out. The alert-delivery detail reads it too: past the horizon a missing row
# does not mean that a re-score cleared it.
ANOMALY_RETENTION_DAYS = 180


class MetricAnomaly(UUIDMixin, Base):
    __tablename__ = "metric_anomalies"
    __table_args__ = (
        UniqueConstraint(
            "scan_config_id",
            "scope_type",
            "scope_ref",
            "bucket",
            name="uq_metric_anomaly_scope_bucket",
        ),
        Index("ix_metric_anomaly_event_bucket", "event_id", "bucket"),
        Index("ix_metric_anomaly_type_bucket", "event_type_id", "bucket"),
        # Supports ``metric``-scope lookups by ``(scope_ref, bucket)`` where
        # ``scan_config_id`` is NULL.
        Index("ix_metric_anomaly_scope_ref_bucket", "scope_ref", "bucket"),
        # Uniqueness and upsert conflict target for ``metric``-scope rows where
        # ``scan_config_id`` is NULL (distinct in SQL, bypassing the constraint above).
        Index(
            "uq_metric_anomaly_metric_scope",
            "scope_type",
            "scope_ref",
            "bucket",
            unique=True,
            postgresql_where=text("scan_config_id IS NULL"),
            sqlite_where=text("scan_config_id IS NULL"),
        ),
    )

    # NULL for ``metric``-scope rows: catalog metric anomalies are project-global
    # and not tied to a single scan config. Event scopes always set it.
    scan_config_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("scan_configs.id", ondelete="CASCADE"),
        nullable=True,
    )
    scope_type: Mapped[str] = mapped_column(db_enum(MetricScopeType, "metric_scope_type"))
    scope_ref: Mapped[str] = mapped_column(String(64))
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("events.id", ondelete="SET NULL"),
        nullable=True,
    )
    event_type_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("event_types.id", ondelete="SET NULL"),
        nullable=True,
    )
    bucket: Mapped[datetime]
    # Float: catalog metrics carry fractional actuals (ratios/averages); volume
    # scopes keep storing whole counts in the same column.
    actual_count: Mapped[float] = mapped_column(Float)
    expected_count: Mapped[float] = mapped_column(Float)
    stddev: Mapped[float] = mapped_column(Float)
    z_score: Mapped[float] = mapped_column(Float)
    # Floored stddev used as the z-score denominator. The chart band is
    # expected ± sigma_threshold * effective_stddev, so its edge is the detector's
    # z-score threshold. 0 means not recorded: readers fall back to ``stddev``.
    effective_stddev: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    notification_timing: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="immediate"
    )
    # Which detector path produced the row.
    detector_kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="phase")
    direction: Mapped[str] = mapped_column(db_enum(AnomalyDirection, "anomaly_direction"))
    # Set when the bucket falls inside a matching planned event (maintained by
    # ``planned_event_service.retag_planned_anomalies``). Drawn muted and never
    # alerted, notified, or counted as open.
    planned_event_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("planned_events.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
