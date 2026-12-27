"""Organization resolution for authenticated requests (:mod:`tripl.api.deps`).

Order:
1. Path org (``/api/v1/orgs/{org}/...``) must exist and not be ``deleting``, else 404.
   Every 404 here is the same error, so nobody can probe which slugs exist.
2. API keys bind to one org; a differing path org returns 404.
3. Cookie sessions need membership in the path org (except default org in
   single-team mode, which uses rule 4), else 404.
4. Without a path org, single-team binds default org; multi-tenant binds the
   user's sole active org or raises 400 (``ORG_REQUIRED``).
5. Members and API keys of a ``suspended`` org get 403. Membership is checked
   first, so a stranger still gets 404.
6. A platform admin's browser session with a live step-in and no membership binds
   as a read-only ``member``, even if suspended. An API key never uses a step-in.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import tenancy
from tripl.context import OrgRef
from tripl.models.domain_enums import OrganizationRole, OrganizationStatus
from tripl.models.organization import (
    DEFAULT_ORG_ID,
    DEFAULT_ORG_SLUG,
    Organization,
    OrganizationMember,
)
from tripl.models.platform_step_in import PlatformStepIn
from tripl.models.user import User
from tripl.schemas.organization import ORG_SLUG_PATTERN
from tripl.services.orgs.step_in_expiry import close_expired_step_ins

_ORG_SLUG = re.compile(ORG_SLUG_PATTERN)

ORG_NOT_FOUND = "Organization not found"
ORG_REQUIRED = "Organization required"
ORG_SUSPENDED = "This organization is suspended"

#: The one predicate "this organization can be acted in". SQL column on the left.
ORG_IS_ACTIVE = Organization.status == OrganizationStatus.active.value
#: "This organization exists for its members": active or suspended, never
#: ``deleting``. A suspended one is listed (with its status) but refused.
ORG_IS_VISIBLE = Organization.status != OrganizationStatus.deleting.value


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ORG_NOT_FOUND)


def suspended_error() -> HTTPException:
    """The 403 every org-scoped request of a suspended organization's members gets."""
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ORG_SUSPENDED)


def is_suspended(org_status: object) -> bool:
    return str(org_status) == OrganizationStatus.suspended.value


async def active_step_in_id(
    session: AsyncSession, user_id: uuid.UUID, org_id: uuid.UUID
) -> uuid.UUID | None:
    """The id of ``user_id``'s live step-in to ``org_id``, or ``None``.

    Live: not ended and not expired. Models only, so ``project_access`` can ask
    it too (the event stream re-checks it between events).
    """
    step_in_id: uuid.UUID | None = await session.scalar(
        select(PlatformStepIn.id)
        .where(
            PlatformStepIn.user_id == user_id,
            PlatformStepIn.organization_id == org_id,
            PlatformStepIn.ended_at.is_(None),
            PlatformStepIn.expires_at > datetime.now(UTC),
        )
        .order_by(PlatformStepIn.expires_at.desc())
        .limit(1)
    )
    return step_in_id


async def _org_by_slug(session: AsyncSession, slug: str) -> tuple[OrgRef, bool] | None:
    """``(org, suspended)`` for an active or suspended organization, else ``None``."""
    row = (
        await session.execute(
            select(Organization.id, Organization.status).where(
                Organization.slug == slug, ORG_IS_VISIBLE
            )
        )
    ).first()
    if row is None:
        return None
    org_id, org_status = row
    return OrgRef(id=org_id, slug=slug), is_suspended(org_status)


async def _org_by_id(session: AsyncSession, org_id: uuid.UUID) -> OrgRef:
    if org_id == DEFAULT_ORG_ID:
        # The default organization cannot be deleted or suspended.
        return OrgRef(id=DEFAULT_ORG_ID, slug=DEFAULT_ORG_SLUG)
    row = (
        await session.execute(
            select(Organization.slug, Organization.status).where(
                Organization.id == org_id, ORG_IS_VISIBLE
            )
        )
    ).first()
    if row is None:
        # The key's organization_id is a foreign key; a missing row means it was
        # deleted under the key, which then reaches nothing — and so does a key
        # of an organization that is being deleted.
        raise _not_found()
    slug, org_status = row
    if is_suspended(org_status):
        raise suspended_error()
    return OrgRef(id=org_id, slug=slug)


async def _is_member(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    member_id: uuid.UUID | None = await session.scalar(
        select(OrganizationMember.id).where(
            OrganizationMember.organization_id == org_id,
            OrganizationMember.user_id == user_id,
        )
    )
    return member_id is not None


async def _step_in_ref(session: AsyncSession, user: User, org: OrgRef) -> OrgRef | None:
    """``org`` bound as a step-in of ``user``'s, if they hold a live one.

    Only a platform admin steps in, and only while the flag holds: revoking it
    ends every step-in at once.
    """
    if not user.is_platform_admin:
        return None
    if await active_step_in_id(session, user.id, org.id) is None:
        # An expired one nobody ended is recorded now, the first time it is seen.
        await close_expired_step_ins(session, user, org_id=org.id)
        return None
    return OrgRef(id=org.id, slug=org.slug, step_in_user_id=user.id)


async def default_org_for(session: AsyncSession, user: User) -> OrgRef:
    """Return the default org, as a step-in if a non-member platform admin holds a live one.

    Single-team mode uses it for org-less URLs and the default org's own URL. Do not
    require a membership row: every account acts in the default org without one.
    A platform admin with neither a membership nor a live step-in gets the plain
    org too, without the read-only fence.
    """
    default = OrgRef(id=DEFAULT_ORG_ID, slug=DEFAULT_ORG_SLUG)
    if not user.is_platform_admin or await _is_member(session, DEFAULT_ORG_ID, user.id):
        return default
    return await _step_in_ref(session, user, default) or default


async def only_org_of(session: AsyncSession, user_id: uuid.UUID) -> OrgRef:
    """Return the user's sole ``active`` org for multi-tenant org-less URLs.

    Suspended memberships do not count toward "single": one active plus one
    suspended resolves to the active org. Raises 403 if the user has only
    suspended memberships, else 400 (``ORG_REQUIRED``).
    """
    rows = (
        await session.execute(
            select(Organization.id, Organization.slug, Organization.status)
            .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
            .where(OrganizationMember.user_id == user_id, ORG_IS_VISIBLE)
        )
    ).all()
    active = [(org_id, slug) for org_id, slug, org_status in rows if not is_suspended(org_status)]
    if len(active) == 1:
        org_id, slug = active[0]
        return OrgRef(id=org_id, slug=slug)
    if not active and rows:
        raise suspended_error()
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ORG_REQUIRED)


