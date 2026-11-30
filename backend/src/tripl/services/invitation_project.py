"""The project an invitation may carry: who may name it, and what accepting grants.

An invitation admits one person to an organization (:mod:`invitation_service`).
It may also name one project of that organization and a role there
(``viewer`` or ``editor``), so the person lands in the project they were asked
to look at instead of an empty workspace. The rules:

* naming a project takes someone who may manage that project's members
  (:func:`project_member_service.is_member_manager`), and the role never goes
  above the inviter's own role in it;
* a project of another organization, or one that does not exist, answers the
  same 404, so the endpoint is no oracle for projects elsewhere;
* at acceptance the grant is read again: the project must still exist in the
  invitation's organization, and the inviter must still manage its members at
  a role not below the one granted. Otherwise the person joins the
  organization only, which is what the invitation granted on its own;
* naming a project only ever adds access: when the organization's default
  already gives the person that role or more there, no row is written, since
  a row would decide over the wider default.
"""

from __future__ import annotations

import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.invitation import Invitation
from tripl.models.project import Project
from tripl.models.user import User
from tripl.services import project_access, project_links, project_member_service

PROJECT_NOT_FOUND = "Project not found"
ROLE_ABOVE_INVITER = "You cannot invite someone to a project at a role above your own in it."

# Higher is more. ``owner`` is the project role an organization owner or admin
# holds in every project of it.
_PROJECT_ROLE_RANK: dict[str, int] = {
    project_access.VIEWER: 1,
    project_access.EDITOR: 2,
    project_access.OWNER: 3,
}


def _within(role: str, inviter_role: str | None) -> bool:
    """Whether granting ``role`` stays within ``inviter_role``."""
    if inviter_role is None:
        return False
    return _PROJECT_ROLE_RANK.get(role, 99) <= _PROJECT_ROLE_RANK.get(inviter_role, 0)


async def _project_in(
    session: AsyncSession, project_id: uuid.UUID, organization_id: uuid.UUID
) -> Project | None:
    project: Project | None = await session.scalar(
        select(Project).where(Project.id == project_id, Project.organization_id == organization_id)
    )
    return project


async def _may_grant(session: AsyncSession, inviter: User, project: Project, role: str) -> bool:
    """Whether ``inviter`` manages ``project``'s members at a role covering ``role``."""
    inviter_role = await project_access._member_role(session, inviter.id, project.id, fenced=False)
    if inviter_role is None:
        return False
    return project_member_service.is_member_manager(inviter_role, inviter, project) and _within(
        role, inviter_role
    )


async def check_project_for_invitation(
    session: AsyncSession,
    *,
    organization_id: uuid.UUID,
    inviter: User,
    project_id: uuid.UUID,
    project_role: str,
) -> Project:
    """The project an invitation may name, or the HTTP error saying why not.

    404 for an unknown project and for one of another organization alike; 403
    when the inviter may not manage its members, or asks for a role above their
    own in it.
    """
    project = await _project_in(session, project_id, organization_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=PROJECT_NOT_FOUND)
    inviter_role = await project_access._member_role(session, inviter.id, project.id, fenced=False)
    if inviter_role is None or not project_member_service.is_member_manager(
        inviter_role, inviter, project
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=project_member_service.MEMBER_MANAGER_REQUIRED,
        )
    if not _within(project_role, inviter_role):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ROLE_ABOVE_INVITER)
    return project


async def project_name(session: AsyncSession, invitation: Invitation) -> str | None:
    """The name of the project ``invitation`` still names, else ``None``."""
    if invitation.project_id is None:
        return None
    name: str | None = await session.scalar(
        select(Project.name).where(
            Project.id == invitation.project_id,
            Project.organization_id == invitation.organization_id,
        )
    )
    return name


async def grant_invited_project(
    session: AsyncSession, invitation: Invitation, user: User
) -> uuid.UUID | None:
    """Add ``user`` to the invitation's project at its role. No commit.

    Called once ``user`` is a member of the invitation's organization. Answers
    the project's id when the grant stands, ``None`` when the invitation names
    no project or the grant no longer holds (see the module docstring). An
    existing row of ``user`` in the project is left as it is.
    """
    if invitation.project_id is None or invitation.project_role is None:
        return None
    project = await _project_in(session, invitation.project_id, invitation.organization_id)
    if project is None:
        return None
    inviter = (
        await session.get(User, invitation.invited_by_user_id)
        if invitation.invited_by_user_id is not None
        else None
    )
    if inviter is None or not await _may_grant(session, inviter, project, invitation.project_role):
        return None
    reach = await project_access._member_role(
        session, user.id, project.id, fenced=False, with_grants=False
    )
    if reach is not None and _within(invitation.project_role, reach):
        return project.id
    await project_member_service.grant_membership(
        session,
        project_id=project.id,
        user_id=user.id,
        role=invitation.project_role,
        added_by_user_id=inviter.id,
    )
    return project.id


async def landing_path(session: AsyncSession, invitation: Invitation, user: User) -> str | None:
    """The Home of the invitation's project when ``user`` reaches it, else ``None``."""
    if invitation.project_id is None:
        return None
    if (
        await project_access._member_role(session, user.id, invitation.project_id, fenced=False)
        is None
    ):
        return None
    try:
        return await project_links.project_link(session, invitation.project_id, "/overview")
    except LookupError:
        return None
