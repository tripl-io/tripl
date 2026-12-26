"""One event as main will hold it after the merge: a pure projection, no I/O.

A reviewer reads a branch as field-level rows — the event's own attributes in
its row, its properties in the variables' ``event_value_overrides`` rows — and
"Show full event" shows the branch copy, which is stale once main has moved.
This puts the pieces back together the way the merge would.

* **Whether it merges** is the merge's own gate (the plan's open conflict rows
  and ``merge_refusals``), passed in as ``blocking``. Nothing here decides a
  conflict on its own; the per-key ``conflicting_fields`` only says WHICH keys
  of a gated event clash.
* **What it merges to** is the merge's own ops (``plan_merge``) played onto
  main's snapshot (``apply_ops``), and the rows are the slots those ops were
  planned from.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple

from tripl.models.event import EventStatus
from tripl.schemas.plan_branch import (
    MergedEventPreview,
    MergedProperty,
    MergedPropertyValue,
    MergedState,
    MergedValue,
)
from tripl.services._plan_branch_landing import merged_status, plan_merge
from tripl.services._plan_branch_three_way_apply import apply_ops
from tripl.services._plan_branch_three_way_model import Slot, conflict_name
from tripl.services.plan_branch_conflicts import (
    _decided_keys,
    comparable_field,
    conflicting_fields,
)
from tripl.services.plan_entity_columns import CONFLICT_KEYS

Snapshot = dict[str, Any]
EventKey = tuple[str, str]
Outcome = Literal["added", "changed", "unchanged", "removed", "skipped"]

# The attributes shown, in the order the event page shows them. ``order`` and
# ``photos`` are applied by the merge but not shown: notes name them when they
# change or clash, so a blocked event never looks clean.
_SHOWN_ATTRIBUTES = (
    "title",
    "description",
    "status",
    "source_name",
    "owner_id",
    "reviewed",
    "sunset_at",
    "superseded_by",
    "metric_breakdown_columns",
    "required_presence_threshold",
)
_VARIABLE_ATTRIBUTES = ("variable_type", "json_schema", "allowed_values", "description")
# A gated variable's clash on one of these keys changes what the event's
# property holds; a clash on any other key (its description, say) leaves the
# property as projected and marks only the variable.
_PROPERTY_KEYS = frozenset({"event_value_overrides", "allowed_values", "variable_type"})


class EventNotFound(LookupError):
    """No side of the merge holds the event asked for."""


class AmbiguousEvent(LookupError):
    """The event is one of several namesakes the merge cannot tell apart."""


@dataclass(frozen=True)
class EventTarget:
    """The event to project: by any side's id, or by ``(type, name)``."""

    id: str | None = None
    key: EventKey | None = None


class MergedEventProjection(NamedTuple):
    preview: MergedEventPreview
    # The rows of ``blocking`` this event accounts for, for the branch-wide
    # "N other conflicts" count.
    matched_blocking: list[dict[str, Any]]


def _event_key(event: Snapshot) -> EventKey:
    return (event["event_type_name"], event["name"])


def _sides_of(slot: Slot) -> list[Snapshot]:
    """The sides that hold the entity, in the order one speaks for it."""
    return [side for side in (slot.branch, slot.main, slot.base) if side is not None]


def _unplaced(rows: list[Snapshot], slots: list[Slot], side: str) -> list[Snapshot]:
    placed = {id(getattr(slot, side)) for slot in slots}
    return [row for row in rows if id(row) not in placed]


