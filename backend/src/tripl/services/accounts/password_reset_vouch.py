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
    """Whether ``issued_by_id`` may still hand ``user_id`` a reset link. No commit.

    The confirm asks this of a link minted from the Members page: the rules of
    :func:`~tripl.services.accounts.password_reset_links.issue_for_member` held when it
    was minted, but within the link's hour the minter may have been removed or
    demoted, or the account promoted to owner, made a platform admin or added to
    an organization the minter does not manage. Any of those and the link no
    longer vouches for the account. (Never their own account, and a verified
    address stays verified.)
    """
    actor_roles, target_roles = await _roles(session, issued_by_id, user_id)
    if not target_roles or not _manages_everywhere(actor_roles, target_roles):
        return False
    actor = await session.get(User, issued_by_id)
    target = await session.get(User, user_id)
    if actor is None or target is None:
        return False
    return actor.is_platform_admin or not target.is_platform_admin
