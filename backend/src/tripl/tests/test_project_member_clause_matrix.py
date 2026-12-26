"""``project_member_clause`` admits exactly whom ``effective_role`` gives a role.

The clause is the access gate of every list and fan-out, and the SQL twin of the
Python rule. Both are asked about every combination of organization role,
membership row, organization default and extension grant, with the clause's two
arguments as columns of the enclosing query and as plain values.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import product
from typing import Any

import pytest
from sqlalchemy import Select, select
from sqlalchemy.orm import Session, sessionmaker

from tripl.extensions import Extension, override_extensions
from tripl.models import Base
from tripl.models.domain_enums import OrganizationRole, ProjectMemberRole
from tripl.models.organization import Organization, OrganizationMember
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.user import User
from tripl.services.projects import project_access
from tripl.tests._pg_url import _engine_or_skip

ORG_ROLES = (None, *(role.value for role in OrganizationRole))
ROWS = (None, *(role.value for role in ProjectMemberRole))
DEFAULTS = tuple(role.value for role in ProjectMemberRole)
#: ``owner`` is no grantable role, so it counts for nothing.
GRANTS = (None, "viewer", "editor", "owner")


class _GrantsByUserName(Extension):
    """Grants every user, in every project, the role that is their name."""

    name = "grants"

    def project_grants(self) -> Select[Any]:
        return (
            select(
                Project.organization_id.label("org_id"),
                Project.id.label("project_id"),
                User.id.label("user_id"),
                User.name.label("role"),
            )
            .select_from(Project)
            .join(User, User.name.in_([grant for grant in GRANTS if grant]))
        )


@dataclass(frozen=True)
class Matrix:
    users: list[uuid.UUID]
    projects: list[uuid.UUID]
    #: The (user, project) pairs ``effective_role`` gives a role.
    admitted: set[tuple[uuid.UUID, uuid.UUID]]
    #: The same, without the extension's grants.
    admitted_without_grants: set[tuple[uuid.UUID, uuid.UUID]]


def _seed(session: Session) -> Matrix:
    elsewhere = Organization(id=uuid.uuid4(), slug="elsewhere", name="Elsewhere")
    orgs = {
        default: Organization(
            id=uuid.uuid4(), slug=f"org-{default}", name=default, default_project_role=default
        )
        for default in DEFAULTS
    }
    session.add_all([elsewhere, *orgs.values()])
    session.flush()
    projects = {
        default: Project(id=uuid.uuid4(), name="Shop", slug="shop", organization_id=org.id)
        for default, org in orgs.items()
    }
    session.add_all(projects.values())
    session.flush()

    users: list[uuid.UUID] = []
    admitted: set[tuple[uuid.UUID, uuid.UUID]] = set()
    without_grants: set[tuple[uuid.UUID, uuid.UUID]] = set()
    for number, (org_role, row, grant) in enumerate(product(ORG_ROLES, ROWS, GRANTS)):
        user = User(id=uuid.uuid4(), email=f"u{number}@example.com", name=grant, password_hash="x")
        session.add(user)
        session.flush()
        users.append(user.id)
        # An owner of another organization: worth nothing in these.
        session.add(OrganizationMember(organization_id=elsewhere.id, user_id=user.id, role="owner"))
        for default, org in orgs.items():
            project = projects[default]
            if org_role is not None:
                session.add(
                    OrganizationMember(organization_id=org.id, user_id=user.id, role=org_role)
                )
            if row is not None:
                session.add(ProjectMember(project_id=project.id, user_id=user.id, role=row))
            if project_access.effective_role(org_role, row, default, grant) is not None:
                admitted.add((user.id, project.id))
            if project_access.effective_role(org_role, row, default) is not None:
                without_grants.add((user.id, project.id))
    session.commit()
    return Matrix(users, [project.id for project in projects.values()], admitted, without_grants)


@pytest.fixture(params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)])
def session(request: pytest.FixtureRequest) -> Iterator[Session]:
    if request.param == "sqlite":
        with request.getfixturevalue("sync_session_factory")() as sqlite_session:
            yield sqlite_session
        return
    engine = _engine_or_skip()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    try:
        with sessionmaker(engine)() as pg_session:
            yield pg_session
    finally:
        engine.dispose()


def _assert_clause_admits(
    session: Session, matrix: Matrix, admitted: set[tuple[uuid.UUID, uuid.UUID]]
) -> None:
    clause = project_access.project_member_clause
    pairs = session.execute(
        select(User.id, Project.id).join_from(User, Project, clause(User.id, Project.id))
    )
    assert {(user_id, project_id) for user_id, project_id in pairs} == admitted

    for project_id in matrix.projects:
        members = session.scalars(project_access.members_among_stmt(project_id, matrix.users))
        assert {(user_id, project_id) for user_id in members} == {
            pair for pair in admitted if pair[1] == project_id
        }
    for user_id in matrix.users:
        visible = set(session.scalars(select(Project.id).where(clause(user_id, Project.id))))
        assert {(user_id, project_id) for project_id in visible} == {
            pair for pair in admitted if pair[0] == user_id
        }
        for project_id in matrix.projects:
            assert bool(session.scalar(select(clause(user_id, project_id)))) is (
                (user_id, project_id) in admitted
            )


def test_the_clause_agrees_with_effective_role_over_the_whole_matrix(session: Session) -> None:
    matrix = _seed(session)
    everyone = {(user, project) for user in matrix.users for project in matrix.projects}
    assert matrix.admitted_without_grants < matrix.admitted < everyone

    with override_extensions([]):
        _assert_clause_admits(session, matrix, matrix.admitted_without_grants)
    with override_extensions([_GrantsByUserName()]):
        _assert_clause_admits(session, matrix, matrix.admitted)
