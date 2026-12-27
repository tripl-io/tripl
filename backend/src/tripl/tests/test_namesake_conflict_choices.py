"""One stored choice covers every same-named entity it would settle, as each stands."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.event import Event
from tripl.services.plan.plan_branch_conflicts import (
    conflicts_response,
    main_value_hash,
    main_value_hashes,
)
from tripl.tests._branch_conflicts import _event, _sides, detect_field_conflicts
from tripl.tests._branch_update import EVENT, _conflict_hashes, _edit, _ids, _seed, _url
from tripl.tests.conftest import TestSessionLocal

KEY = ("event", "track.purchase", "description")


def _rows(on_main: list[str]) -> list[dict[str, Any]]:
    """Conflicts of two namesakes both described on the branch, and on main as given."""
    base, main, branch = _sides()
    for side in (base, main):
        side["events"].append(_event("ev-2", "purchase"))
    branch["events"].append(_event("b-ev-2", "purchase", origin="ev-2"))
    for index, value in enumerate(on_main):
        main["events"][index]["description"] = value
        branch["events"][index]["description"] = f"branch {index}"
    return detect_field_conflicts(base, main, branch, origins_complete=True)


@pytest.mark.parametrize("on_main", [["x", "b"], ["a", "x"], ["b", "a"], ["a", ""], ["", "b"]])
def test_a_choice_is_pinned_to_every_namesakes_value(on_main: list[str]) -> None:
    pinned = main_value_hashes(_rows(["a", "b"]))[KEY]

    assert pinned == main_value_hashes(_rows(["a", "b"]))[KEY]
    assert pinned != main_value_hashes(_rows(on_main))[KEY]


def test_a_lone_row_is_pinned_to_its_own_value() -> None:
    [row] = _rows(["a", ""])

    assert main_value_hashes([row]) == {KEY: main_value_hash(row)}


def test_the_list_shows_every_row_the_choice_settles() -> None:
    rows = _rows(["a", "b"])

    open_ = conflicts_response(rows, {}, behind=True, merge_blocked=False)
    settled = conflicts_response(rows, {KEY: "ours"}, behind=True, merge_blocked=False)

    [entity] = open_.entities
    assert [(f.field, f.ours, f.theirs) for f in entity.fields] == [
        ("description", "a", "branch 0"),
        ("description", "b", "branch 1"),
    ]
    assert (open_.unresolved_count, settled.unresolved_count) == (2, 0)


@pytest.mark.parametrize("choice", ["ours", "theirs"])
@pytest.mark.parametrize("moved", [0, 1])
@pytest.mark.parametrize("clashing", [(0, 1), (0,), (1,)])
async def test_a_choice_never_settles_a_namesake_main_moved_since(
    client: AsyncClient, clashing: tuple[int, ...], moved: int, choice: str
) -> None:
    slug = f"namesakes-{len(clashing)}{clashing[0]}-{moved}-{choice}"

    async def namesake(session: Any, project_id: uuid.UUID, main_id: uuid.UUID) -> None:
        event = await session.scalar(
            select(Event).where(Event.branch_id == main_id, Event.name == EVENT)
        )
        session.add(
            Event(
                project_id=project_id,
                branch_id=main_id,
                event_type_id=event.event_type_id,
                name=EVENT,
            )
        )

    branch_id = await _seed(client, slug, namesake)
    _project_id, main_id = await _ids(slug)
    async with TestSessionLocal() as session:
        ids = list(
            await session.scalars(
                select(Event.id)
                .where(Event.branch_id == main_id, Event.name == EVENT)
                .order_by(Event.id)
            )
        )
    for index, event_id in enumerate(ids):
        await _edit(Event, branch_id, {"origin_id": event_id}, description=f"branch {index}")
        if index in clashing:
            await _edit(Event, main_id, {"id": event_id}, description=f"main {index}")
    for action in ("submit", "approve"):
        done = await client.post(_url(slug, branch_id, "transition"), json={"action": action})
        assert done.status_code == 200, done.text

    async def choose() -> None:
        hashes = await _conflict_hashes(client, slug, branch_id)
        saved = await client.post(
            _url(slug, branch_id, "resolutions"),
            json={
                "entity_type": "event",
                "entity_name": f"track.{EVENT}",
                "field_name": "description",
                "choice": choice,
                "main_value_hash": hashes[("event", f"track.{EVENT}", "description")],
            },
        )
        assert saved.status_code == 201, saved.text

    async def on_main() -> list[str]:
        async with TestSessionLocal() as session:
            return list(
                await session.scalars(
                    select(Event.description).where(Event.id.in_(ids)).order_by(Event.id)
                )
            )

    await choose()
    await _edit(Event, main_id, {"id": ids[moved]}, description="main again")
    before = await on_main()
    refused = await client.post(_url(slug, branch_id, "merge"))

    assert refused.status_code == 409, refused.text
    open_rows = refused.json()["detail"]["unresolved_field_conflicts"]
    assert len(open_rows) == len({*clashing, moved})
    assert await on_main() == before

    await choose()
    merged = await client.post(_url(slug, branch_id, "merge"))

    assert merged.status_code == 200, merged.text
    assert await on_main() == [
        before[index] if choice == "ours" and before[index] else f"branch {index}"
        for index in range(2)
    ]
