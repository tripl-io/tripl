"""Every authored column of a plan entity is copied, snapshotted and restored."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import inspect

from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.event_type_relation import EventTypeRelation
from tripl.models.field_definition import FieldDefinition
from tripl.models.meta_field_definition import MetaFieldDefinition
from tripl.models.variable import Variable
from tripl.services.plan.plan_entity_columns import (
    COLUMNS,
    PLAN_ENTITY_FIELDS,
    Column,
    columns_from_row,
    columns_from_snapshot,
    serialize,
)

_MODELS: dict[str, Any] = {
    "event_type": EventType,
    "field_definition": FieldDefinition,
    "event": Event,
    "variable": Variable,
    "meta_field": MetaFieldDefinition,
    "relation": EventTypeRelation,
}

# Which row it is and what it hangs off. Every writer resolves these itself.
_IDENTITY = {"id", "project_id", "branch_id", "created_at", "updated_at"}
_NOT_IN_THE_TABLE: dict[str, set[str]] = {
    "event_type": _IDENTITY,
    "field_definition": _IDENTITY | {"event_type_id"},
    "event": _IDENTITY
    | {"event_type_id", "origin_id", "superseded_by_event_id"}
    # Observed by scans, not authored.
    | {"last_seen_at", "first_seen_at"},
    # Scan bookkeeping.
    "variable": _IDENTITY | {"type_checked_at"},
    "meta_field": _IDENTITY,
    "relation": _IDENTITY
    | {
        "origin_id",
        "source_event_type_id",
        "target_event_type_id",
        "source_field_id",
        "target_field_id",
    },
}

_ENTITY_TYPES = sorted(_MODELS)


def _distinct_value(entity_type: str, column: Column) -> Any:
    """A value of the column's type that is not its default."""
    by_kind: dict[str, Any] = {
        "list": ["a", "b"],
        "optional_list": ["a", "b"],
        "json": {"properties": {"a": {"enum": [1]}}},
        "timestamp": datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC),
        "uuid": uuid.uuid4(),
    }
    if column.kind in by_kind:
        return by_kind[column.kind]
    python_type = inspect(_MODELS[entity_type]).columns[column.name].type.python_type
    if python_type is bool:
        return True
    if python_type in (int, float):
        return python_type(7)
    return f"{column.name} value"


def _row(entity_type: str) -> Any:
    return _MODELS[entity_type](
        **{
            name: _distinct_value(entity_type, column)
            for name, column in COLUMNS[entity_type].items()
        }
    )


def test_every_plan_entity_is_in_the_table() -> None:
    assert set(PLAN_ENTITY_FIELDS) == set(_MODELS)


@pytest.mark.parametrize("entity_type", _ENTITY_TYPES)
def test_every_model_column_is_in_the_table_or_excluded_by_name(entity_type: str) -> None:
    model_columns = set(inspect(_MODELS[entity_type]).columns.keys())
    excluded = _NOT_IN_THE_TABLE[entity_type]
    assert model_columns - excluded == set(COLUMNS[entity_type])


@pytest.mark.parametrize("entity_type", _ENTITY_TYPES)
def test_a_default_is_the_models_own(entity_type: str) -> None:
    model_columns = inspect(_MODELS[entity_type]).columns
    for name, column in COLUMNS[entity_type].items():
        model_column = model_columns[name]
        if column.required:
            assert not model_column.nullable, name
        elif column.kind == "list":
            assert model_column.default.is_callable, name
        elif model_column.nullable:
            assert column.default is None, name
        else:
            assert column.default == model_column.default.arg, name


@pytest.mark.parametrize("entity_type", _ENTITY_TYPES)
def test_a_copy_takes_every_column_and_shares_nothing(entity_type: str) -> None:
    row = _row(entity_type)
    copy = columns_from_row(entity_type, row)
    assert copy == {name: getattr(row, name) for name in COLUMNS[entity_type]}
    for name, value in copy.items():
        if isinstance(value, (list, dict)):
            assert value is not getattr(row, name), name
    if entity_type == "variable":
        assert copy["json_schema"]["properties"] is not row.json_schema["properties"]


@pytest.mark.parametrize("entity_type", _ENTITY_TYPES)
def test_a_stored_snapshot_restores_every_column(entity_type: str) -> None:
    row = _row(entity_type)
    stored = json.loads(json.dumps(serialize(entity_type, row)))
    assert columns_from_snapshot(entity_type, stored) == columns_from_row(entity_type, row)


@pytest.mark.parametrize("entity_type", _ENTITY_TYPES)
def test_an_older_snapshot_restores_as_the_defaults(entity_type: str) -> None:
    item = {name: "x" for name, column in COLUMNS[entity_type].items() if column.required}
    restored = columns_from_snapshot(entity_type, item)
    for name, column in COLUMNS[entity_type].items():
        expected = [] if column.kind == "list" else column.default
        assert restored[name] == ("x" if column.required else expected), name


@pytest.mark.parametrize(
    ("entity_type", "missing"),
    [
        (entity_type, name)
        for entity_type in _ENTITY_TYPES
        for name, column in COLUMNS[entity_type].items()
        if column.required
    ],
)
def test_a_snapshot_without_a_required_key_is_refused(entity_type: str, missing: str) -> None:
    item = {name: "x" for name, column in COLUMNS[entity_type].items() if column.required}
    del item[missing]
    with pytest.raises(HTTPException) as refused:
        columns_from_snapshot(entity_type, item)
    assert refused.value.status_code == 409
    assert missing in refused.value.detail
