"""The merge gate follows a renamed row, and an old choice never covers a new value.

The gate reads the overlaps of the three-way plan "Update from main" applies.
The pure half runs both name-editable entities through every pairing of a
rename with an edit, a deletion or another rename; the endpoint half merges.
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
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.meta_field_definition import MetaFieldDefinition
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.tests._branch_conflicts import _event, _refused, _sides
from tripl.tests._branch_update import (
    EVENT,
    _approve_and_merge,
    _conflict_hashes,
    _edit,
    _ids,
    _one,
    _rename_variable,
    _seed,
    _url,
)
from tripl.tests.conftest import TestSessionLocal

RENAMEABLE = [("event", "events", "track.{}"), ("variable", "variables", "{}")]


def _blocking(base: dict, main: dict, branch: dict, **kwargs: Any) -> list[tuple[str, str]]:
    rows = _refused(base, main, branch, **kwargs)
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


def test_a_main_rename_beside_a_disjoint_branch_edit_does_not_block() -> None:
    """Both events and variables pair across a rename on main, so disjoint branch edits land."""
    base, main, branch = _sides()
    main["events"][0]["name"] = "moved"
    branch["events"][0]["description"] = "branch"
    assert _blocking(base, main, branch) == []

    main["variables"][0]["name"] = "moved"
    assert _blocking(base, main, branch) == []
    branch["variables"][0]["description"] = "branch"
    branch["variables"][0]["event_value_overrides"] = [
        {
            "event_type_name": "track",
            "event_name": "purchase",
            "values": ["EUR"],
            "required": True,
        }
    ]
    assert _blocking(base, main, branch) == []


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
    assert len(merged.json()["detail"]["unresolved_field_conflicts"]) == 1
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
async def test_a_main_variable_rename_merges_with_branch_field_and_override_edits(
    client: AsyncClient,
) -> None:
    """Renaming a variable on main while the branch edits other fields or overrides
    lands cleanly in merge preview, update from main, and merge alike."""
    slug = "gate-main-var-rename-merge"
    branch_id = await _seed(client, slug)
    project_id, main_id = await _ids(slug)
    before = await _one(Variable, main_id, name="currency")
    branch_var = await _one(Variable, branch_id, name="currency")
    branch_event = await _one(Event, branch_id, name=EVENT)

    await _edit(Variable, main_id, {"name": "currency"}, name="money")
    await _edit(
        Variable,
        branch_id,
        {"name": "currency"},
        description="branch description",
        allowed_values=["USD", "EUR"],
    )
    async with TestSessionLocal() as session:
        session.add(
            VariableEventValueOverride(
                project_id=project_id,
                branch_id=branch_var.branch_id,
                variable_id=branch_var.id,
                event_id=branch_event.id,
                values=["EUR"],
                required=True,
            )
        )
        await session.commit()

    # Merge preview shows the merged property under main's new name without blocking.
    preview = await client.get(
        _url(slug, branch_id, "merge-preview/event"),
        params={"event_type": "track", "event_name": EVENT},
    )
    assert preview.status_code == 200, preview.text
    preview_body = preview.json()
    assert preview_body["blocked"] is False
    assert preview_body["branch_merge_blocked"] is False
    [prop] = preview_body["properties"]
    assert prop["name"] == "money"
    assert prop["state"] == "added"
    assert prop["required"] is True
    assert [v["value"] for v in prop["values"]] == ["EUR"]

    # Update preview shows no conflicts and no blockers.
    update_preview = await client.get(_url(slug, branch_id))
    assert update_preview.status_code == 200, update_preview.text
    assert update_preview.json()["updatable"] is True
    assert update_preview.json()["conflicts"]["entities"] == []
    assert update_preview.json()["conflicts"]["merge_blocked"] is False

    # Direct merge lands both main's rename and the branch's field + override edits.
    merged = await _approve_and_merge(client, slug, branch_id)
    assert merged.status_code == 200, merged.text
    after = await _one(Variable, main_id, name="money")
    assert (after.id, after.description, after.allowed_values) == (
        before.id,
        "branch description",
        ["USD", "EUR"],
    )
    main_event = await _one(Event, main_id, name=EVENT)
    async with TestSessionLocal() as session:
        ov = await session.scalar(
            select(VariableEventValueOverride).where(
                VariableEventValueOverride.variable_id == after.id,
                VariableEventValueOverride.event_id == main_event.id,
            )
        )
    assert ov is not None
    assert ov.values == ["EUR"]
    assert ov.required is True


@pytest.mark.asyncio
@pytest.mark.parametrize("name_reused", [False, True])
async def test_a_branch_event_follows_the_variable_main_renamed(
    client: AsyncClient, name_reused: bool
) -> None:
    """The token must not land under the old name, which main may have given away since."""
    slug = f"gate-main-var-rename-token-{int(name_reused)}"
    branch_id = await _seed(client, slug)
    project_id, main_id = await _ids(slug)
    await _rename_variable(project_id, main_id, "currency", "money")
    await _edit(Variable, branch_id, {"name": "currency"}, description="mine")
    branch_type = await _one(EventType, branch_id, name="track")
    async with TestSessionLocal() as session:
        if name_reused:
            session.add(
                Variable(
                    project_id=project_id,
                    branch_id=main_id,
                    name="currency",
                    source_name="OTHER",
                    description="",
                )
            )
        field_id = await session.scalar(
            select(FieldDefinition.id).where(FieldDefinition.event_type_id == branch_type.id)
        )
        event = Event(
            project_id=project_id,
            branch_id=uuid.UUID(branch_id),
            event_type_id=branch_type.id,
            name="refund",
            description="",
        )
        session.add(event)
        await session.flush()
        session.add(
            EventFieldValue(
                event_id=event.id,
                field_definition_id=field_id,
                value="${currency}",
                is_authored=True,
            )
        )
        await session.commit()

    preview = await client.get(
        _url(slug, branch_id, "merge-preview/event"),
        params={"event_type": "track", "event_name": "refund"},
    )
    assert [v["value"] for v in preview.json()["field_values"]] == ["${money}"]

    merged = await _approve_and_merge(client, slug, branch_id)
    assert merged.status_code == 200, merged.text
    async with TestSessionLocal() as session:
        rows = await session.execute(
            select(Event.name, EventFieldValue.value)
            .join(EventFieldValue, EventFieldValue.event_id == Event.id)
            .where(Event.branch_id == main_id)
        )
        values = {name: value for name, value in rows.all()}
    assert values == {EVENT: "${money}", "refund": "${money}"}
    assert (await _one(Variable, main_id, name="money")).description == "mine"


@pytest.mark.asyncio
@pytest.mark.parametrize("name_reused", [False, True])
async def test_a_main_event_follows_the_variable_branch_renamed(
    client: AsyncClient, name_reused: bool
) -> None:
    """Events main adds or edits after a branch variable rename land with the new token."""
    slug = f"gate-branch-var-rename-token-{int(name_reused)}"

    async def extra(session: Any, project_id: uuid.UUID, main_id: uuid.UUID) -> None:
        track = await session.scalar(
            select(EventType).where(EventType.branch_id == main_id, EventType.name == "track")
        )
        assert track is not None
        first_field = await session.scalar(
            select(FieldDefinition).where(FieldDefinition.event_type_id == track.id)
        )
        assert first_field is not None
        checkout = Event(
            project_id=project_id,
            branch_id=main_id,
            event_type_id=track.id,
            name="checkout",
            description="",
        )
        session.add(checkout)
        await session.flush()
        session.add(
            EventFieldValue(
                event_id=checkout.id,
                field_definition_id=first_field.id,
                value="plain",
                is_authored=True,
            )
        )

    branch_id = await _seed(client, slug, extra)
    project_id, main_id = await _ids(slug)
    branch_uuid = uuid.UUID(branch_id)
    await _rename_variable(project_id, branch_uuid, "currency", "money")

    main_type = await _one(EventType, main_id, name="track")
    branch_type = await _one(EventType, branch_id, name="track")
    async with TestSessionLocal() as session:
        main_field_id = await session.scalar(
            select(FieldDefinition.id).where(
                FieldDefinition.event_type_id == main_type.id,
                FieldDefinition.name == "name",
            )
        )
        assert main_field_id is not None
        main_meta = await session.scalar(
            select(MetaFieldDefinition.id).where(
                MetaFieldDefinition.branch_id == main_id, MetaFieldDefinition.name == "team"
            )
        )
        assert main_meta is not None
        # Main adds a new event referencing ${currency} in both field and meta values.
        refund = Event(
            project_id=project_id,
            branch_id=main_id,
            event_type_id=main_type.id,
            name="refund",
            description="",
        )
        session.add(refund)
        await session.flush()
        session.add(
            EventFieldValue(
                event_id=refund.id,
                field_definition_id=main_field_id,
                value="${currency}",
                is_authored=True,
            )
        )
        session.add(
            EventMetaValue(
                event_id=refund.id,
                meta_field_definition_id=main_meta,
                value="${currency}",
            )
        )
        # Main edits an untouched existing event to reference ${currency}.
        checkout_ev = await session.scalar(
            select(Event).where(Event.branch_id == main_id, Event.name == "checkout")
        )
        assert checkout_ev is not None
        checkout_fv = await session.scalar(
            select(EventFieldValue).where(EventFieldValue.event_id == checkout_ev.id)
        )
        assert checkout_fv is not None
        checkout_fv.value = "${currency}"
        # Main edits meta_values on the base event whose field_values already used ${currency}.
        purchase_ev = await session.scalar(
            select(Event).where(Event.branch_id == main_id, Event.name == EVENT)
        )
        assert purchase_ev is not None
        session.add(
            EventMetaValue(
                event_id=purchase_ev.id,
                meta_field_definition_id=main_meta,
                value="meta-${currency}",
            )
        )

        if name_reused:
            # Branch creates a new variable under the old name and uses it on a new event.
            session.add(
                Variable(
                    project_id=project_id,
                    branch_id=branch_uuid,
                    name="currency",
                    source_name="OTHER",
                    description="",
                )
            )
            branch_field_id = await session.scalar(
                select(FieldDefinition.id).where(
                    FieldDefinition.event_type_id == branch_type.id,
                    FieldDefinition.name == "name",
                )
            )
            assert branch_field_id is not None
            branch_ev = Event(
                project_id=project_id,
                branch_id=branch_uuid,
                event_type_id=branch_type.id,
                name="rebate",
                description="",
            )
            session.add(branch_ev)
            await session.flush()
            session.add(
                EventFieldValue(
                    event_id=branch_ev.id,
                    field_definition_id=branch_field_id,
                    value="${currency}",
                    is_authored=True,
                )
            )
        await session.commit()

    for event_name, expected_fields, expected_meta in (
        ("refund", {"name": "${money}"}, {"team": "${money}"}),
        ("checkout", {"name": "${money}"}, {}),
        (EVENT, {"name": "${money}"}, {"team": "meta-${money}"}),
    ):
        preview = await client.get(
            _url(slug, branch_id, "merge-preview/event"),
            params={"event_type": "track", "event_name": event_name},
        )
        assert preview.status_code == 200, preview.text
        body = preview.json()
        assert body["blocked"] is False
        assert {v["key"]: v["value"] for v in body["field_values"]} == expected_fields
        assert {v["key"]: v["value"] for v in body["meta_values"]} == expected_meta

    merged = await _approve_and_merge(client, slug, branch_id)
    assert merged.status_code == 200, merged.text
    async with TestSessionLocal() as session:
        fv_rows = await session.execute(
            select(Event.name, FieldDefinition.name, EventFieldValue.value)
            .join(EventFieldValue, EventFieldValue.event_id == Event.id)
            .join(FieldDefinition, FieldDefinition.id == EventFieldValue.field_definition_id)
            .where(Event.branch_id == main_id)
        )
        by_event: dict[str, dict[str, str]] = {}
        for ev_name, f_name, val in fv_rows.all():
            by_event.setdefault(ev_name, {})[f_name] = val
        mv_rows = await session.execute(
            select(Event.name, EventMetaValue.value)
            .join(EventMetaValue, EventMetaValue.event_id == Event.id)
            .where(Event.branch_id == main_id)
        )
        meta_by_event = {ev_name: val for ev_name, val in mv_rows.all()}

    expected_all = {
        EVENT: {"name": "${money}"},
        "checkout": {"name": "${money}"},
        "refund": {"name": "${money}"},
    }
    if name_reused:
        expected_all["rebate"] = {"name": "${currency}"}
    assert by_event == expected_all
    assert meta_by_event == {"refund": "${money}", EVENT: "meta-${money}"}


@pytest.mark.asyncio
async def test_a_main_variable_rename_updates_onto_branch_with_branch_edits(
    client: AsyncClient,
) -> None:
    slug = "gate-main-var-rename-update"
    branch_id = await _seed(client, slug)
    project_id, main_id = await _ids(slug)
    branch_var = await _one(Variable, branch_id, name="currency")
    branch_event = await _one(Event, branch_id, name=EVENT)

    await _edit(Variable, main_id, {"name": "currency"}, name="money")
    await _edit(Variable, branch_id, {"name": "currency"}, description="branch description")
    async with TestSessionLocal() as session:
        session.add(
            VariableEventValueOverride(
                project_id=project_id,
                branch_id=branch_var.branch_id,
                variable_id=branch_var.id,
                event_id=branch_event.id,
                values=["GBP"],
                required=False,
            )
        )
        await session.commit()

    updated = await client.post(_url(slug, branch_id), json={})
    assert updated.status_code == 200, updated.text
    renamed = await _one(Variable, branch_id, name="money")
    assert renamed.description == "branch description"
    async with TestSessionLocal() as session:
        ov = await session.scalar(
            select(VariableEventValueOverride).where(
                VariableEventValueOverride.variable_id == renamed.id,
                VariableEventValueOverride.event_id == branch_event.id,
            )
        )
    assert ov is not None
    assert ov.values == ["GBP"]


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
        hashes = await _conflict_hashes(client, slug, branch_id)
        pick = {
            "entity_type": "event_type",
            "entity_name": "track",
            "field_name": field,
            "choice": choice,
            "main_value_hash": hashes[("event_type", "track", field)],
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
