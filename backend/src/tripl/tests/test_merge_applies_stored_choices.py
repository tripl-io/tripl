"""The merge lands the stored choice for every entity type both sides changed.

The matrix runs each entity type through each kind of overlap: refused without
a choice and with one main has moved away from, then merged with each side.
Main afterwards is compared with what ``merged_plan`` promised.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from tripl.models.event import Event
from tripl.models.event_photo import EventPhoto
from tripl.models.event_photo_comment import EventPhotoComment
from tripl.models.event_type import EventType
from tripl.models.event_type_relation import EventTypeRelation
from tripl.models.field_definition import FieldDefinition
from tripl.models.meta_field_definition import MetaFieldDefinition
from tripl.models.plan_branch import PlanBranch
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.services.plan.plan_branch_conflicts import merge_refusals
from tripl.services.plan.plan_branch_merged_plan_service import merged_plan
from tripl.services.plan.plan_branch_three_way import plan_three_way
from tripl.services.plan.plan_branch_three_way_model import PRESENCE_FIELD
from tripl.services.plan.plan_revision_service import build_plan_snapshot
from tripl.tests._branch_conflicts import _sides
from tripl.tests._branch_update import (
    EVENT,
    _conflict_hashes,
    _edit,
    _ids,
    _one,
    _rename_variable,
    _seed,
    _url,
)
from tripl.tests.conftest import TestSessionLocal

ENTITY_TYPES = ["event_type", "field_definition", "event", "variable", "meta_field", "relation"]
KINDS = ["edited_on_both", "deleted_on_main", "deleted_on_branch", "added_on_both"]
Snapshot = dict[str, Any]

_ROW_KEYS = frozenset(
    {
        "id",
        "origin_id",
        "event_type_id",
        "source_event_type_id",
        "target_event_type_id",
        "source_field_id",
        "target_field_id",
        "photos",
    }
)
_PATHS = {"event": "events", "variable": "properties", "meta_field": "meta-fields"}
_KEYS = {"event": "events", "variable": "variables", "meta_field": "meta_fields"}
_MODELS = {"event": Event, "variable": Variable, "meta_field": MetaFieldDefinition}
_SEEDED = {"event": EVENT, "variable": "currency", "meta_field": "team"}


def _content(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _content(v) for k, v in value.items() if k not in _ROW_KEYS}
    if isinstance(value, list):
        return [_content(v) for v in value]
    return value


async def _snapshot(slug: str, branch_id: uuid.UUID | str) -> Snapshot:
    project_id, _main_id = await _ids(slug)
    async with TestSessionLocal() as session:
        return await build_plan_snapshot(session, project_id, branch_id=uuid.UUID(str(branch_id)))


async def _promised(slug: str, branch_id: str) -> Snapshot:
    project_id, _main_id = await _ids(slug)
    async with TestSessionLocal() as session:
        plan = await merged_plan(session, project_id, uuid.UUID(branch_id))
    assert plan.payload is not None, plan.message
    return plan.payload


async def _call(client: AsyncClient, method: str, url: str, branch_id: Any, **kwargs: Any) -> Any:
    resp = await client.request(method, url, params={"branch": str(branch_id)}, **kwargs)
    assert resp.status_code in (200, 201, 204), resp.text
    return resp.json() if resp.content else None


class _Entity:
    """One entity of ``entity_type``, seeded or fresh, edited through the API."""

    def __init__(self, client: AsyncClient, slug: str, entity_type: str, *, fresh: bool) -> None:
        self.client, self.slug, self.entity_type, self.fresh = client, slug, entity_type, fresh
        self.field = "display_name" if entity_type == "meta_field" else "description"

    def find(self, plan: Snapshot) -> Snapshot | None:
        types = {et["name"]: et for et in plan["event_types"]}
        if self.entity_type == "event_type":
            return types.get("fresh" if self.fresh else "track")
        if self.entity_type == "field_definition":
            name = "fresh" if self.fresh else "name"
            fields = types.get("track", {}).get("field_definitions", [])
            return next((fd for fd in fields if fd["name"] == name), None)
        if self.entity_type == "relation":
            source = "screen" if self.fresh else "track"
            return next(
                (r for r in plan["relations"] if r["source_event_type_name"] == source), None
            )
        name = "fresh" if self.fresh else _SEEDED[self.entity_type]
        items = plan[_KEYS[self.entity_type]]
        return next((item for item in items if item["name"] == name), None)

    @property
    def choice_name(self) -> str:
        if self.entity_type == "event_type":
            return "fresh" if self.fresh else "track"
        if self.entity_type == "relation":
            return "screen.id->track.name" if self.fresh else "track.name->screen.id"
        if self.entity_type == "field_definition":
            return "track.fresh" if self.fresh else "track.name"
        name = "fresh" if self.fresh else _SEEDED[self.entity_type]
        return f"track.{name}" if self.entity_type == "event" else name

    async def _url(self, branch_id: Any, *, new: bool = False) -> str:
        plan = await _snapshot(self.slug, branch_id)
        root = f"/api/v1/projects/{self.slug}"
        track = next(et["id"] for et in plan["event_types"] if et["name"] == "track")
        path = {
            "event_type": "event-types",
            "field_definition": f"event-types/{track}/fields",
            "relation": "relations",
            **_PATHS,
        }[self.entity_type]
        if new:
            return f"{root}/{path}"
        found = self.find(plan)
        assert found is not None
        return f"{root}/{path}/{found['id']}"

    async def edit(self, branch_id: Any, value: str) -> None:
        url = await self._url(branch_id)
        await _call(self.client, "PATCH", url, branch_id, json={self.field: value})

    async def delete(self, branch_id: Any) -> None:
        await _call(self.client, "DELETE", await self._url(branch_id), branch_id)

    async def add(self, branch_id: Any, value: str) -> None:
        plan = await _snapshot(self.slug, branch_id)
        types = {et["name"]: et for et in plan["event_types"]}
        body: dict[str, Any] = {"name": "fresh", "display_name": "Fresh", "field_type": "string"}
        if self.entity_type == "event_type":
            body.pop("field_type")
        elif self.entity_type == "event":
            body = {"name": "fresh", "event_type_id": types["track"]["id"]}
        elif self.entity_type == "variable":
            body = {"name": "fresh"}
        elif self.entity_type == "relation":
            body = {
                "source_event_type_id": types["screen"]["id"],
                "source_field_id": types["screen"]["field_definitions"][0]["id"],
                "target_event_type_id": types["track"]["id"],
                "target_field_id": types["track"]["field_definitions"][0]["id"],
            }
        url = await self._url(branch_id, new=True)
        await _call(self.client, "POST", url, branch_id, json={**body, self.field: value})


async def _overlap(
    client: AsyncClient, slug: str, entity_type: str, kind: str
) -> tuple[_Entity, str, uuid.UUID, str]:
    """A branch and main at odds over one entity, each with work of its own besides."""
    fresh = kind == "added_on_both"
    entity = _Entity(client, slug, entity_type, fresh=fresh)

    async def second_type(session: Any, project_id: uuid.UUID, main_id: uuid.UUID) -> None:
        track_id = await session.scalar(
            select(EventType.id).where(EventType.branch_id == main_id, EventType.name == "track")
        )
        name_id = await session.scalar(
            select(FieldDefinition.id).where(FieldDefinition.event_type_id == track_id)
        )
        screen, screen_id = uuid.uuid4(), uuid.uuid4()
        session.add(
            EventType(
                id=screen,
                project_id=project_id,
                branch_id=main_id,
                name="screen",
                display_name="Screen",
            )
        )
        await session.flush()
        session.add(
            FieldDefinition(
                id=screen_id,
                event_type_id=screen,
                name="id",
                display_name="Id",
                field_type="string",
            )
        )
        await session.flush()
        if not (fresh and entity_type == "relation"):
            session.add(
                EventTypeRelation(
                    project_id=project_id,
                    branch_id=main_id,
                    source_event_type_id=track_id,
                    source_field_id=name_id,
                    target_event_type_id=screen,
                    target_field_id=screen_id,
                    relation_type="belongs_to",
                )
            )

    branch_id = await _seed(client, slug, second_type)
    _project_id, main_id = await _ids(slug)
    await _edit(EventType, main_id, {"name": "screen"}, color="#abcdef")
    await _edit(Variable, branch_id, {"name": "country"}, description="branch only")
    if fresh:
        await entity.add(main_id, "main")
        await entity.add(branch_id, "branch")
    elif kind == "deleted_on_main":
        await entity.delete(main_id)
        await entity.edit(branch_id, "branch")
    elif kind == "deleted_on_branch":
        await entity.edit(main_id, "main")
        await entity.delete(branch_id)
    else:
        await entity.edit(main_id, "main")
        await entity.edit(branch_id, "branch")
    await _approve(client, slug, branch_id)
    return entity, branch_id, main_id, entity.field if "both" in kind else PRESENCE_FIELD


async def _approve(client: AsyncClient, slug: str, branch_id: str) -> None:
    """Approve before choosing: a new review round drops the stored choices."""
    for action in ("submit", "approve"):
        resp = await client.post(_url(slug, branch_id, "transition"), json={"action": action})
        assert resp.status_code == 200, resp.text


async def _merge(client: AsyncClient, slug: str, branch_id: str) -> Any:
    return await client.post(_url(slug, branch_id, "merge"))


async def _choose(
    client: AsyncClient, slug: str, branch_id: str, entity_type: str, name: str, **pick: str
) -> None:
    hashes = await _conflict_hashes(client, slug, branch_id)
    key = (entity_type, name, pick["field_name"])
    saved = await client.post(
        _url(slug, branch_id, "resolutions"),
        json={
            "entity_type": entity_type,
            "entity_name": name,
            "main_value_hash": hashes[key],
            **pick,
        },
    )
    assert saved.status_code == 201, saved.text


@pytest.mark.parametrize("choice", ["ours", "theirs"])
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("entity_type", ENTITY_TYPES)
async def test_only_a_current_choice_lands_its_side(
    client: AsyncClient, entity_type: str, kind: str, choice: str
) -> None:
    slug = f"choice-{entity_type}-{kind}-{choice}".replace("_", "-")
    entity, branch_id, main_id, field = await _overlap(client, slug, entity_type, kind)
    name = entity.choice_name

    async def choose() -> None:
        await _choose(client, slug, branch_id, entity_type, name, field_name=field, choice=choice)

    async def assert_refused(resp: Any) -> None:
        assert resp.status_code == 409, resp.text
        assert resp.json()["detail"] == {
            "unresolved_field_conflicts": [
                {"entity_type": entity_type, "name": name, "field": field}
            ]
        }
        assert await _snapshot(slug, main_id) == main_before

    main_before = await _snapshot(slug, main_id)
    await assert_refused(await _merge(client, slug, branch_id))
    await choose()
    if kind != "deleted_on_main":
        await entity.edit(main_id, "main again")
        main_before = await _snapshot(slug, main_id)
        await assert_refused(await _merge(client, slug, branch_id))
        await choose()
    branch_before = await _snapshot(slug, branch_id)
    promised = await _promised(slug, branch_id)

    merged = await _merge(client, slug, branch_id)

    assert merged.status_code == 200, merged.text
    landed = await _snapshot(slug, main_id)
    assert _content(landed) == _content(promised)
    chosen = main_before if choice == "ours" else branch_before
    assert _content(entity.find(landed)) == _content(entity.find(chosen))
    # Each side's own work lands whatever was chosen.
    assert (await _one(EventType, main_id, name="screen")).color == "#abcdef"
    assert (await _one(Variable, main_id, name="country")).description == "branch only"
    # The approval that let the merge through still reads as covering it.
    assert [approval["stale"] for approval in merged.json()["approvals"]] == [False]


@pytest.mark.parametrize("choice", ["ours", "theirs"])
@pytest.mark.parametrize("entity_type", list(_MODELS))
async def test_a_choice_on_a_deletion_blocks_once_main_holds_the_row_again(
    client: AsyncClient, entity_type: str, choice: str
) -> None:
    slug = f"choice-back-{entity_type}-{choice}".replace("_", "-")
    entity, branch_id, main_id, field = await _overlap(client, slug, entity_type, "deleted_on_main")
    await _choose(
        client, slug, branch_id, entity_type, entity.choice_name, field_name=field, choice=choice
    )
    await _Entity(client, slug, entity_type, fresh=True).add(main_id, "main again")
    await _edit(_MODELS[entity_type], main_id, {"name": "fresh"}, name=_SEEDED[entity_type])
    before = await _snapshot(slug, main_id)

    refused = await _merge(client, slug, branch_id)

    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["unresolved_field_conflicts"]
    assert await _snapshot(slug, main_id) == before


async def test_one_open_conflict_holds_back_the_settled_ones(client: AsyncClient) -> None:
    slug = "choice-partial"
    entity, branch_id, main_id, field = await _overlap(client, slug, "event", "edited_on_both")
    await _edit(Variable, main_id, {"name": "currency"}, description="main")
    await _edit(Variable, branch_id, {"name": "currency"}, description="branch")
    await _choose(
        client, slug, branch_id, "event", entity.choice_name, field_name=field, choice="theirs"
    )
    before = await _snapshot(slug, main_id)

    refused = await _merge(client, slug, branch_id)

    assert refused.json()["detail"] == {
        "unresolved_field_conflicts": [
            {"entity_type": "variable", "name": "currency", "field": "description"}
        ]
    }
    assert await _snapshot(slug, main_id) == before


@pytest.mark.parametrize("choice", ["ours", "theirs"])
@pytest.mark.parametrize(
    ("model", "entity_type", "old", "named"),
    [(Event, "event", EVENT, "track.{}"), (Variable, "variable", "currency", "{}")],
)
async def test_a_name_both_sides_changed_lands_with_its_references(
    client: AsyncClient, model: Any, entity_type: str, old: str, named: str, choice: str
) -> None:
    slug = f"choice-name-{entity_type}-{choice}"

    async def references(session: Any, project_id: uuid.UUID, main_id: uuid.UUID) -> None:
        event = await session.scalar(
            select(Event).where(Event.branch_id == main_id, Event.name == EVENT)
        )
        country = await session.scalar(
            select(Variable.id).where(Variable.branch_id == main_id, Variable.name == "country")
        )
        session.add(
            Event(
                project_id=project_id,
                branch_id=main_id,
                event_type_id=event.event_type_id,
                name="refund",
                superseded_by_event_id=event.id,
            )
        )
        session.add(
            VariableEventValueOverride(
                project_id=project_id,
                branch_id=main_id,
                variable_id=country,
                event_id=event.id,
                values=["de"],
            )
        )

    branch_id = await _seed(client, slug, references)
    project_id, main_id = await _ids(slug)
    row = await _one(model, main_id, name=old)
    for side, new in ((main_id, "on_main"), (branch_id, "on_branch")):
        if model is Variable:
            await _rename_variable(project_id, side, old, new)
        else:
            await _edit(model, side, {"name": old}, name=new)
    await _approve(client, slug, branch_id)
    await _choose(
        client,
        slug,
        branch_id,
        entity_type,
        named.format("on_branch"),
        field_name="name",
        choice=choice,
    )
    promised = await _promised(slug, branch_id)
    previews = []
    for event in (await _snapshot(slug, branch_id))["events"]:
        shown = await client.get(
            _url(slug, branch_id, "merge-preview/event"), params={"event_id": event["id"]}
        )
        assert shown.status_code == 200, shown.text
        previews.append(shown.json())

    merged = await _merge(client, slug, branch_id)

    assert merged.status_code == 200, merged.text
    landed = await _snapshot(slug, main_id)
    assert _content(landed) == _content(promised)
    on_main = {event["id"]: event for event in landed["events"]}
    assert len(previews) == len(on_main) == 2
    for preview in previews:
        event = on_main[preview["main_event_id"]]
        assert (preview["blocked"], preview["name"]) == (False, event["name"])
        assert [v["value"] for v in preview["field_values"]] == [
            v["value"] for v in event["field_values"]
        ]
        shown_attributes = {row["key"]: row["value"] for row in preview["attributes"]}
        assert shown_attributes["superseded_by"] == event["superseded_by"]
    kept = await _one(model, main_id, name="on_main" if choice == "ours" else "on_branch")
    assert kept is not None and kept.id == row.id
    values = [v["value"] for event in landed["events"] for v in event["field_values"]]
    [override] = [o for v in landed["variables"] for o in v["event_value_overrides"]]
    [successor] = [e["superseded_by"] for e in landed["events"] if e["superseded_by"]]
    event_name = kept.name if model is Event else EVENT
    assert values == ["${" + (kept.name if model is Variable else "currency") + "}"]
    assert (override["event_name"], successor) == (event_name, f"track.{event_name}")


@pytest.mark.parametrize(
    ("main_status", "branch_status", "landed"),
    [("live", "archived", "live"), ("live", "in_review", "live")],
)
async def test_a_chosen_status_still_never_moves_main_backwards(
    client: AsyncClient, main_status: str, branch_status: str, landed: str
) -> None:
    slug = f"choice-status-{branch_status}".replace("_", "-")
    branch_id = await _seed(client, slug)
    _project_id, main_id = await _ids(slug)
    await _edit(Event, main_id, {"name": EVENT}, status=main_status)
    await _edit(Event, branch_id, {"name": EVENT}, status=branch_status)
    await _approve(client, slug, branch_id)
    await _choose(
        client,
        slug,
        branch_id,
        "event",
        f"track.{EVENT}",
        field_name="status",
        choice="theirs",
    )
    promised = await _promised(slug, branch_id)

    merged = await _merge(client, slug, branch_id)

    assert merged.status_code == 200, merged.text
    assert (await _one(Event, main_id, name=EVENT)).status == landed
    assert _content(await _snapshot(slug, main_id)) == _content(promised)


@pytest.mark.parametrize("choice", ["ours", "theirs"])
async def test_a_photo_choice_lands_one_sides_canvas(client: AsyncClient, choice: str) -> None:
    slug = f"choice-photos-{choice}"
    branch_id = await _seed(client, slug)
    project_id, main_id = await _ids(slug)
    for side, url in ((main_id, "https://figma.example/main"), (branch_id, "https://f.example/b")):
        event = await _one(Event, side, name=EVENT)
        async with TestSessionLocal() as session:
            session.add(
                EventPhoto(project_id=project_id, event_id=event.id, kind="figma", external_url=url)
            )
            await session.commit()
    await _approve(client, slug, branch_id)
    await _choose(
        client, slug, branch_id, "event", f"track.{EVENT}", field_name="photos", choice=choice
    )

    merged = await _merge(client, slug, branch_id)

    assert merged.status_code == 200, merged.text
    [event] = (await _snapshot(slug, main_id))["events"]
    assert [photo["external_url"] for photo in event["photos"]] == [
        "https://figma.example/main" if choice == "ours" else "https://f.example/b"
    ]


@pytest.mark.parametrize("choice", ["ours", "theirs"])
@pytest.mark.parametrize("kind", ["edited_on_both", "deleted_on_main", "deleted_on_branch"])
@pytest.mark.parametrize("entity_type", ["event", "relation"])
async def test_a_branch_opened_before_origin_ids_lands_its_choices_too(
    client: AsyncClient, entity_type: str, kind: str, choice: str
) -> None:
    slug = f"choice-no-origin-{entity_type}-{kind}-{choice}".replace("_", "-")
    entity, branch_id, main_id, field = await _overlap(client, slug, entity_type, kind)
    async with TestSessionLocal() as session:
        for model in (Event, EventTypeRelation):
            await session.execute(
                update(model).where(model.branch_id == uuid.UUID(branch_id)).values(origin_id=None)
            )
        await session.execute(
            update(PlanBranch)
            .where(PlanBranch.id == uuid.UUID(branch_id))
            .values(origin_ids_complete=False)
        )
        await session.commit()
    await _choose(
        client, slug, branch_id, entity_type, entity.choice_name, field_name=field, choice=choice
    )
    sides = {
        "ours": await _snapshot(slug, main_id),
        "theirs": await _snapshot(slug, branch_id),
    }
    promised = await _promised(slug, branch_id)

    merged = await _merge(client, slug, branch_id)

    assert merged.status_code == 200, merged.text
    landed = await _snapshot(slug, main_id)
    assert _content(landed) == _content(promised)
    assert _content(entity.find(landed)) == _content(entity.find(sides[choice]))


@pytest.mark.parametrize("by_update", [False, True])
async def test_a_comment_written_on_main_since_the_cut_survives(
    client: AsyncClient, by_update: bool
) -> None:
    slug = f"choice-comment-{int(by_update)}"
    photo_id = uuid.uuid4()

    async def with_photo(session: Any, project_id: uuid.UUID, main_id: uuid.UUID) -> None:
        event = await session.scalar(
            select(Event).where(Event.branch_id == main_id, Event.name == EVENT)
        )
        session.add(
            EventPhoto(
                id=photo_id,
                project_id=project_id,
                event_id=event.id,
                kind="figma",
                external_url="https://figma.example/one",
            )
        )
        await session.flush()
        session.add(EventPhotoComment(photo_id=photo_id, body="before the cut"))

    branch_id = await _seed(client, slug, with_photo)
    _project_id, main_id = await _ids(slug)
    async with TestSessionLocal() as session:
        session.add(EventPhotoComment(photo_id=photo_id, body="since the cut"))
        await session.commit()
    await _edit(Event, main_id, {"name": EVENT}, description="main")
    await _edit(Event, branch_id, {"name": EVENT}, description="branch")
    pick = {"field_name": "description", "choice": "theirs"}
    if by_update:
        hashes = await _conflict_hashes(client, slug, branch_id)
        updated = await client.post(
            _url(slug, branch_id),
            json={
                "resolutions": [
                    {
                        "entity_type": "event",
                        "entity_name": f"track.{EVENT}",
                        "main_value_hash": hashes[("event", f"track.{EVENT}", "description")],
                        **pick,
                    }
                ]
            },
        )
        assert updated.status_code == 200, updated.text
    await _approve(client, slug, branch_id)
    if not by_update:
        await _choose(client, slug, branch_id, "event", f"track.{EVENT}", **pick)

    merged = await _merge(client, slug, branch_id)

    assert merged.status_code == 200, merged.text
    async with TestSessionLocal() as session:
        bodies = await session.scalars(
            select(EventPhotoComment.body).where(EventPhotoComment.photo_id == photo_id)
        )
        assert sorted(bodies) == ["before the cut", "since the cut"]


@pytest.mark.parametrize("choice", ["ours", "theirs"])
@pytest.mark.parametrize("kind", KINDS)
async def test_the_event_preview_shows_the_chosen_side(
    client: AsyncClient, kind: str, choice: str
) -> None:
    slug = f"choice-preview-{kind}-{choice}".replace("_", "-")
    entity, branch_id, main_id, field = await _overlap(client, slug, "event", kind)
    target = {"event_type": "track", "event_name": "fresh" if entity.fresh else EVENT}

    async def preview() -> dict[str, Any]:
        resp = await client.get(_url(slug, branch_id, "merge-preview/event"), params=target)
        assert resp.status_code == 200, resp.text
        return resp.json()

    before = await preview()
    assert (before["blocked"], before["branch_merge_blocked"]) == (True, True)
    await _choose(
        client, slug, branch_id, "event", entity.choice_name, field_name=field, choice=choice
    )
    shown = await preview()
    assert (shown["blocked"], shown["branch_merge_blocked"]) == (False, False)

    merged = await _merge(client, slug, branch_id)
    assert merged.status_code == 200, merged.text
    landed = entity.find(await _snapshot(slug, main_id))
    if landed is None:
        assert shown["outcome"] == "removed"
    else:
        for row in shown["attributes"]:
            assert row["value"] == landed[row["key"]], row


def test_what_no_choice_settles_stays_refused_beside_settled_rows() -> None:
    """An identity clash the merge cannot settle blocks, whatever else was chosen."""
    base, main, branch = _sides()
    main["variables"][0]["name"] = "moved"
    branch["variables"].append(
        {**base["variables"][0], "id": "b-var-9", "name": "moved", "source_name": "S9"}
    )
    main["events"][0]["description"] = "main"
    branch["events"][0]["description"] = "branch"

    for choice in ("ours", "theirs"):
        plan = plan_three_way(
            base,
            main,
            branch,
            origins_complete=True,
            resolutions={("event", "track.purchase", "description"): choice},
        )
        assert plan.unresolved == []
        assert merge_refusals(plan) == [{"entity_type": "variable", "name": "moved"}]