def _resolve(
    slots: list[Slot], base: Snapshot, main: Snapshot, branch: Snapshot, target: EventTarget
) -> Slot:
    """The slot of ``target``. A base or branch row in no slot is a namesake nothing places."""
    # The merge leaves main's own row alone under a name it cannot place.
    slots = slots + [
        Slot("event", None, main=row) for row in _unplaced(main.get("events", []), slots, "main")
    ]

    def match(side: Snapshot | None) -> bool:
        if side is None:
            return False
        return str(side.get("id")) == target.id if target.id else _event_key(side) == target.key

    if any(match(row) for row in _unplaced(branch.get("events", []), slots, "branch")):
        raise AmbiguousEvent(
            "This event is one of several with the same type and name, and the "
            "merge cannot tell which main event it lands on. Rename one of them "
            "to see it as merged."
        )
    lost_base = [row for row in _unplaced(base.get("events", []), slots, "base") if match(row)]
    for side in ("branch", "base", "main"):
        hits = [slot for slot in slots if match(getattr(slot, side))]
        lost = lost_base if side == "base" else []
        if len(hits) + len(lost) > 1:
            raise AmbiguousEvent(
                "Several events share this type and name, so this view cannot tell "
                "them apart. Open it from the event's own row in the diff."
            )
        if lost:
            raise AmbiguousEvent(
                "This event is one of several with the same type and name on a "
                "branch opened before origin ids, and the merge leaves it as it "
                "is on main without telling which copy is which."
            )
        if hits:
            return hits[0]
    raise EventNotFound("Event not found on this branch, its base or main")


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _state(value: Any, previous: Any) -> MergedState:
    if value == previous:
        return "unchanged"
    if _empty(previous):
        return "added"
    if _empty(value):
        return "removed"
    return "changed"


def _main_moved(
    key: str,
    base_event: Snapshot | None,
    main_event: Snapshot | None,
    branch_event: Snapshot | None,
) -> bool:
    if base_event is None or main_event is None or branch_event is None:
        return False
    return main_event.get(key) != base_event.get(key) and branch_event.get(key) == base_event.get(
        key
    )


# --- collections ---------------------------------------------------------


def _members(key: str, value: Any) -> dict[str, Any]:
    """A collection-valued key as ``member -> value``, for display only."""
    items = value or []
    if key == "tags":
        return {str(tag): str(tag) for tag in items}
    if key == "field_values":
        return {str(item.get("field_name")): item.get("value") for item in items}
    grouped: dict[str, list[Any]] = {}
    for item in items:
        grouped.setdefault(str(item.get("meta_field_name")), []).append(item.get("value"))
    return {
        name: values[0] if len(values) == 1 else sorted(values, key=str)
        for name, values in grouped.items()
    }


def _member_rows(
    key: str,
    merged: Any,
    main_value: Any,
    *,
    conflict: bool,
    branch_value: Any,
    base_value: Any,
    main_moved: bool,
) -> list[MergedValue]:
    if conflict:
        main_members = _members(key, main_value)
        branch_members = _members(key, branch_value)
        return [
            MergedValue(
                key=member,
                value=None,
                previous=main_members.get(member),
                branch_value=branch_members.get(member),
                state="conflict",
            )
            for member in sorted({*main_members, *branch_members})
        ]
    after = _members(key, merged)
    before = _members(key, main_value)
    base_members = _members(key, base_value) if main_moved else {}
    return [
        MergedValue(
            key=member,
            value=after.get(member),
            previous=before.get(member),
            state=_state(after.get(member), before.get(member)),
            main_moved=main_moved and before.get(member) != base_members.get(member),
        )
        for member in sorted({*after, *before})
    ]


# --- properties ----------------------------------------------------------


def _var_attrs(variable: Snapshot | None) -> dict[str, Any] | None:
    if variable is None:
        return None
    return {attr: variable.get(attr) for attr in _VARIABLE_ATTRIBUTES}


def _entry_for(variable: Snapshot | None, event_key: EventKey | None) -> Snapshot | None:
    """``variable``'s override of the event, looked up by that side's own key."""
    if variable is None or event_key is None:
        return None
    entries = [
        entry
        for entry in variable.get("event_value_overrides") or []
        if isinstance(entry, dict)
        and (entry.get("event_type_name"), entry.get("event_name")) == event_key
    ]
    if len(entries) > 1:
        raise AmbiguousEvent(
            "Several events share this type and name, so their properties cannot "
            "be told apart. Rename one of them to see it as merged."
        )
    return entries[0] if entries else None


