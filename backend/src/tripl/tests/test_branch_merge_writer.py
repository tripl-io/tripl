"""What the merge's writer reads: main as it is when it writes, and in few statements."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import event as sa_event
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.variable import Variable
from tripl.services.plan import plan_branch_merge_preview_service, plan_branch_merge_service
from tripl.services.plan.plan_branch_three_way_model import Op
from tripl.services.plan.plan_branch_update_apply import apply_update_plan
from tripl.services.plan.plan_revision_service import build_plan_snapshot
from tripl.tests._branch_update import EVENT, _approve_and_merge, _edit, _ids, _one, _seed
from tripl.tests._merge_world import (
    Side,
    Step,
    World,
    drop,
    edit,
    forget_origins,
    rename_variable,
)
from tripl.tests.conftest import TestSessionLocal, engine


@pytest.mark.asyncio
async def test_what_a_scan_did_to_main_after_the_gate_is_matched(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scan does not wait for the merge's lock: its new event is the branch's twin,
    and the status it raised is not lowered."""
    slug = "merge-scan-between"
    branch_id = await _seed(client, slug)
    project_id, main_id = await _ids(slug)
    await _edit(Event, branch_id, {"name": EVENT}, status="ready_for_dev")
    branch_type = await _one(EventType, branch_id, name="track")
    main_type = await _one(EventType, main_id, name="track")
    async with TestSessionLocal() as session:
        session.add(
            Event(
                project_id=project_id,
                branch_id=uuid.UUID(branch_id),
                event_type_id=branch_type.id,
                name="scanned",
                source_name="scanned",
                description="written on the branch",
            )
        )
        await session.commit()
    scanned_id = uuid.uuid4()
    read_twins = plan_branch_merge_service._event_thread_twins

    async def scan_then_read(session: AsyncSession, **scope: Any) -> Any:
        existing = await session.scalar(
            select(Event).where(Event.branch_id == main_id, Event.name == EVENT)
        )
        assert existing is not None
        existing.status = "live"
        session.add(
            Event(
                id=scanned_id,
                project_id=project_id,
                branch_id=main_id,
                event_type_id=main_type.id,
                name="scanned",
                source_name="scanned",
            )
        )
        await session.flush()
        return await read_twins(session, **scope)

    monkeypatch.setattr(plan_branch_merge_service, "_event_thread_twins", scan_then_read)
    merged = await _approve_and_merge(client, slug, branch_id)
    assert merged.status_code == 200, merged.text

    landed = await _one(Event, main_id, name="scanned")
    assert landed.id == scanned_id
    assert landed.description == "written on the branch"
    assert (await _one(Event, main_id, name=EVENT)).status == "live"


@pytest.mark.asyncio
async def test_two_events_that_swapped_scan_identities_land(client: AsyncClient) -> None:
    async def second(session: AsyncSession, project_id: uuid.UUID, main_id: uuid.UUID) -> None:
        first = await session.scalar(select(Event).where(Event.branch_id == main_id))
        assert first is not None
        first.source_name = "S1"
        session.add(
            Event(
                project_id=project_id,
                branch_id=main_id,
                event_type_id=first.event_type_id,
                name="other",
                source_name="S2",
            )
        )

    slug = "merge-identity-swap"
    branch_id = await _seed(client, slug, second)
    _, main_id = await _ids(slug)
    before = {name: (await _one(Event, main_id, name=name)).id for name in (EVENT, "other")}
    for name, source in ((EVENT, None), ("other", "S1"), (EVENT, "S2")):
        await _edit(Event, branch_id, {"name": name}, source_name=source)

    merged = await _approve_and_merge(client, slug, branch_id)
    assert merged.status_code == 200, merged.text
    for name, source in ((EVENT, "S2"), ("other", "S1")):
        row = await _one(Event, main_id, name=name)
        assert (row.id, row.source_name) == (before[name], source)


