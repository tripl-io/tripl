"""Every reader of a stored branch choice drops it once main's value has moved."""

from __future__ import annotations

import copy
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from httpx import AsyncClient

from tripl.models.event_type import EventType
from tripl.models.variable import Variable
from tripl.services._plan_branch_three_way_model import PRESENCE_FIELD
from tripl.services.plan_branch_conflicts import detect_field_conflicts, main_value_hash
from tripl.services.plan_branch_merged_plan_service import merged_plan
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_plan_branch_conflicts_all_entities import _event, _field, _sides
from tripl.tests.test_plan_branch_update_from_main import EVENT, _edit, _ids, _one, _seed, _url

Snapshot = dict[str, Any]
Edit = Callable[[Snapshot, str], None]


def _row(key: str) -> Callable[[Snapshot], Snapshot]:
    return lambda payload: payload[key][0]


def _first_field(payload: Snapshot) -> Snapshot:
    return payload["event_types"][0]["field_definitions"][0]


def _set(row_of: Callable[[Snapshot], Snapshot], field: str) -> Edit:
    return lambda payload, value: row_of(payload).update({field: value})


def _delete_type(payload: Snapshot) -> None:
    del payload["event_types"][0]
    payload["events"] = []
    payload["relations"] = []


def _delete_field(payload: Snapshot) -> None:
    payload["event_types"][0]["field_definitions"] = []
    payload["relations"] = []


def _clear(key: str) -> Callable[[Snapshot], None]:
    return lambda payload: payload[key].clear()


def _value_of(key: str, name_key: str, name: str) -> Edit:
    return lambda payload, value: payload["events"][0].update(
        {key: [{name_key: name, "value": value}]}
    )


PRESENCE_EDITS: dict[str, tuple[Callable[[Snapshot], None], Edit]] = {
    "type": (_delete_type, _set(_row("event_types"), "description")),
    "type-field": (_delete_type, _set(_first_field, "description")),
    "type-added-field": (
        _delete_type,
        lambda payload, value: payload["event_types"][0].update(
            field_definitions=[_field("fd-name", "name"), _field("fd-new", value)]
        ),
    ),
    "type-event": (_delete_type, _set(_row("events"), "description")),
    "type-added-event": (
        _delete_type,
        lambda payload, value: payload.update(
            events=[_event("ev-1", "purchase"), _event("ev-new", value)]
        ),
    ),
    "type-relation": (_delete_type, _set(_row("relations"), "description")),
    "field": (_delete_field, _set(_first_field, "description")),
    "field-value": (_delete_field, _value_of("field_values", "field_name", "name")),
    "field-relation": (_delete_field, _set(_row("relations"), "description")),
    "meta-field": (_clear("meta_fields"), _set(_row("meta_fields"), "display_name")),
    "meta-value": (_clear("meta_fields"), _value_of("meta_values", "meta_field_name", "team")),
    "variable": (_clear("variables"), _set(_row("variables"), "description")),
    "variable-name": (_clear("variables"), _set(_row("variables"), "name")),
    "event": (_clear("events"), _set(_row("events"), "description")),
    "event-name": (_clear("events"), _set(_row("events"), "name")),
    "relation": (_clear("relations"), _set(_row("relations"), "description")),
}


@pytest.mark.parametrize("case", PRESENCE_EDITS)
def test_a_choice_on_a_deletion_is_pinned_to_all_of_mains_row(case: str) -> None:
    delete, edit = PRESENCE_EDITS[case]

    def pinned(value: str) -> str:
        base, main, branch = copy.deepcopy(_sides())
        delete(branch)
        edit(main, value)
        rows = detect_field_conflicts(base, main, branch, origins_complete=True)
        [row] = [row for row in rows if row["field"] == PRESENCE_FIELD]
        return main_value_hash(row)

    assert pinned("first") == pinned("first")
    assert pinned("first") != pinned("second")


async def _choose(client: AsyncClient, slug: str, branch_id: str, **pick: str) -> None:
    saved = await client.post(_url(slug, branch_id, "resolutions"), json=pick)
    assert saved.status_code == 201, saved.text


