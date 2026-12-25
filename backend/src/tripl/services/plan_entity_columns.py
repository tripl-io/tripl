"""The authored columns of each plan entity, in one table.

The snapshot, the diff, the conflict scan, the merge, the revert and the branch
copy all read their columns from ``PLAN_ENTITY_FIELDS``, so a column added there
reaches every one of them. References (an event's type, a relation's ends, the
successor) and child collections have writers of their own; the ones the diff
compares are listed as ``Derived`` so that it still sees them.
"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from fastapi import HTTPException

from tripl.models.event import EventStatus


@dataclass(frozen=True, slots=True)
class Column:
    """One authored column, stored in a snapshot under its own name.

    ``kind`` is how the value is copied and how a snapshot spells it: ``list``
    is never NULL, ``optional_list`` is NULL when empty, ``json`` is copied in
    depth, ``timestamp`` and ``uuid`` are strings in a snapshot.

    A snapshot without the key, or with a null under it, reads as ``default``;
    a ``required`` column has no honest default, so restoring it is refused.
    """

    name: str
    kind: Literal["value", "list", "optional_list", "json", "timestamp", "uuid"] = "value"
    required: bool = False
    default: Any = None
    in_diff: bool = True
    in_conflicts: bool = True


@dataclass(frozen=True, slots=True)
class Derived:
    """A compared snapshot key that is not a column: a reference or child rows."""

    name: str


# The name is how rows are matched, never a change to one. A renamed event or
# variable is handled where the rows are paired.
_NAME = Column("name", required=True, in_diff=False, in_conflicts=False)
# Catalog position is merged but not diffed, so a reorder does not churn the diff.
_ORDER = Column("order", default=0, in_diff=False)
_DESCRIPTION = Column("description", default="")

# The order here is the order a diff entry and a conflict list their fields in.
PLAN_ENTITY_FIELDS: dict[str, tuple[Column | Derived, ...]] = {
    "event_type": (
        _NAME,
        Column("display_name", required=True),
        _DESCRIPTION,
        Column("color", default="#6366f1"),
        _ORDER,
    ),
    "field_definition": (
        _NAME,
        Column("display_name", required=True),
        Column("field_type", required=True),
        Column("is_required", default=False),
        Column("enum_options", "optional_list"),
        _DESCRIPTION,
        _ORDER,
        Column("sensitivity", required=True),
        Column("contract_required_max_null_rate"),
        Column("contract_regex"),
        Column("contract_min_value"),
        Column("contract_max_value"),
        Column("contract_max_bad_rate", default=0.0),
    ),
    "event": (
        _NAME,
        Column("source_name"),
        Column("title", default=""),
        _DESCRIPTION,
        Column("status", default=EventStatus.draft),
        Column("sunset_at", "timestamp"),
        # Spelled as a natural key in a snapshot, not a uuid.
        Derived("superseded_by"),
        _ORDER,
        Column("owner_id", "uuid"),
        Column("reviewed", default=False),
        Column("metric_breakdown_columns", "list"),
        Column("required_presence_threshold"),
        Derived("field_values"),
        Derived("meta_values"),
        Derived("tags"),
        Derived("photos"),
    ),
    "variable": (
        _NAME,
        Column("variable_type", required=True),
        Column("source_name"),
        _DESCRIPTION,
        Column("allowed_values", "list"),
        Column("bindings", "list"),
        Column("excluded_from_scans", default=False),
        # The conflict scan folds it into ``variable_type`` (``comparable_field``)
        # and compares the two as one value. As two keys, main's retype and the
        # branch's new schema would pass as edits to different fields and land
        # as a pair that contradicts itself.
        Column("json_schema", "json", in_conflicts=False),
        Derived("event_value_overrides"),
    ),
    "meta_field": (
        _NAME,
        Column("display_name", required=True),
        Column("field_type", required=True),
        Column("is_required", default=False),
        Column("allow_multiple", default=False),
        Column("enum_options", "optional_list"),
        Column("default_value"),
        Column("link_template"),
        _ORDER,
        Column("sensitivity", required=True),
    ),
    "relation": (
        Column("relation_type", required=True),
        _DESCRIPTION,
    ),
}

COLUMNS: dict[str, dict[str, Column]] = {
    entity_type: {field.name: field for field in fields if isinstance(field, Column)}
    for entity_type, fields in PLAN_ENTITY_FIELDS.items()
}

# The snapshot keys the plan diff compares, and the ones the conflict scan does.
DIFF_KEYS: dict[str, tuple[str, ...]] = {
    entity_type: tuple(
        field.name for field in fields if isinstance(field, Derived) or field.in_diff
    )
    for entity_type, fields in PLAN_ENTITY_FIELDS.items()
}
CONFLICT_KEYS: dict[str, tuple[str, ...]] = {
    entity_type: tuple(
        field.name for field in fields if isinstance(field, Derived) or field.in_conflicts
    )
    for entity_type, fields in PLAN_ENTITY_FIELDS.items()
}


def columns_to_merge(entity_type: str, *, apart: tuple[str, ...] = ()) -> list[Column]:
    """The columns a merge writes onto a matched row: all but the name and ``apart``."""
    return [
        column
        for name, column in COLUMNS[entity_type].items()
        if name != "name" and name not in apart
    ]


def copied(column: Column, value: Any) -> Any:
    """``value`` as another row can hold it, sharing no mutable state with its source."""
    if column.kind == "list":
        return list(value or [])
    if column.kind == "optional_list":
        return list(value) if value else None
    if column.kind == "json":
        return copy.deepcopy(value)
    return column.default if value is None else value


def serialize(entity_type: str, row: Any) -> dict[str, Any]:
    """The row's columns as a snapshot stores them."""
    item: dict[str, Any] = {}
    for name, column in COLUMNS[entity_type].items():
        value = copied(column, getattr(row, name))
        if column.kind in ("timestamp", "uuid") and value is not None:
            value = str(value)
        item[name] = value
    return item


def columns_from_row(entity_type: str, row: Any) -> dict[str, Any]:
    """Constructor arguments for a copy of ``row`` on another branch."""
    return {
        name: copied(column, getattr(row, name)) for name, column in COLUMNS[entity_type].items()
    }


def columns_from_snapshot(entity_type: str, item: dict[str, Any]) -> dict[str, Any]:
    """Constructor arguments for the row a snapshot ``item`` describes."""
    return {
        name: value_from_snapshot(column, item) for name, column in COLUMNS[entity_type].items()
    }


def value_from_snapshot(column: Column, item: dict[str, Any]) -> Any:
    """The value a snapshot ``item`` holds for ``column``, as the row stores it."""
    value = required_key(item, column.name) if column.required else item.get(column.name)
    if column.kind == "timestamp":
        return datetime.fromisoformat(value) if value else None
    if column.kind == "uuid":
        return uuid.UUID(value) if value else None
    return copied(column, value)


def required_key(item: dict[str, Any], key: str) -> Any:
    """A value the entity cannot be rebuilt without.

    Snapshots gain fields over time, and a branch opened before a field existed
    has a base payload without it. For a value with no sensible default (a name,
    a type) the honest answer is to refuse: guessing would rebuild the entity as
    something the base never described.
    """
    if key not in item:
        raise HTTPException(
            status_code=409,
            detail=(
                f"This branch's base snapshot predates '{key}', so the entity cannot be "
                "rebuilt from it. Recreate it by hand, or open a fresh branch from main."
            ),
        )
    return item[key]
