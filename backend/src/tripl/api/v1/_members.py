"""One member role change behind two addresses.

``PATCH /users/{id}`` acts in the request's organization (and its
``/orgs/{org}/users/{id}`` rewrite); ``PATCH /orgs/{org}/members/{id}`` acts in
the organization its path names. Each route keeps its own gate. Everything
after the gate is here, so both answer with the same errors and file the same
audit action.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from tripl.api.audit import Audit
from tripl.models.domain_enums import OrganizationRole
from tripl.models.user import User
from tripl.schemas.auth import UserListItem
from tripl.services.accounts import user_service


async def change_member_role(
    session: AsyncSession,
    audit: Audit,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    role: OrganizationRole,
    actor: User,
) -> UserListItem:
    """Change a member's organization role, audited as ``org.member_role_update``.

    404 for an account outside the organization, 400 when the change would
    leave it without an owner, 403 when an admin tries to make or unmake an
    owner. The role change and its audit row are committed together. The
    member stays signed in; the new role applies from their next request.
    """
    target, old_role, invitations = await user_service.update_org_role(
        session, org_id, user_id, role, actor_id=actor.id
    )
    await audit(
        "org.member_role_update",
        target_type="user",
        target_id=target.id,
        target_name=target.email,
        payload={
            "old_role": old_role,
            "new_role": OrganizationRole(role).value,
            "invitations_revoked": invitations,
        },
        organization_id=org_id,
    )
    return target
