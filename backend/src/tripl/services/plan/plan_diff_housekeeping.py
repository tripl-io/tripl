"""Tag non-authored diff removals as housekeeping so reviewers see authored changes first.

Two removal kinds are tagged: unused scan-inferred variables (with no human
edits, bindings, overrides, exclusions or references) and removals already made
on main since the branch cut. Tagged entries stay in the response but are
excluded from headline counts.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from tripl.core.analyzers._event_generator_variables import (
    SCAN_PROVENANCE_DESCRIPTION,
    display_name_candidates,
)
from tripl.core.property_schema import is_scan_inferred_schema
from tripl.core.variable_retirement import referenced_tokens, tokens_of
from tripl.models.variable import Variable
from tripl.schemas.plan_revision import PlanDiffEntry

#: The reasons ``PlanDiffEntry.housekeeping`` can carry, worded for the row.
RETIRED_SCAN_VARIABLE = "unused scan variable retired"
ALREADY_REMOVED_ON_MAIN = "already removed on main"


def _bindings_are_the_scans(before: dict[str, Any]) -> bool:
    """Return True if ``before["bindings"]`` matches the scan default ``[source_name]``.

    Matches ``core.variable_retirement._human_claim``. Missing ``bindings`` in
    older snapshots counts as scan-owned; any other list is treated as
    hand-edited.
    """
    bindings = before.get("bindings")
    if bindings is None:
        return True
    source_name = before.get("source_name")
    return isinstance(bindings, list) and bindings == ([source_name] if source_name else [])


def _name_is_the_scans(before: dict[str, Any]) -> bool:
    """Return True if ``before["name"]`` matches the scan-derived name for ``source_name``.

    A user rename disqualifies the variable from housekeeping. Rows without
    ``source_name`` pass.
    """
    source_name = before.get("source_name")
    if not source_name:
        return True
    name = before.get("name")
    return name == source_name or name in display_name_candidates(str(source_name))


def _is_unused_scan_variable(before: dict[str, Any] | None) -> bool:
    """Return True if a removed variable has only scan-generated fields and no human marks.

    ``note_references`` and ``mark_housekeeping`` check event references. Snapshots
    hold no drift triage or observed values, so a variable that has them can pass.
    An excluded variable fails: removing it lets the next scan mint the name again.
    """
    if not before:
        return False
    return (
        before.get("description") == SCAN_PROVENANCE_DESCRIPTION
        and not before.get("allowed_values")
        and not before.get("event_value_overrides")
        and not before.get("excluded_from_scans")
        and is_scan_inferred_schema(before.get("json_schema"))
        and _bindings_are_the_scans(before)
        and _name_is_the_scans(before)
    )


def _tokens_of(before: dict[str, Any]) -> set[str]:
    """Return all ``${token}`` names resolving to the removed variable.

    Delegates to ``core.variable_retirement.tokens_of`` on a transient
    ``Variable`` so token matching cannot drift from retirement and scans.
    """
    bindings = before.get("bindings")
    name, source_name = before.get("name"), before.get("source_name")
    return tokens_of(
        Variable(
            name=name if isinstance(name, str) else None,
            source_name=source_name if isinstance(source_name, str) else None,
            bindings=[b for b in bindings if isinstance(b, str)]
            if isinstance(bindings, list)
            else [],
        )
    )


def _tokens_named_by_events(payload: dict[str, Any]) -> set[str]:
    """Every ``${token}`` the events in ``payload`` carry in a field or meta value.

    Both, for the reason ``variable_retirement_service`` reads both: a token in
    a meta value renders "Unknown property token" just the same once its
    variable is gone.
    """
    values: list[str] = []
    for event in payload.get("events") or []:
        if not isinstance(event, dict):
            continue
        for collection in ("field_values", "meta_values"):
            for member in event.get(collection) or []:
                if isinstance(member, dict) and isinstance(member.get("value"), str):
                    values.append(member["value"])
    return referenced_tokens(values)


def note_references(entries: Iterable[PlanDiffEntry], new_payload: dict[str, Any]) -> None:
    """Flag removed variables still referenced by ``${token}`` in ``new_payload`` events.

    Prevents live scan-shaped variables from being hidden as housekeeping when
    deleting them would leave unresolved tokens after merge.
    """
    removed = [
        entry
        for entry in entries
        if entry.kind == "removed" and entry.entity_type == "variable" and entry.before
    ]
    if not removed:
        return
    named = _tokens_named_by_events(new_payload)
    for entry in removed:
        entry._still_referenced = bool(named & _tokens_of(entry.before or {}))


def _identity(entry: PlanDiffEntry) -> tuple[str, str | None, str]:
    return (entry.entity_type, entry.parent, entry.name)


def mark_housekeeping(
    entries: list[PlanDiffEntry],
    *,
    behind_entries: Iterable[PlanDiffEntry] = (),
    main_payload: dict[str, Any] | None = None,
) -> None:
    """Tag qualifying removal entries with ``housekeeping`` in place.

    A ``source_name`` that reappears on an added variable is the author's rename and
    stays counted. So does a variable an event names on the diff's new side or on main.
    Pass ``main_payload``: the merge deletes the variable on main and would leave main's
    ``${token}`` unresolved. ``ALREADY_REMOVED_ON_MAIN`` is checked first, so neither
    exception applies to it.
    """
    removed_on_main = {_identity(e) for e in behind_entries if e.kind == "removed"}
    carried_on = {
        entry.after.get("source_name")
        for entry in entries
        if entry.kind == "added" and entry.entity_type == "variable" and entry.after
    } - {None, ""}
    scan_shaped: list[PlanDiffEntry] = []
    for entry in entries:
        if entry.kind != "removed":
            continue
        if _identity(entry) in removed_on_main:
            entry.housekeeping = ALREADY_REMOVED_ON_MAIN
        elif (
            entry.entity_type == "variable"
            and not entry._still_referenced
            and _is_unused_scan_variable(entry.before)
            and (entry.before or {}).get("source_name") not in carried_on
        ):
            scan_shaped.append(entry)
    if not scan_shaped:
        return
    named_on_main = _tokens_named_by_events(main_payload) if main_payload is not None else set()
    for entry in scan_shaped:
        if not named_on_main & _tokens_of(entry.before or {}):
            entry.housekeeping = RETIRED_SCAN_VARIABLE


def reviewable(entries: Iterable[PlanDiffEntry]) -> list[PlanDiffEntry]:
    """The entries that count as the author's changes."""
    return [entry for entry in entries if entry.housekeeping is None]