async def resolve_request_org(
    session: AsyncSession,
    *,
    user: User,
    key_org_id: uuid.UUID | None,
    path_org_slug: str | None,
) -> OrgRef:
    """The organization this request acts in; see the module docstring for the rules."""
    path_org: OrgRef | None = None
    path_suspended = False
    if path_org_slug is not None:
        found = await _org_by_slug(session, path_org_slug)
        if found is None:
            raise _not_found()
        path_org, path_suspended = found

    if key_org_id is not None:
        if path_org is not None:
            if path_org.id != key_org_id:
                raise _not_found()
            if path_suspended:
                raise suspended_error()
            return path_org
        return await _org_by_id(session, key_org_id)

    policy = tenancy.policy()
    if path_org is not None:
        if not policy.multi_tenant and path_org.id == DEFAULT_ORG_ID:
            return await default_org_for(session, user)
        if await _is_member(session, path_org.id, user.id):
            if path_suspended:
                raise suspended_error()
            return path_org
        step_in = await _step_in_ref(session, user, path_org)
        if step_in is None:
            raise _not_found()
        return step_in

    return await policy.orgless_org(session, user)


class OrgNotFoundError(LookupError):
    """The organization does not exist, is being deleted, or is not the caller's."""


class OrgSuspendedError(Exception):
    """The organization is suspended; its members are refused (403)."""


@dataclass(frozen=True)
class ManagedOrg:
    """The organization a ``/orgs/{org}/...`` request manages, with the caller's role."""

    id: uuid.UUID
    slug: str
    name: str
    role: OrganizationRole
    status: str
    created_at: datetime
    #: The project role a member gets on a project they hold no row in.
    default_project_role: str
    #: True when reading via a platform admin's read-only step-in (``role`` is ``member``).
    step_in: bool = False

    @classmethod
    def of(cls, org: Organization, role: str, *, step_in: bool = False) -> ManagedOrg:
        return cls(
            id=org.id,
            slug=org.slug,
            name=org.name,
            role=OrganizationRole(str(role)),
            status=str(org.status),
            created_at=org.created_at,
            default_project_role=str(org.default_project_role),
            step_in=step_in,
        )


async def org_role(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> str | None:
    """``user_id``'s current role in ``org_id``; ``None`` for a non-member.

    It takes no lock. An owner-set mutation calls it after
    ``auth_service.acquire_owner_set_xact_lock``, so the answer cannot change
    before the transaction commits.
    """
    role: str | None = await session.scalar(
        select(OrganizationMember.role).where(
            OrganizationMember.organization_id == org_id,
            OrganizationMember.user_id == user_id,
        )
    )
    return None if role is None else str(role)


async def resolve_managed_org(
    session: AsyncSession,
    *,
    slug: str,
    user_id: uuid.UUID,
    key_org_id: uuid.UUID | None,
    platform_admin: bool = False,
) -> ManagedOrg:
    """Resolve ``slug`` for ``/orgs/{org}/...`` management endpoints.

    An unknown slug, a ``deleting`` org, a non-member and a foreign API key all raise
    :class:`OrgNotFoundError`. Unlike on project routes, the default org needs a
    membership too. A member of a ``suspended`` org gets :class:`OrgSuspendedError`.
    A platform admin's live step-in, never through an API key, reads as ``member``
    even when the org is suspended.
    """
    if not _ORG_SLUG.fullmatch(slug):
        # A NUL or any other byte no slug can hold never reaches a query.
        raise OrgNotFoundError(slug)
    org: Organization | None = await session.scalar(
        select(Organization).where(Organization.slug == slug, ORG_IS_VISIBLE)
    )
    if org is None or (key_org_id is not None and key_org_id != org.id):
        raise OrgNotFoundError(slug)
    role = await org_role(session, org.id, user_id)
    step_in = False
    if role is None:
        if key_org_id is not None or not platform_admin:
            raise OrgNotFoundError(slug)
        if await active_step_in_id(session, user_id, org.id) is None:
            # An expired step-in nobody ended is recorded the first time it is seen.
            admin = await session.get(User, user_id)
            if admin is not None:
                await close_expired_step_ins(session, admin, org_id=org.id)
            raise OrgNotFoundError(slug)
        role = OrganizationRole.member.value
        step_in = True
    elif str(org.status) == OrganizationStatus.suspended.value:
        raise OrgSuspendedError(slug)
    return ManagedOrg.of(org, role, step_in=step_in)
