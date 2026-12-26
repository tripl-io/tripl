"""The one writer of planned plan changes onto a branch's rows, main's included.

``plan_branch_three_way`` decides what "Update from main" writes and
``plan_branch_landing`` what a merge does — each a list of ``Op`` — and this
module writes the list in the order that keeps every identity free when it is
needed. A transfer (``plan_branch_transfer_apply``) and the merge
(``plan_branch_merge_apply``) subclass ``_Applier`` for what differs. Nothing
here commits: the caller owns the transaction, the new revision and the answer
to a constraint the database refuses.

``plan_branch_three_way_apply.apply_ops`` plays the same ops onto a branch
SNAPSHOT (the merged plan a branch check reads), step for step in this order.
A change to what is written here must be made there too;
``test_plan_branch_three_way_apply`` compares the two.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from functools import partial
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased, lazyload

from tripl.core.id_chunks import chunked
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
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import (
    VariableEventValueOverride,
    copy_override_values,
)
from tripl.schemas.plan_branch import EntityChangeCount
from tripl.services.events.variable_service import rewrite_variable_token_references
from tripl.services.plan.plan_branch_revert_service import (
    delete_branch_entities,
    write_snapshot_fields,
)
from tripl.services.plan.plan_branch_three_way_model import ENTITY_TYPES, Op
from tripl.services.plan.plan_branch_update_contexts import copy_value_contexts
from tripl.services.plan.plan_entity_columns import columns_from_snapshot

_MODELS: dict[str, Any] = {
    "event_type": EventType,
    "field_definition": FieldDefinition,
    "meta_field": MetaFieldDefinition,
    "variable": Variable,
    "event": Event,
    "relation": EventTypeRelation,
}

# Written after every creation has landed: a successor or an override may name
# an event this very update creates.
_DEFERRED_FIELDS = frozenset({"superseded_by", "event_value_overrides"})

# An event's child collections, each written whole.
_CHILDREN: dict[str, Any] = {
    "field_values": EventFieldValue,
    "meta_values": EventMetaValue,
    "tags": EventTag,
}

# A name parked here exists only between two flushes of one transaction. Outside
# what ``VariableCreate`` admits (``^[a-z][a-z0-9_]*$``), so a value that ever
# escaped would be unmistakable.
_RENAME_STAGING_PREFIX = "__merge_rename_"

# A ``${token}`` parked between the two passes of a rename cycle. Outside what a
# variable name admits, so a value that ever escaped would be unmistakable, and
# free of ``_`` / ``%``, which the rewrite's LIKE would read as wildcards.
_TOKEN_PARKING_PREFIX = "PARKED-RENAME-"


def _photo_identity(photo: EventPhoto) -> tuple[Any, ...]:
    return (photo.kind, photo.storage_key, photo.external_url)


def entity_change_counts(counts: dict[str, dict[str, int]]) -> list[EntityChangeCount]:
    """Per-type change tallies in plan order, leaving out the types nothing touched.

    The preview's ``main_changes`` and the applied result's counts share it.
    """
    return [
        EntityChangeCount(entity_type=entity_type, **counts[entity_type])
        for entity_type in ENTITY_TYPES
        if entity_type in counts and any(counts[entity_type].values())
    ]


# --- apply --------------------------------------------------------------------


@dataclass(frozen=True)
class _Definitions:
    """The branch's event types, fields and meta fields: name (or key) to id."""

    event_types: dict[str, uuid.UUID]
    fields: dict[tuple[str, str], uuid.UUID]
    meta_fields: dict[str, uuid.UUID]