def _effective(entry: Snapshot | None, attrs: dict[str, Any] | None) -> list[str] | None:
    if entry is None:
        return None
    if entry.get("values") is not None:
        return [str(value) for value in entry["values"]]
    return [str(value) for value in (attrs or {}).get("allowed_values") or []]


def _value_rows(after: list[str] | None, before: list[str] | None) -> list[MergedPropertyValue]:
    after_list = after or []
    before_list = before or []
    rows = [
        MergedPropertyValue(
            value=value,
            state="unchanged" if before is not None and value in before_list else "added",
        )
        for value in after_list
    ]
    rows.extend(
        MergedPropertyValue(value=value, state="removed")
        for value in before_list
        if value not in after_list
    )
    return rows


class _OwnVariable(NamedTuple):
    """A variable some side's event holds as a property, with each side's entry of it."""

    slot: Slot
    # What main holds after the merge: None when the variable is gone.
    after: Snapshot | None
    base_entry: Snapshot | None
    main_entry: Snapshot | None
    branch_entry: Snapshot | None

    @property
    def name(self) -> str:
        return str((self.after or _sides_of(self.slot)[0])["name"])

    def main_moved(self) -> bool:
        """Whether main renamed the variable or changed the entry, and the branch did neither."""
        base, main, branch = self.slot.base, self.slot.main, self.slot.branch
        if base is None or main is None or branch is None:
            return False
        if branch.get("event_value_overrides") != base.get("event_value_overrides"):
            return False
        renamed = main["name"] != base["name"] == branch["name"]
        return renamed or _content(self.main_entry) != _content(self.base_entry)


def _content(entry: Snapshot | None) -> tuple[Any, bool] | None:
    """What an entry says, without the event's name: a rename of the event is no change of it."""
    return None if entry is None else (entry.get("values"), bool(entry.get("required")))


def _after(rows: dict[str, Snapshot], slot: Slot) -> Snapshot | None:
    """The row main holds for ``slot`` after the merge: its own, or the one created for it."""
    landed = slot.main or (slot.branch if slot.base is None else None)
    return rows.get(landed["id"]) if landed is not None else None


def _own_variables(
    slots: list[Slot], after: dict[str, Snapshot], event: Slot
) -> list[_OwnVariable]:
    keys = [
        _event_key(side) if side is not None else None
        for side in (event.base, event.main, event.branch)
    ]
    out: list[_OwnVariable] = []
    for slot in slots:
        sides = (slot.base, slot.main, slot.branch)
        entries = [_entry_for(side, key) for side, key in zip(sides, keys, strict=True)]
        if any(entries):
            out.append(_OwnVariable(slot, _after(after, slot), *entries))
    return out


# --- the projection ------------------------------------------------------


