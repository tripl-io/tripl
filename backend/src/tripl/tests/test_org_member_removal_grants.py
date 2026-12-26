"""Leaving an organization takes the member's grants in all of its projects, in bulk.

The membership row, event-type ownership and reviewer seat go in every project
of that organization and nowhere else, and the number of statements does not
grow with the number of projects: they run under the owner-set lock.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import event, select

from tripl.models.domain_enums import OrganizationRole, ProjectMemberRole
from tripl.models.event_type import EventType
from tripl.models.event_type_owner import EventTypeOwner
from tripl.models.organization import Organization, OrganizationMember
from tripl.models.plan_branch import PlanBranch
from tripl.models.plan_branch_reviewer import PlanBranchReviewer
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.user import User
from tripl.services.orgs import org_service
from tripl.tests.conftest import TestSessionLocal, engine

GRANT_MODELS = (ProjectMember, EventTypeOwner, PlanBranchReviewer)


async def _org(member_ids: list[uuid.UUID]) -> uuid.UUID:
    org_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(Organization(id=org_id, slug=f"org-{org_id.hex[:10]}", name="Org"))
        await session.flush()
        for user_id in member_ids:
            session.add(
                OrganizationMember(
                    organization_id=org_id, user_id=user_id, role=OrganizationRole.member.value
                )
            )
        await session.commit()
    return org_id


async def _user() -> uuid.UUID:
    user_id = uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(User(id=user_id, email=f"u-{user_id.hex[:10]}@example.com", password_hash="x"))
        await session.commit()
    return user_id


async def _project_with_grants(org_id: uuid.UUID, user_ids: list[uuid.UUID]) -> None:
    """A project where each user is an editor, owns an event type and reviews a branch."""
    project_id, type_id, branch_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with TestSessionLocal() as session:
        session.add(
            Project(
                id=project_id,
                name="Shop",
                slug=f"shop-{project_id.hex[:10]}",
                organization_id=org_id,
            )
        )
        await session.flush()
        session.add(EventType(id=type_id, project_id=project_id, name="t", display_name="T"))
        session.add(PlanBranch(id=branch_id, project_id=project_id, name="work"))
        await session.flush()
        for user_id in user_ids:
            session.add(
                ProjectMember(
                    project_id=project_id, user_id=user_id, role=ProjectMemberRole.editor.value
                )
            )
            session.add(EventTypeOwner(event_type_id=type_id, user_id=user_id))
            session.add(PlanBranchReviewer(branch_id=branch_id, user_id=user_id))
        await session.commit()


async def _grants(user_id: uuid.UUID) -> list[int]:
    """How many rows of each of ``GRANT_MODELS`` the user holds."""
    async with TestSessionLocal() as session:
        return [
            len((await session.scalars(select(model.id).where(model.user_id == user_id))).all())
            for model in GRANT_MODELS
        ]


async def _remove(org_id: uuid.UUID, user_id: uuid.UUID) -> tuple[int, int]:
    """Deprovision the member; how many memberships went, in how many statements."""
    statements: list[str] = []

    def _record(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        statements.append(statement)

    async with TestSessionLocal() as session:
        event.listen(engine.sync_engine, "before_cursor_execute", _record)
        try:
            removed = await org_service.deprovision_member(session, org_id, user_id)
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _record)
        await session.commit()
    return removed.project_memberships, len(statements)


@pytest.mark.parametrize("projects", [0, 1, 3])
async def test_only_the_leavers_grants_in_that_organization_go(projects: int) -> None:
    leaver, colleague = await _user(), await _user()
    org_id = await _org([leaver, colleague])
    other_org = await _org([leaver])
    for _ in range(projects):
        await _project_with_grants(org_id, [leaver, colleague])
    await _project_with_grants(other_org, [leaver])

    memberships, _statements = await _remove(org_id, leaver)

    assert memberships == projects
    assert await _grants(leaver) == [1, 1, 1]
    assert await _grants(colleague) == [projects] * 3


async def test_the_statement_count_does_not_grow_with_the_projects() -> None:
    counts = []
    for projects in (1, 4):
        leaver = await _user()
        org_id = await _org([leaver])
        for _ in range(projects):
            await _project_with_grants(org_id, [leaver])
        memberships, statements = await _remove(org_id, leaver)
        assert memberships == projects
        counts.append(statements)
    assert counts[0] == counts[1]
