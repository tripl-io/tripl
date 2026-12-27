"""Organization management routes under ``/api/v1/orgs``.

Gated on path org membership via ``deps._resolve_path_org`` (non-members,
unknown/deleting orgs, and foreign API keys get 404 before 403). ``GET /orgs``
lists caller memberships (plus active step-ins for platform admins).
``POST /orgs`` delegates to the tenancy policy. The base policy requires a
platform admin browser session and answers 403 on single-team instances.

Org members read org details and rosters; owners/admins update org settings,
manage non-owner roles/members, and issue reset links; owners delete orgs and
transfer ownership. Invitations use ``/orgs/{org}/users/invitations``.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from tripl.api.audit import AuditDep
from tripl.api.deps import (
    CurrentUserDep,
    ManagedOrgDep,
    PathOrgAdminUserDep,
    PathOrgMemberUserDep,
    PathOrgOwnerUserDep,
    SessionDep,
    refuse_on_public_demo,
    require_org_creator,
)
from tripl.api.v1._members import change_member_role
from tripl.models.domain_enums import OrganizationRole, OrganizationStatus
from tripl.models.user import User
from tripl.schemas.auth import MemberPasswordResetLink, UserListItem, UserRoleUpdate
from tripl.schemas.organization import (
    OrgCreate,
    OrgDeleteRequest,
    OrgMemberRemoved,
    OrgResponse,
    OrgTransferOwnership,
    OrgUpdate,
)
from tripl.schemas.pagination import Offset
from tripl.services.accounts import password_reset_links, user_service
from tripl.services.orgs import org_deletion_service, org_service
from tripl.services.orgs.org_resolution import ORG_NOT_FOUND, suspended_error

router = APIRouter(prefix="/orgs", tags=["organizations"])


@router.get("", response_model=list[OrgResponse])
async def list_orgs(
    request: Request, session: SessionDep, current_user: CurrentUserDep
) -> list[OrgResponse]:
    """List organizations the caller belongs to, with role and status.

    API keys return only their bound organization. Platform-admin browser
    sessions also include active read-only step-ins flagged ``step_in``.
    """
    key_org_id = getattr(request.state, "api_key_org_id", None)
    return await org_service.list_my_orgs(
        session,
        current_user.id,
        only_org_id=key_org_id,
        include_step_ins=bool(current_user.is_platform_admin) and key_org_id is None,
    )


OrgCreatorDep = Annotated[User, Depends(require_org_creator)]


@router.post(
    "",
    response_model=OrgResponse,
    status_code=status.HTTP_201_CREATED,
    # A visitor gets one organization at sign-up; more would only grow the database.
    dependencies=[Depends(refuse_on_public_demo("create more organizations"))],
)
async def create_org(
    session: SessionDep, data: OrgCreate, current_user: OrgCreatorDep, audit: AuditDep
) -> OrgResponse:
    """Create an organization; its creator becomes its owner."""
    org = await org_service.create_org(
        session, creator=current_user, slug=data.slug, name=data.name
    )
    await audit(
        "org.create",
        target_type="organization",
        target_id=org.id,
        target_name=org.slug,
        payload={"slug": org.slug, "name": org.name},
        organization_id=org.id,
    )
    return org_service.org_response(org)


@router.get("/{org}", response_model=OrgResponse)
async def get_org(current_user: PathOrgMemberUserDep, org: ManagedOrgDep) -> OrgResponse:
    del current_user
    return org_service.org_response(org)


@router.patch("/{org}", response_model=OrgResponse)
async def update_org(
    session: SessionDep,
    data: OrgUpdate,
    _current_user: PathOrgAdminUserDep,
    audit: AuditDep,
    org: ManagedOrgDep,
) -> OrgResponse:
    """Rename the organization and/or set its default project role.

    The slug is permanent: a ``slug`` in the body is a 422, and so is a
    ``default_project_role`` of ``owner``. Audited as ``org.update`` with the
    changed fields before and after.
    """
    updated = await org_service.update_org(
        session, org, name=data.name, default_project_role=data.default_project_role
    )
    before: dict[str, str] = {}
    after: dict[str, str] = {}
    for field in ("name", "default_project_role"):
        old, new = getattr(org, field), getattr(updated, field)
        if old != new:
            before[field], after[field] = old, new
    if after:
        await audit(
            "org.update",
            target_type="organization",
            target_id=org.id,
            target_name=org.slug,
            payload={"before": before, "after": after},
        )
    else:
        await session.commit()
    return org_service.org_response(updated)


@router.delete("/{org}", response_model=OrgResponse, status_code=status.HTTP_202_ACCEPTED)
async def delete_org(
    session: SessionDep,
    data: OrgDeleteRequest,
    current_user: PathOrgOwnerUserDep,
    audit: AuditDep,
    org: ManagedOrgDep,
) -> OrgResponse:
    """Start deleting the organization: 202, then a background job purges it.

    The body must repeat the slug (``{"confirm_slug": "<slug>"}``). The default
    organization cannot be deleted. From this response on the organization
    answers 404 everywhere.
    """
    try:
        await org_deletion_service.request_deletion(
            session, org_id=org.id, slug=org.slug, confirm_slug=data.confirm_slug
        )
    except org_deletion_service.OrgNotActiveError as exc:
        # Suspended (or deleted) after the gate admitted the request.
        if exc.suspended:
            raise suspended_error() from None
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ORG_NOT_FOUND) from None
    await audit(
        "org.delete_request",
        target_type="organization",
        target_id=org.id,
        target_name=org.slug,
        payload={"slug": org.slug, "name": org.name},
    )
    return org_service.org_response(replace(org, status=OrganizationStatus.deleting.value))


@router.get("/{org}/members", response_model=list[UserListItem])
async def list_members(
    session: SessionDep,
    current_user: PathOrgMemberUserDep,
    org: ManagedOrgDep,
    limit: int = Query(user_service.ROSTER_PAGE_DEFAULT, ge=1, le=user_service.ROSTER_PAGE_MAX),
    offset: Offset = 0,
) -> list[UserListItem]:
    """``org``'s members with their organization role, as ``GET /users`` pages them."""
    del current_user
    return await user_service.list_org_users(session, org.id, limit=limit, offset=offset)


