from __future__ import annotations

import uuid

from sqlalchemy import Boolean, Float, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin

# Default detector sensitivity shared by project settings and ``ScanConfig``.
# 4.0 sigma and 50 expected events prevent marginal low-volume swings from
# flooding mature projects with noise; projects can override in Detection settings.
DEFAULT_SIGMA_THRESHOLD = 4.0
DEFAULT_MIN_EXPECTED_COUNT = 50

# Default wall-clock window during which an anomaly counts as an open signal
# (matching ``services/signals/monitoring_utils.RECENT_SIGNAL_WINDOW``).
DEFAULT_RECENT_SIGNAL_WINDOW_HOURS = 24

# Wall-clock allowance for the warehouse to finish delivering a bucket before
# its value is scored. ``services.scans.source_freshness.DEFAULT_SETTLING`` is built
# from it, for a project that stores no allowance of its own.
# 0 disables the hold-back entirely (score every collected bucket immediately).
DEFAULT_ANOMALY_INGESTION_SETTLING_MINUTES = 120

# The remaining dials; once detection is on, every scope is scored. The columns
# take their defaults from here, and so does the settings read of a project with
# no row. A new project gets a row with detection on at creation
# (``project_anomaly_settings_service.enable_for_new_project``); the False below
# is what a project created before that, and never saved, still reads as.
DEFAULT_ANOMALY_DETECTION_ENABLED = False
DEFAULT_DETECT_SCOPE = True
DEFAULT_BASELINE_WINDOW_BUCKETS = 14
DEFAULT_MIN_HISTORY_BUCKETS = 7


class ProjectAnomalySettings(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "project_anomaly_settings"
    __table_args__ = (UniqueConstraint("project_id", name="uq_project_anomaly_settings_project"),)

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
    )
    anomaly_detection_enabled: Mapped[bool] = mapped_column(
        Boolean, default=DEFAULT_ANOMALY_DETECTION_ENABLED
    )
    detect_project_total: Mapped[bool] = mapped_column(Boolean, default=DEFAULT_DETECT_SCOPE)
    detect_event_types: Mapped[bool] = mapped_column(Boolean, default=DEFAULT_DETECT_SCOPE)
    detect_events: Mapped[bool] = mapped_column(Boolean, default=DEFAULT_DETECT_SCOPE)
    # Run anomaly detection over user-defined catalog metric series. On by
    # default (like the other detect_* scopes); delivery is still opt-in via the
    # alert rule's ``include_metrics`` flag.
    detect_metrics: Mapped[bool] = mapped_column(
        Boolean, default=DEFAULT_DETECT_SCOPE, server_default="true"
    )
    # Score volume and parity per value of the scan's platform column (other
    # breakdown columns and release regressions run regardless). Not exposed in
    # the settings API; disabled only by the demo seeder to cut seasonal-fit load.
    detect_platform_breakdowns: Mapped[bool] = mapped_column(
        Boolean, default=DEFAULT_DETECT_SCOPE, server_default="true"
    )
    baseline_window_buckets: Mapped[int] = mapped_column(
        Integer, default=DEFAULT_BASELINE_WINDOW_BUCKETS
    )
    min_history_buckets: Mapped[int] = mapped_column(Integer, default=DEFAULT_MIN_HISTORY_BUCKETS)
    sigma_threshold: Mapped[float] = mapped_column(Float, default=DEFAULT_SIGMA_THRESHOLD)
    min_expected_count: Mapped[int] = mapped_column(Integer, default=DEFAULT_MIN_EXPECTED_COUNT)
    # Wall-clock hours an anomaly can stay an open signal. Coarse scans use three
    # scan intervals when that is longer (``monitoring_utils._freshness_horizon``).
    recent_signal_window_hours: Mapped[int] = mapped_column(
        Integer,
        default=DEFAULT_RECENT_SIGNAL_WINDOW_HOURS,
        server_default="24",
    )
    # Hold back freshly collected buckets from anomaly emission for this many
    # wall-clock minutes so late warehouse rows can settle.
    anomaly_ingestion_settling_minutes: Mapped[int] = mapped_column(
        Integer,
        default=DEFAULT_ANOMALY_INGESTION_SETTLING_MINUTES,
        server_default="120",
    )
    # ISO 3166-1 alpha-2 country code for public-holiday planned events, or
    # NULL for none. Synced by ``holiday_calendar``.
    holiday_country: Mapped[str | None] = mapped_column(String(2), nullable=True)
