from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, Integer, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tripl.models.base import Base, TimestampMixin, UUIDMixin

if TYPE_CHECKING:
    from tripl.models.user_session import UserSession


class User(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password_hash: Mapped[str] = mapped_column(Text)
    # Instance operator flag independent of organization roles. Grants operator
    # settings (``api.deps.require_platform_admin``) and no org/project access.
    is_platform_admin: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # Set when email ownership is accepted: a verification link, a provider sign-in,
    # a password reset, self-hosted creation or a platform-admin grant from
    # ``tripl-admin``. Enforced only when
    # ``DEPLOYMENT_MODE=hosted`` (``api.deps.get_current_user``).
    email_verified_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # Set by a provider-verified sign-in, a verification link, or an emailed or
    # ``tripl-admin`` password reset. Never set by self-hosted sign-up, an
    # invitation, or a reset link an owner or admin handed over. While NULL on a
    # self-hosted instance, a provider-verified sign-in takes the account over,
    # unless it is a platform admin (``oidc.accounts.is_unproven``). Never exposed
    # via API.
    email_proven_at: Mapped[datetime | None] = mapped_column(nullable=True)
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
