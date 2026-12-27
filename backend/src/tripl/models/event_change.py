from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin


class EventChange(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "event_changes"
    __table_args__ = (Index("ix_event_changes_event_id", "event_id"),)

    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    #: Tracked attribute name or keyed ``field:<name>`` / ``meta:<name>`` entry
    #: (``event_service._record_keyed_changes`` and ``eventHistory.ts``). Sized
    #: to 255 because 100-char field/meta names plus prefix exceed 100 chars.
    field: Mapped[str] = mapped_column(String(255))
    old_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: ``"scan"`` (``EVENT_CHANGE_SOURCE_SCAN``) for worker transitions, or NULL
    #: for human edits. Check this instead of ``user_id IS NULL`` because
    #: deleted users also leave ``user_id`` NULL.
    source: Mapped[str | None] = mapped_column(String(32), nullable=True)


#: ``EventChange.source`` of a data-driven transition written by the metrics
#: worker (auto-live and the other lifecycle transitions that are a DATA FACT
#: rather than a plan edit).
EVENT_CHANGE_SOURCE_SCAN = "scan"

# How the history and the activity rail name the author of a change whose
# ``source`` is ``EVENT_CHANGE_SOURCE_SCAN``: what a reader sees instead of an
# email.
SCAN_AUTHOR_LABEL = "tripl (scan)"


def create_event_change(
    *,
    event_id: uuid.UUID,
    user_id: uuid.UUID | None,
    field: str,
    old_value: str | None,
    new_value: str | None,
    source: str | None = None,
) -> EventChange:
    now = datetime.now(UTC)
    return EventChange(
        event_id=event_id,
        user_id=user_id,
        field=field,
        old_value=old_value,
        new_value=new_value,
        source=source,
        created_at=now,
        updated_at=now,
    )
