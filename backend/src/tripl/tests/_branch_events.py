"""Events and tracks written through a branch."""

from __future__ import annotations

from httpx import AsyncClient


async def _branch_track_id(client: AsyncClient, slug: str, branch_id: str, name: str) -> str:
    listed = await client.get(f"/api/v1/projects/{slug}/event-types?branch={branch_id}")
    return str(next(et["id"] for et in listed.json() if et["name"] == name))


async def _create_event(
    client: AsyncClient, slug: str, et_id: str, name: str, *, branch_id: str | None = None
) -> str:
    query = f"?branch={branch_id}" if branch_id else ""
    created = await client.post(
        f"/api/v1/projects/{slug}/events{query}", json={"event_type_id": et_id, "name": name}
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


async def _ask(client: AsyncClient, slug: str, event_id: str, body: str, **extra: str) -> str:
    resp = await client.post(
        f"/api/v1/projects/{slug}/events/{event_id}/comments", json={"body": body, **extra}
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])