def project_merged_event(  # noqa: C901, PLR0915
    base: Snapshot,
    main: Snapshot,
    branch: Snapshot,
    *,
    target: EventTarget,
    origins_complete: bool,
    blocking: list[dict[str, Any]],
) -> MergedEventProjection:
    """``target`` as main holds it after merging ``branch`` — see the module docstring.

    ``base`` must be a complete snapshot (``require_complete_base``) and
    ``blocking`` the entities the merge refuses for these sides.
    Raises ``EventNotFound`` and ``AmbiguousEvent``.
    """
    landing = plan_merge(base, main, branch, origins_complete=origins_complete)
    after = apply_ops(main, branch, landing.ops, placed=landing.placed)
    event = _resolve(landing.slots["event"], base, main, branch, target)
    base_ev, main_ev, branch_ev = event.base, event.main, event.branch
    after_ev = _after({row["id"]: row for row in after["events"]}, event)
    notes: list[str] = []
    reference = _sides_of(event)[0]
    type_name = reference["event_type_name"]

    outcome: Outcome
    if branch_ev is not None and main_ev is None and base_ev is None:
        outcome = "added" if after_ev is not None else "skipped"
        if outcome == "skipped":
            notes.append("This event's type is not on main; the merge will not create it.")
    elif main_ev is None:
        outcome = "removed"
        notes.append(
            "Main deleted this event after the branch was cut; the merge leaves it deleted."
        )
    elif branch_ev is None and base_ev is not None:
        outcome = "removed"
        notes.append("This branch deletes the event; the merge removes it from main.")
    elif after_ev is None:
        outcome = "removed"
        notes.append("This branch deletes the event's type, and the event goes with it.")
    else:
        outcome = "changed"  # settled below against main's values

    # --- the merge's gate, filtered to this event
    event_names = {conflict_name("event", side) for side in _sides_of(event)}
    field_names = {
        conflict_name("field_definition", {"_et": type_name, "name": value.get("field_name")})
        for side in _sides_of(event)
        for value in side.get("field_values") or []
    }
    meta_names = {
        str(value.get("meta_field_name"))
        for side in _sides_of(event)
        for value in side.get("meta_values") or []
    }
    own_variables = _own_variables(
        landing.slots["variable"], {row["id"]: row for row in after["variables"]}, event
    )
    variable_names = {side["name"] for own in own_variables for side in _sides_of(own.slot)}

    def is_own(row: dict[str, Any]) -> bool:
        kind, name = row.get("entity_type"), row.get("name")
        return (
            (kind == "event" and name in event_names)
            or (kind == "event_type" and name == type_name)
            or (kind == "field_definition" and name in field_names)
            or (kind == "meta_field" and name in meta_names)
            or (kind == "variable" and name in variable_names)
        )

    matched = [row for row in blocking if is_own(row)]
    event_blocked = any(
        row.get("entity_type") == "event" and row.get("name") in event_names for row in matched
    )
    for row in matched:
        if row.get("entity_type") == "event_type":
            notes.append(
                f"The event type '{type_name}' conflicts with main (deleted on one side, "
                "changed on the other); the merge refuses until it is settled."
            )
        elif row.get("entity_type") == "field_definition":
            notes.append(
                f"The field '{row['name']}' this event fills conflicts with main; "
                "the merge refuses until it is settled."
            )
        elif row.get("entity_type") == "meta_field":
            notes.append(
                f"The meta field '{row['name']}' this event fills conflicts with main; "
                "the merge refuses until it is settled."
            )

    conflict_keys: set[str] = set()
    presence_conflict = False
    if event_blocked and main_ev is not None and branch_ev is not None:
        if base_ev is not None:
            conflict_keys = set(
                conflicting_fields(base_ev, main_ev, branch_ev, CONFLICT_KEYS["event"])
            )
        else:
            # The gate compares two added copies on the keys a choice is asked for.
            conflict_keys = {
                key
                for key in _decided_keys(CONFLICT_KEYS["event"])
                if comparable_field(main_ev, key) != comparable_field(branch_ev, key)
            }
            notes.append(
                "Added on both sides with different values; the merge refuses until "
                "they are settled."
            )
    elif event_blocked:
        presence_conflict = True
        notes.append("Deleted on one side and changed on the other; the merge refuses.")
    if "photos" in conflict_keys:
        notes.append("Photos changed on both sides; the merge refuses until that is settled.")

    # --- name
    name = (after_ev or main_ev or reference)["name"]
    previous_name = main_ev["name"] if main_ev is not None and main_ev["name"] != name else None

    # --- attributes and collections
    attributes: list[MergedValue] = []
    collections: dict[str, list[MergedValue]] = {"field_values": [], "meta_values": [], "tags": []}
    differs = previous_name is not None
    if after_ev is None or presence_conflict:
        shown = main_ev or reference
        state: MergedState = "conflict" if presence_conflict else "removed"
        for key in _SHOWN_ATTRIBUTES:
            attributes.append(
                MergedValue(
                    key=key,
                    value=None,
                    previous=main_ev.get(key) if main_ev is not None else None,
                    branch_value=branch_ev.get(key) if branch_ev is not None else None,
                    state=state,
                )
            )
        for key in collections:
            if presence_conflict:
                # Both sides, the way a both-sides conflict shows them.
                collections[key] = _member_rows(
                    key,
                    None,
                    main_ev.get(key) if main_ev is not None else None,
                    conflict=True,
                    branch_value=branch_ev.get(key) if branch_ev is not None else None,
                    base_value=None,
                    main_moved=False,
                )
                continue
            collections[key] = [
                MergedValue(
                    key=member,
                    value=None,
                    previous=value if main_ev is not None else None,
                    state=state,
                )
                for member, value in sorted(_members(key, shown.get(key)).items())
            ]
    else:
        for key in _SHOWN_ATTRIBUTES:
            value = after_ev.get(key)
            previous = main_ev.get(key) if main_ev is not None else None
            if key in conflict_keys:
                attributes.append(
                    MergedValue(
                        key=key,
                        value=None,
                        previous=previous,
                        branch_value=branch_ev.get(key) if branch_ev is not None else None,
                        state="conflict",
                    )
                )
                continue
            note = _dropped_note(key, base_ev, main_ev, branch_ev, value)
            if note:
                notes.append(note)
            differs = differs or value != previous
            attributes.append(
                MergedValue(
                    key=key,
                    value=value,
                    previous=previous,
                    branch_value=branch_ev["status"]
                    if note and branch_ev and key == "status"
                    else None,
                    state="unchanged"
                    if main_ev is None and _empty(value)
                    else _state(value, previous),
                    main_moved=_main_moved(key, base_ev, main_ev, branch_ev),
                    note=note,
                )
            )
        for key in collections:
            conflict = key in conflict_keys
            previous = main_ev.get(key) if main_ev is not None else None
            collections[key] = _member_rows(
                key,
                after_ev.get(key),
                previous,
                conflict=conflict,
                branch_value=branch_ev.get(key) if branch_ev is not None else None,
                base_value=base_ev.get(key) if base_ev is not None else None,
                main_moved=_main_moved(key, base_ev, main_ev, branch_ev),
            )
            differs = differs or (not conflict and after_ev.get(key) != previous)
        if main_ev is not None and after_ev.get("order") != main_ev.get("order"):
            differs = True
            notes.append("The merge also moves this event's display order.")
        if (
            main_ev is not None
            and "photos" not in conflict_keys
            and comparable_field(after_ev, "photos") != comparable_field(main_ev, "photos")
        ):
            differs = True
            notes.append("The merge changes this event's photos; this view does not show them.")

    # --- properties
    properties: list[MergedProperty] = []
    if after_ev is not None and not presence_conflict:
        blocked_variable_names = {
            row["name"] for row in matched if row.get("entity_type") == "variable"
        }
        for own in sorted(own_variables, key=lambda own: own.name):
            gated = any(side["name"] in blocked_variable_names for side in _sides_of(own.slot))
            clash = _variable_clash(own.slot) if gated else set()
            # A clash on presence, on no named key, or on the property's own
            # keys makes the whole property a conflict.
            whole = gated and (not clash or bool(clash & _PROPERTY_KEYS))
            prop = _property(own, _event_key(after_ev), blocked=whole)
            if prop is not None and clash and not whole:
                prop = prop.model_copy(update={"variable_state": "conflict"})
                notes.append(
                    f"The variable '{own.name}' conflicts with main on "
                    f"{', '.join(sorted(clash))}; the merge refuses until it is settled."
                )
            if prop is not None:
                properties.append(prop)
                differs = differs or prop.state != "unchanged" or prop.variable_state != "unchanged"

    if outcome == "changed" and not differs and not conflict_keys:
        outcome = "unchanged"
    blocked = bool(matched)
    explained = (
        bool(conflict_keys)
        or presence_conflict
        or any(prop.state == "conflict" for prop in properties)
        or any(row.get("entity_type") != "event" for row in matched)
    )
    if blocked and not explained:
        # The gate refuses on something no row above shows — say so, so a
        # blocked event never reads as clean.
        notes.append("This event conflicts with main; the merge refuses until it is settled.")

    preview = MergedEventPreview(
        event_id=branch_ev["id"] if branch_ev is not None else None,
        main_event_id=main_ev["id"] if main_ev is not None else None,
        ref_id=str(reference["id"]),
        event_type_name=type_name,
        name=name,
        previous_name=previous_name,
        outcome=outcome,
        blocked=blocked,
        notes=_unique(notes),
        attributes=attributes,
        field_values=collections["field_values"],
        meta_values=collections["meta_values"],
        tags=collections["tags"],
        properties=properties,
    )
    return MergedEventProjection(preview=preview, matched_blocking=matched)


