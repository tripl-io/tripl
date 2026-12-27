from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy import BigInteger, ForeignKey, Index, Integer, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin


class EventFieldObservation(UUIDMixin, TimestampMixin, Base):
    """Several values a scan saw for one field of a main-branch event.

    Kept apart from ``event_field_values`` because every save replaces those rows.
    Branches read the main twin's row via ``event_field_observation_service``. A run
    replaces the rows of the events it observed, and deletes a row when it saw only
    one value. Counts are never summed across runs because scan windows overlap.
    """

    __tablename__ = "event_field_observations"
    __table_args__ = (
        UniqueConstraint("event_id", "field_definition_id", name="uq_event_field_observation"),
        Index("ix_event_field_observations_project", "project_id"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))
    field_definition_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("field_definitions.id", ondelete="CASCADE")
    )
    scan_config_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("scan_configs.id", ondelete="SET NULL"), nullable=True
    )
    #: ``[{"value": str, "count": int | None}, ...]``, busiest first; a ``None``
    #: count means the adapter returned no row counts for that value.
    values: Mapped[list[dict[str, Any]]] = mapped_column(sa.JSON, default=list, server_default="[]")
    #: Distinct values seen, including those past the 20 kept in ``values``.
    distinct_count: Mapped[int] = mapped_column(Integer)
    #: Sum of every value's count; NULL when any count was unknown.
    total_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    observed_at: Mapped[datetime]
