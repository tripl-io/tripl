"""``apply_ops`` against the real "Update from main", on the same branches.

``plan_branch_three_way_apply.apply_ops`` plays a three-way plan onto the
branch's SNAPSHOT; ``apply_update_plan`` writes the same plan onto its rows.
Each scenario builds a branch and moves main on, computes the snapshot
``apply_ops`` predicts with every overlap kept as the branch's, then runs the
real update with every overlap resolved ``theirs`` and snapshots the branch.
The two must agree on everything but row ids, which differ by construction.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.meta_field_definition import MetaFieldDefinition
from tripl.models.plan_branch import PlanBranch
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.services.plan.plan_branch_conflicts import main_value_hashes
from tripl.services.plan.plan_branch_landing import plan_merge
from tripl.services.plan.plan_branch_sides import read_sides
from tripl.services.plan.plan_branch_three_way import plan_three_way
from tripl.services.plan.plan_branch_three_way_apply import apply_ops
from tripl.services.plan.plan_branch_three_way_model import Op
from tripl.services.plan.plan_revision_service import build_plan_snapshot
from tripl.tests._branch_update import (
    EVENT,
    _approve_and_merge,
    _edit,
    _ids,
    _one,
    _rename_variable,
    _seed,
    _url,
)
from tripl.tests.conftest import TestSessionLocal

# Keys that name WHICH row, never what it says: the real update makes new
# rows, ``apply_ops`` keeps main's ids for what it creates.
_ROW_KEYS = frozenset(
    {
        "id",
        "origin_id",
        "event_type_id",
        "source_event_type_id",
        "target_event_type_id",
        "photos",
    }
)


def _strip(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k not in _ROW_KEYS}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


async def _predicted_and_rows(slug: str, branch_id: str) -> tuple[dict[str, Any], list[Any]]:
    project_id, main_id = await _ids(slug)
    async with TestSessionLocal() as session:
        branch = await session.get(PlanBranch, uuid.UUID(branch_id))
        assert branch is not None
        sides = await read_sides(session, project_id, branch, main_id)
        origins_complete = branch.origin_ids_complete
    assert sides.base is not None
    three = plan_three_way(
        sides.base,
        sides.main,
        sides.branch,
        origins_complete=origins_complete,
        default_choice="theirs",
    )
    assert not three.unresolved
    predicted = apply_ops(sides.branch, sides.main, three.ops, origins_complete=origins_complete)
    return predicted, three.rows


async def _assert_parity(client: AsyncClient, slug: str, branch_id: str) -> dict[str, Any]:
    predicted, rows = await _predicted_and_rows(slug, branch_id)
    hashes = main_value_hashes(rows)
    resolutions = [
        {
            "entity_type": row["entity_type"],
            "entity_name": row["name"],
            "field_name": row["field"],
            "choice": "theirs",
            "main_value_hash": hashes[(row["entity_type"], row["name"], row["field"])],
        }
        for row in rows
    ]
    updated = await client.post(_url(slug, branch_id), json={"resolutions": resolutions})
    assert updated.status_code == 200, updated.text
    project_id, _main_id = await _ids(slug)
    async with TestSessionLocal() as session:
        actual = await build_plan_snapshot(session, project_id, branch_id=uuid.UUID(branch_id))
    assert _strip(predicted) == _strip(actual)
    return predicted


async def _add_main_event(
    project_id: uuid.UUID, main_id: uuid.UUID, name: str, **values: Any
) -> uuid.UUID:
    async with TestSessionLocal() as session:
        track = await session.scalar(
            select(EventType).where(EventType.branch_id == main_id, EventType.name == "track")
        )
        assert track is not None
        event = Event(
            id=uuid.uuid4(),
            project_id=project_id,
            branch_id=main_id,
            event_type_id=track.id,
            name=name,
            **values,
        )
        session.add(event)
        await session.commit()
        return event.id


async def _add_override(
    project_id: uuid.UUID, branch_id: uuid.UUID, variable: str, event: str, values: list[str]
) -> None:
    async with TestSessionLocal() as session:
        variable_id = await session.scalar(
            select(Variable.id).where(Variable.branch_id == branch_id, Variable.name == variable)
        )
        event_id = await session.scalar(
            select(Event.id).where(Event.branch_id == branch_id, Event.name == event)
        )
        assert variable_id is not None and event_id is not None
        session.add(
            VariableEventValueOverride(
                id=uuid.uuid4(),
                project_id=project_id,
                branch_id=branch_id,
                variable_id=variable_id,
                event_id=event_id,
                values=values,
                required=False,
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_parity_clean_update(client: AsyncClient) -> None:
    slug = "twa-clean"
    branch_id = await _seed(client, slug)
    project_id, main_id = await _ids(slug)
    await _edit(EventType, main_id, {"name": "track"}, color="#abcdef")
    await _edit(MetaFieldDefinition, main_id, {"name": "team"}, display_name="Team (main)")
    await _add_main_event(project_id, main_id, "signup", description="new on main")
    async with TestSessionLocal() as session:
        country = await session.scalar(
            select(Variable).where(Variable.branch_id == main_id, Variable.name == "country")
        )
        await session.delete(country)
        await session.commit()
    await _edit(Event, branch_id, {"name": EVENT}, description="branch desc")

    merged = await _assert_parity(client, slug, branch_id)
    names = {event["name"] for event in merged["events"]}
    assert names == {EVENT, "signup"}
    assert [v["name"] for v in merged["variables"]] == ["currency"]


@pytest.mark.asyncio
async def test_parity_renames_and_references(client: AsyncClient) -> None:
    """Main renames a variable the branch's values name; the branch renames an
    event main then adds an override on; main adds an event with a successor."""
    slug = "twa-renames"
    branch_id = await _seed(client, slug)
    project_id, main_id = await _ids(slug)
    branch_uuid = uuid.UUID(branch_id)

    await _rename_variable(project_id, main_id, "currency", "money")
    await _edit(Event, branch_id, {"name": EVENT}, name="purchase:done")
    await _add_override(project_id, main_id, "country", EVENT, ["de", "fr"])
    main_event = await _one(Event, main_id, name=EVENT)
    await _add_main_event(project_id, main_id, "purchase:old", superseded_by_event_id=main_event.id)
    # The branch's own value naming the renamed variable.
    async with TestSessionLocal() as session:
        branch_event = await session.scalar(
            select(Event).where(Event.branch_id == branch_uuid, Event.name == "purchase:done")
        )
        assert branch_event is not None
        value = await session.scalar(
            select(EventFieldValue).where(EventFieldValue.event_id == branch_event.id)
        )
        assert value is not None
        value.value = "${currency}-${country}"
        await session.commit()

    merged = await _assert_parity(client, slug, branch_id)
    country = next(v for v in merged["variables"] if v["name"] == "country")
    assert country["event_value_overrides"] == [
        {
            "event_type_name": "track",
            "event_name": "purchase:done",
            "values": ["de", "fr"],
            "required": False,
        }
    ]
    by_name = {event["name"]: event for event in merged["events"]}
    assert by_name["purchase:old"]["superseded_by"] == "track.purchase:done"
    assert by_name["purchase:done"]["field_values"][0]["value"] == "${money}-${country}"


@pytest.mark.asyncio
async def test_parity_overlaps_keep_the_branch(client: AsyncClient) -> None:
    """Both sides changed one field; main deleted what the branch edited; the
    branch deleted what main edited; main retyped a variable (with its schema)."""
    slug = "twa-overlaps"
    branch_id = await _seed(client, slug)
    project_id, main_id = await _ids(slug)

    await _edit(Variable, main_id, {"name": "currency"}, allowed_values=["EUR"])
    await _edit(Variable, branch_id, {"name": "currency"}, allowed_values=["USD"])
    await _edit(
        Variable,
        main_id,
        {"name": "country"},
        variable_type="json",
        json_schema={"type": "object"},
    )
    await _add_main_event(project_id, main_id, "refund")
    # The branch edits a meta field main then deletes.
    await _edit(MetaFieldDefinition, branch_id, {"name": "team"}, display_name="Team (branch)")
    async with TestSessionLocal() as session:
        team = await session.scalar(
            select(MetaFieldDefinition).where(
                MetaFieldDefinition.branch_id == main_id, MetaFieldDefinition.name == "team"
            )
        )
        await session.delete(team)
        # The branch deletes the event main edits.
        doomed = await session.scalar(
            select(Event).where(Event.branch_id == uuid.UUID(branch_id), Event.name == EVENT)
        )
        await session.delete(doomed)
        await session.commit()
    await _edit(Event, main_id, {"name": EVENT}, description="main desc")
    # Main adds a field definition the branch does not have.
    async with TestSessionLocal() as session:
        track = await session.scalar(
            select(EventType).where(EventType.branch_id == main_id, EventType.name == "track")
        )
        assert track is not None
        session.add(
            FieldDefinition(
                id=uuid.uuid4(),
                event_type_id=track.id,
                name="screen",
                display_name="Screen",
                field_type="string",
                enum_options=["home", "cart"],
            )
        )
        await session.commit()

    merged = await _assert_parity(client, slug, branch_id)
    variables = {v["name"]: v for v in merged["variables"]}
    assert variables["currency"]["allowed_values"] == ["USD"]
    assert variables["country"]["variable_type"] == "json"
    assert variables["country"]["json_schema"] == {"type": "object"}
    assert [m["name"] for m in merged["meta_fields"]] == ["team"]
    assert {event["name"] for event in merged["events"]} == {"refund"}
    fields = {fd["name"] for fd in merged["event_types"][0]["field_definitions"]}
    assert fields == {"name", "screen"}


@pytest.mark.asyncio
async def test_a_merges_own_ops_predict_main(client: AsyncClient) -> None:
    """The branch renames an event and a variable its values name, and adds rows
    pointing at both; main renames the event the branch's new successor names."""
    slug = "twa-merge"

    async def second(session: AsyncSession, project_id: uuid.UUID, main_id: uuid.UUID) -> None:
        first = await session.scalar(select(Event).where(Event.branch_id == main_id))
        assert first is not None
        session.add(
            Event(
                project_id=project_id,
                branch_id=main_id,
                event_type_id=first.event_type_id,
                name="refund",
            )
        )

    branch_id = await _seed(client, slug, second)
    project_id, main_id = await _ids(slug)
    branch_uuid = uuid.UUID(branch_id)
    await _rename_variable(project_id, branch_uuid, "currency", "money")
    await _edit(Event, branch_id, {"name": EVENT}, name="purchase:done")
    refund = await _one(Event, branch_id, name="refund")
    await _add_main_event(project_id, branch_uuid, "refund:old", superseded_by_event_id=refund.id)
    for event in ("purchase:done", "refund:old"):
        await _add_override(project_id, branch_uuid, "country", event, ["de"])
    await _edit(Event, main_id, {"name": "refund"}, name="refund:main")

    async with TestSessionLocal() as session:
        branch = await session.get(PlanBranch, branch_uuid)
        assert branch is not None
        sides = await read_sides(session, project_id, branch, main_id)
    assert sides.base is not None
    landing = plan_merge(sides.base, sides.main, sides.branch, origins_complete=True)
    predicted = apply_ops(sides.main, sides.branch, landing.ops, placed=landing.placed)
    merged = await _approve_and_merge(client, slug, branch_id)
    assert merged.status_code == 200, merged.text
    async with TestSessionLocal() as session:
        actual = await build_plan_snapshot(session, project_id, branch_id=main_id)

    assert _strip(predicted) == _strip(actual)
    events = {event["name"]: event for event in predicted["events"]}
    assert events["refund:old"]["superseded_by"] == "track.refund:main"
    assert events["purchase:done"]["field_values"][0]["value"] == "${money}"
    assert not any("origin_id" in event for event in predicted["events"])


