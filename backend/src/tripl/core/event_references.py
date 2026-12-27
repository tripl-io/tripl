"""Shared reference-update helpers for event merges and deletes.

Merges re-point references (``core.analyzers._event_generator_merge_refs``) and
deletes drop them (``services.events.event_reference_cleanup``). List helpers must
return new lists rather than mutating in place: these columns are plain ``JSON``
without ``MutableList``, so in-place mutations are not marked dirty or flushed.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

__all__ = [
    "AlertFilterChange",
    "drop_preserving_order",
    "plan_alert_filter_change",
    "replace_preserving_order",
]

# ``AlertRuleFilter.operator`` values meaning "only these", as opposed to
# "anything but these". The distinction decides what an EMPTY list means.
_INCLUSIVE_OPERATORS = frozenset({"eq", "in"})


def _unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def replace_preserving_order(values: Iterable[str], old: str, new: str) -> list[str]:
    """Swap *old* for *new*, de-duplicating, order preserved.

    De-duplicating matters because both events can already be listed: a ticket
    would otherwise name the survivor twice in its Jira summary, and a filter
    would render a duplicate chip.
    """
    return _unique([new if value == old else value for value in values])


def drop_preserving_order(values: Iterable[str], removed: set[str]) -> list[str]:
    """Remove every id in *removed*, de-duplicating, order preserved."""
    return _unique([value for value in values if value not in removed])


@dataclass(frozen=True)
class AlertFilterChange:
    """What a delete should do to one ``event``-field alert rule filter.

    ``remaining`` is the id list to store when the filter survives. When
    ``delete_filter`` is set the row goes instead, and ``disable_rule`` says
    whether the rule it belonged to has to be switched off with it.
    """

    remaining: list[str]
    delete_filter: bool = False
    disable_rule: bool = False


def plan_alert_filter_change(
    *, operator: str, values: Iterable[str], removed: set[str]
) -> AlertFilterChange | None:
    """Decide one filter's fate when the events in ``removed`` are deleted.

    Returns ``None`` if no removed id appears. An emptied filter row is always deleted:
    ``AlertRuleFilterResponse`` rejects an empty list, so storing one makes the project's
    destinations endpoint return 500. An emptied inclusive filter (``eq``, ``in``) also disables
    the rule, which would otherwise widen to every event. An emptied exclusive filter excluded
    only deleted events, so the rule stays enabled.
    """
    current = [str(value) for value in values]
    if not removed.intersection(current):
        return None

    remaining = drop_preserving_order(current, removed)
    if remaining:
        return AlertFilterChange(remaining=remaining)
    return AlertFilterChange(
        remaining=[],
        delete_filter=True,
        disable_rule=operator in _INCLUSIVE_OPERATORS,
    )