class _Applier:
    def __init__(
        self,
        session: AsyncSession,
        project_id: uuid.UUID,
        branch_id: uuid.UUID,
        main_payload: dict[str, Any],
        origins_complete: bool = True,
    ) -> None:
        self.session = session
        self.project_id = project_id
        self.branch_id = branch_id
        self.main_payload = main_payload
        self.origins_complete = origins_complete
        self.counts: dict[str, dict[str, int]] = {}
        self._held: dict[tuple[str, uuid.UUID], Any] = {}
        self._definitions: _Definitions | None = None

    def bump(self, entity_type: str, kind: str) -> None:
        counts = self.counts.setdefault(
            entity_type, {"added": 0, "changed": 0, "removed": 0, "renamed": 0}
        )
        counts[kind] += 1

    async def hold(self, ops: Iterable[Op]) -> None:
        """Read the branch rows ``ops`` name, one query per type; ``row`` answers from them."""
        wanted: dict[str, set[uuid.UUID]] = {}
        for op in ops:
            if op.branch is not None and op.branch.get("id") is not None:
                wanted.setdefault(op.entity_type, set()).add(uuid.UUID(str(op.branch["id"])))
        self._held = {}
        for entity_type, ids in wanted.items():
            model = _MODELS[entity_type]
            for chunk in chunked(sorted(ids)):
                rows = await self.session.execute(
                    select(model)
                    .where(model.id.in_(chunk))
                    .execution_options(populate_existing=True)
                )
                for row in rows.scalars().all():
                    if getattr(row, "branch_id", self.branch_id) == self.branch_id:
                        self._held[(entity_type, row.id)] = row

    def row(self, op: Op) -> Any:
        """The held branch row ``op`` names, or None when the branch has none."""
        if op.branch is None or op.branch.get("id") is None:
            return None
        return self._held.get((op.entity_type, uuid.UUID(str(op.branch["id"]))))

    async def definitions(self) -> _Definitions:
        """Read once; ``forget_definitions`` after creating any."""
        if self._definitions is None:
            event_types: dict[str, uuid.UUID] = {}
            fields: dict[tuple[str, str], uuid.UUID] = {}
            for type_id, type_name, field_id, field_name in (
                await self.session.execute(
                    select(EventType.id, EventType.name, FieldDefinition.id, FieldDefinition.name)
                    .outerjoin(FieldDefinition, FieldDefinition.event_type_id == EventType.id)
                    .where(EventType.branch_id == self.branch_id)
                )
            ).all():
                event_types[type_name] = type_id
                if field_id is not None:
                    fields[(type_name, field_name)] = field_id
            metas = await self.session.execute(
                select(MetaFieldDefinition.name, MetaFieldDefinition.id).where(
                    MetaFieldDefinition.branch_id == self.branch_id
                )
            )
            self._definitions = _Definitions(
                event_types, fields, {name: meta_id for name, meta_id in metas.all()}
            )
        return self._definitions

    def forget_definitions(self) -> None:
        self._definitions = None

    # -- deletions -----------------------------------------------------------

    async def delete_events(self, events: Iterable[Event]) -> None:
        events = list(events)
        # Photos carry no ORM relationship, so SQLite (no FK cascade) would
        # keep them. Their blobs stay: other rows may point at the same objects.
        for chunk in chunked([event.id for event in events]):
            photo_ids = select(EventPhoto.id).where(EventPhoto.event_id.in_(chunk))
            await self.session.execute(
                delete(EventPhotoComment).where(EventPhotoComment.photo_id.in_(photo_ids))
            )
            await self.session.execute(delete(EventPhoto).where(EventPhoto.event_id.in_(chunk)))
            await self.session.execute(
                delete(VariableEventValueOverride).where(
                    VariableEventValueOverride.event_id.in_(chunk)
                )
            )
        await delete_branch_entities(
            self.session, project_id=self.project_id, entity_type="event", entities=events
        )

    async def delete(self, entity_type: str, ops: list[Op]) -> None:
        """Delete every row of one type that ``ops`` name, with what hangs off them."""
        await self.hold(ops)
        rows = [row for op in ops if (row := self.row(op)) is not None]
        for _ in rows:
            self.bump(entity_type, "removed")
        if entity_type == "event":
            await self.delete_events(rows)
            return
        for chunk in chunked([row.id for row in rows]):
            if entity_type == "event_type":
                await self.delete_relations_touching(
                    EventTypeRelation.source_event_type_id,
                    EventTypeRelation.target_event_type_id,
                    chunk,
                )
                events = await self.session.execute(
                    select(Event).where(Event.event_type_id.in_(chunk))
                )
                await self.delete_events(events.scalars().all())
                await self.session.flush()
            elif entity_type == "field_definition":
                await self.delete_relations_touching(
                    EventTypeRelation.source_field_id, EventTypeRelation.target_field_id, chunk
                )
                await self.session.execute(
                    delete(EventFieldValue).where(EventFieldValue.field_definition_id.in_(chunk))
                )
            elif entity_type == "meta_field":
                await self.session.execute(
                    delete(EventMetaValue).where(EventMetaValue.meta_field_definition_id.in_(chunk))
                )
            elif entity_type == "variable":
                await self.session.execute(
                    delete(VariableEventValueOverride).where(
                        VariableEventValueOverride.variable_id.in_(chunk)
                    )
                )
        await delete_branch_entities(
            self.session, project_id=self.project_id, entity_type=entity_type, entities=rows
        )

    async def delete_relations_touching(
        self,
        source: InstrumentedAttribute[uuid.UUID],
        target: InstrumentedAttribute[uuid.UUID],
        ids: list[uuid.UUID],
    ) -> None:
        relations = await self.session.execute(
            select(EventTypeRelation).where(
                EventTypeRelation.branch_id == self.branch_id,
                or_(source.in_(ids), target.in_(ids)),
            )
        )
        for relation in relations.scalars().all():
            await self.session.delete(relation)

    # -- item fitting ----------------------------------------------------------

    async def fit_values(self, item: dict[str, Any], event_type_name: str) -> dict[str, Any]:
        """Main's event item with values only for definitions the branch has.

        A definition the branch deleted and kept deleted (the user chose to
        keep the branch's side) cannot hold values; the revert's writers
        refuse such values outright, which here would make the kept choice
        impossible to apply.
        """
        known = await self.definitions()
        return {
            **item,
            "field_values": [
                value
                for value in item.get("field_values") or []
                if (event_type_name, value.get("field_name")) in known.fields
            ],
            "meta_values": [
                value
                for value in item.get("meta_values") or []
                if value.get("meta_field_name") in known.meta_fields
            ],
        }

    # -- creations ---------------------------------------------------------

    async def create(self, op: Op) -> Any:
        """Add the row ``op`` describes, or None when the branch lacks what it hangs off.

        Overrides and a successor name events this plan may still create: they
        are written with the deferred fields, by the source row's ids.
        """
        entity_type = op.entity_type
        item = op.main
        assert item is not None
        columns = {"id": uuid.uuid4(), **columns_from_snapshot(entity_type, item)}
        if entity_type != "field_definition":
            columns |= {"project_id": self.project_id, "branch_id": self.branch_id}
        if entity_type in ("field_definition", "event"):
            type_name = str(item["_et" if entity_type == "field_definition" else "event_type_name"])
            type_id = (await self.definitions()).event_types.get(type_name)
            if type_id is None:
                return None
            columns["event_type_id"] = type_id
        elif entity_type == "relation":
            known = await self.definitions()
            for end in ("source", "target"):
                type_name = str(item[f"{end}_event_type_name"])
                field_id = known.fields.get((type_name, str(item[f"{end}_field_name"])))
                if field_id is None:
                    return None
                columns[f"{end}_event_type_id"] = known.event_types[type_name]
                columns[f"{end}_field_id"] = field_id
        if entity_type in ("event", "relation"):
            columns["origin_id"] = self.origin_of(item)
        row = _MODELS[entity_type](**columns)
        if entity_type == "event":
            item = await self.fit_values(item, type_name)
            self.session.add(row)
            await self.add_children(row.id, item, _CHILDREN)
        else:
            self.session.add(row)
        self.bump(entity_type, "added")
        return row

    def origin_of(self, item: dict[str, Any]) -> uuid.UUID | None:
        """The main row a new event or relation stands for: here the item itself."""
        return uuid.UUID(str(item["id"]))

    async def add_children(
        self, event_id: uuid.UUID, item: dict[str, Any], collections: Iterable[str]
    ) -> None:
        """Rows for the ``collections`` of an item ``fit_values`` has fitted."""
        known = await self.definitions()
        if "field_values" in collections:
            for value in item["field_values"]:
                self.session.add(
                    EventFieldValue(
                        id=uuid.uuid4(),
                        event_id=event_id,
                        field_definition_id=known.fields[
                            (item["event_type_name"], value["field_name"])
                        ],
                        value=value["value"],
                        is_authored=value.get("is_authored", False),
                    )
                )
        if "meta_values" in collections:
            for value in item["meta_values"]:
                self.session.add(
                    EventMetaValue(
                        id=uuid.uuid4(),
                        event_id=event_id,
                        meta_field_definition_id=known.meta_fields[value["meta_field_name"]],
                        value=value["value"],
                    )
                )
        if "tags" in collections:
            for tag in item.get("tags") or []:
                self.session.add(EventTag(id=uuid.uuid4(), event_id=event_id, name=tag))

    async def copy_contexts(self, created: dict[str, list[tuple[Any, dict[str, Any]]]]) -> None:
        """The values scans observed for the created rows, which no snapshot holds."""
        await copy_value_contexts(
            self.session,
            self.project_id,
            self.branch_id,
            created,
            partial(self.branch_events_for, skip_ambiguous=True),
        )

    async def copy_photos(self, target_event_id: uuid.UUID, source_event_id: uuid.UUID) -> None:
        """Make the branch event's attachments main's, keeping the branch's discussion.

        Rows only: the storage keys are shared with main's rows, exactly as the
        branch deep copy shares them, so no blob is copied or deleted. A photo
        both sides hold (same kind, storage key and URL) keeps its branch row,
        and with it the branch's comments; one only the branch held goes, with
        its thread; one only main holds is added bare. Discussion is not plan
        content: main's is never imported, the branch's is never overwritten.
        """
        existing = list(
            (
                await self.session.execute(
                    select(EventPhoto)
                    .where(EventPhoto.event_id == target_event_id)
                    .order_by(EventPhoto.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        photos = (
            (
                await self.session.execute(
                    select(EventPhoto)
                    .where(EventPhoto.event_id == source_event_id)
                    .order_by(EventPhoto.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        spare: dict[tuple[Any, ...], list[EventPhoto]] = {}
        for photo in existing:
            spare.setdefault(_photo_identity(photo), []).append(photo)
        for photo in photos:
            same = spare.get(_photo_identity(photo))
            if same:
                kept = same.pop(0)
                kept.original_filename = photo.original_filename
                kept.content_type = photo.content_type
                kept.size_bytes = photo.size_bytes
                kept.storage_backend = photo.storage_backend
                kept.storage_org_id = photo.storage_org_id
                kept.storage_config_id = photo.storage_config_id
                kept.sort_order = photo.sort_order
                kept.uploaded_by_user_id = photo.uploaded_by_user_id
                continue
            self.session.add(
                EventPhoto(
                    id=uuid.uuid4(),
                    project_id=photo.project_id,
                    event_id=target_event_id,
                    uploaded_by_user_id=photo.uploaded_by_user_id,
                    original_filename=photo.original_filename,
                    content_type=photo.content_type,
                    size_bytes=photo.size_bytes,
                    kind=photo.kind,
                    external_url=photo.external_url,
                    storage_backend=photo.storage_backend,
                    storage_key=photo.storage_key,
                    storage_org_id=photo.storage_org_id,
                    storage_config_id=photo.storage_config_id,
                    sort_order=photo.sort_order,
                )
            )
        gone = [photo.id for rest in spare.values() for photo in rest]
        if gone:
            await self.session.execute(
                delete(EventPhotoComment).where(EventPhotoComment.photo_id.in_(gone))
            )
            await self.session.execute(delete(EventPhoto).where(EventPhoto.id.in_(gone)))

    # -- references by main's id -------------------------------------------------
    #
    # A successor and an override name another event. The snapshot spells that
    # event by name, and names move: the branch may have renamed it, or hold a
    # namesake of it. The revert's writers look the name up and refuse (or
    # clear) what they cannot place, which is right for a revert and wrong
    # here: main's row names its target by id, and the branch copy of that
    # target carries the id as ``origin_id``. So these read main's own rows.

    async def branch_events_for(
        self, main_event_ids: Iterable[uuid.UUID], *, skip_ambiguous: bool = False
    ) -> dict[uuid.UUID, uuid.UUID]:
        """Main's event ids to the branch copies' ids, leaving out those with none.

        By ``origin_id``; by name only on a branch opened before origin ids,
        and then only among rows no origin claims. An id left out means the
        branch no longer holds the event (it deleted it and kept that): a
        reference into it goes the way the branch's own deletion took its
        references. Several namesakes are refused, or left out with
        ``skip_ambiguous``.
        """
        wanted = set(main_event_ids)
        copies = await self.copies_by_origin(wanted)
        found = {main_id: rows[0] for main_id, rows in copies.items() if len(rows) == 1}
        if self.origins_complete:
            return found
        for main_id, rows in (await self.unclaimed_namesakes(wanted - copies.keys())).items():
            if len(rows) == 1:
                found[main_id] = rows[0]
            elif not skip_ambiguous:
                type_name, name = (
                    await self.session.execute(
                        select(EventType.name, Event.name)
                        .join(EventType, EventType.id == Event.event_type_id)
                        .where(Event.id == main_id)
                    )
                ).one()
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Main points at the event '{type_name}.{name}', which this "
                        "branch holds more than once under that name. The branch predates origin "
                        "tracking, so there is no telling which copy is meant. Rename one of them "
                        "on the branch, then update from main again."
                    ),
                )
        return found

    async def copies_by_origin(
        self, origin_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, list[uuid.UUID]]:
        """The branch's events that name each of ``origin_ids`` as their origin."""
        copies: dict[uuid.UUID, list[uuid.UUID]] = {}
        if not origin_ids:
            return copies
        rows = await self.session.execute(
            select(Event.origin_id, Event.id).where(
                Event.branch_id == self.branch_id, Event.origin_id.in_(origin_ids)
            )
        )
        for origin_id, event_id in rows.all():
            if origin_id is not None:
                copies.setdefault(origin_id, []).append(event_id)
        return copies

    async def unclaimed_namesakes(
        self, event_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, list[uuid.UUID]]:
        """The branch's events without an origin that share type and name with each event."""
        namesakes: dict[uuid.UUID, list[uuid.UUID]] = {}
        if not event_ids:
            return namesakes
        other, other_type = aliased(Event), aliased(EventType)
        rows = await self.session.execute(
            select(other.id, Event.id)
            .select_from(other)
            .join(other_type, other_type.id == other.event_type_id)
            .join(Event, Event.name == other.name)
            .join(
                EventType,
                and_(EventType.id == Event.event_type_id, EventType.name == other_type.name),
            )
            .where(
                other.id.in_(event_ids),
                Event.branch_id == self.branch_id,
                Event.origin_id.is_(None),
            )
        )
        for other_id, event_id in rows.all():
            namesakes.setdefault(other_id, []).append(event_id)
        return namesakes

    async def write_successor(self, event: Event, item: dict[str, Any]) -> None:
        """Point the branch ``event`` at the copy of main's successor for ``item``."""
        main_event = await self.session.get(Event, uuid.UUID(str(item["id"])))
        successor_id = main_event.superseded_by_event_id if main_event is not None else None
        target_id = (
            (await self.branch_events_for([successor_id])).get(successor_id)
            if successor_id is not None
            else None
        )
        event.superseded_by_event_id = target_id if target_id != event.id else None

    async def write_overrides(
        self,
        variable: Variable,
        item: dict[str, Any],
        only: Iterable[str] | None = None,
        keep: Iterable[str] = (),
    ) -> None:
        """Copy main's overrides of ``item`` onto the branch ``variable``.

        ``only`` (main event ids): just the overrides on those events, the rest
        of the branch's left as they are. ``keep`` (branch event ids): events
        kept against main's deletion, whose branch overrides a whole write
        leaves in place. An override on an event the branch no
        longer holds is dropped, as ``fit_values`` drops a value whose
        definition the branch no longer holds.
        """
        stmt = (
            select(VariableEventValueOverride)
            .where(VariableEventValueOverride.variable_id == uuid.UUID(str(item["id"])))
            .options(lazyload(VariableEventValueOverride.event))
        )
        if only is not None:
            stmt = stmt.where(
                VariableEventValueOverride.event_id.in_([uuid.UUID(str(i)) for i in only])
            )
        main_overrides = list((await self.session.execute(stmt)).scalars().all())
        targets = await self.branch_events_for(override.event_id for override in main_overrides)
        placed = [
            (targets[override.event_id], copy_override_values(override.values), override.required)
            for override in main_overrides
            if override.event_id in targets
        ]
        clear = delete(VariableEventValueOverride).where(
            VariableEventValueOverride.variable_id == variable.id,
            VariableEventValueOverride.branch_id == self.branch_id,
        )
        if only is not None:
            clear = clear.where(
                VariableEventValueOverride.event_id.in_([event_id for event_id, _, _ in placed])
            )
        kept = [uuid.UUID(str(event_id)) for event_id in keep]
        if kept:
            clear = clear.where(VariableEventValueOverride.event_id.not_in(kept))
            placed = [entry for entry in placed if entry[0] not in kept]
        await self.session.execute(clear)
        for event_id, values, required in placed:
            self.session.add(
                VariableEventValueOverride(
                    id=uuid.uuid4(),
                    project_id=self.project_id,
                    branch_id=self.branch_id,
                    variable_id=variable.id,
                    event_id=event_id,
                    values=values,
                    required=required,
                )
            )

    async def write_references(
        self,
        entity_type: str,
        row: Any,
        item: dict[str, Any],
        fields: Iterable[str],
        keep: Iterable[str] = (),
    ) -> None:
        for field in fields:
            if entity_type == "event" and field == "superseded_by":
                await self.write_successor(row, item)
            elif entity_type == "variable" and field == "event_value_overrides":
                await self.write_overrides(row, item, keep=keep)
            else:  # pragma: no cover - _DEFERRED_FIELDS names only these two
                raise ValueError(f"{entity_type}.{field} is not a reference field")

    # -- source names ----------------------------------------------------------

    async def park_source_names(self, ops: list[Op]) -> None:
        """Clear every ``source_name`` main moves, before any is written or created.

        Main can move a scan identity from one row to another, or swap two.
        Written one row at a time, the first UPDATE would meet the old holder
        under ``uq_variable_project_source_name`` / ``uq_event_scan_identity``,
        so each moving row lets go first (NULL, which neither constraint
        counts), and step 4 writes the final values — the parking the variable
        renames get, for the other unique column.
        """
        parked = False
        for op in ops:
            if (
                op.kind != "write"
                or "source_name" not in op.fields
                or op.entity_type not in ("event", "variable")
            ):
                continue
            row = self.row(op)
            if row is not None and row.source_name is not None:
                row.source_name = None
                parked = True
        if parked:
            await self.session.flush()

    # -- renames -------------------------------------------------------------

    async def rename_variables(self, renames: dict[str, str]) -> None:
        """Write the new names, swaps and rotations included.

        ``uq_variable_project_name`` is immediate, so no order of UPDATEs frees
        a name in a cycle: where a new name is taken, every mover is parked on
        a third value and flushed first.
        """
        rows = await self.session.execute(
            select(Variable).where(
                Variable.project_id == self.project_id, Variable.branch_id == self.branch_id
            )
        )
        by_name = {variable.name: variable for variable in rows.scalars().all()}
        movers = [(by_name[old], new) for old, new in renames.items() if old in by_name]
        if any(new in by_name for _, new in movers):
            for variable, _ in movers:
                variable.name = f"{_RENAME_STAGING_PREFIX}{uuid.uuid4().hex}"
            await self.session.flush()
        for variable, new in movers:
            variable.name = new

    async def rewrite_tokens(self, renames: dict[str, str]) -> None:
        """Carry ``${old}`` to ``${new}`` in the branch's values, cycles included.

        Runs before main's values are written or created: those already name
        the new tokens, and main may have re-used an old name for a new
        variable. Through a parking token, because a swap rewritten one pair at
        a time would fuse both tokens into one.
        """
        parked = {old: f"{_TOKEN_PARKING_PREFIX}{index}" for index, old in enumerate(renames)}
        for old, park in parked.items():
            await rewrite_variable_token_references(
                self.session,
                project_id=self.project_id,
                branch_id=self.branch_id,
                old_name=old,
                new_name=park,
            )
        for old, park in parked.items():
            await rewrite_variable_token_references(
                self.session,
                project_id=self.project_id,
                branch_id=self.branch_id,
                old_name=park,
                new_name=renames[old],
            )


async def apply_update_plan(  # noqa: C901
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    ops: list[Op],
    main_payload: dict[str, Any],
    *,
    origins_complete: bool = True,
    applier: _Applier | None = None,
) -> list[EntityChangeCount]:
    """Write the plan onto the branch; commit nothing.

    ``applier`` stands in for the default writer: moving changes between
    branches (``plan_branch_transfer_apply``) and a merge onto main
    (``plan_branch_merge_apply``) write another branch's items, whose ids are
    that branch's rather than main's. Omitted, the update's own.

    In the order that keeps every identity free when it is needed (design §2):
    main's deletions first and flushed — SQLAlchemy saves before it deletes, so
    a name or ``source_name`` main moved onto another row would otherwise still
    be held — then main's renames through the parking pass and the branch's
    ``${token}`` rewrite, then every moving ``source_name`` parked, then
    additions, parents first, then field writes, and last the fields that name
    other rows.
    """
    if applier is None:
        applier = _Applier(session, project_id, branch_id, main_payload, origins_complete)

    # 1. Deletions, children first.
    for entity_type in (
        "relation",
        "event",
        "field_definition",
        "meta_field",
        "variable",
        "event_type",
    ):
        doomed = [op for op in ops if op.kind == "delete" and op.entity_type == entity_type]
        if doomed:
            await applier.delete(entity_type, doomed)
            await session.flush()

    await applier.hold(op for op in ops if op.kind in ("write", "origin", "link"))

    # 2. Renames.
    variable_renames: dict[str, str] = {}
    for op in ops:
        if op.kind != "write" or "name" not in op.fields or op.main is None:
            continue
        assert op.branch is not None
        if op.entity_type == "variable":
            variable_renames[str(op.branch["name"])] = str(op.main["name"])
        else:
            row = applier.row(op)
            if row is None:
                continue
            row.name = op.main["name"]
        applier.bump(op.entity_type, "renamed")
    if variable_renames:
        await applier.rename_variables(variable_renames)
    await session.flush()
    # Carry ``${old}`` to ``${new}`` now, while every value on the branch is
    # still the branch's own: main's values, written and created below,
    # already name the new tokens — and one naming a variable main then
    # created under an old name must not be re-pointed. A value collection
    # step 4 rebuilds from a snapshot was re-tokened by the planner
    # (``_Planner.branch_renames``), so it does not put an old token back.
    if variable_renames:
        await applier.rewrite_tokens(variable_renames)
        await session.flush()
    await applier.park_source_names(ops)

    # 3. Additions, parents first.
    deferred: list[tuple[str, Any, dict[str, Any], list[str], tuple[str, ...]]] = []
    created: dict[str, list[tuple[Any, dict[str, Any]]]] = {"event": [], "variable": []}
    for group in (
        ("event_type", "meta_field", "variable"),
        ("field_definition",),
        ("event",),
        ("relation",),
    ):
        for op in ops:
            if op.kind != "create" or op.entity_type not in group or op.main is None:
                continue
            row = await applier.create(op)
            if row is None:
                continue
            item = op.main
            if op.entity_type in created:
                created[op.entity_type].append((row, item))
            if op.entity_type == "event" and item.get("superseded_by"):
                deferred.append(("event", row, item, ["superseded_by"], ()))
            elif op.entity_type == "variable" and item.get("event_value_overrides"):
                deferred.append(("variable", row, item, ["event_value_overrides"], ()))
        await session.flush()
        applier.forget_definitions()
    for row, item in created["event"]:
        if item.get("photos"):
            await applier.copy_photos(row.id, uuid.UUID(str(item["id"])))
    await applier.copy_contexts(created)

    # 4. Field writes on paired rows, and the origin links.
    for collection, model in _CHILDREN.items():
        rewritten = [
            row.id
            for op in ops
            if op.kind == "write"
            and op.main is not None
            and collection in op.fields
            and (row := applier.row(op)) is not None
        ]
        for chunk in chunked(rewritten):
            await session.execute(delete(model).where(model.event_id.in_(chunk)))
    for op in ops:
        if op.kind != "write" or op.main is None:
            continue
        fields = [field for field in op.fields if field != "name"]
        if not fields:
            continue
        row = applier.row(op)
        if row is None:
            continue
        item = op.main
        if op.entity_type == "event":
            item = await applier.fit_values(item, str(item["event_type_name"]))
            await applier.add_children(row.id, item, fields)
        elsewhere = {*_DEFERRED_FIELDS, *_CHILDREN, "photos"}
        now = [field for field in fields if field not in elsewhere]
        if now:
            await write_snapshot_fields(
                session,
                project_id=project_id,
                branch_id=branch_id,
                entity_type=op.entity_type,
                entity=row,
                item=item,
                payload=main_payload,
                fields=now,
            )
        if "photos" in fields:
            await applier.copy_photos(row.id, uuid.UUID(str(item["id"])))
        later = [field for field in fields if field in _DEFERRED_FIELDS]
        if later:
            deferred.append((op.entity_type, row, item, later, op.keep))
        applier.bump(op.entity_type, "changed")
    for op in ops:
        if op.kind != "origin":
            continue
        row = applier.row(op)
        if row is not None:
            row.origin_id = uuid.UUID(str(op.main["id"])) if op.main is not None else None
    await session.flush()

    # 5. Fields that name other rows, now that every row exists — by main's
    # ids, so a target the branch renamed or holds a namesake of is still found.
    for entity_type, row, item, later, keep in deferred:
        await applier.write_references(entity_type, row, item, later, keep)
    for op in ops:
        if op.kind != "link" or op.main is None:
            continue
        row = applier.row(op)
        if row is None:
            continue
        if op.entity_type == "variable":
            await applier.write_overrides(row, op.main, only=op.targets)
        elif row.superseded_by_event_id is None:
            await applier.write_successor(row, op.main)
        applier.bump(op.entity_type, "changed")
    await session.flush()
    return entity_change_counts(applier.counts)
