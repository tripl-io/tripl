"""Create, review and merge plan branches over HTTP."""

import uuid

from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.event import Event
from tripl.models.field_definition import FieldDefinition
from tripl.models.plan_branch import PlanBranch
from tripl.models.project import Project
from tripl.models.variable import Variable
from tripl.models.variable_value import VariableValue
from tripl.tests.conftest import TestSessionLocal


async def _create_branch(client: AsyncClient, slug: str, name: str = "feature") -> str:
    resp = await client.post(f"/api/v1/projects/{slug}/branches", json={"name": name})
    assert resp.status_code == 201
    return resp.json()["id"]


async def _transition(client: AsyncClient, slug: str, branch_id: str, action: str) -> dict:
    resp = await client.post(
        f"/api/v1/projects/{slug}/branches/{branch_id}/transition",
        json={"action": action},
    )
    return resp.json() if resp.status_code == 200 else {"_status": resp.status_code}


async def _seed_plan(client: AsyncClient, slug: str) -> str:
    """Create a project with one event type (+field) and one event on main."""
    project = await client.post(
        "/api/v1/projects",
        json={"name": slug, "slug": slug, "description": ""},
    )
    assert project.status_code == 201
    et = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "track", "display_name": "Track"},
    )
    assert et.status_code == 201
    et_id = et.json()["id"]
    field = await client.post(
        f"/api/v1/projects/{slug}/event-types/{et_id}/fields",
        json={"name": "name", "display_name": "Name", "field_type": "string"},
    )
    assert field.status_code == 201
    event = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={"event_type_id": et_id, "name": "purchase:success"},
    )
    assert event.status_code == 201
    return et_id


async def _approve_and_merge(client: AsyncClient, slug: str, branch_id: str):
    await _transition(client, slug, branch_id, "submit")
    await _transition(client, slug, branch_id, "approve")
    return await client.post(f"/api/v1/projects/{slug}/branches/{branch_id}/merge")


async def _attach_main_figma(
    client: AsyncClient, slug: str, event_id: str, url: str, title: str
) -> str:
    resp = await client.post(
        f"/api/v1/projects/{slug}/events/{event_id}/photos/figma",
        json={"url": url, "title": title},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _main_branch_id() -> uuid.UUID:
    async with TestSessionLocal() as session:
        main_branch = (
            (await session.execute(select(PlanBranch).where(PlanBranch.name == "main")))
            .scalars()
            .first()
        )
        return main_branch.id


async def _seed_main_variables(slug: str, sources_by_name: dict[str, str]) -> dict[str, uuid.UUID]:
    """Put one main variable per ``name -> source_name``; return source_name -> id.

    Keying the result by source_name is the point of these tests: it is the one
    identity a rename does not move, so it is what the assertions can hold on to
    while every name shifts underneath.
    """
    async with TestSessionLocal() as session:
        project = (
            (await session.execute(select(Project).where(Project.slug == slug))).scalars().first()
        )
        main_branch = (
            (
                await session.execute(
                    select(PlanBranch).where(
                        PlanBranch.project_id == project.id, PlanBranch.name == "main"
                    )
                )
            )
            .scalars()
            .first()
        )
        for name, source_name in sources_by_name.items():
            session.add(
                Variable(
                    id=uuid.uuid4(),
                    project_id=project.id,
                    branch_id=main_branch.id,
                    name=name,
                    source_name=source_name,
                )
            )
        await session.commit()
        rows = (
            (await session.execute(select(Variable).where(Variable.branch_id == main_branch.id)))
            .scalars()
            .all()
        )
        return {v.source_name: v.id for v in rows}


async def _main_variables_by_source(main_branch_id: uuid.UUID) -> dict[str, Variable]:
    async with TestSessionLocal() as session:
        return {
            v.source_name: v
            for v in (
                await session.execute(select(Variable).where(Variable.branch_id == main_branch_id))
            )
            .scalars()
            .all()
        }


async def _attach_variable_values(slug: str, variable_ids: dict[str, uuid.UUID]) -> None:
    """Hang one ``variable_values`` row off each of main's variables.

    These are the rows the FK cascade takes when a merge deletes a Variable
    instead of moving it, and ``build_plan_snapshot`` does not carry them — so
    counting them afterwards is the only way a test can see the loss at all.
    """
    async with TestSessionLocal() as session:
        project = (
            (await session.execute(select(Project).where(Project.slug == slug))).scalars().first()
        )
        main_branch = (
            (
                await session.execute(
                    select(PlanBranch).where(
                        PlanBranch.project_id == project.id, PlanBranch.name == "main"
                    )
                )
            )
            .scalars()
            .first()
        )
        event = (
            (
                await session.execute(
                    select(Event).where(
                        Event.project_id == project.id, Event.branch_id == main_branch.id
                    )
                )
            )
            .scalars()
            .first()
        )
        field = (
            (
                await session.execute(
                    select(FieldDefinition).where(
                        FieldDefinition.event_type_id == event.event_type_id
                    )
                )
            )
            .scalars()
            .first()
        )
        for source_name, variable_id in variable_ids.items():
            session.add(
                VariableValue(
                    id=uuid.uuid4(),
                    project_id=project.id,
                    branch_id=main_branch.id,
                    variable_id=variable_id,
                    event_id=event.id,
                    field_definition_id=field.id,
                    source_column=f"properties.{source_name}",
                    observed_count=3,
                    values=["1999"],
                )
            )
        await session.commit()