def test_a_merge_keeps_a_reference_to_namesakes_as_it_is_spelled() -> None:
    """No snapshot tells which namesake the row's id means, so nothing is dropped."""

    def event(event_id: str, name: str) -> dict[str, Any]:
        return {
            "id": event_id,
            "event_type_id": "t1",
            "event_type_name": "track",
            "name": name,
            "superseded_by": None,
        }

    main: dict[str, Any] = {
        "event_types": [{"id": "t1", "name": "track", "field_definitions": []}],
        "events": [event("m1", "twin"), event("m2", "twin"), event("m3", "old")],
        "variables": [{"id": "v1", "name": "kind", "event_value_overrides": []}],
    }
    override = {"event_type_name": "track", "event_name": "twin", "values": ["x"], "required": True}
    branch = {
        **main,
        "events": [
            event("b1", "twin"),
            event("b2", "twin"),
            {**event("b3", "old"), "superseded_by": "track.twin"},
        ],
        "variables": [{"id": "w1", "name": "kind", "event_value_overrides": [override]}],
    }
    ops = [
        Op(
            "write",
            "event",
            branch=main["events"][2],
            main=branch["events"][2],
            fields=("superseded_by",),
        ),
        Op(
            "write",
            "variable",
            branch=main["variables"][0],
            main=branch["variables"][0],
            fields=("event_value_overrides",),
        ),
    ]

    after = apply_ops(main, branch, ops, placed={"b1": "m1", "b2": "m2", "b3": "m3"})

    assert {row["id"]: row["superseded_by"] for row in after["events"]} == {
        "m1": None,
        "m2": None,
        "m3": "track.twin",
    }
    assert after["variables"][0]["event_value_overrides"] == [override]


