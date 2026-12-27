"""Per-project access control: who may see a project and who may edit inside it.

Every surface resolves project roles here (never querying ``project_members`` directly):
- An ``owner``/``admin`` of the project's own org (joined from the project row)
  is ``owner`` in every project of that org without a membership row.
- Another org member with a ``project_members`` row holds its exact role
  (``editor``, ``viewer``, ``none``), overriding ``default_project_role`` in both
  directions; rows for non-org members grant nothing.
- An org ``member`` without a row gets ``default_project_role``. No role (``None``)
  hides the project: callers return 404, never 403, to prevent slug enumeration.
- ``is_platform_admin`` grants no access except via a live read-only step-in;
  bound org fences cross-org resource IDs. ``Extension.project_grants`` may lift
  an org member to ``editor``/``viewer`` via a same-org grant.
:func:`effective_role` and :func:`project_member_clause` must stay in sync.
"""

import uuid
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import HTTPException, Request, status
from sqlalchemy import Select, and_, case, exists, false, func, null, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import QueryableAttribute, aliased
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import Subquery

from tripl import extensions
from tripl.context import current_org_id, require_org_id, stepped_in
from tripl.models.domain_enums import OrganizationRole, OrganizationStatus, ProjectMemberRole
from tripl.models.organization import Organization, OrganizationMember
from tripl.models.platform_step_in import PlatformStepIn
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.user import User
from tripl.services.projects.project_lookup import PROJECT_NOT_FOUND, project_slug_clause

ProjectRole = Literal["owner", "editor", "viewer"]

OWNER: ProjectRole = "owner"
EDITOR: ProjectRole = "editor"
VIEWER: ProjectRole = "viewer"

# The project roles that may write inside a project.
EDITING_ROLES: frozenset[str] = frozenset({OWNER, EDITOR})

# The organization roles that own every project of their organization and
# administer the organization itself. The two are not equal: only an ``owner``
# may manage owners (``user_service.update_org_role``) or pass the owner-only
# gates ``api.deps.get_path_org_owner_user`` and ``api.deps.get_org_owner_user``.
ORG_ADMIN_ROLES: frozenset[str] = frozenset(
    {OrganizationRole.owner.value, OrganizationRole.admin.value}
)

#: Organization roles in order.
ORG_ROLE_RANK: dict[str, int] = {
    OrganizationRole.member.value: 0,
    OrganizationRole.admin.value: 1,
    OrganizationRole.owner.value: 2,
}


def is_org_admin_role(role: str | None) -> bool:
    """Whether an organization role (``None`` for a non-member) is owner or admin."""
    return role is not None and str(role) in ORG_ADMIN_ROLES


def can_edit(role: str | None) -> bool:
    """Whether a project role (as :func:`member_role` answers it) may write."""
    return role in EDITING_ROLES


@dataclass(frozen=True)
class ProjectMutationScope:
    """Caller's standing in one project for the mutation gate.

    ``role`` is the resolved :func:`member_role`; content mutations need an editing role.
    Renaming a project and resetting or deleting a demo need ``is_member_manager``.
    Only organization owners and admins, not the creator, may delete a real project.
    """

    project_id: uuid.UUID
    is_demo: bool
    role: str | None

    def allows(self) -> bool:
        return can_edit(self.role)


async def org_role_of(
    session: AsyncSession, user_id: uuid.UUID, org_id: uuid.UUID
) -> OrganizationRole | None:
    """``user_id``'s role in organization ``org_id``; ``None`` for a non-member."""
    role: str | None = await session.scalar(
        select(OrganizationMember.role).where(
            OrganizationMember.organization_id == org_id,
            OrganizationMember.user_id == user_id,
        )
    )
    if role is None:
        # The step-in arm: a platform admin reading the bound organization.
        return OrganizationRole.member if stepped_in(user_id, org_id) else None
    return OrganizationRole(str(role))


async def is_org_admin(session: AsyncSession, user: User, org_id: uuid.UUID | None = None) -> bool:
    """Whether ``user`` is owner or admin of ``org_id`` (default: the bound org)."""
    target = org_id if org_id is not None else require_org_id()
    return is_org_admin_role(await org_role_of(session, user.id, target))


#: ``project_members.role`` / ``organizations.default_project_role`` for "no access".
NO_ACCESS = ProjectMemberRole.none.value


def _granted(role: object | None) -> ProjectRole | None:
    """A ``project_member_role`` value as a project role; ``none``/``None`` is ``None``."""
    if role is None:
        return None
    value = str(role)
    if value == VIEWER:
        return VIEWER
    if value == EDITOR:
        return EDITOR
    return None


