"""Vouching rules for hand-delivered password reset links."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.domain_enums import OrganizationRole
from tripl.models.organization import OrganizationMember
from tripl.models.user import User


def _manages(actor_role: str | None, target_role: str) -> bool:
    """Whether ``actor_role`` may act on a member holding ``target_role``, in one organization."""
    owner = OrganizationRole.owner.value
    if actor_role == owner:
        return True
    return actor_role == OrganizationRole.admin.value and target_role != owner


async def _roles(
    session: AsyncSession, actor_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[dict[uuid.UUID, str], dict[uuid.UUID, str]]:
    """The actor's and the account's roles, each by organization."""
    rows = await session.execute(
        select(
            OrganizationMember.user_id,
            OrganizationMember.organization_id,
            OrganizationMember.role,
        ).where(OrganizationMember.user_id.in_((actor_id, user_id)))
    )
    actor_roles: dict[uuid.UUID, str] = {}
    target_roles: dict[uuid.UUID, str] = {}
    for member_id, member_org_id, role in rows.all():
        if member_id == user_id:
            target_roles[member_org_id] = str(role)
        if member_id == actor_id:
            actor_roles[member_org_id] = str(role)
    return actor_roles, target_roles


def _manages_everywhere(
    actor_roles: dict[uuid.UUID, str], target_roles: dict[uuid.UUID, str]
) -> bool:
    """Whether the actor manages the account in every organization it belongs to."""
    return all(_manages(actor_roles.get(org_id), role) for org_id, role in target_roles.items())


async def still_vouched_for(
    session: AsyncSession, *, issued_by_id: uuid.UUID, user_id: uuid.UUID
) -> bool:
    """Re-verify at redemption that ``issued_by_id`` still manages ``user_id``. No commit.

    Ensures a hand-delivered reset link cannot be redeemed if the issuer was
    removed or demoted, or if the target became an owner, platform admin, or
    member of an unmanaged organization after the link was minted. The own-account
    and unverified-address rules need no re-check: neither can change after minting.
    """
    actor_roles, target_roles = await _roles(session, issued_by_id, user_id)
    if not target_roles or not _manages_everywhere(actor_roles, target_roles):
        return False
    actor = await session.get(User, issued_by_id)
    target = await session.get(User, user_id)
    if actor is None or target is None:
        return False
    return actor.is_platform_admin or not target.is_platform_admin
