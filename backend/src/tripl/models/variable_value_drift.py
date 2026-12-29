from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy import ForeignKey, Index, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tripl.models.base import Base, UUIDMixin
from tripl.models.domain_enums import SchemaDriftStatus
from tripl.models.enum_types import db_enum
from tripl.models.schema_drift import SCHEMA_DRIFT_STATUS_OPEN

if TYPE_CHECKING:
    from tripl.models.event import Event
    from tripl.models.variable import Variable


class VariableValueDriftScan(Base):
    """What one scan config last saw of a :class:`VariableValueDrift`.

    A scan that stops seeing the values keeps its row; readers judge ``last_seen_at``
    (``drift_ownership.current_owner_clause``). It goes once its values are documented.
    """

    __tablename__ = "variable_value_drift_scans"
    __table_args__ = (Index("ix_variable_value_drift_scans_scan_config_id", "scan_config_id"),)

    variable_value_drift_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("variable_value_drifts.id", ondelete="CASCADE"), primary_key=True
    )
    scan_config_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scan_configs.id", ondelete="CASCADE"), primary_key=True
    )
    last_seen_at: Mapped[datetime] = mapped_column(server_default=func.now())
    observed_values: Mapped[list[str]] = mapped_column(sa.JSON, default=list, server_default="[]")


class VariableValueDrift(UUIDMixin, Base):
    """Observed variable values outside the documented allowed values, per event.

    ``observed_values`` joins the values of every scan that saw some within the
    retention window; ``scans`` holds each scan's own.
    Scans refresh the row and keep a snoozed or false-positive ``status``. An
    ``accepted`` row is frozen: its ``observed_values`` are the accepted set. A
    novel value outside that set, or since removed from the documented ones, reopens it.
    """

    __tablename__ = "variable_value_drifts"
    __table_args__ = (
        UniqueConstraint("variable_id", "event_id", name="uq_variable_value_drift_context"),
        Index("ix_variable_value_drifts_project_detected", "project_id", "detected_at"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    variable_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("variables.id", ondelete="CASCADE"), index=True
    )
    event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    observed_values: Mapped[list[str]] = mapped_column(sa.JSON, default=list, server_default="[]")
    status: Mapped[str] = mapped_column(
        db_enum(SchemaDriftStatus, "schema_drift_status"),
        default=SCHEMA_DRIFT_STATUS_OPEN,
        server_default=SCHEMA_DRIFT_STATUS_OPEN,
    )
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    snoozed_until: Mapped[datetime | None] = mapped_column(nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(nullable=True)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    detected_at: Mapped[datetime] = mapped_column(server_default=func.now())

    variable: Mapped[Variable] = relationship(lazy="selectin")
    event: Mapped[Event] = relationship(lazy="selectin")
    scans: Mapped[list[VariableValueDriftScan]] = relationship(
        lazy="selectin", cascade="all, delete-orphan", passive_deletes=True
    )

    @property
    def variable_name(self) -> str:
        return self.variable.name

    @property
    def event_name(self) -> str:
        return self.event.name

    @property
    def scan_config_ids(self) -> list[uuid.UUID]:
        return sorted((scan.scan_config_id for scan in self.scans), key=str)
