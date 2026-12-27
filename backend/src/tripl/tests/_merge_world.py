"""One small plan, edited on main and on a branch by one-line steps, then merged.

Main at the cut, before a test's ``seed`` steps:

* type ``track`` with the fields ``track.name`` and ``track.url``, type ``misc``
  with ``misc.x``, and the relation ``track.name->misc.x``;
* events ``buy`` (value, tag, team, two photos, the first discussed), ``refund``
  (replaced by ``buy``) and ``login`` under ``track``, ``ping`` under ``misc``;
* variables ``$currency`` (scan identity ``S``, an override on ``buy``) and
  ``$country``; the meta field ``#team``.

``view`` reads main back with each row under the name it had before the merge,
so a renamed row keeps its label and a row the merge made reads ``+name``.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from httpx import AsyncClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_meta_value import EventMetaValue
from tripl.models.event_photo import EventPhoto
from tripl.models.event_photo_comment import EventPhotoComment
from tripl.models.event_tag import EventTag
from tripl.models.event_type import EventType
from tripl.models.event_type_relation import EventTypeRelation
from tripl.models.field_definition import FieldDefinition
from tripl.models.meta_field_definition import MetaFieldDefinition
from tripl.models.plan_branch import PlanBranch
from tripl.models.plan_revision import PlanRevision
from tripl.models.subscription import Subscription
from tripl.models.user import User
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.services.events.variable_service import rewrite_variable_token_references
from tripl.services.plan.plan_entity_columns import COLUMNS, serialize
from tripl.tests._branch_update import _ids, _url
from tripl.tests.conftest import TestSessionLocal

View = dict[str, dict[str, Any] | None]

_MODELS: dict[str, Any] = {
    "event_type": EventType,
    "field_definition": FieldDefinition,
    "meta_field": MetaFieldDefinition,
    "variable": Variable,
    "event": Event,
    "relation": EventTypeRelation,
}


class Side:
    """One branch of the project, main included, within one session."""

    def __init__(self, session: AsyncSession, project_id: uuid.UUID, branch_id: uuid.UUID) -> None:
        self.session, self.project_id, self.branch_id = session, project_id, branch_id
        self.scope = {"project_id": project_id, "branch_id": branch_id}

    async def rows(self, entity_type: str) -> list[Any]:
        model = _MODELS[entity_type]
        stmt = select(model).execution_options(populate_existing=True)
        if entity_type == "field_definition":
            stmt = stmt.join(EventType, EventType.id == model.event_type_id)
            return list(
                await self.session.scalars(stmt.where(EventType.branch_id == self.branch_id))
            )
        return list(await self.session.scalars(stmt.where(model.branch_id == self.branch_id)))

    async def named(self) -> dict[str, tuple[str, Any]]:
        """Every plan row of this side as its key, its entity type and the row."""
        types = {row.id: row.name for row in await self.rows("event_type")}
        fields = {row.id: row for row in await self.rows("field_definition")}

        def field(field_id: uuid.UUID) -> str:
            return f"{types[fields[field_id].event_type_id]}.{fields[field_id].name}"

        found: dict[str, tuple[str, Any]] = {
            f"@{row.name}": ("event_type", row) for row in await self.rows("event_type")
        }
        found |= {field(row.id): ("field_definition", row) for row in fields.values()}
        found |= {f"#{row.name}": ("meta_field", row) for row in await self.rows("meta_field")}
        found |= {f"${row.name}": ("variable", row) for row in await self.rows("variable")}
        found |= {row.name: ("event", row) for row in await self.rows("event")}
        for row in await self.rows("relation"):
            key = f"{field(row.source_field_id)}->{field(row.target_field_id)}"
            found[key] = ("relation", row)
        return found

    async def get(self, key: str) -> Any:
        return (await self.named())[key][1]

    async def photo(self, event: str, name: str) -> EventPhoto:
        """``name`` or, for a repeated attachment, ``name@slot``."""
        name, _, slot = name.partition("@")
        stmt = select(EventPhoto).where(
            EventPhoto.event_id == (await self.get(event)).id, EventPhoto.original_filename == name
        )
        if slot:
            stmt = stmt.where(EventPhoto.sort_order == int(slot))
        return (await self.session.scalars(stmt)).one()

    async def comment(self, body: str, *home: Any) -> EventPhotoComment:
        stmt = select(EventPhotoComment).where(EventPhotoComment.body == body, *home)
        return (await self.session.scalars(stmt)).one()


Step = Callable[[Side], Awaitable[None]]


def edit(key: str, **values: Any) -> Step:
    """Set columns, and of an event also ``fields``, ``meta``, ``tags`` and ``successor``."""

    async def step(side: Side) -> None:
        row = await side.get(key)
        await _write(side, row, values)

    return step


async def _write(side: Side, row: Any, values: dict[str, Any]) -> None:
    session, named = side.session, await side.named()
    for name, value in values.items():
        if name == "successor":
            row.superseded_by_event_id = named[value][1].id if value else None
        elif name == "type":
            row.event_type_id = named[value][1].id
        elif name == "tags":
            await session.execute(delete(EventTag).where(EventTag.event_id == row.id))
            session.add_all([EventTag(event_id=row.id, name=tag) for tag in value])
        elif name == "fields":
            await session.execute(delete(EventFieldValue).where(EventFieldValue.event_id == row.id))
            for field, text in value.items():
                definition_id = named[field][1].id
                session.add(
                    EventFieldValue(event_id=row.id, field_definition_id=definition_id, value=text)
                )
        elif name == "meta":
            await session.execute(delete(EventMetaValue).where(EventMetaValue.event_id == row.id))
            for field, text in value:
                definition_id = named[field][1].id
                session.add(
                    EventMetaValue(
                        event_id=row.id, meta_field_definition_id=definition_id, value=text
                    )
                )
        else:
            setattr(row, name, value)


def add(key: str, **values: Any) -> Step:
    """Add the row ``key`` names; an event goes under ``track`` unless ``type`` says."""

    async def step(side: Side) -> None:
        named, session = await side.named(), side.session
        row: Any
        if "->" in key:
            source, target = (named[end][1] for end in key.split("->"))
            row = EventTypeRelation(
                **side.scope,
                source_event_type_id=source.event_type_id,
                source_field_id=source.id,
                target_event_type_id=target.event_type_id,
                target_field_id=target.id,
                relation_type="belongs_to",
            )
        elif key.startswith("@"):
            row = EventType(**side.scope, name=key[1:], display_name=key[1:])
        elif key.startswith("#"):
            row = MetaFieldDefinition(
                **side.scope,
                name=key[1:],
                display_name=key[1:],
                field_type="string",
                allow_multiple=True,
            )
        elif key.startswith("$"):
            row = Variable(**side.scope, name=key[1:])
        elif "." in key:
            type_name, name = key.split(".")
            row = FieldDefinition(
                event_type_id=named[f"@{type_name}"][1].id,
                name=name,
                display_name=name,
                field_type="string",
            )
        else:
            type_id = named[values.get("type", "@track")][1].id
            row = Event(**side.scope, event_type_id=type_id, name=key)
        session.add(row)
        await session.flush()
        await _write(side, row, values)

    return step


def drop(key: str) -> Step:
    async def step(side: Side) -> None:
        await side.session.delete(await side.get(key))

    return step


def rename_variable(old: str, new: str) -> Step:
    """The tokens naming it move along, as the variable route moves them."""

    async def step(side: Side) -> None:
        (await side.get(f"${old}")).name = new
        await side.session.flush()
        await rewrite_variable_token_references(
            side.session,
            project_id=side.project_id,
            branch_id=side.branch_id,
            old_name=old,
            new_name=new,
        )

    return step


def override(variable: str, event: str, *values: str) -> Step:
    """The variable's own values on one event; none given removes them."""

    async def step(side: Side) -> None:
        variable_id, event_id = (await side.get(variable)).id, (await side.get(event)).id
        await side.session.execute(
            delete(VariableEventValueOverride).where(
                VariableEventValueOverride.variable_id == variable_id,
                VariableEventValueOverride.event_id == event_id,
            )
        )
        if values:
            side.session.add(
                VariableEventValueOverride(
                    **side.scope, variable_id=variable_id, event_id=event_id, values=list(values)
                )
            )

    return step


