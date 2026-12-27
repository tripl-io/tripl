"""Edits on main and a branch, for tests of updating a branch from main."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.meta_field_definition import MetaFieldDefinition
from tripl.models.plan_branch import BranchKind, PlanBranch
from tripl.models.project import Project
from tripl.models.variable import Variable
from tripl.services.events.variable_service import rewrite_variable_token_references
from tripl.tests.conftest import TestSessionLocal

EVENT = "purchase:success"


def _url(slug: str, branch_id: str | uuid.UUID, tail: str = "update-from-main") -> str:
    return f"/api/v1/projects/{slug}/branches/{branch_id}/{tail}"


async def _ids(slug: str) -> tuple[uuid.UUID, uuid.UUID]:
    async with TestSessionLocal() as session:
        project_id = await session.scalar(select(Project.id).where(Project.slug == slug))
        main_id = await session.scalar(
            select(PlanBranch.id).where(
                PlanBranch.project_id == project_id, PlanBranch.kind == BranchKind.main.value
            )
        )
    assert project_id is not None and main_id is not None
    return project_id, main_id


MainHook = Callable[[AsyncSession, uuid.UUID, uuid.UUID], Awaitable[None]]


async def _seed(client: AsyncClient, slug: str, before_branch: MainHook | None = None) -> str:
    """Main with a type, a field, an event, two variables and a meta field.

    ``before_branch(session, project_id, main_id)`` adds more to main before the
    cut, inside the seeding transaction. Returns the id of a branch cut from it.
    """
    assert (
        await client.post("/api/v1/projects", json={"name": slug, "slug": slug, "description": ""})
    ).status_code == 201
    et = await client.post(
        f"/api/v1/projects/{slug}/event-types", json={"name": "track", "display_name": "Track"}
    )
    assert et.status_code == 201
    field = await client.post(
        f"/api/v1/projects/{slug}/event-types/{et.json()['id']}/fields",
        json={"name": "name", "display_name": "Name", "field_type": "string"},
    )
    assert field.status_code == 201
    event = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={"event_type_id": et.json()["id"], "name": EVENT},
    )
    assert event.status_code == 201

    project_id, main_id = await _ids(slug)
    async with TestSessionLocal() as session:
        main_event = await session.scalar(
            select(Event).where(Event.branch_id == main_id, Event.name == EVENT)
        )
        assert main_event is not None
        # The API may already have stored an empty value for the field; the
        # pair is unique, so write through whichever row is there.
        existing = await session.scalar(
            select(EventFieldValue).where(
                EventFieldValue.event_id == main_event.id,
                EventFieldValue.field_definition_id == uuid.UUID(field.json()["id"]),
            )
        )
        if existing is not None:
            existing.value = "${currency}"
        else:
            session.add(
                EventFieldValue(
                    id=uuid.uuid4(),
                    event_id=main_event.id,
                    field_definition_id=uuid.UUID(field.json()["id"]),
                    value="${currency}",
                    is_authored=True,
                )
            )
        for name, source in (("currency", "S_CURRENCY"), ("country", "S_COUNTRY")):
            session.add(
                Variable(
                    project_id=project_id,
                    branch_id=main_id,
                    name=name,
                    source_name=source,
                    description="",
                )
            )
        session.add(
            MetaFieldDefinition(
                project_id=project_id,
                branch_id=main_id,
                name="team",
                display_name="Team",
                field_type="string",
                sensitivity="none",
            )
        )
        await session.flush()
        if before_branch is not None:
            await before_branch(session, project_id, main_id)
        await session.commit()

    branch = await client.post(f"/api/v1/projects/{slug}/branches", json={"name": "feature"})
    assert branch.status_code == 201
    return str(branch.json()["id"])


async def _one(model: Any, branch_id: uuid.UUID | str, **where: Any) -> Any:
    async with TestSessionLocal() as session:
        stmt = select(model).where(model.branch_id == uuid.UUID(str(branch_id)))
        for column, value in where.items():
            stmt = stmt.where(getattr(model, column) == value)
        return (await session.execute(stmt)).scalars().first()


async def _edit(
    model: Any, branch_id: uuid.UUID | str, where: dict[str, Any], **values: Any
) -> None:
    async with TestSessionLocal() as session:
        stmt = select(model).where(model.branch_id == uuid.UUID(str(branch_id)))
        for column, value in where.items():
            stmt = stmt.where(getattr(model, column) == value)
        row = (await session.execute(stmt)).scalars().one()
        for column, value in values.items():
            setattr(row, column, value)
        await session.commit()


async def _count(model: Any, *where: Any) -> int:
    async with TestSessionLocal() as session:
        return int(await session.scalar(select(func.count()).select_from(model).where(*where)) or 0)


async def _rename_variable(
    project_id: uuid.UUID, branch_id: uuid.UUID | str, old: str, new: str
) -> None:
    """Rename a variable the way the variable update does: its ``${token}``s go along."""
    await _edit(Variable, branch_id, {"name": old}, name=new)
    async with TestSessionLocal() as session:
        await rewrite_variable_token_references(
            session,
            project_id=project_id,
            branch_id=uuid.UUID(str(branch_id)),
            old_name=old,
            new_name=new,
        )
        await session.commit()


async def _approve_and_merge(client: AsyncClient, slug: str, branch_id: str) -> Any:
    for action in ("submit", "approve"):
        await client.post(_url(slug, branch_id, "transition"), json={"action": action})
    return await client.post(_url(slug, branch_id, "merge"))


async def _conflict_hashes(
    client: AsyncClient, slug: str, branch_id: str | uuid.UUID
) -> dict[tuple[str, str, str], str]:
    """Current ``main_value_hash`` per conflict key from ``GET /conflicts``."""
    resp = await client.get(_url(slug, branch_id, "conflicts"))
    assert resp.status_code == 200, resp.text
    return {
        (entity["entity_type"], entity["name"], field["field"]): field["main_value_hash"]
        for entity in resp.json()["entities"]
        for field in entity["fields"]
    }
