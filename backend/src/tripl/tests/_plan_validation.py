"""A plan with one finding of each validation rule."""

from __future__ import annotations

import uuid
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select

from tripl.models.event import Event
from tripl.models.event_field_value import EventFieldValue
from tripl.models.event_type import EventType
from tripl.models.field_definition import FieldDefinition
from tripl.models.plan_branch import BranchKind, PlanBranch
from tripl.models.project import Project
from tripl.tests.conftest import TestSessionLocal


async def _post(client: AsyncClient, url: str, body: dict[str, object]) -> dict[str, object]:
    resp = await client.post(url, json=body)
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert isinstance(data, dict)
    return data


async def _seed_scan_name_rule(slug: str, event_type_id: str, name_format: str) -> None:
    from tripl.models.data_source import DataSource
    from tripl.models.scan_config import ScanConfig

    async with TestSessionLocal() as session, session.begin():
        project = (await session.execute(select(Project).where(Project.slug == slug))).scalar_one()
        data_source = DataSource(
            id=uuid.uuid4(),
            name=f"wh-{slug}",
            db_type="clickhouse",
            host="localhost",
            port=9000,
            database_name="db",
            username="u",
            password_encrypted="x",
        )
        session.add(data_source)
        await session.flush()
        session.add(
            ScanConfig(
                id=uuid.uuid4(),
                project_id=project.id,
                data_source_id=data_source.id,
                event_type_id=uuid.UUID(event_type_id),
                name="scan",
                base_query="SELECT * FROM events",
                event_name_format=name_format,
            )
        )


class Seeded:
    def __init__(self, slug: str) -> None:
        self.slug = slug
        self.url = f"/api/v1/projects/{slug}/plan/validate"
        self.events: dict[str, uuid.UUID] = {}


async def seed_validation_plan(client: AsyncClient, slug: str) -> Seeded:
    """A type ``se`` named ``{category}:{action}:{label}`` with a few events."""
    s = Seeded(slug)
    await _post(client, "/api/v1/projects", {"name": slug, "slug": slug, "description": ""})
    base = f"/api/v1/projects/{slug}"
    se = await _post(
        client,
        f"{base}/event-types",
        {
            "name": "se",
            "display_name": "Structured",
            "field_definitions": [
                {"name": "category", "display_name": "C", "field_type": "string"},
                {"name": "action", "display_name": "A", "field_type": "string"},
                {"name": "label", "display_name": "L", "field_type": "string"},
                {
                    "name": "value",
                    "display_name": "V",
                    "field_type": "number",
                    "contract_min_value": 0,
                    "contract_max_value": 10,
                },
                {
                    "name": "screen",
                    "display_name": "S",
                    "field_type": "string",
                    "is_required": True,
                },
            ],
        },
    )
    await _post(client, f"{base}/properties", {"name": "item_kind", "allowed_values": ["hat"]})
    await _seed_scan_name_rule(slug, str(se["id"]), "{category}:{action}:{label}")
    definitions = se["field_definitions"]
    assert isinstance(definitions, list)
    field_ids = {fd["name"]: uuid.UUID(fd["id"]) for fd in definitions}

    async with TestSessionLocal() as session, session.begin():
        project_id = (
            await session.execute(select(Project.id).where(Project.slug == slug))
        ).scalar_one()
        main_id = (
            await session.execute(
                select(PlanBranch.id).where(
                    PlanBranch.project_id == project_id,
                    PlanBranch.kind == BranchKind.main.value,
                )
            )
        ).scalar_one()
        for identity, status in (
            ("shop:open:tap", "live"),
            ("shop:open:swipe", "deprecated"),
            ("shop:item_${item_kind}:view", "live"),
        ):
            event = Event(
                id=uuid.uuid4(),
                project_id=project_id,
                branch_id=main_id,
                event_type_id=uuid.UUID(str(se["id"])),
                name=identity,
                source_name=identity,
                status=status,
            )
            session.add(event)
            await session.flush()
            category, action, label = identity.split(":")
            for key, value in (("category", category), ("action", action), ("label", label)):
                session.add(
                    EventFieldValue(
                        event_id=event.id, field_definition_id=field_ids[key], value=value
                    )
                )
            s.events[identity] = event.id
    return s


def _se(
    category: str | None, action: str | None, label: str | None, **extra: object
) -> dict[str, object]:
    return {
        "event_type": "se",
        "fields": {"category": category, "action": action, "label": label},
        **extra,
    }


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


async def _branch(client: AsyncClient, slug: str, name: str = "feature") -> uuid.UUID:
    created = await client.post(f"/api/v1/projects/{slug}/branches", json={"name": name})
    assert created.status_code == 201, created.text
    return uuid.UUID(created.json()["id"])


async def _type_id(branch_id: uuid.UUID, name: str = "se") -> uuid.UUID:
    async with TestSessionLocal() as session:
        found = await session.scalar(
            select(EventType.id).where(EventType.branch_id == branch_id, EventType.name == name)
        )
    assert found is not None
    return found


async def _add_event(
    project_id: uuid.UUID, branch_id: uuid.UUID, identity: str, status: str = "live"
) -> uuid.UUID:
    """An ``se`` event on ``branch_id`` with its category/action/label values."""
    type_id = await _type_id(branch_id)
    async with TestSessionLocal() as session, session.begin():
        fields = {
            fd.name: fd.id
            for fd in (
                await session.execute(
                    select(FieldDefinition).where(FieldDefinition.event_type_id == type_id)
                )
            ).scalars()
        }
        event = Event(
            id=uuid.uuid4(),
            project_id=project_id,
            branch_id=branch_id,
            event_type_id=type_id,
            name=identity,
            source_name=identity,
            status=status,
        )
        session.add(event)
        await session.flush()
        for key, value in zip(("category", "action", "label"), identity.split(":"), strict=True):
            session.add(
                EventFieldValue(event_id=event.id, field_definition_id=fields[key], value=value)
            )
    return event.id


async def _edit(model: Any, branch_id: uuid.UUID, where: dict[str, Any], **values: Any) -> None:
    async with TestSessionLocal() as session, session.begin():
        stmt = select(model).where(model.branch_id == branch_id)
        for column, value in where.items():
            stmt = stmt.where(getattr(model, column) == value)
        row = (await session.execute(stmt)).scalars().one()
        for column, value in values.items():
            setattr(row, column, value)
