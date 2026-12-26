from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Float, ForeignKey, Index, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, UUIDMixin


class MetricValue(UUIDMixin, Base):
    """A single collected value of a catalog metric for one time bucket.

    Mirrors ``EventMetric`` but is keyed by ``MetricDefinition`` and stores a
    Float ``value`` (instead of a BigInteger count). ``scan_config_id`` is an
    optional FK used to align ``event_composition`` metrics onto the source
    scan grid; it is left NULL for ``sql`` / ``fact`` metrics that
    collect from their own data source.
    """

    __tablename__ = "metric_values"
    __table_args__ = (
        UniqueConstraint(
            "metric_definition_id",
            "scan_config_id",
            "bucket",
            name="uq_metric_value_def_config_bucket",
        ),
        Index(
            "uq_metric_value_catalog_bucket",
            "metric_definition_id",
            "bucket",
            unique=True,
            postgresql_where=text("scan_config_id IS NULL"),
            sqlite_where=text("scan_config_id IS NULL"),
        ),
        Index("ix_metric_value_def_bucket", "metric_definition_id", "bucket"),
    )

    metric_definition_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("metric_definitions.id", ondelete="CASCADE"),
    )
    scan_config_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("scan_configs.id", ondelete="CASCADE"),
        nullable=True,
    )
    bucket: Mapped[datetime]
    value: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