def test_apply_ops_does_not_touch_its_inputs() -> None:
    branch = {
        "snapshot_version": 2,
        "event_types": [{"id": "t1", "name": "track", "field_definitions": []}],
        "events": [],
        "variables": [{"id": "v1", "name": "a", "event_value_overrides": []}],
        "meta_fields": [],
        "relations": [],
    }
    main = {
        "snapshot_version": 2,
        "event_types": [{"id": "t9", "name": "track", "field_definitions": []}],
        "events": [
            {
                "id": "e9",
                "event_type_id": "t9",
                "event_type_name": "track",
                "name": "open",
                "status": "live",
                "superseded_by": None,
                "field_values": [],
                "meta_values": [],
            }
        ],
        "variables": [{"id": "v9", "name": "b", "event_value_overrides": []}],
        "meta_fields": [],
        "relations": [],
    }
    import copy

    before = (copy.deepcopy(branch), copy.deepcopy(main))
    merged = apply_ops(
        branch,
        main,
        [
            Op("create", "event", main=main["events"][0]),
            Op(
                "write",
                "variable",
                branch=branch["variables"][0],
                main={**branch["variables"][0], "name": "b"},
                fields=("name",),
            ),
        ],
    )
    assert (branch, main) == before
    # A created event hangs off the branch's type of that name.
    assert merged["events"][0]["event_type_id"] == "t1"
    assert merged["events"][0]["origin_id"] == "e9"
    assert [v["name"] for v in merged["variables"]] == ["b"]


