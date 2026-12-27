"""Revert one entity or field change on a plan branch back to its base snapshot.

Deletes branch-added entities, resets edited fields to base values, and
rebuilds branch-deleted entities from ``PlanBranch.base_revision_id``.

When a removal is really a rename, the row ``_row_renamed_from`` finds gets its name back:
a second copy would violate ``uq_variable_project_source_name`` or
``uq_event_scan_identity``. Events match by ``origin_id``, then ``source_name``. Variables
match by ``source_name`` only, so a renamed API-created variable (NULL ``source_name``) is
rebuilt as a new row. The renamed row then stays until its own addition is reverted.
Parent entities (such as event types) must be restored before their children.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from fastapi import HTTPException
from sqlalchemy import Select, and_, delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from tripl.core.id_chunks import chunked
from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_meta_value import EventMetaValue
from tripl.models.event_tag import EventTag
from tripl.models.event_type import EventType
from tripl.models.event_type_relation import EventTypeRelation
from tripl.models.field_definition import FieldDefinition
from tripl.models.meta_field_definition import MetaFieldDefinition
from tripl.models.plan_branch import BranchKind, BranchStatus, PlanBranch
from tripl.models.project import Project
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import (
    VariableEventValueOverride,
    copy_override_values,
)
from tripl.schemas.plan_branch import BranchRevertRequest, PlanBranchDiff
from tripl.schemas.plan_revision import PlanDiffEntry
from tripl.services.events.event_reference_cleanup import (
    drop_dangling_event_references,
    drop_dangling_event_type_references,
)
from tripl.services.events.variable_service import rewrite_variable_token_references
from tripl.services.plan import plan_branch_service
from tripl.services.plan.branch_event_threads import rescue_branch_event_threads
from tripl.services.plan.plan_branch_locks import hold_branch_for_plan_write
from tripl.services.plan.plan_branch_sides import read_base
from tripl.services.plan.plan_entity_columns import (
    COLUMNS,
    columns_from_snapshot,
    required_key,
    value_from_snapshot,
)
from tripl.services.projects.project_lookup import resolve_project

logger = logging.getLogger(__name__)


def _relation_name(source_et: str, source_field: str, target_et: str, target_field: str) -> str:
    """The diff's name for a relation — mirrors compute_plan_diff_entries."""
    return f"{source_et}.{source_field} → {target_et}.{target_field}"


# What reverting an event reads and rewrites, loaded up front.
_EVENT_LOADS = (
    selectinload(Event.field_values),
    selectinload(Event.meta_values),
    selectinload(Event.tags),
)


def _relation_query(project_id: uuid.UUID, branch_id: uuid.UUID) -> Select[EventTypeRelation]:
    """The branch's relations, with what ``_name_of`` reads loaded."""
    return (
        select(EventTypeRelation)
        .where(
            EventTypeRelation.project_id == project_id,
            EventTypeRelation.branch_id == branch_id,
        )
        .options(
            selectinload(EventTypeRelation.source_event_type),
            selectinload(EventTypeRelation.target_event_type),
            selectinload(EventTypeRelation.source_field),
            selectinload(EventTypeRelation.target_field),
        )
    )


def _name_of(relation: EventTypeRelation) -> str:
    return _relation_name(
        relation.source_event_type.name,
        relation.source_field.name,
        relation.target_event_type.name,
        relation.target_field.name,
    )


def _one(rows: list[Any], data: BranchRevertRequest) -> Any:
    """The single row a diff entry refers to.

    Events and relations carry no uniqueness constraint on the name the diff
    keys them by, so two rows can answer to one entry. Writing to an arbitrary
    one of them would silently clobber a sibling the reviewer never looked at.
    """
    if not rows:
        raise HTTPException(status_code=404, detail="Entity not found on this branch")
    if len(rows) > 1:
        where = f" in {data.parent}" if data.parent else ""
        raise HTTPException(
            status_code=409,
            detail=(
                f"More than one {data.entity_type.replace('_', ' ')} on this branch is called "
                f"'{data.name}'{where}, so it is ambiguous which one this change belongs to. "
                "Rename one of them, then revert."
            ),
        )
    return rows[0]


async def _load_branch(session: AsyncSession, project: Project, branch_id: uuid.UUID) -> PlanBranch:
    # Held FOR SHARE to the revert's commit, not read plainly: a revert is a
    # plan write on the branch like any other, so one that arrives during a
    # merge of it waits and then sees ``merged`` below, and a merge that
    # arrives during it waits for it before snapshotting.
    branch = await hold_branch_for_plan_write(session, branch_id)
    if branch is None or branch.project_id != project.id:
        raise HTTPException(status_code=404, detail="Branch not found")
    if branch.kind == BranchKind.main:
        raise HTTPException(status_code=400, detail="The live plan has no branch changes to revert")
    if branch.status == BranchStatus.merged:
        # A merged branch cannot be reopened (reopen takes approved,
        # changes_requested or closed), so do not tell the user to.
        raise HTTPException(status_code=409, detail="Branch is merged, so its plan is read-only")
    if branch.status == BranchStatus.closed:
        raise HTTPException(
            status_code=409, detail="Branch is closed — reopen it before reverting changes"
        )
    return branch


