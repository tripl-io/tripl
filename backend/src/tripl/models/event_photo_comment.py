from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, Text
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin
from tripl.models.domain_enums import EventCommentStatus
from tripl.models.enum_types import db_enum

EVENT_COMMENT_STATUS_OPEN = EventCommentStatus.open.value
EVENT_COMMENT_STATUS_RESOLVED = EventCommentStatus.resolved.value
EVENT_COMMENT_STATUS_SNOOZED = EventCommentStatus.snoozed.value


class EventPhotoComment(UUIDMixin, TimestampMixin, Base):
    """Threaded comment anchored on either one photo or one event (never both).

    Not part of the approval hash or search. Plan snapshots and branch copies include
    photo threads but must not include event threads, so their queries filter on
    ``photo_id``. A branch merge moves event threads to main with
    ``plan_branch_merge_service._hand_over_event_discussions``.
    """

    __tablename__ = "event_photo_comments"
    __table_args__ = (
        CheckConstraint(
            "(photo_id IS NULL) <> (event_id IS NULL)",
            name="ck_event_photo_comment_one_anchor",
        ),
        Index("ix_event_photo_comment_photo_created", "photo_id", "created_at"),
        # The catalog filter asks "which events have an unanswered question",
        # which is this index's exact shape: anchored on an event, top-level,
        # not yet resolved.
        Index("ix_event_photo_comment_event_status", "event_id", "status"),
    )

    photo_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("event_photos.id", ondelete="CASCADE"), nullable=True
    )
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), nullable=True
    )
    # Self-FK for threaded replies. NULL = top-level comment.
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("event_photo_comments.id", ondelete="CASCADE"), nullable=True
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    body: Mapped[str] = mapped_column(Text)

    # Resolution state applies only to top-level comments (replies reject
    # actions in the service). Lapsed ``snoozed_until`` values evaluate as open
    # at read time with no background sweep.
    status: Mapped[str] = mapped_column(
        db_enum(EventCommentStatus, "event_comment_status"),
        default=EVENT_COMMENT_STATUS_OPEN,
        server_default=EVENT_COMMENT_STATUS_OPEN,
        nullable=False,
    )
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    snoozed_until: Mapped[datetime | None] = mapped_column(nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(nullable=True)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
