"""What ``POST /plan/validate`` and ``GET /plan/export`` read of a live branch."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import event as sa_event

from tripl.models.event import Event
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.tests._plan_validation import _add_event, _ids, _se, seed_validation_plan
from tripl.tests.conftest import TestSessionLocal, engine

# What an event holds: only for the events a call asks about.
_HELD_BY_EVENTS = (
    "event_field_values",
    "event_meta_values",
    "event_tags",
    "event_photos",
    "variable_event_value_overrides",
)


@contextmanager
def _reads() -> Iterator[list[tuple[str, Any]]]:
    """``(table, parameters)`` of every SELECT, by the table it reads from."""
    seen: list[tuple[str, Any]] = []

    def _record(_conn: Any, _cursor: Any, sql: str, params: Any, *_rest: Any) -> None:
        found = re.search(r"\sFROM (\w+)", sql)
        if sql.lstrip().startswith("SELECT") and found is not None:
            seen.append((found.group(1), params))

    sa_event.listen(engine.sync_engine, "before_cursor_execute", _record)
    try:
        yield seen
    finally:
        sa_event.remove(engine.sync_engine, "before_cursor_execute", _record)


@pytest.mark.asyncio
async def test_validation_reads_what_the_matched_events_hold_and_no_more(
    client: AsyncClient,
) -> None:
    s = await seed_validation_plan(client, "plr-validate")
    project_id, main_id = await _ids(s.slug)
    body = {"items": [_se("shop", "open", "tap")]}

    with _reads() as small:
        assert (await client.post(s.url, json=body)).status_code == 200
    for n in range(20):
        await _add_event(project_id, main_id, f"extra:{n}:x")
    with _reads() as large:
        assert (await client.post(s.url, json=body)).status_code == 200

    assert Counter(table for table, _params in large) == Counter(table for table, _ in small)
    held = [(table, params) for table, params in large if table in _HELD_BY_EVENTS]
    assert sorted(table for table, _params in held) == [
        "event_field_values",
        "variable_event_value_overrides",
    ]
    # One bound parameter: the id of the one event the call matched.
    assert [len(params) for _table, params in held] == [1, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize("export_format", ["codegen_model", "jsonschema"])
async def test_an_export_reads_each_plan_table_once(
    client: AsyncClient, export_format: str
) -> None:
    s = await seed_validation_plan(client, f"plr-{export_format.replace('_', '-')}")
    with _reads() as seen:
        resp = await client.get(
            f"/api/v1/projects/{s.slug}/plan/export", params={"format": export_format}
        )
    assert resp.status_code == 200, resp.text
    tables = Counter(table for table, _params in seen)
    for table in (
        "events",
        "field_definitions",
        "variables",
        "event_field_values",
        "variable_event_value_overrides",
    ):
        assert tables[table] == 1, table


@pytest.mark.asyncio
async def test_events_sharing_a_name_keep_their_own_overrides(client: AsyncClient) -> None:
    """A payload names an override's event by type and name; the live read goes by id."""
    s = await seed_validation_plan(client, "plr-namesakes")
    project_id, main_id = await _ids(s.slug)
    allowed = {f"twin:{n}:x": [f"value-{n}"] for n in range(3)}
    async with TestSessionLocal() as session, session.begin():
        variable = Variable(project_id=project_id, branch_id=main_id, name="twin_kind")
        session.add(variable)
        await session.flush()
        variable_id = variable.id
    for identity, values in allowed.items():
        event_id = await _add_event(project_id, main_id, identity)
        async with TestSessionLocal() as session, session.begin():
            event = await session.get(Event, event_id)
            assert event is not None
            event.name = "twin"
            session.add(
                VariableEventValueOverride(
                    project_id=project_id,
                    branch_id=main_id,
                    variable_id=variable_id,
                    event_id=event_id,
                    values=values,
                )
            )

    resp = await client.get(
        f"/api/v1/projects/{s.slug}/plan/export", params={"format": "codegen_model"}
    )
    (se,) = resp.json()["event_types"]
    assert {
        ev["identity"]: ev["overrides"]["twin_kind"] for ev in se["events"] if ev["name"] == "twin"
    } == allowed
