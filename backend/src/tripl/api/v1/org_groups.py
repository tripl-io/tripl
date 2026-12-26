"""Organization groups (F20, GH #273): ``/api/v1/orgs/{org}/groups``.

Real routes: ``groups`` is not in ``ORG_REWRITE_PREFIXES`` and has no legacy
form. Every route is gated on the path's organization first
(``deps._resolve_path_org``): a stranger gets 404 before any 403, and a group id
of another organization answers 404 like an unknown one.

* ``GET /orgs/{org}/groups`` and ``GET /orgs/{org}/groups/{group_id}`` — any
  member of the organization (an API key of it too).
* create, rename/describe, delete, member add/remove — an owner or admin of
  the organization, from a browser session. A member added must be a member of
  the organization (404 otherwise).

Every change is audited as ``org.group.*``. A group managed by the
organization's SCIM provisioning (``managed_by_scim``) answers 409 to a rename,
a delete and a member change here: the identity provider owns it. Its
description stays editable. Consumers (F24 note sharing, event-type owners, alert routing) read
groups through ``org_group_service.group_member_ids``.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Response, status

from tripl.api.audit import AuditDep
from tripl.api.deps import (
    ManagedOrgDep,
    PathOrgAdminUserDep,
    PathOrgMemberUserDep,
    SessionDep,
)
from tripl.schemas.organization_group import (
    OrgGroupCreate,
    OrgGroupDetail,
    OrgGroupMemberAdd,
    OrgGroupMemberResponse,
    OrgGroupResponse,
    OrgGroupUpdate,
)
from tripl.services.orgs import org_group_service

router = APIRouter(prefix="/orgs/{org}/groups", tags=["organizations"])


@router.get("", response_model=list[OrgGroupResponse])
async def list_groups(
    session: SessionDep, current_user: PathOrgMemberUserDep, org: ManagedOrgDep
) -> list[OrgGroupResponse]:
    del current_user
    return await org_group_service.list_groups(session, org.id)


@router.post("", response_model=OrgGroupDetail, status_code=status.HTTP_201_CREATED)
async def create_group(
    session: SessionDep,
    data: OrgGroupCreate,
    _current_user: PathOrgAdminUserDep,
    audit: AuditDep,
    org: ManagedOrgDep,
) -> OrgGroupDetail:
    group = await org_group_service.create_group(
        session, org.id, name=data.name, description=data.description
    )
    detail = await org_group_service.group_detail(session, group)
    await audit(
        "org.group.create",
        group,
        target_type="organization_group",
        payload={"name": group.name, "description": group.description},
    )
    return detail


@router.get("/{group_id}", response_model=OrgGroupDetail)
async def get_group(
    session: SessionDep,
    group_id: uuid.UUID,
    current_user: PathOrgMemberUserDep,
    org: ManagedOrgDep,
) -> OrgGroupDetail:
    del current_user
    return await org_group_service.group_detail(
        session, await org_group_service.get_group(session, org.id, group_id)
    )


@router.patch("/{group_id}", response_model=OrgGroupDetail)
async def update_group(
    session: SessionDep,
    group_id: uuid.UUID,
    data: OrgGroupUpdate,
    _current_user: PathOrgAdminUserDep,
    audit: AuditDep,
    org: ManagedOrgDep,
) -> OrgGroupDetail:
    """Rename the group and/or change its description."""
    group = await org_group_service.get_group(session, org.id, group_id)
    changes = await org_group_service.update_group(
        session, group, name=data.name, description=data.description
    )
    detail = await org_group_service.group_detail(session, group)
    if changes:
        await audit(
            "org.group.update",
            group,
            target_type="organization_group",
            payload={"changes": changes},
        )
    return detail


@router.delete("/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_group(
    session: SessionDep,
    group_id: uuid.UUID,
    _current_user: PathOrgAdminUserDep,
    audit: AuditDep,
    org: ManagedOrgDep,
) -> Response:
    group = await org_group_service.get_group(session, org.id, group_id)
    name = group.name
    members = await org_group_service.delete_group(session, group)
    await audit(
        "org.group.delete",
        target_type="organization_group",
        target_id=group_id,
        target_name=name,
        payload={"name": name, "members": members},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{group_id}/members",
    response_model=OrgGroupMemberResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_group_member(
    session: SessionDep,
    group_id: uuid.UUID,
    data: OrgGroupMemberAdd,
    _current_user: PathOrgAdminUserDep,
    audit: AuditDep,
    org: ManagedOrgDep,
) -> OrgGroupMemberResponse:
    """Add a member of the organization to the group."""
    group = await org_group_service.get_group(session, org.id, group_id)
    user = await org_group_service.add_member(session, group, data.user_id)
    detail = await org_group_service.group_detail(session, group)
    added = next(m for m in detail.members if m.user_id == user.id)
    await audit(
        "org.group.member_add",
        group,
        target_type="organization_group",
        payload={"user_id": str(user.id), "email": user.email},
    )
    return added


@router.delete("/{group_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_group_member(
    session: SessionDep,
    group_id: uuid.UUID,
    user_id: uuid.UUID,
    _current_user: PathOrgAdminUserDep,
    audit: AuditDep,
    org: ManagedOrgDep,
) -> Response:
    group = await org_group_service.get_group(session, org.id, group_id)
    user = await org_group_service.remove_member(session, group, user_id)
    await audit(
        "org.group.member_remove",
        group,
        target_type="organization_group",
        payload={"user_id": str(user.id), "email": user.email},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