async def _write_statements(
    client: AsyncClient, slug: str, change: str, count: int, *, merge: bool
) -> int:
    """How many statements it takes to write ``count`` rows of one change.

    ``merge`` through the whole merge, else the plan straight through the
    update's writer. Batches of INSERTs count as one: the driver's
    ``executemany`` is one round trip per batch.
    """

    async def rows(session: AsyncSession, project_id: uuid.UUID, main_id: uuid.UUID) -> None:
        track = await session.scalar(select(EventType).where(EventType.branch_id == main_id))
        assert track is not None
        for index in range(count):
            session.add(
                Event(
                    project_id=project_id,
                    branch_id=main_id,
                    event_type_id=track.id,
                    name=f"e{index}",
                )
            )

    branch_id = uuid.UUID(await _seed(client, slug, rows))
    project_id, main_id = await _ids(slug)
    owner_id = branch_id if merge else main_id
    async with TestSessionLocal() as session:
        track_id = await session.scalar(select(EventType.id).where(EventType.branch_id == owner_id))
        events = list(
            await session.scalars(
                select(Event)
                .where(Event.branch_id == owner_id, Event.name != EVENT)
                .order_by(Event.name)
            )
        )
        scope = {"project_id": project_id, "branch_id": owner_id}
        first = await session.scalar(
            select(Event).where(Event.branch_id == owner_id, Event.name == EVENT)
        )
        assert first is not None
        for index, event in enumerate(events):
            if change == "written":
                event.description = "new"
            elif change == "deleted":
                await session.delete(event)
            elif change == "succeeded":
                event.superseded_by_event_id = first.id
            elif change == "created":
                session.add(Event(**scope, event_type_id=track_id, name=f"n{index}"))
            elif change == "variables":
                session.add(Variable(**scope, name=f"n{index}"))
            else:
                session.add(
                    FieldDefinition(
                        event_type_id=track_id,
                        name=f"n{index}",
                        display_name="n",
                        field_type="string",
                    )
                )
        await session.commit()

    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    if merge:
        for action in ("submit", "approve"):
            await client.post(
                f"/api/v1/projects/{slug}/branches/{branch_id}/transition", json={"action": action}
            )
        sa_event.listen(engine.sync_engine, "before_cursor_execute", record)
        try:
            merged = await client.post(f"/api/v1/projects/{slug}/branches/{branch_id}/merge")
        finally:
            sa_event.remove(engine.sync_engine, "before_cursor_execute", record)
        assert merged.status_code == 200, merged.text
        return len(statements)

    async with TestSessionLocal() as session:
        main = await build_plan_snapshot(session, project_id, branch_id=main_id)
        branch = await build_plan_snapshot(session, project_id, branch_id=branch_id)
    copies = {event["name"]: event for event in branch["events"] if event["name"] != EVENT}
    new = {
        "created": ("event", main["events"]),
        "variables": ("variable", main["variables"]),
        "fields": (
            "field_definition",
            [{**fd, "_et": "track"} for fd in main["event_types"][0]["field_definitions"]],
        ),
    }
    if change == "deleted":
        ops = [Op("delete", "event", branch=copy) for copy in copies.values()]
    elif change == "written":
        ops = [
            Op("write", "event", branch=copies[event["name"]], main=event, fields=("description",))
            for event in main["events"]
            if event["name"] in copies
        ]
    else:
        entity_type, items = new[change]
        ops = [
            Op("create", entity_type, main=item) for item in items if item["name"].startswith("n")
        ]
        ops = [op for op in ops if op.main is not None and op.main["name"] != "name"]
    assert len(ops) == count
    async with TestSessionLocal() as session:
        sa_event.listen(engine.sync_engine, "before_cursor_execute", record)
        try:
            await apply_update_plan(session, project_id, branch_id, ops, main)
        finally:
            sa_event.remove(engine.sync_engine, "before_cursor_execute", record)
        await session.rollback()
    return len(statements)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["written", "created", "deleted", "variables", "fields"])
async def test_the_update_writes_many_rows_in_as_many_statements_as_few(
    client: AsyncClient, change: str
) -> None:
    few = await _write_statements(client, f"writer-{change}-1", change, 2, merge=False)
    many = await _write_statements(client, f"writer-{change}-2", change, 6, merge=False)
    assert many == few


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["written", "created", "deleted", "succeeded", "variables"])
async def test_a_merge_writes_many_rows_in_as_many_statements_as_few(
    client: AsyncClient, change: str
) -> None:
    few = await _write_statements(client, f"merger-{change}-1", change, 2, merge=True)
    many = await _write_statements(client, f"merger-{change}-2", change, 6, merge=True)
    assert many == few


