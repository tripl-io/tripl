from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, Integer, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tripl.models.base import Base, TimestampMixin, UtcDateTime, UUIDMixin

if TYPE_CHECKING:
    from tripl.models.user_session import UserSession


class User(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password_hash: Mapped[str] = mapped_column(Text)
    # Operator of the whole instance, independent of any organization role (F20).
    # Grants the operator settings (``api.deps.require_platform_admin``) and no
    # organization or project access at all.
    is_platform_admin: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # When the account counts as owning ``email`` (F20 hosted sign-up): a
    # verification link, a provider sign-in, or a password reset confirmed;
    # self-hosted, also at creation. Stored in both deployment modes, ENFORCED
    # only when ``DEPLOYMENT_MODE=hosted`` (``api.deps.get_current_user``).
    email_verified_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    # When someone actually showed they read ``email``: a provider-verified
    # sign-in, a confirmed verification link, or a confirmed password reset that
    # reached the address. Unlike ``email_verified_at``, never set by a
    # self-hosted sign-up, an invitation (the inviter holds the link) or a reset
    # link an owner or admin handed over. A self-hosted account never proven is
    # taken over by the first provider-verified sign-in for its address
    # (``oidc.accounts.is_unproven``). Not exposed in any API response.
    email_proven_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
    # Incremented on account takeover (``oidc.accounts.reclaim``) and password
    # reset so any session or API key minted with an older epoch (e.g. by a
    # request already authenticated before the reset/takeover committed) is
    # rejected. Not exposed in any API response.
    credential_epoch: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )

    sessions: Mapped[list[UserSession]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="selectin"
    )
