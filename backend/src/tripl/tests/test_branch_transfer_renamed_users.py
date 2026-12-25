"""A move takes along the renamed rows that use what it takes off the source.

Undoing an addition on the source deletes the row and, with it, every value,
successor and override that hangs off it. A renamed event or variable is as
much a user of the row as a changed one.
"""

from __future__ import annotations

import copy
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_meta_value import EventMetaValue
from tripl.models.field_definition import FieldDefinition
from tripl.models.meta_field_definition import MetaFieldDefinition
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.services._plan_branch_transfer_deps import Sides, Unit, build_units, transfer_closure
from tripl.services.plan_revision_service import compute_plan_diff_entries
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_analyst_feedback_branch_transfer import (
    _add_event,
    _add_field,
    _branch,
    _ref,
    _rows,
    _transfer,
)
from tripl.tests.test_analyst_feedback_branch_transfer_deps import (
    _copy,
    _et,
    _ev,
    _fd,
    _mf,
    _names,
    _pick,
    _plan,
    _var,
)
from tripl.tests.test_plan_branch_update_from_main import EVENT, _edit, _ids, _one, _seed

# (the added row that moves, the renamed row's type, what of it uses the row)
_USES: list[tuple[str, str, str, dict[str, Any]]] = [
    (
        "field_definition",
        "event",
        "field value",
        {"field_values": [{"field_name": "moved", "value": "pro", "is_authored": True}]},
    ),
    (
        "meta_field",
        "event",
        "meta value",
        {"meta_values": [{"meta_field_name": "moved", "value": "growth"}]},
    ),
    ("event", "event", "successor", {"superseded_by": "track.moved"}),
    (
        "event",
        "variable",
        "override",
        {
            "event_value_overrides": [
                {
                    "event_type_name": "track",
                    "event_name": "moved",
                    "values": ["EUR"],
                    "required": False,
                }
            ]
        },
    ),
    (
        "variable",
        "event",
        "token",
        {"field_values": [{"field_name": "name", "value": "${moved}", "is_authored": True}]},
    ),
]


def _units_with_rename(moved: str, user: str, use: dict[str, Any]) -> list[Unit]:
    base = _plan(event_types=[_et("track", _fd("name"))], events=[_ev("old")])
    base["variables"].append(_var("old"))
    source = _copy(base, "s")
    if moved == "field_definition":
        source["event_types"][0]["field_definitions"].append(_fd("moved", side="s"))
    elif moved == "meta_field":
        source["meta_fields"].append(_mf("moved", side="s"))
    elif moved == "event":
        source["events"].append(_ev("moved", side="s"))
    else:
        source["variables"].append(_var("moved", side="s"))
    row = source[f"{user}s"][0]
    row.update({"name": "new", **copy.deepcopy(use)})
    entries = compute_plan_diff_entries(base, source, origins_complete=True)
    [removed] = [i for i, e in enumerate(entries) if (e.entity_type, e.name) == (user, "old")]
    [added] = [i for i, e in enumerate(entries) if (e.entity_type, e.name) == (user, "new")]
    sides = Sides(source=source, base=base, target=_copy(base, "t"))
    return build_units(entries, [(removed, added)], sides)


@pytest.mark.parametrize(
    ("moved", "user", "use"),
    [(moved, user, use) for moved, user, _, use in _USES],
    ids=[f"{user}-{what}" for _, user, what, _ in _USES],
)
def test_a_move_carries_a_renamed_row_that_uses_the_moved_addition(
    moved: str, user: str, use: dict[str, Any]
) -> None:
    units = _units_with_rename(moved, user, use)
    selected = [_pick(units, moved, "moved")]
    carried = transfer_closure(selected, units, mode="move").carried
    assert _names(carried) == {(user, "old"): "moved"}
    assert [unit.kind for unit, _ in carried] == ["renamed"]
    assert transfer_closure(selected, units, mode="copy").carried == []


def test_a_renamed_row_that_does_not_use_the_moved_addition_stays() -> None:
    units = _units_with_rename("field_definition", "event", {"description": "edited"})
    closure = transfer_closure([_pick(units, "field_definition", "moved")], units, mode="move")
    assert closure.carried == []


@pytest.mark.asyncio
@pytest.mark.parametrize("use", ["field value", "meta value", "successor", "override"])
async def test_a_moved_addition_keeps_what_a_renamed_row_holds_for_it(
    client: AsyncClient, use: str
) -> None:
    slug = f"xfer-renamed-{use.replace(' ', '-')}"
    source = await _seed(client, slug)
    target = await _branch(client, slug, "task-2")
    project_id, _main_id = await _ids(slug)
    source_id = uuid.UUID(source)
    event = await _one(Event, source, name=EVENT)
    if use == "override":
        await _edit(Variable, source, {"name": "country"}, name="region")
    else:
        await _edit(Event, source, {"name": EVENT}, name="purchase:done")

    if use == "field value":
        ref = _ref("field_definition", "moved", "track")
        field_id = await _add_field(source, "moved")
        async with TestSessionLocal() as session:
            session.add(
                EventFieldValue(
                    event_id=event.id, field_definition_id=field_id, value="pro", is_authored=True
                )
            )
            await session.commit()
    elif use == "meta value":
        ref = _ref("meta_field", "moved")
        async with TestSessionLocal() as session:
            meta = MetaFieldDefinition(
                project_id=project_id,
                branch_id=source_id,
                name="moved",
                display_name="Moved",
                field_type="string",
                sensitivity="none",
            )
            session.add(meta)
            await session.flush()
            session.add(
                EventMetaValue(event_id=event.id, meta_field_definition_id=meta.id, value="pro")
            )
            await session.commit()
    else:
        ref = _ref("event", "moved", "track")
        moved_id = await _add_event(project_id, source, "moved")
        if use == "successor":
            await _edit(Event, source, {"name": "purchase:done"}, superseded_by_event_id=moved_id)
        else:
            region = await _one(Variable, source, name="region")
            async with TestSessionLocal() as session:
                session.add(
                    VariableEventValueOverride(
                        project_id=project_id,
                        branch_id=source_id,
                        variable_id=region.id,
                        event_id=moved_id,
                        values=["DE"],
                    )
                )
                await session.commit()

    resp = await _transfer(client, slug, source, target, "move", ref)
    assert resp.status_code == 200, resp.text

    assert await _rows(client, slug, source) == set()
    if use == "override":
        region = await _one(Variable, target, name="region")
        moved = await _one(Event, target, name="moved")
        override = await _one(VariableEventValueOverride, target, variable_id=region.id)
        assert (override.event_id, override.values) == (moved.id, ["DE"])
        return
    landed = await _one(Event, target, name="purchase:done")
    if use == "successor":
        assert landed.superseded_by_event_id == (await _one(Event, target, name="moved")).id
        return
    values = (
        select(EventFieldValue.value)
        .join(FieldDefinition, FieldDefinition.id == EventFieldValue.field_definition_id)
        .where(EventFieldValue.event_id == landed.id, FieldDefinition.name == "moved")
        if use == "field value"
        else select(EventMetaValue.value).where(EventMetaValue.event_id == landed.id)
    )
    async with TestSessionLocal() as session:
        assert list((await session.execute(values)).scalars()) == ["pro"]