@router.patch("/{org}/members/{user_id}", response_model=UserListItem)
async def update_member_role(
    session: SessionDep,
    user_id: uuid.UUID,
    data: UserRoleUpdate,
    current_user: PathOrgAdminUserDep,
    audit: AuditDep,
    org: ManagedOrgDep,
) -> UserListItem:
    """Change a member's organization role (``owner``, ``admin``, or ``member``).

    Requires an org owner or admin browser session. Only an owner may make or
    demote an owner (403). Returns 404 for an account outside the organization and
    400 when demoting the last owner.
    """
    return await change_member_role(
        session, audit, org_id=org.id, user_id=user_id, role=data.role, actor=current_user
    )


@router.delete("/{org}/members/{user_id}", response_model=OrgMemberRemoved)
async def remove_member(
    session: SessionDep,
    user_id: uuid.UUID,
    current_user: PathOrgAdminUserDep,
    audit: AuditDep,
    org: ManagedOrgDep,
) -> OrgMemberRemoved:
    """Remove a member: their membership, project rows, keys and pending invitations here."""
    removed = await org_service.remove_member(session, org.id, user_id, actor_id=current_user.id)
    await audit(
        "org.member_remove",
        target_type="user",
        target_id=removed.user.id,
        target_name=removed.user.email,
        payload={
            "old_role": removed.old_role,
            "project_memberships": removed.project_memberships,
            "api_keys": removed.api_keys,
            "invitations": removed.invitations,
            "group_memberships": removed.group_memberships,
            **removed.extension_counts,
        },
    )
    return OrgMemberRemoved(
        user_id=removed.user.id,
        project_memberships_removed=removed.project_memberships,
        api_keys_revoked=removed.api_keys,
        invitations_revoked=removed.invitations,
        group_memberships_removed=removed.group_memberships,
    )


@router.post(
    "/{org}/members/{user_id}/password-reset-link",
    response_model=MemberPasswordResetLink,
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(refuse_on_public_demo("issue password reset links; members sign in with Google"))
    ],
)
async def create_member_password_reset_link(
    session: SessionDep,
    user_id: uuid.UUID,
    current_user: PathOrgAdminUserDep,
    org: ManagedOrgDep,
) -> MemberPasswordResetLink:
    """Create a single-use password reset link to hand to a member (nothing is emailed).

    Requires an org owner or admin browser session. Replaces earlier links; the
    current password works until the link is used. 403 for yourself, for an owner
    unless you are one, for a platform admin unless you are one, and for a member of
    another organization you do not manage. 404 outside the organization, 409 unverified.
    """
    issued = await password_reset_links.issue_for_member(
        session, org.id, user_id, actor=current_user
    )
    return MemberPasswordResetLink(
        user_id=issued.user.id,
        email=issued.user.email,
        reset_path=issued.path,
        expires_at=issued.expires_at,
    )


@router.post("/{org}/transfer-ownership", response_model=UserListItem)
async def transfer_ownership(
    session: SessionDep,
    data: OrgTransferOwnership,
    current_user: PathOrgOwnerUserDep,
    audit: AuditDep,
    org: ManagedOrgDep,
) -> UserListItem:
    """Make another member an owner and step the caller down to admin."""
    target, old_role = await org_service.transfer_ownership(
        session, org.id, actor_id=current_user.id, target_id=data.user_id
    )
    await audit(
        "org.transfer_ownership",
        target_type="user",
        target_id=target.id,
        target_name=target.email,
        payload={"old_role": old_role, "previous_owner": current_user.email},
    )
    return UserListItem(
        id=target.id,
        email=target.email,
        name=target.name,
        role=OrganizationRole.owner,
        created_at=target.created_at,
    )
