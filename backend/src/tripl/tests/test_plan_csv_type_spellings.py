"""A CSV may spell one event type by its name and by its display name."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.event import Event
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.tests.conftest import TestSessionLocal

_HEADER = "event,event_type,description,property,property_type,required"
_SPELLINGS = ("screen_view", "Screen Views", "SCREEN_VIEW", "screen views")


async def _seed(client: AsyncClient, slug: str, *, event_exists: bool) -> str:
    project = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert project.status_code == 201, project.text
    created = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "screen_view", "display_name": "Screen Views"},
    )
    assert created.status_code == 201, created.text
    type_id = str(created.json()["id"])
    if event_exists:
        event = await client.post(
            f"/api/v1/projects/{slug}/events",
            json={"event_type_id": type_id, "name": "signup"},
        )
        assert event.status_code == 201, event.text
    return type_id


@pytest.mark.asyncio
@pytest.mark.parametrize("event_exists", [False, True])
async def test_every_spelling_of_a_type_names_the_same_event(
    client: AsyncClient, event_exists: bool
) -> None:
    slug = "csv-spellings"
    type_id = await _seed(client, slug, event_exists=event_exists)
    text = "\n".join([_HEADER, *(f"signup,{label},,plan_id,string,true" for label in _SPELLINGS)])
    url = f"/api/v1/projects/{slug}/plan/import-csv"

    preview = await client.post(f"{url}/preview", json={"csv": text})
    assert preview.status_code == 200, preview.text
    assert preview.json()["errors"] == []
    assert sorted((c["kind"], c["action"]) for c in preview.json()["changes"]) == [
        ("event", "skip" if event_exists else "create"),
        ("event_property", "create"),
        ("event_type", "skip"),
        ("property", "create"),
    ]

    applied = await client.post(url, json={"csv": text})
    assert applied.status_code == 200, applied.text
    async with TestSessionLocal() as session:
        events = (await session.execute(select(Event.name, Event.event_type_id))).all()
        entries = (await session.execute(select(VariableEventValueOverride.id))).all()
    assert [(name, str(event_type_id)) for name, event_type_id in events] == [("signup", type_id)]
    assert len(entries) == 1


@pytest.mark.asyncio
async def test_rows_that_disagree_across_spellings_are_reported(client: AsyncClient) -> None:
    slug = "csv-spellings-conflict"
    await _seed(client, slug, event_exists=False)
    text = "\n".join([_HEADER, "signup,screen_view,One,,,", "signup,Screen Views,Two,,,"])
    preview = await client.post(
        f"/api/v1/projects/{slug}/plan/import-csv/preview", json={"csv": text}
    )
    assert preview.status_code == 200, preview.text
    assert [error["line"] for error in preview.json()["errors"]] == [3]
    assert preview.json()["can_apply"] is False
