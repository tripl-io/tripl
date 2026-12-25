"""People and the password-reset links an admin mints for them."""

from __future__ import annotations

import uuid
from urllib.parse import parse_qs, urlsplit

from httpx import AsyncClient, Response

from tripl.models.organization import DEFAULT_ORG_ID
from tripl.tests._members import add_org_member
from tripl.tests._platform_world import API, new_client
from tripl.tests.conftest import TestSessionLocal

NEW_PASSWORD = "BrandNewPass9!"


async def _set_role(user_id: uuid.UUID, role: str, org_id: uuid.UUID = DEFAULT_ORG_ID) -> None:
    async with TestSessionLocal() as session:
        await add_org_member(session, user_id, role, org_id=org_id)


async def _mint(client: AsyncClient, user_id: uuid.UUID, org: str = "default") -> Response:
    return await client.post(f"{API}/orgs/{org}/members/{user_id}/password-reset-link")


def _token(minted_body: dict[str, str]) -> str:
    query = parse_qs(urlsplit(minted_body["reset_path"]).query)
    return query["reset_token"][0]


async def _login(email: str, password: str) -> int:
    async with new_client() as anon:
        resp = await anon.post(f"{API}/auth/login", json={"email": email, "password": password})
    return resp.status_code


async def _confirm(token: str, password: str = NEW_PASSWORD) -> int:
    async with new_client() as anon:
        resp = await anon.post(
            f"{API}/auth/password-reset/confirm",
            json={"token": token, "new_password": password},
        )
    return resp.status_code
