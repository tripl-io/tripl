"""Hand-delivered password reset links (Members UI and ``tripl-admin`` shell).

Both paths mint a single-use token via ``auth_service.stage_password_reset_token``
and audit ``user.password_reset_link`` in the same commit without the raw token.

Members UI rules:
- The caller must manage the target in every organization the target belongs to.
  Only an owner manages an owner.
- Only a platform admin may issue for a platform admin.
- Never for oneself: a stolen session could otherwise set the account's password.
- Never for an unverified account: redeeming marks the address verified, and a
  handed-over link proves nothing about the address.
Redemption checks the first two again (``password_reset_vouch.still_vouched_for``).
The shell may issue for any account: the operator already has database access.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tripl.models.user import User
from tripl.services.accounts import auth_service, platform_admins, user_service
from tripl.services.accounts.password_reset_vouch import _manages, _manages_everywhere, _roles
from tripl.services.audit import audit_service
from tripl.services.domain_errors import DomainError

OWN_ACCOUNT = (
    "You can't create a password reset link for your own account. Ask another owner or admin."
)
ANOTHER_ORGANIZATION = (
    "This account also belongs to an organization you don't manage, so you can't create a "
    "password reset link for it."
)
PLATFORM_ADMIN = "Only a platform admin can create a password reset link for a platform admin."


class ResetLinkForbiddenError(DomainError):
    """The caller may not hand this account a reset link; the message says why."""

    status_code = 403


class UnverifiedAccountError(DomainError):
    """The account has not verified its address, so no link is handed over for it."""

    status_code = 409
    detail = (
        "This account has not verified its email address, so its password can only be reset "
        "by email."
    )


@dataclass(frozen=True)
class IssuedResetLink:
    """A minted link: whose it is, its path on the app's URL, and when it stops working."""

    user: User
    path: str
    expires_at: datetime


async def issue_for_member(
    session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, *, actor: User
) -> IssuedResetLink:
    """Mint and audit a hand-delivered reset link for ``user_id`` in ``org_id``. Commits.

    Reads roles under ``org_id``'s owner-set lock so a demoted owner cannot act
    on owners. Raises ``MemberNotFoundError``, ``OwnerManagementError``,
    :class:`ResetLinkForbiddenError`, or :class:`UnverifiedAccountError`.
    """
    await auth_service.acquire_owner_set_xact_lock(session, org_id)
    actor_roles, target_roles = await _roles(session, actor.id, user_id)

    target_role = target_roles.get(org_id)
    if target_role is None:
        raise user_service.MemberNotFoundError
    if user_id == actor.id:
        raise ResetLinkForbiddenError(OWN_ACCOUNT)
    if not _manages(actor_roles.get(org_id), target_role):
        raise user_service.OwnerManagementError
    if not _manages_everywhere(actor_roles, target_roles):
        raise ResetLinkForbiddenError(ANOTHER_ORGANIZATION)

    target = await session.get(User, user_id)
    if target is None:  # pragma: no cover - the membership row references the user
        raise user_service.MemberNotFoundError
    if target.is_platform_admin and not actor.is_platform_admin:
        raise ResetLinkForbiddenError(PLATFORM_ADMIN)
    if target.email_verified_at is None:
        raise UnverifiedAccountError

    raw_token, expires_at = await session.run_sync(
        auth_service.stage_password_reset_token, target.id, issued_by_id=actor.id
    )
    await audit_service.record(
        session,
        user=actor,
        action="user.password_reset_link",
        target_type="user",
        target_id=target.id,
        target_name=target.email,
        payload={"role": target_role},
        organization_id=org_id,
    )
    return IssuedResetLink(
        user=target, path=auth_service.password_reset_path(raw_token), expires_at=expires_at
    )


def issue_from_shell(session: Session, email: str) -> IssuedResetLink:
    """Mint a reset link for the account at ``email``, for the server's operator. Commits.

    ``email`` is already normalized. Raises :class:`LookupError` when no account
    has it. The audit row is at platform scope with no user (the shell is not
    an account) and ``"via": "tripl-admin"``, like the platform-admin grants.
    """
    target: User | None = session.scalar(select(User).where(User.email == email))
    if target is None:
        raise LookupError(email)
    raw_token, expires_at = auth_service.stage_password_reset_token(session, target.id)
    session.add(
        platform_admins.platform_audit_row(
            target,
            action="user.password_reset_link",
            actor=None,
            payload={"email": target.email, "via": "tripl-admin"},
        )
    )
    session.commit()
    session.refresh(target)
    return IssuedResetLink(
        user=target, path=auth_service.password_reset_path(raw_token), expires_at=expires_at
    )