@pytest.mark.parametrize("choice", ["ours", "theirs"])
async def test_the_merge_preview_counts_it_as_unresolved(client: AsyncClient, choice: str) -> None:
    slug = f"stale-preview-{choice}"
    branch_id = await _seed(client, slug)
    _project_id, main_id = await _ids(slug)
    await _edit(EventType, main_id, {"name": "track"}, color="#111111")
    await _edit(EventType, branch_id, {"name": "track"}, color="#333333")

    async def blocked() -> tuple[bool, int]:
        resp = await client.get(
            _url(slug, branch_id, "merge-preview/event"),
            params={"event_type": "track", "event_name": EVENT},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        return body["branch_merge_blocked"], body["other_blocking_count"]

    pick = {
        "entity_type": "event_type",
        "entity_name": "track",
        "field_name": "color",
        "choice": choice,
    }
    assert await blocked() == (True, 1)
    await _choose(client, slug, branch_id, **pick)
    assert await blocked() == (False, 0)
    await _edit(EventType, main_id, {"name": "track"}, color="#222222")
    assert await blocked() == (True, 1)


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("choice", ["ours", "theirs"])
async def test_update_from_main_asks_again(client: AsyncClient, choice: str, inline: bool) -> None:
    slug = f"stale-update-{choice}-{int(inline)}"
    branch_id = await _seed(client, slug)
    project_id, main_id = await _ids(slug)
    await _edit(Variable, main_id, {"name": "currency"}, description="first")
    await _edit(Variable, branch_id, {"name": "currency"}, description="own")
    pick = {
        "entity_type": "variable",
        "entity_name": "currency",
        "field_name": "description",
        "choice": choice,
    }
    await _choose(client, slug, branch_id, **pick)

    async def preview() -> dict[str, Any]:
        resp = await client.get(_url(slug, branch_id))
        assert resp.status_code == 200, resp.text
        return resp.json()

    async def merged_side() -> tuple[str, bool]:
        async with TestSessionLocal() as session:
            plan = await merged_plan(session, project_id, uuid.UUID(branch_id))
        [note] = plan.conflicts
        return note["taken"], note["stored_choice"]

    assert (await preview())["conflicts"]["unresolved_count"] == 0
    assert await merged_side() == ("main" if choice == "ours" else "branch", True)

    await _edit(Variable, main_id, {"name": "currency"}, description="second")
    stale = await preview()
    assert stale["conflicts"]["unresolved_count"] == 1
    assert await merged_side() == ("branch", False)

    body: dict[str, Any] = {"expected_main_hash": stale["main_hash"]}
    if inline:
        body["resolutions"] = [pick]
    resp = await client.post(_url(slug, branch_id), json=body)
    kept = (await _one(Variable, branch_id, name="currency")).description
    if inline:
        assert resp.status_code == 200, resp.text
        assert kept == ("second" if choice == "ours" else "own")
    else:
        assert resp.status_code == 409, resp.text
        assert resp.json()["detail"]["unresolved_conflicts"] == [
            {"entity_type": "variable", "name": "currency", "field": "description"}
        ]
        assert kept == "own"


@pytest.mark.parametrize("choice", ["ours", "theirs"])
async def test_a_deletion_is_asked_about_again_once_main_edits_the_row_further(
    client: AsyncClient, choice: str
) -> None:
    slug = f"stale-presence-{choice}"
    branch_id = await _seed(client, slug)
    _project_id, main_id = await _ids(slug)
    await _edit(Variable, main_id, {"name": "country"}, description="first")
    row = await _one(Variable, branch_id, name="country")
    async with TestSessionLocal() as session:
        await session.delete(await session.get(Variable, row.id))
        await session.commit()
    await _choose(
        client,
        slug,
        branch_id,
        entity_type="variable",
        entity_name="country",
        field_name=PRESENCE_FIELD,
        choice=choice,
    )

    async def preview() -> dict[str, Any]:
        resp = await client.get(_url(slug, branch_id))
        assert resp.status_code == 200, resp.text
        return resp.json()

    assert (await preview())["conflicts"]["unresolved_count"] == 0
    await _edit(Variable, main_id, {"name": "country"}, description="second")
    stale = await preview()
    assert stale["conflicts"]["unresolved_count"] == 1
    resp = await client.post(_url(slug, branch_id), json={"expected_main_hash": stale["main_hash"]})
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["unresolved_conflicts"] == [
        {"entity_type": "variable", "name": "country", "field": PRESENCE_FIELD}
    ]
