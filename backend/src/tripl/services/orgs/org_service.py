"""Organization lifecycle, settings updates, membership removal, and ownership transfer.

Functions that take an organization trust the caller to have checked access to it.
Routes do that with :func:`tripl.services.orgs.org_resolution.resolve_managed_org`,
which answers a missing, ``deleting`` or foreign org with one error so slugs cannot
be probed, and reports a suspension only to members. Owner-set invariants are shared with
:mod:`tripl.services.accounts.user_service`; deletion lives in
:mod:`tripl.services.orgs.org_deletion_service`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import cast

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import extensions
from tripl.models.api_key import ApiKey
from tripl.models.domain_enums import OrganizationRole, OrganizationStatus, ProjectMemberRole
from tripl.models.organization import DEFAULT_ORG_ID, Organization, OrganizationMember
from tripl.models.platform_step_in import PlatformStepIn
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.user import User
from tripl.schemas.organization import OrgResponse
from tripl.services.accounts import auth_service, invitation_service, user_service
from tripl.services.docs import docs_folders
from tripl.services.domain_errors import DomainError
from tripl.services.orgs import org_group_service
from tripl.services.orgs.org_resolution import (
    ORG_IS_VISIBLE,
    ManagedOrg,
    org_role,
)
from tripl.services.orgs.step_in_expiry import close_expired_step_ins
from tripl.services.projects import project_member_service


class OrgSlugTakenError(DomainError):
    """Another organization already holds the slug."""

    status_code = 409

    def __init__(self, slug: str) -> None:
        super().__init__(f"An organization with slug '{slug}' already exists")


class SelfTransferError(DomainError):
    """An owner tried to transfer the organization to themselves."""

    status_code = 400
    detail = "You already own this organization; pick another member"


@dataclass(frozen=True)
class RemovedMember:
    """What :func:`remove_member` took away with the membership."""

    user: User
    old_role: str
    project_memberships: int
    api_keys: int
    invitations: int
    group_memberships: int
    #: What the installed extensions cleaned up, by name (``extensions.on_member_removed``).
    extension_counts: dict[str, int] = field(default_factory=dict)


def org_response(org: ManagedOrg) -> OrgResponse:
    return OrgResponse(
        id=org.id,
        slug=org.slug,
        name=org.name,
        role=org.role,
        status=OrganizationStatus(org.status),
        is_default=org.id == DEFAULT_ORG_ID,
        default_project_role=ProjectMemberRole(org.default_project_role),
        created_at=org.created_at,
        step_in=org.step_in,
    )


async def list_my_orgs(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    only_org_id: uuid.UUID | None = None,
    include_step_ins: bool = False,
) -> list[OrgResponse]:
    """List visible organizations for ``user_id`` (active and suspended, never ``deleting``).

    Pass ``only_org_id`` for API keys so a key never lists other orgs its user
    belongs to. ``include_step_ins`` adds live step-ins to orgs the user is not in,
    as ``member`` with ``step_in=True``. Pass it only for a platform admin's browser
    session: the admin flag is not checked here, so a revoked admin would see them.
    """
    query = (
        select(Organization, OrganizationMember.role)
        .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
        .where(OrganizationMember.user_id == user_id, ORG_IS_VISIBLE)
        .order_by(Organization.name, Organization.slug)
    )
    if only_org_id is not None:
        query = query.where(Organization.id == only_org_id)
    rows = (await session.execute(query)).all()
    managed = [ManagedOrg.of(org, role) for org, role in rows]
    if include_step_ins and only_org_id is None:
        admin = await session.get(User, user_id)
        if admin is not None:
            await close_expired_step_ins(session, admin)
        member_of = {org.id for org in managed}
        stepped = (
            await session.scalars(
                select(Organization)
                .join(PlatformStepIn, PlatformStepIn.organization_id == Organization.id)
                .where(
                    PlatformStepIn.user_id == user_id,
                    PlatformStepIn.ended_at.is_(None),
                    PlatformStepIn.expires_at > datetime.now(UTC),
                    ORG_IS_VISIBLE,
                )
                .distinct()
            )
        ).all()
        managed.extend(
            ManagedOrg.of(org, OrganizationRole.member, step_in=True)
            for org in stepped
            if org.id not in member_of
        )
        managed.sort(key=lambda org: (org.name, org.slug))
    return [org_response(org) for org in managed]


async def create_org(session: AsyncSession, *, creator: User, slug: str, name: str) -> ManagedOrg:
    """Create an organization with ``creator`` as its first owner. Does NOT commit.

    The caller commits once, after its audit row, so the organization, the
    membership and the record land together.
    """
    taken: uuid.UUID | None = await session.scalar(
        select(Organization.id).where(Organization.slug == slug)
    )
    if taken is not None:
        raise OrgSlugTakenError(slug)
    org = Organization(slug=slug, name=name, status=OrganizationStatus.active.value)
    session.add(org)
    await session.flush()
    auth_service.add_organization_membership(
        session, creator, organization_id=org.id, org_role=OrganizationRole.owner
    )
    await session.flush()
    await session.refresh(org)
    return ManagedOrg.of(org, OrganizationRole.owner)


async def update_org(
    session: AsyncSession,
    org: ManagedOrg,
    *,
    name: str | None = None,
    default_project_role: ProjectMemberRole | None = None,
) -> ManagedOrg:
    """Update the display name or default project role without committing.

    The slug is immutable. A new default project role takes effect immediately
    for members without an explicit project-member row.
    """
    values: dict[str, str] = {}
    if name is not None:
        values["name"] = name
    if default_project_role is not None:
        values["default_project_role"] = default_project_role.value
    if values:
        await session.execute(
            update(Organization).where(Organization.id == org.id).values(**values)
        )
        await session.flush()
    return replace(
        org,
        name=values.get("name", org.name),
        default_project_role=values.get("default_project_role", org.default_project_role),
    )


async def remove_member(
    session: AsyncSession,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
) -> RemovedMember:
    """Remove ``user_id`` from ``org_id`` and all access held through it. No commit.

    The actor's role is re-read under the owner-set lock. Project grants, groups, doc
    shares and org API keys go. So do unused invitations the user sent or that are
    addressed to them, or a link would let them back in. Extensions drop SSO/SCIM state
    and, on ``by_admin``, must keep an SSO sign-in from re-adding the user. Raises
    ``MemberNotFoundError``, ``OwnerManagementError`` or ``LastOwnerError``.
    """
    await auth_service.acquire_owner_set_xact_lock(session, org_id)
    actor_role = await org_role(session, org_id, actor_id)
    if actor_role not in (OrganizationRole.owner.value, OrganizationRole.admin.value):
        raise user_service.OwnerManagementError
    return await _remove_member_locked(session, org_id, user_id, actor_role=actor_role)


async def deprovision_member(
    session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
) -> RemovedMember:
    """:func:`remove_member` for the organization's SCIM provisioning, which has no actor.

    The same removal, everything that came with the membership included; the
    only rule it keeps is the owner-set one: the last owner cannot be
    deprovisioned (:class:`user_service.LastOwnerError`). Does NOT commit.
    """
    await auth_service.acquire_owner_set_xact_lock(session, org_id)
    return await _remove_member_locked(session, org_id, user_id, actor_role=None)


async def _remove_member_locked(
    session: AsyncSession,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    actor_role: str | None,
) -> RemovedMember:
    """The removal itself, under the owner-set lock. ``actor_role`` None: SCIM, no actor."""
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
        raise user_service.MemberNotFoundError
    membership, target = cast(tuple[OrganizationMember, User], tuple(row))
    old_role = str(membership.role)
    owner = OrganizationRole.owner.value
    if old_role == owner:
        if actor_role is not None and actor_role != owner:
            raise user_service.OwnerManagementError
        if not await _has_another_owner(session, org_id, user_id):
            raise user_service.LastOwnerError

    project_ids = select(Project.id).where(Project.organization_id == org_id)
    removed = await session.execute(
        delete(ProjectMember)
        .where(ProjectMember.user_id == user_id, ProjectMember.project_id.in_(project_ids))
        .execution_options(synchronize_session=False)
    )
    await project_member_service.drop_project_grants(session, project_ids, user_id)

    revoked = await _revoke_org_keys(session, org_id, user_id)
    invitations = await invitation_service.drop_pending_invitations(
        session, org_id, invited_by_user_id=user_id, email=target.email
    )
    groups = await org_group_service.drop_user_from_org_groups(session, org_id, user_id)
    # Drop doc and folder shares so access is not restored if they rejoin.
    await docs_folders.drop_user_shares_in_org(session, org_id, user_id)
    # Clean up extension-owned SSO/SCIM state and credentials.
    extension_counts = await extensions.on_member_removed(
        session, org_id, user_id, by_admin=actor_role is not None
    )
    await session.delete(membership)
    await session.flush()
    return RemovedMember(
        user=target,
        old_role=old_role,
        project_memberships=int(getattr(removed, "rowcount", 0) or 0),
        api_keys=revoked,
        invitations=invitations,
        group_memberships=groups,
        extension_counts=extension_counts,
    )


async def transfer_ownership(
    session: AsyncSession, org_id: uuid.UUID, *, actor_id: uuid.UUID, target_id: uuid.UUID
) -> tuple[User, str]:
    """Promote ``target_id`` to owner and step ``actor_id`` down to admin. No commit.

    Re-checks actor ownership under the org owner-set lock, drops the actor's
    pending ``owner`` invites, and calls ``extensions.on_owner_demoted``.
    Raises ``SelfTransferError``, ``MemberNotFoundError``, or ``OwnerManagementError``.
    """
    if actor_id == target_id:
        raise SelfTransferError
    await auth_service.acquire_owner_set_xact_lock(session, org_id)
    actor_membership: OrganizationMember | None = await session.scalar(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == org_id,
            OrganizationMember.user_id == actor_id,
        )
    )
    if actor_membership is None or actor_membership.role != OrganizationRole.owner.value:
        raise user_service.OwnerManagementError
    target_row = (
        await session.execute(
            select(OrganizationMember, User)
            .join(User, User.id == OrganizationMember.user_id)
            .where(
                OrganizationMember.organization_id == org_id,
                OrganizationMember.user_id == target_id,
            )
        )
    ).first()
    if target_row is None:
        raise user_service.MemberNotFoundError
    target_membership, target = cast(tuple[OrganizationMember, User], tuple(target_row))
    old_role = str(target_membership.role)
    target_membership.role = OrganizationRole.owner.value
    actor_membership.role = OrganizationRole.admin.value
    await invitation_service.drop_pending_invitations(
        session, org_id, invited_by_user_id=actor_id, above_role=OrganizationRole.admin
    )
    # The step-down ends the actor's ownership, and with it any owner-only
    # credentials an extension issued them (SCIM tokens).
    await extensions.on_owner_demoted(session, org_id, actor_id)
    await session.flush()
    return target, old_role


async def _has_another_owner(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    other: uuid.UUID | None = await session.scalar(
        select(OrganizationMember.id).where(
            OrganizationMember.organization_id == org_id,
            OrganizationMember.role == OrganizationRole.owner.value,
            OrganizationMember.user_id != user_id,
        )
    )
    return other is not None


async def _revoke_org_keys(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> int:
    """Revoke ``user_id``'s live keys bound to ``org_id``; returns how many."""
    keys = list(
        (
            await session.scalars(
                select(ApiKey).where(
                    ApiKey.organization_id == org_id,
                    ApiKey.user_id == user_id,
                    ApiKey.revoked_at.is_(None),
                )
            )
        ).all()
    )
    now = datetime.now(UTC)
    for key in keys:
        key.revoked_at = now
    return len(keys)