#: Project roles in order; ``None`` is no role.
PROJECT_ROLE_RANK: dict[str | None, int] = {None: 0, VIEWER: 1, EDITOR: 2, OWNER: 3}


def _higher(a: ProjectRole | None, b: ProjectRole | None) -> ProjectRole | None:
    return a if PROJECT_ROLE_RANK[a] >= PROJECT_ROLE_RANK[b] else b


def effective_role(
    org_role: str | None,
    membership_role: object | None,
    default_role: object | None,
    granted: object | None = None,
) -> ProjectRole | None:
    """Compute project role from org role, membership row, org default, and grant.

    Pure twin of :func:`project_member_clause`. ``org_role`` must be from the
    project's own org (``None`` returns ``None``). Org admins return ``owner``;
    explicit rows (including ``none``) beat ``default_role``; grants only lift.
    """
    if org_role is None:
        return None
    if is_org_admin_role(org_role):
        return OWNER
    base = _granted(membership_role if membership_role is not None else default_role)
    return _higher(base, _granted(granted))


def _step_in_role(
    user_id: uuid.UUID, org_id: uuid.UUID, role: ProjectRole | None
) -> ProjectRole | None:
    """Return ``viewer`` if ``role`` is ``None`` and ``user_id`` has a live step-in.

    Applies only to the bound organization; a real membership role always wins.
    """
    if role is None and stepped_in(user_id, org_id):
        return VIEWER
    return role


#: A column of the enclosing query (for fan-out joins) or a plain value.
_UuidOperand = ColumnElement[uuid.UUID] | QueryableAttribute[uuid.UUID] | uuid.UUID


#: The roles an extension grant may carry. Never ``owner``.
GRANTABLE_ROLES: tuple[ProjectRole, ...] = (EDITOR, VIEWER)
_GRANT_COLUMNS = 4


def _extension_grants() -> Subquery | None:
    """Every extension's grant rows as one subquery, ``None`` when there are none.

    Columns, by position: organization id, project id, user id, role
    (``Extension.project_grants``). A SELECT of another shape is a bug in the
    extension and raises, so the request fails rather than answering without it.
    """
    selects = extensions.project_grants()
    if not selects:
        return None
    for statement in selects:
        if len(statement.selected_columns) != _GRANT_COLUMNS:
            raise TypeError("Extension.project_grants must select exactly four columns")
    combined = selects[0] if len(selects) == 1 else union_all(*selects)
    return combined.subquery()


def _grant_match(
    grants: Subquery,
    user_id: _UuidOperand,
    project_id: _UuidOperand,
    project_org_id: _UuidOperand,
) -> list[ColumnElement[bool]]:
    """A grant row for ``user_id`` in ``project_id`` that counts.

    Only a row of the project's OWN organization, with a grantable role, for a
    current member of that organization: a grant cannot reach across
    organizations, outlive an organization membership, or make an owner.
    """
    org_col, project_col, user_col, role_col = list(grants.c)[:_GRANT_COLUMNS]
    # The membership is a join at the same level, never a nested EXISTS: a
    # subquery two levels down does not correlate with the enclosing query's
    # columns (``users.id`` in a fan-out) and would match any user.
    member = aliased(OrganizationMember)
    return [
        project_col == project_id,
        user_col == user_id,
        org_col == project_org_id,
        role_col.in_(GRANTABLE_ROLES),
        member.organization_id == project_org_id,
        member.user_id == user_id,
    ]


def _grant_column(user_id: uuid.UUID) -> ColumnElement[Any]:
    """The best extension grant of ``user_id`` in the enclosing query's ``Project``.

    ``1`` for ``editor``, ``2`` for ``viewer``, NULL for none
    (:func:`_grant_role` reads it back). NULL whenever no extension grants.
    """
    grants = _extension_grants()
    if grants is None:
        return null()
    role_col = list(grants.c)[3]
    return (
        select(func.min(case((role_col == EDITOR, 1), else_=2)))
        .where(*_grant_match(grants, user_id, Project.id, Project.organization_id))
        .scalar_subquery()
    )


def _grant_role(value: object | None) -> ProjectRole | None:
    return {1: EDITOR, 2: VIEWER}.get(value) if isinstance(value, int) else None


def _role_rows(user_id: uuid.UUID, *, with_grants: bool = True) -> Select[*tuple[Any, ...]]:
    """Select ``(project_id, org_role, membership_role, project_org_id, default, grant)``.

    Joins org role and default from the project's own organization so admins of
    other orgs contribute nothing. Feed into :func:`_row_role`; pass
    ``with_grants=False`` to omit extension grants.
    """
    return (
        select(
            Project.id,
            OrganizationMember.role,
            ProjectMember.role,
            Project.organization_id,
            Organization.default_project_role,
            _grant_column(user_id) if with_grants else null(),
        )
        .select_from(Project)
        .join(Organization, Organization.id == Project.organization_id)
        .outerjoin(
            OrganizationMember,
            and_(
                OrganizationMember.organization_id == Project.organization_id,
                OrganizationMember.user_id == user_id,
            ),
        )
        .outerjoin(
            ProjectMember,
            and_(ProjectMember.project_id == Project.id, ProjectMember.user_id == user_id),
        )
    )


