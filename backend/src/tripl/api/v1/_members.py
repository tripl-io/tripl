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
    """Change a member's organization role and record ``org.member_role_update``.

    Returns 404 outside the org, 400 if demoting the last owner, and 403 if an
    admin tries to promote or demote an owner. Commits the role change and
    audit row together; the new role applies on the member's next request.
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