async def base_payload_for(session: AsyncSession, branch: PlanBranch) -> dict[str, Any]:
    """Return the branch's base snapshot with defaults applied, or raise 409 if absent.

    Branches without a base snapshot cannot revert because main is a moving
    target. ``read_base`` fills column defaults so older snapshots do not write
    ``None`` into NOT NULL columns such as ``events.title``.
    """
    base = await read_base(session, branch)
    if base is None:
        raise HTTPException(
            status_code=409,
            detail=(
                "This branch has no base snapshot, so there is nothing to revert to. "
                "Recreate it from current main."
            ),
        )
    return base


def find_diff_entry(diff: PlanBranchDiff, data: BranchRevertRequest) -> PlanDiffEntry:
    """Find the single diff entry matching ``data``, or raise 404/409.

    Matches ``entity_id`` when provided so namesakes with separate entries stay
    distinguishable. Refuses with 409 if multiple entries match without an id.
    """
    matches = [
        entry
        for entry in diff.entries
        if entry.entity_type == data.entity_type
        and entry.name == data.name
        and entry.parent == data.parent
        and (data.entity_id is None or entry.entity_id == data.entity_id)
    ]
    if not matches:
        raise HTTPException(status_code=404, detail="That change is not in this branch's diff")
    if len(matches) > 1:
        raise HTTPException(
            status_code=409,
            detail=(
                f"More than one change on this branch is called '{data.name}'. "
                "Name the one to revert by its entity_id."
            ),
        )
    return matches[0]