def attach(event: str, name: str, slot: int) -> Step:
    async def step(side: Side) -> None:
        side.session.add(
            EventPhoto(
                project_id=side.project_id,
                event_id=(await side.get(event)).id,
                kind="figma",
                external_url=f"https://figma.example/{name}",
                original_filename=name,
                sort_order=slot,
            )
        )

    return step


def detach(event: str, name: str) -> Step:
    async def step(side: Side) -> None:
        await side.session.delete(await side.photo(event, name))

    return step


def move(event: str, name: str, slot: int) -> Step:
    async def step(side: Side) -> None:
        (await side.photo(event, name)).sort_order = slot

    return step


def say(event: str, photo: str, body: str, to: str | None = None) -> Step:
    """Comment on a photo, or answer its comment ``to``."""

    async def step(side: Side) -> None:
        photo_id = (await side.photo(event, photo)).id
        parent = await side.comment(to, EventPhotoComment.photo_id == photo_id) if to else None
        side.session.add(
            EventPhotoComment(photo_id=photo_id, parent_id=parent.id if parent else None, body=body)
        )

    return step


def unsay(event: str, photo: str, body: str) -> Step:
    async def step(side: Side) -> None:
        photo_id = (await side.photo(event, photo)).id
        await side.session.delete(await side.comment(body, EventPhotoComment.photo_id == photo_id))

    return step


