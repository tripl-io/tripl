"""Every reader of a stored branch choice drops it once main's value has moved."""

from __future__ import annotations

import copy
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.plan_branch_merge_resolution import PlanBranchMergeResolution
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.services.plan.plan_branch_conflicts import main_value_hash
from tripl.services.plan.plan_branch_merged_plan_service import merged_plan
from tripl.services.plan.plan_branch_three_way_model import PRESENCE_FIELD
from tripl.tests._branch_conflicts import _event, _field, _sides, detect_field_conflicts
from tripl.tests._branch_update import (
    EVENT,
    _approve_and_merge,
    _conflict_hashes,
    _edit,
    _ids,
    _one,
    _seed,
    _url,
)
from tripl.tests.conftest import TestSessionLocal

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
    hashes = await _conflict_hashes(client, slug, branch_id)
    key = (pick["entity_type"], pick["entity_name"], pick["field_name"])
    saved = await client.post(
        _url(slug, branch_id, "resolutions"),
        json={**pick, "main_value_hash": hashes[key]},
    )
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
        fresh_hash = stale["conflicts"]["entities"][0]["fields"][0]["main_value_hash"]
        body["resolutions"] = [{**pick, "main_value_hash": fresh_hash}]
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


@pytest.mark.parametrize("batch", [False, True])
async def test_saving_a_choice_with_a_stale_main_value_hash_answers_409(
    client: AsyncClient, batch: bool
) -> None:
    slug = f"stale-save-hash-{int(batch)}"
    branch_id = await _seed(client, slug)
    _project_id, main_id = await _ids(slug)
    await _edit(EventType, main_id, {"name": "track"}, color="#111111")
    await _edit(EventType, branch_id, {"name": "track"}, color="#333333")

    url = _url(slug, branch_id, "resolutions/batch" if batch else "resolutions")

    def payload(pick: dict[str, str]) -> dict[str, Any]:
        return {"resolutions": [pick]} if batch else pick

    # Omitting main_value_hash is refused with 422 (required, no fallback).
    missing = {
        "entity_type": "event_type",
        "entity_name": "track",
        "field_name": "color",
        "choice": "theirs",
    }
    assert (await client.post(url, json=payload(missing))).status_code == 422

    first_conflicts = (await client.get(_url(slug, branch_id, "conflicts"))).json()
    first_hash = first_conflicts["entities"][0]["fields"][0]["main_value_hash"]
    assert first_hash

    # Main changes while the Conflicts panel is open.
    await _edit(EventType, main_id, {"name": "track"}, color="#222222")

    stale = await client.post(url, json=payload({**missing, "main_value_hash": first_hash}))
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["main_moved"] is True

    # Reloading conflicts yields the new hash, and saving with it succeeds.
    fresh_conflicts = (await client.get(_url(slug, branch_id, "conflicts"))).json()
    fresh_hash = fresh_conflicts["entities"][0]["fields"][0]["main_value_hash"]
    assert fresh_hash != first_hash
    assert fresh_conflicts["entities"][0]["fields"][0]["choice"] is None

    saved = await client.post(url, json=payload({**missing, "main_value_hash": fresh_hash}))
    assert saved.status_code == 201, saved.text


async def test_update_from_main_refuses_an_inline_choice_made_against_an_older_value(
    client: AsyncClient,
) -> None:
    slug = "stale-inline-hash"
    branch_id = await _seed(client, slug)
    _project_id, main_id = await _ids(slug)
    await _edit(Variable, main_id, {"name": "currency"}, description="first")
    await _edit(Variable, branch_id, {"name": "currency"}, description="own")
    key = ("variable", "currency", "description")

    async def update(value_hash: str) -> Any:
        pick = dict(zip(("entity_type", "entity_name", "field_name"), key, strict=True))
        return await client.post(
            _url(slug, branch_id),
            json={"resolutions": [{**pick, "choice": "ours", "main_value_hash": value_hash}]},
        )

    old = (await _conflict_hashes(client, slug, branch_id))[key]
    await _edit(Variable, main_id, {"name": "currency"}, description="second")

    refused = await update(old)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["main_moved"] is True
    assert (await _one(Variable, branch_id, name="currency")).description == "own"
    async with TestSessionLocal() as session:
        assert (await session.scalars(select(PlanBranchMergeResolution))).all() == []

    accepted = await update((await _conflict_hashes(client, slug, branch_id))[key])
    assert accepted.status_code == 200, accepted.text
    assert (await _one(Variable, branch_id, name="currency")).description == "second"


