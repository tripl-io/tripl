"""People with organization roles and projects."""

from __future__ import annotations

import uuid

from httpx import AsyncClient
from sqlalchemy import delete, select

from tripl.models.organization import (
    DEFAULT_ORG_ID,
    OrganizationMember,
)
from tripl.models.project import Project
from tripl.models.user import User
from tripl.tests._members import add_org_member
from tripl.tests.conftest import TestSessionLocal


async def _set_org_role(user_id: uuid.UUID, role: str, org_id: uuid.UUID = DEFAULT_ORG_ID) -> None:
    async with TestSessionLocal() as session:
        await add_org_member(session, user_id, role, org_id=org_id)


async def _leave_org(user_id: uuid.UUID, org_id: uuid.UUID = DEFAULT_ORG_ID) -> None:
    async with TestSessionLocal() as session:
        await session.execute(
            delete(OrganizationMember).where(
                OrganizationMember.organization_id == org_id,
                OrganizationMember.user_id == user_id,
            )
        )
        await session.commit()


async def _project_id(slug: str, org_id: uuid.UUID = DEFAULT_ORG_ID) -> uuid.UUID:
    async with TestSessionLocal() as session:
        project_id = await session.scalar(
            select(Project.id).where(Project.slug == slug, Project.organization_id == org_id)
        )
    assert project_id is not None
    return project_id


async def _user(user_id: uuid.UUID) -> User:
    async with TestSessionLocal() as session:
        user = await session.get(User, user_id)
    assert user is not None
    return user


async def _create_project(client: AsyncClient, slug: str, prefix: str = "/api/v1") -> None:
    resp = await client.post(f"{prefix}/projects", json={"name": slug, "slug": slug})
    assert resp.status_code == 201, resp.text