@pytest.mark.parametrize(
    ("change", "moves_keys"),
    [
        (edit("$currency", description="b"), False),
        (rename_variable("currency", "money"), True),
        (edit("$currency", source_name="T"), True),
        (drop("$currency"), True),
    ],
    ids=["edited", "renamed", "re-identified", "deleted"],
)
async def test_a_merge_holds_the_variables_it_writes_before_any_write(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, change: Step, moves_keys: bool
) -> None:
    """A scan updates variables and then events; so must a merge, to wait holding none."""
    world = World(client, "held")
    await world.start(branch=(drop("login"), change))
    variable_id = (await world.rows())["$currency"][1].id
    await world.settle()
    held: list[tuple[list[uuid.UUID], bool]] = []
    steps: list[str] = []

    async def hold(_session: AsyncSession, ids: list[uuid.UUID], *, moves_keys: bool) -> None:
        held.append((ids, moves_keys))
        steps.append("hold")

    def record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        table = statement.split()[1 if statement.startswith("UPDATE") else 2]
        if not statement.startswith("SELECT") and table in ("variables", "events"):
            steps.append(f"{statement.split()[0]} {table}")

    monkeypatch.setattr(plan_branch_merge_service, "lock_variables_for_merge", hold)
    sa_event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        merged = await world.land()
    finally:
        sa_event.remove(engine.sync_engine, "before_cursor_execute", record)

    assert merged.status_code == 200, merged.text
    assert held == [([variable_id], moves_keys)]
    assert steps[0] == "hold"
    assert "DELETE events" in steps


HIGH, LOW = uuid.UUID(int=2**128 - 1), uuid.UUID(int=1)


def _namesake(event_id: uuid.UUID, description: str) -> Step:
    """An event ``dup`` under ``track``, one of several."""

    async def step(side: Side) -> None:
        side.session.add(
            Event(
                id=event_id,
                **side.scope,
                event_type_id=(await side.get("@track")).id,
                name="dup",
                description=description,
            )
        )

    return step


async def _world_with_namesakes(client: AsyncClient, *main: Step) -> World:
    """A branch without origin ids whose two ``dup`` are stored against their id order."""
    world = World(client, "namesakes")
    await world.start(
        seed=(_namesake(uuid.uuid4(), "one"), _namesake(uuid.uuid4(), "two")),
        branch=(
            drop("dup"),
            drop("dup"),
            _namesake(HIGH, "stored first"),
            _namesake(LOW, "stored last"),
            edit("login", description="b"),
            forget_origins,
        ),
        main=main,
    )
    return world


@pytest.mark.parametrize("take", [None, "ours", "theirs"])
async def test_the_preview_lands_the_namesake_the_merge_lands(
    client: AsyncClient, take: str | None
) -> None:
    settled = (edit("login", description="m"),) if take else ()
    world = await _world_with_namesakes(client, *settled)
    await world.settle(take)
    url = f"/api/v1/projects/{world.slug}/branches/{world.branch_id}/merge-preview/event"

    left_alone = await client.get(url, params={"event_id": str(HIGH)})
    landing = await client.get(url, params={"event_id": str(LOW)})

    assert left_alone.status_code == 409, left_alone.text
    assert left_alone.json()["detail"]["ambiguous_event"] is True
    assert landing.status_code == 200, landing.text
    merged = await world.land()
    assert merged.status_code == 200, merged.text
    async with TestSessionLocal() as session:
        dups = await session.scalars(
            select(Event).where(Event.branch_id == world.main_id, Event.name == "dup")
        )
        changed = [str(event.id) for event in dups if event.description == "stored last"]
    assert changed == [landing.json()["main_event_id"]]


async def test_the_preview_answers_while_a_row_it_read_is_deleted(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _world_with_namesakes(client)
    read_places = plan_branch_merge_preview_service.row_places

    async def delete_then_read(session: AsyncSession, *scope: Any) -> dict[str, int]:
        await session.delete(await session.get(Event, HIGH))
        await session.flush()
        return await read_places(session, *scope)

    monkeypatch.setattr(plan_branch_merge_preview_service, "row_places", delete_then_read)
    shown = await client.get(
        f"/api/v1/projects/{world.slug}/branches/{world.branch_id}/merge-preview/event",
        params={"event_type": "track", "event_name": "login"},
    )

    assert shown.status_code == 200, shown.text
