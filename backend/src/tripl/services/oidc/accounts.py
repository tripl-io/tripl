"""Taking over an account nobody proved the address of, for a provider-verified sign-in.

A hosted sign-up can sit unverified, and a self-hosted password sign-up is
never asked to prove its address: someone typed an address they may not own.
When a provider later vouches for that address (Google, an organization's
identity provider, SCIM), the person it vouches for takes the account over
clean, and whoever registered it loses everything they held.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import tenancy
from tripl.models.api_key import ApiKey
from tripl.models.email_verification_token import EmailVerificationToken
from tripl.models.password_reset_token import PasswordResetToken
from tripl.models.user import User
from tripl.models.user_session import UserSession
from tripl.services.oidc.flow import unusable_password_hash


def is_unclaimed(user: User) -> bool:
    """An account nobody has proved the address of: a hosted sign-up still unverified.

    Self-hosted accounts are verified at creation, and a platform admin is
    never treated as unclaimed. The instance's own provider sign-in decides with
    the stricter :func:`is_unproven`; this rule stays as it was for the other
    callers (an extension's SSO link and SCIM).
    """
    return user.email_verified_at is None and not user.is_platform_admin


def is_unproven(user: User) -> bool:
    """For the instance's provider sign-in: an account nobody proved the address of.

    A platform admin never is. Hosted: the same as :func:`is_unclaimed`, since
    only proof verifies an account there. Self-hosted every account is verified
    at creation, so it is one whose address was never proven
    (``users.email_proven_at``): a password sign-up or an invitation redeemed
    into a new account, until a provider sign-in, a verification link or a
    mailed password reset shows someone read the address.
    """
    if user.is_platform_admin:
        return False
    if tenancy.multi_tenant():
        return user.email_verified_at is None
    return user.email_proven_at is None


async def reclaim(session: AsyncSession, user: User, now: datetime) -> None:
    """Take over an unclaimed account for the provider-verified person. No commit.

    Whoever registered the address without proving it loses everything they
    held: the password becomes unusable, and every session, API key, password
    reset and verification token of the account goes.
    """
    # Lock the row first: a password sign-in re-reads the hash under a share
    # lock before it creates a session, so one that verified the old password
    # either finishes before this runs (and its session is deleted below) or
    # waits and sees the unusable hash.
    current_epoch = await session.scalar(
        select(User.credential_epoch).where(User.id == user.id).with_for_update()
    )
    user.password_hash = await unusable_password_hash()
    user.credential_epoch = (current_epoch or 0) + 1
    for model in (UserSession, PasswordResetToken, EmailVerificationToken):
        await session.execute(
            delete(model)
            .where(model.user_id == user.id)
            .execution_options(synchronize_session=False)
        )
    await session.execute(
        update(ApiKey)
        .where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))
        .values(revoked_at=now)
        .execution_options(synchronize_session=False)
    )
    await session.flush()


async def reclaim_if_unclaimed(session: AsyncSession, user: User) -> bool:
    """Take ``user`` over clean if nobody ever proved the address (:func:`is_unclaimed`).

    Returns whether it did. No commit.
    """
    if not is_unclaimed(user):
        return False
    await reclaim(session, user, datetime.now(UTC))
    return True


async def reclaim_if_unproven(session: AsyncSession, user: User) -> bool:
    """Take ``user`` over clean if nobody ever proved the address (:func:`is_unproven`).

    Returns whether it did. No commit.
    """
    if not is_unproven(user):
        return False
    await reclaim(session, user, datetime.now(UTC))
    return True
