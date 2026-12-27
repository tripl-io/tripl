from __future__ import annotations

import uuid

from sqlalchemy import Float, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.domain_enums import MetricScopeType
from tripl.models.enum_types import db_enum

# Step, floor and cap of the false-positive ratchet, applied by
# ``alerting_deliveries.tune_false_positive_scopes`` when an incident or a signal is
# marked false positive. Detection reads only the stored results. The sigma floor
# applies before the step, the count floor after it.
RATCHET_SIGMA_STEP = 0.5
RATCHET_SIGMA_FLOOR = 3.0
RATCHET_SIGMA_CAP = 10.0
RATCHET_MIN_COUNT_STEP = 5
RATCHET_MIN_COUNT_FLOOR = 10
RATCHET_MIN_COUNT_CAP = 1000

# Scopes whose detection reads ``sigma_threshold`` and ``min_expected_count``
# in ``detect_anomalies``. Drift and release-regression scopes use other models
# and must not ratchet volume detection.
RATCHETABLE_SCOPE_TYPES = frozenset(
    {
        MetricScopeType.project_total.value,
        MetricScopeType.event_type.value,
        MetricScopeType.event.value,
        MetricScopeType.metric.value,
    }
)


def ratchet_sigma_threshold(current: float | None) -> float:
    return min(
        max(float(current or RATCHET_SIGMA_FLOOR), RATCHET_SIGMA_FLOOR) + RATCHET_SIGMA_STEP,
        RATCHET_SIGMA_CAP,
    )


def ratchet_min_expected_count(current: int | None) -> int:
    return min(
        max(int(current or 0) + RATCHET_MIN_COUNT_STEP, RATCHET_MIN_COUNT_FLOOR),
        RATCHET_MIN_COUNT_CAP,
    )


class AnomalyScopeOverride(UUIDMixin, TimestampMixin, Base):
    """Per-scope detector sensitivity set by the false-positive ratchet.

    Keyed by ``(project_id, scan_config_id, scope_type, scope_ref)`` with NULL
    ``scan_config_id`` for project-global ``metric`` scopes. Values are
    absolute replacements for project settings; deleting the row restores them.
    """

    __tablename__ = "anomaly_scope_overrides"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "scan_config_id",
            "scope_type",
            "scope_ref",
            name="uq_anomaly_scope_override_scope",
        ),
        # SQL treats NULLs as DISTINCT, so the composite constraint above never
        # fires for ``metric``-scope rows (NULL scan_config_id) and two clicks on
        # the same metric would insert twice. This partial unique index excludes
        # the NULL column and only covers the NULL space, exactly as
        # ``uq_metric_anomaly_metric_scope`` does for MetricAnomaly.
        Index(
            "uq_anomaly_scope_override_metric_scope",
            "project_id",
            "scope_type",
            "scope_ref",
            unique=True,
            postgresql_where=text("scan_config_id IS NULL"),
            sqlite_where=text("scan_config_id IS NULL"),
        ),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
    )
    # NULL for ``metric`` scope (project-global catalog series). Every other
    # scope partitions by config, like the anomaly rows themselves.
    scan_config_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("scan_configs.id", ondelete="CASCADE"),
        nullable=True,
    )
    scope_type: Mapped[str] = mapped_column(db_enum(MetricScopeType, "metric_scope_type"))
    scope_ref: Mapped[str] = mapped_column(String(64))
    # Human label captured at ratchet time so Detection settings can name the
    # scope without joining events / event types / metric definitions, and so a
    # deleted event still reads as something other than a bare UUID.
    scope_name: Mapped[str] = mapped_column(String(255), default="", server_default="")
    sigma_threshold: Mapped[float] = mapped_column(Float)
    min_expected_count: Mapped[int] = mapped_column(Integer)
    false_positive_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