def ask(event: str, body: str, to: str | None = None) -> Step:
    """Write in the event's own discussion, on this side's row itself."""

    async def step(side: Side) -> None:
        event_id = (await side.get(event)).id
        parent = await side.comment(to, EventPhotoComment.event_id == event_id) if to else None
        side.session.add(
            EventPhotoComment(event_id=event_id, parent_id=parent.id if parent else None, body=body)
        )

    return step


def watch(event: str, reason: str, *, muted: bool = False) -> Step:
    async def step(side: Side) -> None:
        side.session.add(
            Subscription(
                project_id=side.project_id,
                user_id=(await side.session.scalars(select(User.id))).one(),
                entity_type="event",
                entity_id=(await side.get(event)).id,
                reasons=[reason],
                muted=muted,
            )
        )

    return step


def repoint(relation: str, to: str) -> Step:
    """Give the relation the ends ``to`` names."""

    async def step(side: Side) -> None:
        source, target = [await side.get(end) for end in to.split("->")]
        row = await side.get(relation)
        row.source_field_id, row.source_event_type_id = source.id, source.event_type_id
        row.target_field_id, row.target_event_type_id = target.id, target.event_type_id

    return step


async def forget_origins(side: Side) -> None:
    """The branch as one cut before the copies named the rows they came from."""
    for model in (Event, EventTypeRelation):
        await side.session.execute(
            update(model).where(model.branch_id == side.branch_id).values(origin_id=None)
        )
    await side.session.execute(
        update(PlanBranch).where(PlanBranch.id == side.branch_id).values(origin_ids_complete=False)
    )


_MAIN: tuple[Step, ...] = (
    add("@track"),
    add("@misc"),
    add("track.name"),
    add("track.url"),
    add("misc.x"),
    add("track.name->misc.x"),
    add("#team"),
    add("$currency", source_name="S"),
    add("$country", source_name="C"),
    add(
        "buy",
        source_name="buy",
        status="in_review",
        fields={"track.name": "${currency}"},
        tags=["a"],
        meta=[("#team", "core")],
        last_seen_at=datetime(2026, 1, 2, tzinfo=UTC),
    ),
    add("refund", successor="buy"),
    add("login"),
    add("ping", type="@misc"),
    override("$currency", "buy", "usd"),
    attach("buy", "one", 0),
    say("buy", "one", "c1"),
    say("buy", "one", "r1", to="c1"),
    say("buy", "one", "c2"),
    attach("buy", "two", 1),
)


