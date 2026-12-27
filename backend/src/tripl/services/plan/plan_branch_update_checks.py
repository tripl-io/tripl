"""Pure pre-flight blockers that stop an "Update from main" regardless of choices.

Detects ambiguous main changes to unplaced namesakes on branches without
complete origin ids (``ambiguous_main_changes``, ``ambiguous_reference_writes``)
and post-update uniqueness clashes on ``uq_variable_project_name``,
``uq_variable_project_source_name`` and ``uq_event_scan_identity``
(``identity_clashes``). Pure over snapshot dicts and ops.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Hashable, Iterable, Mapping, Sequence
from typing import Any

from tripl.services.plan.plan_branch_three_way_model import (
    PRESENCE_FIELD,
    Op,
    Slot,
    comparable_field,
    conflict_label,
    conflict_name,
    entity_key,
    fields_of,
)


def ambiguous_main_changes(
    entity_type: str,
    ambiguous: Mapping[Hashable, tuple[Sequence[dict[str, Any]], Sequence[dict[str, Any]]]],
    slot_of: Mapping[int, Slot],
    main_added: Sequence[dict[str, Any]],
    blockers: list[dict[str, Any]],
) -> None:
    """Record every change of main's to a row the branch's pairing cannot place."""
    seen: set[str] = set()

    def block(item: Mapping[str, Any]) -> None:
        name = conflict_name(entity_type, item)
        if name in seen:
            return
        seen.add(name)
        blockers.append(
            {
                "kind": "ambiguous",
                "entity_type": entity_type,
                "name": name,
                "message": (
                    f"Main changed '{conflict_label(entity_type, item)}', which this branch "
                    "holds more than once under the same name. The branch predates origin "
                    "tracking, so there is no telling which copy main's change belongs to. "
                    "Copy your changes to a new branch."
                ),
            }
        )

    ambiguous_keys = set(ambiguous)
    for olds, _news in ambiguous.values():
        for base_item in olds:
            main_row = slot_of[id(base_item)].main
            if main_row is None or any(
                comparable_field(dict(base_item), f) != comparable_field(dict(main_row), f)
                for f in fields_of(entity_type)
            ):
                block(base_item)
    for row in main_added:
        if entity_key(entity_type, row) in ambiguous_keys:
            block(row)


def _identity(entity_type: str, item: Mapping[str, Any]) -> dict[str, Any]:
    if entity_type == "event":
        return {
            "_et": item.get("event_type_name"),
            "name": item.get("name"),
            "source_name": item.get("source_name"),
        }
    return {"name": item.get("name"), "source_name": item.get("source_name")}


def _final_rows(
    entity_type: str, branch_items: Iterable[Mapping[str, Any]], ops: Sequence[Op]
) -> tuple[dict[str, dict[str, Any]], dict[str, set[str]]]:
    """The identities of the branch's rows of one type once ``ops`` ran, plus ops-moved handles."""
    rows: dict[str, dict[str, Any]] = {
        f"branch:{item.get('id')}": _identity(entity_type, item) for item in branch_items
    }
    moved: dict[str, set[str]] = defaultdict(set)
    for op in ops:
        if op.kind != "delete" or op.branch is None:
            continue
        if op.entity_type == entity_type:
            rows.pop(f"branch:{op.branch.get('id')}", None)
        elif entity_type == "event" and op.entity_type == "event_type":
            type_name = op.branch.get("name")
            for handle in [h for h, row in rows.items() if row.get("_et") == type_name]:
                rows.pop(handle, None)
    for op in ops:
        if op.entity_type != entity_type or op.main is None:
            continue
        target = _identity(entity_type, op.main)
        if op.kind == "write" and op.branch is not None:
            handle = f"branch:{op.branch.get('id')}"
            row = rows.get(handle)
            if row is not None:
                for attr in target:
                    if attr in op.fields:
                        row[attr] = target[attr]
                        moved[attr].add(handle)
        elif op.kind == "create":
            handle = f"main:{op.main.get('id')}"
            rows[handle] = target
            for attr in target:
                moved[attr].add(handle)
    return rows, moved


