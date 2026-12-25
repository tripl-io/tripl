"""The merge gate follows a renamed row, and an old choice never covers a new value.

The gate reads the overlaps of the three-way plan "Update from main" applies.
The pure half runs both name-editable entities through every pairing of a
rename with an edit, a deletion or another rename; the endpoint half merges.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from httpx import AsyncClient

from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.variable import Variable
from tripl.services.plan_branch_conflicts import merge_blocking_conflicts
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_plan_branch_conflicts_all_entities import _event, _sides
from tripl.tests.test_plan_branch_update_from_main import (
    EVENT,
    _approve_and_merge,
    _edit,
    _ids,
    _one,
    _seed,
    _url,
)

RENAMEABLE = [("event", "events", "track.{}"), ("variable", "variables", "{}")]


def _blocking(base: dict, main: dict, branch: dict, **kwargs: Any) -> list[tuple[str, str]]:
    rows = merge_blocking_conflicts(base, main, branch, **{"origins_complete": True, **kwargs})
    return [(row["entity_type"], row["name"]) for row in rows]


@pytest.mark.parametrize(("entity_type", "key", "named"), RENAMEABLE)
@pytest.mark.parametrize("also_edits", [False, True])
@pytest.mark.parametrize("renamed_on", ["main", "branch"])
def test_a_rename_against_a_deletion_blocks(
    entity_type: str, key: str, named: str, also_edits: bool, renamed_on: str
) -> None:
    base, main, branch = _sides()
    renaming, deleting = (main, branch) if renamed_on == "main" else (branch, main)
    renaming[key][0]["name"] = "moved"
    if also_edits:
        renaming[key][0]["description"] = "edited"
    deleting[key] = []

    assert _blocking(base, main, branch) == [(entity_type, named.format("moved"))]


@pytest.mark.parametrize(("entity_type", "key", "named"), RENAMEABLE)
def test_two_different_renames_block_and_the_same_one_does_not(
    entity_type: str, key: str, named: str
) -> None:
    base, main, branch = _sides()
    main[key][0]["name"] = "on_main"
    branch[key][0]["name"] = "on_branch"
    assert _blocking(base, main, branch) == [(entity_type, named.format("on_branch"))]

    main[key][0]["name"] = "on_branch"
    assert _blocking(base, main, branch) == []


@pytest.mark.parametrize(("entity_type", "key", "named"), RENAMEABLE)
def test_a_branch_rename_beside_a_main_edit_does_not_block(
    entity_type: str, key: str, named: str
) -> None:
    base, main, branch = _sides()
    branch[key][0]["name"] = "moved"
    main[key][0]["description"] = "main"

    assert _blocking(base, main, branch) == []


def test_a_main_rename_beside_a_branch_edit_blocks_only_where_the_merge_cannot_follow() -> None:
    """The merge finds a main event by id, but a main variable by its base name."""
    base, main, branch = _sides()
    main["events"][0]["name"] = "moved"
    branch["events"][0]["description"] = "branch"
    assert _blocking(base, main, branch) == []

    main["variables"][0]["name"] = "moved"
    assert _blocking(base, main, branch) == []
    branch["variables"][0]["description"] = "branch"
    assert _blocking(base, main, branch) == [("variable", "currency")]


@pytest.mark.parametrize("renamed_on", ["main", "branch"])
def test_a_respelled_token_beside_an_edit_of_the_same_values_blocks(renamed_on: str) -> None:
    """The merge writes an event's values whole, in the branch's spelling."""
    base, main, branch = _sides()
    for side in (base, main, branch):
        side["events"][0]["field_values"] = [{"field_name": "name", "value": "${currency}"}]
    renaming, editing = (main, branch) if renamed_on == "main" else (branch, main)
    renaming["variables"][0]["name"] = "money"
    renaming["events"][0]["field_values"][0]["value"] = "${money}"
    assert _blocking(base, main, branch) == []

    editing["events"][0]["field_values"][0]["value"] = "${currency}!"
    assert _blocking(base, main, branch) == [("event", "track.purchase")]


@pytest.mark.parametrize("renamed_on", ["main", "branch"])
def test_a_variable_renamed_onto_a_name_the_other_side_added_blocks(renamed_on: str) -> None:
    """The merge matches variables by name, so the two would be written into one row."""
    base, main, branch = _sides()
    renaming, adding = (main, branch) if renamed_on == "main" else (branch, main)
    renaming["variables"][0]["name"] = "money"
    adding["variables"].append(
        {**copy.deepcopy(base["variables"][0]), "id": "new", "name": "money", "source_name": "S2"}
    )

    assert _blocking(base, main, branch) == [("variable", "money")]


@pytest.mark.parametrize("taken_by", ["add", "rename"])
@pytest.mark.parametrize("renamed_on", ["main", "branch"])
def test_an_event_renamed_onto_a_name_the_other_side_took_blocks(
    renamed_on: str, taken_by: str
) -> None:
    """The merge renames main's row by id, so main would hold two events of one name."""
    base, main, branch = _sides()
    for side in (base, main):
        side["events"].append(_event("ev-2", "refund"))
    branch["events"].append(_event("b-ev-2", "refund", origin="ev-2"))
    renaming, taking = (main, branch) if renamed_on == "main" else (branch, main)
    renaming["events"][0]["name"] = "F"
    if taken_by == "rename":
        taking["events"][1]["name"] = "F"
    else:
        taking["events"].append(_event("new", "F", source_name="S2"))

    assert _blocking(base, main, branch) == [("event", "track.F")]


