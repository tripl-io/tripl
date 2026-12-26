"""The vocabulary of a merge and "Update from main": sides, slots, ops, row names.

What ``plan_branch_three_way`` and ``plan_branch_landing`` plan in: the
entity types in the order they are visited, the fields each one compares, the
``Slot`` that lines one entity up across base, main and the branch, the ``Op``
a plan writes, and how an entity is keyed and named in conflict rows.

Pure, like ``plan_branch_three_way``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from tripl.services.plan.plan_entity_columns import CONFLICT_KEYS
from tripl.services.plan.plan_revision_service import photos_without_comments

PRESENCE_FIELD = "@presence"
PRESENT = "present"
ABSENT = "absent"

MAIN_WINS_FIELDS: frozenset[str] = frozenset({"order"})
"""Fields no one is asked about: where both sides changed one, main's stands.

``order`` is catalog position — cosmetic, and left out of the plan diff for
that reason. A move made on one side only still lands either way. It stays in
``CONFLICT_KEYS`` all the same: "Update from main" writes main's reorders
onto the branch only for fields it compares, a main-only reorder is still what
makes a branch behind, and an event-type reorder on the branch still asks its
owner. Every place that would otherwise turn a both-sides change of one of
these into a conflict — the three-way plan, which the merge's gate reads too,
and the merge's apply — reads this set, so the conflicts list, the update and the merge agree.
"""


def main_keeps(field: str, base_item: Mapping[str, Any] | None, main_value: Any) -> bool:
    """Whether the merge keeps main's ``field`` where the branch changed it too.

    ``base_item`` is the entity as the base had it, ``None`` where both sides
    added it. Only ``MAIN_WINS_FIELDS`` are kept, and only where main moved
    the value off the base as well: a move made on the branch alone lands.
    """
    if field not in MAIN_WINS_FIELDS:
        return False
    return base_item is None or main_value != base_item.get(field)


def _decided_keys(change_keys: tuple[str, ...] | list[str]) -> list[str]:
    """The change keys a both-sides edit can conflict on: all but main-wins."""
    return [key for key in change_keys if key not in MAIN_WINS_FIELDS]


def _flatten_fields(payload: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for et in payload.get("event_types", []):
        for fd in et.get("field_definitions", []):
            out.append({**fd, "_et": et["name"]})
    return out


def comparable_field(item: dict[str, Any], field: str) -> Any:
    """The part of a snapshot field that counts as a change to the plan.

    ``build_plan_snapshot`` nests each photo's comments inside the ``photos``
    subtree, so a comment used to read as "this event changed". That is not what
    a comment is — it is discussion hanging off the design, and it describes no
    part of the tracking plan. The consequence was worse than a noisy diff: a
    comment on main made the event conflict with the branch, an event conflict
    is not resolvable inline, and the branch became unmergeable while the
    conflicts endpoint reported nothing to resolve. Compare the
    attachments; leave the conversation out of it — including the ORDER the
    conversation gave them in the snapshot, which ``photos_without_comments``
    re-sorts away.
    """
    value = item.get(field)
    if field == "variable_type":
        # A variable's type is ``variable_type`` refined by ``json_schema``:
        # one value in two columns (see ``PLAN_ENTITY_FIELDS``).
        return {"variable_type": value, "json_schema": item.get("json_schema")}
    if field != "photos" or not isinstance(value, list):
        return value
    return photos_without_comments(value)


def conflicting_fields(
    base_item: dict[str, Any],
    ours_item: dict[str, Any],
    theirs_item: dict[str, Any],
    change_keys: tuple[str, ...] | list[str],
) -> list[str]:
    """The keys both sides moved off the base to two different values.

    For a row all three sides hold, key by key, so a caller can say WHICH keys
    of an entity clash (the merge preview does). ``MAIN_WINS_FIELDS`` never
    clash: main's value stands.
    """
    return [
        field
        for field in _decided_keys(change_keys)
        if comparable_field(ours_item, field) != comparable_field(base_item, field)
        and comparable_field(theirs_item, field) != comparable_field(base_item, field)
        and comparable_field(ours_item, field) != comparable_field(theirs_item, field)
    ]


# Parents before children, the order conflicts are listed in and creations run.
ENTITY_TYPES: tuple[str, ...] = (
    "event_type",
    "meta_field",
    "variable",
    "field_definition",
    "event",
    "relation",
)

# Entities whose name is editable while the row stays the same row. For the
# others the name is the identity, so another name is another entity.
_RENAMEABLE = frozenset({"event", "variable"})

# An event's value collections: keyed per definition, so a definition whose
# existence differs between the sides is spliced out of them.
_VALUE_FIELDS: dict[str, str] = {"field_values": "field_name", "meta_values": "meta_field_name"}

# ``plan_branch_merge_resolutions.entity_name`` is ``String(255)``; a dotted
# event or relation name can be longer (an event name alone may be 500).
_MAX_CONFLICT_NAME = 255
_NAME_DIGEST_LENGTH = 16

# Keys that describe WHICH row, never WHAT it says. Stripped before two
# dependency states are compared, together with the photo discussion, which is
# not plan content (``comparable_field``).
_NOT_CONTENT = frozenset(
    {
        "id",
        "origin_id",
        "event_type_id",
        "source_event_type_id",
        "target_event_type_id",
        "source_field_id",
        "target_field_id",
        "comments",
    }
)

Choice = Literal["ours", "theirs"]
OpKind = Literal["delete", "create", "write", "origin", "link"]


@dataclass
class Slot:
    """One entity as the base, main and the branch each hold it (None: absent)."""

    entity_type: str
    base: dict[str, Any] | None
    main: dict[str, Any] | None = None
    branch: dict[str, Any] | None = None


@dataclass(frozen=True)
class Op:
    """One write "Update from main" makes on the branch, or a merge on main.

    ``branch`` is the row written to and ``main`` the item written. A merge
    writes the other way: its ``branch`` is main's row, its ``main`` the
    branch's item, and it uses the first three kinds only.

    * ``delete`` — remove ``branch`` (``cascade``: an event type or field with
      everything hanging off it on the branch);
    * ``create`` — build main's ``main`` item on the branch;
    * ``write`` — copy ``fields`` of ``main`` onto the branch row ``branch``;
    * ``origin`` — point the branch row at main's ``main`` row, or clear the
      link when ``main`` is None (a kept row main deleted is the branch's own);
    * ``link`` — put back the references main's row ``main`` holds to rows this
      update recreates (``targets``: their main ids) onto the branch row
      ``branch``, leaving its other references alone: an override of a variable
      on a recreated event (``fields=("event_value_overrides",)``) or an
      event's successor (``fields=("superseded_by",)``).

    ``keep`` (a ``write`` of a variable's ``event_value_overrides``): branch
    event ids whose overrides the write leaves as they are — events the branch
    kept against main's deletion, whose overrides main lost only with them.
    """

    kind: OpKind
    entity_type: str
    branch: dict[str, Any] | None = None
    main: dict[str, Any] | None = None
    fields: tuple[str, ...] = ()
    cascade: bool = False
    targets: tuple[str, ...] = ()
    keep: tuple[str, ...] = ()


@dataclass
class ThreeWay:
    rows: list[dict[str, Any]] = field(default_factory=list)
    ops: list[Op] = field(default_factory=list)
    unresolved: list[dict[str, Any]] = field(default_factory=list)
    main_changes: dict[str, dict[str, int]] = field(default_factory=dict)
    # Reasons the update cannot be applied at all, whatever is chosen:
    # ``{kind, entity_type, name, message}``. ``ambiguous`` — main changed a
    # row the branch's pairing cannot place (a namesake on a branch opened
    # before origin ids); ``identity_clash`` — main's rows and the branch's
    # own would end up sharing a name or ``source_name``.
    blockers: list[dict[str, Any]] = field(default_factory=list)
    # ``{entity_type, name}`` of rows the update combines but the merge cannot:
    # it writes a reference-bearing field whole, in the branch's spelling, does
    # not follow a variable main renamed, and would leave main two events under
    # a name one side renamed onto and the other took. Its gate refuses these.
    merge_only_overlaps: list[dict[str, Any]] = field(default_factory=list)

    def main_moved(self) -> bool:
        """Whether main changed anything the plan compares since the base.

        With ``is_behind`` the test for "this branch is behind main": the
        update preview and the merged plan a branch check reads both ask it.
        """
        return any(any(counts.values()) for counts in self.main_changes.values())


# --- naming -----------------------------------------------------------------


def entity_key(entity_type: str, item: Mapping[str, Any]) -> tuple[str, ...]:
    if entity_type == "field_definition":
        return (str(item["_et"]), str(item["name"]))
    if entity_type == "event":
        return (str(item.get("event_type_name") or ""), str(item["name"]))
    if entity_type == "relation":
        return (
            str(item["source_event_type_name"]),
            str(item["source_field_name"]),
            str(item["target_event_type_name"]),
            str(item["target_field_name"]),
        )
    return (str(item["name"]),)


def conflict_name(entity_type: str, item: Mapping[str, Any]) -> str:
    """The name a conflict row and its stored resolution are keyed by.

    The merge's 409 names entities the same way. Namesake events share one —
    the documented limit a resolution by name has, the same one a revert by
    name has.

    Bounded to the stored resolution's 255 characters: a longer name (an event
    name alone may be 500) keeps its head and ends in a digest of the whole,
    so it stays unique and resolvable. Display reads ``conflict_label``.
    """
    key = entity_key(entity_type, item)
    name = f"{key[0]}.{key[1]}->{key[2]}.{key[3]}" if entity_type == "relation" else ".".join(key)
    if len(name) <= _MAX_CONFLICT_NAME:
        return name
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:_NAME_DIGEST_LENGTH]
    head = name[: _MAX_CONFLICT_NAME - _NAME_DIGEST_LENGTH - 1]
    return f"{head}~{digest}"


def conflict_label(entity_type: str, item: Mapping[str, Any]) -> str:
    key = entity_key(entity_type, item)
    if entity_type == "relation":
        return f"{key[0]}.{key[1]} → {key[2]}.{key[3]}"
    return key[-1]


def conflict_parent(entity_type: str, item: Mapping[str, Any]) -> str | None:
    if entity_type in ("field_definition", "event"):
        return entity_key(entity_type, item)[0]
    return None


def fields_of(entity_type: str) -> tuple[str, ...]:
    keys = CONFLICT_KEYS[entity_type]
    return ("name", *keys) if entity_type in _RENAMEABLE else keys


def _value(item: Mapping[str, Any], field_name: str) -> Any:
    return comparable_field(dict(item), field_name)


def _clean(value: Any) -> Any:
    """``value`` without row identities or discussion, lists in content order.

    Re-sorted after stripping, as ``photos_without_comments`` does: the
    snapshot orders photos by JSON that includes their comments, and namesake
    events by their ids, so the order of the stripped lists would otherwise
    still carry what was stripped — a comment on main or a branch copy's new
    id would read as a change.
    """
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if k not in _NOT_CONTENT}
    if isinstance(value, list):
        cleaned = [_clean(v) for v in value]
        if cleaned and all(isinstance(v, dict) for v in cleaned):
            cleaned.sort(key=lambda v: json.dumps(v, sort_keys=True, default=str))
        return cleaned
    return value


def _canonical_list(values: Sequence[Any]) -> list[str]:
    return sorted(json.dumps(v, sort_keys=True, default=str) for v in values)


def _canonical(value: Any) -> str:
    return json.dumps(_clean(value), sort_keys=True, separators=(",", ":"), default=str)
