from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from tripl.models.base import Base, TimestampMixin, UUIDMixin


class EmailVerificationToken(UUIDMixin, TimestampMixin, Base):
    """Single-use, time-limited token proving email ownership.

    Stores only the keyed HMAC-SHA256 digest (``auth_utils.hash_session_token``),
    never the raw token. ``used_at`` enforces single use; rows cascade on user
    delete and are cleared in ``email_verification_service``.
    """

    __tablename__ = "email_verification_tokens"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(index=True)
    used_at: Mapped[datetime | None] = mapped_column(nullable=True)