def test_an_event_renamed_onto_a_name_taken_under_another_type_does_not_block() -> None:
    base, main, branch = _sides()
    branch["events"][0]["name"] = "F"
    main["events"].append(_event("new", "F", et="screen"))
    assert _blocking(base, main, branch) == []


def test_a_main_edit_of_a_namesake_nothing_places_blocks() -> None:
    base, main, branch = _sides()
    for side in (base, main):
        side["events"].append(_event("ev-2", "purchase"))
    branch["events"].append(_event("b-ev-2", "purchase"))
    for item in branch["events"]:
        item.pop("origin_id", None)
    assert _blocking(base, main, branch, origins_complete=False) == []

    main["events"][0]["description"] = "main"
    assert _blocking(base, main, branch, origins_complete=False) == [("event", "track.purchase")]


# --- the merge ---------------------------------------------------------------


async def _delete(model: Any, branch_id: Any, name: str) -> None:
    row = await _one(model, branch_id, name=name)
    async with TestSessionLocal() as session:
        await session.delete(await session.get(model, row.id))
        await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(("model", "name"), [(Event, EVENT), (Variable, "country")])
async def test_a_row_main_renamed_survives_a_branch_that_deleted_it(
    client: AsyncClient, model: Any, name: str
) -> None:
    slug = f"gate-rename-delete-{model.__tablename__}"
    branch_id = await _seed(client, slug)
    _project_id, main_id = await _ids(slug)
    await _edit(model, main_id, {"name": name}, name="moved", description="main work")
    await _delete(model, branch_id, name)

    merged = await _approve_and_merge(client, slug, branch_id)

    assert merged.status_code == 409, merged.text
    assert len(merged.json()["detail"]["conflicts"]) == 1
    assert (await _one(model, main_id, name="moved")).description == "main work"


@pytest.mark.asyncio
@pytest.mark.parametrize(("model", "name"), [(Event, EVENT), (Variable, "country")])
async def test_a_branch_rename_and_a_main_edit_both_land(
    client: AsyncClient, model: Any, name: str
) -> None:
    slug = f"gate-rename-edit-{model.__tablename__}"
    branch_id = await _seed(client, slug)
    _project_id, main_id = await _ids(slug)
    before = await _one(model, main_id, name=name)
    await _edit(model, main_id, {"name": name}, description="main work")
    await _edit(model, branch_id, {"name": name}, name="moved")

    merged = await _approve_and_merge(client, slug, branch_id)

    assert merged.status_code == 200, merged.text
    after = await _one(model, main_id, name="moved")
    assert (after.id, after.description) == (before.id, "main work")


@pytest.mark.asyncio
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("choice", ["ours", "theirs"])
@pytest.mark.parametrize("field", ["display_name", "description", "color"])
async def test_a_choice_made_against_an_older_main_value_is_asked_again(
    client: AsyncClient, field: str, choice: str, batch: bool
) -> None:
    slug = f"gate-stale-{field.replace('_', '-')}-{choice}-{int(batch)}"
    branch_id = await _seed(client, slug)
    _project_id, main_id = await _ids(slug)
    first, second, own = "#111111", "#222222", "#333333"
    await _edit(EventType, main_id, {"name": "track"}, **{field: first})
    await _edit(EventType, branch_id, {"name": "track"}, **{field: own})
    assert (await _approve_and_merge(client, slug, branch_id)).status_code == 409

    async def choose() -> None:
        pick = {
            "entity_type": "event_type",
            "entity_name": "track",
            "field_name": field,
            "choice": choice,
        }
        saved = await client.post(
            _url(slug, branch_id, "resolutions/batch" if batch else "resolutions"),
            json={"resolutions": [pick]} if batch else pick,
        )
        assert saved.status_code == 201, saved.text

    async def shown() -> str | None:
        body = (await client.get(_url(slug, branch_id, "conflicts"))).json()
        [entity] = body["entities"]
        return entity["fields"][0]["choice"]

    await choose()
    assert await shown() == choice
    await _edit(EventType, main_id, {"name": "track"}, **{field: second})

    assert await shown() is None
    refused = await client.post(_url(slug, branch_id, "merge"))
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["unresolved_field_conflicts"] == [
        {"entity_type": "event_type", "name": "track", "field": field}
    ]
    assert getattr(await _one(EventType, main_id, name="track"), field) == second

    await choose()
    merged = await client.post(_url(slug, branch_id, "merge"))
    assert merged.status_code == 200, merged.text
    landed = getattr(await _one(EventType, main_id, name="track"), field)
    assert landed == (second if choice == "ours" else own)