def _base_item(
    base_payload: dict[str, Any],
    data: BranchRevertRequest,
    *,
    base_id: str | None = None,
    claimed: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Look up the single matching base snapshot entry for ``data``, or raise 409.

    Prefers an exact ``base_id`` match because events and relations can share
    names. Without ``base_id``, excludes ids in ``claimed`` (paired to other
    branch rows) and raises 409 if multiple candidates remain.
    """
    matches: list[dict[str, Any]]
    if data.entity_type == "event_type":
        matches = [
            item for item in base_payload.get("event_types", []) if item["name"] == data.name
        ]
    elif data.entity_type == "field_definition":
        matches = [
            fd
            for event_type in base_payload.get("event_types", [])
            if event_type["name"] == data.parent
            for fd in event_type.get("field_definitions", [])
            if fd["name"] == data.name
        ]
    elif data.entity_type == "event":
        matches = [
            item
            for item in base_payload.get("events", [])
            if item["name"] == data.name and item["event_type_name"] == data.parent
        ]
    elif data.entity_type == "variable":
        matches = [item for item in base_payload.get("variables", []) if item["name"] == data.name]
    elif data.entity_type == "meta_field":
        matches = [
            item for item in base_payload.get("meta_fields", []) if item["name"] == data.name
        ]
    else:
        matches = [
            item
            for item in base_payload.get("relations", [])
            if _relation_name(
                item["source_event_type_name"],
                item["source_field_name"],
                item["target_event_type_name"],
                item["target_field_name"],
            )
            == data.name
        ]
    if base_id is not None:
        by_id = [item for item in matches if str(item.get("id")) == base_id]
        if len(by_id) == 1:
            return by_id[0]
    if len(matches) > 1 and claimed:
        matches = [item for item in matches if str(item.get("id")) not in claimed]
    if not matches:
        raise HTTPException(
            status_code=409,
            detail="The base snapshot does not describe this entity, so it cannot be restored",
        )
    if len(matches) == 1:
        return matches[0]
    where = f" in {data.parent}" if data.parent else ""
    raise HTTPException(
        status_code=409,
        detail=(
            f"More than one {data.entity_type.replace('_', ' ')} in this branch's base snapshot "
            f"is called '{data.name}'{where}, so it is ambiguous which one this change belongs "
            "to. Undo it by hand instead."
        ),
    )


async def _doomed_event_ids(
    session: AsyncSession, entity_type: str, entity_ids: list[uuid.UUID]
) -> list[uuid.UUID]:
    """Return all event ids deleted directly or cascaded when deleting ``entity_ids``.

    ``EventType`` maps no ORM ``events`` relationship, so child events cascaded
    by the database are queried explicitly.
    """
    if entity_type == "event":
        return entity_ids
    doomed: list[uuid.UUID] = []
    if entity_type == "event_type":
        for chunk in chunked(entity_ids):
            doomed += (
                await session.execute(select(Event.id).where(Event.event_type_id.in_(chunk)))
            ).scalars()
    return doomed


async def _find_entity(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    data: BranchRevertRequest,
) -> Any:
    """The branch-side row the change lives on.

    By the entry's ``entity_id`` when the request carries one, for the two
    entity types whose name may be shared.
    """
    if data.entity_id is not None and data.entity_type in ("event", "relation"):
        return await _entity_by_id(session, project_id, branch_id, data)
    if data.entity_type == "relation":
        relations = (await session.execute(_relation_query(project_id, branch_id))).scalars()
        return _one([relation for relation in relations if _name_of(relation) == data.name], data)

    if data.entity_type == "event_type":
        query: Any = select(EventType).where(
            EventType.project_id == project_id,
            EventType.branch_id == branch_id,
            EventType.name == data.name,
        )
    elif data.entity_type == "field_definition":
        query = (
            select(FieldDefinition)
            .join(EventType, FieldDefinition.event_type_id == EventType.id)
            .where(
                EventType.project_id == project_id,
                EventType.branch_id == branch_id,
                EventType.name == data.parent,
                FieldDefinition.name == data.name,
            )
        )
    elif data.entity_type == "event":
        query = (
            select(Event)
            .join(EventType, Event.event_type_id == EventType.id)
            .where(
                Event.project_id == project_id,
                Event.branch_id == branch_id,
                Event.name == data.name,
                EventType.name == data.parent,
            )
            .options(*_EVENT_LOADS)
        )
    elif data.entity_type == "variable":
        query = select(Variable).where(
            Variable.project_id == project_id,
            Variable.branch_id == branch_id,
            Variable.name == data.name,
        )
    else:
        query = select(MetaFieldDefinition).where(
            MetaFieldDefinition.project_id == project_id,
            MetaFieldDefinition.branch_id == branch_id,
            MetaFieldDefinition.name == data.name,
        )

    return _one(list((await session.execute(query)).scalars().all()), data)


async def _entity_by_id(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    data: BranchRevertRequest,
) -> Any:
    """The branch's event or relation with the entry's ``entity_id``, or 404."""
    try:
        entity_id = uuid.UUID(str(data.entity_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Entity not found on this branch") from None
    query: Any
    if data.entity_type == "relation":
        query = _relation_query(project_id, branch_id).where(EventTypeRelation.id == entity_id)
    else:
        query = (
            select(Event)
            .where(
                Event.id == entity_id,
                Event.project_id == project_id,
                Event.branch_id == branch_id,
            )
            .options(*_EVENT_LOADS)
        )
    entity = (await session.execute(query)).scalar_one_or_none()
    if entity is None:
        raise HTTPException(status_code=404, detail="Entity not found on this branch")
    return entity


async def _origins_on_branch(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    data: BranchRevertRequest,
    *,
    exclude_id: uuid.UUID | None = None,
) -> frozenset[str]:
    """The base rows other branch rows under the entry's name already stand for.

    Only events and relations share names; for them these are the ``origin_id``
    of every branch row the diff pairs to a base row by id, which a revert
    looking for the base side of an entry by NAME has to leave out.
    """
    if data.entity_type == "event":
        rows = (
            await session.execute(
                select(Event.id, Event.origin_id)
                .join(EventType, Event.event_type_id == EventType.id)
                .where(
                    Event.project_id == project_id,
                    Event.branch_id == branch_id,
                    Event.name == data.name,
                    EventType.name == data.parent,
                    Event.origin_id.is_not(None),
                )
            )
        ).all()
        return frozenset(str(origin) for row_id, origin in rows if row_id != exclude_id)
    if data.entity_type == "relation":
        relations = (
            await session.execute(
                _relation_query(project_id, branch_id).where(
                    EventTypeRelation.origin_id.is_not(None)
                )
            )
        ).scalars()
        return frozenset(
            str(relation.origin_id)
            for relation in relations
            if relation.id != exclude_id and _name_of(relation) == data.name
        )
    return frozenset()


def _origin_of(base_item: dict[str, Any]) -> uuid.UUID | None:
    """Return the main row UUID recorded in ``base_item["id"]`` for ``origin_id``.

    ``origin_id`` is intentionally not a foreign key, so even if main deleted
    the row since cut, the rebuilt copy preserves the link for merge comparison.
    """
    try:
        return uuid.UUID(str(base_item.get("id")))
    except ValueError:
        return None


async def _restore_event_children(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    event: Event,
    base_item: dict[str, Any],
    field: str,
) -> None:
    """Rewrite one of an event's child collections from the base snapshot.

    Values reference their field / meta field by name. A name the branch has
    since deleted cannot be restored — the row it would hang off no longer
    exists — so the revert is refused rather than silently dropping the value.
    """
    if field == "field_values":
        fields_by_name = {
            fd.name: fd
            for fd in (
                (
                    await session.execute(
                        select(FieldDefinition).where(
                            FieldDefinition.event_type_id == event.event_type_id
                        )
                    )
                )
                .scalars()
                .all()
            )
        }
        base_values = base_item.get("field_values") or []
        missing = sorted(
            {v["field_name"] for v in base_values if v["field_name"] not in fields_by_name}
        )
        if missing:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Cannot restore values for field(s) {', '.join(missing)} — "
                    "they no longer exist on this branch. Revert the field change first."
                ),
            )
        await session.execute(delete(EventFieldValue).where(EventFieldValue.event_id == event.id))
        for value in base_values:
            session.add(
                EventFieldValue(
                    id=uuid.uuid4(),
                    event_id=event.id,
                    field_definition_id=fields_by_name[value["field_name"]].id,
                    value=value["value"],
                    is_authored=value.get("is_authored", False),
                )
            )
        return

    if field == "meta_values":
        meta_by_name = {
            mf.name: mf
            for mf in (
                (
                    await session.execute(
                        select(MetaFieldDefinition).where(
                            MetaFieldDefinition.project_id == project_id,
                            MetaFieldDefinition.branch_id == branch_id,
                        )
                    )
                )
                .scalars()
                .all()
            )
        }
        base_values = base_item.get("meta_values") or []
        missing = sorted(
            {v["meta_field_name"] for v in base_values if v["meta_field_name"] not in meta_by_name}
        )
        if missing:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Cannot restore meta value(s) for {', '.join(missing)} — "
                    "the meta field no longer exists on this branch."
                ),
            )
        await session.execute(delete(EventMetaValue).where(EventMetaValue.event_id == event.id))
        for value in base_values:
            session.add(
                EventMetaValue(
                    id=uuid.uuid4(),
                    event_id=event.id,
                    meta_field_definition_id=meta_by_name[value["meta_field_name"]].id,
                    value=value["value"],
                )
            )
        return

    await session.execute(delete(EventTag).where(EventTag.event_id == event.id))
    for tag in base_item.get("tags") or []:
        session.add(EventTag(id=uuid.uuid4(), event_id=event.id, name=tag))


async def _restore_variable_overrides(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    variable: Variable,
    base_item: dict[str, Any],
    base_payload: dict[str, Any],
) -> None:
    rows = (
        (
            await session.execute(
                select(Event, EventType.name)
                .join(EventType, Event.event_type_id == EventType.id)
                .where(Event.project_id == project_id, Event.branch_id == branch_id)
            )
        )
        .tuples()
        .all()
    )
    events_by_key: dict[tuple[str, str], list[Event]] = {}
    for event, et_name in rows:
        events_by_key.setdefault((et_name, event.name), []).append(event)
    base_events_by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for base_event in base_payload.get("events", []):
        base_events_by_key.setdefault(
            (base_event.get("event_type_name", ""), base_event.get("name", "")), []
        ).append(base_event)
    base_overrides = base_item.get("event_value_overrides") or []

    # Overrides are snapshotted by event name, which is not unique. Reject
    # ambiguous namesakes in base; on the branch, resolve via ``origin_id``
    # first and reject remaining ambiguous namesakes rather than guessing.
    def target(key: tuple[str, str]) -> Event | None | str:
        candidates = events_by_key.get(key, [])
        base_rows = base_events_by_key.get(key, [])
        if len(base_rows) > 1:
            return "base"
        if len(base_rows) == 1:
            origin = str(base_rows[0].get("id"))
            copies = [event for event in candidates if str(event.origin_id) == origin]
            if len(copies) == 1:
                return copies[0]
        if len(candidates) > 1:
            return "branch"
        return candidates[0] if candidates else None

    targets = {
        (o["event_type_name"], o["event_name"]): target((o["event_type_name"], o["event_name"]))
        for o in base_overrides
    }
    base_clashing = sorted(
        f"{key[0]}.{key[1]}" for key, found in targets.items() if found == "base"
    )
    if base_clashing:
        raise HTTPException(
            status_code=409,
            detail=(
                f"More than one event in this branch's base snapshot is called "
                f"{', '.join(base_clashing)}, so it is ambiguous which one the override "
                "belonged to. Set the overrides by hand instead."
            ),
        )
    clashing = sorted(f"{key[0]}.{key[1]}" for key, found in targets.items() if found == "branch")
    if clashing:
        raise HTTPException(
            status_code=409,
            detail=(
                f"More than one event on this branch is called {', '.join(clashing)}, so the "
                "override cannot be attached unambiguously. Rename one of them, then revert."
            ),
        )
    missing = sorted(f"{key[0]}.{key[1]}" for key, found in targets.items() if found is None)
    if missing:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Cannot restore overrides for {', '.join(missing)} — "
                "the event no longer exists on this branch."
            ),
        )
    await session.execute(
        delete(VariableEventValueOverride).where(
            VariableEventValueOverride.variable_id == variable.id,
            VariableEventValueOverride.branch_id == branch_id,
        )
    )
    for override in base_overrides:
        found = targets[(override["event_type_name"], override["event_name"])]
        assert isinstance(found, Event)
        session.add(
            VariableEventValueOverride(
                id=uuid.uuid4(),
                project_id=project_id,
                branch_id=branch_id,
                variable_id=variable.id,
                event_id=found.id,
                values=copy_override_values(override.get("values")),
                required=bool(override.get("required", False)),
            )
        )


async def _event_type_by_name(
    session: AsyncSession, project_id: uuid.UUID, branch_id: uuid.UUID, name: str
) -> EventType:
    event_type = (
        await session.execute(
            select(EventType).where(
                EventType.project_id == project_id,
                EventType.branch_id == branch_id,
                EventType.name == name,
            )
        )
    ).scalar_one_or_none()
    if event_type is None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Event type '{name}' does not exist on this branch. "
                "Restore it first, then restore what hangs off it."
            ),
        )
    return event_type


def _base_identity_count(
    base_payload: dict[str, Any], data: BranchRevertRequest, source_name: str
) -> int:
    """Count base-snapshot rows claiming ``source_name`` in this scope without extra queries.

    Scope is the event type for events, and the whole branch for variables.
    """
    if data.entity_type == "variable":
        base_variables: list[dict[str, Any]] = base_payload.get("variables", [])
        return sum(1 for item in base_variables if item.get("source_name") == source_name)
    return sum(
        1
        for item in base_payload.get("events", [])
        if item.get("source_name") == source_name and item.get("event_type_name") == data.parent
    )


async def _row_renamed_from(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    data: BranchRevertRequest,
    base_item: dict[str, Any],
    base_payload: dict[str, Any],
) -> Any | None:
    """Find the existing branch row that a removed base entry was renamed into, or None.

    Events match by ``origin_id`` first. ``source_name`` proves identity only because
    clients cannot set it. If the base repeats it, return None. If the branch does, raise 409.
    Do not use ``pair_renames`` here: it also depends on main, a revert only on the branch.
    """
    if data.entity_type == "event" and base_item.get("id") is not None:
        # The copy of this very base row, still on the branch under another
        # name: its origin id says so outright, scan identity or not.
        # Only a copy that lost its origin — or a base row
        # without one — goes on to the identity match below.
        try:
            base_row_id = uuid.UUID(str(base_item["id"]))
        except ValueError:
            base_row_id = None
        if base_row_id is not None:
            copy = await session.scalar(
                select(Event).where(
                    Event.project_id == project_id,
                    Event.branch_id == branch_id,
                    Event.origin_id == base_row_id,
                )
            )
            if copy is not None:
                return copy

    source_name = base_item.get("source_name")
    if not source_name:
        return None

    if data.entity_type not in ("variable", "event"):
        # No other entity kind carries a scan identity at all — the snapshot
        # records ``source_name`` on variables and events and nowhere else — so
        # for them a removal is always a removal.
        return None

    # Stored base snapshots may hold duplicate ``source_name`` entries even
    # though live tables enforce ``uq_variable_project_source_name`` and
    # ``uq_event_scan_identity``. Decline (return None) so plain rebuild
    # restores the missing row rather than renaming an unrelated surviving one.
    if _base_identity_count(base_payload, data, source_name) > 1:
        return None

    if data.entity_type == "variable":
        query: Any = select(Variable).where(
            Variable.project_id == project_id,
            Variable.branch_id == branch_id,
            Variable.source_name == source_name,
        )
    else:
        # Scoped to the event type, like the identity scope ``pair_renames``
        # uses: two events under different types may share a ``source_name``, and
        # only one under THIS type can be the row that moved.
        query = (
            select(Event)
            .join(EventType, Event.event_type_id == EventType.id)
            .where(
                Event.project_id == project_id,
                Event.branch_id == branch_id,
                Event.source_name == source_name,
                EventType.name == data.parent,
            )
        )

    rows = list((await session.execute(query)).scalars().all())
    if not rows:
        return None
    if len(rows) > 1:
        # Guard against multiple branch matches despite unique constraints on
        # ``source_name`` so we never rename an arbitrary sibling row.
        raise HTTPException(
            status_code=409,
            detail=(
                f"More than one event in '{data.parent}' on this branch carries the scan "
                f"identity '{source_name}', so it is ambiguous which one '{data.name}' was "
                "renamed into. Rename one of them by hand, then revert."
            ),
        )
    return rows[0]


async def recreate_from_snapshot(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    entity_type: str,
    item: dict[str, Any],
    payload: dict[str, Any],
    parent: str | None = None,
) -> Any:
    """Rebuild snapshot ``item`` on the branch and return the new ORM row.

    Recreates inline children (event values, tags, successor via
    ``_restore_successor``, variable overrides); separate diff entries (type
    fields, events) restore independently. Photos are skipped (keys redacted).
    """
    if entity_type == "event_type":
        event_type_row = EventType(
            id=uuid.uuid4(),
            project_id=project_id,
            branch_id=branch_id,
            **columns_from_snapshot("event_type", item),
        )
        session.add(event_type_row)
        return event_type_row

    if entity_type == "field_definition":
        event_type = await _event_type_by_name(session, project_id, branch_id, str(parent))
        field_row = FieldDefinition(
            id=uuid.uuid4(),
            event_type_id=event_type.id,
            **columns_from_snapshot("field_definition", item),
        )
        session.add(field_row)
        return field_row

    if entity_type == "event":
        event_type = await _event_type_by_name(
            session, project_id, branch_id, required_key(item, "event_type_name")
        )
        event = Event(
            id=uuid.uuid4(),
            project_id=project_id,
            branch_id=branch_id,
            event_type_id=event_type.id,
            **columns_from_snapshot("event", item),
            # Linked back to the main row it stands for, so the diff and the
            # merge pair the rebuilt row with that row again rather than with
            # whichever namesake the key finds.
            origin_id=_origin_of(item),
        )
        session.add(event)
        await session.flush()
        await _restore_successor(
            session,
            project_id,
            branch_id,
            event,
            item,
            payload,
            by_hand="Recreate the event by hand instead.",
        )
        for field in ("field_values", "meta_values", "tags"):
            await _restore_event_children(session, project_id, branch_id, event, item, field)
        return event

    if entity_type == "variable":
        variable = Variable(
            id=uuid.uuid4(),
            project_id=project_id,
            branch_id=branch_id,
            **columns_from_snapshot("variable", item),
        )
        session.add(variable)
        await session.flush()
        await _restore_variable_overrides(session, project_id, branch_id, variable, item, payload)
        return variable

    if entity_type == "meta_field":
        meta_row = MetaFieldDefinition(
            id=uuid.uuid4(),
            project_id=project_id,
            branch_id=branch_id,
            **columns_from_snapshot("meta_field", item),
        )
        session.add(meta_row)
        return meta_row

    source_et = await _event_type_by_name(
        session, project_id, branch_id, required_key(item, "source_event_type_name")
    )
    target_et = await _event_type_by_name(
        session, project_id, branch_id, required_key(item, "target_event_type_name")
    )
    fields = (
        (
            await session.execute(
                select(FieldDefinition).where(
                    FieldDefinition.event_type_id.in_([source_et.id, target_et.id])
                )
            )
        )
        .scalars()
        .all()
    )
    field_by_key = {(fd.event_type_id, fd.name): fd for fd in fields}
    source_field = field_by_key.get((source_et.id, required_key(item, "source_field_name")))
    target_field = field_by_key.get((target_et.id, required_key(item, "target_field_name")))
    if source_field is None or target_field is None:
        raise HTTPException(
            status_code=409,
            detail=(
                "The fields this relation joins no longer exist on this branch. Restore them first."
            ),
        )
    relation = EventTypeRelation(
        id=uuid.uuid4(),
        project_id=project_id,
        branch_id=branch_id,
        source_event_type_id=source_et.id,
        target_event_type_id=target_et.id,
        source_field_id=source_field.id,
        target_field_id=target_field.id,
        **columns_from_snapshot("relation", item),
        origin_id=_origin_of(item),
    )
    session.add(relation)
    return relation


async def _write_field(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    entity_type: str,
    entity: Any,
    item: dict[str, Any],
    payload: dict[str, Any],
    field: str,
) -> None:
    columns = COLUMNS[entity_type]
    if entity_type == "variable" and field in ("variable_type", "json_schema"):
        # One type in two columns: writing either half writes both, since the
        # snapshot's pair agreed and a mixed pair need not. "Update from main"
        # reaches this through ``variable_type``, the key its three-way
        # comparison folds the schema into.
        for name in ("variable_type", "json_schema"):
            setattr(entity, name, value_from_snapshot(columns[name], item))
        return
    if field in columns:
        setattr(entity, field, value_from_snapshot(columns[field], item))
        return

    if entity_type == "event":
        # Events are keyed by (event_type_name, name), so type moves never
        # appear as a changed field.
        if field == "superseded_by":
            await _restore_successor(
                session,
                project_id,
                branch_id,
                entity,
                item,
                payload,
                by_hand="Set the successor by hand, then revert the rest.",
            )
            return
        if field in ("field_values", "meta_values", "tags"):
            await _restore_event_children(session, project_id, branch_id, entity, item, field)
            return

    if entity_type == "variable" and field == "event_value_overrides":
        await _restore_variable_overrides(session, project_id, branch_id, entity, item, payload)
        return

    # Photos are the known gap: their bytes live in object storage, so putting a
    # deleted one back is not a plan-snapshot write.
    raise HTTPException(status_code=400, detail=f"Reverting '{field}' is not supported")


async def write_snapshot_fields(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    entity_type: str,
    entity: Any,
    item: dict[str, Any],
    payload: dict[str, Any],
    fields: Iterable[str],
) -> None:
    """Write ``fields`` of snapshot ``item`` onto the branch row ``entity``.

    ``payload`` is the snapshot ``item`` comes from, read for the lookups a
    field needs (a successor's key, an override's event). Photos are refused:
    their storage keys are redacted from a snapshot.
    """
    for field in fields:
        await _write_field(
            session, project_id, branch_id, entity_type, entity, item, payload, field
        )


async def apply_revert_entry(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    data: BranchRevertRequest,
    entry: PlanDiffEntry,
    base_payload: dict[str, Any],
) -> None:
    """Make the one change the revert asks for, and commit nothing.

    Split out of ``revert_change`` so all three arms share a single answer for a
    write the database refuses — see the handler there.
    """
    if entry.kind == "removed":
        if data.field is not None:
            raise HTTPException(
                status_code=400,
                detail=(
                    "This entity was deleted on the branch, so its fields cannot be reverted "
                    "one by one. Revert the whole entity to bring it back."
                ),
            )
        base_item = _base_item(
            base_payload,
            data,
            base_id=data.entity_id,
            claimed=await _origins_on_branch(session, project_id, branch_id, data),
        )
        # A removal that is really the old half of a rename puts the name back on
        # the row that moved; rebuilding it from the snapshot would duplicate a
        # row the branch still has. Every other field the branch
        # edited on that row stays, and surfaces as its own ``changed`` entry
        # once the name no longer hides it.
        renamed = await _row_renamed_from(
            session, project_id, branch_id, data, base_item, base_payload
        )
        if renamed is not None:
            if data.entity_type == "variable":
                # Rewrite ``${token}`` references back to the base name before
                # renaming so field and meta values do not dangle on the branch.
                # Only variables use ``${token}`` syntax.
                await rewrite_variable_token_references(
                    session,
                    project_id=project_id,
                    branch_id=branch_id,
                    old_name=renamed.name,
                    new_name=data.name,
                )
            renamed.name = data.name
            return
        await recreate_from_snapshot(
            session,
            project_id=project_id,
            branch_id=branch_id,
            entity_type=data.entity_type,
            item=base_item,
            payload=base_payload,
            parent=data.parent,
        )
        return

    if entry.kind == "added":
        if data.field is not None:
            raise HTTPException(
                status_code=400,
                detail=(
                    "This entity was added on the branch, so its fields have no base value. "
                    "Revert the whole entity instead."
                ),
            )
        entity = await _find_entity(session, project_id, branch_id, data)
        await delete_branch_entities(
            session, project_id=project_id, entity_type=data.entity_type, entities=[entity]
        )
        return

    changed_fields = [change.field for change in entry.field_changes]
    if data.field is not None and data.field not in changed_fields:
        raise HTTPException(status_code=404, detail=f"'{data.field}' did not change on this branch")
    fields = [data.field] if data.field is not None else changed_fields

    entity = await _find_entity(session, project_id, branch_id, data)
    origin_id = getattr(entity, "origin_id", None)
    base_item = _base_item(
        base_payload,
        data,
        base_id=str(origin_id) if origin_id is not None else None,
        claimed=await _origins_on_branch(
            session, project_id, branch_id, data, exclude_id=entity.id
        ),
    )
    await write_snapshot_fields(
        session,
        project_id=project_id,
        branch_id=branch_id,
        entity_type=data.entity_type,
        entity=entity,
        item=base_item,
        payload=base_payload,
        fields=fields,
    )


async def revert_change(
    session: AsyncSession,
    slug: str,
    branch_id: uuid.UUID,
    data: BranchRevertRequest,
) -> PlanBranchDiff:
    """Undo one entry of a branch's diff — the whole entity, or one field of it.

    Returns the branch's diff after the revert, so the caller renders the result
    without a second round-trip.
    """
    project = await resolve_project(session, slug)
    branch = await _load_branch(session, project, branch_id)
    # Capture ``project_id`` before writing: rollback on IntegrityError expires
    # ORM attributes, so reading ``project.id`` in the except block would fail
    # with MissingGreenlet.
    project_id = project.id
    base_payload = await base_payload_for(session, branch)

    diff = await plan_branch_service.diff_branch(session, slug, branch_id)
    entry = find_diff_entry(diff, data)

    try:
        await apply_revert_entry(session, project_id, branch_id, data, entry, base_payload)
        await session.commit()
    except IntegrityError as exc:
        # Translate concurrent or unmodelled unique constraint violations to
        # 409, logging constraint details without exposing schema names.
        await session.rollback()
        # Plain locals only — see the note above the try.
        logger.exception(
            "Revert of %s '%s' on branch %s was rejected by a database constraint",
            data.entity_type,
            data.name,
            branch_id,
        )
        raise HTTPException(
            status_code=409,
            detail=(
                f"Reverting '{data.name}' would leave two rows on this branch with the same "
                "name or the same scan identity. Reload the branch diff and try again — if it "
                "persists, rename the clashing entity first."
            ),
        ) from exc
    return await plan_branch_service.diff_branch(session, slug, branch_id)


async def _restore_successor(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    event: Event,
    base_item: dict[str, Any],
    base_payload: dict[str, Any],
    *,
    by_hand: str,
) -> None:
    """Resolve ``base_item["superseded_by"]`` (``"<type>.<name>"``) on this branch.

    Raises 409 if the dotted key is ambiguous in the base snapshot or on the
    branch, appending ``by_hand`` to the base-side detail. Clears the pointer
    when the successor no longer exists on this branch.
    """
    dotted = base_item.get("superseded_by")
    if dotted and _base_successor_count(base_payload, base_item, dotted) > 1:
        raise HTTPException(
            status_code=409,
            detail=(
                f"More than one event in this branch's base snapshot answers to "
                f"'{dotted}', so it is ambiguous which one it named as the successor. "
                f"{by_hand}"
            ),
        )
    event.superseded_by_event_id = await _event_id_by_dotted_key(
        session, project_id, branch_id, dotted, exclude_event_id=event.id
    )


def _base_successor_count(
    base_payload: dict[str, Any], base_item: dict[str, Any], dotted: str
) -> int:
    """Count base-snapshot events spelling ``dotted``, excluding ``base_item`` itself.

    Prevents silently pointing at a namesake or another dot-seam collision when
    the original successor was deleted. Excludes the reverted event itself
    because ``_resolve_successor`` forbids self-supersession.
    """
    own_key = (base_item.get("event_type_name"), base_item.get("name"))
    return sum(
        1
        for item in base_payload.get("events", [])
        if f"{item.get('event_type_name', '')}.{item.get('name', '')}" == dotted
        and (item.get("event_type_name"), item.get("name")) != own_key
    )


async def _event_id_by_dotted_key(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    dotted: str | None,
    *,
    exclude_event_id: uuid.UUID,
) -> uuid.UUID | None:
    """Resolve ``"<event_type_name>.<name>"`` to a branch event id, or None if missing.

    Tries every dot as the split boundary because both names may contain dots.
    Excludes ``exclude_event_id`` since an event cannot supersede itself. Raises
    409 if multiple branch events match; returns None if none exist.
    """
    if not dotted or "." not in dotted:
        return None
    spellings = [
        and_(EventType.name == dotted[:seam], Event.name == dotted[seam + 1 :])
        for seam, char in enumerate(dotted)
        if char == "."
    ]
    matches = list(
        (
            await session.execute(
                select(Event.id)
                .join(EventType, EventType.id == Event.event_type_id)
                .where(
                    Event.project_id == project_id,
                    Event.branch_id == branch_id,
                    Event.id != exclude_event_id,
                    or_(*spellings),
                )
            )
        )
        .scalars()
        .all()
    )
    if len(matches) > 1:
        raise HTTPException(
            status_code=409,
            detail=(
                f"More than one event on this branch answers to '{dotted}', so it is "
                "ambiguous which one the base snapshot named as the successor. "
                "Rename one of them, then revert."
            ),
        )
    return matches[0] if matches else None


async def row_renamed_from(
    session: AsyncSession,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    data: BranchRevertRequest,
    base_payload: dict[str, Any],
) -> Any | None:
    """The branch row a ``removed`` entry was renamed into, or None.

    The revert's own branch-only rule (``_row_renamed_from``), with the base
    row found the way reverting the removal finds it.
    """
    base_item = _base_item(
        base_payload,
        data,
        base_id=data.entity_id,
        claimed=await _origins_on_branch(session, project_id, branch_id, data),
    )
    return await _row_renamed_from(session, project_id, branch_id, data, base_item, base_payload)


async def delete_branch_entities(
    session: AsyncSession, *, project_id: uuid.UUID, entity_type: str, entities: Sequence[Any]
) -> None:
    """Delete branch rows of one type the way reverting their addition deletes them.

    No row survives to re-point at, so the references to them, and to the events
    an event type takes through the database cascade, are dropped. The events'
    discussion is not plan content: it is handed to the main twins first.
    """
    entity_ids = [entity.id for entity in entities]
    doomed_event_ids = await _doomed_event_ids(session, entity_type, entity_ids)
    await drop_dangling_event_references(session, project_id=project_id, event_ids=doomed_event_ids)
    if entity_type == "event_type":
        await drop_dangling_event_type_references(
            session, project_id=project_id, event_type_ids=entity_ids
        )
    await rescue_branch_event_threads(session, project_id=project_id, event_ids=doomed_event_ids)
    for entity in entities:
        await session.delete(entity)