def _unique(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _dropped_note(
    key: str,
    base_ev: Snapshot | None,
    main_ev: Snapshot | None,
    branch_ev: Snapshot | None,
    value: Any,
) -> str | None:
    """Why the branch's change of ``key`` does not land, for the keys it can happen to."""
    if branch_ev is None:
        return None
    if key == "status" and main_ev is not None and merged_status(base_ev, main_ev, branch_ev)[1]:
        if branch_ev["status"] == EventStatus.archived.value:
            return "The merge does not carry an archive to main."
        return "The merge does not carry a lower status to main."
    if key == "superseded_by" and value is None:
        pointer = branch_ev.get(key)
        if pointer is not None and (base_ev is None or pointer != base_ev.get(key)):
            return (
                f"The replacement '{pointer}' does not land on main, "
                "so the merge clears the pointer."
            )
    return None


def _variable_clash(slot: Slot) -> set[str] | None:
    """The keys a gated variable clashes on, or None when its presence does.

    An empty set means the gate refuses for a reason no key names (the copies
    added on both sides, say): the caller treats it like a presence clash.
    """
    if slot.base is None or slot.main is None or slot.branch is None:
        return None
    return set(conflicting_fields(slot.base, slot.main, slot.branch, CONFLICT_KEYS["variable"]))


def _property(own: _OwnVariable, event_key: EventKey, *, blocked: bool) -> MergedProperty | None:
    slot, main_entry = own.slot, own.main_entry
    main_attrs = _var_attrs(slot.main)
    previous_values = _effective(main_entry, main_attrs)
    previous_required = None if main_entry is None else bool(main_entry.get("required"))
    if blocked:
        entry = own.branch_entry or main_entry
        attrs = _var_attrs(slot.branch) or main_attrs or {}
        return MergedProperty(
            name=own.name,
            variable_type=str(attrs.get("variable_type") or ""),
            required=bool((entry or {}).get("required")),
            previous_required=previous_required,
            override=(entry or {}).get("values") is not None,
            values=[
                MergedPropertyValue(value=value, state="conflict")
                for value in sorted(
                    {*(_effective(own.branch_entry, attrs) or []), *(previous_values or [])}
                )
            ],
            state="conflict",
            variable_state="conflict",
        )
    entry, after_attrs = _entry_for(own.after, event_key), _var_attrs(own.after)
    if entry is None and main_entry is None:
        return None
    values = _effective(entry, after_attrs)
    state: MergedState
    if entry is None:
        state = "removed"
    elif main_entry is None:
        state = "added"
    elif bool(entry.get("required")) != previous_required or values != previous_values:
        state = "changed"
    else:
        state = "unchanged"
    variable_state: MergedState = "unchanged"
    if after_attrs is None:
        variable_state = "removed"
    elif main_attrs is None:
        variable_state = "added"
    elif after_attrs != main_attrs:
        variable_state = "changed"
    return MergedProperty(
        name=own.name,
        variable_type=str((after_attrs or main_attrs or {}).get("variable_type") or ""),
        required=bool((entry or {}).get("required")),
        previous_required=previous_required,
        # A removed property is shown as main has it.
        override=((entry if after_attrs else main_entry) or {}).get("values") is not None,
        values=_value_rows(values, previous_values),
        state=state,
        variable_state=variable_state,
        main_moved=own.main_moved(),
    )
