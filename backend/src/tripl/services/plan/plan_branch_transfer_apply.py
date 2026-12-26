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
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.event import Event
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
    """Writes source items onto the target branch.

    * ``create`` refuses where the default writer would silently skip (a
      parent the target lacks) or drop (a value whose definition it lacks).
    * ``origin_of`` gives a new event or relation the MAIN origin of the source
      row — None for one the source itself added — never the source row's id,
      which main never held and a merge would read as main having deleted it. The
      item keeps the source id: ``copy_photos``, ``write_successor`` and
      ``write_overrides`` read the source rows by it.
    * ``branch_events_for`` maps source event ids to the target's rows: the
      one this transfer created, else the target copy of the same main row.
    """

    def __init__(
        self,
        session: AsyncSession,
        project_id: uuid.UUID,
        target_branch_id: uuid.UUID,
        source_payload: dict[str, Any],
        *,
        source_branch_id: uuid.UUID,
        target_origins_complete: bool,
        source_origins_complete: bool,
        target_name: str,
    ) -> None:
        super().__init__(
            session, project_id, target_branch_id, source_payload, target_origins_complete
        )
        self.source_branch_id = source_branch_id
        self.source_origins_complete = source_origins_complete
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
        """The default fitting, refusing instead of dropping while an event is created.

        Only then: every event write runs through here, whatever keys it
        carries, and a write of a description must not fail over a value it
        never writes. A value write the target cannot hold was refused while
        planning (``plan_branch_transfer_deps._missing_parents``).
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
        self, main_event_ids: Iterable[uuid.UUID], *, skip_ambiguous: bool = False
    ) -> dict[uuid.UUID, uuid.UUID]:
        """The target's rows for the SOURCE events ``main_event_ids``.

        The parameter keeps the default writer's name; here these are source
        rows' ids. The row this transfer created for it; else the target copy
        of the main row the source row stands for, by ``origin_id``; by name,
        among target rows no origin claims, when either branch predates origin
        ids or the source row is one the source added (an equal copy the
        target already held, which the transfer skipped). Never a refusal,
        whatever ``skip_ambiguous`` says: a reference that cannot be placed is
        left out, as the target would leave out one into a row it does not hold.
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
            elif not held and not (
                origin_id is not None and self.origins_complete and self.source_origins_complete
            ):
                by_name.add(source_id)
        for source_id, rows in (await self.unclaimed_namesakes(by_name)).items():
            if len(rows) == 1:
                found[source_id] = rows[0]
        return found
