"""The merge's writes: a landing played onto main, and what a merge refuses.

``plan_branch_landing.plan_merge`` decides what the branch carries onto main
and ``plan_branch_update_apply.apply_update_plan`` writes it. ``_MergeApplier``
holds what differs when the target is main: photos and their discussion are
merged three ways instead of copied, main's rows are their own origin, main's
values keep their tokens, and the blobs of what goes are collected.

Every refusal is made before the first write (``refuse_merge``). Nothing here
commits.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.core.id_chunks import chunked
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_meta_value import EventMetaValue
from tripl.models.event_photo import EventPhoto
from tripl.models.event_type_relation import EventTypeRelation
from tripl.models.field_definition import FieldDefinition
from tripl.models.meta_field_definition import MetaFieldDefinition
from tripl.services.events.event_photo_service import PHOTO_KIND_PHOTO, BlobRef
from tripl.services.plan.plan_branch_landing import Landing, takes_deleted_identity
from tripl.services.plan.plan_branch_merge_photos import merge_photos
from tripl.services.plan.plan_branch_three_way_model import Op
from tripl.services.plan.plan_branch_update_apply import _Applier
from tripl.services.scans.scan_config_lookup import (
    event_type_binding_conflict_detail,
    name_format_conflict_detail,
    scan_configs_binding_event_types,
    scan_configs_blocking_field_removals,
)


class _MergeApplier(_Applier):
    """Writes the branch's items onto main.

    ``landed`` maps each branch event to the main row it is, paired or created:
    successors, overrides, threads and watchers all follow it, so none of them
    can pick another namesake than the fields did. ``deleted`` are the main
    events the merge removed, ``released_blobs`` the uploads their photos and
    the photos dropped from kept events pointed at.
    """

    def __init__(
        self,
        session: AsyncSession,
        project_id: uuid.UUID,
        main_branch_id: uuid.UUID,
        branch_payload: dict[str, Any],
        *,
        branch_id: uuid.UUID,
        landing: Landing,
    ) -> None:
        super().__init__(session, project_id, main_branch_id, branch_payload)
        self.source_branch_id = branch_id
        self.landed: dict[uuid.UUID, uuid.UUID] = {}
        self.deleted: set[uuid.UUID] = set()
        self.released_blobs: set[BlobRef] = set()
        self._base_events: dict[uuid.UUID, dict[str, Any] | None] = {}
        self._source_events: dict[uuid.UUID, tuple[datetime | None, uuid.UUID | None]] | None = None
        for slot in landing.slots["event"]:
            if slot.main is not None and slot.branch is not None:
                source_id = uuid.UUID(slot.branch["id"])
                self.landed[source_id] = uuid.UUID(slot.main["id"])
                self._base_events[source_id] = slot.base

    async def source_event(self, item: dict[str, Any]) -> tuple[datetime | None, uuid.UUID | None]:
        """The branch event's ``last_seen_at`` and successor id, which no snapshot holds."""
        if self._source_events is None:
            rows = await self.session.execute(
                select(Event.id, Event.last_seen_at, Event.superseded_by_event_id).where(
                    Event.branch_id == self.source_branch_id
                )
            )
            self._source_events = {
                event_id: (last_seen_at, successor_id)
                for event_id, last_seen_at, successor_id in rows.all()
            }
        return self._source_events[uuid.UUID(item["id"])]

    async def delete_events(self, events: Iterable[Event]) -> None:
        events = list(events)
        event_ids = [event.id for event in events]
        self.deleted.update(event_ids)
        self.released_blobs |= await _blob_keys_of(self.session, event_ids)
        await super().delete_events(events)

    async def create(self, op: Op) -> Any:
        row = await super().create(op)
        if row is not None and op.entity_type == "event" and op.main is not None:
            row.last_seen_at, _ = await self.source_event(op.main)
            self.landed[uuid.UUID(op.main["id"])] = row.id
        return row

    def origin_of(self, item: dict[str, Any]) -> uuid.UUID | None:
        return None

    async def copy_photos(self, target_event_id: uuid.UUID, source_event_id: uuid.UUID) -> None:
        self.released_blobs |= await merge_photos(
            self.session,
            project_id=self.project_id,
            main_event_id=target_event_id,
            branch_event_id=source_event_id,
            base_event=self._base_events.get(source_event_id),
        )

    async def copy_contexts(self, created: dict[str, list[tuple[Any, dict[str, Any]]]]) -> None:
        """Main's contexts come from main's scans, never from a branch's copy of them."""

    async def rewrite_tokens(self, renames: dict[str, str]) -> None:
        """The branch's values name the new tokens already, and land as writes of their own."""

    async def branch_events_for(
        self, main_event_ids: Iterable[uuid.UUID], *, skip_ambiguous: bool = False
    ) -> dict[uuid.UUID, uuid.UUID]:
        """The main rows of the BRANCH events given; one that landed nowhere is left out."""
        return {i: self.landed[i] for i in main_event_ids if i in self.landed}

    async def write_successor(self, event: Event, item: dict[str, Any]) -> None:
        _, successor_id = await self.source_event(item)
        event.superseded_by_event_id = (
            self.landed.get(successor_id) if successor_id is not None else None
        )