@pytest.mark.parametrize("way", ["inline", "single", "batch"])
async def test_a_conflict_another_choice_raises_can_be_settled(
    client: AsyncClient, way: str
) -> None:
    """Keeping the event main deleted leaves its override as the branch's own edit."""
    slug = f"raised-conflict-{way}"

    async def second_event(session: AsyncSession, project_id: uuid.UUID, main_id: Any) -> None:
        first = await session.scalar(select(Event).where(Event.branch_id == main_id))
        assert first is not None
        other = Event(
            project_id=project_id,
            branch_id=main_id,
            event_type_id=first.event_type_id,
            name="other",
            description="",
        )
        variable = await session.scalar(
            select(Variable).where(Variable.branch_id == main_id, Variable.name == "currency")
        )
        assert variable is not None
        session.add(other)
        await session.flush()
        for event, values in ((first, ["A"]), (other, ["old"])):
            session.add(
                VariableEventValueOverride(
                    project_id=project_id,
                    branch_id=main_id,
                    variable_id=variable.id,
                    event_id=event.id,
                    values=values,
                )
            )

    branch_id = await _seed(client, slug, second_event)
    _project_id, main_id = await _ids(slug)
    # Both sides end with the same overrides: main lost the one on the event it
    # deleted, the branch removed it by hand.
    for side in (main_id, uuid.UUID(branch_id)):
        async with TestSessionLocal() as session:
            overrides = await session.execute(
                select(VariableEventValueOverride, Event)
                .join(Event, Event.id == VariableEventValueOverride.event_id)
                .where(Event.branch_id == side)
            )
            for override, event in overrides.all():
                if event.name == "other":
                    override.values = ["B"]
                else:
                    await session.delete(override)
                    if side == main_id:
                        await session.delete(event)
            await session.commit()
    await _edit(Event, branch_id, {"name": EVENT}, description="mine")
    kept = ("event", f"track.{EVENT}", PRESENCE_FIELD)
    raised = ("variable", "currency", "event_value_overrides")

    def picks(hashes: dict[tuple[str, str, str], str], *keys: tuple[str, str, str]) -> list[Any]:
        return [
            {
                "entity_type": key[0],
                "entity_name": key[1],
                "field_name": key[2],
                "choice": "theirs",
                "main_value_hash": hashes[key],
            }
            for key in keys
        ]

    hashes = await _conflict_hashes(client, slug, branch_id)
    assert set(hashes) == {kept}
    if way == "inline":
        asked = await client.post(_url(slug, branch_id), json={"resolutions": picks(hashes, kept)})
        assert asked.status_code == 409, asked.text
        for entity in asked.json()["detail"]["conflicts"]["entities"]:
            for field in entity["fields"]:
                key = (entity["entity_type"], entity["name"], field["field"])
                hashes[key] = field["main_value_hash"]
        assert set(hashes) == {kept, raised}
        body: dict[str, Any] = {"resolutions": picks(hashes, kept, raised)}
        updated = await client.post(_url(slug, branch_id), json=body)
        assert updated.status_code == 200, updated.text
        return

    # Submitting a branch drops its choices, so it is approved before any is made.
    assert (await _approve_and_merge(client, slug, branch_id)).status_code == 409
    await _choose(client, slug, branch_id, **_named(kept))
    hashes = await _conflict_hashes(client, slug, branch_id)
    assert set(hashes) == {kept, raised}
    if way == "single":
        await _choose(client, slug, branch_id, **_named(raised))
    else:
        saved = await client.post(
            _url(slug, branch_id, "resolutions/batch"),
            json={"resolutions": picks(hashes, kept, raised)},
        )
        assert saved.status_code == 201, saved.text
    found = (await client.get(_url(slug, branch_id, "conflicts"))).json()
    assert found["unresolved_count"] == 0
    merged = await client.post(_url(slug, branch_id, "merge"))
    assert merged.status_code == 200, merged.text


def _named(key: tuple[str, str, str]) -> dict[str, str]:
    return {"entity_type": key[0], "entity_name": key[1], "field_name": key[2], "choice": "theirs"}
