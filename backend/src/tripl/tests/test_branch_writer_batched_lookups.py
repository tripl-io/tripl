"""Placing value contexts and overrides takes as many lookups for many as for one.

Both branch writers run under the branch and main locks, so a lookup per
context or per override makes every merge and plan write wait for it.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import event as sa_event
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.event import Event
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.variable import Variable
from tripl.models.variable_event_value_override import VariableEventValueOverride
from tripl.models.variable_value import VariableValue
from tripl.services._plan_branch_three_way_model import Op
from tripl.services._plan_branch_transfer_apply import _TransferApplier
from tripl.services._plan_branch_update_apply import _Applier, apply_update_plan
from tripl.services.plan_revision_service import build_plan_snapshot
from tripl.tests.conftest import TestSessionLocal, engine
from tripl.tests.test_analyst_feedback_branch_transfer import _branch
from tripl.tests.test_plan_branch_update_from_main import MainHook, _ids, _seed


async def _track(session: AsyncSession, branch_id: uuid.UUID) -> EventType:
    track = await session.scalar(
        select(EventType).where(EventType.branch_id == branch_id, EventType.name == "track")
    )
    assert track is not None
    return track


def _others(created: str, count: int) -> MainHook:
    """Main rows every branch holds: what the created row is observed with."""

    async def hook(session: AsyncSession, project_id: uuid.UUID, main_id: uuid.UUID) -> None:
        track = await _track(session, main_id)
        for index in range(count):
            row = {"project_id": project_id, "branch_id": main_id, "name": f"o{index}"}
            if created == "variable":
                session.add(Event(**row, event_type_id=track.id))
            else:
                # Half with a scan identity, half paired by name alone.
                session.add(Variable(**row, source_name=f"S_{index}" if index % 2 else None))

    return hook


async def _add_observed(
    project_id: uuid.UUID, owner_id: uuid.UUID, created: str, count: int
) -> None:
    """The row ``new`` on ``owner_id``, with a context (and an override) per other row."""
    async with TestSessionLocal() as session:
        track = await _track(session, owner_id)
        field_id = await session.scalar(
            select(FieldDefinition.id).where(
                FieldDefinition.event_type_id == track.id, FieldDefinition.name == "name"
            )
        )
        scope = {"project_id": project_id, "branch_id": owner_id}
        new: Any = (
            Variable(**scope, name="new")
            if created == "variable"
            else Event(**scope, name="new", event_type_id=track.id)
        )
        session.add(new)
        await session.flush()
        model: Any = Event if created == "variable" else Variable
        others = (
            await session.execute(
                select(model.id).where(
                    model.branch_id == owner_id, model.name.in_([f"o{i}" for i in range(count)])
                )
            )
        ).scalars()
        for other_id in others.all():
            variable_id, event_id = (
                (new.id, other_id) if created == "variable" else (other_id, new.id)
            )
            session.add(
                VariableValue(
                    **scope,
                    variable_id=variable_id,
                    event_id=event_id,
                    field_definition_id=field_id,
                    source_column="name",
                    values=["a"],
                )
            )
            if created == "variable":
                session.add(
                    VariableEventValueOverride(
                        **scope, variable_id=variable_id, event_id=event_id, values=["a"]
                    )
                )
        await session.commit()


def _applier(
    writer: str,
    session: AsyncSession,
    project_id: uuid.UUID,
    target_id: uuid.UUID,
    owner_id: uuid.UUID,
    payload: dict[str, Any],
    origins_complete: bool,
) -> _Applier:
    if writer == "update":
        return _Applier(session, project_id, target_id, payload, origins_complete)
    return _TransferApplier(
        session,
        project_id,
        target_id,
        payload,
        source_branch_id=owner_id,
        target_origins_complete=origins_complete,
        source_origins_complete=True,
        target_name="task-2",
    )


async def _create_new(
    client: AsyncClient, slug: str, writer: str, created: str, origins_complete: bool, count: int
) -> tuple[int, set[tuple[str, str]], set[str]]:
    """Writes ``new`` onto a branch: the SELECTs it took, its contexts, its overrides."""
    source = await _seed(client, slug, _others(created, count))
    target_id = uuid.UUID(await _branch(client, slug, "task-2"))
    project_id, main_id = await _ids(slug)
    owner_id = main_id if writer == "update" else uuid.UUID(source)
    await _add_observed(project_id, owner_id, created, count)
    async with TestSessionLocal() as session:
        if not origins_complete:
            await session.execute(
                update(Event).where(Event.branch_id == target_id).values(origin_id=None)
            )
            await session.commit()
        payload = await build_plan_snapshot(session, project_id, branch_id=owner_id)
    [item] = [item for item in payload[f"{created}s"] if item["name"] == "new"]

    selects: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(statement)

    async with TestSessionLocal() as session:
        sa_event.listen(engine.sync_engine, "before_cursor_execute", record)
        try:
            await apply_update_plan(
                session,
                project_id,
                target_id,
                [Op("create", created, main=item)],
                payload,
                origins_complete=origins_complete,
                applier=_applier(
                    writer, session, project_id, target_id, owner_id, payload, origins_complete
                ),
            )
        finally:
            sa_event.remove(engine.sync_engine, "before_cursor_execute", record)
        contexts = await session.execute(
            select(Variable.name, Event.name)
            .select_from(VariableValue)
            .join(Variable, Variable.id == VariableValue.variable_id)
            .join(Event, Event.id == VariableValue.event_id)
            .where(
                VariableValue.branch_id == target_id,
                Variable.branch_id == target_id,
                Event.branch_id == target_id,
            )
        )
        overrides = await session.execute(
            select(Event.name)
            .join(VariableEventValueOverride, VariableEventValueOverride.event_id == Event.id)
            .where(VariableEventValueOverride.branch_id == target_id, Event.branch_id == target_id)
        )
        return (
            len(selects),
            {(variable, event) for variable, event in contexts.all()},
            set(overrides.scalars().all()),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("origins_complete", [True, False], ids=["origins", "names"])
@pytest.mark.parametrize("created", ["variable", "event"])
@pytest.mark.parametrize("writer", ["update", "transfer"])
async def test_lookups_do_not_grow_with_the_contexts_and_overrides(
    client: AsyncClient, writer: str, created: str, origins_complete: bool
) -> None:
    slug = f"batched-{writer}-{created}-{'o' if origins_complete else 'n'}"
    few, _, _ = await _create_new(client, f"{slug}-1", writer, created, origins_complete, 2)
    many, contexts, overrides = await _create_new(
        client, f"{slug}-2", writer, created, origins_complete, 6
    )
    others = {f"o{index}" for index in range(6)}
    if created == "variable":
        assert contexts == {("new", other) for other in others}
        assert overrides == others
    else:
        assert contexts == {(other, "new") for other in others}
    assert many == few


@pytest.mark.asyncio
@pytest.mark.parametrize("writer", ["update", "transfer"])
async def test_only_the_update_refuses_an_event_it_cannot_tell_from_its_namesake(
    client: AsyncClient, writer: str
) -> None:
    slug = f"batched-namesake-{writer}"
    source = await _seed(client, slug, _others("variable", 2))
    target_id = uuid.UUID(await _branch(client, slug, "task-2"))
    project_id, main_id = await _ids(slug)
    owner_id = main_id if writer == "update" else uuid.UUID(source)
    async with TestSessionLocal() as session:
        await session.execute(
            update(Event).where(Event.branch_id == target_id).values(origin_id=None)
        )
        track = await _track(session, target_id)
        session.add(
            Event(project_id=project_id, branch_id=target_id, event_type_id=track.id, name="o0")
        )
        await session.flush()

        async def ids(branch_id: uuid.UUID) -> dict[str, uuid.UUID]:
            rows = await session.execute(
                select(Event.name, Event.id).where(
                    Event.branch_id == branch_id, Event.name.in_(["o0", "o1"])
                )
            )
            return {name: event_id for name, event_id in rows.all()}

        theirs, held = await ids(owner_id), await ids(target_id)
        applier = _applier(writer, session, project_id, target_id, owner_id, {}, False)
        placed = {theirs["o1"]: held["o1"]}
        assert await applier.branch_events_for(theirs.values(), skip_ambiguous=True) == placed
        if writer == "transfer":
            assert await applier.branch_events_for(theirs.values()) == placed
            return
        with pytest.raises(HTTPException) as refused:
            await applier.branch_events_for(theirs.values())
        assert refused.value.status_code == 409
        assert "track.o0" in str(refused.value.detail)
