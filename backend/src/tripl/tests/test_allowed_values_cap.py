"""A documented value list never outgrows what its edit form accepts."""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException
from httpx import AsyncClient

from tripl.models.variable import Variable
from tripl.models.variable_value_drift import VariableValueDrift
from tripl.schemas.variable import MAX_ALLOWED_VALUES
from tripl.services._allowed_values import merge_allowed_values
from tripl.tests.conftest import TestSessionLocal
from tripl.tests.test_event_properties import _seed


def _values(count: int, prefix: str = "v") -> list[str]:
    return [f"{prefix}{index}" for index in range(count)]


def test_the_merge_keeps_order_and_counts_only_new_values() -> None:
    full = _values(MAX_ALLOWED_VALUES)
    assert merge_allowed_values(["b", "a"], ["a", "c", "c"]) == ["b", "a", "c"]
    assert merge_allowed_values(full, full[:3]) == full
    # A list already over the cap is not refused for values it holds.
    assert merge_allowed_values([*full, "x"], ["x"]) == [*full, "x"]
    with pytest.raises(HTTPException) as refused:
        merge_allowed_values(full, ["x"])
    assert refused.value.status_code == 422


@pytest.mark.parametrize("fits", [True, False])
@pytest.mark.parametrize("door", ["bulk update", "drift for all", "drift for the event"])
async def test_every_door_that_adds_values_holds_the_cap(
    client: AsyncClient, door: str, fits: bool
) -> None:
    slug = f"values-cap-{door.replace(' ', '-')}-{int(fits)}"
    var_id, event_id = await _seed(client, slug)
    held = _values(MAX_ALLOWED_VALUES - 10)
    added = _values(10 if fits else 11, "new")
    variables = f"/api/v1/projects/{slug}/variables"
    async with TestSessionLocal() as session, session.begin():
        variable = await session.get(Variable, uuid.UUID(var_id))
        assert variable is not None
        variable.allowed_values = held
        drift = VariableValueDrift(
            project_id=variable.project_id,
            variable_id=variable.id,
            event_id=uuid.UUID(event_id),
            observed_values=added,
        )
        session.add(drift)

    if door == "bulk update":
        resp = await client.post(
            f"{variables}/bulk-update",
            json={"variable_ids": [var_id], "allowed_values_add": added},
        )
    else:
        resp = await client.post(
            f"{variables}/drifts/{drift.id}/action",
            json={"action": "accept", "scope": "event" if door.endswith("event") else "global"},
        )

    assert resp.is_success if fits else resp.status_code == 422, resp.text
    if door != "drift for the event":
        async with TestSessionLocal() as session:
            variable = await session.get(Variable, uuid.UUID(var_id))
            assert variable is not None
            assert variable.allowed_values == ([*held, *added] if fits else held)