async def _blob_keys_of(session: AsyncSession, event_ids: Sequence[uuid.UUID]) -> set[BlobRef]:
    """Every uploaded blob the given events' attachments point at, read before the rows go.

    Over-collecting is safe: ``delete_unreferenced_blobs`` re-checks every key
    against the rows that survived the commit and skips the ones still in use.
    """
    blobs: set[BlobRef] = set()
    for chunk in chunked(event_ids):
        rows = await session.execute(
            select(
                EventPhoto.storage_backend, EventPhoto.storage_key, EventPhoto.storage_config_id
            ).where(
                EventPhoto.event_id.in_(chunk),
                EventPhoto.kind == PHOTO_KIND_PHOTO,
                EventPhoto.storage_backend.is_not(None),
                EventPhoto.storage_key.is_not(None),
            )
        )
        blobs |= {
            (str(backend), key, config_id)
            for backend, key, config_id in rows.all()
            if key is not None
        }
    return blobs


async def row_places(
    session: AsyncSession, project_id: uuid.UUID, branch_id: uuid.UUID
) -> dict[str, int]:
    """Where an unordered read of the branch's events and relations lists each row.

    For a branch without complete origin ids: among namesakes nothing tells
    apart, the last one listed lands. Whole rows are selected, because an
    index-only scan lists them differently.
    """
    places: dict[str, int] = {}
    for model in (Event, EventTypeRelation):
        rows = await session.execute(
            select(model.__table__).where(
                model.project_id == project_id, model.branch_id == branch_id
            )
        )
        places |= {str(row.id): index for index, row in enumerate(rows.all(), len(places))}
    return places


def in_row_order(payload: dict[str, Any], places: Mapping[str, int]) -> dict[str, Any]:
    """The payload with events and relations by ``places``, a row it lacks last."""
    return payload | {
        key: sorted(payload[key], key=lambda item: places.get(item["id"], len(places)))
        for key in ("events", "relations")
    }


def constraint_violation() -> HTTPException:
    """The answer to a merge that would leave two of main's rows with one identity."""
    return HTTPException(
        status_code=409,
        detail={
            "merge_constraint_violation": True,
            "message": (
                "Merging this branch would break a uniqueness rule on main — "
                "most often two rows ending up with the same name or the same "
                "scan identity. Rename the clashing entity on the branch and "
                "merge again."
            ),
        },
    )


async def refuse_merge(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    landing: Landing,
    main: dict[str, Any],
    branch: dict[str, Any],
) -> None:
    """Refuse the whole merge for what no choice on the branch settles, before any write."""
    ops = landing.ops
    removed_types = {
        op.branch["name"]: uuid.UUID(op.branch["id"])
        for op in ops
        if op.kind == "delete" and op.entity_type == "event_type" and op.branch is not None
    }
    await _reject_removed_types_a_scan_is_bound_to(session, project_id, removed_types)
    type_ids = {item["name"]: uuid.UUID(item["id"]) for item in main["event_types"]}
    await _reject_removals_a_scan_names_events_by(
        session,
        project_id,
        [
            (type_ids[op.branch["_et"]], op.branch["_et"], op.branch["name"])
            for op in ops
            if op.kind == "delete"
            and op.entity_type == "field_definition"
            and op.branch is not None
            and op.branch["_et"] not in removed_types
        ],
    )
    mis_parented = [event for event in branch["events"] if not event["event_type_name"]]
    if mis_parented:
        raise HTTPException(
            status_code=409,
            detail=" ".join(
                f"Cannot merge this branch: event '{event['name']}' is parented by "
                f"{event['event_type_id']}, which is not an event type of this branch, so it "
                "has no type on main to land under. Delete the event, then merge."
                for event in mis_parented
            ),
        )
    held_types = (type_ids.keys() - removed_types.keys()) | {
        op.main["name"]
        for op in ops
        if op.kind == "create" and op.entity_type == "event_type" and op.main is not None
    }
    await _reject_values_on_foreign_definitions(session, branch_id, ops, held_types)
    if takes_deleted_identity(ops):
        raise constraint_violation()


