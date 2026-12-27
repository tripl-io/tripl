"""What a merge writes onto main: the branch's side of every change, as ``Op``s.

The rows are lined up by ``build_slots``, as "Update from main" lines them up,
and the ops are played by the same writer. The rule per slot is the merge's
own: only what the BRANCH changed from the base is written, whole, and main's
side stands everywhere else. Divergent edits do not reach here: the merge
refuses them, or settles them on the branch first.

Pure: snapshot dicts in, ops out.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from tripl.models.event import EventStatus, event_status_rank
from tripl.services.plan.plan_branch_renames import pair_renames
from tripl.services.plan.plan_branch_three_way_model import (
    _VALUE_FIELDS,
    ENTITY_TYPES,
    Op,
    Slot,
    _canonical_list,
    _value,
    entity_key,
    fields_of,
    main_keeps,
)
from tripl.services.plan.plan_branch_three_way_refs import retoken_values
from tripl.services.plan.plan_branch_three_way_slots import build_slots

Snapshot = Mapping[str, Any]


@dataclass
class Landing:
    """The writes of one merge and the slots, by entity type, they were read from."""

    ops: list[Op] = field(default_factory=list)
    slots: dict[str, list[Slot]] = field(default_factory=dict)

    @property
    def placed(self) -> dict[str, str]:
        """The branch's events that are a row of main already: branch id to main's."""
        return {
            slot.branch["id"]: slot.main["id"]
            for slot in self.slots["event"]
            if slot.branch is not None and slot.main is not None
        }


def plan_merge(
    base: Snapshot, main: Snapshot, branch: Snapshot, *, origins_complete: bool
) -> Landing:
    """The ops that carry the branch onto main.

    In a write ``Op.branch`` is main's row, the one written to, and ``Op.main``
    the branch's item it takes the fields from. A row main deleted after the
    cut stays deleted. Values are compared and land naming each variable as main
    will hold it. The writer moves main's own tokens along with a renamed
    variable, so only a value that names another variable is the branch's edit:
    one spelled as in the base can name a new variable under the old name.
    """
    landing = Landing()
    # Variables come before events in ``ENTITY_TYPES``.
    final_names = _FinalNames()

    def item(row: dict[str, Any]) -> dict[str, Any]:
        """The branch's row as it lands."""
        return _retokened(row, final_names.branch) if entity_type == "event" else row

    for entity_type in ENTITY_TYPES:
        slots = build_slots(
            entity_type,
            base,
            main,
            branch,
            origins_complete=origins_complete,
            blockers=[],
            last_namesake=True,
        )
        if entity_type == "event":
            slots = _pair_by_identity(slots, main)
        landing.slots[entity_type] = slots
        for slot in slots:
            if slot.branch is None:
                if slot.base is not None and slot.main is not None:
                    landing.ops.append(Op("delete", entity_type, branch=slot.main))
            elif slot.main is None:
                if slot.base is None:
                    landing.ops.append(Op("create", entity_type, main=item(slot.branch)))
            else:
                base_item = slot.base
                if entity_type == "event" and base_item is not None:
                    base_item = _retokened(base_item, final_names.base)
                fields = _landing_fields(entity_type, base_item, slot.main, item(slot.branch))
                if fields:
                    landing.ops.append(
                        Op(
                            "write",
                            entity_type,
                            branch=slot.main,
                            main=item(slot.branch),
                            fields=fields,
                        )
                    )
        if entity_type == "variable":
            final_names = _final_names(slots, branch, landing.ops)
    return landing


@dataclass(frozen=True)
class _FinalNames:
    """The name main ends up holding a variable by, where one side spells it otherwise."""

    base: dict[str, str] = field(default_factory=dict)
    branch: dict[str, str] = field(default_factory=dict)


def _final_names(slots: Sequence[Slot], branch: Snapshot, ops: Sequence[Op]) -> _FinalNames:
    """A token the branch holds no variable for still names the base's variable of that name."""
    renamed = {
        op.branch["id"]
        for op in ops
        if op.entity_type == "variable" and op.branch is not None and "name" in op.fields
    }
    names = _FinalNames()
    for slot in slots:
        if slot.main is None or slot.branch is None:
            continue
        final = str((slot.branch if slot.main["id"] in renamed else slot.main)["name"])
        for side, side_names in ((slot.base, names.base), (slot.branch, names.branch)):
            if side is not None and side["name"] != final:
                side_names[str(side["name"])] = final
    held = {str(variable["name"]) for variable in branch.get("variables", [])}
    for name, final in names.base.items():
        if name not in held:
            names.branch[name] = final
    return names


