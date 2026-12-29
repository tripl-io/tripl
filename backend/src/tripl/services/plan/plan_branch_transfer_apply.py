"""The "Update from main" writer, pointed at another branch's rows.

``plan_branch_update_apply.apply_update_plan`` writes items of MAIN's snapshot
onto a branch, and reads main's own rows by the items' ids where the snapshot
spells a reference by name (a successor, an override, a value context). A
transfer hands it items of the SOURCE branch instead, so every such id is a
source row's, which the default writer would look up among main's copies and
never find. ``_TransferApplier`` answers those lookups for the source, and
stamps each row it creates with the main row the source row stands for.

Nothing here commits, like the writer it extends.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.services.plan.plan_branch_three_way_model import Op
from tripl.services.plan.plan_branch_update_apply import _Applier


class _TransferRefusal(Exception):
    """A write the planner should have refused, caught by the writer itself.

    Carries one ``BranchTransferConflict``-shaped dict; the service rolls the
    transaction back and answers it as a ``transfer_conflicts`` 409.
    """

    def __init__(self, conflict: dict[str, Any]) -> None:
        super().__init__(conflict["message"])
        self.conflict = conflict


def _refusal(op: Op, message: str, *, field: str | None = None) -> _TransferRefusal:
    item = op.main or op.branch or {}
    name = str(item.get("name", ""))
    parent: str | None = None
    if op.entity_type == "field_definition":
        parent = str(item.get("_et", ""))
    elif op.entity_type == "event":
        parent = str(item.get("event_type_name", ""))
    elif op.entity_type == "relation":
        name = (
            f"{item.get('source_event_type_name')}.{item.get('source_field_name')}"
            f" → {item.get('target_event_type_name')}.{item.get('target_field_name')}"
        )
    return _TransferRefusal(
        {
            "entity_type": op.entity_type,
            "name": name,
            "parent": parent,
            "field": field,
            "reason": "target_missing",
            "message": message,
        }
    )


class _TransferApplier(_Applier):
    """Write source-branch items onto the target branch.

    Refuses missing parents or definitions on create instead of skipping or
    dropping. Sets ``origin_id`` to the source row's main origin, never the source
    row's id: a merge would read that as a row main deleted.
    """

    def __init__(
        self,
        session: AsyncSession,
        project_id: uuid.UUID,
        target_branch_id: uuid.UUID,
        source_payload: dict[str, Any],
        *,
        source_branch_id: uuid.UUID,
        target_name: str,
    ) -> None:
        super().__init__(session, project_id, target_branch_id, source_payload)
        self.source_branch_id = source_branch_id
        self.target_name = target_name
        self.created: dict[uuid.UUID, Event] = {}
        self._creating: Op | None = None

    async def create(self, op: Op) -> Any:
        self._creating = op
        try:
            row = await super().create(op)
        finally:
            self._creating = None
        if row is None:
            raise _refusal(
                op,
                f"What '{(op.main or {}).get('name')}' hangs off is not on '{self.target_name}'. "
                "Add it there first, or include the change that adds it.",
            )
        if op.entity_type == "event" and op.main is not None:
            self.created[uuid.UUID(str(op.main["id"]))] = row
        return row

    def origin_of(self, item: dict[str, Any]) -> uuid.UUID | None:
        origin = item.get("origin_id")
        return uuid.UUID(str(origin)) if origin else None

    async def fit_values(self, item: dict[str, Any], event_type_name: str) -> dict[str, Any]:
        """Fit event values to target definitions, raising ``_TransferRefusal`` during create.

        Only refuses while creating an event, so a description edit does not fail
        over values it does not write. Any other write drops such values silently:
        the planner must refuse them (``plan_branch_transfer_deps._missing_parents``).
        """
        fitted = await super().fit_values(item, event_type_name)
        if self._creating is None:
            return fitted
        dropped = sorted(
            {
                str(value.get("field_name"))
                for value in item.get("field_values") or []
                if value not in fitted["field_values"]
            }
            | {
                str(value.get("meta_field_name"))
                for value in item.get("meta_values") or []
                if value not in fitted["meta_values"]
            }
        )
        if dropped:
            raise _refusal(
                self._creating,
                f"'{item.get('name')}' has values for {', '.join(dropped)}, which "
                f"'{self.target_name}' does not define.",
                field=dropped[0],
            )
        return fitted

    async def branch_events_for(
        self, main_event_ids: Iterable[uuid.UUID]
    ) -> dict[uuid.UUID, uuid.UUID]:
        """Map source event ids (named ``main_event_ids`` per base signature) to target event ids.

        Checks rows created by this transfer first, then target copies with the source
        row's ``origin_id``. For branch-new source rows (no ``origin_id``), falls back
        to a unique unclaimed namesake on the target. Omits unplaceable ids.
        """
        wanted = set(main_event_ids)
        found = {key: self.created[key].id for key in wanted & self.created.keys()}
        rest = wanted - found.keys()
        if not rest:
            return found
        origins: dict[uuid.UUID, uuid.UUID | None] = {
            source_id: origin_id
            for source_id, origin_id in (
                await self.session.execute(
                    select(Event.id, Event.origin_id).where(
                        Event.id.in_(rest), Event.branch_id == self.source_branch_id
                    )
                )
            ).all()
        }
        copies = await self.copies_by_origin({o for o in origins.values() if o is not None})
        by_name: set[uuid.UUID] = set()
        for source_id, origin_id in origins.items():
            held = copies.get(origin_id, []) if origin_id is not None else []
            if len(held) == 1:
                found[source_id] = held[0]
            elif origin_id is None:
                by_name.add(source_id)
        for source_id, rows in (await self.unclaimed_namesakes(by_name)).items():
            if len(rows) == 1:
                found[source_id] = rows[0]
        return found

    async def unclaimed_namesakes(
        self, event_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, list[uuid.UUID]]:
        """Target events without an origin that share type and name with each source event."""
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
