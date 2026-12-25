"""A merged branch, its diff and its revert."""

from httpx import AsyncClient


async def _seed(client: AsyncClient, slug: str) -> tuple[str, str, str]:
    """A project on main with one event type, one field and one event."""
    project = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert project.status_code == 201
    event_type = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "track", "display_name": "Track"},
    )
    et_id = event_type.json()["id"]
    field = await client.post(
        f"/api/v1/projects/{slug}/event-types/{et_id}/fields",
        json={"name": "currency", "display_name": "Currency", "field_type": "string"},
    )
    field_id = field.json()["id"]
    event = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={
            "event_type_id": et_id,
            "name": "purchase:success",
            "description": "on main",
            "field_values": [{"field_definition_id": field_id, "value": "USD"}],
        },
    )
    assert event.status_code == 201
    return et_id, field_id, event.json()["id"]


async def _branch(client: AsyncClient, slug: str, name: str = "feature") -> str:
    resp = await client.post(f"/api/v1/projects/{slug}/branches", json={"name": name})
    assert resp.status_code == 201
    return resp.json()["id"]


async def _revert(client: AsyncClient, slug: str, branch_id: str, **body):
    return await client.post(f"/api/v1/projects/{slug}/branches/{branch_id}/revert", json=body)


async def _diff(client: AsyncClient, slug: str, branch_id: str) -> dict:
    resp = await client.get(f"/api/v1/projects/{slug}/branches/{branch_id}/diff")
    assert resp.status_code == 200
    return resp.json()
