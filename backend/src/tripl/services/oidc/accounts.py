"""Taking over an account nobody proved the address of, for a provider-verified sign-in.

A hosted sign-up can sit unverified, and a self-hosted password sign-up is
never asked to prove its address: someone typed an address they may not own.
When a provider later vouches for that address (Google, an organization's
identity provider, SCIM), the person it vouches for takes the account over
clean, and whoever registered it loses everything they held.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import tenancy
from tripl.models.email_verification_token import EmailVerificationToken
from tripl.models.user import User
from tripl.services.accounts import auth_service
from tripl.services.oidc.flow import unusable_password_hash


def is_unproven(user: User) -> bool:
    """Return whether no one has ever proved ownership of ``user``'s email.

    Platform admins are never unproven. In multi-tenant mode, unproven means
    ``email_verified_at`` is None. In self-hosted mode every account starts
    verified, so unproven means ``email_proven_at`` is None.
    """
    if user.is_platform_admin:
        return False
    if tenancy.multi_tenant():
        return user.email_verified_at is None
    return user.email_proven_at is None


async def reclaim(session: AsyncSession, user: User, now: datetime) -> None:
    """Take over an unproven account for the provider-verified person. No commit.

    Whoever registered the address without proving it loses everything they
    held: the password becomes unusable, and every session, API key, password
    reset and verification token of the account goes.
    """
    await auth_service.revoke_all_credentials(
        session, user, new_password_hash=await unusable_password_hash(), now=now
    )
    await session.execute(
        delete(EmailVerificationToken)
        .where(EmailVerificationToken.user_id == user.id)
        .execution_options(synchronize_session=False)
    )


async def reclaim_if_unproven(session: AsyncSession, user: User) -> bool:
    """Take ``user`` over clean if nobody ever proved the address (:func:`is_unproven`).

    Returns whether it did. No commit.
    """
    if not is_unproven(user):
        return False
    await reclaim(session, user, datetime.now(UTC))
    return True