def _deletion_plan() -> dict[str, Any]:
    """One type with three fields and four events tied together by references."""

    def event(event_id: str, name: str, successor: str | None = None) -> dict[str, Any]:
        return {
            "id": event_id,
            "event_type_id": "t1",
            "event_type_name": "track",
            "name": name,
            "status": "live",
            "superseded_by": successor,
            "field_values": [
                {"field_name": field, "value": f"{name}-{field}"} for field in ("a", "b", "c")
            ],
            "meta_values": [],
        }

    def override(name: str) -> dict[str, Any]:
        return {"event_type_name": "track", "event_name": name, "values": ["x"], "required": False}

    return {
        "snapshot_version": 2,
        "event_types": [
            {
                "id": "t1",
                "name": "track",
                "field_definitions": [{"id": f"f{f}", "name": f} for f in ("a", "b", "c")],
            }
        ],
        "events": [
            event("e1", "one", successor="track.two"),
            event("e2", "two"),
            event("e3", "three", successor="track.four"),
            event("e4", "four"),
        ],
        "variables": [
            {
                "id": "v1",
                "name": "kind",
                "event_value_overrides": [override(n) for n in ("one", "two", "three", "four")],
            }
        ],
        "meta_fields": [],
        "relations": [
            {
                "id": "r1",
                "source_event_type_name": "track",
                "source_field_name": "a",
                "target_event_type_name": "track",
                "target_field_name": "c",
            },
            {
                "id": "r2",
                "source_event_type_name": "track",
                "source_field_name": "c",
                "target_event_type_name": "track",
                "target_field_name": "c",
            },
        ],
    }


