from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy import (
    JSON,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.enum_types import db_enum
from tripl.models.plan_branch import default_branch_id

if TYPE_CHECKING:
    from tripl.models.event_field_value import EventFieldValue
    from tripl.models.event_meta_value import EventMetaValue
    from tripl.models.event_tag import EventTag
    from tripl.models.event_type import EventType


class EventStatus(enum.StrEnum):
    draft = "draft"
    in_review = "in_review"
    ready_for_dev = "ready_for_dev"
    implemented = "implemented"
    live = "live"
    deprecated = "deprecated"
    archived = "archived"


_STATUS_RANK: dict[EventStatus, int] = {
    EventStatus.draft: 0,
    EventStatus.in_review: 1,
    EventStatus.ready_for_dev: 2,
    EventStatus.implemented: 3,
    EventStatus.live: 4,
    EventStatus.deprecated: 5,
    EventStatus.archived: 6,
}


def event_status_rank(status: EventStatus) -> int:
    return _STATUS_RANK.get(status, 0)


class Event(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "events"
    __table_args__ = (
        Index("ix_event_project_order", "project_id", "order"),
        Index("ix_event_event_type", "event_type_id"),
        Index("ix_events_last_seen_at", "last_seen_at"),
        # One event per scan identity within an event type, which already belongs to
        # one project and branch. NULL ``source_name`` is not constrained because SQL
        # treats NULLs as distinct. ``name`` is deliberately not unique: events of one
        # type may share it (namesakes), so never identify an event by name alone.
        UniqueConstraint("event_type_id", "source_name", name="uq_event_scan_identity"),
        Index("ix_events_project_branch_status", "project_id", "branch_id", "status"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    branch_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("plan_branches.id", ondelete="CASCADE"), index=True, default=default_branch_id
    )
    event_type_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("event_types.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(500))
    # Optional human label shown beside ``name``. Empty by default; never falls
    # back to or overrides scan identity.
    title: Mapped[str] = mapped_column(String(500), default="", server_default="")
    # Presence rate from which a scanned JSON property is suggested as required.
    # A required property seen below this rate opens a ``missing_required`` drift.
    # NULL uses ``core.property_drift.DEFAULT_REQUIRED_PRESENCE``.
    required_presence_threshold: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    # Stable scan identity derived from the scan's ``event_name_format``.
    # Dedup and metric matching key on this (not ``name``) so renames do not
    # create duplicates. NULL for API-authored events until adopted by a scan.
    source_name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[str] = mapped_column(
        db_enum(EventStatus, "event_status"),
        default=EventStatus.draft,
        server_default=EventStatus.draft.value,
        nullable=False,
    )
    sunset_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # Replacement event read by the lifecycle watch and migration endpoint.
    # Uses SET NULL so deleting a successor keeps the predecessor. No ORM
    # ``relationship()`` because branch deep-copy orders self-FK writes explicitly.
    superseded_by_event_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("events.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Main-branch row id stamped by ``deep_copy_plan_to_branch`` so diff, merge,
    # revert, and discussions pair namesake events reliably (NULL on main and on
    # branch-created rows). Intentionally NOT a foreign key: ``ON DELETE SET NULL``
    # would erase the origin when main deletes the row and break merge detection.
    origin_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # Earliest metric bucket that counted this event.
    # ``metrics.collect._bump_event_last_seen`` may only move it to an earlier time.
    # NULL on branch copies, which read their main twin's value via
    # ``event_service._attach_first_seen``.
    first_seen_at: Mapped[datetime | None] = mapped_column(nullable=True)
    metric_breakdown_columns: Mapped[list[str]] = mapped_column(
        JSON,
        default=list,
        server_default="[]",
    )
    # Per-event ownership (nullable) and review state. Owner is resolved to a
    # user by the frontend from its own users list; we keep only the id here.
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    reviewed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )

    event_type: Mapped[EventType] = relationship(lazy="selectin")
    field_values: Mapped[list[EventFieldValue]] = relationship(
        back_populates="event", cascade="all, delete-orphan", lazy="selectin"
    )
    meta_values: Mapped[list[EventMetaValue]] = relationship(
        back_populates="event", cascade="all, delete-orphan", lazy="selectin"
    )
    tags: Mapped[list[EventTag]] = relationship(
        back_populates="event", cascade="all, delete-orphan", lazy="selectin"
    )
