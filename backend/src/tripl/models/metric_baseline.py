from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Float, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, UUIDMixin
from tripl.models.domain_enums import MetricScopeType
from tripl.models.enum_types import db_enum


class MetricBaseline(UUIDMixin, Base):
    """Per-bucket expected value and floored stddev for every scored scan bucket.

    Covers scan-scoped series (``project_total``, ``event_type``, ``event``)
    whether flagged or not. Stored separately from ``event_metrics`` because
    ``project_total`` has no single metric row.
    """

    __tablename__ = "metric_baselines"
    __table_args__ = (
        # Also the read index: the chart asks for one scope over a bucket range.
        UniqueConstraint(
            "scan_config_id",
            "scope_type",
            "scope_ref",
            "bucket",
            name="uq_metric_baseline_scope_bucket",
        ),
    )

    scan_config_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scan_configs.id", ondelete="CASCADE"),
    )
    scope_type: Mapped[str] = mapped_column(db_enum(MetricScopeType, "metric_scope_type"))
    scope_ref: Mapped[str] = mapped_column(String(64))
    bucket: Mapped[datetime]
    expected_count: Mapped[float] = mapped_column(Float)
    effective_stddev: Mapped[float] = mapped_column(Float)
    # Why a bucket outside the band carries no anomaly row: ``sparse_low`` or
    # ``usual_burst`` (see ``core/analyzers/_sparse_series.py``). NULL on every
    # bucket the band alone explains.
    unflagged_reason: Mapped[str | None] = mapped_column(String(32), default=None)