def test_deletions_in_one_pass_match_one_at_a_time() -> None:
    """Main's event and field deletions are applied together, as each alone would."""
    branch = _deletion_plan()
    main = {**branch, "events": [], "variables": [], "relations": []}
    events = {item["id"]: item for item in branch["events"]}
    fields = {fd["id"]: fd for fd in branch["event_types"][0]["field_definitions"]}
    ops = [
        Op("delete", "event", branch=events["e2"]),
        Op("delete", "event", branch=events["e4"]),
        Op("delete", "field_definition", branch=fields["fa"]),
        Op("delete", "field_definition", branch=fields["fb"]),
    ]

    together = apply_ops(branch, main, ops)
    one_at_a_time: dict[str, Any] = branch
    for op in ops:
        one_at_a_time = apply_ops(one_at_a_time, main, [op])
    assert together == one_at_a_time

    assert [e["name"] for e in together["events"]] == ["one", "three"]
    # Successors into a deleted event clear; overrides on one go with it.
    assert [e["superseded_by"] for e in together["events"]] == [None, None]
    (variable,) = together["variables"]
    assert [o["event_name"] for o in variable["event_value_overrides"]] == ["one", "three"]
    # A deleted field takes its values and every relation it ends.
    (event_type,) = together["event_types"]
    assert [fd["name"] for fd in event_type["field_definitions"]] == ["c"]
    assert {v["field_name"] for e in together["events"] for v in e["field_values"]} == {"c"}
    assert [r["id"] for r in together["relations"]] == ["r2"]


def test_plan_three_way_default_choice_settles_every_row() -> None:
    base = {
        "snapshot_version": 2,
        "event_types": [],
        "events": [],
        "variables": [{"id": "v1", "name": "a", "source_name": None, "allowed_values": ["x"]}],
        "meta_fields": [],
        "relations": [],
    }
    main = {**base, "variables": [{**base["variables"][0], "allowed_values": ["y"]}]}
    branch = {
        **base,
        "variables": [{**base["variables"][0], "id": "v2", "allowed_values": ["z"]}],
    }
    open_rows = plan_three_way(base, main, branch, origins_complete=True)
    settled = plan_three_way(base, main, branch, origins_complete=True, default_choice="theirs")
    assert [r["field"] for r in open_rows.unresolved] == ["allowed_values"]
    assert settled.unresolved == []
    assert settled.rows == open_rows.rows
    # The branch's value stands: nothing is written over it.
    assert not [op for op in settled.ops if op.kind == "write"]


@pytest.mark.asyncio
async def test_parity_main_renames_creates_and_deletes(client: AsyncClient) -> None:
    """Main renames the event, deletes the field its values are for, adds a type
    with a field and an event, and a variable with an override on that event."""
    slug = "twa-main-moves"
    branch_id = await _seed(client, slug)
    project_id, main_id = await _ids(slug)

    await _edit(Event, main_id, {"name": EVENT}, name="purchase:completed")
    await _edit(Event, branch_id, {"name": EVENT}, title="branch title")
    async with TestSessionLocal() as session:
        name_field = await session.scalar(
            select(FieldDefinition)
            .join(EventType, EventType.id == FieldDefinition.event_type_id)
            .where(EventType.branch_id == main_id, FieldDefinition.name == "name")
        )
        await session.delete(name_field)
        screen = EventType(
            id=uuid.uuid4(),
            project_id=project_id,
            branch_id=main_id,
            name="screen",
            display_name="Screen",
        )
        session.add(screen)
        await session.flush()
        session.add(
            FieldDefinition(
                id=uuid.uuid4(),
                event_type_id=screen.id,
                name="title",
                display_name="Title",
                field_type="string",
            )
        )
        shown = Event(
            id=uuid.uuid4(),
            project_id=project_id,
            branch_id=main_id,
            event_type_id=screen.id,
            name="home:shown",
        )
        session.add(shown)
        variable = Variable(
            id=uuid.uuid4(),
            project_id=project_id,
            branch_id=main_id,
            name="tab",
            description="",
            allowed_values=["a", "b"],
        )
        session.add(variable)
        await session.flush()
        session.add(
            VariableEventValueOverride(
                id=uuid.uuid4(),
                project_id=project_id,
                branch_id=main_id,
                variable_id=variable.id,
                event_id=shown.id,
                values=["a"],
                required=True,
            )
        )
        await session.commit()

    merged = await _assert_parity(client, slug, branch_id)
    by_name = {event["name"]: event for event in merged["events"]}
    assert set(by_name) == {"purchase:completed", "home:shown"}
    assert by_name["purchase:completed"]["title"] == "branch title"
    assert by_name["purchase:completed"]["field_values"] == []
    tab = next(v for v in merged["variables"] if v["name"] == "tab")
    assert tab["event_value_overrides"] == [
        {"event_type_name": "screen", "event_name": "home:shown", "values": ["a"], "required": True}
    ]
