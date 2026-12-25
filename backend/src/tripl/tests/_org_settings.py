"""Registered clients moved between organizations."""

from __future__ import annotations

import uuid

from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from tripl.main import app
from tripl.models.organization import DEFAULT_ORG_ID, OrganizationMember
from tripl.tests._accounts import sign_up
from tripl.tests._members import add_org_member
from tripl.tests.conftest import TestSessionLocal

PASSWORD = "Password123!"


def _new_client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _register(client: AsyncClient, name: str) -> uuid.UUID:
    # Hosted: a verified default-org member, as hosted sign-up used to make.
    return await sign_up(client, email=f"{name}@example.com", password=PASSWORD, name=name)


async def _move_to_org(user_id: uuid.UUID, org_id: uuid.UUID, role: str) -> None:
    async with TestSessionLocal() as session:
        await session.execute(
            delete(OrganizationMember).where(
                OrganizationMember.user_id == user_id,
                OrganizationMember.organization_id == DEFAULT_ORG_ID,
            )
        )
        await session.commit()
        await add_org_member(session, user_id, role, org_id=org_id)