async def _reject_removed_types_a_scan_is_bound_to(
    session: AsyncSession, project_id: uuid.UUID, removed: dict[str, uuid.UUID]
) -> None:
    """A deleted type leaves its scans running against an empty binding, collecting nothing."""
    if not removed:
        return
    binding = await scan_configs_binding_event_types(
        session, project_id=project_id, event_type_ids=list(removed.values())
    )
    blocked = [
        event_type_binding_conflict_detail(
            configs=binding[type_id],
            lead=f"Cannot merge this branch: merging deletes '{name}' from main.",
            then="merge the branch",
        )
        for name, type_id in removed.items()
        if binding.get(type_id)
    ]
    if blocked:
        raise HTTPException(status_code=409, detail=" ".join(blocked))


async def _reject_removals_a_scan_names_events_by(
    session: AsyncSession,
    project_id: uuid.UUID,
    removals: Sequence[tuple[uuid.UUID, str, str]],
) -> None:
    """Refuse a merge that would delete a field a scan names events by.

    Every collection of that scan would fail afterwards. ``removals`` are
    (main's event type id, its name, the field's name). The whole merge is
    refused rather than the one deletion skipped: main would otherwise keep a
    field the merged branch says is gone, and every later merge would compare
    against a base that never described that state.
    """
    naming = await scan_configs_blocking_field_removals(
        session,
        project_id=project_id,
        removals=[(type_id, field_name) for type_id, _, field_name in removals],
    )
    blocked = [
        name_format_conflict_detail(
            field_name=field_name,
            configs=configs,
            lead=(
                f"Cannot merge this branch: merging deletes '{type_name}.{field_name}' from main."
            ),
            then="merge the branch",
        )
        for type_id, type_name, field_name in removals
        if (configs := naming.get((type_id, field_name)))
    ]
    if blocked:
        raise HTTPException(status_code=409, detail=" ".join(blocked))


async def _reject_values_on_foreign_definitions(
    session: AsyncSession, branch_id: uuid.UUID, ops: Sequence[Op], held_types: Collection[str]
) -> None:
    """Refuse a value whose definition is not the event's own: it has no name on main.

    A landing collection replaces main's whole, so a value left out would
    disappear from main with nothing said.
    """

    def landing(collection: str) -> list[uuid.UUID]:
        return [
            uuid.UUID(op.main["id"])
            for op in ops
            if op.entity_type == "event"
            and op.main is not None
            and (
                op.main["event_type_name"] in held_types
                if op.kind == "create"
                else collection in op.fields
            )
        ]

    for chunk in chunked(landing("meta_values")):
        foreign_meta = (
            await session.execute(
                select(Event.name, EventMetaValue.meta_field_definition_id)
                .join(EventMetaValue, EventMetaValue.event_id == Event.id)
                .join(
                    MetaFieldDefinition,
                    MetaFieldDefinition.id == EventMetaValue.meta_field_definition_id,
                )
                .where(Event.id.in_(chunk), MetaFieldDefinition.branch_id != branch_id)
                .order_by(Event.name)
            )
        ).first()
        if foreign_meta is not None:
            name, definition_id = foreign_meta
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Cannot merge this branch: event '{name}' carries a meta "
                    f"value on {definition_id}, which is not a meta "
                    "field of this branch, so it has no name to carry onto main. "
                    "Edit the event to drop that value, then merge."
                ),
            )
    for chunk in chunked(landing("field_values")):
        foreign_field = (
            await session.execute(
                select(Event.name, EventFieldValue.field_definition_id)
                .join(EventFieldValue, EventFieldValue.event_id == Event.id)
                .join(FieldDefinition, FieldDefinition.id == EventFieldValue.field_definition_id)
                .where(Event.id.in_(chunk), FieldDefinition.event_type_id != Event.event_type_id)
                .order_by(Event.name)
            )
        ).first()
        if foreign_field is not None:
            name, definition_id = foreign_field
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Cannot merge this branch: event '{name}' carries a value on "
                    f"{definition_id}, which is not a field of its event type, so it has no "
                    "place on main. Edit the event to drop that value, then merge."
                ),
            )
