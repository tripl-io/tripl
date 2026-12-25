"""An event payload naming one field twice is refused with 422 at every door."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from tripl.tests._docs_helpers import create_project, seed_plan


@pytest.mark.parametrize("second", ["a", "b"], ids=["same value", "other value"])
@pytest.mark.parametrize("door", ["create", "bulk create", "update"])
async def test_a_repeated_field_is_a_422(client: AsyncClient, door: str, second: str) -> None:
    slug = f"repeated-{door.replace(' ', '-')}-{second}"
    await create_project(client, slug)
    ids = await seed_plan(client, slug)
    field_values = [
        {"field_definition_id": ids["field_id"], "value": value} for value in ("a", second)
    ]
    body = {
        "event_type_id": ids["event_type_id"],
        "name": "refund",
        "field_values": field_values,
    }
    events = f"/api/v1/projects/{slug}/events"
    if door == "create":
        resp = await client.post(events, json=body)
    elif door == "bulk create":
        resp = await client.post(f"{events}/bulk", json=[body])
    else:
        resp = await client.patch(
            f"{events}/{ids['event_id']}", json={"field_values": field_values}
        )

    assert resp.status_code == 422, resp.text
    assert "more than once" in str(resp.json()["detail"])
    listed = (await client.get(events)).json()["items"]
    assert [item["name"] for item in listed] == ["purchase"]
