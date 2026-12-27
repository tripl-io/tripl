"""Member roster, organization roles, and invitations for the bound organization.

``GET /users`` allows any member of the bound organization (403 otherwise).
Invitations and ``PATCH /users/{id}`` require an org owner or admin browser
session; managing or inviting ``owner`` requires an owner (403 otherwise).
Role changes apply on the member's next request without signing them out.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Query, Request, status

from tripl import tenancy
from tripl.api.audit import AuditDep
from tripl.api.deps import (
    OrgMemberUserDep,
    OwnerUserDep,
    SessionDep,
    request_org_role,
)
from tripl.api.v1._members import change_member_role
from tripl.context import require_org_id
from tripl.models.domain_enums import OrganizationRole
from tripl.schemas.auth import UserListItem, UserRoleUpdate
from tripl.schemas.invitation import (
    InvitationCreate,
    InvitationCreatedResponse,
    InvitationResponse,
)
from tripl.schemas.pagination import Offset
from tripl.services.accounts import (
    invitation_email,
    invitation_project,
    invitation_service,
    user_service,
)

router = APIRouter(prefix="/users", tags=["users"])


@router.post(
    "/invitations",
    response_model=InvitationCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_invitation(
    request: Request,
    session: SessionDep,
    data: InvitationCreate,
    current_user: OwnerUserDep,
    background_tasks: BackgroundTasks,
) -> InvitationCreatedResponse:
    """Invite a person into the organization (org owner or admin, browser session).

    Only an owner may invite an ``owner`` (403). ``accept_path`` is returned only
    here, and is also emailed when the instance can send mail. ``project_id`` needs
    the right to manage that project's members, at a role up to your own (403, or
    404 if unknown). 409 if already a member. Public demos send no mail, refuse other
    roles, projects and notes (403), and limit places (409) and hourly invitations (429).
    """
    if (
        data.role == OrganizationRole.owner
        and await request_org_role(request, session, current_user) != OrganizationRole.owner
    ):
        raise user_service.OwnerManagementError
    invitation, raw_token = await invitation_service.create_invitation(
        session,
        email=data.email,
        org_role=data.role,
        organization_id=require_org_id(),
        invited_by_user_id=current_user.id,
        project_id=data.project_id,
        project_role=data.project_role,
        note=data.note,
    )
    # The service files the ``user.invite`` audit row in the mint's transaction.
    accept_path = f"/invite/{raw_token}"
    if not tenancy.public_demo():
        mail = await invitation_email.prepare(
            session,
            recipient=invitation.email,
            organization_id=invitation.organization_id,
            accept_path=accept_path,
            inviter_name=invitation_service.display_name(current_user),
            role=str(data.role),
            project_name=await invitation_project.project_name(session, invitation),
            project_role=invitation.project_role,
            note=invitation.note,
        )
        if mail is not None:
            background_tasks.add_task(invitation_email.send, mail)
    return InvitationCreatedResponse(
        invitation=InvitationResponse.model_validate(invitation),
        accept_path=accept_path,
        expires_at=invitation.expires_at,
    )


@router.get("/invitations", response_model=list[InvitationResponse])
async def list_invitations(
    session: SessionDep,
    current_user: OwnerUserDep,
) -> list[InvitationResponse]:
    """Outstanding invitations into the organization: the roster of pending access."""
    del current_user
    rows = await invitation_service.list_pending_invitations(session, require_org_id())
    return [InvitationResponse.model_validate(row) for row in rows]


@router.delete("/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invitation(
    session: SessionDep,
    invitation_id: uuid.UUID,
    _current_user: OwnerUserDep,
    audit: AuditDep,
) -> None:
    """Revoke an invitation into the organization; its link stops working immediately."""
    await invitation_service.revoke_invitation(session, invitation_id, require_org_id())
    await audit(
        "user.invite_revoke",
        target_type="invitation",
        target_id=invitation_id,
        target_name=str(invitation_id),
    )


@router.get("", response_model=list[UserListItem])
async def list_users(
    session: SessionDep,
    current_user: OrgMemberUserDep,
    limit: int = Query(user_service.ROSTER_PAGE_DEFAULT, ge=1, le=user_service.ROSTER_PAGE_MAX),
    offset: Offset = 0,
) -> list[UserListItem]:
    """The members of the request's organization with their organization role.

    Any member may see the roster (it feeds the member pickers); a signed-in
    account outside the organization gets 403. One page, oldest account first:
    page on with ``offset`` until a page comes back shorter than ``limit``.
    """
    del current_user
    return await user_service.list_org_users(session, require_org_id(), limit=limit, offset=offset)


@router.patch("/{user_id}", response_model=UserListItem)
async def update_user_role(
    session: SessionDep,
    user_id: uuid.UUID,
    data: UserRoleUpdate,
    current_user: OwnerUserDep,
    audit: AuditDep,
) -> UserListItem:
    """Change a member's organization role (``owner``, ``admin``, or ``member``).

    Requires an org owner or admin browser session. Only an owner may make or
    demote an owner (403). Returns 404 for an account outside the organization and
    400 when demoting the last owner. The new role applies from the member's next
    request, and the member stays signed in.
    """
    return await change_member_role(
        session, audit, org_id=require_org_id(), user_id=user_id, role=data.role, actor=current_user
    )
