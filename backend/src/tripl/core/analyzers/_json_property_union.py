"""Merge per-row JSON templates for each event identity into a key union with presence rates.

When multiple breakdown rows collapse into one event, merges their JSON keys
so optional properties survive instead of taking only the busiest row's keys.
Disagreeing literal leaves take the busier row (matching
``_rows_most_frequent_last``). Pure: it takes no session. ``generate_events`` calls it
before it writes any event.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from typing import Any

from tripl.core.analyzers.event_plan import PlannedEvent
from tripl.json_paths import flatten_json_paths

_TOKEN = re.compile(r"^\$\{([^}{]*)\}$")

# Mapping of event identity to {raw_token: presence_rate in [0, 1]}.
Presence = dict[str, dict[str, float]]


def _merge(into: dict[str, Any], other: Mapping[str, Any]) -> None:
    """Deep-merge ``other`` into ``into``; ``other`` wins a disagreeing leaf."""
    for key, value in other.items():
        current = into.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            _merge(current, value)
        else:
            into[key] = value


def _tokens(document: Mapping[str, Any]) -> set[str]:
    tokens: set[str] = set()
    for _path, leaf in flatten_json_paths(document):
        if isinstance(leaf, str):
            match = _TOKEN.match(leaf)
            if match:
                tokens.add(match.group(1))
    return tokens


def _parse(value: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(value)
    except TypeError, ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def fold_json_properties(
    ordered: Sequence[PlannedEvent], json_columns: Collection[str]
) -> tuple[list[PlannedEvent], Presence]:
    """Replace each row's JSON with its identity's key union and return ``(rows, presence)``.

    Expects ``ordered`` ascending by count per identity so the busiest row wins
    disagreeing leaves and every row carries the full union even under ``max_events``.
    Reports presence only for identities whose rows all have counts.
    """
    if not json_columns:
        return list(ordered), {}
    columns = frozenset(json_columns)
    unions: dict[tuple[str, str], dict[str, Any]] = {}
    carried: dict[tuple[str, str], int] = {}
    totals: dict[str, int] = {}
    # Identities with at least one JSON document: they were measured even when
    # no row carried a key, which is what lets a required key read as absent.
    with_json: set[str] = set()
    uncounted: set[str] = set()
    for planned in ordered:
        name = planned.name
        if planned.row_count is None:
            uncounted.add(name)
        count = planned.row_count or 0
        totals[name] = totals.get(name, 0) + count
        for _fd_id, column, value in planned.field_values:
            if column not in columns:
                continue
            document = _parse(value)
            if document is None:
                continue
            with_json.add(name)
            _merge(unions.setdefault((name, column), {}), document)
            for token in _tokens(document):
                carried[(name, token)] = carried.get((name, token), 0) + count

    folded = [
        replace(
            planned,
            field_values=tuple(
                (
                    fd_id,
                    column,
                    json.dumps(unions[(planned.name, column)], ensure_ascii=False, sort_keys=True)
                    if (planned.name, column) in unions
                    else value,
                )
                for fd_id, column, value in planned.field_values
            ),
        )
        for planned in ordered
    ]
    presence: Presence = {
        name: {} for name in with_json if name not in uncounted and totals.get(name)
    }
    for (name, token), count in carried.items():
        if name not in uncounted and totals.get(name):
            presence.setdefault(name, {})[token] = count / totals[name]
    return folded, presence