def _in_bound_org(
    statement: Select[*tuple[Any, ...]],
) -> Select[*tuple[Any, ...]]:
    """Fence ``statement`` to the request's organization when one is bound.

    A worker or script with no organization bound sees every organization's
    projects, each answered with the caller's role in that project's own org.
    """
    org_id = current_org_id()
    return statement if org_id is None else statement.where(Project.organization_id == org_id)


def _row_role(row: Any) -> ProjectRole | None:
    """:func:`effective_role` over one :func:`_role_rows` row (no step-in arm)."""
    return effective_role(row[1], row[2], row[4], _grant_role(row[5]))


async def _member_role(
    session: AsyncSession,
    user_id: uuid.UUID,
    project_id: uuid.UUID,
    *,
    fenced: bool,
    with_grants: bool = True,
) -> ProjectRole | None:
    statement = _role_rows(user_id, with_grants=with_grants).where(Project.id == project_id)
    if fenced:
        statement = _in_bound_org(statement)
    row = (await session.execute(statement)).first()
    if row is None:
        return None
    return _step_in_role(user_id, row[3], _row_role(row))


async def member_role(
    session: AsyncSession, user: User, project_id: uuid.UUID
) -> ProjectRole | None:
    """Return ``user``'s role in ``project_id``, or ``None`` if absent or outside bound org.

    Always loads the project row so missing projects and cross-org resource IDs
    return ``None`` regardless of the caller's org role.
    """
    return await _member_role(session, user.id, project_id, fenced=True)


async def direct_member_role(
    session: AsyncSession, user: User, project_id: uuid.UUID
) -> ProjectRole | None:
    """:func:`member_role` without the extensions' grants.

    The role the organization role, the membership row and the organization
    default give on their own (and the step-in arm), for an extension that
    needs to tell its own grants apart from the core's roles.
    """
    return await _member_role(session, user.id, project_id, fenced=True, with_grants=False)


async def member_roles(
    session: AsyncSession, user: User, project_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, ProjectRole]:
    """:func:`member_role` for many projects in one query.

    Projects the user holds no role in (or that do not exist, or live outside
    the bound organization) are absent from the result.
    """
    ids = set(project_ids)
    if not ids:
        return {}
    rows = await session.execute(_in_bound_org(_role_rows(user.id).where(Project.id.in_(ids))))
    roles: dict[uuid.UUID, ProjectRole] = {}
    for row in rows.all():
        role = _step_in_role(user.id, row[3], _row_role(row))
        if role is not None:
            roles[row[0]] = role
    return roles


def project_member_clause(
    user_id: _UuidOperand,
    project_id: _UuidOperand,
) -> ColumnElement[bool]:
    """SQL twin of :func:`effective_role`: ``user_id`` has access to ``project_id``.

    Requires membership in the project's own org plus admin role, non-``none``
    ``COALESCE(row.role, org.default_project_role)``, or a same-org extension
    grant. Uses table aliases so subqueries never correlate with outer tables.
    """
    grants = _extension_grants()
    granted: ColumnElement[bool] = false()
    if grants is not None:
        grant_project = aliased(Project)
        granted = exists().where(
            grant_project.id == project_id,
            *_grant_match(grants, user_id, grant_project.id, grant_project.organization_id),
        )
    project = aliased(Project)
    org = aliased(Organization)
    member = aliased(OrganizationMember)
    row = aliased(ProjectMember)
    held = (
        select(project.id)
        .join(org, org.id == project.organization_id)
        .join(member, member.organization_id == org.id)
        .outerjoin(row, and_(row.project_id == project.id, row.user_id == member.user_id))
        .where(
            project.id == project_id,
            member.user_id == user_id,
            or_(
                member.role.in_(sorted(ORG_ADMIN_ROLES)),
                func.coalesce(row.role, org.default_project_role) != NO_ACCESS,
            ),
        )
        .exists()
    )
    return or_(held, granted)


def members_among_stmt(project_id: uuid.UUID, user_ids: Collection[uuid.UUID]) -> Select[uuid.UUID]:
    """The ids among ``user_ids`` with a role in ``project_id`` (existing users only).

    Shared by :func:`members_among` and ``notification_service``'s sync twin so
    the two cannot drift.
    """
    return select(User.id).where(
        User.id.in_(set(user_ids)), project_member_clause(User.id, project_id)
    )


