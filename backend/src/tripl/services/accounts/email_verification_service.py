"""Email verification and proof-of-ownership rules.

``users.email_verified_at`` is enforced only when ``DEPLOYMENT_MODE=hosted``
(:func:`verification_required`), blocking unverified sessions outside
``/api/v1/auth/*``; self-hosted accounts start verified.

``users.email_proven_at`` records that someone showed they read the address: a
verification link, a provider sign-in, or a mailed or ``tripl-admin`` reset link.
Self-hosted, the first provider sign-in for an address never proven takes the
account over, unless it is a platform admin (``oidc.accounts.is_unproven``).
Hosted, that check reads ``email_verified_at`` instead.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import tenancy
from tripl.auth_utils import hash_session_token, normalize_email
from tripl.config import settings
from tripl.models.email_verification_token import EmailVerificationToken
from tripl.models.user import User
from tripl.models.user_session import UserSession

# Long enough to survive "I'll click it tomorrow morning"; the link only proves
# the address, it grants no access by itself.
EMAIL_VERIFICATION_TTL_HOURS = 24
# Same generator and width as session, reset and invitation tokens (~256 bits).
EMAIL_VERIFICATION_TOKEN_BYTES = 32

#: The hosted gate's refusal (``api.deps.get_current_user``).
EMAIL_NOT_VERIFIED_MESSAGE = "Email address not verified"
# Identical for unknown / expired / used tokens so confirm never reveals which.
INVALID_VERIFICATION_MESSAGE = "This verification link is invalid or has expired."


def verification_required() -> bool:
    """Whether this instance enforces email verification: multi-tenant only."""
    return tenancy.multi_tenant()


def is_blocked(user: User) -> bool:
    """Whether the hosted gate refuses ``user``: enforced and not yet verified."""
    return verification_required() and user.email_verified_at is None


def build_verification_link(app_base_url: str, raw_token: str) -> str:
    """The SPA's ``/verify-email`` page, which POSTs the token to confirm.

    ``app_base_url`` should be set whenever email is configured; if blank the
    link degrades to a relative path, as the password reset link does.
    """
    return f"{app_base_url.rstrip('/')}/verify-email?token={raw_token}"


def mark_verified(user: User, *, now: datetime | None = None, proven: bool = True) -> bool:
    """Mark ``user`` verified (and proven when ``proven=True``) without flushing.

    Pass ``proven=False`` when ownership was not proved (self-hosted sign-up,
    invitation, or hand-delivered reset) so provider sign-in can reclaim it.
    Never grants platform admin. Returns whether ``email_verified_at`` changed.
    """
    at = now or datetime.now(UTC)
    if proven and user.email_proven_at is None:
        user.email_proven_at = at
    if user.email_verified_at is not None:
        return False
    user.email_verified_at = at
    return True


def grant_listed_platform_admin(user: User) -> bool:
    """Grant ``is_platform_admin`` in hosted mode if ``user.email`` is configured.

    Call only after the owner proves the address (:func:`confirm` or
    ``instance_login.sign_in_verified``). Never call it from sign-up, invitation
    redemption or password reset: someone else can type the address or hold the link
    (an inviter receives the raw invitation link). Returns whether the flag changed.
    """
    if not verification_required() or user.is_platform_admin:
        return False
    if normalize_email(user.email) not in settings.platform_admin_emails:
        return False
    user.is_platform_admin = True
    return True


def _hash_token(raw_token: str) -> str:
    return hash_session_token(raw_token)


async def _delete_tokens_for_user(
    session: AsyncSession, user_id: uuid.UUID, *, exclude_id: uuid.UUID | None = None
) -> None:
    statement = delete(EmailVerificationToken).where(EmailVerificationToken.user_id == user_id)
    if exclude_id is not None:
        statement = statement.where(EmailVerificationToken.id != exclude_id)
    await session.execute(statement.execution_options(synchronize_session=False))


async def issue_token(session: AsyncSession, user: User) -> str:
    """Mint a verification token for ``user`` and return the raw value. Does NOT commit.

    Every earlier token of the user goes first, so only the newest link works
    (a resend supersedes the previous mail, as password resets do).
    """
    await _delete_tokens_for_user(session, user.id)
    raw_token = secrets.token_urlsafe(EMAIL_VERIFICATION_TOKEN_BYTES)
    session.add(
        EmailVerificationToken(
            user_id=user.id,
            token_hash=_hash_token(raw_token),
            expires_at=datetime.now(UTC) + timedelta(hours=EMAIL_VERIFICATION_TTL_HOURS),
        )
    )
    await session.flush()
    return raw_token


async def confirm(
    session: AsyncSession,
    raw_token: str,
    *,
    session_user: User,
    session_token_hash: str,
) -> User:
    """Consume a verification token for ``session_user`` and commit.

    Unknown, expired, used, or foreign tokens raise the same 400. A foreign token
    stays usable for its owner. On success, marks verified, grants hosted
    ``PLATFORM_ADMIN_EMAILS`` and drops sibling tokens. Every other session is signed
    out, because someone else may have signed in before the owner proved the address.
    """
    invalid = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST, detail=INVALID_VERIFICATION_MESSAGE
    )
    row = await session.scalar(
        select(EmailVerificationToken).where(
            EmailVerificationToken.token_hash == _hash_token(raw_token)
        )
    )
    now = datetime.now(UTC)
    if row is None or row.used_at is not None or row.expires_at <= now:
        raise invalid
    if row.user_id != session_user.id:
        raise invalid
    user = await session.get(User, row.user_id)
    if user is None:
        raise invalid
    mark_verified(user, now=now)
    grant_listed_platform_admin(user)
    row.used_at = now
    await _delete_tokens_for_user(session, user.id, exclude_id=row.id)
    await session.execute(
        delete(UserSession)
        .where(
            UserSession.user_id == user.id,
            UserSession.session_token_hash != session_token_hash,
        )
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return user