def _clashes(
    entity_type: str,
    rows: Mapping[str, Mapping[str, Any]],
    identity: tuple[str, ...],
    label: str,
    *,
    undecided: Collection[tuple[str, str, str]] = (),
    moved: set[str] | None = None,
    allowed_counts: Mapping[tuple[Any, ...], int] | None = None,
) -> list[dict[str, Any]]:
    skipped = {
        f"branch:{row_id}"
        for kind, attr, row_id in undecided
        if kind == entity_type and attr in (PRESENCE_FIELD, identity[-1])
    }
    groups: dict[tuple[Any, ...], set[str]] = defaultdict(set)
    for handle, row in rows.items():
        if handle in skipped:
            continue
        values = tuple(row.get(attr) for attr in identity)
        if any(value in (None, "") for value in values):
            continue
        groups[values].add(handle)
    out: list[dict[str, Any]] = []
    for values, handles in groups.items():
        if len(handles) < 2:
            continue
        if moved is not None:
            # Event names are not globally unique: only block when the update
            # lands a row onto a name another branch row holds (leaving more
            # live events under that name than main itself has).
            if not (handles & moved) or not (handles - moved):
                continue
            if allowed_counts is not None and len(handles) <= allowed_counts.get(values, 0):
                continue
        if entity_type == "event" and identity == ("_et", "name"):
            shown = conflict_name("event", {"event_type_name": values[0], "name": values[1]})
        else:
            shown = str(values[-1])
        out.append(
            {
                "kind": "identity_clash",
                "entity_type": entity_type,
                "name": shown,
                # The attribute the two rows share (``name`` / ``source_name``).
                "field": identity[-1],
                "message": (
                    f"After the update two {entity_type.replace('_', ' ')}s would share the "
                    f"{label} '{shown}': one from main and one this branch added or renamed. "
                    "Rename the branch's one, then update."
                ),
            }
        )
    return out


def identity_clashes(
    branch: Mapping[str, Any],
    ops: Sequence[Op],
    *,
    main: Mapping[str, Any] | None = None,
    undecided: Collection[tuple[str, str, str]] = (),
) -> list[dict[str, Any]]:
    """Every name / ``source_name`` two rows would share after ``ops``.

    A branch row in ``undecided`` (``_Planner.undecided``) holds nothing yet:
    the choice still open on it may free the name, and a clash reported before
    it is made would keep the user from making it.
    """
    variables, _ = _final_rows("variable", branch.get("variables", []), ops)
    events, moved_events = _final_rows("event", branch.get("events", []), ops)
    main_event_names: Counter[tuple[Any, ...]] | None = None
    if main is not None:
        main_event_names = Counter(
            (item.get("event_type_name"), item.get("name"))
            for item in main.get("events", [])
            if item.get("event_type_name") and item.get("name")
        )
    return [
        *_clashes("variable", variables, ("name",), "name", undecided=undecided),
        *_clashes("variable", variables, ("source_name",), "source name", undecided=undecided),
        *_clashes(
            "event",
            events,
            ("_et", "name"),
            "name",
            undecided=undecided,
            moved=moved_events["name"],
            allowed_counts=main_event_names,
        ),
        *_clashes("event", events, ("_et", "source_name"), "source name", undecided=undecided),
    ]


def ambiguous_reference_writes(
    main: Mapping[str, Any], branch: Mapping[str, Any], ops: Sequence[Op]
) -> list[dict[str, Any]]:
    """Detect override or successor writes targeting ambiguous unclaimed namesakes.

    Only needed on branches without complete origin ids: catches references
    that ``branch_events_for`` would reject with 409 at apply time so the
    preview reports them up front.
    """
    unclaimed = Counter(
        f"{item.get('event_type_name') or ''}.{item.get('name')}"
        for item in branch.get("events", [])
        if not item.get("origin_id")
    )
    ambiguous = {key for key, count in unclaimed.items() if count > 1}
    if not ambiguous:
        return []
    placed = {
        str(item.get("origin_id")) for item in branch.get("events", []) if item.get("origin_id")
    }
    for op in ops:
        if op.main is None or op.entity_type != "event":
            continue
        if op.kind in ("create", "origin"):
            placed.add(str(op.main.get("id")))
    main_ids: dict[str, list[str]] = defaultdict(list)
    for item in main.get("events", []):
        main_ids[f"{item.get('event_type_name') or ''}.{item.get('name')}"].append(str(item["id"]))

    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def check(key: str) -> None:
        if key in seen or key not in ambiguous:
            return
        if all(main_id in placed for main_id in main_ids.get(key, [])):
            return
        seen.add(key)
        out.append(
            {
                "kind": "ambiguous",
                "entity_type": "event",
                "name": key[:255],
                "message": (
                    f"Main points at the event '{key}', which this branch holds more than "
                    "once under that name. The branch predates origin tracking, so there is "
                    "no telling which copy is meant. Rename one of them on the branch, then "
                    "update from main again."
                ),
            }
        )

    for op in ops:
        if op.main is None or op.kind not in ("write", "create"):
            continue
        if op.entity_type == "variable" and (
            op.kind == "create" or "event_value_overrides" in op.fields
        ):
            for override in op.main.get("event_value_overrides") or []:
                check(f"{override.get('event_type_name') or ''}.{override.get('event_name')}")
        elif (
            op.entity_type == "event"
            and (op.kind == "create" or "superseded_by" in op.fields)
            and op.main.get("superseded_by")
        ):
            check(str(op.main["superseded_by"]))
    return out
