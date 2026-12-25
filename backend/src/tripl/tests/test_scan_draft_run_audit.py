"""Every scan preview and dry run names who ran which SQL against which source."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tripl.models import ScanConfig
from tripl.models.audit_log import AuditLog
from tripl.tests._project_ids import project_id_by_slug
from tripl.tests.conftest import TestSessionLocal
from tripl.worker.tasks import scan as scan_tasks
from tripl.worker.tasks import scan_dry_run as dry_run_tasks

_SLUG = "draft-audit"
_SQL = "SELECT * FROM events"
_ACTIONS = {"preview": "scan_config.preview", "dry-run": "scan_config.dry_run"}


@pytest.fixture
async def source_id(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(scan_tasks.preview_scan_config_async, "delay", lambda *_a: None)
    monkeypatch.setattr(dry_run_tasks.dry_run_scan_config_async, "delay", lambda *_a: None)
    project = await client.post("/api/v1/projects", json={"name": "Draft", "slug": _SLUG})
    assert project.status_code == 201, project.text
    source = await client.post(
        "/api/v1/data-sources",
        json={
            "name": "CH",
            "db_type": "clickhouse",
            "host": "localhost",
            "port": 8123,
            "database_name": "test_db",
        },
    )
    assert source.status_code == 201, source.text
    return str(source.json()["id"])


async def _rows(route: str) -> list[AuditLog]:
    async with TestSessionLocal() as session:
        rows = await session.scalars(select(AuditLog).where(AuditLog.action == _ACTIONS[route]))
        return list(rows.all())


def _draft(source_id: str, **changes: Any) -> dict[str, Any]:
    return {
        "data_source_id": source_id,
        "base_query": _SQL,
        **changes,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["preview", "dry-run"])
async def test_a_draft_run_records_its_author_source_and_sql(
    client: AsyncClient, source_id: str, route: str
) -> None:
    extra = {"event_type_column": "event_name"} if route == "dry-run" else {}
    response = await client.post(
        f"/api/v1/projects/{_SLUG}/scans/{route}", json=_draft(source_id, **extra)
    )
    assert response.status_code == 202, response.text

    (row,) = await _rows(route)
    assert row.payload == {"data_source_id": source_id, "sql": _SQL}
    assert row.user_id is not None
    assert row.user_email
    assert row.project_id == await project_id_by_slug(_SLUG)


@pytest.mark.asyncio
async def test_a_saved_configs_dry_run_records_the_sql_that_ran(
    client: AsyncClient, source_id: str
) -> None:
    """Draft fields sent beside ``scan_config_id`` are ignored, so they are not recorded."""
    async with TestSessionLocal() as session:
        config = ScanConfig(
            project_id=await project_id_by_slug(_SLUG),
            data_source_id=uuid.UUID(source_id),
            name="Nightly",
            base_query="SELECT * FROM saved",
            event_type_column="event_name",
        )
        session.add(config)
        await session.commit()
        config_id = config.id
    response = await client.post(
        f"/api/v1/projects/{_SLUG}/scans/dry-run",
        json={"scan_config_id": str(config_id), "base_query": "SELECT * FROM ignored"},
    )
    assert response.status_code == 202, response.text

    (row,) = await _rows("dry-run")
    assert row.payload == {"data_source_id": source_id, "sql": "SELECT * FROM saved"}
    assert (row.target_id, row.target_name) == (config_id, "Nightly")


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["preview", "dry-run"])
async def test_a_refused_run_leaves_no_row(client: AsyncClient, source_id: str, route: str) -> None:
    extra = {"event_type_column": "event_name"} if route == "dry-run" else {}
    response = await client.post(
        f"/api/v1/projects/{_SLUG}/scans/{route}", json=_draft(str(uuid.uuid4()), **extra)
    )
    assert response.status_code == 404, response.text
    assert await _rows(route) == []
