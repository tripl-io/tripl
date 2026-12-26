"""One writer puts any diffed field of a snapshot back onto a branch row."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.services.plan.plan_branch_revert_service import write_snapshot_fields
from tripl.services.plan.plan_entity_columns import COLUMNS, DIFF_KEYS, Column, serialize

_NO_SESSION = cast(AsyncSession, None)

# What a row holds for a column of each kind; a snapshot spells some of them as text.
_ROW_VALUE: dict[str, Any] = {
    "value": "stored",
    "list": ["a", "b"],
    "optional_list": ["a"],
    "json": {"type": "object", "properties": {"a": {"type": "string"}}},
    "timestamp": datetime(2026, 5, 4, 3, 2, tzinfo=UTC),
    "uuid": uuid.UUID(int=7),
}

_DIFFED_COLUMNS = [
    pytest.param(entity_type, column, id=f"{entity_type}.{column.name}")
    for entity_type, columns in COLUMNS.items()
    for column in columns.values()
    if column.name in DIFF_KEYS[entity_type]
]


async def _write(entity_type: str, entity: Any, item: dict[str, Any], field: str) -> None:
    await write_snapshot_fields(
        _NO_SESSION,
        project_id=uuid.uuid4(),
        branch_id=uuid.uuid4(),
        entity_type=entity_type,
        entity=entity,
        item=item,
        payload={},
        fields=[field],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("entity_type", "column"), _DIFFED_COLUMNS)
async def test_every_diffed_column_round_trips_through_a_snapshot(
    entity_type: str, column: Column
) -> None:
    columns = COLUMNS[entity_type]
    source = SimpleNamespace(**{name: _ROW_VALUE[c.kind] for name, c in columns.items()})
    row = SimpleNamespace()

    await _write(entity_type, row, serialize(entity_type, source), column.name)

    # The type and its schema are one value in two columns.
    pair = {"variable_type", "json_schema"}
    written = pair if entity_type == "variable" and column.name in pair else {column.name}
    assert vars(row) == {name: _ROW_VALUE[columns[name].kind] for name in written}


@pytest.mark.asyncio
@pytest.mark.parametrize("entity_type", sorted(COLUMNS))
async def test_photos_are_refused_whoever_asks(entity_type: str) -> None:
    with pytest.raises(HTTPException) as refused:
        await _write(entity_type, SimpleNamespace(), {"photos": []}, "photos")
    assert refused.value.status_code == 400