async def _do(steps: tuple[Step, ...], project_id: uuid.UUID, branch_id: uuid.UUID) -> None:
    async with TestSessionLocal() as session:
        for step in steps:
            await step(Side(session, project_id, branch_id))
            await session.flush()
        await session.commit()


class Labels(dict[uuid.UUID, str]):
    """Row id to the name the row had before the merge; ``+`` marks a row made since."""

    def of(self, row_id: uuid.UUID, name: str) -> str:
        return self.setdefault(row_id, f"+{name}")


class World:
    """A project whose branch and main have moved apart."""

    def __init__(self, client: AsyncClient, slug: str) -> None:
        self.client, self.slug = client, slug
        self.labels = Labels()

    async def start(
        self,
        *,
        seed: tuple[Step, ...] = (),
        branch: tuple[Step, ...] = (),
        main: tuple[Step, ...] = (),
    ) -> None:
        created = await self.client.post(
            "/api/v1/projects", json={"name": self.slug, "slug": self.slug, "description": ""}
        )
        assert created.status_code == 201, created.text
        self.project_id, self.main_id = await _ids(self.slug)
        await _do((*_MAIN, *seed), self.project_id, self.main_id)
        cut = await self.client.post(
            f"/api/v1/projects/{self.slug}/branches", json={"name": "feature"}
        )
        assert cut.status_code == 201, cut.text
        self.branch_id = uuid.UUID(cut.json()["id"])
        await _do(branch, self.project_id, self.branch_id)
        await _do(main, self.project_id, self.main_id)
        async with TestSessionLocal() as session:
            side = Side(session, self.project_id, self.main_id)
            for key, (_, row) in (await side.named()).items():
                self.labels[row.id] = key
            for photo in await session.scalars(_of_events(EventPhoto, self.main_id)):
                self.labels[photo.id] = photo.original_filename
                for comment in await session.scalars(
                    select(EventPhotoComment).where(EventPhotoComment.photo_id == photo.id)
                ):
                    self.labels[comment.id] = comment.body

    async def settle(self, take: str | None = None) -> None:
        """Approve, and settle every open conflict with ``take`` when given."""
        for action in ("submit", "approve"):
            moved = await self.client.post(
                _url(self.slug, self.branch_id, "transition"), json={"action": action}
            )
            assert moved.status_code == 200, moved.text
        if take is not None:
            url = _url(self.slug, self.branch_id, "merge")
            assert (await self.client.post(url)).status_code == 409
            found = await self.client.get(_url(self.slug, self.branch_id, "conflicts"))
            for entity in found.json()["entities"]:
                hashes_by_field = {row["field"]: row["main_value_hash"] for row in entity["fields"]}
                for field, value_hash in hashes_by_field.items():
                    saved = await self.client.post(
                        _url(self.slug, self.branch_id, "resolutions"),
                        json={
                            "entity_type": entity["entity_type"],
                            "entity_name": entity["name"],
                            "field_name": field,
                            "choice": take,
                            "main_value_hash": value_hash,
                        },
                    )
                    assert saved.status_code == 201, saved.text

    async def land(self) -> Any:
        return await self.client.post(_url(self.slug, self.branch_id, "merge"))

    async def merge(self, take: str | None = None) -> Any:
        await self.settle(take)
        return await self.land()

    async def merges(self) -> int:
        """How many merge revisions the project has."""
        async with TestSessionLocal() as session:
            stmt = select(func.count()).select_from(PlanRevision)
            stmt = stmt.where(
                PlanRevision.project_id == self.project_id, PlanRevision.kind == "merge"
            )
            return int(await session.scalar(stmt) or 0)

    async def rows(self) -> dict[str, tuple[str, Any]]:
        async with TestSessionLocal() as session:
            return await Side(session, self.project_id, self.main_id).named()

    async def view(self) -> View:
        """Main's rows under their labels, each with what differs from a bare row."""
        async with TestSessionLocal() as session:
            side = Side(session, self.project_id, self.main_id)
            named = await side.named()
            keys = {row.id: self.labels.of(row.id, key) for key, (_, row) in named.items()}
            shown: View = {}
            for key, (entity_type, row) in named.items():
                values = {
                    name: value
                    for name, value in serialize(entity_type, row).items()
                    if value and value != COLUMNS[entity_type][name].default
                }
                if keys[row.id].startswith("+"):
                    values.pop("name", None)
                if getattr(row, "origin_id", None) is not None:
                    values["origin"] = str(row.origin_id)
                if entity_type == "relation" and keys[row.id].removeprefix("+") != key:
                    values["ends"] = key
                if entity_type == "event":
                    values |= await _event_view(session, row, keys, self.labels)
                elif entity_type == "variable":
                    values["overrides"] = {
                        keys[found.event_id]: found.values
                        for found in await session.scalars(
                            select(VariableEventValueOverride).where(
                                VariableEventValueOverride.variable_id == row.id
                            )
                        )
                    }
                shown[keys[row.id]] = {name: value for name, value in values.items() if value}
            return shown


