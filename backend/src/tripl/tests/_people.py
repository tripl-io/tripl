"""Named accounts with their own cookie jars, registered over HTTP. Not a test module."""

import uuid

from httpx import AsyncClient

from tripl.tests._platform_world import API, PASSWORD, new_client


class People:
    """The first to register owns the default organization and operates the instance.

    Everyone after joins it as a member, with a verified address (self-hosted).
    """

    def __init__(self) -> None:
        self.clients: dict[str, AsyncClient] = {}
        self.ids: dict[str, uuid.UUID] = {}

    async def register(self, name: str) -> AsyncClient:
        client = new_client()
        resp = await client.post(
            f"{API}/auth/register",
            json={"email": f"{name}@example.com", "password": PASSWORD, "name": name},
        )
        assert resp.status_code == 201, resp.text
        self.clients[name] = client
        self.ids[name] = uuid.UUID(resp.json()["id"])
        return client

    def __getitem__(self, name: str) -> AsyncClient:
        return self.clients[name]

    async def aclose(self) -> None:
        for client in self.clients.values():
            await client.aclose()
