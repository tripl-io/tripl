"""A signed-in client that asks from a plan branch."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from httpx import ASGITransport, AsyncClient

from tripl.main import app
from tripl.tests._members import add_member_by_slug
from tripl.tests._rbac_accounts import _register, _set_role


@asynccontextmanager
async def _signed_in_as(
    principal: str, owner: AsyncClient, slug: str
) -> AsyncIterator[tuple[AsyncClient, dict[str, str]]]:
    """A second client acting as ``principal``, with the headers it must send.

    The viewer is made a member of ``slug`` so the answer under test is the
    write gate's 403, not the membership gate's 404.
    """
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as other:
        if principal == "read-key":
            resp = await owner.post("/api/v1/me/api-keys", json={"name": "agent", "scope": "read"})
            assert resp.status_code == 201, resp.text
            yield other, {"Authorization": f"Bearer {resp.json()['token']}"}
            return
        await _register(other, "viewer@example.com")
        await add_member_by_slug(slug, "viewer@example.com", "viewer")
        # A role change ends the user's sessions, so sign in again after it.
        await _set_role(owner, "viewer@example.com", "viewer")
        resp = await other.post(
            "/api/v1/auth/login",
            json={"email": "viewer@example.com", "password": "Password123!"},
        )
        assert resp.status_code == 200, resp.text
        # A plain organization member whose row in this project is read-only.
        assert resp.json()["role"] == "member"
        project = await other.get(f"/api/v1/projects/{slug}")
        assert project.status_code == 200, project.text
        assert project.json()["my_role"] == "viewer"
        assert project.json()["can_mutate"] is False
        yield other, {}
