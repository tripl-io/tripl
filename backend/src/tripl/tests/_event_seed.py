"""One event with the scan, properties or photo target a test needs."""

import uuid

from httpx import AsyncClient
from sqlalchemy import select

from tripl.tests.conftest import TestSessionLocal


async def _setup_event(client: AsyncClient, slug: str = "ph-proj") -> tuple[str, str]:
    await client.post("/api/v1/projects", json={"name": "P", "slug": slug})
    et_resp = await client.post(
        f"/api/v1/projects/{slug}/event-types",
        json={"name": "pv", "display_name": "Page View"},
    )
    et_id = et_resp.json()["id"]
    event_resp = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={"event_type_id": et_id, "name": "Home Page View"},
    )
    return slug, event_resp.json()["id"]


EVENT = "purchase:success"


async def _seed(client: AsyncClient, slug: str) -> tuple[str, str]:
    """A project with one event and a variable documenting ["USD", "EUR"]."""
    resp = await client.post("/api/v1/projects", json={"name": slug, "slug": slug})
    assert resp.status_code == 201, resp.text
    et = await client.post(
        f"/api/v1/projects/{slug}/event-types", json={"name": "track", "display_name": "Track"}
    )
    event = await client.post(
        f"/api/v1/projects/{slug}/events",
        json={"event_type_id": et.json()["id"], "name": EVENT},
    )
    assert event.status_code == 201, event.text
    variable = await client.post(
        f"/api/v1/projects/{slug}/properties",
        json={
            "name": "currency",
            "allowed_values": ["USD", "EUR"],
            "json_schema": {"type": "string", "pattern": "^[A-Z]{3}$"},
        },
    )
    assert variable.status_code == 201, variable.text
    return variable.json()["id"], event.json()["id"]


async def _seed_scan_name_rule(slug: str, event_type_id: str, name_format: str) -> None:
    from tripl.models.data_source import DataSource
    from tripl.models.project import Project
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