async def members_among(
    session: AsyncSession, project_id: uuid.UUID, user_ids: Iterable[uuid.UUID]
) -> set[uuid.UUID]:
    """Return the subset of existing ``user_ids`` holding any role in ``project_id``.

    Unlike :func:`member_role`, it is not fenced to the bound organization, and a
    platform admin's step-in does not count as a role. Deleted users drop out, so
    stale ownerships and reviewer assignments are ignored.
    """
    ids = set(user_ids)
    if not ids:
        return set()
    rows = await session.scalars(members_among_stmt(project_id, ids))
    return set(rows.all())


async def editors_among(
    session: AsyncSession, project_id: uuid.UUID, user_ids: Iterable[uuid.UUID]
) -> set[uuid.UUID]:
    """Return the subset of ``user_ids`` that currently hold an editing role in ``project_id``.

    Unfenced; used by merge gates so removed or demoted approvers and owners do
    not count toward quotas or block merges. Queries per user for small sets.
    """
    editors: set[uuid.UUID] = set()
    for user_id in set(user_ids):
        role = await _member_role(session, user_id, project_id, fenced=False)
        if can_edit(role):
            editors.add(user_id)
    return editors


async def member_project_ids(
    session: AsyncSession, user: User, org_id: uuid.UUID | None = None
) -> set[uuid.UUID]:
    """Return IDs of all projects ``user`` may see in ``org_id`` (default: bound org).

    With no ``org_id`` and no bound organization (a worker), the result spans every
    organization, each project judged by the user's role in its own organization.
    """
    target = org_id if org_id is not None else current_org_id()
    if target is not None and stepped_in(user.id, target):
        # A step-in reads every project of the organization it names.
        statement = select(Project.id).where(Project.organization_id == target)
        return set((await session.scalars(statement)).all())
    statement = select(Project.id).where(project_member_clause(user.id, Project.id))
    if target is not None:
        statement = statement.where(Project.organization_id == target)
    rows = await session.scalars(statement)
    return set(rows.all())


async def member_role_by_slug(session: AsyncSession, user: User, slug: str) -> ProjectRole | None:
    """:func:`member_role` for a slug; ``None`` for a non-member or an unknown slug.

    The slug is resolved in the bound organization.
    """
    row = (await session.execute(_role_rows(user.id).where(project_slug_clause(slug)))).first()
    if row is None:
        return None
    return _step_in_role(user.id, row[3], _row_role(row))


async def require_project_access(
    request: Request, session: AsyncSession, user: User
) -> ProjectRole | None:
    """Admit only members to ``/projects/{slug}/...`` routes; raise 404 otherwise.

    Passes routes without ``slug`` as ``None``. Stores the resolved role on
    ``request.state.project_role`` for downstream gates. Missing and forbidden
    projects return the identical 404 to prevent slug enumeration.
    """
    slug = request.path_params.get("slug")
    if not slug:
        return None
    role = await member_role_by_slug(session, user, slug)
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=PROJECT_NOT_FOUND)
    request.state.project_role = role
    return role


async def still_member(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    user_id: uuid.UUID,
    project_id: uuid.UUID,
) -> bool:
    """Whether ``user_id`` can still stream ``project_id``.

    Opens its own session so a stream holds no pooled connection between checks. A
    missing project ends it: after a demo reset the old id's channel stays silent. A member
    needs an ``active`` organization; a live step-in survives suspension, never deletion.
    """
    async with session_factory() as session:
        user = await session.get(User, user_id)
        if user is None:
            return False
        row = (await session.execute(_role_rows(user.id).where(Project.id == project_id))).first()
        if row is None:
            return False
        # A suspension (or deletion) of the project's organization ends its
        # members' streams: the next request would get the 403 (or the 404).
        org_status: str | None = await session.scalar(
            select(Organization.status).where(Organization.id == row[3])
        )
        if org_status is None:
            return False
        if _row_role(row) is not None:
            return str(org_status) == OrganizationStatus.active.value
        if not stepped_in(user.id, row[3]) or not user.is_platform_admin:
            return False
        # A step-in reads a suspended organization too, never a deleting one.
        if str(org_status) == OrganizationStatus.deleting.value:
            return False
        # A step-in stream ends with the step-in: re-read it, it may have been
        # ended or run out since the stream opened.
        live: uuid.UUID | None = await session.scalar(
            select(PlatformStepIn.id).where(
                PlatformStepIn.user_id == user.id,
                PlatformStepIn.organization_id == row[3],
                PlatformStepIn.ended_at.is_(None),
                PlatformStepIn.expires_at > datetime.now(UTC),
            )
        )
        return live is not None
