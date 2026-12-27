from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Float, ForeignKey, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, UUIDMixin


class MetricAnomalyAttribution(UUIDMixin, Base):
    """Per-anomaly contribution breakdown stored at detection time (cascades on delete).

    ``columns`` holds up to three breakdown splits from
    ``tripl.core.analyzers.attribution``; ``release`` holds the activating
    release dict or NULL.
    """

    __tablename__ = "metric_anomaly_attributions"
    __table_args__ = (UniqueConstraint("anomaly_id", name="uq_metric_anomaly_attribution_anomaly"),)

    anomaly_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("metric_anomalies.id", ondelete="CASCADE"),
    )
    delta: Mapped[float] = mapped_column(Float)
    columns: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list, server_default="[]"
    )
    release: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    computed_at: Mapped[datetime] = mapped_column(server_default=func.now())