def _retokened(event: dict[str, Any], names: Mapping[str, str]) -> dict[str, Any]:
    if not names:
        return event
    return event | {f: retoken_values(event.get(f) or [], names) for f in _VALUE_FIELDS}


def merged_status(base: Snapshot | None, main: Snapshot, branch: Snapshot) -> tuple[str, bool]:
    """An event's status on main after the merge, and whether the branch's was dropped.

    A status only moves forward, and a merge never archives main's event.
    """
    ours, theirs = str(main["status"]), str(branch["status"])
    if theirs == ours or (base is not None and theirs == base.get("status")):
        return ours, False
    status = EventStatus(theirs)
    if status == EventStatus.archived or event_status_rank(status) < event_status_rank(
        EventStatus(ours)
    ):
        return ours, True
    return theirs, False


def _landing_fields(
    entity_type: str, base: Snapshot | None, main: Snapshot, branch: Snapshot
) -> tuple[str, ...]:
    """The fields of a matched row the branch's value lands in."""

    def lands(name: str) -> bool:
        if name == "name":
            return base is not None and branch["name"] != base["name"] == main["name"]
        if name == "status":
            return bool(merged_status(base, main, branch)[0] != main["status"])
        if main_keeps(name, base, main.get(name)):
            return False
        if base is None:
            return True
        if name == "photos":
            # Raw: the branch's comments land with a photo, though not plan content.
            return bool(branch.get(name) != base.get(name))
        if name in _VALUE_FIELDS:
            # Unordered: a rename moves a value among those of a repeated meta field.
            return _canonical_list(branch.get(name) or []) != _canonical_list(base.get(name) or [])
        return bool(_value(branch, name) != _value(base, name))

    return tuple(name for name in fields_of(entity_type) if lands(name))


def _pair_by_identity(slots: list[Slot], main: Snapshot) -> list[Slot]:
    """Join a removed event and an added one that share a scan identity.

    A rename on a copy without an origin id is otherwise a deletion beside a
    creation, which would cost main's row everything that hangs off its id.
    """

    def by_key(rows: Sequence[tuple[Snapshot, Slot]]) -> dict[tuple[str, ...], Slot]:
        counts = Counter(entity_key("event", item) for item, _ in rows)
        return {key: slot for item, slot in rows if counts[key := entity_key("event", item)] == 1}

    removed = by_key([(s.base, s) for s in slots if s.base is not None and s.branch is None])
    added = by_key(
        [(s.branch, s) for s in slots if s.branch is not None and s.base is None and s.main is None]
    )
    if not removed or not added:
        return slots
    held = Counter(entity_key("event", event) for event in main.get("events", []))
    renames = pair_renames(
        {key: (slot.base or {}).get("source_name") for key, slot in removed.items()},
        {
            key: event.get("source_name")
            for event in main.get("events", [])
            if held[key := entity_key("event", event)] == 1
        },
        {key: (slot.branch or {}).get("source_name") for key, slot in added.items()},
    )
    for old_key, new_key in renames.items():
        removed[old_key].branch = added[new_key].branch
    joined = {id(added[new_key]) for new_key in renames.values()}
    return [slot for slot in slots if id(slot) not in joined]


def takes_deleted_identity(ops: Sequence[Op]) -> bool:
    """Whether a row takes a name or scan identity of a row the same merge deletes.

    Main's rows keep their history by identity, so landing it would leave the
    deleted row's name or scan data on the kept one. Which of the two the
    branch meant is for its author to say, by renaming.
    """

    def source(op: Op, item: Snapshot) -> tuple[Any, ...]:
        return (op.entity_type, item.get("event_type_name"), item.get("source_name"))

    sources: set[tuple[Any, ...]] = set()
    names: set[Any] = set()
    for op in ops:
        if op.kind != "delete" or op.branch is None:
            continue
        if op.entity_type in ("event", "variable") and op.branch.get("source_name"):
            sources.add(source(op, op.branch))
        elif op.entity_type == "variable":
            names.add(op.branch["name"])
    for op in ops:
        if op.main is None or op.kind == "delete":
            continue
        moves_source = op.kind == "create" or "source_name" in op.fields
        if moves_source and source(op, op.main) in sources:
            return True
        if op.entity_type == "variable" and "name" in op.fields and op.main["name"] in names:
            return True
    return False