def _of_events(model: Any, branch_id: uuid.UUID) -> Any:
    return select(model).join(Event, Event.id == model.event_id).where(Event.branch_id == branch_id)


async def _event_view(
    session: AsyncSession, event: Event, keys: dict[uuid.UUID, str], labels: Labels
) -> dict[str, Any]:
    async def held(model: Any) -> list[Any]:
        return list(await session.scalars(select(model).where(model.event_id == event.id)))

    comments = list(await session.scalars(select(EventPhotoComment)))

    def talk(rows: list[EventPhotoComment], label: Callable[[EventPhotoComment], str]) -> str:
        """``c1(r1) c2``: each comment with its answers, by text."""
        parts = []
        for row in rows:
            answers = talk([c for c in comments if c.parent_id == row.id], label)
            parts.append(label(row) + (f"({answers})" if answers else ""))
        return " ".join(sorted(parts))

    photos = []
    for photo in await held(EventPhoto):
        top = [c for c in comments if c.photo_id == photo.id and c.parent_id is None]
        said = talk(top, lambda c: labels.of(c.id, c.body))
        name = labels.of(photo.id, photo.original_filename)
        photos.append(f"{photo.sort_order} {name}" + (f": {said}" if said else ""))
    watchers = await session.scalars(select(Subscription).where(Subscription.entity_id == event.id))
    thread = [c for c in comments if c.event_id == event.id and c.parent_id is None]
    return {
        "type": keys[event.event_type_id] if keys[event.event_type_id] != "@track" else None,
        "successor": keys.get(event.superseded_by_event_id)
        if event.superseded_by_event_id
        else None,
        "fields": {keys[row.field_definition_id]: row.value for row in await held(EventFieldValue)},
        "meta": sorted(
            (keys[r.meta_field_definition_id], r.value) for r in await held(EventMetaValue)
        ),
        "tags": sorted(row.name for row in await held(EventTag)),
        "last_seen": str(event.last_seen_at.date()) if event.last_seen_at else None,
        "photos": sorted(photos),
        "thread": talk(thread, lambda c: c.body),
        "watchers": [
            "+".join(sorted(row.reasons)) + (" muted" if row.muted else "") for row in watchers
        ],
    }


def changes(before: View, after: View) -> dict[str, Any]:
    """What moved: ``row.part`` to its new value, a whole new row, None for what went."""
    found: dict[str, Any] = {}
    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        if old is None or new is None:
            found[key] = new
            continue
        for part in old.keys() | new.keys():
            if old.get(part) != new.get(part):
                found[f"{key}/{part}"] = new.get(part)
    return found
