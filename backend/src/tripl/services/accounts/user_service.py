"""Organization member listing and role updates.

Organization roles (``organization_members.role``) are owner, admin and member.
An organization always keeps at least one owner. Only an owner may make someone
an owner or change an owner's role.

Role changes do not delete user sessions: organization roles are read from the
database on every request, and purging sessions would sign the user out of
every other organization.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import extensions
from tripl.models.domain_enums import OrganizationRole
from tripl.models.organization import OrganizationMember
from tripl.models.user import User
from tripl.schemas.auth import UserListItem
from tripl.services.accounts import auth_service, invitation_service
from tripl.services.domain_errors import DomainError
from tripl.services.orgs.org_resolution import org_role
from tripl.services.projects.project_access import ORG_ROLE_RANK

# The roster routes (``GET /users`` and ``GET /orgs/{org}/members``) answer a
# bare array, one page of ``limit`` rows at a time, with no total. A client that
# needs the whole roster reads on until a page comes back short; the web app
# does so at the largest page (``ROSTER_PAGE_LIMIT`` in frontend/src/api/users.ts).
ROSTER_PAGE_DEFAULT = 200
ROSTER_PAGE_MAX = 1000


class MemberNotFoundError(DomainError, LookupError):
    """The user is not a member of the organization."""

    status_code = 404
    detail = "Member not found"


class LastOwnerError(DomainError):
    """Raised when a demotion would leave the organization with no owner at all."""

    status_code = 400
    detail = "Cannot remove or demote the last remaining owner"


class OwnerManagementError(DomainError):
    """Raised when a non-owner tries to make, or unmake, an organization owner."""

    status_code = 403
    detail = "Only an owner can manage owners"


def _item(user: User, role: str) -> UserListItem:
    return UserListItem(
        id=user.id,
        email=user.email,
        name=user.name,
        role=OrganizationRole(role),
        created_at=user.created_at,
    )


async def list_org_users(
    session: AsyncSession, org_id: uuid.UUID, *, limit: int, offset: int
) -> list[UserListItem]:
    """The members of ``org_id`` with their organization role, oldest account first.

    Ordered by ``(created_at, id)``, a total order, so consecutive pages neither
    repeat nor skip a member.
    """
    rows = await session.execute(
        select(User, OrganizationMember.role)
        .join(OrganizationMember, OrganizationMember.user_id == User.id)
        .where(OrganizationMember.organization_id == org_id)
        .order_by(User.created_at, User.id)
        .limit(limit)
        .offset(offset)
    )
    return [_item(user, str(role)) for user, role in rows.all()]


async def update_org_role(
    session: AsyncSession,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    role: OrganizationRole,
    *,
    actor_id: uuid.UUID,
) -> tuple[UserListItem, str, int]:
    """Update a member's organization role. The caller commits it with its audit row.

    Reads the actor's role under the owner-set lock so a just-demoted owner cannot
    manage owners. A demotion drops the member's pending invites above the new role.
    Returns the member, the old role and the number of invites dropped. Raises
    :class:`MemberNotFoundError`, :class:`OwnerManagementError` or :class:`LastOwnerError`.
    """
    # Before the target is read, not just before the guard: the organization's
    # owner-set advisory lock serialises demotion here with the first-owner
    # decision at registration. Without it the guard below is a plain
    # check-then-write, and two concurrent demotions of the last two owners each
    # see the other as the survivor, both pass, and the organization is left
    # with no owner at all — recoverable only from the database.
    await auth_service.acquire_owner_set_xact_lock(session, org_id)
    actor_role = await org_role(session, org_id, actor_id)
    if actor_role not in (OrganizationRole.owner.value, OrganizationRole.admin.value):
        raise OwnerManagementError

    row = (
        await session.execute(
            select(OrganizationMember, User)
            .join(User, User.id == OrganizationMember.user_id)
            .where(
                OrganizationMember.organization_id == org_id,
                OrganizationMember.user_id == user_id,
            )
        )
    ).first()
    if row is None:
        raise MemberNotFoundError
    membership, target = row
    old_role = str(membership.role)
    new_role = OrganizationRole(role).value
    owner = OrganizationRole.owner.value

    if owner in (old_role, new_role) and actor_role != owner:
        raise OwnerManagementError

    if old_role == owner and new_role != owner:
        other_owner = await session.scalar(
            select(OrganizationMember.id).where(
                OrganizationMember.organization_id == org_id,
                OrganizationMember.role == owner,
                OrganizationMember.user_id != user_id,
            )
        )
        if other_owner is None:
            raise LastOwnerError

    membership.role = new_role
    dropped = 0
    if ORG_ROLE_RANK[old_role] > ORG_ROLE_RANK[new_role]:
        dropped = await invitation_service.drop_pending_invitations(
            session, org_id, invited_by_user_id=user_id, above_role=OrganizationRole(new_role)
        )
    if old_role == owner and new_role != owner:
        # A former owner keeps no owner-only credentials (SCIM tokens).
        await extensions.on_owner_demoted(session, org_id, user_id)
    await session.flush()
    return _item(target, new_role), old_role, dropped
