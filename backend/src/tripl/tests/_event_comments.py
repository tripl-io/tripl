"""An event on a branch with its twin on main."""

from httpx import AsyncClient


async def _create_on_branch(client: AsyncClient, slug: str, branch_id: str, name: str) -> str:
    # A branch deep-copies its event types under new ids, so the event is
    # authored against the branch's own "track".
    branch_ets = await client.get(f"/api/v1/projects/{slug}/event-types?branch={branch_id}")
    branch_et_id = next(et["id"] for et in branch_ets.json() if et["name"] == "track")
    created = await client.post(
        f"/api/v1/projects/{slug}/events?branch={branch_id}",
        json={"event_type_id": branch_et_id, "name": name},
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


async def _event_id(client: AsyncClient, slug: str, name: str, *, branch: str = "") -> str:
    params = {"branch": branch} if branch else {}
    listed = await client.get(f"/api/v1/projects/{slug}/events", params=params)
    assert listed.status_code == 200
    return str(next(item["id"] for item in listed.json()["items"] if item["name"] == name))
