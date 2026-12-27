from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.alert_delivery_item import SCOPE_NAME_MAX_LEN
from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.domain_enums import AlertDriftType, AnomalyDirection, MetricScopeType
from tripl.models.enum_types import db_enum


class AlertPendingItem(UUIDMixin, TimestampMixin, Base):
    """Alert signal buffered for a destination's next scheduled digest window.

    Not a held ``AlertDelivery``: the stranded-delivery reaper would send it early.
    The flush deletes a row in the transaction that creates its delivery. Disabling the
    destination and the 14-day sweep drop rows unsent. Clearing the cadence drops only
    scopes never notified, which immediate dispatch re-sends. The flush drains the rest.
    Values are copied because each collection rewrites the anomaly rows.
    """

    __tablename__ = "alert_pending_items"
    __table_args__ = (
        # One buffered row per incident (``correlation_group_id`` key plus
        # destination): repeated firings in the same direction collapse into
        # one digest line, while opposite directions stay separate incidents.
        # Maintained by ``dispatch._buffer_pending_items``.
        UniqueConstraint(
            "destination_id",
            "rule_id",
            "scan_config_id",
            "scope_type",
            "scope_ref",
            "direction",
            name="uq_alert_pending_item_scope",
        ),
        # Covers project-global scopes (``alerting_matching.PROJECT_GLOBAL_SCOPE_TYPES``),
        # which store NULL ``scan_config_id``. SQL treats NULLs as distinct, so without
        # this index each scan config would buffer its own copy. It is the upsert target
        # (``dispatch._PENDING_ITEM_METRIC_CONFLICT_KEYS``). Keep ``sqlite_where``: without
        # it the SQLite test schema would apply this index to config-scoped rows too.
        Index(
            "uq_alert_pending_item_metric_scope",
            "destination_id",
            "rule_id",
            "scope_type",
            "scope_ref",
            "direction",
            unique=True,
            postgresql_where=text("scan_config_id IS NULL"),
            sqlite_where=text("scan_config_id IS NULL"),
        ),
        # Supports the 14-day age sweep by recency.
        Index("ix_alert_pending_item_updated", "updated_at"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
    )
    destination_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("alert_destinations.id", ondelete="CASCADE"),
    )
    rule_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("alert_rules.id", ondelete="CASCADE"),
    )
    # Firing scan config. NULL for project-global scopes
    # (``rule_state_closing.scope_partition_id``), so deleting a config does not drop their
    # held alerts. The flush picks a config to render them with through
    # ``project_id`` (``alert_flush._build_digest``).
    scan_config_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("scan_configs.id", ondelete="CASCADE"),
        nullable=True,
    )
    scan_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("scan_jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Provenance only; never dereferenced because source anomaly rows are replaced.
    source_anomaly_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)

    # ── The AlertMatchCandidate snapshot ──────────────────────────────────
    scope_type: Mapped[str] = mapped_column(db_enum(MetricScopeType, "metric_scope_type"))
    scope_ref: Mapped[str] = mapped_column(String(64))
    # Shares ``SCOPE_NAME_MAX_LEN`` with ``AlertDeliveryItem.scope_name``
    # because ``alert_flush._build_digest`` copies this value directly.
    scope_name: Mapped[str] = mapped_column(String(SCOPE_NAME_MAX_LEN))
    # CASCADE (unlike ``AlertDeliveryItem``'s SET NULL): pre-delivery alerts
    # for deleted or merged events must not be sent. Listed in
    # ``DELIBERATELY_CASCADES`` in ``tests/test_event_fk_classification.py``.
    event_type_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("event_types.id", ondelete="CASCADE"),
        nullable=True,
    )
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"),
        nullable=True,
    )
    bucket: Mapped[datetime]
    direction: Mapped[str] = mapped_column(db_enum(AnomalyDirection, "anomaly_direction"))
    actual_count: Mapped[float] = mapped_column(Float)
    expected_count: Mapped[float] = mapped_column(Float)
    drift_field: Mapped[str | None] = mapped_column(String(255), nullable=True)
    drift_type: Mapped[str | None] = mapped_column(
        db_enum(AlertDriftType, "alert_drift_type"), nullable=True
    )
    sample_value: Mapped[str | None] = mapped_column(String(500), nullable=True)
    window_from: Mapped[datetime | None] = mapped_column(nullable=True)

    # Stamped at buffer time using ``rule_state_closing.scope_partition_id`` and copied
    # verbatim at flush; never recomputed at flush so inbox acknowledgements
    # always match the buffered incident id.
    correlation_group_id: Mapped[uuid.UUID] = mapped_column(Uuid)

    # Number of collections that re-offered this scope while buffered.
    observation_count: Mapped[int] = mapped_column(Integer, default=1, server_default="1")

    # ── The incident's shape inside the window ────────────────────────────
    # ``bucket`` and counts above hold the latest reading; the columns below
    # preserve span and peak across upserts in ``dispatch._buffer_pending_items``.
    # ``run_started_at`` is the start of the latest unbroken anomalous run.
    run_started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # Peak bucket across the whole window (largest move in ``direction``),
    # ranked by ``peak_score`` (``dispatch._peak_score``, never rendered).
    peak_bucket: Mapped[datetime | None] = mapped_column(nullable=True)
    peak_actual_count: Mapped[float | None] = mapped_column(Float, nullable=True)
    peak_expected_count: Mapped[float | None] = mapped_column(Float, nullable=True)
    peak_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Distinct anomalous buckets seen while the row waited, and the number of
    # separate runs they formed. A re-collection of the same bucket counts once.
    anomalous_bucket_count: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    episode_count: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
