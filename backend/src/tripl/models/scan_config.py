from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    JSON,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.domain_enums import ScanInterval
from tripl.models.enum_types import db_enum
from tripl.models.project_anomaly_settings import (
    DEFAULT_ANOMALY_DETECTION_ENABLED,
    DEFAULT_BASELINE_WINDOW_BUCKETS,
    DEFAULT_DETECT_SCOPE,
    DEFAULT_MIN_EXPECTED_COUNT,
    DEFAULT_MIN_HISTORY_BUCKETS,
    DEFAULT_SIGMA_THRESHOLD,
)

if TYPE_CHECKING:
    from tripl.models.data_source import DataSource
    from tripl.models.event_type import EventType
    from tripl.models.scan_job import ScanJob


class ScanConfig(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "scan_configs"
    __table_args__ = (
        UniqueConstraint("data_source_id", "name", name="uq_scan_config_ds_name"),
        Index("ix_scan_config_project", "project_id"),
    )

    data_source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("data_sources.id", ondelete="CASCADE")
    )
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    event_type_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("event_types.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(255))
    base_query: Mapped[str] = mapped_column(Text)
    event_type_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    time_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    event_name_format: Mapped[str | None] = mapped_column(String(500), nullable=True)
    json_value_paths: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")
    # Setup preset: ``custom`` or ``event_properties`` (derives format, JSON
    # paths, type column, and group rules via ``core.scan_setup_preset``).
    # ``event_name_column`` and ``properties_column`` are NULL on custom configs.
    setup_preset: Mapped[str] = mapped_column(String(32), default="custom", server_default="custom")
    event_name_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    properties_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # String columns parsed as JSON on read (``core.json_string_columns``;
    # ClickHouse and BigQuery only).
    json_string_columns: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")
    event_group_rules: Mapped[list[dict[str, object]]] = mapped_column(
        JSON,
        default=list,
        server_default="[]",
    )
    metric_breakdown_columns: Mapped[list[str]] = mapped_column(
        JSON,
        default=list,
        server_default="[]",
    )
    metric_breakdown_values_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    distribution_drift_fields: Mapped[list[str]] = mapped_column(
        JSON,
        default=list,
        server_default="[]",
    )
    cardinality_threshold: Mapped[int] = mapped_column(Integer, default=100)
    interval: Mapped[str | None] = mapped_column(
        db_enum(ScanInterval, "scan_interval"), nullable=True
    )
    # When ``interval`` last changed. Editing the interval purges no stored
    # bucket, and ``EventMetric`` has no interval column, so the old grid's rows
    # stay in the table; the anomaly detector starts its history at this instant
    # (floored to the new grid) so it never builds a baseline from the old
    # grid's counts. NULL means "never changed": every stored row is on the grid.
    interval_changed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # Splits the metrics collection window into interval-aligned chunks so a long
    # replay runs several bounded warehouse queries instead of one that times out.
    # Must be >= ``interval``; NULL means "scan the whole window in one query".
    replay_chunk_interval: Mapped[str | None] = mapped_column(
        db_enum(ScanInterval, "scan_interval"), nullable=True
    )
    # Optional lookback for manual scan/preview catalog sync. Scheduled metrics
    # catalog sync uses the collection window when this is unset.
    scan_lookback_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # What a scan does with an identity no catalog event answers to: true adds
    # it as a new ``in_review`` event; false adds no event (the plan is the
    # authority) and the metrics collection files the identity in the
    # reconciliation inbox as a shadow candidate. Event types and fields are
    # added either way: the collection counts the volume under them.
    auto_create_events: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # Optional override for GROUP BY ALL scan query row cap.
    scan_row_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Optional override for time-bucketed replay/metrics query row caps.
    metrics_row_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Optional column holding the app/build version (e.g. "2.10.0"). When set,
    # per-version metric series are collected and release regressions detected.
    # NULL means version observation is fully disabled (e.g. web scans with no
    # app version) and the whole version pipeline is inert.
    app_version_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Optional per-scan regex; version strings matching it are treated as
    # pre-release/dev builds — excluded from "latest" and given a retention slot
    # only after released versions, exactly like a SemVer pre-release tag (which
    # is always excluded regardless of this column). NULL means only the SemVer
    # default applies. An invalid regex is ignored at read time so it can never
    # crash a scan.
    app_version_prerelease_pattern: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Optional per-scan override for the activation traffic-share floor: the
    # fraction of total traffic a release must hold (over consecutive buckets) to
    # count as "active". NULL falls back to the system default (0.05).
    app_version_active_share_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Optional column holding the client platform (e.g. "ios"/"android"/"web").
    # When set, it is collected as a scan-level breakdown so platform values land
    # in EventMetricBreakdown — powering the per-event platform presence matrix
    # and per-platform volume anomalies. NULL means no platform dimension.
    platform_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    anomaly_detection_enabled: Mapped[bool] = mapped_column(
        Boolean, default=DEFAULT_ANOMALY_DETECTION_ENABLED
    )
    detect_project_total: Mapped[bool] = mapped_column(Boolean, default=DEFAULT_DETECT_SCOPE)
    detect_event_types: Mapped[bool] = mapped_column(Boolean, default=DEFAULT_DETECT_SCOPE)
    detect_events: Mapped[bool] = mapped_column(Boolean, default=DEFAULT_DETECT_SCOPE)
    baseline_window_buckets: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_BASELINE_WINDOW_BUCKETS
    )
    min_history_buckets: Mapped[int] = mapped_column(Integer, default=DEFAULT_MIN_HISTORY_BUCKETS)
    sigma_threshold: Mapped[float] = mapped_column(Float, default=DEFAULT_SIGMA_THRESHOLD)
    min_expected_count: Mapped[int] = mapped_column(Integer, default=DEFAULT_MIN_EXPECTED_COUNT)
    # Source freshness timestamps: ``last_event_at`` is the newest non-empty
    # bucket start (monotonic, never moves backwards) and ``last_collection_at``
    # is when the last scheduled collection finished. Status is computed in
    # ``services.scans.source_freshness``.
    last_event_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_collection_at: Mapped[datetime | None] = mapped_column(nullable=True)

    data_source: Mapped[DataSource] = relationship(back_populates="scan_configs")
    event_type: Mapped[EventType | None] = relationship()

    # Keep lazy (never ``lazy="selectin"``): ``scan_jobs`` grows unboundedly
    # per config and nothing reads this attribute (job reads query ``ScanJob``
    # directly). Retained only for ORM delete cascades in
    # ``scan_service.delete_scan_config``; keep ``cascade="all, delete-orphan"``
    # with ``passive_deletes`` off so SQLite test engines without FK cascades
    # still delete child jobs.
    scan_jobs: Mapped[list[ScanJob]] = relationship(
        back_populates="scan_config", cascade="all, delete-orphan"
    )
